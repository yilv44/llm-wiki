"""Dedicated Concept Encyclopedia authoring, candidate discovery, and clean merge/archive."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from llm_wiki.compiler import _build_stable_catalog, _merge_unique, _sanitize_relations, infer_domain
from llm_wiki.config import WikiConfig
from llm_wiki.llm import create_llm_client
from llm_wiki.llm.base import BaseLLMClient
from llm_wiki.models import LLMUsage, PageFrontmatter, PageRelation
from llm_wiki.store import WikiStore
from llm_wiki.tracing import TraceStore, trace_scope
from llm_wiki.vault import (
    append_log,
    dump_markdown_frontmatter,
    list_wiki_pages,
    read_wiki_page,
    rebuild_index_md,
    slugify,
    to_posix_rel,
    write_wiki_page,
)

CONCEPT_AUTHORING_SYSTEM_PROMPT = """You are a senior systems/AI educator and personal technical encyclopedia author.
Your job is to write ONE authoritative, self-contained, deeply illuminating Concept Encyclopedia page in clean Obsidian Markdown.

CRITICAL PRINCIPLE — TEACH THE CONCEPT ITSELF, NOT A PAPER SCRAPBOOK:
- A reader opening this page must thoroughly understand WHAT the concept is, WHY it exists, HOW it works mentally/mechanically, and WHAT trade-offs it entails — WITHOUT having read any specific paper first.
- Use timeless engineering/CS/AI principles for sections 1–5.
- Ground section 6 (`## 库内文献与系统案例`) STRICTLY in the provided vault excerpts (NEVER fabricate metrics or claims from vault pages that are not in the provided excerpts!).

