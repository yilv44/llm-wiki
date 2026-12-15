"""Tests for Compiler v2: reference stripping, dynamic catalog, domains, typed relations, and batch compile."""

from __future__ import annotations

from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from llm_wiki.compiler import (
    _build_stable_catalog,
    _prepare_raw_excerpt,
    _strip_low_value_tail,
    backfill_vault_domains,
    compile_raw_batch,
    compile_raw_file,
    infer_domain,
)
from llm_wiki.concepts import (
    ConceptEncyclopediaPlan,
    archive_or_merge_concept,
    author_concept_page,
    suggest_concept_candidates,
)
from llm_wiki.config import load_config
from llm_wiki.lint import run_deterministic_lint
from llm_wiki.llm.base import BaseLLMClient
from llm_wiki.models import (
    CompilePlan,
    ConceptUpdate,
    LLMUsage,
    PageFrontmatter,
    PageRelation,
)
from llm_wiki.site_builder import build_editorial_site
from llm_wiki.store import WikiStore
from llm_wiki.vault import init_vault, read_wiki_page, write_project_page, write_wiki_page

T = TypeVar("T", bound=BaseModel)


class _RecordingMockLLM(BaseLLMClient):
    model_name = "mock-deepseek"

    def __init__(self, plans_by_hint: dict[str, CompilePlan]) -> None:
        self.plans_by_hint = plans_by_hint
        self.captured_prompts: list[str] = []

    def generate_text(self, system_prompt: str, user_prompt: str) -> tuple[str, LLMUsage]:
        return "ok", LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15)

    def generate_json(self, system_prompt: str, user_prompt: str, schema: type[T]) -> tuple[T, LLMUsage]:
        self.captured_prompts.append(user_prompt)
        for hint, plan in self.plans_by_hint.items():
            if hint in user_prompt:
                return plan, LLMUsage(prompt_tokens=1000, cache_hit_tokens=500, completion_tokens=300, total_tokens=1300)  # type: ignore[return-value]
        raise AssertionError(f"No mock plan matched prompt: {user_prompt[:200]}")


def test_strip_references_preserves_conclusion_and_zotero_notes() -> None:
    zotero = "## My Zotero Highlights & Notes\n\n- [p.2] Critical highlight on KV cache.\n\n"
    body = "## Paper Text\n\n" + ("Method and experiments text. " * 300) + "\n\n## Conclusion\n\nKey takeaway!\n\n"
    refs = "## References\n\n" + ("[1] Author et al. 2024. Some long bibliography entry.\n" * 400)
    captured = "\n\n## Captured Context\n\nUser forwarded note."
    raw = zotero + body + refs + captured

    stripped = _strip_low_value_tail(raw)
    assert "Critical highlight on KV cache" in stripped
    assert "Key takeaway!" in stripped
    assert "User forwarded note." in stripped
    assert "Some long bibliography entry." not in stripped
    assert len(stripped) < len(raw) * 0.5

    excerpt = _prepare_raw_excerpt(raw, max_chars=25000, strip_references=True)
    assert "Key takeaway!" in excerpt
    assert "Some long bibliography entry." not in excerpt


def test_stable_catalog_never_truncated_by_large_project_section(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, vault_name="Catalog Test")
    cfg = load_config(vault)

    # Create 50 verbose project pages that would have pushed Concepts/Papers past 12k chars in old index.md
    for i in range(50):
        write_project_page(
            vault,
            "demo-proj",
            "decisions",
            f"demo-dec-{i:02d}",
            PageFrontmatter(
                type="project",
                title=f"Demo Decision {i:02d}",
                summary="Long summary " * 25,
                project="demo-proj",
                project_role="decision",
                domain="agent-memory",
            ),
            "Body\n",
        )
    write_wiki_page(
        vault,
        "concept",
        "paged-attention",
        PageFrontmatter(type="concept", title="PagedAttention", domain="ai-infra", summary="KV block paging"),
        "# PagedAttention\n",
    )
    write_wiki_page(
        vault,
        "paper",
        "vllm-paper",
        PageFrontmatter(type="paper", title="vLLM Serving", domain="ai-infra", summary="High throughput serving"),
        "# vLLM\n",
    )

    store = WikiStore(vault)
    store.rebuild()
    catalog, valid_slugs = _build_stable_catalog(store, cfg)
    assert "paged-attention" in catalog
    assert "vllm-paper" in catalog
    assert "demo-dec-00" not in catalog  # Projects don't bloat the stable catalog prefix!
    assert "demo-dec-00" in valid_slugs  # But project slugs remain valid targets for typed relations!


