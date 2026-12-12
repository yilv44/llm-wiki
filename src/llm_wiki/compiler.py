"""Compiler v2: domain-aware, section-trimmed, cache-friendly incremental LLM Wiki compiler."""

from __future__ import annotations

import re
import shutil
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from llm_wiki.config import WikiConfig
from llm_wiki.importers.pdf import extract_pdf
from llm_wiki.importers.web import fetch_web_url, save_web_to_raw
from llm_wiki.llm import create_llm_client
from llm_wiki.llm.base import BaseLLMClient
from llm_wiki.models import (
    CompilePlan,
    ConceptUpdate,
    ContentKind,
    LLMUsage,
    PageFrontmatter,
    PageRelation,
)
from llm_wiki.store import PageMeta, StateLedger, WikiStore, sha256_file
from llm_wiki.tracing import TraceStore, trace_scope
from llm_wiki.vault import (
    append_log,
    dump_markdown_frontmatter,
    list_wiki_pages,
    parse_markdown_frontmatter,
    read_wiki_page,
    rebuild_index_md,
    slugify,
    to_posix_rel,
    write_wiki_page,
)

COMPILE_SYSTEM_PROMPT = """You are a precise, disciplined personal LLM Wiki compiler.
Your job is to compile ONE immutable raw source (academic paper, engineering blog, GitHub repo, or industry article) into clean, high-signal Obsidian Markdown wiki entries.

Strict Rules:
1. Language: Write concise, crystal-clear Chinese (preserving standard English technical terms, model names, system names, dataset names, and acronyms).
2. Human Priority: If the raw source contains `## My Zotero Highlights & Notes`, treat those highlights and comments as HIGHEST-PRIORITY focus and address them explicitly in `## 个人批注与思考回应`.
3. Grounding & Citations: Never fabricate metrics, equations, or claims. Cite page markers like `[p.3]` when present in the raw text.
4. Conciseness (Anti-Bloat): Summarize tightly with structured bullets and comparison tables; the compiled page must be much denser than the raw source.
5. Domain Classification: Choose `domain` STRICTLY from the provided `Domain Registry` IDs, and optionally set a concise lowercase hyphenated `topic` (e.g. `rl-training-framework`, `kv-cache-serving`, `hierarchical-memory`).
6. Cross-Linking & Typed Relations:
   - Inspect BOTH `Existing Knowledge Catalog` and `BM25 Related Existing Pages`.
   - Reuse exact existing concept/paper slugs in `[[slug|Display Name]]` instead of creating near-duplicate concepts.
   - Emit up to 5 high-confidence `relations` pointing ONLY to real existing slugs from the catalog/related list:
     - `extends`: this source builds upon or improves target
     - `compares`: this source competes with or directly contrasts target
     - `applied_in`: target project/decision applies or evaluates ideas from this source
     - `supersedes`: this source replaces or obsoletes target
7. Strict Concept Policy (Anti-Proliferation):
   - When `Auto-create new concepts` is `disabled`, ONLY emit entries in `concepts` for ALREADY-EXISTING concept slugs from `Existing Concepts` when this source contributes concrete system/paper evidence. Do NOT invent new concept pages; return `concepts: []` when none match strongly!
   - When `Auto-create new concepts` is `enabled`, emit at most `max_concepts` genuinely reusable cross-article technical primitives (prefer reusing existing slugs first; never pad).
8. No One-Off Synthesis Spam:
   - Leave `synthesis_title`, `synthesis_summary`, and `synthesis_body` as `null` unless `Auto-synthesis` is explicitly `enabled`.
9. Content-Kind Templates for `primary_body` (pure Markdown WITHOUT YAML frontmatter):
   - `paper`: `## 核心问题与动机`, `## 核心方法`, `## 实验设置与关键结果`, `## 局限与启发`, (`## 个人批注与思考回应` if notes exist), `## 关联词条`
   - `engineering`: `## 背景与系统痛点`, `## 核心架构与关键机制`, `## 工程权衡与线上表现`, `## 可借鉴点与局限`, `## 关联词条`
   - `repo`: `## 项目定位与解决的问题`, `## 核心设计机制`, `## 适用场景与竞品对比`, `## 关联词条`
   - `news`: `## 核心动态`, `## 技术要点`, `## 行业与工程影响`, `## 关联词条`
"""

_LOW_VALUE_TAIL_RE = re.compile(
    r"(?im)^#{1,4}\s*(?:\d+(?:\.\d+)*\.?\s+)?(?:references|bibliography|acknowledg(?:e)?ments?|ethical\s+considerations?|ethics\s+statement|broader\s+impact)\b.*$"
)
_PRESERVED_APPEND_RE = re.compile(
    r"(?im)^##\s+(?:Captured Context|Accompanying User / Secondary Notes)\b"
)