Strict Rules:
1. Language: Clear, precise, dense Chinese (preserving standard English technical terms, formulas, and acronyms). Target ~1,200–2,400 Chinese characters.
2. Summary: Write a crisp 1-sentence textbook definition (NOT tied to one paper's benchmark numbers).
3. Domain: Choose `domain` strictly from the provided Domain Registry IDs.
4. Mandatory Structure of `body` (pure Markdown WITHOUT YAML frontmatter and WITHOUT top `# Title`):
   - `## 一句话本质` — Intuitive core definition & mental model (2–4 sentences).
   - `## 为什么需要它（核心痛点）` — Concrete bottlenecks, failure modes, or constraints that motivated this concept.
   - `## 核心原理与工作机制` — Clear mechanistic breakdown (steps, architecture, key math/equations if relevant, and a compact `mermaid` flowchart ONLY when a diagram genuinely clarifies dataflow/control-flow).
   - `## 关键权衡与适用边界` — Structured table or concise bullets covering gains vs costs/risks, and when to use vs avoid.
   - `## 易混概念辨析` — Compare clearly against 2–3 closely related or commonly confused concepts (link existing `[[slug|Title]]` where available).
   - `## 库内文献与系统案例` — Synthesize how the provided vault papers, engineering blogs, or projects instantiate/evaluate this concept (use a compact table or per-source bullets with `[[slug|Title]]`; if no vault pages apply yet, state `暂无库内直接案例，待后续精读补充。`).
   - `## 相关页面` — Concise bullet linking key existing `[[slug|Title]]` pages.
5. Typed Relations: Emit up to 5 high-confidence `relations` (`extends`, `compares`, `applied_in`, `supersedes`) pointing ONLY to real existing slugs from the provided catalog/excerpts.
"""

_GENERIC_NON_CONCEPT_TAGS = frozenset(
    {
        "paper",
        "source",
        "synthesis",
        "project",
        "decision",
        "experiment",
        "phase",
        "overview",
        "timeline",
        "ablation",
        "evaluation",
        "benchmark",
        "inbox",
        "news",
        "blog",
        "draft",
        "active",
        "verified",
        "superseded",
        "ai-infra",
        "agentic-rl",
        "agent-memory",
        "general",
    }
)


class ConceptEncyclopediaPlan(BaseModel):
    slug: str = Field(description="Concise lowercase hyphenated slug without .md extension")
    title: str = Field(description="Clean concept title (Chinese + standard English term in parentheses)")
    summary: str = Field(description="One-sentence textbook definition of the concept itself")
    domain: str = Field(default="general", description="Domain ID chosen from the Domain Registry")
    topic: str | None = Field(default=None, description="Optional concise sub-topic slug")
    tags: list[str] = Field(default_factory=list)
    relations: list[PageRelation] = Field(default_factory=list)
    body: str = Field(description="Full 7-section encyclopedia Markdown body without YAML frontmatter or H1 title")


@dataclass
class ConceptAuthorResult:
    slug: str
    rel_path: str
    title: str
    domain: str
    rewritten: bool
    grounded_pages: list[str] = field(default_factory=list)
    usage: LLMUsage = field(default_factory=LLMUsage)


@dataclass
class ConceptCandidate:
    term: str
    suggested_slug: str
    mention_count: int
    kind: str  # "tag" | "broken_link"
    sample_pages: list[str] = field(default_factory=list)


@dataclass
class ConceptCleanupResult:
    removed_slug: str
    merged_into: str | None = None
    rewritten_files: list[str] = field(default_factory=list)


def _gather_grounding_excerpts(
    vault: Path,
    store: WikiStore,
    query: str,
    existing_slug: str | None,
    *,
    target_domain: str | None = None,
    max_pages: int = 5,
    max_chars_per_page: int = 1400,
) -> tuple[str, list[str], dict[str, list[str]]]:
    """Collect concise excerpts from vault papers/sources/projects referencing or matching this concept."""
    store.ensure_fresh()
    metas_by_slug = {m.slug: m for m in store.list_page_metas()}
    backlink_set: set[str] = set()
    candidate_slugs: list[str] = []
    seen: set[str] = set()

    def _push(s: str) -> None:
        if s and s != existing_slug and s not in seen and s in metas_by_slug:
            seen.add(s)
            candidate_slugs.append(s)

    if existing_slug:
        for b in store.get_backlinks(existing_slug):
            backlink_set.add(b)
            _push(b)

    hits = store.search(query, limit=max_pages * 2)
    top_score = hits[0].score if hits else 0.0
    for hit in hits:
        if hit.page_type == "concept":
            continue
        meta = metas_by_slug.get(hit.slug)
        if not meta:
            continue
        # Drop weak cross-domain noise (e.g. generic Chinese word "策略/模型" matching another domain)
        same_domain = (not target_domain) or (target_domain == "general") or (meta.domain == target_domain)
        if not same_domain and hit.slug not in backlink_set and hit.score < top_score * 0.75:
            continue
        _push(hit.slug)

    # Prioritize direct backlinks and same-domain papers/sources over loose matches
    priority = {"paper": 0, "source": 1, "synthesis": 2, "project": 3, "concept": 4}
    candidate_slugs.sort(
        key=lambda s: (
            0 if s in backlink_set else 1,
            0 if (target_domain and metas_by_slug[s].domain == target_domain) else 1,
            priority.get(metas_by_slug[s].page_type, 9),
        )
    )

    chosen_blocks: list[str] = []
    used_slugs: list[str] = []
    sources_by_slug: dict[str, list[str]] = {}

    for slug in candidate_slugs[:max_pages]:
        meta = metas_by_slug.get(slug)
        if not meta:
            continue
        p_path = vault / meta.rel_path
        if not p_path.is_file():
            continue
        page = read_wiki_page(vault, p_path)
        excerpt = page.body.strip()[:max_chars_per_page]
        if len(page.body) > max_chars_per_page:
            excerpt += "\n... [excerpt trimmed]"
        chosen_blocks.append(
            f"### `{page.slug}` ({page.frontmatter.type} | {page.frontmatter.domain}) — {page.frontmatter.title}\n"
            f"Summary: {page.frontmatter.summary}\n\n{excerpt}"
        )
        used_slugs.append(page.slug)
        sources_by_slug[page.slug] = list(page.frontmatter.sources)

    if not chosen_blocks:
        return "(No directly matching vault pages yet — rely on rigorous general CS/AI knowledge.)", [], {}
    return "\n\n---\n\n".join(chosen_blocks), used_slugs, sources_by_slug


def author_concept_page(
    vault_path: Path,
    config: WikiConfig,
    concept_query: str,
    *,
    slug: str | None = None,
    domain: str | None = None,
    notes: str = "",
    llm_client: BaseLLMClient | None = None,
    sync_indexes: bool = True,
) -> ConceptAuthorResult:
    """Author a brand-new Concept Encyclopedia page or rewrite an existing weak concept page."""
    vault = vault_path.expanduser().resolve()
    store = WikiStore(vault)
    store.ensure_fresh()

    target_slug = slugify(slug or concept_query, max_len=64)
    existing_path = vault / "wiki" / "concepts" / f"{target_slug}.md"
    existing_page = read_wiki_page(vault, existing_path) if existing_path.is_file() else None

    search_seed = (
        f"{existing_page.frontmatter.title} {existing_page.slug.replace('-', ' ')} {concept_query}"
        if existing_page
        else concept_query
    )
    effective_domain = (domain or (existing_page.frontmatter.domain if existing_page else None) or "").strip() or None
    stable_catalog, valid_slugs = _build_stable_catalog(store, config)
    grounding_text, grounded_slugs, sources_by_slug = _gather_grounding_excerpts(
        vault,
        store,
        search_seed,
        existing_page.slug if existing_page else None,
        target_domain=effective_domain,
    )

    existing_ctx = ""
    if existing_page:
        existing_ctx = (
            f"## Existing Draft Concept Page Being Rewritten (upgrade to full encyclopedia quality; preserve valid vault references)\n"
            f"- Current Slug: `{existing_page.slug}`\n"
            f"- Current Title: {existing_page.frontmatter.title}\n"
            f"- Current Domain: `{existing_page.frontmatter.domain}`\n\n"
            f"{existing_page.body[:2500]}\n\n"
        )

    user_notes_block = f"## User Focus / Specific Questions to Address\n{notes.strip()}\n\n" if notes.strip() else ""
    domain_hint = f"- Requested Domain: `{domain}`\n" if domain else ""

    user_prompt = (
        f"{stable_catalog}\n\n"
        f"---\n\n"
        f"## Concept Request\n"
        f"- Target Concept: `{concept_query}`\n"
        f"- Preferred Slug: `{target_slug}`\n"
        f"{domain_hint}"
        f"- Target Language: `{config.vault.language}`\n\n"
        f"{user_notes_block}"
        f"{existing_ctx}"
        f"## Grounded Excerpts from User's Vault (cite ONLY facts present below in Section 6)\n\n"
        f"{grounding_text}"
    )

    client = llm_client or create_llm_client(
        config.llm, vault_path=vault, trace_settings=config.trace
    )
    with trace_scope(op="concept", stage="author_encyclopedia", target=target_slug) as tctx:
        plan, usage = client.generate_json(
            CONCEPT_AUTHORING_SYSTEM_PROMPT,
            user_prompt,
            ConceptEncyclopediaPlan,
        )

    final_slug = existing_page.slug if existing_page else slugify(plan.slug or target_slug, max_len=64)
    allowed_domains = [d.id for d in config.vault.domains] or ["ai-infra", "agentic-rl", "agent-memory", "general"]
    chosen_domain = (domain or plan.domain or "").strip().lower()
    if chosen_domain not in allowed_domains:
        chosen_domain = infer_domain(
            title=plan.title,
            tags=plan.tags,
            body=plan.body,
            slug=final_slug,
            allowed_domains=allowed_domains,
        )

    today = date.today().isoformat()
    created_date = existing_page.frontmatter.created if existing_page else today
    status = "verified" if (existing_page and existing_page.frontmatter.status == "verified") else "active"
    # Only record raw sources from vault pages that were actually cited in the generated concept page
    cited_text = (plan.body + " " + " ".join(r.target for r in plan.relations)).lower()
    cited_sources: list[str] = []
    for gslug, gsrcs in sources_by_slug.items():
        if gslug.lower() in cited_text:
            cited_sources.extend(gsrcs)
    merged_sources = _merge_unique(
        existing_page.frontmatter.sources if existing_page else [],
        cited_sources,
    )
    merged_tags = _merge_unique(
        existing_page.frontmatter.tags if existing_page else [],
        plan.tags,
    )
    clean_relations = _sanitize_relations(plan.relations, final_slug, valid_slugs)
    clean_topic = slugify(plan.topic, max_len=48) if plan.topic and plan.topic.strip() else None

    body_clean = plan.body.strip()
    # Strip accidental leading `# Title` if model emitted one
    body_clean = re.sub(r"^#\s+[^\n]+\n+", "", body_clean).strip()
    full_body = f"# {plan.title}\n\n> {plan.summary}\n\n{body_clean}\n"

    fm = PageFrontmatter(
        type="concept",
        title=plan.title,
        summary=plan.summary,
        status=status,
        created=created_date,
        updated=today,
        domain=chosen_domain,
        topic=clean_topic,
        relations=clean_relations,
        sources=merged_sources,
        tags=merged_tags,
    )
    out_path = write_wiki_page(vault, "concept", final_slug, fm, full_body)
    rel_path = to_posix_rel(vault, out_path)

    if sync_indexes:
        rebuild_index_md(vault)
        WikiStore(vault).rebuild()

    op_label = "concept-rewrite" if existing_page else "concept-create"
    append_log(
        vault,
        op_label,
        plan.title,
        f"- Page: `[[{final_slug}|{plan.title}]]` (`{chosen_domain}`)\n"
        f"- Grounded by {len(grounded_slugs)} vault pages\n"
        f"- Tokens: {usage.total_tokens:,} (in={usage.prompt_tokens:,}, out={usage.completion_tokens:,})",
    )
    if config.trace.enabled:
        TraceStore(vault, config.trace).attach_output_pages(tctx.trace_id, [rel_path])

    return ConceptAuthorResult(
        slug=final_slug,
        rel_path=rel_path,
        title=plan.title,
        domain=chosen_domain,
        rewritten=existing_page is not None,
        grounded_pages=grounded_slugs,
        usage=usage,
    )


def suggest_concept_candidates(
    vault_path: Path,
    *,
    min_mentions: int = 2,
    limit: int = 20,
) -> list[ConceptCandidate]:
    """Zero-token local scan surfacing recurring tags / broken wikilinks worth promoting to Concept pages."""
    vault = vault_path.expanduser().resolve()
    pages = list_wiki_pages(vault)
    existing_slugs = {p.slug.lower() for p in pages}
    existing_titles = {p.frontmatter.title.strip().lower() for p in pages}

    tag_pages: dict[str, set[str]] = defaultdict(set)
    broken_pages: dict[str, set[str]] = defaultdict(set)

    for p in pages:
        if p.frontmatter.type == "concept":
            continue
        for t in p.frontmatter.tags:
            clean = t.strip().lower()
            s = slugify(clean)
            if not clean or len(clean) < 2 or clean in _GENERIC_NON_CONCEPT_TAGS or s in existing_slugs:
                continue
            tag_pages[clean].add(p.slug)
        for wl in p.wikilinks:
            base = wl.split("/")[-1].strip()
            s = slugify(base)
            if not base or s.lower() in existing_slugs or base.lower() in existing_titles:
                continue
            broken_pages[base].add(p.slug)

    candidates: list[ConceptCandidate] = []
    seen_slugs: set[str] = set()

    for term, pset in sorted(broken_pages.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(pset) < min_mentions:
            continue
        s = slugify(term)
        if s in seen_slugs:
            continue
        seen_slugs.add(s)
        candidates.append(
            ConceptCandidate(
                term=term,
                suggested_slug=s,
                mention_count=len(pset),
                kind="broken_link",
                sample_pages=sorted(pset)[:5],
            )
        )

    for tag, pset in sorted(tag_pages.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(pset) < min_mentions:
            continue
        s = slugify(tag)
        if s in seen_slugs:
            continue
        seen_slugs.add(s)
        candidates.append(
            ConceptCandidate(
                term=tag,
                suggested_slug=s,
                mention_count=len(pset),
                kind="tag",
                sample_pages=sorted(pset)[:5],
            )
        )

    candidates.sort(key=lambda c: (-c.mention_count, c.kind != "broken_link", c.term))
    return candidates[:limit]


def archive_or_merge_concept(
    vault_path: Path,
    slug: str,
    *,
    merge_into: str | None = None,
    sync_indexes: bool = True,
) -> ConceptCleanupResult:
    """Remove a noisy concept page cleanly, either merging links into a target concept or demoting links to plain text."""
    vault = vault_path.expanduser().resolve()
    old_slug = slugify(slug)
    old_path = vault / "wiki" / "concepts" / f"{old_slug}.md"
    if not old_path.is_file():
        raise FileNotFoundError(f"Concept page not found: `wiki/concepts/{old_slug}.md`")

    old_page = read_wiki_page(vault, old_path)
    target_slug: str | None = None
    target_page = None
    if merge_into and merge_into.strip():
        target_slug = slugify(merge_into)
        if target_slug == old_slug:
            raise ValueError("Cannot merge a concept into itself.")
        target_path = vault / "wiki" / "concepts" / f"{target_slug}.md"
        if not target_path.is_file():
            raise FileNotFoundError(f"Merge target concept not found: `wiki/concepts/{target_slug}.md`")
        target_page = read_wiki_page(vault, target_path)

    # Rewrite wikilinks referencing `old_slug` across the entire wiki/ so zero broken links remain
    link_re = re.compile(
        r"\[\[(?:[^\[\]|]*/)?(?:" + re.escape(old_slug) + r")(?:\.md)?(?:#[^\[\]|]+)?(\s*\\?\|\s*([^\[\]]+))?\]\]",
        re.IGNORECASE,
    )

    def _replace_link(match: re.Match[str]) -> str:
        alias = (match.group(2) or "").strip()
        if target_slug and target_page is not None:
            display = alias or target_page.frontmatter.title
            return f"[[{target_slug}|{display}]]"
        return alias or old_page.frontmatter.title

    rewritten_files: list[str] = []
    for page in list_wiki_pages(vault):
        if page.slug == old_slug:
            continue
        p_file = vault / page.rel_path
        orig_text = p_file.read_text(encoding="utf-8")
        new_body = link_re.sub(_replace_link, page.body)
        # Also clean frontmatter relations referencing old_slug
        new_rels: list[PageRelation] = []
        rels_changed = False
        for rel in page.frontmatter.relations:
            if slugify(rel.target) == old_slug:
                rels_changed = True
                if target_slug and target_slug != page.slug:
                    new_rels.append(PageRelation(type=rel.type, target=target_slug, note=rel.note))
            else:
                new_rels.append(rel)

        fm_updated = page.frontmatter
        if rels_changed:
            fm_updated = fm_updated.model_copy(update={"relations": new_rels})

        if target_slug and page.slug == target_slug:
            fm_updated = fm_updated.model_copy(
                update={
                    "sources": _merge_unique(fm_updated.sources, old_page.frontmatter.sources),
                    "tags": _merge_unique(fm_updated.tags, old_page.frontmatter.tags),
                    "updated": date.today().isoformat(),
                }
            )
            rels_changed = True

        if new_body != page.body or rels_changed:
            new_text = dump_markdown_frontmatter(fm_updated.model_dump(mode="json"), new_body)
            if new_text != orig_text:
                p_file.write_text(new_text, encoding="utf-8")
                rewritten_files.append(page.rel_path)

    old_path.unlink()

    if sync_indexes:
        rebuild_index_md(vault)
        WikiStore(vault).rebuild()

    action_desc = f"Merged into `[[{target_slug}]]`" if target_slug else "Archived (demoted links to plain text)"
    append_log(
        vault,
        "concept-cleanup",
        old_page.frontmatter.title,
        f"- Removed: `wiki/concepts/{old_slug}.md`\n- Action: {action_desc}\n- Rewritten pages: {len(rewritten_files)}",
    )
    return ConceptCleanupResult(
        removed_slug=old_slug,
        merged_into=target_slug,
        rewritten_files=rewritten_files,
    )
