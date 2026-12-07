"""Context packer for pasting relevant wiki pages directly into web GPT/Gemini/Claude."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pyperclip

from llm_wiki.config import WikiConfig
from llm_wiki.llm.base import BaseLLMClient
from llm_wiki.models import WikiPage
from llm_wiki.retrieval import extract_relevant_sections, retrieve_pages


@dataclass
class PackResult:
    topic: str
    pages: list[WikiPage] = field(default_factory=list)
    route_mode: str = "fts5"
    bundle_text: str = ""
    char_count: int = 0
    estimated_tokens: int = 0
    copied_to_clipboard: bool = False


def estimate_tokens(text: str) -> int:
    """Rough bilingual CJK/English token estimate."""
    return max(1, len(text) // 3) if text else 0


def build_context_pack(
    vault_path: Path,
    topic: str,
    *,
    config: WikiConfig | None = None,
    max_pages: int = 5,
    max_chars_per_page: int = 6000,
    copy_to_clipboard: bool = True,
    smart: bool = False,
    llm_client: BaseLLMClient | None = None,
) -> PackResult:
    """Pack the top relevant wiki pages into a clean paste-ready context block."""
    vault_path = vault_path.resolve()
    cfg = config or WikiConfig()
    ret = retrieve_pages(
        vault_path,
        cfg,
        topic,
        max_pages=max_pages,
        use_index_router=smart,
        llm_client=llm_client,
    )
    pages = ret.pages
    if not pages:
        return PackResult(topic=topic, route_mode=ret.route_mode)

    sections: list[str] = [
        f"# Personal LLM Wiki Context Pack: {topic}",
        "",
        "> Below are grounded excerpts from my personal knowledge base. "
        "Please answer my follow-up questions based on these notes, cite `[[page-slug]]` where relevant, "
        "and clearly distinguish between what comes from my notes versus your broader knowledge.",
        "",
    ]

    for idx, page in enumerate(pages, start=1):
        excerpt = extract_relevant_sections(
            page.body, ret.lexical_queries or [topic], max_chars_per_page
        )
        meta_parts = [
            f"type={page.frontmatter.type}",
            f"status={page.frontmatter.status}",
            f"updated={page.frontmatter.updated}",
        ]
        if page.frontmatter.sources:
            meta_parts.append(f"sources={', '.join(page.frontmatter.sources)}")
        sections.append(
            f"## [{idx}] [[{page.slug}|{page.frontmatter.title}]]\n"
            f"_{' | '.join(meta_parts)}_\n\n"
            f"{excerpt}\n"
        )

    bundle = "\n---\n\n".join(sections).strip() + "\n"
    copied = False
    if copy_to_clipboard:
        try:
            pyperclip.copy(bundle)
            copied = True
        except Exception:
            copied = False

    return PackResult(
        topic=topic,
        pages=pages,
        route_mode=ret.route_mode,
        bundle_text=bundle,
        char_count=len(bundle),
        estimated_tokens=estimate_tokens(bundle),
        copied_to_clipboard=copied,
    )
