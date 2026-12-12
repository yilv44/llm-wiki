"""Vault filesystem operations, frontmatter I/O, deterministic index.md, and AGENTS.md."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from llm_wiki.config import DEFAULT_ZOTERO_DIR, WikiConfig, save_config
from llm_wiki.models import DIR_TO_PAGE_TYPE, PAGE_TYPE_TO_DIR, PageFrontmatter, PageType, WikiPage

RAW_SUBDIRS = ("papers", "chats", "web", "projects")
WIKI_SUBDIRS = ("papers", "concepts", "sources", "synthesis", "projects")

_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`]+`")
_WIKILINK_RE = re.compile(r"\[\[([^\[\]]+)\]\]")
_FRONTMATTER_RE = re.compile(r"\A---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|\Z)", re.DOTALL)

AGENTS_MD_TEMPLATE = """# AGENTS.md — Personal LLM Wiki Rules

This folder is a local-first **LLM Wiki** (Obsidian-compatible Markdown + Git).

## Hard Boundaries
1. **`raw/` is strictly READ-ONLY.** Never edit, rewrite, or delete files inside `raw/`.
2. **`wiki/` is the compiled knowledge layer.** Every major claim should cite its `raw/` source (and page number `[p.N]` for papers).
3. **Human highlights & notes have top priority.** When `raw/papers/` contains a `## My Zotero Highlights & Notes` section, preserve and address those personal observations.
4. **Always orient via `wiki/index.md` first** before scanning individual files. Load only 2–5 relevant pages per question.

## Directory Layout
- `raw/papers/` — Immutable normalized papers (metadata + Zotero highlights/notes + paginated text)
- `raw/chats/` — Immutable AI chat exports / Deep Research reports / `wiki clip` captures
- `raw/web/` — Immutable cleaned web articles & GitHub READMEs
- `wiki/index.md` — Deterministic table of contents (auto-maintained; read first)
- `wiki/log.md` — Append-only operation timeline
- `wiki/papers/` — Compiled paper cards
- `wiki/concepts/` — Cross-source concept & method pages
- `wiki/sources/` — Non-paper single-source summaries
- `wiki/synthesis/` — Cross-source comparisons & saved query syntheses

## Common CLI Commands
- `wiki zotero list` / `wiki zotero import --recent 3`
- `wiki ingest <file-or-url>`
- `wiki clip --title "<title>" --compile`
- `wiki query "<question>" [--save]`
- `wiki pack "<topic>"` (copy context bundle to clipboard for web GPT/Gemini/Claude)
- `wiki lint` (deterministic health check)
- `wiki mcp` (3-tool read-only MCP server)
"""

VAULT_GITIGNORE = """# Disposable derived index & secrets
.wiki/
.env
.env.local

# Obsidian workspace noise
.obsidian/workspace.json
.obsidian/workspace-mobile.json
.obsidian/cache

# OS noise
.DS_Store
Thumbs.db
"""


def slugify(text: str, max_len: int = 70) -> str:
    """Convert a title into a clean, Windows-safe, Obsidian-friendly slug."""
    cleaned = text.strip().lower()
    # Strip Windows-forbidden characters and markdown punctuation
    cleaned = re.sub(r'[<>:"/\\|?*\[\]#^`~(){},.;!@\$%&+=]+', " ", cleaned)
    # Collapse spaces/underscores/hyphens into single hyphen
    cleaned = re.sub(r"[\s_\-]+", "-", cleaned).strip("-")
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip("-")
    return cleaned or "untitled"


def to_posix_rel(vault_path: Path, path: Path) -> str:
    return path.resolve().relative_to(vault_path.resolve()).as_posix()


def parse_markdown_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Split YAML frontmatter and Markdown body."""
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}, text
    raw_yaml = match.group(1)
    body = text[match.end() :]
    parsed = yaml.safe_load(raw_yaml)
    if not isinstance(parsed, dict):
        return {}, body
    return parsed, body