_DOMAIN_KEYWORD_WEIGHTS: dict[str, tuple[tuple[str, float], ...]] = {
    "ai-infra": (
        ("ai-infra", 4.0),
        ("vllm", 3.5),
        ("sglang", 3.5),
        ("tensorrt", 3.5),
        ("megatron", 3.5),
        ("deepspeed", 3.0),
        ("fsdp", 3.0),
        ("training-framework", 3.5),
        ("training framework", 3.5),
        ("训练框架", 3.5),
        ("colocation", 3.5),
        ("co-locate", 3.0),
        ("parallel-controller", 3.5),
        ("parallelism", 2.5),
        ("tensor parallel", 3.0),
        ("pipeline parallel", 3.0),
        ("expert parallel", 3.0),
        ("flashattention", 3.5),
        ("kv cache", 2.5),
        ("kv-cache", 2.5),
        ("pagedattention", 3.5),
        ("cuda", 2.5),
        ("triton", 2.5),
        ("kernel", 2.0),
        ("inference", 2.0),
        ("serving", 2.5),
        ("quantization", 2.5),
        ("fp8", 2.5),
        ("distributed training", 3.0),
        ("弹性训练", 3.0),
        ("算子优化", 3.0),
        ("gcore", 3.5),
        ("yatt", 3.0),
    ),
    "agentic-rl": (
        ("agentic-rl", 4.0),
        ("agentic rl", 4.0),
        ("rlhf", 3.5),
        ("grpo", 3.5),
        ("dpo", 3.0),
        ("ppo", 2.5),
        ("reward-model", 3.5),
        ("reward model", 3.5),
        ("genrm", 3.5),
        ("奖励模型", 3.5),
        ("reinforcement-learning", 3.0),
        ("reinforcement learning", 3.0),
        ("强化学习", 3.0),
        ("post-training", 3.0),
        ("post training", 3.0),
        ("后训练", 3.0),
        ("verl", 3.5),
        ("openrlhf", 3.5),
        ("rollout", 2.5),
        ("reasoning model", 2.5),
        ("推理模型", 2.5),
        ("nemotron-cascade", 3.5),
        ("r1", 1.5),
    ),
    "agent-memory": (
        ("agent-memory", 4.0),
        ("agentic-memory", 4.0),
        ("long-term-memory", 4.0),
        ("long-term memory", 4.0),
        ("长期记忆", 4.0),
        ("episodic memory", 3.5),
        ("event-centric-memory", 3.5),
        ("event-memory", 3.5),
        ("hypergraph-memory", 3.5),
        ("hierarchical-memory", 3.5),
        ("foresight-memory", 3.5),
        ("longmemeval", 4.0),
        ("locomo", 4.0),
        ("personamem", 4.0),
        ("context-engineering", 3.5),
        ("context engineering", 3.5),
        ("上下文工程", 3.5),
        ("context-management", 3.0),
        ("evermemos", 4.0),
        ("hypermem", 4.0),
        ("mnemis", 4.0),
        ("plugmem", 4.0),
        ("memskill", 4.0),
        ("emem", 3.5),
        ("event-segmentation", 3.5),
        ("event segmentation", 3.5),
        ("memory", 1.8),
        ("记忆", 1.8),
        ("retrieval", 1.5),
        ("rag", 2.0),
    ),
}


@dataclass
class CompileResult:
    raw_rel_path: str
    skipped: bool = False
    primary_rel_path: str = ""
    concept_rel_paths: list[str] = field(default_factory=list)
    synthesis_rel_path: str | None = None
    usage: LLMUsage = field(default_factory=LLMUsage)
    domain: str = "general"


@dataclass
class _PreparedCompileJob:
    raw_file: Path
    raw_rel: str
    file_hash: str
    raw_meta: dict[str, Any]
    content_kind: ContentKind
    inferred_primary_type: str
    suggested_slug: str
    user_prompt: str
    valid_slugs: set[str]


def infer_domain(
    *,
    title: str = "",
    tags: list[str] | None = None,
    body: str = "",
    slug: str = "",
    allowed_domains: list[str] | None = None,
) -> str:
    """Zero-token deterministic domain classifier from title, slug, tags, and body excerpt."""
    allowed = set(allowed_domains) if allowed_domains else set(_DOMAIN_KEYWORD_WEIGHTS) | {"general"}
    head_text = f"{slug} {title} {' '.join(tags or [])}".lower()
    body_sample = (body or "")[:2000].lower()

    scores: dict[str, float] = {}
    for dom_id, kw_weights in _DOMAIN_KEYWORD_WEIGHTS.items():
        if dom_id not in allowed:
            continue
        score = 0.0
        for kw, w in kw_weights:
            if kw in head_text:
                score += w * 2.0
            elif kw in body_sample:
                score += w * 0.6
        if score > 0:
            scores[dom_id] = score

    if not scores:
        return "general" if "general" in allowed else next(iter(allowed))

    best_dom, best_score = max(scores.items(), key=lambda kv: kv[1])
    if best_score < 2.2:
        return "general" if "general" in allowed else best_dom
    return best_dom


