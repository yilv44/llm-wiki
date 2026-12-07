"""Tests for DeepSeek trace logging, KV-Cache cost accounting, HTML dashboard, and v0.2 polish fixes."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from typer.testing import CliRunner

from llm_wiki.cli import app
from llm_wiki.config import TraceSettings
from llm_wiki.importers.zotero import _is_dictionary_lookup_annotation
from llm_wiki.lint import run_deterministic_lint
from llm_wiki.llm.openai_compat import OpenAICompatClient
from llm_wiki.models import LLMUsage, PageFrontmatter
from llm_wiki.store import sha256_file
from llm_wiki.trace_report import generate_trace_dashboard
from llm_wiki.tracing import TraceStore, estimate_cost_cny, trace_scope
from llm_wiki.vault import init_vault, rebuild_index_md, write_wiki_page


def test_deepseek_usage_and_reasoning_extraction() -> None:
    fake_usage = SimpleNamespace(
        prompt_tokens=10000,
        completion_tokens=500,
        total_tokens=10500,
        model_extra={"prompt_cache_hit_tokens": 8000, "prompt_cache_miss_tokens": 2000},
    )
    fake_msg = SimpleNamespace(
        content="Final answer",
        model_extra={"reasoning_content": "Step 1: inspect evidence."},
    )
    fake_resp = SimpleNamespace(usage=fake_usage, choices=[SimpleNamespace(message=fake_msg)])

    usage = OpenAICompatClient._extract_usage(fake_resp)
    assert usage.prompt_tokens == 10000
    assert usage.cache_hit_tokens == 8000
    assert usage.cache_miss_tokens == 2000
    assert usage.completion_tokens == 500

    reasoning = OpenAICompatClient._extract_reasoning(fake_resp)
    assert reasoning == "Step 1: inspect evidence."

    # Cost check: (8000*0.2 + 2000*2.0 + 500*3.0) / 1_000_000 = 0.0071 CNY
    cost = estimate_cost_cny(usage, TraceSettings())
    assert abs(cost - 0.0071) < 1e-6


def test_trace_store_dashboard_and_cli(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, provider="deepseek")
    store = TraceStore(vault, TraceSettings(enabled=True, save_payload="full"))

    with trace_scope(op="ingest", stage="compile_plan", target="raw/papers/demo.md") as ctx:
        # Simulate retry attempt 1 followed by success attempt 2
        sp1 = store.record_span(
            provider="deepseek",
            model="deepseek-chat",
            stage="generate_json",
            attempt=1,
            status="retry",
            latency_ms=1200,
            usage=LLMUsage(prompt_tokens=4000, cache_hit_tokens=0, cache_miss_tokens=4000, completion_tokens=200, total_tokens=4200),
            system_prompt="System prompt",
            user_prompt="Prompt containing </script> tag to verify HTML escaping",
            raw_response="{bad json",
            error="JSONDecodeError",
        )
        sp2 = store.record_span(
            provider="deepseek",
            model="deepseek-reasoner",
            stage="generate_json",
            attempt=2,
            status="ok",
            latency_ms=2400,
            usage=LLMUsage(prompt_tokens=4500, cache_hit_tokens=3600, cache_miss_tokens=900, completion_tokens=600, total_tokens=5100),
            system_prompt="System prompt",
            user_prompt="Retry prompt",
            raw_response='{"primary_slug": "demo"}',
            reasoning_content="Checked schema carefully.",
        )
        assert sp1 is not None and sp2 is not None
        store.attach_output_pages(ctx.trace_id, ["wiki/papers/demo.md", "wiki/concepts/memory.md"])

    spans = store.list_spans(limit=10)
    assert len(spans) == 2
    assert spans[0].span_id == sp2.span_id
    assert spans[0].has_reasoning is True
    assert "wiki/papers/demo.md" in spans[0].output_pages
    assert spans[1].status == "retry"

    blob = store.load_blob(spans[0])
    assert blob is not None
    assert blob["reasoning_content"] == "Checked schema carefully."

    stats = store.compute_stats(days=7)
    assert stats.total_calls == 2
    assert stats.ok_calls == 1
    assert stats.retry_calls == 1
    assert stats.total_cache_hit_tokens == 3600
    assert stats.total_cost_cny > 0

    # Generate HTML dashboard and ensure </script> is escaped safely
    html_path, count = generate_trace_dashboard(store, limit=50)
    assert count == 2
    assert html_path.is_file()
    html_text = html_path.read_text(encoding="utf-8")
    assert r"<\/script>" in html_text
    assert "Checked schema carefully." in html_text

    # CLI commands smoke test
    runner = CliRunner()
    assert runner.invoke(app, ["trace", "list", "--vault", str(vault)]).exit_code == 0
    assert runner.invoke(app, ["trace", "stats", "--vault", str(vault)]).exit_code == 0
    assert runner.invoke(app, ["trace", "show", sp2.span_id[:8], "--vault", str(vault)]).exit_code == 0
    assert runner.invoke(app, ["trace", "report", "--no-open", "--vault", str(vault)]).exit_code == 0
    assert runner.invoke(app, ["trace", "prune", "--keep-days", "30", "--vault", str(vault)]).exit_code == 0


def test_v02_polish_fixes(tmp_path: Path) -> None:
    # 1. CRLF and LF produce identical text SHA-256
    f_crlf = tmp_path / "a.md"
    f_lf = tmp_path / "b.md"
    f_crlf.write_bytes(b"line1\r\nline2\r\n")
    f_lf.write_bytes(b"line1\nline2\n")
    assert sha256_file(f_crlf) == sha256_file(f_lf)

    # 2. Zotero dictionary lookup filter
    assert _is_dictionary_lookup_annotation("borrows", "🔤v. 借；借钱🔤") is True
    assert _is_dictionary_lookup_annotation("long research highlight sentence", "核心思路") is False

    # 3. Synthesis page should not be flagged as ORPHAN_PAGE
    vault = tmp_path / "vault"
    init_vault(vault)
    raw_file = vault / "raw" / "papers" / "p1.md"
    raw_file.write_text("# P1\n\n" + ("content " * 500), encoding="utf-8")
    write_wiki_page(
        vault,
        "paper",
        "p1",
        PageFrontmatter(type="paper", title="P1", sources=["raw/papers/p1.md"]),
        "# P1\n\nLink [[c1]]\n",
    )
    write_wiki_page(
        vault,
        "concept",
        "c1",
        PageFrontmatter(type="concept", title="C1", sources=["raw/papers/p1.md"]),
        "# C1\n\nLink [[p1]]\n",
    )
    write_wiki_page(
        vault,
        "synthesis",
        "s1",
        PageFrontmatter(type="synthesis", title="S1", sources=["raw/papers/p1.md"]),
        "# S1\n\nCompares [[p1]] and [[c1]].\n",
    )
    rebuild_index_md(vault)
    report = run_deterministic_lint(vault)
    assert report.error_count == 0
    assert all(i.code != "ORPHAN_PAGE" for i in report.issues)