def test_compile_v2_domains_typed_relations_no_auto_synthesis_and_batch(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, vault_name="Compile v2 Test")
    cfg = load_config(vault)

    write_wiki_page(
        vault,
        "paper",
        "megatron-lm",
        PageFrontmatter(type="paper", title="Megatron-LM", domain="ai-infra", summary="Tensor parallelism"),
        "# Megatron-LM\n",
    )
    WikiStore(vault).rebuild()

    raw_a = vault / "raw" / "papers" / "yatt-framework.md"
    raw_a.write_text("# YATT RL Training Framework\n\nColocation placement and rollout engine.\n", encoding="utf-8")
    raw_b = vault / "raw" / "web" / "sglang-blog.md"
    raw_b.write_text("# SGLang RadixAttention Blog\n\nKV cache prefix reuse in serving.\n", encoding="utf-8")

    plan_a = CompilePlan(
        primary_type="paper",
        content_kind="paper",
        domain="ai-infra",
        topic="rl-training-framework",
        primary_slug="yatt-framework",
        primary_title="YATT RL Training Framework",
        primary_summary="Production RLHF training engine.",
        primary_tags=["ai-infra", "rlhf"],
        primary_body="## 核心方法\n\nBuilds on [[megatron-lm|Megatron-LM]] with [[colocation-placement|Colocation]].",
        relations=[
            PageRelation(type="extends", target="megatron-lm", note="Uses 3D parallelism backend"),
            PageRelation(type="compares", target="nonexistent-phantom-slug", note="Should be dropped"),
        ],
        concepts=[
            ConceptUpdate(
                slug="colocation-placement",
                title="Colocation Placement",
                summary="Sharing GPU pools between actor and rollout.",
                key_points=["Eliminates idle bubbles"],
            )
        ],
        synthesis_title="Should Be Skipped By Default",
        synthesis_body="Ignored unless auto_synthesis=True",
    )
    plan_b = CompilePlan(
        primary_type="source",
        content_kind="engineering",
        domain="ai-infra",
        topic="llm-serving",
        primary_slug="sglang-radix",
        primary_title="SGLang RadixAttention",
        primary_summary="Prefix-tree KV cache reuse.",
        primary_tags=["serving", "kv-cache"],
        primary_body="## 核心架构与关键机制\n\nRadix tree for KV cache reuse.",
        relations=[PageRelation(type="compares", target="megatron-lm", note="Inference vs training focus")],
        concepts=[],
    )

    mock = _RecordingMockLLM({"YATT RL Training": plan_a, "SGLang RadixAttention": plan_b})
    # Default auto_create_concepts=False: brand-new concept stubs must NOT be minted during ingest
    batch_outcomes = compile_raw_batch(vault, cfg, [raw_a, raw_b], llm_client=mock)
    assert len(batch_outcomes) == 2
    assert len(mock.captured_prompts) == 2

    # Shared cache-friendly prefix must be byte-identical across batch calls!
    prefix_a = mock.captured_prompts[0].split("## BM25 Related Existing Pages")[0]
    prefix_b = mock.captured_prompts[1].split("## BM25 Related Existing Pages")[0]
    assert prefix_a == prefix_b

    res_a = batch_outcomes[0][1]
    assert not isinstance(res_a, Exception)
    assert res_a.synthesis_rel_path is None  # auto_synthesis=False prevented one-off synthesis spam
    assert res_a.concept_rel_paths == []  # auto_create_concepts=False prevented unrequested stub creation
    assert res_a.domain == "ai-infra"
    assert not (vault / "wiki" / "concepts" / "colocation-placement.md").exists()

    # Now pre-create an existing concept with `## 相关页面` and recompile with force=True:
    # must enrich it cleanly BEFORE `## 相关页面` (never after!)
    write_wiki_page(
        vault,
        "concept",
        "colocation-placement",
        PageFrontmatter(type="concept", title="Colocation Placement", domain="ai-infra", summary="GPU sharing"),
        "# Colocation Placement\n\n## 库内文献与系统案例\n\n- Old case\n\n## 相关页面\n\n- [[megatron-lm]]\n",
    )
    res_a2 = compile_raw_file(vault, cfg, raw_a, force=True, llm_client=mock)
    assert "wiki/concepts/colocation-placement.md" in res_a2.concept_rel_paths
    c_body = (vault / "wiki" / "concepts" / "colocation-placement.md").read_text(encoding="utf-8")
    assert c_body.index("### 来自 [[yatt-framework") < c_body.index("## 相关页面")

    page_a = read_wiki_page(vault, vault / "wiki" / "papers" / "yatt-framework.md")
    assert page_a.frontmatter.domain == "ai-infra"
    assert page_a.frontmatter.topic == "rl-training-framework"
    assert len(page_a.frontmatter.relations) == 1
    assert page_a.frontmatter.relations[0].target == "megatron-lm"

    concept_page = read_wiki_page(vault, vault / "wiki" / "concepts" / "colocation-placement.md")
    assert concept_page.frontmatter.domain == "ai-infra"

    store = WikiStore(vault)
    typed_megatron = store.get_typed_links("megatron-lm")
    incoming_types = {(r["type"], r["slug"]) for r in typed_megatron["incoming"]}
    assert ("extends", "yatt-framework") in incoming_types
    assert ("compares", "sglang-radix") in incoming_types

    # Editorial site embeds domains + typed relations cleanly
    index_html, page_cnt, _ = build_editorial_site(vault)
    assert page_cnt == 4
    data_js = (index_html.parent / "wiki-data.js").read_text(encoding="utf-8")
    assert '"domains"' in data_js
    assert '"relations_in"' in data_js