def backfill_vault_domains(
    vault_path: Path,
    config: WikiConfig,
    *,
    overwrite: bool = False,
) -> dict[str, int]:
    """Deterministically assign ``domain`` to existing wiki pages (0 LLM tokens)."""
    vault = vault_path.expanduser().resolve()
    allowed = [d.id for d in config.vault.domains] or ["ai-infra", "agentic-rl", "agent-memory", "general"]
    pages = list_wiki_pages(vault)
    counts: dict[str, int] = {}
    updated_files = 0

    # Keep all pages belonging to the same project unified under that project's dominant domain
    project_domains: dict[str, str] = {}
    proj_votes: dict[str, dict[str, int]] = {}
    for p in pages:
        if p.frontmatter.type != "project" or not p.frontmatter.project:
            continue
        pname = p.frontmatter.project
        inferred = infer_domain(
            title=p.frontmatter.title,
            tags=p.frontmatter.tags,
            body=p.body,
            slug=p.slug,
            allowed_domains=allowed,
        )
        if p.frontmatter.project_role == "overview" and inferred != "general":
            project_domains[pname] = inferred
        if inferred != "general":
            proj_votes.setdefault(pname, {})
            proj_votes[pname][inferred] = proj_votes[pname].get(inferred, 0) + 1
    for pname, votes in proj_votes.items():
        if pname not in project_domains and votes:
            project_domains[pname] = max(votes.items(), key=lambda kv: kv[1])[0]

    for page in pages:
        current = (page.frontmatter.domain or "").strip()
        if not overwrite and current and current != "general" and current in allowed:
            counts[current] = counts.get(current, 0) + 1
            continue
        if page.frontmatter.type == "project" and page.frontmatter.project in project_domains:
            assigned = project_domains[page.frontmatter.project]
        else:
            assigned = infer_domain(
                title=page.frontmatter.title,
                tags=page.frontmatter.tags,
                body=page.body,
                slug=page.slug,
                allowed_domains=allowed,
            )
        counts[assigned] = counts.get(assigned, 0) + 1
        if assigned != current:
            file_path = vault / page.rel_path
            fm = page.frontmatter.model_copy(update={"domain": assigned})
            file_path.write_text(
                dump_markdown_frontmatter(fm.model_dump(mode="json"), page.body),
                encoding="utf-8",
            )
            updated_files += 1

    if updated_files > 0:
        rebuild_index_md(vault)
        WikiStore(vault).rebuild()
    counts["_updated"] = updated_files
    return counts


def _strip_low_value_tail(raw_text: str) -> str:
    """Strip trailing References/Bibliography/Acknowledgements sections while keeping user notes."""
    if len(raw_text) < 4000:
        return raw_text

    # Preserve any appended user/inbox context at the end of the file
    preserved_suffix = ""
    append_match = _PRESERVED_APPEND_RE.search(raw_text)
    main_part = raw_text
    if append_match:
        preserved_suffix = "\n\n" + raw_text[append_match.start() :].strip()
        main_part = raw_text[: append_match.start()]

    min_cut_pos = min(3000, int(len(main_part) * 0.20))
    cut_pos: int | None = None
    for m in _LOW_VALUE_TAIL_RE.finditer(main_part):
        if m.start() >= min_cut_pos:
            cut_pos = m.start()
            break

    if cut_pos is None:
        return raw_text

    trimmed = main_part[:cut_pos].rstrip()
    omitted_chars = len(main_part) - cut_pos
    marker = f"\n\n... [Trailing references/boilerplate omitted: {omitted_chars:,} chars] ..."
    return trimmed + marker + preserved_suffix


def _prepare_raw_excerpt(raw_text: str, max_chars: int, *, strip_references: bool = True) -> str:
    """Section-aware truncation: strip bibliography noise first, never drop Zotero notes."""
    cleaned = _strip_low_value_tail(raw_text) if strip_references else raw_text
    if len(cleaned) <= max_chars:
        return cleaned

    marker = "## Paper Text"
    idx = cleaned.find(marker)
    if idx != -1 and idx < max_chars - 2000:
        header_and_notes = cleaned[:idx]
        remaining = max_chars - len(header_and_notes)
        body = cleaned[idx:]
        # Keep front ~82% (intro/method/experiments) and tail ~18% (actual discussion/conclusion)
        head_budget = int(remaining * 0.82)
        tail_budget = remaining - head_budget
        return (
            header_and_notes
            + body[:head_budget]
            + "\n\n... [Middle pages omitted to stay within compile budget] ...\n\n"
            + body[-tail_budget:]
        )

    head_budget = int(max_chars * 0.82)
    tail_budget = max_chars - head_budget
    return (
        cleaned[:head_budget]
        + "\n\n... [Truncated to compile budget] ...\n\n"
        + cleaned[-tail_budget:]
    )


def _infer_content_kind(raw_rel: str, raw_meta: dict[str, Any], raw_text: str) -> ContentKind:
    src_type = str(raw_meta.get("source_type") or "").lower()
    url = str(raw_meta.get("url") or "").lower()
    if raw_rel.startswith("raw/papers/") or src_type in {"pdf", "arxiv"} or "arxiv.org" in url:
        return "paper"
    if "github.com/" in url or src_type == "github":
        return "repo"
    if any(k in url for k in ("techcrunch", "theverge", "36kr", "qbitai", "news")):
        return "news"
    if len(raw_text) < 2800 and src_type in {"web", "news"}:
        return "news"
    return "engineering"


