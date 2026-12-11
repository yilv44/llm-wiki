"""Tests for FTS5 bilingual bigrams, status awareness, Index-First routing, and section slicing."""

from __future__ import annotations

from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from llm_wiki.config import load_config
from llm_wiki.llm.base import BaseLLMClient
from llm_wiki.models import LLMUsage, PageFrontmatter
from llm_wiki.retrieval import IndexRoutePlan, extract_relevant_sections, retrieve_pages
from llm_wiki.store import WikiStore, build_fts_query
from llm_wiki.vault import init_vault, rebuild_index_md, write_project_page, write_wiki_page

T = TypeVar("T", bound=BaseModel)


class FakeRouterLLM(BaseLLMClient):
    model_name = "fake-router"

    def __init__(self, plan: IndexRoutePlan) -> None:
        self._plan = plan

    def generate_text(self, system: str, user: str) -> tuple[str, LLMUsage]:
        return "ok", LLMUsage()

    def generate_json(self, system: str, user: str, schema: type[T]) -> tuple[T, LLMUsage]:
        return schema.model_validate(self._plan.model_dump()), LLMUsage(
            prompt_tokens=300, cache_hit_tokens=200, cache_miss_tokens=100, completion_tokens=60, total_tokens=360
        )


def test_build_fts_query_uses_cjk_bigrams_and_drops_stopwords() -> None:
    expr = build_fts_query("为什么 DemoProj 采用自适应路由？")
    assert '"DemoProj"' in expr
    assert '"自 适 应 路 由"' in expr
    assert '"自 适"' in expr
    # Stop characters should not pollute the FTS expression
    assert '"为"' not in expr
    assert '"什"' not in expr


def test_status_aware_fts5_and_index_first_fusion(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, provider="deepseek")
    cfg = load_config(vault)

    # Create an active decision, a superseded decision, and an English-only concept page
    write_project_page(
        vault,
        "demo-proj",
        "decisions",
        "demo-proj-dec-old-graph",
        PageFrontmatter(
            type="project",
            title="旧方案：多步图聚类",
            summary="已被取代的重型图聚类方案",
            status="superseded",
            project="demo-proj",
            project_role="decision",
            superseded_by="demo-proj-dec-bucket",
        ),
        "# 旧方案\n\n多步图聚类维护成本过高。\n",
    )
    write_project_page(
        vault,
        "demo-proj",
        "decisions",
        "demo-proj-dec-bucket",
        PageFrontmatter(
            type="project",
            title="最终聚类方案：规则分桶",
            summary="当前采用的轻量分桶聚类方案",
            status="active",
            project="demo-proj",
            project_role="decision",
        ),
        "# 最终聚类方案\n\n采用轻量规则分桶替代旧聚类方案，细节见 Case-42 案例。\n",
    )
    write_wiki_page(
        vault,
        "concept",
        "adaptive-routing",
        PageFrontmatter(
            type="concept",
            title="Adaptive Routing",
            summary="Decide whether retrieved context is sufficient before expanding",
            tags=["retrieval"],
        ),
        "# Adaptive Routing\n\nDecides when to stop reading additional wiki pages.\n",
    )
    rebuild_index_md(vault)
    store = WikiStore(vault)
    store.rebuild()

    # Local FTS5 should rank active clustering decision above superseded one for current-state query
    hits = store.search("聚类方案", limit=5)
    assert hits[0].slug == "demo-proj-dec-bucket"

    # Index-First Router bridges Chinese query -> English concept page + lexical complement catches Case-42
    fake_router = FakeRouterLLM(
        IndexRoutePlan(
            intent="fact_lookup",
            selected_slugs=["adaptive-routing"],
            lexical_queries=["Case-42"],
        )
    )
    ret = retrieve_pages(
        vault,
        cfg,
        "自适应路由和 Case-42 案例是什么？",
        max_pages=3,
        use_index_router=True,
        llm_client=fake_router,
    )
    slugs = [p.slug for p in ret.pages]
    assert slugs[0] == "adaptive-routing"
    assert "demo-proj-dec-bucket" in slugs
    assert ret.route_mode == "index-router+fts5"


