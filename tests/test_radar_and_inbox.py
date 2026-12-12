"""Tests for daily radar, primary-source resolver, inbox/GDocs sync, and interactive studio server."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel
from typer.testing import CliRunner

from llm_wiki.cli import app
from llm_wiki.config import load_config
from llm_wiki.inbox import (
    extract_gdoc_id,
    import_gdocs_inbox_markdown,
    promote_radar_items,
    pull_gdocs_inbox,
    resolve_primary_source,
    scan_inbox_drops,
    split_gdocs_inbox_entries,
    stage_inbox_item,
)
from llm_wiki.llm.base import BaseLLMClient
from llm_wiki.models import CompilePlan, ConceptUpdate, LLMUsage
from llm_wiki.radar import (
    RadarItem,
    RadarStore,
    canonicalize_url,
    init_radar_config,
    load_radar_config,
    parse_checked_ids_from_markdown,
    parse_rss_or_atom,
)
from llm_wiki.site_builder import build_editorial_site
from llm_wiki.studio_server import create_studio_server
from llm_wiki.vault import init_vault

T = TypeVar("T", bound=BaseModel)


class _FakeCompileLLM(BaseLLMClient):
    model_name = "fake-deepseek-chat"

    def generate_text(self, system: str, user: str) -> tuple[str, LLMUsage]:
        return "ok", LLMUsage(total_tokens=10)

    def generate_json(self, system: str, user: str, schema: type[T]) -> tuple[T, LLMUsage]:
        if schema is CompilePlan:
            plan = CompilePlan(
                primary_type="source",
                primary_slug="vllm-kv-offload-release",
                primary_title="vLLM KV-Cache Offloading Architecture",
                primary_summary="Production KV-cache offloading release notes for long-context serving.",
                primary_tags=["ai-infra", "vllm", "kv-cache"],
                primary_body="## 核心要点\n\n介绍 [[kv-cache-offload|KV-Cache Offloading]] 在推理服务中的工程实现。\n",
                concepts=[
                    ConceptUpdate(
                        slug="kv-cache-offload",
                        title="KV-Cache Offloading",
                        summary="Tiering KV cache across HBM, host DRAM, and remote pools.",
                        key_points=["Reduces TTFT under long-prefix workloads."],
                        tags=["ai-infra"],
                    )
                ],
            )
            return plan, LLMUsage(prompt_tokens=100, completion_tokens=50, total_tokens=150)  # type: ignore[return-value]
        raise AssertionError(f"Unexpected schema {schema}")


def test_rss_atom_parsing_and_canonicalization() -> None:
    assert canonicalize_url("https://arxiv.org/pdf/2501.12345v2?utm_source=x") == "https://arxiv.org/abs/2501.12345"
    assert canonicalize_url("https://www.example.com/post/?utm_medium=rss&a=1") == "https://example.com/post?a=1"

    atom_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <title>vllm releases</title>
      <entry>
        <title>v0.9.0 Release</title>
        <link rel="alternate" href="https://github.com/vllm-project/vllm/releases/tag/v0.9.0" />
        <updated>2026-12-10T10:00:00Z</updated>
        <summary>&lt;p&gt;Major &lt;b&gt;KV-cache&lt;/b&gt; serving upgrade.&lt;/p&gt;</summary>
      </entry>
    </feed>"""
    atom_items = parse_rss_or_atom(
        atom_xml,
        source_name="GitHub Release · vllm-project/vllm",
        category="ai_infra",
        digest_date="2026-12-11",
    )
    assert len(atom_items) == 1
    assert atom_items[0].title == "v0.9.0 Release"
    assert atom_items[0].published == "2026-12-10"
    assert "KV-cache serving upgrade." in atom_items[0].raw_snippet

    rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>AI News</title>
      <item>
        <title>Agentic RL at Scale</title>
        <link>https://example.com/agentic-rl?utm_source=feed</link>
        <pubDate>Thu, 10 Dec 2026 08:30:00 +0000</pubDate>
        <description><![CDATA[Production rollout engine lessons from verl.]]></description>
      </item>
    </channel></rss>"""
    rss_items = parse_rss_or_atom(
        rss_xml,
        source_name="Engineering Blog",
        category="agentic_rl",
        digest_date="2026-12-11",
    )
    assert len(rss_items) == 1
    assert rss_items[0].primary_url == "https://example.com/agentic-rl"
    assert rss_items[0].published == "2026-12-10"


def test_radar_store_markdown_checklist_and_promote(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, vault_name="Radar Test Wiki")
    cfg = load_config(vault)
    cfg_path = init_radar_config(vault)
    assert cfg_path.is_file()

    # Stage a local note via inbox without network calls
    item, outcome = stage_inbox_item(
        vault,
        cfg,
        text_or_url="## vLLM KV-Cache 卸载实践\n\n这是一段来自公众号的工程复盘笔记，详细记录了分布式 KV-Cache 池化与显存调度方案，用于长上下文推理降本。",
        title="vLLM KV-Cache 卸载实践",
        origin="chat",
        compile_now=False,
        use_llm=False,
    )
    assert outcome is None
    assert item.status == "pending"
    assert item.raw_rel_path.startswith("raw/inbox/")

    store = RadarStore(vault)
    md_path = store.md_digests_dir / f"{item.date}.md"
    assert md_path.is_file()

    # Simulate user ticking checkbox in Obsidian
    md_text = md_path.read_text(encoding="utf-8")
    checked_md = md_text.replace(f"- [ ] `{item.id}`", f"- [x] `{item.id}`")
    md_path.write_text(checked_md, encoding="utf-8")
    checked_ids = parse_checked_ids_from_markdown(md_path)
    assert checked_ids == [item.id]

    # Promote with fake LLM compiler and verify 4-stage item_stage_cb events
    emitted_stages: list[tuple[str, str]] = []
    outcomes = promote_radar_items(
        vault,
        cfg,
        checked_ids,
        llm_client=_FakeCompileLLM(),
        item_stage_cb=lambda iid, stage, _msg: emitted_stages.append((iid, stage)),
    )
    assert len(outcomes) == 1
    assert outcomes[0].ok is True
    assert outcomes[0].ingested_slug == "vllm-kv-offload-release"
    assert [s for _iid, s in emitted_stages] == ["fetching", "preparing", "compiling", "indexing"]

    found = store.find_item(item.id)
    assert found is not None
    assert found[1].status == "ingested"
    assert found[1].ingested_slug == "vllm-kv-offload-release"

    # Build Editorial Studio and verify radar items are embedded (auto_create_concepts=False emits only primary page)
    index_html, page_cnt, _ = build_editorial_site(vault)
    assert page_cnt == 1
    data_js = (index_html.parent / "wiki-data.js").read_text(encoding="utf-8")
    assert item.id in data_js
    assert "vllm-kv-offload-release" in data_js


def test_gdocs_inbox_split_dedup_and_drops_scan(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, vault_name="Inbox Test Wiki")
    cfg = load_config(vault)

    gdoc_md = """# LLM-Wiki 随手收件箱

