"""Editorial Research Studio static site builder (Knowledge Wiki + Graph + Radar + Trace Observatory)."""

from __future__ import annotations

import html
import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from llm_wiki.config import TraceSettings, load_config
from llm_wiki.models import WikiPage
from llm_wiki.radar import RadarStore
from llm_wiki.store import WikiStore
from llm_wiki.tracing import TraceStore
from llm_wiki.vault import list_raw_files, list_wiki_pages

_ASSETS_DIR = Path(__file__).resolve().parent / "studio_assets"
_ASSET_SUBDIRS = ("styles", "js")
_VALID_DEFAULT_VIEWS = frozenset({"wiki", "radar", "chronicle", "atlas", "traces"})


def _collect_trace_data(
    vault: Path,
    trace_settings: TraceSettings,
    trace_limit: int,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Load recent trace spans with blobs and map each output page to its latest span."""
    if trace_limit <= 0:
        return [], {}

    trace_store = TraceStore(vault, trace_settings)
    spans = trace_store.list_spans(limit=trace_limit)

    compiled_by_map: dict[str, dict[str, Any]] = {}
    enriched_spans: list[dict[str, Any]] = []
    for sp in spans:
        sp_dict = sp.model_dump(mode="json")
        sp_dict["_blob"] = trace_store.load_blob(sp) or {}
        enriched_spans.append(sp_dict)
        for out_rel in sp.output_pages:
            norm = out_rel.replace("\\", "/")
            if norm not in compiled_by_map:
                compiled_by_map[norm] = {
                    "span_id": sp.span_id,
                    "trace_id": sp.trace_id,
                    "model": sp.model,
                    "timestamp": sp.timestamp,
                    "total_tokens": sp.total_tokens,
                    "cache_hit_rate": sp.cache_hit_rate,
                    "est_cost_cny": sp.est_cost_cny,
                }
    return enriched_spans, compiled_by_map


def _serialize_pages(
    pages: list[WikiPage],
    store: WikiStore,
    compiled_by_map: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Serialize WikiPage objects with domain, typed relations, links, and trace colophons."""
    serialized: list[dict[str, Any]] = []
    for page in pages:
        fm = page.frontmatter
        typed = store.get_typed_links(page.slug)
        serialized.append(
            {
                "slug": page.slug,
                "rel_path": page.rel_path,
                "type": fm.type,
                "status": fm.status,
                "domain": fm.domain or "general",
                "topic": fm.topic,
                "title": fm.title,
                "summary": fm.summary,
                "created": fm.created,
                "updated": fm.updated,
                "tags": fm.tags,
                "sources": fm.sources,
                "authors": fm.authors,
                "year": fm.year,
                "hero_image": fm.hero_image,
                "hero_caption": fm.hero_caption,
                "project": fm.project,
                "project_role": fm.project_role,
                "supersedes": fm.supersedes,
                "superseded_by": fm.superseded_by,
                "body": page.body,
                "outlinks": store.get_outlinks(page.slug),
                "backlinks": store.get_backlinks(page.slug),
                "relations_out": typed["outgoing"],
                "relations_in": typed["incoming"],
                "compiled_by": compiled_by_map.get(page.rel_path),
            }
        )
    return serialized


def _serialize_radar_items(vault: Path, *, days: int = 21) -> list[dict[str, Any]]:
    """Load recent Daily Radar & Inbox items for embedding into the site payload."""
    return [
        it.model_dump(mode="json")
        for it in RadarStore(vault).list_items(days=days, status="all")
    ]


def _copy_studio_assets(target_dir: Path) -> None:
    """Sync modular CSS/JS studio assets into ``<target_dir>/assets/``."""
    assets_out = target_dir / "assets"
    assets_out.mkdir(parents=True, exist_ok=True)
    for sub in _ASSET_SUBDIRS:
        src = _ASSETS_DIR / sub
        dst = assets_out / sub
        if not src.is_dir():
            raise FileNotFoundError(f"Missing studio asset directory: {src}")
        dst.mkdir(parents=True, exist_ok=True)
        expected_names: set[str] = set()
        for src_file in src.iterdir():
            if src_file.is_file():
                expected_names.add(src_file.name)
                shutil.copy2(src_file, dst / src_file.name)
        for existing in dst.iterdir():
            if existing.is_file() and existing.name not in expected_names:
                existing.unlink()


def _copy_wiki_media(vault: Path, target_dir: Path) -> None:
    """Sync extracted paper/article figures from ``<vault>/wiki/assets/`` into ``<target_dir>/wiki-assets/``."""
    src_dir = vault / "wiki" / "assets"
    dst_dir = target_dir / "wiki-assets"
    if not src_dir.is_dir():
        return
    dst_dir.mkdir(parents=True, exist_ok=True)
    expected: set[str] = set()
    for src_file in src_dir.iterdir():
        if src_file.is_file() and src_file.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"}:
            expected.add(src_file.name)
            shutil.copy2(src_file, dst_dir / src_file.name)
    for existing in dst_dir.iterdir():
        if existing.is_file() and existing.name not in expected:
            existing.unlink()


def _render_index_html(vault_name: str, default_view: str) -> str:
    """Render the studio HTML shell with escaped title and validated initial view."""
    template_path = _ASSETS_DIR / "index.html"
    if not template_path.is_file():
        raise FileNotFoundError(f"Missing studio HTML template: {template_path}")
    view = default_view if default_view in _VALID_DEFAULT_VIEWS else "wiki"
    template = template_path.read_text(encoding="utf-8")
    return (
        template.replace("__SITE_TITLE__", html.escape(vault_name))
        .replace("__DEFAULT_VIEW__", view)
    )


def _write_data_bundle(target_dir: Path, payload: dict[str, Any]) -> Path:
    """Write ``wiki-data.js`` with ``</`` escaped so embedded JSON cannot break script tags."""
    safe_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    data_js = target_dir / "wiki-data.js"
    data_js.write_text(
        f"window.__WIKI_STUDIO_DATA__ = {safe_json};\n",
        encoding="utf-8",
    )
    return data_js


def build_editorial_site(
    vault_path: Path,
    *,
    out_dir: Path | None = None,
    trace_limit: int = 120,
    default_view: str = "wiki",
) -> tuple[Path, int, int]:
    """Compile the vault's Markdown pages, link graph, radar, and traces into an Editorial Studio site.

    Returns ``(index_html_path, page_count, trace_count)``.
    """
    vault = vault_path.expanduser().resolve()
    cfg = load_config(vault)
    store = WikiStore(vault)
    store.rebuild()

    pages = list_wiki_pages(vault)
    raw_files = list_raw_files(vault)
    enriched_spans, compiled_by_map = _collect_trace_data(vault, cfg.trace, trace_limit)
    serialized_pages = _serialize_pages(pages, store, compiled_by_map)
    radar_items = _serialize_radar_items(vault)

    payload: dict[str, Any] = {
        "vault_name": cfg.vault.name,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "raw_count": len(raw_files),
        "domains": [d.model_dump(mode="json") for d in cfg.vault.domains],
        "pages": serialized_pages,
        "spans": enriched_spans,
        "radar": radar_items,
    }

    target_dir = out_dir.expanduser().resolve() if out_dir else (vault / ".wiki" / "site")
    target_dir.mkdir(parents=True, exist_ok=True)

    _copy_studio_assets(target_dir)
    _copy_wiki_media(vault, target_dir)
    _write_data_bundle(target_dir, payload)

    index_html = target_dir / "index.html"
    index_html.write_text(_render_index_html(cfg.vault.name, default_view), encoding="utf-8")
    return index_html, len(serialized_pages), len(enriched_spans)