def test_deterministic_domain_inference_and_backfill(tmp_path: Path) -> None:
    assert infer_domain(title="vLLM PagedAttention Serving", tags=["kv-cache"]) == "ai-infra"
    assert infer_domain(title="GRPO Agentic RL Post-Training", tags=["rlhf", "reward-model"]) == "agentic-rl"
    assert infer_domain(title="EverMemOS Long-Term Memory", tags=["longmemeval"]) == "agent-memory"
    assert infer_domain(title="Random Notes", tags=[]) == "general"

    vault = tmp_path / "vault"
    init_vault(vault, vault_name="Backfill Test")
    cfg = load_config(vault)
    write_wiki_page(
        vault,
        "paper",
        "grpo-paper",
        PageFrontmatter(type="paper", title="GRPO Reasoning RL", tags=["rlhf", "grpo"]),
        "# GRPO\n",
    )
    counts = backfill_vault_domains(vault, cfg)
    assert counts["_updated"] == 1
    assert counts["agentic-rl"] == 1
    updated = read_wiki_page(vault, vault / "wiki" / "papers" / "grpo-paper.md")
    assert updated.frontmatter.domain == "agentic-rl"


class _MockConceptAuthorLLM(BaseLLMClient):
    model_name = "mock-concept-author"

    def generate_text(self, system_prompt: str, user_prompt: str) -> tuple[str, LLMUsage]:
        return "", LLMUsage()

    def generate_json(self, system_prompt: str, user_prompt: str, schema: type[T]) -> tuple[T, LLMUsage]:
        plan = ConceptEncyclopediaPlan(
            slug="paged-attention",
            title="PagedAttention（分页注意力）",
            summary="借鉴操作系统虚拟内存分页思想，将 KV Cache 拆分为非连续固定块以消除显存碎片。",
            domain="ai-infra",
            topic="llm-serving",
            tags=["kv-cache", "serving"],
            relations=[PageRelation(type="applied_in", target="vllm-paper", note="Core KV allocator")],
            body=(
                "## 一句话本质\n\n将 KV Cache 按固定块分页管理。\n\n"
                "## 为什么需要它（核心痛点）\n\n连续预分配导致内部/外部显存碎片严重。\n\n"
                "## 核心原理与工作机制\n\n逻辑块到物理块经 Block Table 映射。\n\n"
                "## 关键权衡与适用边界\n\n显存利用率大幅提升，代价是少量间接寻址开销。\n\n"
                "## 易混概念辨析\n\n与 FlashAttention 正交：后者优化计算 IO，前者优化显存管理。\n\n"
                "## 库内文献与系统案例\n\n- [[vllm-paper|vLLM Serving]] 首次在生产推理中落地。\n\n"
                "## 相关页面\n\n- [[vllm-paper|vLLM Serving]]\n"
            ),
        )
        return plan, LLMUsage(prompt_tokens=800, completion_tokens=400, total_tokens=1200)  # type: ignore[return-value]


