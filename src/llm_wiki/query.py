"""Budget-bounded wiki query synthesis (Index-First + local FTS5/qmd complement) and semantic lint."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable

from llm_wiki.config import WikiConfig
from llm_wiki.llm import create_llm_client
from llm_wiki.llm.base import BaseLLMClient
from llm_wiki.models import LLMUsage, PageFrontmatter, WikiPage
from llm_wiki.retrieval import extract_relevant_sections, retrieve_pages
from llm_wiki.store import WikiStore
from llm_wiki.tracing import TraceStore, trace_scope
from llm_wiki.vault import (
    append_log,
    list_wiki_pages,
    read_wiki_page,
    rebuild_index_md,
    slugify,
    to_posix_rel,
    write_wiki_page,
)

QUERY_SYSTEM_PROMPT = """You are a grounded personal research assistant answering questions strictly from the user's local LLM Wiki.

Rules:
1. Answer in concise, structured Chinese (keeping standard English technical terms).
2. Cite the wiki pages you used with Obsidian wikilinks like `[[slug|Title]]`, and preserve paper page markers like `[p.3]` when present.
3. Respect page `status`: clearly distinguish `active` settled conclusions from `superseded` historical approaches when both appear.
4. If the provided wiki pages do not contain enough evidence to answer part of the question, state that clearly instead of guessing.
5. Highlight cross-paper comparisons, trade-offs, and any personal Zotero notes when relevant.
"""

SEMANTIC_LINT_SYSTEM_PROMPT = """You are an objective auditor inspecting a personal LLM Wiki for potential contradictions, overlapping/duplicate concepts, or stale claims.
Output a concise Chinese Markdown bullet list of concrete findings with exact `[[slug]]` references.
If no real issues exist, say so concisely. Never fabricate contradictions."""


@dataclass
class QueryResult:
    question: str
    answer: str
    pages_used: list[WikiPage] = field(default_factory=list)
    route_mode: str = "fts5"
    intent: str = "fact_lookup"
    saved_rel_path: str | None = None
    usage: LLMUsage = field(default_factory=LLMUsage)
    est_cost_cny: float = 0.0
    trace_id: str = ""


def _estimate_usage_cost_cny(usage: LLMUsage, config: WikiConfig) -> float:
    ts = config.trace
    return round(
        (usage.cache_hit_tokens / 1_000_000.0) * ts.price_cache_hit_per_1m_cny
        + (usage.cache_miss_tokens / 1_000_000.0) * ts.price_cache_miss_per_1m_cny
        + (usage.completion_tokens / 1_000_000.0) * ts.price_output_per_1m_cny,
        6,
    )


def _load_page_by_slug(vault_path: Path, slug: str) -> WikiPage | None:
    clean = slugify(slug)
    if not clean:
        return None
    store = WikiStore(vault_path)
    store.ensure_fresh()
    meta = store.get_page_row(clean)
    if meta:
        fp = vault_path / meta.rel_path
        if fp.is_file():
            return read_wiki_page(vault_path, fp)
    for p in list_wiki_pages(vault_path):
        if p.slug.lower() == clean.lower():
            return p
    return None


def save_query_answer(
    vault_path: Path,
    config: WikiConfig,
    question: str,
    answer: str,
    page_slugs: list[str] | None = None,
    *,
    domain: str | None = None,
    trace_id: str = "",
) -> tuple[str, str]:
    """Persist a grounded Q&A synthesis into `wiki/synthesis/` and sync indexes."""
    vault = vault_path.resolve()
    pages: list[WikiPage] = []
    for sl in page_slugs or []:
        loaded = _load_page_by_slug(vault, sl)
        if loaded is not None:
            pages.append(loaded)

    today = date.today().isoformat()
    syn_slug = slugify(question, max_len=56)
    sources = sorted({src for p in pages for src in p.frontmatter.sources})
    tags = sorted({t for p in pages for t in p.frontmatter.tags[:2]})[:5]

    chosen_domain = (domain or "").strip().lower()
    if not chosen_domain and pages:
        dom_counts: dict[str, int] = {}
        for p in pages:
            d = (p.frontmatter.domain or "general").strip()
            dom_counts[d] = dom_counts.get(d, 0) + 1
        chosen_domain = max(dom_counts.items(), key=lambda kv: kv[1])[0]
    if not chosen_domain:
        chosen_domain = "general"

    fm = PageFrontmatter(
        type="synthesis",
        title=question.strip()[:80],
        summary=f"Query synthesis across {len(pages)} wiki pages." if pages else "Wiki Q&A synthesis note.",
        status="draft",
        created=today,
        updated=today,
        domain=chosen_domain,
        sources=sources,
        tags=tags or ["synthesis"],
    )
    linked_refs = "\n".join(f"- [[{p.slug}|{p.frontmatter.title}]]" for p in pages)
    body_parts = [f"# {question.strip()}", answer.strip()]
    if linked_refs:
        body_parts.append(f"## 参考页面\n\n{linked_refs}")
    body = "\n\n".join(body_parts) + "\n"

    saved_path = write_wiki_page(vault, "synthesis", syn_slug, fm, body)
    saved_rel = to_posix_rel(vault, saved_path)
    rebuild_index_md(vault)
    WikiStore(vault).rebuild()
    append_log(vault, "query-save", question.strip()[:80], f"- Saved to `{saved_rel}`")
    if config.trace.enabled and trace_id:
        TraceStore(vault, config.trace).attach_output_pages(trace_id, [saved_rel])
    return syn_slug, saved_rel


def select_relevant_pages(
    vault_path: Path,
    query: str,
    *,
    max_pages: int = 5,
    config: WikiConfig | None = None,
    use_index_router: bool = False,
    llm_client: BaseLLMClient | None = None,
) -> list[WikiPage]:
    """Retrieve up to `max_pages` pages via the unified retrieval pipeline."""
    cfg = config or WikiConfig()
    res = retrieve_pages(
        vault_path,
        cfg,
        query,
        max_pages=max_pages,
        use_index_router=use_index_router,
        llm_client=llm_client,
    )
    return res.pages


def _format_pages_for_prompt(
    pages: list[WikiPage],
    query_terms: list[str],
    max_chars_per_page: int,
) -> str:
    blocks: list[str] = []
    for page in pages:
        excerpt = extract_relevant_sections(page.body, query_terms, max_chars_per_page)
        blocks.append(
            f"### Page: [[{page.slug}|{page.frontmatter.title}]] (`{page.rel_path}`)\n"
            f"- Type: {page.frontmatter.type} | Status: {page.frontmatter.status} | "
            f"Updated: {page.frontmatter.updated} | Sources: {', '.join(page.frontmatter.sources)}\n\n"
            f"{excerpt}"
        )
    return "\n\n---\n\n".join(blocks)


def answer_query(
    vault_path: Path,
    config: WikiConfig,
    question: str,
    *,
    max_pages: int | None = None,
    save: bool = False,
    fast: bool = False,
    stream: bool = False,
    domain: str | None = None,
    focus_slug: str | None = None,
    history: list[dict[str, str]] | None = None,
    on_chunk: Callable[[str], None] | None = None,
    on_retrieved: Callable[[list[WikiPage], str, str], None] | None = None,
    llm_client: BaseLLMClient | None = None,
) -> QueryResult:
    """Answer a question using Index-First + local search complement and optionally save synthesis."""
    vault_path = vault_path.resolve()
    budget_pages = max_pages or config.query.max_pages
    client = llm_client or create_llm_client(
        config.llm, vault_path=vault_path, trace_settings=config.trace
    )

    clean_domain = (domain or "").strip().lower()
    if clean_domain == "all":
        clean_domain = ""

    # Include previous user question briefly in retrieval query when following up
    retrieval_query = question
    if history:
        prev_users = [str(m.get("content") or "").strip() for m in history if m.get("role") == "user"]
        if prev_users and len(question) < 60:
            retrieval_query = f"{prev_users[-1][:120]} {question}"

    # Wrap routing + answering under one shared trace_id for clean waterfall inspection
    with trace_scope(op="query", stage="answer_query", target=question[:120]) as tctx:
        trace_id = tctx.trace_id
        ret = retrieve_pages(
            vault_path,
            config,
            retrieval_query,
            max_pages=budget_pages + (4 if clean_domain else 0),
            use_index_router=False if fast else None,
            llm_client=client,
        )
        pages = list(ret.pages)
        if clean_domain:
            in_dom = [p for p in pages if (p.frontmatter.domain or "general").lower() == clean_domain]
            out_dom = [p for p in pages if (p.frontmatter.domain or "general").lower() != clean_domain]
            pages = (in_dom + out_dom)[:budget_pages]
        else:
            pages = pages[:budget_pages]

        # Pin focused page (when asking about the currently open article)
        if focus_slug and focus_slug.strip():
            focused = _load_page_by_slug(vault_path, focus_slug.strip())
            if focused is not None:
                pages = [focused] + [p for p in pages if p.slug != focused.slug]
                pages = pages[: max(budget_pages, 1)]

        if not pages:
            return QueryResult(
                question=question,
                answer="知识库当前为空，请先用 `wiki zotero import` 或 `wiki ingest` 导入并编译资料。",
                route_mode=ret.route_mode,
                trace_id=trace_id,
            )

        if on_retrieved is not None:
            on_retrieved(pages, ret.route_mode, ret.intent)

        index_path = vault_path / "wiki" / "index.md"
        index_snippet = ""
        if index_path.is_file():
            index_snippet = index_path.read_text(encoding="utf-8")[:4000]

        context_block = _format_pages_for_prompt(
            pages,
            ret.lexical_queries or [question],
            config.query.max_chars_per_page,
        )
        history_block = ""
        if history:
            trimmed = history[-6:]
            lines = []
            for turn in trimmed:
                role = "User" if turn.get("role") == "user" else "Assistant"
                content = str(turn.get("content") or "").strip()[:700]
                if content:
                    lines.append(f"**{role}**: {content}")
            if lines:
                history_block = "## Recent Conversation Context\n\n" + "\n\n".join(lines) + "\n\n"

        user_prompt = (
            f"## Current Date\nToday is `{date.today().isoformat()}`.\n\n"
            f"## Vault Index Overview\n\n{index_snippet}\n\n"
            f"## Selected Wiki Pages ({len(pages)} pages, intent={ret.intent})\n\n{context_block}\n\n"
            f"---\n\n{history_block}## User Question\n\n{question}"
        )

        if stream or on_chunk is not None:
            answer, ans_usage = client.generate_text_stream(
                QUERY_SYSTEM_PROMPT, user_prompt, on_chunk=on_chunk
            )
        else:
            answer, ans_usage = client.generate_text(QUERY_SYSTEM_PROMPT, user_prompt)

    total_usage = LLMUsage(
        prompt_tokens=ret.usage.prompt_tokens + ans_usage.prompt_tokens,
        cache_hit_tokens=ret.usage.cache_hit_tokens + ans_usage.cache_hit_tokens,
        cache_miss_tokens=ret.usage.cache_miss_tokens + ans_usage.cache_miss_tokens,
        completion_tokens=ret.usage.completion_tokens + ans_usage.completion_tokens,
        total_tokens=ret.usage.total_tokens + ans_usage.total_tokens,
    )
    est_cost = _estimate_usage_cost_cny(total_usage, config)

    saved_rel: str | None = None
    if save:
        _, saved_rel = save_query_answer(
            vault_path,
            config,
            question,
            answer,
            [p.slug for p in pages],
            domain=clean_domain or None,
            trace_id=trace_id,
        )

    return QueryResult(
        question=question,
        answer=answer,
        pages_used=pages,
        route_mode=ret.route_mode,
        intent=ret.intent,
        saved_rel_path=saved_rel,
        usage=total_usage,
        est_cost_cny=est_cost,
        trace_id=trace_id,
    )


def run_llm_semantic_lint(
    vault_path: Path,
    config: WikiConfig,
    *,
    max_pages: int = 12,
    llm_client: BaseLLMClient | None = None,
) -> tuple[str, LLMUsage]:
    """Read-only LLM pass checking for cross-page contradictions or duplicate concepts."""
    pages = list_wiki_pages(vault_path)
    if len(pages) < 2:
        return "页面数量不足 2 篇，无需跨页语义审查。", LLMUsage()

    pages_sorted = sorted(pages, key=lambda p: p.frontmatter.updated, reverse=True)[:max_pages]
    snippets = []
    for p in pages_sorted:
        body = p.body.strip()[:1500]
        snippets.append(f"### [[{p.slug}|{p.frontmatter.title}]] ({p.frontmatter.type}, {p.frontmatter.status})\n{body}")

    user_prompt = (
        f"Please audit the following {len(pages_sorted)} wiki pages for:\n"
        "1. Cross-page factual contradictions\n"
        "2. Near-duplicate concept pages that should be merged\n"
        "3. Missing obvious cross-links between related papers/concepts\n\n"
        + "\n\n---\n\n".join(snippets)
    )
    client = llm_client or create_llm_client(
        config.llm, vault_path=vault_path, trace_settings=config.trace
    )
    with trace_scope(op="lint", stage="semantic_lint", target=f"{len(pages_sorted)} wiki pages"):
        return client.generate_text(SEMANTIC_LINT_SYSTEM_PROMPT, user_prompt)
