"""Two-stage incremental LLM Wiki compiler (SHA-256 deduplication + safe page updates)."""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from llm_wiki.config import WikiConfig
from llm_wiki.importers.pdf import extract_pdf
from llm_wiki.importers.web import fetch_web_url, save_web_to_raw
from llm_wiki.llm import create_llm_client
from llm_wiki.llm.base import BaseLLMClient
from llm_wiki.models import CompilePlan, ConceptUpdate, LLMUsage, PageFrontmatter
from llm_wiki.store import StateLedger, WikiStore, sha256_file
from llm_wiki.tracing import TraceStore, trace_scope
from llm_wiki.vault import (
    append_log,
    dump_markdown_frontmatter,
    parse_markdown_frontmatter,
    read_wiki_page,
    rebuild_index_md,
    slugify,
    to_posix_rel,
    write_wiki_page,
)

COMPILE_SYSTEM_PROMPT = """You are a precise, disciplined personal LLM Wiki compiler.
Your job is to compile ONE immutable raw source (academic paper, AI chat/research note, or web article) into clean, high-signal Obsidian Markdown wiki entries.

Strict Rules:
1. Language: Write concise, crystal-clear Chinese (preserving standard English technical terms, model names, dataset names, and acronyms).
2. Human Priority: If the raw source contains `## My Zotero Highlights & Notes`, treat those highlights, comments, and notes as the user's HIGHEST-PRIORITY focus. Explicitly incorporate and address them in a dedicated section (e.g. `## 个人批注与思考回应`) of the compiled page.
3. Grounding & Citations: Never fabricate metrics, equations, or claims. Cite page markers like `[p.3]` when present in the raw text, and reference the source path cleanly.
4. Conciseness (Anti-Bloat): Summarize tightly with tables and bullet points; the compiled page must be MUCH more compact than the raw paper.
5. Cross-Linking: Inspect the provided `Current wiki/index.md` carefully. Reuse exact existing concept/paper slugs in `[[slug|Display Name]]` whenever relevant instead of creating near-duplicate concept pages!
6. Concept Budget: Emit ONLY up to the requested maximum number of genuinely reusable cross-paper concepts (skip trivial terms). For concepts that already exist in `index.md`, reuse their exact `slug` so we enrich them incrementally.
7. Format of `primary_body`: Pure Markdown body WITHOUT YAML frontmatter. For academic papers (`primary_type="paper"`), include structured sections:
   - `## 核心问题与动机`
   - `## 核心方法`
   - `## 实验设置与关键结果`
   - `## 局限与启发`
   - `## 个人批注与思考回应` (whenever Zotero highlights/notes are present)
   - `## 关联词条` (linking related `[[slug|Title]]`)
"""


@dataclass
class CompileResult:
    raw_rel_path: str
    skipped: bool = False
    primary_rel_path: str = ""
    concept_rel_paths: list[str] = field(default_factory=list)
    synthesis_rel_path: str | None = None
    usage: LLMUsage = field(default_factory=LLMUsage)


def _prepare_raw_excerpt(raw_text: str, max_chars: int) -> str:
    """Truncate very long raw papers while NEVER dropping abstract or Zotero highlights/notes."""
    if len(raw_text) <= max_chars:
        return raw_text

    marker = "## Paper Text"
    idx = raw_text.find(marker)
    if idx != -1 and idx < max_chars - 2000:
        header_and_notes = raw_text[:idx]
        remaining = max_chars - len(header_and_notes)
        body = raw_text[idx:]
        # Keep front ~75% (intro/method/experiments) and tail ~25% (discussion/conclusion)
        head_budget = int(remaining * 0.75)
        tail_budget = remaining - head_budget
        return (
            header_and_notes
            + body[:head_budget]
            + "\n\n... [Middle pages omitted to stay within compile budget] ...\n\n"
            + body[-tail_budget:]
        )

    head_budget = int(max_chars * 0.8)
    tail_budget = max_chars - head_budget
    return (
        raw_text[:head_budget]
        + "\n\n... [Truncated to compile budget] ...\n\n"
        + raw_text[-tail_budget:]
    )


def _merge_unique(existing: list[str], additions: list[str]) -> list[str]:
    seen: set[str] = set()
    merged: list[str] = []
    for item in existing + additions:
        clean = item.strip()
        if clean and clean.lower() not in seen:
            seen.add(clean.lower())
            merged.append(clean)
    return merged