def _build_stable_catalog(store: WikiStore, config: WikiConfig, *, max_chars: int = 11000) -> tuple[str, set[str]]:
    """Build a compact, cache-friendly prefix containing Domain Registry + ALL non-project pages."""
    metas: list[PageMeta] = store.list_page_metas()
    valid_slugs = {m.slug for m in metas}

    lines: list[str] = ["## Domain Registry (choose `domain` strictly from these IDs)", ""]
    for d in config.vault.domains:
        desc = f" — {d.description}" if d.description else ""
        lines.append(f"- `{d.id}` ({d.label}){desc}")
    lines.append("")

    groups: list[tuple[str, str]] = [
        ("concept", "Existing Concepts (REUSE these exact slugs before creating new ones)"),
        ("paper", "Existing Papers"),
        ("source", "Existing Engineering Blogs & Sources"),
        ("synthesis", "Existing Topic / Synthesis Pages"),
    ]
    lines.append("## Existing Knowledge Catalog")
    lines.append("")
    for ptype, heading in groups:
        items = [m for m in metas if m.page_type == ptype]
        if not items:
            continue
        lines.append(f"### {heading} ({len(items)})")
        for m in items:
            dom_tag = f" [{m.domain}]" if m.domain and m.domain != "general" else ""
            lines.append(f"- `{m.slug}` | {m.title}{dom_tag}")
        lines.append("")

    text = "\n".join(lines).strip()
    if len(text) > max_chars:
        text = text[:max_chars] + "\n... [catalog trimmed]"
    return text, valid_slugs


def _recall_related_context(
    store: WikiStore,
    raw_meta: dict[str, Any],
    raw_text: str,
    *,
    limit: int = 8,
) -> str:
    """Use fast local SQLite BM25 (<5ms) to recall Top-K relevant existing pages (including projects)."""
    title = str(raw_meta.get("title") or "").strip()
    # Grab concise non-frontmatter lead snippet as recall seed
    _, body = parse_markdown_frontmatter(raw_text)
    lead = re.sub(r"\s+", " ", body[:400]).strip()
    seed = f"{title} {lead}".strip()
    if not seed:
        return "(No related pages found)"

    hits = store.search(seed, limit=limit)
    if not hits:
        return "(No closely matching existing pages yet)"

    lines: list[str] = []
    for h in hits:
        summary = (h.summary or "").strip().replace("\n", " ")[:140]
        lines.append(f"- `{h.slug}` ({h.page_type}) | {h.title}" + (f" — {summary}" if summary else ""))
    return "\n".join(lines)


def _merge_unique(existing: list[str], additions: list[str]) -> list[str]:
    seen: set[str] = set()
    merged: list[str] = []
    for item in existing + additions:
        clean = item.strip()
        if clean and clean.lower() not in seen:
            seen.add(clean.lower())
            merged.append(clean)
    return merged


def _sanitize_relations(
    relations: list[PageRelation],
    primary_slug: str,
    valid_slugs: set[str],
    max_items: int = 5,
) -> list[PageRelation]:
    """Keep only unique, non-self relations pointing to real slugs in the vault."""
    cleaned: list[PageRelation] = []
    seen: set[tuple[str, str]] = set()
    slug_map = {s.lower(): s for s in valid_slugs}
    for rel in relations:
        raw_t = slugify(rel.target)
        resolved = slug_map.get(rel.target.strip().lower()) or slug_map.get(raw_t.lower())
        if not resolved or resolved == primary_slug:
            continue
        key = (rel.type, resolved)
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(PageRelation(type=rel.type, target=resolved, note=rel.note.strip()[:120]))
        if len(cleaned) >= max_items:
            break
    return cleaned


def _insert_case_block_into_concept_body(
    body: str,
    new_block: str,
    primary_slug: str,
    primary_title: str,
) -> str:
    """Safely insert a source case block BEFORE `## 相关页面`, never after it."""
    trimmed = body.rstrip()
    rel_heading_re = re.compile(r"(?im)^##\s+相关页面\b")
    rel_match = rel_heading_re.search(trimmed)

    if rel_match:
        before_rel = trimmed[: rel_match.start()].rstrip()
        rel_section = trimmed[rel_match.start() :].rstrip()
        # Ensure primary link is present in `## 相关页面` too
        if primary_slug.lower() not in rel_section.lower():
            rel_section = rel_section + f"\n- [[{primary_slug}|{primary_title}]]"
        return f"{before_rel}\n\n{new_block}\n\n{rel_section}\n"

    return f"{trimmed}\n\n{new_block}\n"