def dump_markdown_frontmatter(meta: dict[str, Any], body: str) -> str:
    """Serialize frontmatter dict and body into UTF-8 Markdown."""
    clean_meta = {k: v for k, v in meta.items() if v is not None and v != []}
    yaml_text = yaml.safe_dump(
        clean_meta,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
        width=100,
    ).strip()
    body_clean = body.lstrip("\r\n")
    return f"---\n{yaml_text}\n---\n\n{body_clean.rstrip()}\n"


def extract_wikilinks(markdown_text: str) -> list[str]:
    """Extract normalized Obsidian [[wikilink]] targets, ignoring code blocks."""
    stripped = _FENCE_RE.sub("", markdown_text)
    stripped = _INLINE_CODE_RE.sub("", stripped)
    targets: list[str] = []
    seen: set[str] = set()
    for raw_match in _WIKILINK_RE.findall(stripped):
        # Support Obsidian Markdown-table escaped aliases: [[target\|alias]]
        target = raw_match.split("|", 1)[0].rstrip("\\").split("#", 1)[0].strip()
        if not target:
            continue
        if target.lower().endswith(".md"):
            target = target[:-3]
        key = target.lower()
        if key not in seen:
            seen.add(key)
            targets.append(target)
    return targets


def assert_under_dir(base_dir: Path, target_path: Path) -> Path:
    """Ensure target_path resolves strictly inside base_dir (write-permission guard)."""
    resolved_base = base_dir.resolve()
    resolved_target = target_path.resolve()
    try:
        resolved_target.relative_to(resolved_base)
    except ValueError as exc:
        raise ValueError(
            f"Refusing to access path outside `{resolved_base}`: `{resolved_target}`"
        ) from exc
    return resolved_target


def init_vault(
    vault_path: Path,
    *,
    provider: str = "deepseek",
    zotero_dir: str = DEFAULT_ZOTERO_DIR,
    vault_name: str = "My Personal LLM Wiki",
    force: bool = False,
) -> WikiConfig:
    """Initialize the local-first LLM Wiki vault directory layout."""
    vault_path = vault_path.expanduser().resolve()
    vault_path.mkdir(parents=True, exist_ok=True)

    for sub in RAW_SUBDIRS:
        (vault_path / "raw" / sub).mkdir(parents=True, exist_ok=True)
    for sub in WIKI_SUBDIRS:
        (vault_path / "wiki" / sub).mkdir(parents=True, exist_ok=True)
    (vault_path / ".wiki").mkdir(parents=True, exist_ok=True)

    config = WikiConfig.with_preset(
        provider=provider,  # type: ignore[arg-type]
        zotero_dir=zotero_dir,
        vault_name=vault_name,
    )
    config_file = vault_path / "wiki.toml"
    if force or not config_file.is_file():
        save_config(vault_path, config)

    agents_file = vault_path / "AGENTS.md"
    if force or not agents_file.is_file():
        agents_file.write_text(AGENTS_MD_TEMPLATE.strip() + "\n", encoding="utf-8")

    gitignore_file = vault_path / ".gitignore"
    if force or not gitignore_file.is_file():
        gitignore_file.write_text(VAULT_GITIGNORE.strip() + "\n", encoding="utf-8")

    log_file = vault_path / "wiki" / "log.md"
    if not log_file.is_file():
        log_file.write_text("# Wiki Operation Log\n\n", encoding="utf-8")
        append_log(vault_path, "init", vault_name, "Initialized vault structure.")

    rebuild_index_md(vault_path)
    return config


