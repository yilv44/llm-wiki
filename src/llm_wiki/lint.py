"""Deterministic health checks (and optional LLM semantic check) for the vault."""

from __future__ import annotations

from pathlib import Path

from llm_wiki.models import LintIssue, LintReport
from llm_wiki.store import StateLedger, sha256_file
from llm_wiki.vault import (
    WIKI_SUBDIRS,
    extract_wikilinks,
    list_raw_files,
    list_wiki_pages,
    parse_markdown_frontmatter,
    slugify,
    to_posix_rel,
)


def run_deterministic_lint(vault_path: Path) -> LintReport:
    """Run zero-LLM deterministic checks across wiki/ and raw/."""
    vault_path = vault_path.resolve()
    issues: list[LintIssue] = []

    raw_files = list_raw_files(vault_path)
    raw_chars = 0
    raw_rel_set: set[str] = set()
    for rf in raw_files:
        rel = to_posix_rel(vault_path, rf)
        raw_rel_set.add(rel)
        if rf.suffix.lower() in {".md", ".txt", ".json"}:
            raw_chars += len(rf.read_text(encoding="utf-8", errors="replace"))

    # 1. Inspect raw frontmatter before Pydantic fallback masks missing fields
    wiki_dir = vault_path / "wiki"
    md_files_to_check: list[Path] = []
    for sub in ("papers", "concepts", "sources", "synthesis"):
        sub_dir = wiki_dir / sub
        if sub_dir.is_dir():
            md_files_to_check.extend(sorted(sub_dir.glob("*.md")))
    projects_dir = wiki_dir / "projects"
    if projects_dir.is_dir():
        md_files_to_check.extend(sorted(p for p in projects_dir.rglob("*.md") if not p.name.startswith(".")))

    for md_file in md_files_to_check:
        rel = to_posix_rel(vault_path, md_file)
        text = md_file.read_text(encoding="utf-8", errors="replace")
        meta, _ = parse_markdown_frontmatter(text)
        if not meta:
            issues.append(
                LintIssue(
                    severity="error",
                    code="MISSING_FRONTMATTER",
                    path=rel,
                    message="Page is missing YAML frontmatter.",
                )
            )
            continue
        for required_key in ("type", "title"):
            if not meta.get(required_key):
                issues.append(
                    LintIssue(
                        severity="error",
                        code="INVALID_FRONTMATTER",
                        path=rel,
                        message=f"Frontmatter missing required field `{required_key}`.",
                    )
                )
        if meta.get("type") in {"paper", "source"} and not meta.get("sources"):
            issues.append(
                LintIssue(
                    severity="warn",
                    code="MISSING_SOURCE_REF",
                    path=rel,
                    message="Paper/source page has no `sources` provenance entries.",
                )
            )

    pages = list_wiki_pages(vault_path)
    wiki_chars = sum(p.char_count for p in pages)

    # Lookup tables for link resolution
    slug_set = {p.slug.lower() for p in pages}
    title_to_slug = {p.frontmatter.title.strip().lower(): p.slug.lower() for p in pages}
    slugified_title_to_slug = {slugify(p.frontmatter.title).lower(): p.slug.lower() for p in pages}
    raw_stem_set = {rf.stem.lower() for rf in raw_files}
    in_degree: dict[str, int] = {p.slug.lower(): 0 for p in pages}

    # 2. Check sources existence and broken wikilinks
    for page in pages:
        for src in page.frontmatter.sources:
            src_clean = src.split("#", 1)[0].replace("\\", "/").lstrip("/")
            if not (vault_path / src_clean).is_file():
                issues.append(
                    LintIssue(
                        severity="error",
                        code="MISSING_SOURCE_FILE",
                        path=page.rel_path,
                        message=f"Referenced source file does not exist: `{src_clean}`.",
                    )
                )

        for target in page.wikilinks:
            t_norm = target.replace("\\", "/")
            t_base = t_norm.split("/")[-1]
            resolved = (
                (t_norm.lower() if t_norm.lower() in slug_set else None)
                or (t_base.lower() if t_base.lower() in slug_set else None)
                or title_to_slug.get(t_base.lower())
                or slugified_title_to_slug.get(slugify(t_base).lower())
            )
            if resolved:
                if resolved != page.slug.lower():
                    in_degree[resolved] = in_degree.get(resolved, 0) + 1
                continue
            # Also allow valid links pointing to raw/ files or wiki/index/log
            if (
                t_norm.lower() in {"index", "log", "wiki/index", "wiki/log"}
                or t_base.lower() in raw_stem_set
                or (vault_path / f"{t_norm}.md").is_file()
                or (vault_path / t_norm).is_file()
            ):
                continue
            issues.append(
                LintIssue(
                    severity="error",
                    code="BROKEN_WIKILINK",
                    path=page.rel_path,
                    message=f"Broken wikilink `[[{target}]]` (target page not found).",
                )
            )

    # 3. Orphan pages (only meaningful when vault has >= 2 pages; synthesis & project entry pages are top-level views)
    if len(pages) >= 2:
        for page in pages:
            if page.frontmatter.type == "synthesis":
                continue
            if page.frontmatter.type == "project" and page.frontmatter.project_role in {"overview", "timeline"}:
                continue
            if in_degree.get(page.slug.lower(), 0) == 0:
                issues.append(
                    LintIssue(
                        severity="warn",
                        code="ORPHAN_PAGE",
                        path=page.rel_path,
                        message="Page has 0 incoming `[[wikilinks]]` from other wiki pages.",
                    )
                )

    # 4. Check wiki/index.md coverage
    index_path = wiki_dir / "index.md"
    if not index_path.is_file():
        issues.append(
            LintIssue(
                severity="error",
                code="MISSING_INDEX",
                path="wiki/index.md",
                message="`wiki/index.md` is missing.",
            )
        )
    else:
        index_links = {t.lower() for t in extract_wikilinks(index_path.read_text(encoding="utf-8"))}
        for page in pages:
            if page.slug.lower() not in index_links:
                issues.append(
                    LintIssue(
                        severity="warn",
                        code="INDEX_DRIFT",
                        path=page.rel_path,
                        message=f"Page `[[{page.slug}]]` is not listed in `wiki/index.md`.",
                    )
                )

    # 5. Check raw/ hash integrity against state ledger
    ledger = StateLedger(vault_path)
    for raw_rel, rec in ledger.data.items():
        raw_full = vault_path / raw_rel
        if not raw_full.is_file():
            issues.append(
                LintIssue(
                    severity="warn",
                    code="RAW_MISSING",
                    path=raw_rel,
                    message="Previously ingested raw file was deleted or moved.",
                )
            )
            continue
        current_hash = sha256_file(raw_full)
        if rec.get("sha256") and current_hash != rec["sha256"]:
            issues.append(
                LintIssue(
                    severity="warn",
                    code="RAW_MODIFIED",
                    path=raw_rel,
                    message="Raw file hash changed since last compile (needs re-ingest or accidental edit).",
                )
            )

    # 6. Bloat ratio check (wiki size vs raw size)
    bloat_ratio = round(wiki_chars / raw_chars, 3) if raw_chars > 0 else 0.0
    if raw_chars > 2000 and bloat_ratio > 1.0:
        issues.append(
            LintIssue(
                severity="warn",
                code="BLOAT_RATIO",
                path="wiki/",
                message=(
                    f"Compiled wiki ({wiki_chars:,} chars) exceeds raw corpus ({raw_chars:,} chars), "
                    f"ratio={bloat_ratio:.2f}x. Consider tightening summaries."
                ),
            )
        )

    return LintReport(
        total_pages=len(pages),
        total_raw=len(raw_files),
        wiki_chars=wiki_chars,
        raw_chars=raw_chars,
        bloat_ratio=bloat_ratio,
        issues=issues,
    )