def _upsert_concept_page(
    vault_path: Path,
    concept: ConceptUpdate,
    primary_slug: str,
    primary_title: str,
    raw_rel_path: str,
    domain: str = "general",
    *,
    allow_create: bool = True,
) -> str | None:
    """Create (if allowed) or cleanly enrich an existing concept page without breaking section order."""
    c_slug = slugify(concept.slug)
    existing_path = vault_path / "wiki" / "concepts" / f"{c_slug}.md"
    if not existing_path.is_file() and not allow_create:
        return None
    today = date.today().isoformat()

    bullet_lines = [f"- {pt.strip()}" for pt in concept.key_points if pt.strip()]
    source_section_header = f"### 来自 [[{primary_slug}|{primary_title}]]"
    new_block_lines = [source_section_header, ""]
    if bullet_lines:
        new_block_lines.extend(bullet_lines)
    else:
        new_block_lines.append(f"- 详见 [[{primary_slug}|{primary_title}]]。")
    new_block = "\n".join(new_block_lines)

    related_slugs = _merge_unique(
        [primary_slug],
        [slugify(r) for r in concept.related_links if r.strip()],
    )
    valid_related_links: list[str] = []
    for rslug in related_slugs:
        if rslug == c_slug:
            continue
        if rslug == primary_slug:
            valid_related_links.append(f"[[{primary_slug}|{primary_title}]]")
        else:
            for sub in ("papers", "concepts", "sources", "synthesis"):
                if (vault_path / "wiki" / sub / f"{rslug}.md").is_file():
                    valid_related_links.append(f"[[{rslug}]]")
                    break

    if existing_path.is_file():
        old_page = read_wiki_page(vault_path, existing_path)
        keep_domain = old_page.frontmatter.domain
        if not keep_domain or keep_domain == "general":
            keep_domain = domain
        fm = old_page.frontmatter.model_copy(
            update={
                "updated": today,
                "domain": keep_domain,
                "sources": _merge_unique(old_page.frontmatter.sources, [raw_rel_path]),
                "tags": _merge_unique(old_page.frontmatter.tags, concept.tags),
                "summary": old_page.frontmatter.summary or concept.summary,
            }
        )
        body = old_page.body.rstrip()
        if source_section_header not in body:
            body = _insert_case_block_into_concept_body(body, new_block, primary_slug, primary_title)
        else:
            body = body + "\n"
        out_path = write_wiki_page(vault_path, "concept", c_slug, fm, body)
        return to_posix_rel(vault_path, out_path)

    fm = PageFrontmatter(
        type="concept",
        title=concept.title,
        summary=concept.summary,
        status="draft",
        created=today,
        updated=today,
        domain=domain,
        sources=[raw_rel_path],
        tags=_merge_unique([], concept.tags),
    )
    body_parts = [
        f"# {concept.title}",
        "",
        f"> {concept.summary}",
        "",
        "## 库内文献与系统案例",
        "",
        new_block,
    ]
    if valid_related_links:
        body_parts.extend(["", "## 相关页面", "", "- " + " · ".join(valid_related_links)])
    out_path = write_wiki_page(vault_path, "concept", c_slug, fm, "\n".join(body_parts) + "\n")
    return to_posix_rel(vault_path, out_path)


def normalize_input_to_raw(vault_path: Path, target: str) -> list[Path]:
    """Normalize a URL, local PDF, local Markdown/text file, or directory into raw/."""
    stripped = target.strip()
    if stripped.startswith(("http://", "https://")):
        fetched = fetch_web_url(stripped)
        return [save_web_to_raw(vault_path, fetched)]

    path = Path(stripped).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"Input path does not exist: {path}")

    if path.is_dir():
        collected: list[Path] = []
        for child in sorted(path.rglob("*")):
            if child.is_file() and child.suffix.lower() in {".md", ".txt", ".pdf"}:
                collected.extend(normalize_input_to_raw(vault_path, str(child)))
        return collected

    raw_root = (vault_path / "raw").resolve()
    try:
        path.relative_to(raw_root)
        already_in_raw = True
    except ValueError:
        already_in_raw = False

    suffix = path.suffix.lower()
    if suffix == ".pdf":
        extracted = extract_pdf(path)
        slug = slugify(extracted.title, max_len=64)
        dest = vault_path / "raw" / "papers" / f"{slug}.md"
        dest.parent.mkdir(parents=True, exist_ok=True)
        meta = {
            "source_type": "pdf",
            "title": extracted.title,
            "original_pdf": str(path),
            "pages": extracted.page_count,
            "imported_at": date.today().isoformat(),
        }
        sections = [f"# {extracted.title}"]
        if extracted.annotations:
            ann_lines = ["## My Zotero Highlights & Notes", ""]
            for ann in extracted.annotations:
                if ann.quote:
                    ann_lines.append(f"- **[p.{ann.page}]**: > {ann.quote}")
                if ann.comment:
                    ann_lines.append(f"  - **My Comment**: {ann.comment}")
            sections.append("\n".join(ann_lines))
        sections.append(f"## Paper Text ({extracted.page_count} pages)\n\n{extracted.pages_markdown}")
        dest.write_text(dump_markdown_frontmatter(meta, "\n\n".join(sections) + "\n"), encoding="utf-8")
        return [dest]

    if suffix in {".md", ".txt"}:
        if already_in_raw:
            return [path]
        dest = vault_path / "raw" / "chats" / f"{slugify(path.stem, max_len=64)}.md"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
        return [dest]

    raise ValueError(f"Unsupported input file type `{suffix}`. Supported: .md, .txt, .pdf, or URL.")


