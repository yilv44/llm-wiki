"""Unit tests for vault initialization, FTS5 search, wikilinks, and deterministic lint."""

from __future__ import annotations

from pathlib import Path

import pytest

from llm_wiki.lint import run_deterministic_lint
from llm_wiki.models import PageFrontmatter
from llm_wiki.store import StateLedger, WikiStore, sha256_file
from llm_wiki.vault import (
    extract_wikilinks,
    init_vault,
    read_file_slice,
    rebuild_index_md,
    slugify,
    write_wiki_page,
)


def test_slugify_bilingual() -> None:
    assert slugify("AlphaNote: Fast Local Wiki!") == "alphanote-fast-local-wiki"
    assert slugify("2026年 知识库系统/调研") == "2026年-知识库系统-调研"


def test_extract_wikilinks_ignores_code() -> None:
    md = (
        "See [[alpha-page|Alpha]], [[Beta Page#sec1]], and table [[gamma-page\\|Gamma]].\n"
        "Inline `[[ignored-inline]]`.\n"
        "```\n[[ignored-fence]]\n```\n"
    )
    assert extract_wikilinks(md) == ["alpha-page", "Beta Page", "gamma-page"]


def test_vault_store_search_and_lint(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, provider="deepseek", zotero_dir=r"C:\demo\zotero")

    assert (vault / "wiki.toml").is_file()
    assert (vault / "AGENTS.md").is_file()
    assert (vault / "wiki" / "index.md").is_file()

    # Create immutable raw sources
    raw_p1 = vault / "raw" / "papers" / "alpha-paper.md"
    raw_p1.write_text("# AlphaPaper\n\n" + ("Detail content about local indexing. " * 100), encoding="utf-8")
    raw_p2 = vault / "raw" / "papers" / "beta-paper.md"
    raw_p2.write_text("# BetaPaper\n\n" + ("Structured retrieval design details. " * 100), encoding="utf-8")

    # Write wiki pages with cross-links
    write_wiki_page(
        vault,
        "paper",
        "alpha-paper",
        PageFrontmatter(
            type="paper",
            title="AlphaPaper 论文笔记",
            summary="面向本地知识库的分层检索方法",
            sources=["raw/papers/alpha-paper.md"],
            tags=["retrieval", "wiki"],
        ),
        "# AlphaPaper\n\n核心机制是 [[tiered-retrieval|分层检索机制]]，并与 [[beta-paper]] 对比。\n",
    )
    write_wiki_page(
        vault,
        "concept",
        "tiered-retrieval",
        PageFrontmatter(
            type="concept",
            title="分层检索机制",
            summary="先检索轻量摘要再按需展开细节以降低开销",
            sources=["raw/papers/alpha-paper.md"],
            tags=["retrieval"],
        ),
        "# 分层检索机制\n\n见 [[alpha-paper]]。\n",
    )
    write_wiki_page(
        vault,
        "paper",
        "beta-paper",
        PageFrontmatter(
            type="paper",
            title="BetaPaper 结构化检索",
            summary="结合元数据和索引的多路检索方案",
            sources=["raw/papers/beta-paper.md"],
            tags=["search"],
        ),
        "# BetaPaper\n\n对比 [[alpha-paper]] 与 [[missing-target-page]]。\n",
    )

    rebuild_index_md(vault)
    store = WikiStore(vault)
    assert store.rebuild() == 3

    # Bilingual FTS5 search
    zh_hits = store.search("分层检索")
    assert len(zh_hits) >= 1
    assert any(h.slug == "tiered-retrieval" for h in zh_hits)

    en_hits = store.search("BetaPaper")
    assert en_hits[0].slug == "beta-paper"

    # Backlinks
    assert "alpha-paper" in store.get_backlinks("tiered-retrieval")
    assert "beta-paper" in store.get_backlinks("alpha-paper")

    # Safe slice read
    content, start, end, total = read_file_slice(vault, "wiki/papers/alpha-paper.md", 1, 5)
    assert start == 1 and end <= 5 and total >= 5
    assert "1: ---" in content

    with pytest.raises(ValueError):
        read_file_slice(vault, "../secret.txt")

    # Ledger & lint check
    ledger = StateLedger(vault)
    ledger.record("raw/papers/alpha-paper.md", sha256_file(raw_p1), "wiki/papers/alpha-paper.md", [], "deepseek-chat")
    report = run_deterministic_lint(vault)
    codes = {i.code for i in report.issues}
    assert "BROKEN_WIKILINK" in codes
    assert "MISSING_SOURCE_FILE" not in codes
    assert "INDEX_DRIFT" not in codes
