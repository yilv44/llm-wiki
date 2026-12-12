"""Tests for Editorial Research Studio static site builder and `wiki site` CLI."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from llm_wiki.cli import app
from llm_wiki.config import TraceSettings
from llm_wiki.models import LLMUsage, PageFrontmatter
from llm_wiki.site_builder import build_editorial_site
from llm_wiki.tracing import TraceStore, trace_scope
from llm_wiki.vault import init_vault, rebuild_index_md, write_wiki_page


def test_editorial_site_builder_and_cli(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, vault_name="Editorial & <Test> Wiki")

    # Add a hero figure asset to verify wiki-assets/ syncing & serialization
    assets_dir = vault / "wiki" / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    (assets_dir / "emem-paper-fig1.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")

    write_wiki_page(
        vault,
        "paper",
        "emem-paper",
        PageFrontmatter(
            type="paper",
            title="EMem Event Memory",
            summary="Event-centric memory graph with $L_{total} = L_{ce} + \\lambda_1 L_{mem}$.",
            sources=["raw/papers/emem.md"],
            tags=["memory", "graph"],
            authors=["Sizhe Zhou", "Jiawei Han"],
            year=2025,
            hero_image="wiki/assets/emem-paper-fig1.png",
            hero_caption="Figure 1: EMem architecture",
        ),
        "## Core Idea\n\nConnects to [[event-memory|Event Memory]] and escapes </script> safely.\n",
    )
    write_wiki_page(
        vault,
        "concept",
        "event-memory",
        PageFrontmatter(
            type="concept",
            title="Event Memory",
            summary="Neo-Davidsonian event propositions.",
            sources=["raw/papers/emem.md"],
        ),
        "## Definition\n\nReferenced by [[emem-paper]].\n",
    )
    write_wiki_page(
        vault,
        "project",
        "demo-dec-old",
        PageFrontmatter(
            type="project",
            title="Demo Project: Decision — Old Top-30 Filter",
            status="superseded",
            project="demo-project",
            project_role="decision",
            superseded_by="demo-dec-new",
            sources=["raw/projects/demo-project/sessions-slim.jsonl"],
        ),
        "> [!WARNING] 已被替代（Superseded）\n> Replaced by [[demo-dec-new]].\n",
    )
    write_wiki_page(
        vault,
        "project",
        "demo-dec-new",
        PageFrontmatter(
            type="project",
            title="Demo Project: Decision — Unified Top-20 Filter",
            status="active",
            project="demo-project",
            project_role="decision",
            supersedes=["demo-dec-old"],
            sources=["raw/projects/demo-project/sessions-slim.jsonl"],
        ),
        "## Decision\n\nSupersedes [[demo-dec-old]] and applies [[event-memory]].\n",
    )
    rebuild_index_md(vault)

    tstore = TraceStore(vault, TraceSettings(enabled=True, save_payload="full"))
    with trace_scope(op="ingest", stage="compile_plan", target="raw/papers/emem.md") as ctx:
        sp = tstore.record_span(
            provider="deepseek",
            model="deepseek-chat",
            stage="generate_json",
            attempt=1,
            status="ok",
            latency_ms=1850,
            usage=LLMUsage(
                prompt_tokens=5000,
                cache_hit_tokens=4500,
                cache_miss_tokens=500,
                completion_tokens=700,
                total_tokens=5700,
            ),
            system_prompt="Sys",
            user_prompt="Compile </script> test",
            raw_response='{"ok": true}',
        )
        assert sp is not None
        tstore.attach_output_pages(ctx.trace_id, ["wiki/papers/emem-paper.md"])

    index_html, page_cnt, span_cnt = build_editorial_site(vault)
    assert page_cnt == 4
    assert span_cnt == 1
    assert index_html.is_file()

    data_js = index_html.parent / "wiki-data.js"
    assert data_js.is_file()
    raw_js = data_js.read_text(encoding="utf-8")
    assert raw_js.startswith("window.__WIKI_STUDIO_DATA__ = ")
    assert "</script>" not in raw_js
    assert r"<\/script>" in raw_js
    assert str(vault) not in raw_js

    json_str = raw_js[len("window.__WIKI_STUDIO_DATA__ = ") :].strip().rstrip(";")
    payload = json.loads(json_str.replace(r"<\/", "</"))
    assert payload["vault_name"] == "Editorial & <Test> Wiki"
    assert "vault_path" not in payload
    by_slug = {p["slug"]: p for p in payload["pages"]}

    assert "event-memory" in by_slug["emem-paper"]["outlinks"]
    assert "emem-paper" in by_slug["event-memory"]["backlinks"]
    assert by_slug["emem-paper"]["compiled_by"]["span_id"] == sp.span_id
    assert by_slug["demo-dec-old"]["status"] == "superseded"
    assert by_slug["demo-dec-old"]["superseded_by"] == "demo-dec-new"
    assert by_slug["emem-paper"]["hero_image"] == "wiki/assets/emem-paper-fig1.png"
    assert (index_html.parent / "wiki-assets" / "emem-paper-fig1.png").is_file()

    html_text = index_html.read_text(encoding="utf-8")
    assert "<title>Editorial &amp; &lt;Test&gt; Wiki</title>" in html_text
    assert 'data-default-view="wiki"' in html_text
    assert 'src="wiki-data.js"' in html_text
    assert "javascript:void(0)" not in html_text
    for dom_id in ("radar-workbench", "radar-detail-pane", "floating-job-dock", "studio-toast", "ask-drawer", "img-lightbox"):
        assert f'id="{dom_id}"' in html_text

    # Every local CSS/JS asset referenced by index.html must exist in output dir
    for rel_asset in (
        "assets/styles/base.css",
        "assets/styles/wiki.css",
        "assets/styles/views.css",
        "assets/js/state.js",
        "assets/js/markdown.js",
        "assets/js/nav.js",
        "assets/js/wiki.js",
        "assets/js/atlas.js",
        "assets/js/chronicle.js",
        "assets/js/traces.js",
        "assets/js/radar.js",
        "assets/js/ask.js",
        "assets/js/main.js",
    ):
        assert rel_asset in html_text
        assert (index_html.parent / rel_asset).is_file(), f"Missing copied asset: {rel_asset}"

    # Default view parameter sets data-default-view cleanly
    radar_dir = tmp_path / "radar-site"
    radar_html, _, _ = build_editorial_site(vault, out_dir=radar_dir, default_view="radar")
    assert 'data-default-view="radar"' in radar_html.read_text(encoding="utf-8")

    # Exporting with trace_limit=0 omits all trace spans/blobs
    no_trace_dir = tmp_path / "public-site"
    _, _, zero_spans = build_editorial_site(vault, out_dir=no_trace_dir, trace_limit=0)
    assert zero_spans == 0
    public_js = (no_trace_dir / "wiki-data.js").read_text(encoding="utf-8")
    assert "Compile <\\/script> test" not in public_js

    # CLI test
    runner = CliRunner()
    custom_out = tmp_path / "exported-site"
    res = runner.invoke(
        app,
        ["site", "build", "--no-open", "--out", str(custom_out), "--vault", str(vault)],
    )
    assert res.exit_code == 0, res.output
    assert (custom_out / "index.html").is_file()
    assert (custom_out / "wiki-data.js").is_file()