def test_concept_encyclopedia_author_candidates_and_clean_merge_archive(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, vault_name="Concept Author Test")
    cfg = load_config(vault)

    write_wiki_page(
        vault,
        "paper",
        "vllm-paper",
        PageFrontmatter(type="paper", title="vLLM Serving", domain="ai-infra", tags=["kv-cache", "serving"]),
        "# vLLM\n\nUses [[paged-attention|PagedAttention]] and [[noisy-stub|Noisy Stub]] and [[old-alias|Old Alias]].\n",
    )
    write_wiki_page(
        vault,
        "paper",
        "sglang-paper",
        PageFrontmatter(type="paper", title="SGLang", domain="ai-infra", tags=["kv-cache"]),
        "# SGLang\n\nAlso relies on [[paged-attention|PagedAttention]].\n",
    )
    write_wiki_page(
        vault,
        "concept",
        "noisy-stub",
        PageFrontmatter(type="concept", title="Noisy Stub", domain="ai-infra", sources=["raw/papers/a.md"]),
        "# Noisy Stub\n\nLow-value single-paper stub.\n",
    )
    write_wiki_page(
        vault,
        "concept",
        "old-alias",
        PageFrontmatter(type="concept", title="Old Alias", domain="ai-infra", sources=["raw/papers/b.md"], tags=["legacy"]),
        "# Old Alias\n\nDuplicate concept.\n",
    )
    WikiStore(vault).rebuild()

    # 1. Zero-token candidate discovery should surface both broken link `paged-attention` and tag `kv-cache`
    cands = suggest_concept_candidates(vault, min_mentions=2)
    cand_slugs = [c.suggested_slug for c in cands]
    assert "paged-attention" in cand_slugs
    assert "kv-cache" in cand_slugs

    # 2. Author standalone encyclopedia entry
    res = author_concept_page(vault, cfg, "PagedAttention", domain="ai-infra", llm_client=_MockConceptAuthorLLM())
    assert res.slug == "paged-attention"
    assert not res.rewritten
    assert "vllm-paper" in res.grounded_pages
    created = read_wiki_page(vault, vault / res.rel_path)
    assert created.frontmatter.status == "active"
    assert "## 一句话本质" in created.body
    assert "## 易混概念辨析" in created.body

    # 3. Merge duplicate `old-alias` into `paged-attention`
    merge_res = archive_or_merge_concept(vault, "old-alias", merge_into="paged-attention")
    assert not (vault / "wiki" / "concepts" / "old-alias.md").exists()
    assert merge_res.merged_into == "paged-attention"
    vllm_after_merge = read_wiki_page(vault, vault / "wiki" / "papers" / "vllm-paper.md")
    assert "[[paged-attention|Old Alias]]" in vllm_after_merge.body
    merged_target = read_wiki_page(vault, vault / "wiki" / "concepts" / "paged-attention.md")
    assert "raw/papers/b.md" in merged_target.frontmatter.sources

    # 4. Archive noisy stub (demotes links to plain text -> zero broken wikilinks!)
    arch_res = archive_or_merge_concept(vault, "noisy-stub")
    assert not (vault / "wiki" / "concepts" / "noisy-stub.md").exists()
    assert arch_res.merged_into is None
    vllm_after_arch = read_wiki_page(vault, vault / "wiki" / "papers" / "vllm-paper.md")
    assert "[[noisy-stub" not in vllm_after_arch.body
    assert "Noisy Stub" in vllm_after_arch.body

    # Deterministic lint must report 0 broken-link errors!
    lint = run_deterministic_lint(vault)
    broken_errs = [i for i in lint.issues if i.code == "BROKEN_WIKILINK"]
    assert broken_errs == []