def read_wiki_page(vault_path: Path, file_path: Path) -> WikiPage:
    """Parse a compiled wiki Markdown file into a WikiPage model."""
    text = file_path.read_text(encoding="utf-8")
    meta_dict, body = parse_markdown_frontmatter(text)
    subdir = file_path.parent.name
    rel = to_posix_rel(vault_path, file_path)
    if rel.startswith("wiki/projects/"):
        inferred_type: PageType = "project"
    else:
        inferred_type = DIR_TO_PAGE_TYPE.get(subdir, "source")

    if "type" not in meta_dict:
        meta_dict["type"] = inferred_type
    if "title" not in meta_dict:
        # Fallback to first H1 or filename stem
        h1 = re.search(r"^#\s+(.+)$", body, re.MULTILINE)
        meta_dict["title"] = h1.group(1).strip() if h1 else file_path.stem
    if isinstance(meta_dict.get("sources"), str):
        meta_dict["sources"] = [meta_dict["sources"]]
    if isinstance(meta_dict.get("tags"), str):
        meta_dict["tags"] = [t.strip() for t in meta_dict["tags"].split(",") if t.strip()]
    if "created" in meta_dict and not isinstance(meta_dict["created"], str):
        meta_dict["created"] = str(meta_dict["created"])
    if "updated" in meta_dict and not isinstance(meta_dict["updated"], str):
        meta_dict["updated"] = str(meta_dict["updated"])

    frontmatter = PageFrontmatter.model_validate(meta_dict)
    return WikiPage(
        slug=file_path.stem,
        rel_path=to_posix_rel(vault_path, file_path),
        frontmatter=frontmatter,
        body=body,
        wikilinks=extract_wikilinks(body),
        char_count=len(text),
    )


def list_wiki_pages(vault_path: Path) -> list[WikiPage]:
    """Scan all compiled wiki pages deterministically (including nested wiki/projects/)."""
    pages: list[WikiPage] = []
    wiki_dir = vault_path / "wiki"
    if not wiki_dir.is_dir():
        return pages

    for sub in ("papers", "concepts", "sources", "synthesis"):
        sub_dir = wiki_dir / sub
        if not sub_dir.is_dir():
            continue
        for md_file in sorted(sub_dir.glob("*.md")):
            pages.append(read_wiki_page(vault_path, md_file))

    projects_dir = wiki_dir / "projects"
    if projects_dir.is_dir():
        for md_file in sorted(projects_dir.rglob("*.md")):
            if not md_file.name.startswith("."):
                pages.append(read_wiki_page(vault_path, md_file))
    return pages


def list_raw_files(vault_path: Path) -> list[Path]:
    """List all files inside raw/ (excluding hidden files)."""
    raw_dir = vault_path / "raw"
    if not raw_dir.is_dir():
        return []
    files: list[Path] = []
    for path in sorted(raw_dir.rglob("*")):
        if path.is_file() and not path.name.startswith("."):
            files.append(path)
    return files


def write_wiki_page(
    vault_path: Path,
    page_type: PageType,
    slug: str,
    frontmatter: PageFrontmatter,
    body: str,
) -> Path:
    """Safely write a page strictly inside wiki/<subdir>/ (never raw/)."""
    safe_slug = slugify(slug)
    subdir = PAGE_TYPE_TO_DIR[page_type]
    wiki_root = vault_path / "wiki"
    target = assert_under_dir(wiki_root, wiki_root / subdir / f"{safe_slug}.md")
    target.parent.mkdir(parents=True, exist_ok=True)
    content = dump_markdown_frontmatter(frontmatter.model_dump(mode="json"), body)
    target.write_text(content, encoding="utf-8")
    return target


def write_project_page(
    vault_path: Path,
    project_slug: str,
    subdir: str,
    slug: str,
    frontmatter: PageFrontmatter,
    body: str,
) -> Path:
    """Safely write a page strictly inside wiki/projects/<project_slug>/[subdir/]<slug>.md."""
    safe_proj = slugify(project_slug)
    safe_slug = slugify(slug)
    wiki_root = vault_path / "wiki"
    rel_dir = Path("projects") / safe_proj / subdir if subdir else Path("projects") / safe_proj
    target = assert_under_dir(wiki_root, wiki_root / rel_dir / f"{safe_slug}.md")
    target.parent.mkdir(parents=True, exist_ok=True)
    content = dump_markdown_frontmatter(frontmatter.model_dump(mode="json"), body)
    target.write_text(content, encoding="utf-8")
    return target