def test_extract_relevant_sections_preserves_matching_tail_section() -> None:
    body = (
        "# Long Paper\n\nShort intro.\n\n"
        "## Background\n\n" + ("Filler background text. " * 200) + "\n\n"
        "## Experiments\n\n" + ("Unrelated experiment filler. " * 200) + "\n\n"
        "## Adaptive Stopping Evaluation\n\nPilot run evaluated 25 queries using 12,340 tokens.\n"
    )
    sliced = extract_relevant_sections(body, ["Adaptive Stopping", "Evaluation"], max_chars=800)
    assert "12,340 tokens" in sliced
    assert "Short intro." in sliced


def test_lazy_topk_reads_fingerprint_and_streaming(tmp_path: Path, monkeypatch) -> None:
    import llm_wiki.retrieval as retrieval_mod
    from llm_wiki.query import answer_query

    vault = tmp_path / "vault"
    init_vault(vault, vault_name="Speed Test")
    cfg = load_config(vault)

    for i in range(10):
        write_wiki_page(
            vault,
            "concept",
            f"topic-{i:02d}",
            PageFrontmatter(
                type="concept",
                title=f"Distributed KV Topic {i}",
                summary=f"Notes on serving optimization #{i}.",
                sources=["raw/papers/demo.md"],
            ),
            f"# Topic {i}\n\nDetails about KV cache offloading and token budget #{i}.\n",
        )
    rebuild_index_md(vault)
    store = WikiStore(vault)
    assert store.ensure_fresh() is True
    # Unchanged vault should NOT rebuild
    assert store.ensure_fresh() is False

    # Count actual disk reads during retrieve_pages with max_pages=3
    orig_read = retrieval_mod.read_wiki_page
    reads: list[Path] = []

    def _counting_read(vp: Path, md_path: Path):
        reads.append(md_path)
        return orig_read(vp, md_path)

    monkeypatch.setattr(retrieval_mod, "read_wiki_page", _counting_read)
    ret = retrieve_pages(vault, cfg, "KV cache offloading", max_pages=3, use_index_router=False)
    assert len(ret.pages) == 3
    assert len(reads) == 3  # Only read Top-3 files, NOT all 10!

    # Manual edit in Obsidian invalidates stat fingerprint cleanly
    edited = vault / "wiki" / "concepts" / "topic-09.md"
    edited.write_text(edited.read_text(encoding="utf-8") + "\nUniqueManualKeywordXYZ\n", encoding="utf-8")
    assert store.ensure_fresh() is True
    hits = store.search("UniqueManualKeywordXYZ", limit=3)
    assert hits and hits[0].slug == "topic-09"

    # Streaming query callback test
    class _StreamFakeLLM(BaseLLMClient):
        model_name = "fake-stream"

        def generate_text(self, system: str, user: str) -> tuple[str, LLMUsage]:
            return "full answer", LLMUsage(total_tokens=15)

        def generate_text_stream(self, system: str, user: str, *, on_chunk=None) -> tuple[str, LLMUsage]:
            for part in ("第一段 ", "第二段"):
                if on_chunk:
                    on_chunk(part)
            return "第一段 第二段", LLMUsage(prompt_tokens=10, cache_hit_tokens=8, completion_tokens=5, total_tokens=15)

        def generate_json(self, system: str, user: str, schema: type[T]) -> tuple[T, LLMUsage]:
            raise AssertionError("Should not route in fast mode")

    received: list[str] = []
    qres = answer_query(
        vault,
        cfg,
        "KV cache",
        fast=True,
        stream=True,
        on_chunk=received.append,
        llm_client=_StreamFakeLLM(),
    )
    assert received == ["第一段 ", "第二段"]
    assert qres.answer == "第一段 第二段"
    assert qres.usage.cache_hit_tokens == 8