def test_pdf_hero_figure_extraction_and_markdown_injection(tmp_path: Path) -> None:
    import pymupdf
    from llm_wiki.media import extract_hero_figure_from_pdf, inject_hero_image_markdown

    vault = tmp_path / "vault"
    init_vault(vault, vault_name="Media Test")

    # Build a synthetic paper PDF with a vector diagram above "Figure 1: System Architecture Overview"
    pdf_path = tmp_path / "sample_paper.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.draw_rect(pymupdf.Rect(90, 90, 260, 230), color=(0.15, 0.38, 0.92), fill=(0.92, 0.95, 1.0), width=2)
    page.draw_rect(pymupdf.Rect(330, 90, 510, 230), color=(0.02, 0.59, 0.41), fill=(0.92, 0.99, 0.96), width=2)
    page.draw_line(pymupdf.Point(260, 160), pymupdf.Point(330, 160), color=(0.1, 0.1, 0.1), width=2)
    page.insert_text((115, 165), "Planner Engine", fontsize=12)
    page.insert_text((360, 165), "Worker Pool", fontsize=12)
    page.insert_text((90, 265), "Figure 1: System Architecture Overview of Distributed Planner.", fontsize=10)
    doc.save(pdf_path)
    doc.close()

    fig = extract_hero_figure_from_pdf(pdf_path, vault, "dist-planner")
    assert fig is not None
    assert fig.source == "pdf_crop"
    assert fig.rel_path == "wiki/assets/dist-planner-fig1.png"
    assert "Architecture Overview" in fig.caption
    assert (vault / fig.rel_path).is_file()
    assert fig.width >= 320 and fig.height >= 140

    md = inject_hero_image_markdown("# Dist Planner\n\n> TL;DR\n\n## Core\nBody\n", fig.rel_path, fig.caption)
    assert "![](../assets/" not in md
    assert "../assets/dist-planner-fig1.png)" in md
    # Idempotent if already injected
    assert inject_hero_image_markdown(md, fig.rel_path, fig.caption) == md


def test_ask_query_focus_history_and_save_note(tmp_path: Path) -> None:
    from llm_wiki.query import answer_query, save_query_answer

    class _StreamMockLLM(BaseLLMClient):
        model_name = "mock-stream"
        last_prompt: str = ""

        def generate_text(self, system_prompt: str, user_prompt: str) -> tuple[str, LLMUsage]:
            self.last_prompt = user_prompt
            return "回答引用 [[vllm-paper|vLLM]]。", LLMUsage(prompt_tokens=300, completion_tokens=80, total_tokens=380)

        def generate_text_stream(self, system_prompt: str, user_prompt: str, on_chunk=None):
            self.last_prompt = user_prompt
            chunks = ["回答引用 ", "[[vllm-paper|vLLM]]", " 的分页机制。"]
            if on_chunk:
                for c in chunks:
                    on_chunk(c)
            return "".join(chunks), LLMUsage(
                prompt_tokens=400, cache_hit_tokens=200, cache_miss_tokens=200, completion_tokens=60, total_tokens=460
            )

        def generate_json(self, system_prompt: str, user_prompt: str, schema: type[T]) -> tuple[T, LLMUsage]:
            raise NotImplementedError

    vault = tmp_path / "vault"
    init_vault(vault, vault_name="Ask Test")
    cfg = load_config(vault)
    write_wiki_page(
        vault,
        "paper",
        "vllm-paper",
        PageFrontmatter(type="paper", title="vLLM Serving", domain="ai-infra", sources=["raw/papers/vllm.md"]),
        "# vLLM Serving\n\nPagedAttention splits KV cache into fixed blocks.\n",
    )
    write_wiki_page(
        vault,
        "paper",
        "mem-paper",
        PageFrontmatter(type="paper", title="Memory Agent", domain="agent-memory", sources=["raw/papers/mem.md"]),
        "# Memory Agent\n\nLong-term episodic memory retrieval.\n",
    )
    WikiStore(vault).rebuild()

    mock_llm = _StreamMockLLM()
    streamed: list[str] = []
    qres = answer_query(
        vault,
        cfg,
        "它怎么避免显存碎片？",
        fast=True,
        stream=True,
        domain="ai-infra",
        focus_slug="vllm-paper",
        history=[{"role": "user", "content": "介绍一下 vLLM"}],
        on_chunk=streamed.append,
        llm_client=mock_llm,
    )
    assert "".join(streamed) == qres.answer
    assert qres.pages_used[0].slug == "vllm-paper"
    assert "Recent Conversation Context" in mock_llm.last_prompt
    assert qres.est_cost_cny > 0

    slug, rel = save_query_answer(vault, cfg, qres.question, qres.answer, [p.slug for p in qres.pages_used], domain="ai-infra")
    assert rel.startswith("wiki/synthesis/")
    saved = read_wiki_page(vault, vault / rel)
    assert saved.frontmatter.domain == "ai-infra"
    assert "[[vllm-paper|vLLM Serving]]" in saved.body


