"""End-to-end tests for two-stage compilation, query/pack, MCP server, and CLI."""

from __future__ import annotations

from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel
from typer.testing import CliRunner

from llm_wiki.cli import app
from llm_wiki.compiler import compile_raw_file
from llm_wiki.config import load_config
from llm_wiki.lint import run_deterministic_lint
from llm_wiki.llm.base import BaseLLMClient
from llm_wiki.mcp_server import create_mcp_server
from llm_wiki.models import CompilePlan, ConceptUpdate, LLMUsage
from llm_wiki.pack import build_context_pack
from llm_wiki.query import answer_query
from llm_wiki.vault import init_vault

T = TypeVar("T", bound=BaseModel)


class FakeLLMClient(BaseLLMClient):
    model_name = "fake-deepseek-chat"

    def __init__(self, plans: list[CompilePlan], text_reply: str = "综合结论见 [[paper-a]] 与 [[paper-b]]。") -> None:
        self._plans = list(plans)
        self._text_reply = text_reply

    def generate_text(self, system: str, user: str) -> tuple[str, LLMUsage]:
        return self._text_reply, LLMUsage(prompt_tokens=100, completion_tokens=40, total_tokens=140)

    def generate_json(self, system: str, user: str, schema: type[T]) -> tuple[T, LLMUsage]:
        plan = self._plans.pop(0)
        return schema.model_validate(plan.model_dump()), LLMUsage(
            prompt_tokens=300, completion_tokens=150, total_tokens=450
        )


def test_two_stage_incremental_compile_query_pack_and_mcp(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, provider="deepseek")
    cfg = load_config(vault)
    cfg.compile.auto_create_concepts = True

    # Create two raw paper files with Zotero highlights
    raw1 = vault / "raw" / "papers" / "2026-paper-a.md"
    raw1.write_text(
        "---\ntitle: Paper A\nzotero_key: AAA11111\nyear: 2026\n---\n\n"
        "# Paper A\n\n## My Zotero Highlights & Notes\n- **[p.2]**: > Key highlight A\n  - **My Comment**: 重要区别\n\n"
        "## Paper Text\n### [p.1]\n" + ("Long raw paper A text about memory compression. " * 120),
        encoding="utf-8",
    )
    raw2 = vault / "raw" / "papers" / "2026-paper-b.md"
    raw2.write_text(
        "---\ntitle: Paper B\nzotero_key: BBB22222\nyear: 2026\n---\n\n"
        "# Paper B\n\n## Paper Text\n### [p.1]\n" + ("Long raw paper B text about hierarchical memory. " * 120),
        encoding="utf-8",
    )

    plan1 = CompilePlan(
        primary_type="paper",
        primary_slug="paper-a",
        primary_title="Paper A: Memory Compression",
        primary_summary="提出双层记忆压缩机制",
        primary_tags=["agent-memory"],
        authors=["Alice"],
        year=2026,
        primary_body=(
            "# Paper A: Memory Compression\n\n"
            "## 核心方法\n使用 [[hierarchical-memory|分层记忆]] [p.2]。\n\n"
            "## 个人批注与思考回应\n回应批注「重要区别」。\n"
        ),
        concepts=[
            ConceptUpdate(
                slug="hierarchical-memory",
                title="分层记忆",
                summary="按粒度组织短期与长期记忆的架构模式",
                tags=["agent-memory"],
                key_points=["Paper A 将事实与细节拆分为双层 [p.2]。"],
            )
        ],
    )
    plan2 = CompilePlan(
        primary_type="paper",
        primary_slug="paper-b",
        primary_title="Paper B: Graph Retrieval",
        primary_summary="在分层记忆上叠加双路径检索",
        primary_tags=["agent-memory", "retrieval"],
        authors=["Bob"],
        year=2026,
        primary_body=(
            "# Paper B: Graph Retrieval\n\n"
            "## 核心方法\n基于 [[hierarchical-memory|分层记忆]] 扩展 [[paper-a|Paper A]]。\n"
        ),
        concepts=[
            ConceptUpdate(
                slug="hierarchical-memory",
                title="分层记忆",
                summary="按粒度组织短期与长期记忆的架构模式",
                tags=["retrieval"],
                key_points=["Paper B 引入双路径检索提升多跳召回 [p.1]。"],
                related_links=["paper-a"],
            )
        ],
    )

    fake_llm = FakeLLMClient([plan1, plan2])

    # First compile paper A
    res1 = compile_raw_file(vault, cfg, raw1, llm_client=fake_llm)
    assert not res1.skipped
    assert res1.primary_rel_path == "wiki/papers/paper-a.md"
    assert "wiki/concepts/hierarchical-memory.md" in res1.concept_rel_paths

    # Re-running paper A should skip via SHA-256 cache without consuming another plan
    res1_again = compile_raw_file(vault, cfg, raw1, llm_client=fake_llm)
    assert res1_again.skipped

    # Compile paper B — must incrementally enrich hierarchical-memory without erasing Paper A's bullet!
    res2 = compile_raw_file(vault, cfg, raw2, llm_client=fake_llm)
    assert not res2.skipped

    concept_text = (vault / "wiki" / "concepts" / "hierarchical-memory.md").read_text(encoding="utf-8")
    assert "Paper A 将事实与细节拆分为双层" in concept_text
    assert "Paper B 引入双路径检索提升多跳召回" in concept_text
    assert "raw/papers/2026-paper-a.md" in concept_text
    assert "raw/papers/2026-paper-b.md" in concept_text

    # Deterministic lint must report 0 errors and 0 orphan warnings!
    lint_report = run_deterministic_lint(vault)
    assert lint_report.error_count == 0
    assert lint_report.warn_count == 0

    # Query + save synthesis back to wiki/synthesis/
    qres = answer_query(vault, cfg, "对比 Paper A 和 Paper B 的分层记忆", save=True, llm_client=fake_llm)
    assert len(qres.pages_used) >= 2
    assert qres.saved_rel_path is not None
    assert (vault / qres.saved_rel_path).is_file()

    # Context pack for web GPT/Gemini/Claude
    pack_res = build_context_pack(vault, "分层记忆", copy_to_clipboard=False)
    assert len(pack_res.pages) >= 2
    assert "Personal LLM Wiki Context Pack" in pack_res.bundle_text
    assert pack_res.estimated_tokens > 0

    # Minimal 3-tool MCP server registration smoke test
    mcp_server = create_mcp_server(vault)
    tool_names = set(mcp_server._tool_manager._tools.keys())
    assert tool_names == {"wiki_overview", "wiki_search", "wiki_read_slice"}


def test_cli_smoke(tmp_path: Path) -> None:
    runner = CliRunner()
    vault = tmp_path / "cli-vault"

    r_init = runner.invoke(app, ["init", str(vault), "--provider", "deepseek"])
    assert r_init.exit_code == 0

    r_status = runner.invoke(app, ["status", "--vault", str(vault)])
    assert r_status.exit_code == 0
    assert "deepseek" in r_status.stdout

    r_lint = runner.invoke(app, ["lint", "--vault", str(vault)])
    assert r_lint.exit_code == 0
    assert "0 errors" in r_lint.stdout
