"""Tests for Option-3 phased project evolution planner, rolling compiler, and decision supersession."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from llm_wiki.config import load_config
from llm_wiki.lint import run_deterministic_lint
from llm_wiki.llm.base import BaseLLMClient
from llm_wiki.models import LLMUsage
from llm_wiki.project_compiler import (
    DecisionDraft,
    ExperimentDraft,
    FinalProjectSynthesis,
    PhaseClusterDraft,
    PhaseCompileOutput,
    PlanClusteringOutput,
    SessionMapBatch,
    SessionMapItem,
    SupersededUpdate,
    compile_project_from_plan,
    generate_project_plan,
)
from llm_wiki.store import WikiStore
from llm_wiki.vault import init_vault, read_wiki_page

T = TypeVar("T", bound=BaseModel)


class FakeProjectLLM(BaseLLMClient):
    model_name = "fake-deepseek-chat"

    def __init__(self, responses: list[BaseModel]) -> None:
        self._responses = list(responses)

    def generate_text(self, system: str, user: str) -> tuple[str, LLMUsage]:
        return "ok", LLMUsage(prompt_tokens=50, completion_tokens=20, total_tokens=70)

    def generate_json(self, system: str, user: str, schema: type[T]) -> tuple[T, LLMUsage]:
        obj = self._responses.pop(0)
        return schema.model_validate(obj.model_dump()), LLMUsage(
            prompt_tokens=200, completion_tokens=100, total_tokens=300
        )


def test_option3_plan_and_rolling_compile_with_supersession(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, provider="deepseek")
    cfg = load_config(vault)

    raw_dir = vault / "raw" / "projects" / "demo-proj"
    raw_dir.mkdir(parents=True, exist_ok=True)
    sessions = [
        {
            "session_id": "s-noise",
            "source_tool": "codex",
            "source_origin": "vscode",
            "title": "Hi",
            "cwd": "/workspace/demo-project",
            "started_at": "2026-03-30T10:00:00",
            "updated_at": "2026-03-30T10:01:00",
            "turn_count": 1,
            "char_count": 10,
            "turns": [{"idx": 1, "role": "user", "text": "hi"}],
        },
        {
            "session_id": "s-v1",
            "source_tool": "codex",
            "source_origin": "vscode",
            "title": "V1 Flat Cache Prototype",
            "cwd": "/workspace/demo-project/core",
            "started_at": "2026-04-01T10:00:00",
            "updated_at": "2026-04-01T12:00:00",
            "turn_count": 4,
            "char_count": 600,
            "turns": [
                {"idx": 1, "role": "user", "text": "Let's test a flat single-file cache on Bench-A." * 5},
                {"idx": 2, "role": "assistant", "text": "Implemented V1 flat cache; score 72%, misses nested links." * 5},
            ],
        },
        {
            "session_id": "s-v2",
            "source_tool": "codex",
            "source_origin": "vscode",
            "title": "Pivot to Tiered Index Engine",
            "cwd": "/workspace/demo-project/v2",
            "started_at": "2026-06-15T10:00:00",
            "updated_at": "2026-06-15T14:00:00",
            "turn_count": 4,
            "char_count": 700,
            "turns": [
                {"idx": 1, "role": "user", "text": "V1 drops context links. Switch to a two-tier local index." * 5},
                {"idx": 2, "role": "assistant", "text": "Bench-A score improved to 81.5% while cutting latency by 35%." * 5},
            ],
        },
    ]
    (raw_dir / "sessions-slim.jsonl").write_text(
        "\n".join(json.dumps(s, ensure_ascii=False) for s in sessions) + "\n",
        encoding="utf-8",
    )

    fake_llm = FakeProjectLLM(
        [
            # 1. Map batch
            SessionMapBatch(
                items=[
                    SessionMapItem(
                        session_id="s-v1",
                        importance="high",
                        category="architecture",
                        one_liner="验证 V1 扁平缓存原型并定位嵌套引用缺失",
                        key_points=["V1 得分 72%"],
                    ),
                    SessionMapItem(
                        session_id="s-v2",
                        importance="high",
                        category="architecture",
                        one_liner="转向双层本地索引与按需加载架构",
                        key_points=["Bench-A 81.5%，延迟降 35%"],
                    ),
                ]
            ),
            # 2. Cluster phases
            PlanClusteringOutput(
                project_title="DemoProj 项目演进",
                phases=[
                    PhaseClusterDraft(
                        slug="phase-01-v1-prototype",
                        title="阶段一：扁平缓存原型探索",
                        goal="验证初始基线并暴露信息丢失问题",
                        session_ids=["s-v1"],
                    ),
                    PhaseClusterDraft(
                        slug="phase-02-tiered-index-pivot",
                        title="阶段二：双层索引转向与验证",
                        goal="引入双层本地索引与按需读取",
                        session_ids=["s-v2"],
                    ),
                ],
            ),
            # 3. Compile Phase 1
            PhaseCompileOutput(
                phase_summary="完成 V1 扁平缓存原型并定位嵌套关联丢失瓶颈。",
                phase_body="# 阶段一：扁平缓存原型探索\n\n探索初始扁平缓存方案 [2026-04-01]。",
                timeline_milestones=["2026-04-01：实现 V1 扁平缓存原型。"],
                decisions=[
                    DecisionDraft(
                        slug="flat-cache",
                        title="V1 扁平缓存存储",
                        summary="以单文件扁平缓存保存索引",
                        markdown_body="# V1 扁平缓存\n\n初期尝试单层扁平结构以简化实现。",
                    )
                ],
                updated_overview_snapshot="当前处于 V1 扁平缓存阶段，存在嵌套关联丢失问题。",
            ),
            # 4. Compile Phase 2 (supersedes Phase 1 decision!)
            PhaseCompileOutput(
                phase_summary="推翻 V1 扁平缓存，确立双层本地索引架构。",
                phase_body="# 阶段二：双层索引转向\n\n提出双层本地索引并完成验证 [2026-06-15]。",
                timeline_milestones=["2026-06-15：转向双层本地索引，Bench-A 达 81.5%。"],
                decisions=[
                    DecisionDraft(
                        slug="tiered-local-index",
                        title="双层本地索引与按需加载",
                        summary="拆分轻量目录与正文切片，延迟降低 35%",
                        supersedes=["flat-cache"],
                        markdown_body="# 双层本地索引\n\n替代 [[demo-proj-dec-flat-cache]]。",
                    )
                ],
                superseded_existing_decisions=[
                    SupersededUpdate(
                        old_slug="demo-proj-dec-flat-cache",
                        replaced_by="tiered-local-index",
                        reason="扁平缓存在多跳关联查询上漏召回严重。",
                    )
                ],
                experiments=[
                    ExperimentDraft(
                        slug="bench-a-v2-eval",
                        title="Bench-A V2 双层索引评测",
                        summary="得分 81.5%，延迟降低 35%",
                        markdown_body="# Bench-A V2 评测\n\n验证双层本地索引与切片读取收益。",
                    )
                ],
                updated_overview_snapshot="DemoProj 最终定型为双层本地索引 + 按需切片架构。",
            ),
            # 5. Final overview + timeline synthesis
            FinalProjectSynthesis(
                overview_summary="DemoProj 从扁平缓存演进到双层本地索引的完整复盘。",
                overview_body="# DemoProj 项目总览\n\n最终架构采用 [[demo-proj-dec-tiered-local-index|双层本地索引]]。",
                mermaid_evolution='flowchart LR\n  P1["阶段一：扁平缓存"] --> P2["阶段二：双层本地索引"]',
            ),
        ]
    )

    plan_res = generate_project_plan(vault, cfg, "demo-proj", llm_client=fake_llm)
    assert plan_res.plan_path.is_file()
    assert plan_res.included_sessions == 2
    assert plan_res.skipped_sessions == 1
    assert plan_res.phase_count == 2

    comp_res = compile_project_from_plan(vault, cfg, "demo-proj", llm_client=fake_llm)
    assert comp_res.phases_compiled == 2
    assert comp_res.decisions_written == 2
    assert comp_res.decisions_superseded == 1
    assert comp_res.experiments_written == 1

    # Verify old decision was deterministically marked `superseded`!
    old_dec = read_wiki_page(
        vault, vault / "wiki" / "projects" / "demo-proj" / "decisions" / "demo-proj-dec-flat-cache.md"
    )
    assert old_dec.frontmatter.status == "superseded"
    assert old_dec.frontmatter.superseded_by == "demo-proj-dec-tiered-local-index"
    assert "已被替代（Superseded）" in old_dec.body

    # Verify FTS5 indexes project pages & Lint passes with 0 errors and 0 warnings!
    hits = WikiStore(vault).search("双层本地索引")
    assert any(h.slug == "demo-proj-dec-tiered-local-index" for h in hits)

    lint = run_deterministic_lint(vault)
    assert lint.error_count == 0
    assert lint.warn_count == 0