def test_agentic_qa_parallel_tools_and_streaming(tmp_path: Path) -> None:
    from llm_wiki.agent_qa import answer_query_agentic
    from llm_wiki.llm.base import ChatTurnResult, ToolCallSpec
    from llm_wiki.radar import RadarItem, RadarStore
    from llm_wiki.vault import append_log

    class _MockAgentLLM(BaseLLMClient):
        model_name = "mock-agent"

        def __init__(self) -> None:
            self.calls: int = 0
            self.seen_tool_outputs: list[str] = []

        def generate_text(self, system: str, user: str) -> tuple[str, LLMUsage]:
            return "", LLMUsage()

        def generate_json(self, system: str, user: str, schema: type[T]) -> tuple[T, LLMUsage]:
            raise NotImplementedError

        def chat_stream_with_tools(self, messages, *, tools=None, tool_choice="auto", on_chunk=None, stage="agent_turn"):
            self.calls += 1
            if self.calls == 1:
                assert tools and len(tools) == 6
                # Verify static Core Map is present in system prefix
                assert "Core Non-Project Wiki Map" in messages[0]["content"]
                return ChatTurnResult(
                    content="",
                    tool_calls=[
                        ToolCallSpec(id="tc_1", name="get_activity_log", arguments='{"since_date": "2026-12-12"}'),
                        ToolCallSpec(id="tc_2", name="list_pages", arguments='{"created_after": "2026-12-12"}'),
                        ToolCallSpec(id="tc_3", name="search_radar", arguments='{"since_date": "2026-12-12", "min_score": 8.0}'),
                        ToolCallSpec(id="tc_4", name="read_page", arguments='{"slug": "new-rl-paper"}'),
                    ],
                    usage=LLMUsage(prompt_tokens=1500, cache_hit_tokens=0, cache_miss_tokens=1500, completion_tokens=60, total_tokens=1560),
                )
            for m in messages:
                if m.get("role") == "tool":
                    self.seen_tool_outputs.append(str(m.get("content") or ""))
            ans = "今天正式收录了 [[new-rl-paper|New RL Paper]]，此外 Radar 有 1 条高分精选。"
            if on_chunk:
                on_chunk(ans)
            return ChatTurnResult(
                content=ans,
                tool_calls=[],
                usage=LLMUsage(prompt_tokens=2400, cache_hit_tokens=1500, cache_miss_tokens=900, completion_tokens=50, total_tokens=2450),
            )

    vault = tmp_path / "vault"
    init_vault(vault, vault_name="Agentic QA Test")
    cfg = load_config(vault)
    write_wiki_page(
        vault,
        "paper",
        "old-paper",
        PageFrontmatter(type="paper", title="Old Paper", domain="agent-memory", created="2026-12-01", updated="2026-12-01"),
        "# Old Paper\n\nOld content.\n",
    )
    write_wiki_page(
        vault,
        "paper",
        "new-rl-paper",
        PageFrontmatter(type="paper", title="New RL Paper", domain="agentic-rl", created="2026-12-12", updated="2026-12-12"),
        "# New RL Paper\n\n## Core\nCascaded RL beats baseline.\n",
    )
    append_log(vault, "ingest", "New RL Paper", "- Primary: `[[new-rl-paper|New RL Paper]]`")
    RadarStore(vault).upsert_items(
        "2026-12-12",
        [
            RadarItem(
                id="rd_hot001",
                date="2026-12-12",
                title="vLLM Sleep GPU Sharing",
                url="https://example.com/vllm",
                score=8.8,
                category="ai_infra",
                status="pending",
            )
        ],
    )
    WikiStore(vault).rebuild()

    mock = _MockAgentLLM()
    steps_seen: list[dict] = []
    chunks_seen: list[str] = []
    res = answer_query_agentic(
        vault,
        cfg,
        "今天收录了哪些内容？",
        on_step=steps_seen.append,
        on_chunk=chunks_seen.append,
        llm_client=mock,
    )
    assert mock.calls == 2
    assert len(steps_seen) == 4
    assert "".join(chunks_seen) == res.answer
    assert any(p.slug == "new-rl-paper" for p in res.pages_used)
    assert res.route_mode == "agent (1 steps)"
    joined_tools = "\n".join(mock.seen_tool_outputs)
    assert "New RL Paper" in joined_tools
    assert "vLLM Sleep GPU Sharing" in joined_tools
    assert "Old Paper" not in mock.seen_tool_outputs[1]