## 使用说明
<!-- llm-wiki-inbox-guide -->
把手机端 Gemini 导出内容粘贴到下方，用 `---` 分隔。

---

## verl 多轮 Agentic RL 架构笔记
核心仓库：https://github.com/volcengine/verl
重点关注异步 rollout 与 hybrid engine。

---

https://github.com/sgl-project/sglang
"""
    entries = split_gdocs_inbox_entries(gdoc_md)
    assert len(entries) == 2

    added1, skipped1 = import_gdocs_inbox_markdown(vault, cfg, gdoc_md, use_llm=False)
    assert len(added1) == 2
    assert skipped1 == 0
    urls = {it.primary_url for it in added1}
    assert "https://github.com/volcengine/verl" in urls
    assert "https://github.com/sgl-project/sglang" in urls

    # Re-importing the exact same doc skips everything
    added2, skipped2 = import_gdocs_inbox_markdown(vault, cfg, gdoc_md, use_llm=False)
    assert len(added2) == 0
    assert skipped2 == 2

    # Local inbox/drops scan
    drops = vault / "inbox" / "drops"
    drops.mkdir(parents=True, exist_ok=True)
    (drops / "note.md").write_text(
        "Found great repo https://github.com/LMCache/LMCache for distributed KV cache.",
        encoding="utf-8",
    )
    d_added, d_skipped = scan_inbox_drops(vault, cfg, use_llm=False)
    assert len(d_added) == 1
    assert d_added[0].primary_url == "https://github.com/LMCache/LMCache"
    d_added2, d_skipped2 = scan_inbox_drops(vault, cfg, use_llm=False)
    assert len(d_added2) == 0
    assert d_skipped2 == 1


def test_resolve_primary_source_extracts_github_over_wechat() -> None:
    text = (
        "今天刷到一篇公众号文章 https://mp.weixin.qq.com/s/fake12345 ，"
        "里面深度拆解了 Mooncake 推理架构，开源代码见 https://github.com/kvcache-ai/Mooncake 非常值得关注。"
    )
    res = resolve_primary_source(text, use_llm=False)
    assert res.original_url == "https://mp.weixin.qq.com/s/fake12345"
    assert res.primary_url == "https://github.com/kvcache-ai/Mooncake"
    assert res.primary_kind == "github"


def test_interactive_studio_server_and_cli(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, vault_name="Server Test Wiki")
    store = RadarStore(vault)
    sample = RadarItem(
        id="rd_deadbeef01",
        date="2026-12-11",
        title="SGLang RadixAttention Optimization",
        url="https://github.com/sgl-project/sglang",
        primary_url="https://github.com/sgl-project/sglang",
        source_name="GitHub Release",
        category="ai_infra",
        score=9.2,
        industry_signal="high",
        summary_zh="SGLang 新版本优化前缀缓存调度。",
    )
    store.upsert_items("2026-12-11", [sample])
    index_html, _, _ = build_editorial_site(vault)

    httpd = create_studio_server(vault, index_html.parent, host="127.0.0.1", port=0)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(f"{base}/api/health") as resp:
            health = json.loads(resp.read().decode("utf-8"))
            assert health["ok"] is True
            assert health["interactive"] is True

        # Reject cross-origin POST (CSRF protection)
        bad_req = urllib.request.Request(
            f"{base}/api/radar/dismiss",
            data=json.dumps({"ids": ["rd_deadbeef01"]}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": "https://evil.example"},
            method="POST",
        )
        try:
            urllib.request.urlopen(bad_req)
            raise AssertionError("Expected HTTP 403 for non-localhost Origin")
        except urllib.error.HTTPError as err:
            assert err.code == 403

        # Valid local dismiss + restore
        ok_req = urllib.request.Request(
            f"{base}/api/radar/dismiss",
            data=json.dumps({"ids": ["rd_deadbeef01"]}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"},
            method="POST",
        )
        with urllib.request.urlopen(ok_req) as resp:
            res_data = json.loads(resp.read().decode("utf-8"))
            assert res_data["updated"] == 1
        assert store.find_item("rd_deadbeef01")[1].status == "dismissed"  # type: ignore[index]

        restore_req = urllib.request.Request(
            f"{base}/api/radar/restore",
            data=json.dumps({"ids": ["rd_deadbeef01"]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(restore_req) as resp:
            assert json.loads(resp.read().decode("utf-8"))["updated"] == 1
        assert store.find_item("rd_deadbeef01")[1].status == "pending"  # type: ignore[index]
    finally:
        httpd.shutdown()
        httpd.server_close()

    # CLI smoke test
    runner = CliRunner()
    assert runner.invoke(app, ["radar", "init", "--vault", str(vault)]).exit_code == 0
    assert runner.invoke(app, ["radar", "list", "--vault", str(vault)]).exit_code == 0
    assert runner.invoke(
        app,
        ["inbox", "add", "https://github.com/vllm-project/vllm", "--no-llm", "--vault", str(vault)],
    ).exit_code == 0


def test_gdoc_id_extraction_and_pull_saves_config(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, vault_name="GDoc Pull Test")
    cfg = load_config(vault)

    sample_id = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
    assert extract_gdoc_id(f"https://docs.google.com/document/d/{sample_id}/edit?usp=sharing") == sample_id
    assert extract_gdoc_id(f"https://docs.google.com/document/u/0/d/{sample_id}/edit") == sample_id
    assert extract_gdoc_id(sample_id) == sample_id

    fake_md = (
        "\ufeff# LLM-Wiki 随手收件箱\n\n"
        "## 使用说明\n粘贴内容到下方。\n\n"
        "\\-\\-\\-\n\n"
        "## DeepEP 通信优化\n仓库：https://github.com/deepseek-ai/DeepEP\n"
    )
    doc_id, added, skipped = pull_gdocs_inbox(
        vault,
        cfg,
        doc_url_or_id=f"https://docs.google.com/document/d/{sample_id}/edit",
        save_to_config=True,
        use_llm=False,
        fetcher=lambda _id: fake_md,
    )
    assert doc_id == sample_id
    assert len(added) == 1
    assert skipped == 0
    assert added[0].primary_url == "https://github.com/deepseek-ai/DeepEP"
    assert load_radar_config(vault).gdocs_inbox_id == sample_id

    # Subsequent pull without passing URL reuses saved radar.toml ID and deduplicates
    doc_id2, added2, skipped2 = pull_gdocs_inbox(
        vault,
        cfg,
        use_llm=False,
        fetcher=lambda _id: fake_md,
    )
    assert doc_id2 == sample_id
    assert len(added2) == 0
    assert skipped2 == 1


def test_studio_job_state_tracks_staged_item_progress() -> None:
    from llm_wiki.studio_server import StudioJobState

    js = StudioJobState()
    assert js.try_start(
        "promote",
        "准备编译 2 条",
        total=2,
        item_ids=["rd_1", "rd_2"],
        item_titles={"rd_1": "Paper A", "rd_2": "Blog B"},
        step_total=4,
        stage="fetching",
    )
    # Second concurrent start is rejected
    assert not js.try_start("promote", "duplicate", total=1)

    js.update_item("rd_1", "compiling", "DeepSeek 编译中…")
    snap = js.snapshot()
    assert snap["status"] == "running"
    assert snap["stage"] == "compiling"
    assert snap["step_index"] == 3
    assert snap["step_total"] == 4
    assert snap["item_ids"] == ["rd_1", "rd_2"]
    assert snap["item_states"]["rd_1"]["stage"] == "compiling"
    assert snap["item_states"]["rd_1"]["step_index"] == 3
    assert snap["item_states"]["rd_2"]["stage"] == "queued"
    assert snap["elapsed_sec"] >= 0.0

    js.update_item("rd_2", "error", "fetch failed")
    js.mark_non_error_stage(["rd_1", "rd_2"], "indexing", "重建站点中…")
    snap2 = js.snapshot()
    assert snap2["item_states"]["rd_1"]["stage"] == "indexing"
    assert snap2["item_states"]["rd_2"]["stage"] == "error"

    js.finish(
        "编译完成：成功 1 条，失败 1 条",
        results=[
            {"id": "rd_1", "title": "Paper A", "ok": True, "slug": "paper-a", "error": ""},
            {"id": "rd_2", "title": "Blog B", "ok": False, "slug": "", "error": "fetch failed"},
        ],
    )
    final_snap = js.snapshot()
    assert final_snap["status"] == "done"
    assert final_snap["item_states"]["rd_1"]["stage"] == "done"
    assert final_snap["item_states"]["rd_1"]["slug"] == "paper-a"
    assert final_snap["item_states"]["rd_2"]["stage"] == "error"