def rebuild_index_md(vault_path: Path) -> Path:
    """Deterministically regenerate wiki/index.md from actual wiki pages."""
    pages = list_wiki_pages(vault_path)
    grouped: dict[PageType, list[WikiPage]] = {
        "paper": [],
        "concept": [],
        "source": [],
        "synthesis": [],
        "project": [],
    }
    for page in pages:
        grouped[page.frontmatter.type].append(page)

    section_titles: list[tuple[PageType, str]] = [
        ("paper", "Papers"),
        ("source", "Sources"),
        ("synthesis", "Synthesis & Comparisons"),
        ("concept", "Concepts"),
        ("project", "Projects"),
    ]

    role_order = {"overview": 0, "timeline": 1, "phase": 2, "decision": 3, "experiment": 4}

    lines: list[str] = [
        "# Wiki Index",
        "",
        f"> Auto-generated catalog ({len(pages)} pages). Read this file first before scanning pages.",
        "",
    ]
    for ptype, heading in section_titles:
        if ptype == "project":
            items = sorted(
                grouped[ptype],
                key=lambda p: (
                    p.frontmatter.project or "",
                    role_order.get(p.frontmatter.project_role or "", 9),
                    p.slug,
                ),
            )
        else:
            items = sorted(
                grouped[ptype],
                key=lambda p: (p.frontmatter.updated, p.frontmatter.title.lower()),
                reverse=True,
            )
        lines.append(f"## {heading} ({len(items)})")
        lines.append("")
        if not items:
            lines.append("_Empty._")
            lines.append("")
            continue
        for page in items:
            summary = page.frontmatter.summary.strip().replace("\n", " ")
            status_badge = " `[superseded]`" if page.frontmatter.status == "superseded" else ""
            dom = (page.frontmatter.domain or "").strip()
            dom_badge = f" `[{dom}]`" if dom and dom != "general" else ""
            tag_str = ""
            if page.frontmatter.tags:
                tag_str = " " + " ".join(f"`#{t}`" for t in page.frontmatter.tags[:4])
            line = f"- [[{page.slug}|{page.frontmatter.title}]]{dom_badge}{status_badge}"
            if summary:
                line += f" — {summary}"
            line += tag_str
            lines.append(line)
        lines.append("")

    index_path = vault_path / "wiki" / "index.md"
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return index_path


def append_log(vault_path: Path, op: str, title: str, details: str = "") -> Path:
    """Append an entry to wiki/log.md."""
    log_path = vault_path / "wiki" / "log.md"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if not log_path.is_file():
        log_path.write_text("# Wiki Operation Log\n\n", encoding="utf-8")

    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    entry = f"## [{ts}] {op} | {title}\n"
    if details.strip():
        entry += f"{details.strip()}\n"
    entry += "\n"
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(entry)
    return log_path


def read_file_slice(
    vault_path: Path,
    rel_path: str,
    start_line: int = 1,
    max_lines: int = 120,
) -> tuple[str, int, int, int]:
    """Read a safe line slice from wiki/ or raw/. Returns (content, start, end, total_lines)."""
    normalized = rel_path.replace("\\", "/").lstrip("/")
    if not (normalized.startswith("wiki/") or normalized.startswith("raw/") or normalized == "AGENTS.md"):
        raise ValueError("Path must be inside `wiki/`, `raw/`, or `AGENTS.md`.")

    target = assert_under_dir(vault_path, vault_path / normalized)
    if not target.is_file():
        raise FileNotFoundError(f"File not found: `{normalized}`")

    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    total = len(lines)
    start = max(1, start_line)
    end = min(total, start + max(1, max_lines) - 1)
    sliced = lines[start - 1 : end]
    numbered = "\n".join(f"{idx}: {line}" for idx, line in enumerate(sliced, start=start))
    return numbered, start, end, total