def test_bidirectional_private_git_sync_with_muse_drop_and_secret_guard(tmp_path: Path) -> None:
    import subprocess
    from llm_wiki.git_sync import get_vault_git_status, setup_vault_git_sync, sync_vault_git
    from llm_wiki.radar import RadarStore

    bare_remote = tmp_path / "remote-private.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(bare_remote)], check=True, capture_output=True)

    vault = tmp_path / "vault"
    init_vault(vault, vault_name="Muse Sync Vault")
    cfg = load_config(vault)

    # Plant secrets & heavy raw/ archive that MUST NEVER be committed or pushed
    (vault / ".env").write_text("DEEPSEEK_API_KEY=sk-secret-do-not-sync\n", encoding="utf-8")
    (vault / "radar.toml").write_text('gdocs_inbox_id = "private-doc-id"\n', encoding="utf-8")
    raw_big = vault / "raw" / "projects" / "big.jsonl"
    raw_big.parent.mkdir(parents=True, exist_ok=True)
    raw_big.write_text('{"huge": true}\n', encoding="utf-8")

    write_wiki_page(
        vault,
        "paper",
        "vllm-sleep",
        PageFrontmatter(type="paper", title="vLLM Sleep Mode", domain="ai-infra"),
        "# vLLM Sleep Mode\n\nFrees GPU memory for RL trainer.\n",
    )

    setup_vault_git_sync(vault, cfg, remote_url=str(bare_remote), branch="main", include_raw=False)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=vault, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=vault, check=True)

    # 1. Initial push to bare remote
    res1 = sync_vault_git(vault, cfg, pull=True, push=True, scan_drops=True, use_llm_for_drops=False)
    assert res1.ok is True, res1.error
    assert res1.pushed_commits == 1

    # Verify secrets and raw/ are NOT present in the remote repo!
    tree_out = subprocess.run(
        ["git", "--git-dir", str(bare_remote), "ls-tree", "-r", "--name-only", "main"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "wiki/papers/vllm-sleep.md" in tree_out
    assert "README.md" in tree_out
    assert ".env" not in tree_out
    assert "radar.toml" not in tree_out
    assert "raw/projects/big.jsonl" not in tree_out
    assert ".wiki/" not in tree_out

    # 2. Simulate mobile Meta Muse pushing a new drop note to inbox/drops/ via GitHub
    muse_clone = tmp_path / "muse-clone"
    subprocess.run(["git", "clone", str(bare_remote), str(muse_clone)], check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "muse@example.com"], cwd=muse_clone, check=True)
    subprocess.run(["git", "config", "user.name", "Muse Mobile"], cwd=muse_clone, check=True)
    drop_file = muse_clone / "inbox" / "drops" / "2026-12-15-sglang-note.md"
    drop_file.parent.mkdir(parents=True, exist_ok=True)
    drop_file.write_text("# SGLang Note\n\nCheck https://github.com/sgl-project/sglang for RadixAttention.\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=muse_clone, check=True)
    subprocess.run(["git", "commit", "-m", "muse drop: sglang"], cwd=muse_clone, check=True, capture_output=True)
    subprocess.run(["git", "push", "origin", "main"], cwd=muse_clone, check=True, capture_output=True)

    # 3. Local PC pulls and auto-stages the Muse drop into RadarStore (0 LLM tokens in test)
    res2 = sync_vault_git(vault, cfg, pull=True, push=True, scan_drops=True, use_llm_for_drops=False)
    assert res2.ok is True, res2.error
    assert res2.pulled_commits == 1
    assert res2.drops_added == 1
    items = RadarStore(vault).list_items(days=7, status="all")
    assert any("github.com/sgl-project/sglang" in (it.primary_url or "") for it in items)

    st = get_vault_git_status(vault, cfg)
    assert st["enabled"] is True
    assert st["is_git_repo"] is True
    assert st["dirty_files"] == 0