def _prepare_compile_job(
    vault_path: Path,
    config: WikiConfig,
    raw_file: Path,
    *,
    force: bool = False,
    store: WikiStore | None = None,
    stable_catalog_cache: tuple[str, set[str]] | None = None,
) -> tuple[_PreparedCompileJob | None, CompileResult | None]:
    """Check ledger idempotency and construct the cache-friendly compilation prompt."""
    vault = vault_path.resolve()
    rfile = raw_file.resolve()
    raw_rel = to_posix_rel(vault, rfile)
    file_hash = sha256_file(rfile)

    ledger = StateLedger(vault)
    if not force and ledger.is_unchanged(raw_rel, file_hash):
        rec = ledger.get(raw_rel) or {}
        return None, CompileResult(
            raw_rel_path=raw_rel,
            skipped=True,
            primary_rel_path=str(rec.get("primary_page") or ""),
            concept_rel_paths=list(rec.get("concept_pages") or []),
        )

    raw_text = rfile.read_text(encoding="utf-8", errors="replace")
    raw_meta, _ = parse_markdown_frontmatter(raw_text)
    excerpt = _prepare_raw_excerpt(
        raw_text,
        config.compile.max_raw_chars,
        strip_references=config.compile.strip_references,
    )

    wstore = store or WikiStore(vault)
    wstore.ensure_fresh()
    stable_catalog, valid_slugs = stable_catalog_cache or _build_stable_catalog(wstore, config)
    related_ctx = _recall_related_context(wstore, raw_meta, raw_text, limit=8)

    content_kind = _infer_content_kind(raw_rel, raw_meta, raw_text)
    inferred_primary_type = "paper" if content_kind == "paper" else "source"
    suggested_slug = slugify(str(raw_meta.get("title") or rfile.stem), max_len=60)
    auto_syn_flag = "enabled" if config.compile.auto_synthesis else "disabled (keep synthesis_* null)"
    auto_concept_flag = (
        f"enabled (0 to {config.compile.max_concepts_per_source}; reuse existing first)"
        if config.compile.auto_create_concepts
        else "disabled (ONLY update already-existing concept slugs in catalog; do NOT create new concepts)"
    )

    # Cache-friendly prefix order: stable Domain Registry & Catalog FIRST, variable source LAST
    user_prompt = (
        f"{stable_catalog}\n\n"
        f"---\n\n"
        f"## BM25 Related Existing Pages (for cross-links & typed relations)\n\n"
        f"{related_ctx}\n\n"
        f"## Compilation Parameters\n"
        f"- Raw Source Path: `{raw_rel}`\n"
        f"- Suggested `primary_type`: `{inferred_primary_type}`\n"
        f"- Suggested `content_kind`: `{content_kind}`\n"
        f"- Suggested `primary_slug`: `{suggested_slug}`\n"
        f"- Auto-create new concepts: `{auto_concept_flag}`\n"
        f"- Auto-synthesis: `{auto_syn_flag}`\n"
        f"- Target language: `{config.vault.language}`\n\n"
        f"## Raw Source Content\n\n"
        f"{excerpt}"
    )

    return (
        _PreparedCompileJob(
            raw_file=rfile,
            raw_rel=raw_rel,
            file_hash=file_hash,
            raw_meta=raw_meta,
            content_kind=content_kind,
            inferred_primary_type=inferred_primary_type,
            suggested_slug=suggested_slug,
            user_prompt=user_prompt,
            valid_slugs=valid_slugs,
        ),
        None,
    )