def _upsert_concept_page(
    vault_path: Path,
    concept: ConceptUpdate,
    primary_slug: str,
    primary_title: str,
    raw_rel_path: str,
) -> str:
    """Create a new concept page or incrementally enrich an existing one without clobbering."""
    c_slug = slugify(concept.slug)
    existing_path = vault_path / "wiki" / "concepts" / f"{c_slug}.md"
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
    # Only render links to pages that exist or are the primary page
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
        fm = old_page.frontmatter.model_copy(
            update={
                "updated": today,
                "sources": _merge_unique(old_page.frontmatter.sources, [raw_rel_path]),
                "tags": _merge_unique(old_page.frontmatter.tags, concept.tags),
                "summary": old_page.frontmatter.summary or concept.summary,
            }
        )
        body = old_page.body.rstrip()
        if source_section_header not in body:
            body = f"{body}\n\n{new_block}\n"
        out_path = write_wiki_page(vault_path, "concept", c_slug, fm, body)
        return to_posix_rel(vault_path, out_path)

    fm = PageFrontmatter(
        type="concept",
        title=concept.title,
        summary=concept.summary,
        status="draft",
        created=today,
        updated=today,
        sources=[raw_rel_path],
        tags=_merge_unique([], concept.tags),
    )
    body_parts = [
        f"# {concept.title}",
        "",
        f"> {concept.summary}",
        "",
        "## 核心要点与多源演进",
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

    # Check if file is already inside vault/raw/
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


def compile_raw_file(
    vault_path: Path,
    config: WikiConfig,
    raw_file: Path,
    *,
    force: bool = False,
    llm_client: BaseLLMClient | None = None,
) -> CompileResult:
    """Run two-stage incremental compilation from a single immutable raw/ file into wiki/."""
    vault_path = vault_path.resolve()
    raw_file = raw_file.resolve()
    raw_rel = to_posix_rel(vault_path, raw_file)
    file_hash = sha256_file(raw_file)

    ledger = StateLedger(vault_path)
    if not force and ledger.is_unchanged(raw_rel, file_hash):
        rec = ledger.get(raw_rel) or {}
        return CompileResult(
            raw_rel_path=raw_rel,
            skipped=True,
            primary_rel_path=str(rec.get("primary_page") or ""),
            concept_rel_paths=list(rec.get("concept_pages") or []),
        )

    raw_text = raw_file.read_text(encoding="utf-8", errors="replace")
    raw_meta, _ = parse_markdown_frontmatter(raw_text)
    excerpt = _prepare_raw_excerpt(raw_text, config.compile.max_raw_chars)

    index_path = vault_path / "wiki" / "index.md"
    index_text = index_path.read_text(encoding="utf-8") if index_path.is_file() else "(Empty index)"
    # Keep index snippet bounded for prompt hygiene
    if len(index_text) > 12000:
        index_text = index_text[:12000] + "\n... [index truncated]"

    inferred_primary_type = "paper" if raw_rel.startswith("raw/papers/") else "source"
    suggested_slug = slugify(str(raw_meta.get("title") or raw_file.stem), max_len=60)

    user_prompt = (
        f"## Current `wiki/index.md` (reuse existing slugs for cross-linking)\n\n"
        f"{index_text}\n\n"
        f"---\n\n"
        f"## Compilation Parameters\n"
        f"- Raw Source Path: `{raw_rel}`\n"
        f"- Suggested `primary_type`: `{inferred_primary_type}`\n"
        f"- Suggested `primary_slug`: `{suggested_slug}`\n"
        f"- Max concepts to output: `{config.compile.max_concepts_per_source}`\n"
        f"- Target language: `{config.vault.language}`\n\n"
        f"## Raw Source Content\n\n"
        f"{excerpt}"
    )

    client = llm_client or create_llm_client(
        config.llm, vault_path=vault_path, trace_settings=config.trace
    )
    with trace_scope(op="ingest", stage="compile_plan", target=raw_rel) as tctx:
        plan, usage = client.generate_json(COMPILE_SYSTEM_PROMPT, user_prompt, CompilePlan)

    today = date.today().isoformat()
    primary_slug = slugify(plan.primary_slug or suggested_slug, max_len=64)
    concepts_capped = plan.concepts[: config.compile.max_concepts_per_source]

    # Ensure primary body explicitly links all generated/updated concepts (prevents orphan concepts)
    primary_body = plan.primary_body.strip()
    missing_concept_links = [
        f"[[{slugify(c.slug)}|{c.title}]]"
        for c in concepts_capped
        if slugify(c.slug).lower() not in primary_body.lower()
    ]
    if missing_concept_links:
        primary_body += "\n\n## 关联概念\n\n- " + " · ".join(missing_concept_links) + "\n"

    # Append explicit provenance line
    if raw_rel not in primary_body:
        primary_body += f"\n\n---\n_Source: `{raw_rel}`_\n"

    # Preserve created date if updating an existing page
    primary_subdir = "papers" if plan.primary_type == "paper" else "sources"
    existing_primary = vault_path / "wiki" / primary_subdir / f"{primary_slug}.md"
    created_date = today
    if existing_primary.is_file():
        created_date = read_wiki_page(vault_path, existing_primary).frontmatter.created

    zotero_key = raw_meta.get("zotero_key")
    authors = plan.authors or (raw_meta.get("authors") if isinstance(raw_meta.get("authors"), list) else [])
    year = plan.year or (raw_meta.get("year") if isinstance(raw_meta.get("year"), int) else None)

    primary_fm = PageFrontmatter(
        type=plan.primary_type,
        title=plan.primary_title,
        summary=plan.primary_summary,
        status="draft",
        created=created_date,
        updated=today,
        sources=[raw_rel],
        tags=_merge_unique([], plan.primary_tags),
        zotero_key=str(zotero_key) if zotero_key else None,
        authors=[str(a) for a in authors],
        year=year,
    )
    primary_out = write_wiki_page(vault_path, plan.primary_type, primary_slug, primary_fm, primary_body)
    primary_rel = to_posix_rel(vault_path, primary_out)

    # Stage 2b: Create or incrementally enrich concept pages
    concept_rels: list[str] = []
    for concept in concepts_capped:
        if slugify(concept.slug) == primary_slug:
            continue
        c_rel = _upsert_concept_page(vault_path, concept, primary_slug, plan.primary_title, raw_rel)
        concept_rels.append(c_rel)

    # Optional cross-source synthesis page
    synthesis_rel: str | None = None
    if plan.synthesis_title and plan.synthesis_body and plan.synthesis_body.strip():
        syn_slug = slugify(plan.synthesis_title, max_len=64)
        syn_fm = PageFrontmatter(
            type="synthesis",
            title=plan.synthesis_title,
            summary=plan.synthesis_summary or f"Cross-source synthesis triggered by {plan.primary_title}",
            status="draft",
            created=today,
            updated=today,
            sources=[raw_rel],
            tags=_merge_unique(["synthesis"], plan.primary_tags[:3]),
        )
        syn_out = write_wiki_page(vault_path, "synthesis", syn_slug, syn_fm, plan.synthesis_body.strip() + "\n")
        synthesis_rel = to_posix_rel(vault_path, syn_out)

    # Deterministic post-compile sync
    rebuild_index_md(vault_path)
    WikiStore(vault_path).rebuild()

    details = f"- Source: `{raw_rel}`\n- Primary: `[[{primary_slug}|{plan.primary_title}]]`"
    if concept_rels:
        c_names = ", ".join(f"`{Path(p).stem}`" for p in concept_rels)
        details += f"\n- Concepts: {c_names}"
    if usage.total_tokens:
        details += f"\n- Tokens: {usage.total_tokens:,} (in={usage.prompt_tokens:,}, out={usage.completion_tokens:,})"
    append_log(vault_path, "ingest", plan.primary_title, details)

    ledger.record(
        raw_rel_path=raw_rel,
        file_sha256=file_hash,
        primary_page=primary_rel,
        concept_pages=concept_rels,
        model=client.model_name,
        tokens_used=usage.total_tokens,
    )

    if config.trace.enabled:
        produced = [primary_rel, *concept_rels]
        if synthesis_rel:
            produced.append(synthesis_rel)
        TraceStore(vault_path, config.trace).attach_output_pages(tctx.trace_id, produced)

    return CompileResult(
        raw_rel_path=raw_rel,
        skipped=False,
        primary_rel_path=primary_rel,
        concept_rel_paths=concept_rels,
        synthesis_rel_path=synthesis_rel,
        usage=usage,
    )