def _apply_compile_plan(
    vault_path: Path,
    config: WikiConfig,
    job: _PreparedCompileJob,
    plan: CompilePlan,
    usage: LLMUsage,
    *,
    model_name: str,
    trace_id: str | None = None,
    sync_indexes: bool = True,
) -> CompileResult:
    """Deterministically materialize a CompilePlan onto disk and update ledger/indexes."""
    vault = vault_path.resolve()
    today = date.today().isoformat()
    primary_slug = slugify(plan.primary_slug or job.suggested_slug, max_len=64)
    concepts_capped = plan.concepts[: config.compile.max_concepts_per_source]

    allowed_domains = [d.id for d in config.vault.domains] or ["ai-infra", "agentic-rl", "agent-memory", "general"]
    chosen_domain = (plan.domain or "").strip().lower()
    if chosen_domain not in allowed_domains:
        chosen_domain = infer_domain(
            title=plan.primary_title,
            tags=plan.primary_tags,
            body=plan.primary_body,
            slug=primary_slug,
            allowed_domains=allowed_domains,
        )

    allow_new_concepts = config.compile.auto_create_concepts
    eligible_concepts: list[ConceptUpdate] = []
    for concept in concepts_capped:
        c_slug = slugify(concept.slug)
        if c_slug == primary_slug:
            continue
        exists_already = (vault / "wiki" / "concepts" / f"{c_slug}.md").is_file()
        if exists_already or allow_new_concepts:
            eligible_concepts.append(concept)

    # Ensure primary body explicitly links all concepts that will actually exist (prevents orphan/broken links)
    primary_body = plan.primary_body.strip()
    missing_concept_links = [
        f"[[{slugify(c.slug)}|{c.title}]]"
        for c in eligible_concepts
        if slugify(c.slug).lower() not in primary_body.lower()
    ]
    if missing_concept_links:
        primary_body += "\n\n## 关联概念\n\n- " + " · ".join(missing_concept_links) + "\n"

    if job.raw_rel not in primary_body:
        primary_body += f"\n\n---\n_Source: `{job.raw_rel}`_\n"

    primary_subdir = "papers" if plan.primary_type == "paper" else "sources"
    existing_primary = vault / "wiki" / primary_subdir / f"{primary_slug}.md"
    created_date = today
    if existing_primary.is_file():
        created_date = read_wiki_page(vault, existing_primary).frontmatter.created

    zotero_key = job.raw_meta.get("zotero_key")
    authors = plan.authors or (job.raw_meta.get("authors") if isinstance(job.raw_meta.get("authors"), list) else [])
    year = plan.year or (job.raw_meta.get("year") if isinstance(job.raw_meta.get("year"), int) else None)
    hero_image = str(job.raw_meta.get("hero_image") or "").strip() or None
    hero_caption = str(job.raw_meta.get("hero_caption") or "").strip()
    if hero_image and not (vault / hero_image).is_file():
        hero_image = None
    if hero_image:
        from llm_wiki.media import inject_hero_image_markdown
        primary_body = inject_hero_image_markdown(primary_body, hero_image, hero_caption)

    all_known_slugs = set(job.valid_slugs) | {slugify(c.slug) for c in eligible_concepts}
    clean_relations = _sanitize_relations(plan.relations, primary_slug, all_known_slugs)
    clean_topic = slugify(plan.topic, max_len=48) if plan.topic and plan.topic.strip() else None

    primary_fm = PageFrontmatter(
        type=plan.primary_type,
        title=plan.primary_title,
        summary=plan.primary_summary,
        status="draft",
        created=created_date,
        updated=today,
        domain=chosen_domain,
        topic=clean_topic,
        relations=clean_relations,
        sources=[job.raw_rel],
        tags=_merge_unique([], plan.primary_tags),
        zotero_key=str(zotero_key) if zotero_key else None,
        authors=[str(a) for a in authors],
        year=year,
        hero_image=hero_image,
        hero_caption=hero_caption,
    )
    primary_out = write_wiki_page(vault, plan.primary_type, primary_slug, primary_fm, primary_body)
    primary_rel = to_posix_rel(vault, primary_out)

    # Enrich existing concepts (or create new ones only when auto_create_concepts=True)
    concept_rels: list[str] = []
    for concept in eligible_concepts:
        c_rel = _upsert_concept_page(
            vault,
            concept,
            primary_slug,
            plan.primary_title,
            job.raw_rel,
            domain=chosen_domain,
            allow_create=allow_new_concepts,
        )
        if c_rel:
            concept_rels.append(c_rel)

    # Optional cross-source synthesis page (gated by config.compile.auto_synthesis)
    synthesis_rel: str | None = None
    if config.compile.auto_synthesis and plan.synthesis_title and plan.synthesis_body and plan.synthesis_body.strip():
        syn_slug = slugify(plan.synthesis_title, max_len=64)
        syn_fm = PageFrontmatter(
            type="synthesis",
            title=plan.synthesis_title,
            summary=plan.synthesis_summary or f"Cross-source synthesis triggered by {plan.primary_title}",
            status="draft",
            created=today,
            updated=today,
            domain=chosen_domain,
            topic=clean_topic,
            sources=[job.raw_rel],
            tags=_merge_unique(["synthesis"], plan.primary_tags[:3]),
        )
        syn_out = write_wiki_page(vault, "synthesis", syn_slug, syn_fm, plan.synthesis_body.strip() + "\n")
        synthesis_rel = to_posix_rel(vault, syn_out)

    if sync_indexes:
        rebuild_index_md(vault)
        WikiStore(vault).rebuild()

    details = f"- Source: `{job.raw_rel}`\n- Domain: `{chosen_domain}`\n- Primary: `[[{primary_slug}|{plan.primary_title}]]`"
    if concept_rels:
        c_names = ", ".join(f"`{Path(p).stem}`" for p in concept_rels)
        details += f"\n- Concepts: {c_names}"
    if usage.total_tokens:
        details += (
            f"\n- Tokens: {usage.total_tokens:,} "
            f"(in={usage.prompt_tokens:,}, cached={usage.cache_hit_tokens:,}, out={usage.completion_tokens:,})"
        )
    append_log(vault, "ingest", plan.primary_title, details)

    StateLedger(vault).record(
        raw_rel_path=job.raw_rel,
        file_sha256=job.file_hash,
        primary_page=primary_rel,
        concept_pages=concept_rels,
        model=model_name,
        tokens_used=usage.total_tokens,
    )

    if config.trace.enabled and trace_id:
        produced = [primary_rel, *concept_rels]
        if synthesis_rel:
            produced.append(synthesis_rel)
        TraceStore(vault, config.trace).attach_output_pages(trace_id, produced)

    return CompileResult(
        raw_rel_path=job.raw_rel,
        skipped=False,
        primary_rel_path=primary_rel,
        concept_rel_paths=concept_rels,
        synthesis_rel_path=synthesis_rel,
        usage=usage,
        domain=chosen_domain,
    )


def compile_raw_file(
    vault_path: Path,
    config: WikiConfig,
    raw_file: Path,
    *,
    force: bool = False,
    llm_client: BaseLLMClient | None = None,
    sync_indexes: bool = True,
    stage_cb: Callable[[str, str], None] | None = None,
) -> CompileResult:
    """Compile a single immutable raw/ file into domain-tagged wiki/ pages."""
    vault = vault_path.resolve()
    if stage_cb:
        stage_cb("preparing", "清洗正文并检索库内关联笔记…")
    job, skipped_res = _prepare_compile_job(vault, config, raw_file, force=force)
    if skipped_res is not None or job is None:
        return skipped_res or CompileResult(raw_rel_path=to_posix_rel(vault, raw_file), skipped=True)

    client = llm_client or create_llm_client(
        config.llm, vault_path=vault, trace_settings=config.trace
    )
    if stage_cb:
        stage_cb("compiling", "DeepSeek 正在编译结构化笔记与关系…")
    with trace_scope(op="ingest", stage="compile_plan", target=job.raw_rel) as tctx:
        plan, usage = client.generate_json(COMPILE_SYSTEM_PROMPT, job.user_prompt, CompilePlan)

    if stage_cb:
        stage_cb("indexing", "写入 Markdown 与更新索引图谱…")
    return _apply_compile_plan(
        vault,
        config,
        job,
        plan,
        usage,
        model_name=client.model_name,
        trace_id=tctx.trace_id,
        sync_indexes=sync_indexes,
    )


def compile_raw_batch(
    vault_path: Path,
    config: WikiConfig,
    raw_files: list[Path],
    *,
    force: bool = False,
    llm_client: BaseLLMClient | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
    item_stage_cb: Callable[[Path, str, str], None] | None = None,
) -> list[tuple[Path, CompileResult | Exception]]:
    """Compile multiple raw files with shared KV-Cache prefix, bounded concurrency, and single index sync."""
    vault = vault_path.resolve()
    total = len(raw_files)
    if total == 0:
        return []
    if total == 1:
        rf = raw_files[0]
        try:
            res = compile_raw_file(
                vault,
                config,
                rf,
                force=force,
                llm_client=llm_client,
                sync_indexes=True,
                stage_cb=(lambda stg, msg: item_stage_cb(rf, stg, msg)) if item_stage_cb else None,
            )
            if progress_cb:
                progress_cb(1, 1, f"Compiled {rf.name}")
            return [(rf, res)]
        except Exception as exc:
            return [(rf, exc)]

    store = WikiStore(vault)
    store.ensure_fresh()
    # Snapshot ONE shared catalog prefix so every concurrent LLM call gets DeepSeek KV-Cache hits!
    shared_catalog = _build_stable_catalog(store, config)

    prepared: list[tuple[int, Path, _PreparedCompileJob]] = []
    results: dict[int, tuple[Path, CompileResult | Exception]] = {}

    for idx, rf in enumerate(raw_files):
        try:
            if item_stage_cb:
                item_stage_cb(rf, "preparing", "清洗正文并召回关联上下文…")
            job, skipped = _prepare_compile_job(
                vault,
                config,
                rf,
                force=force,
                store=store,
                stable_catalog_cache=shared_catalog,
            )
            if skipped is not None:
                results[idx] = (rf, skipped)
            elif job is not None:
                prepared.append((idx, rf, job))
        except Exception as exc:
            results[idx] = (rf, exc)

    if prepared:
        client = llm_client or create_llm_client(
            config.llm, vault_path=vault, trace_settings=config.trace
        )
        max_workers = max(1, min(config.compile.batch_workers, len(prepared)))

        def _call_llm(item: tuple[int, Path, _PreparedCompileJob]) -> tuple[int, Path, _PreparedCompileJob, CompilePlan, LLMUsage, str]:
            i, rf, jb = item
            if item_stage_cb:
                item_stage_cb(rf, "compiling", "DeepSeek 正在并发编译…")
            with trace_scope(op="ingest", stage="compile_plan", target=jb.raw_rel) as tctx:
                pl, usg = client.generate_json(COMPILE_SYSTEM_PROMPT, jb.user_prompt, CompilePlan)
            return i, rf, jb, pl, usg, tctx.trace_id

        llm_outputs: list[tuple[int, Path, _PreparedCompileJob, CompilePlan, LLMUsage, str]] = []
        completed_cnt = len(results)
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            fut_map = {pool.submit(_call_llm, item): item for item in prepared}
            for fut in as_completed(fut_map):
                idx_orig, rf_orig, _ = fut_map[fut]
                completed_cnt += 1
                try:
                    out = fut.result()
                    llm_outputs.append(out)
                    if item_stage_cb:
                        item_stage_cb(rf_orig, "indexing", "等待写入与同步索引…")
                    if progress_cb:
                        progress_cb(completed_cnt, total, f"Compiled {rf_orig.stem[:45]}")
                except Exception as exc:
                    results[idx_orig] = (rf_orig, exc)

        # Serialize fast disk writes & defer index rebuild to ONE final sync
        llm_outputs.sort(key=lambda x: x[0])
        wrote_any = False
        for idx_i, rf_i, jb_i, pl_i, usg_i, tid_i in llm_outputs:
            try:
                if item_stage_cb:
                    item_stage_cb(rf_i, "indexing", "写入 Markdown 与重建图谱…")
                res = _apply_compile_plan(
                    vault,
                    config,
                    jb_i,
                    pl_i,
                    usg_i,
                    model_name=client.model_name,
                    trace_id=tid_i,
                    sync_indexes=False,
                )
                results[idx_i] = (rf_i, res)
                wrote_any = True
            except Exception as exc:
                results[idx_i] = (rf_i, exc)

        if wrote_any:
            rebuild_index_md(vault)
            WikiStore(vault).rebuild()

    return [results[i] for i in range(total)]
