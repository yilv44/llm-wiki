"""Ad-hoc inbox, Google Docs inbox parser, primary-source resolver, and radar promotion pipeline."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import httpx
import trafilatura
from pydantic import BaseModel, Field

from llm_wiki.compiler import CompileResult, compile_raw_batch, compile_raw_file, normalize_input_to_raw
from llm_wiki.config import WikiConfig
from llm_wiki.importers.pdf import extract_pdf
from llm_wiki.importers.web import FetchedWebPage, fetch_web_url, save_web_to_raw
from llm_wiki.llm import create_llm_client
from llm_wiki.llm.base import BaseLLMClient
from llm_wiki.radar import (
    IndustrySignal,
    RadarCategory,
    RadarItem,
    RadarOrigin,
    RadarStore,
    canonicalize_url,
    load_radar_config,
    make_radar_id,
    save_radar_config,
)
from llm_wiki.tracing import trace_scope
from llm_wiki.vault import dump_markdown_frontmatter, slugify, to_posix_rel

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_URL_RE = re.compile(r"https?://[^\s<>\"'\)\]\}\u4e00-\u9fff，。；：！？）》】]+", re.I)
_ARXIV_URL_RE = re.compile(
    r"(?:arxiv\.org/(?:abs|pdf|html)/|ar5iv\.labs\.arxiv\.org/html/)(\d{4}\.\d{4,5})(?:v\d+)?",
    re.I,
)
_ARXIV_INLINE_RE = re.compile(r"\barxiv\s*[:#]?\s*(\d{4}\.\d{4,5})(?:v\d+)?\b", re.I)
_GITHUB_REPO_RE = re.compile(
    r"https?://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?(?:/|$|[?#\s.,;:!?，。；：！？）》】])"
)

_SECONDARY_DOMAINS = {
    "mp.weixin.qq.com",
    "weixin.qq.com",
    "zhihu.com",
    "zhuanlan.zhihu.com",
    "xiaohongshu.com",
    "xhslink.com",
    "weibo.com",
    "toutiao.com",
    "36kr.com",
    "jiqizhixin.com",
    "qbitai.com",
    "t.co",
    "x.com",
    "twitter.com",
    "reddit.com",
    "news.ycombinator.com",
}


class _ClueExtraction(BaseModel):
    title: str = ""
    paper_titles: list[str] = Field(default_factory=list)
    github_queries: list[str] = Field(default_factory=list)
    category: RadarCategory = "industry_news"
    industry_signal: IndustrySignal = "medium"
    summary_zh: str = ""
    why_it_matters: str = ""
    tags: list[str] = Field(default_factory=list)


@dataclass
class ResolvedSource:
    title: str
    original_url: str = ""
    primary_url: str = ""
    primary_kind: str = "note"  # arxiv | github | web | note
    summary_zh: str = ""
    why_it_matters: str = ""
    category: RadarCategory = "inbox"
    industry_signal: IndustrySignal = "medium"
    tags: list[str] = field(default_factory=list)
    candidates: list[dict[str, str]] = field(default_factory=list)
    captured_text: str = ""


@dataclass
class PromoteOutcome:
    item_id: str
    title: str
    ok: bool
    ingested_page: str = ""
    ingested_slug: str = ""
    error: str = ""
    skipped: bool = False


def _is_secondary_url(url: str) -> bool:
    host = urlparse(url).netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    return any(host == d or host.endswith("." + d) for d in _SECONDARY_DOMAINS)


def _strip_url_trailing_punct(url: str) -> str:
    return url.rstrip(".,;:!?，。；：！？）》】")


def _extract_urls(text: str) -> list[str]:
    seen: set[str] = set()
    urls: list[str] = []
    for m in _URL_RE.finditer(text or ""):
        u = _strip_url_trailing_punct(m.group(0))
        if u and u not in seen:
            seen.add(u)
            urls.append(u)
    return urls


def _extract_arxiv_id(text: str) -> str:
    m = _ARXIV_URL_RE.search(text or "")
    if m:
        return m.group(1)
    m2 = _ARXIV_INLINE_RE.search(text or "")
    if m2:
        return m2.group(1)
    return ""


def _extract_github_repo(text: str) -> str:
    for m in _GITHUB_REPO_RE.finditer(text or ""):
        owner, repo = m.group(1), m.group(2)
        if owner.lower() in {"topics", "search", "trending", "explore", "settings", "sponsors"}:
            continue
        return f"https://github.com/{owner}/{repo}"
    return ""


def _lookup_arxiv_by_id(client: httpx.Client, arxiv_id: str) -> dict[str, Any] | None:
    resp = client.get("https://export.arxiv.org/api/query", params={"id_list": arxiv_id})
    resp.raise_for_status()
    return _parse_first_arxiv_entry(resp.text)


def _search_arxiv_by_title(client: httpx.Client, title_query: str) -> dict[str, Any] | None:
    clean = re.sub(r'["\n\r]+', " ", title_query).strip()
    if len(clean) < 4:
        return None
    resp = client.get(
        "https://export.arxiv.org/api/query",
        params={"search_query": f'ti:"{clean}"', "start": 0, "max_results": 3},
    )
    resp.raise_for_status()
    entry = _parse_first_arxiv_entry(resp.text)
    if entry:
        return entry
    # Broader fallback query
    resp2 = client.get(
        "https://export.arxiv.org/api/query",
        params={"search_query": f"all:{clean}", "start": 0, "max_results": 3},
    )
    resp2.raise_for_status()
    return _parse_first_arxiv_entry(resp2.text)


def _parse_first_arxiv_entry(xml_text: str) -> dict[str, Any] | None:
    root = ET.fromstring(xml_text.strip())
    for elem in root:
        if elem.tag.rsplit("}", 1)[-1].lower() != "entry":
            continue
        aid = ""
        title = ""
        summary = ""
        authors: list[str] = []
        published = ""
        for child in elem:
            ctag = child.tag.rsplit("}", 1)[-1].lower()
            if ctag == "id" and child.text:
                m = _ARXIV_URL_RE.search(child.text)
                if m:
                    aid = m.group(1)
            elif ctag == "title" and child.text:
                title = re.sub(r"\s+", " ", child.text).strip()
            elif ctag == "summary" and child.text:
                summary = re.sub(r"\s+", " ", child.text).strip()
            elif ctag == "published" and child.text:
                published = child.text.strip()[:10]
            elif ctag == "author":
                for ac in child:
                    if ac.tag.rsplit("}", 1)[-1].lower() == "name" and ac.text:
                        authors.append(ac.text.strip())
        if aid and title:
            return {
                "arxiv_id": aid,
                "url": f"https://arxiv.org/abs/{aid}",
                "title": title,
                "summary": summary,
                "authors": authors,
                "published": published,
            }
    return None


def _search_github_repo(client: httpx.Client, query: str) -> dict[str, Any] | None:
    clean = query.strip()
    if len(clean) < 2:
        return None
    resp = client.get(
        "https://api.github.com/search/repositories",
        params={"q": clean, "per_page": 3, "sort": "stars"},
        headers={"Accept": "application/vnd.github+json"},
    )
    if resp.status_code != 200:
        return None
    items = resp.json().get("items") or []
    if not items:
        return None
    top = items[0]
    return {
        "url": top.get("html_url", ""),
        "title": top.get("full_name", clean),
        "description": top.get("description") or "",
        "stars": int(top.get("stargazers_count") or 0),
    }


def resolve_primary_source(
    text_or_url: str,
    *,
    vault_path: Path | None = None,
    wiki_cfg: WikiConfig | None = None,
    title_hint: str = "",
    use_llm: bool = True,
    llm_client: BaseLLMClient | None = None,
    timeout: float = 15.0,
) -> ResolvedSource:
    """Resolve any URL, WeChat article excerpt, or screenshot notes to its primary first-hand source."""
    raw_input = text_or_url.strip()
    urls = _extract_urls(raw_input)
    is_single_url = len(urls) == 1 and raw_input == urls[0]

    original_url = urls[0] if urls else ""
    captured_text = "" if is_single_url else raw_input

    if not title_hint:
        m_link_title = re.search(r"\[(?:链接|文章|分享)\]\s*(.+)", raw_input)
        if m_link_title:
            title_hint = m_link_title.group(1).strip()

    # Also detect forwarded WeChat card wrappers like "[链接] Title\nhttps://mp.weixin.qq.com/s?..."
    non_url_text = _URL_RE.sub("", captured_text).strip()
    looks_like_link_card = bool(original_url) and (is_single_url or len(non_url_text) < 260)

    # Fetch full secondary article body (e.g. WeChat Official Account post) to preserve full text & uncover primary clues
    if looks_like_link_card and _is_secondary_url(original_url):
        try:
            page = fetch_web_url(original_url, timeout=timeout)
            if page.markdown_body and len(page.markdown_body) > max(len(captured_text), 300):
                captured_text = f"# {page.title}\n\n{page.markdown_body}"
                if not title_hint and page.title and not page.title.lower().startswith(("mp.weixin.qq.com", "weixin.qq.com")):
                    title_hint = page.title
                urls.extend(u for u in _extract_urls(captured_text) if u not in urls)
        except Exception:
            pass

    scan_corpus = f"{title_hint}\n{raw_input}\n{captured_text}"
    arxiv_id = _extract_arxiv_id(scan_corpus)
    gh_url = _extract_github_repo(scan_corpus)
    primary_web_urls = [u for u in urls if not _is_secondary_url(u)]

    candidates: list[dict[str, str]] = []
    primary_url = ""
    primary_kind = "note"
    resolved_title = title_hint.strip()
    summary_zh = ""
    why_it_matters = ""
    category: RadarCategory = "inbox"
    industry_signal: IndustrySignal = "medium"
    tags: list[str] = []

    resolved_proxy = _resolve_optional_proxy()
    client_kwargs: dict[str, Any] = {
        "follow_redirects": True,
        "timeout": timeout,
        "headers": {"User-Agent": _USER_AGENT},
    }
    if resolved_proxy:
        client_kwargs["proxy"] = resolved_proxy

    with httpx.Client(**client_kwargs) as client:
        # 1. Deterministic arXiv lookup
        if arxiv_id:
            try:
                info = _lookup_arxiv_by_id(client, arxiv_id)
                if info:
                    primary_url = info["url"]
                    primary_kind = "arxiv"
                    resolved_title = resolved_title or info["title"]
                    candidates.append({"kind": "arxiv", "url": info["url"], "title": info["title"]})
            except Exception:
                primary_url = f"https://arxiv.org/abs/{arxiv_id}"
                primary_kind = "arxiv"

        # 2. Deterministic GitHub repo
        if gh_url:
            candidates.append({"kind": "github", "url": gh_url, "title": gh_url.replace("https://github.com/", "")})
            if not primary_url:
                primary_url = gh_url
                primary_kind = "github"
                resolved_title = resolved_title or gh_url.replace("https://github.com/", "")

        # 3. Deterministic primary web URL
        if not primary_url and primary_web_urls:
            primary_url = primary_web_urls[0]
            primary_kind = "web"
            candidates.append({"kind": "web", "url": primary_url, "title": resolved_title or primary_url})

        # 4. LLM clue extraction + live arXiv / GitHub resolution for secondary text / screenshot notes
        need_clues = use_llm and wiki_cfg is not None and (
            not primary_url or _is_secondary_url(original_url) or len(captured_text) >= 60
        )
        if need_clues and wiki_cfg is not None:
            try:
                client_llm = llm_client or create_llm_client(
                    wiki_cfg.llm, vault_path=vault_path, trace_settings=wiki_cfg.trace
                )
                clue_sys = (
                    "你是一位技术情报溯源专家。用户发来了一段公众号文章、截图识别文本、笔记或链接。\n"
                    "请提取其中提到的**一手源头线索**（英文原论文标题、开源 GitHub 项目名/关键词），并给出精炼中文摘要和工业界价值判断。\n"
                    "category 可选：ai_infra / agentic_rl / tech_blog / industry_news / paper / inbox。\n"
                    "industry_signal 可选：high / medium / low。"
                )
                clue_user = (
                    f"标题提示：{resolved_title or '(无)'}\n"
                    f"已发现链接：{', '.join(urls[:6]) or '(无)'}\n"
                    f"已命中一手链接：{primary_url or '(尚未找到)'}\n\n"
                    f"原始内容片段：\n{(captured_text or raw_input)[:4500]}"
                )
                with trace_scope(op="inbox", stage="extract_clues", target=(resolved_title or original_url or "snippet")[:80]):
                    clues, _ = client_llm.generate_json(clue_sys, clue_user, _ClueExtraction)
                if clues.title and not resolved_title:
                    resolved_title = clues.title.strip()
                summary_zh = clues.summary_zh.strip()
                why_it_matters = clues.why_it_matters.strip()
                category = clues.category
                industry_signal = clues.industry_signal
                tags = [t.strip() for t in clues.tags if t.strip()][:5]

                if not primary_url:
                    for ptitle in clues.paper_titles[:2]:
                        try:
                            found = _search_arxiv_by_title(client, ptitle)
                            if found:
                                candidates.append({"kind": "arxiv", "url": found["url"], "title": found["title"]})
                                if not primary_url:
                                    primary_url = found["url"]
                                    primary_kind = "arxiv"
                                    resolved_title = found["title"]
                                    break
                        except Exception:
                            continue

                if not primary_url:
                    for gq in clues.github_queries[:2]:
                        try:
                            found_gh = _search_github_repo(client, gq)
                            if found_gh and found_gh.get("url"):
                                candidates.append(
                                    {"kind": "github", "url": found_gh["url"], "title": found_gh["title"]}
                                )
                                if not primary_url:
                                    primary_url = found_gh["url"]
                                    primary_kind = "github"
                                    resolved_title = resolved_title or found_gh["title"]
                                    break
                        except Exception:
                            continue
            except Exception:
                pass

    if not resolved_title:
        first_line = (captured_text or raw_input).splitlines()[0].strip().lstrip("# ").strip()
        resolved_title = first_line[:90] if first_line else (primary_url or original_url or "Inbox Capture")

    return ResolvedSource(
        title=resolved_title,
        original_url=original_url,
        primary_url=primary_url or original_url,
        primary_kind=primary_kind,
        summary_zh=summary_zh,
        why_it_matters=why_it_matters,
        category=category,
        industry_signal=industry_signal,
        tags=tags,
        candidates=candidates,
        captured_text=captured_text,
    )


def _save_inbox_backup_to_raw(vault_path: Path, resolved: ResolvedSource, origin: str) -> Path:
    slug = slugify(resolved.title, max_len=60)
    target = vault_path / "raw" / "inbox" / f"{date.today().isoformat()}-{slug}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    meta = {
        "source_type": origin,
        "title": resolved.title,
        "original_url": resolved.original_url or None,
        "primary_url": resolved.primary_url or None,
        "captured": date.today().isoformat(),
    }
    parts = [f"# {resolved.title}"]
    if resolved.primary_url:
        parts.append(f"- Primary Source: {resolved.primary_url}")
    if resolved.original_url and resolved.original_url != resolved.primary_url:
        parts.append(f"- Original Capture URL: {resolved.original_url}")
    if resolved.summary_zh:
        parts.append(f"## Captured Summary\n\n{resolved.summary_zh}")
    if resolved.captured_text:
        parts.append(f"## Captured Content / Notes\n\n{resolved.captured_text}")
    target.write_text(dump_markdown_frontmatter(meta, "\n\n".join(parts) + "\n"), encoding="utf-8")
    return target


def stage_inbox_item(
    vault_path: Path,
    wiki_cfg: WikiConfig,
    *,
    text_or_url: str,
    title: str = "",
    origin: RadarOrigin = "inbox",
    source_name: str = "",
    compile_now: bool = False,
    use_llm: bool = True,
    llm_client: BaseLLMClient | None = None,
) -> tuple[RadarItem, PromoteOutcome | None]:
    """Resolve an ad-hoc URL, WeChat excerpt, screenshot note, or GDocs item and queue (or compile) it."""
    vault = vault_path.expanduser().resolve()
    resolved = resolve_primary_source(
        text_or_url,
        vault_path=vault,
        wiki_cfg=wiki_cfg,
        title_hint=title,
        use_llm=use_llm,
        llm_client=llm_client,
    )

    today = date.today().isoformat()
    raw_rel = ""
    if resolved.captured_text and (len(resolved.captured_text) >= 120 or not resolved.primary_url):
        backup = _save_inbox_backup_to_raw(vault, resolved, origin)
        raw_rel = to_posix_rel(vault, backup)

    src_label = source_name or {
        "gdocs": "Google Docs Inbox",
        "chat": "Chat / Screenshot Capture",
        "inbox": "Local Inbox",
        "radar": "Radar",
    }[origin]

    target_url = resolved.primary_url or resolved.original_url
    item = RadarItem(
        id=make_radar_id(target_url, resolved.title),
        date=today,
        title=resolved.title,
        url=resolved.original_url or target_url,
        primary_url=target_url,
        source_name=src_label,
        category=resolved.category,
        origin=origin,
        published=today,
        raw_snippet=(resolved.captured_text[:400] if resolved.captured_text else target_url),
        score=9.0 if origin in {"gdocs", "chat", "inbox"} else 7.0,
        industry_signal=resolved.industry_signal,
        summary_zh=resolved.summary_zh,
        why_it_matters=resolved.why_it_matters,
        tags=resolved.tags,
        status="pending",
        raw_rel_path=raw_rel,
    )

    store = RadarStore(vault)
    store.upsert_items(today, [item])

    outcome: PromoteOutcome | None = None
    if compile_now:
        outcomes = promote_radar_items(vault, wiki_cfg, [item.id], llm_client=llm_client)
        outcome = outcomes[0] if outcomes else None
        refreshed = store.find_item(item.id)
        if refreshed:
            item = refreshed[1]
    return item, outcome


def _fetch_arxiv_to_raw(vault_path: Path, arxiv_id: str, fallback_item: RadarItem, timeout: float = 25.0) -> Path:
    """Fetch arXiv paper metadata + full text (ar5iv HTML -> PDF -> abstract fallback) into raw/papers/."""
    resolved_proxy = _resolve_optional_proxy()
    client_kwargs: dict[str, Any] = {
        "follow_redirects": True,
        "timeout": timeout,
        "headers": {"User-Agent": _USER_AGENT},
    }
    if resolved_proxy:
        client_kwargs["proxy"] = resolved_proxy

    with httpx.Client(**client_kwargs) as client:
        meta_info = _lookup_arxiv_by_id(client, arxiv_id) or {}
        title = meta_info.get("title") or fallback_item.title
        authors = meta_info.get("authors") or []
        abstract = meta_info.get("summary") or fallback_item.raw_snippet
        published = meta_info.get("published") or fallback_item.published
        year = int(published[:4]) if published and published[:4].isdigit() else None

        body_md = ""
        hero_image: str | None = None
        hero_caption = ""
        slug = slugify(title, max_len=64)

        from llm_wiki.media import extract_hero_figure_from_html, extract_hero_figure_from_pdf

        # Try clean HTML from ar5iv first (fast, preserves equations/tables + clean <figure> diagrams)
        try:
            ar5iv_url = f"https://ar5iv.labs.arxiv.org/html/{arxiv_id}"
            r_html = client.get(ar5iv_url)
            if r_html.status_code == 200 and len(r_html.text) > 2000:
                extracted = trafilatura.extract(
                    r_html.text,
                    output_format="markdown",
                    include_tables=True,
                    include_formatting=True,
                )
                if extracted and len(extracted.strip()) > 1000:
                    body_md = extracted.strip()
                try:
                    fig = extract_hero_figure_from_html(
                        r_html.text,
                        ar5iv_url,
                        vault_path,
                        slug,
                        source_tag="ar5iv",
                    )
                    if fig is not None:
                        hero_image = fig.rel_path
                        hero_caption = fig.caption
                except Exception:
                    pass
        except Exception:
            pass

        # Fallback: download PDF for text extraction and/or smart figure cropping
        if not body_md or not hero_image:
            try:
                r_pdf = client.get(f"https://arxiv.org/pdf/{arxiv_id}.pdf")
                if r_pdf.status_code == 200 and r_pdf.content[:4] == b"%PDF":
                    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
                        tf.write(r_pdf.content)
                        tmp_pdf = Path(tf.name)
                    try:
                        if not body_md:
                            pdf_res = extract_pdf(tmp_pdf)
                            body_md = pdf_res.pages_markdown
                        if not hero_image:
                            fig = extract_hero_figure_from_pdf(tmp_pdf, vault_path, slug)
                            if fig is not None:
                                hero_image = fig.rel_path
                                hero_caption = fig.caption
                    finally:
                        tmp_pdf.unlink(missing_ok=True)
            except Exception:
                pass

    dest = vault_path / "raw" / "papers" / f"{slug}.md"
    dest.parent.mkdir(parents=True, exist_ok=True)
    meta = {
        "source_type": "arxiv",
        "arxiv_id": arxiv_id,
        "title": title,
        "url": f"https://arxiv.org/abs/{arxiv_id}",
        "authors": authors,
        "year": year,
        "hero_image": hero_image,
        "hero_caption": hero_caption or None,
        "captured": date.today().isoformat(),
    }
    sections = [
        f"# {title}",
        f"- arXiv: https://arxiv.org/abs/{arxiv_id}",
    ]
    if authors:
        sections.append(f"- Authors: {', '.join(authors[:10])}")
    if abstract:
        sections.append(f"## Abstract\n\n{abstract}")
    if body_md:
        sections.append(f"## Paper Text\n\n{body_md}")
    elif fallback_item.summary_zh:
        sections.append(f"## Radar Notes\n\n{fallback_item.summary_zh}\n\n{fallback_item.why_it_matters}")

    dest.write_text(dump_markdown_frontmatter(meta, "\n\n".join(sections) + "\n"), encoding="utf-8")
    return dest


def _stage_item_for_compile(vault_path: Path, item: RadarItem) -> Path:
    """Download/prepare the best raw/ file for a RadarItem before calling compile_raw_file."""
    target_url = (item.primary_url or item.url).strip()

    # 1. If arXiv paper, fetch full paper cleanly into raw/papers/
    aid = _extract_arxiv_id(target_url)
    if aid:
        return _fetch_arxiv_to_raw(vault_path, aid, item)

    # 2. If item already has a local raw/ file AND no primary external URL, compile it directly
    if item.raw_rel_path:
        existing = (vault_path / item.raw_rel_path).resolve()
        if existing.is_file() and (not target_url or _is_secondary_url(target_url)):
            return existing

    # 3. Fetch web / GitHub page cleanly
    if target_url.startswith(("http://", "https://")):
        try:
            fetched = fetch_web_url(target_url)
            # Enrich with radar/inbox context notes if any
            extra_notes = []
            if item.raw_snippet and item.raw_snippet not in fetched.markdown_body:
                extra_notes.append(f"## Captured Context\n\n{item.raw_snippet}")
            if item.raw_rel_path:
                local_note = vault_path / item.raw_rel_path
                if local_note.is_file():
                    extra_notes.append(
                        f"## Accompanying User / Secondary Notes\n\n{local_note.read_text(encoding='utf-8', errors='replace')[:8000]}"
                    )
            if extra_notes:
                fetched = FetchedWebPage(
                    url=fetched.url,
                    title=fetched.title or item.title,
                    markdown_body=fetched.markdown_body + "\n\n" + "\n\n".join(extra_notes),
                    author=fetched.author,
                    published=fetched.published,
                    raw_html=fetched.raw_html,
                    is_github_readme=fetched.is_github_readme,
                    readme_base_url=fetched.readme_base_url,
                )
            return save_web_to_raw(vault_path, fetched)
        except Exception:
            # Graceful fallback if target URL blocks bots: compile from captured snippet/notes
            if item.raw_rel_path and (vault_path / item.raw_rel_path).is_file():
                return (vault_path / item.raw_rel_path).resolve()
            fallback_page = FetchedWebPage(
                url=target_url,
                title=item.title,
                markdown_body="\n\n".join(
                    p for p in [item.summary_zh, item.why_it_matters, item.raw_snippet] if p
                )
                or item.title,
                published=item.published,
            )
            return save_web_to_raw(vault_path, fallback_page)

    if item.raw_rel_path and (vault_path / item.raw_rel_path).is_file():
        return (vault_path / item.raw_rel_path).resolve()
    raise RuntimeError(f"Item `{item.id}` has neither a fetchable URL nor a staged raw file.")


def promote_radar_items(
    vault_path: Path,
    wiki_cfg: WikiConfig,
    item_ids: list[str],
    *,
    force: bool = False,
    llm_client: BaseLLMClient | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
    item_stage_cb: Callable[[str, str, str], None] | None = None,
) -> list[PromoteOutcome]:
    """Fetch first-hand sources concurrently and batch-compile selected Radar/Inbox items."""
    vault = vault_path.expanduser().resolve()
    store = RadarStore(vault)
    unique_ids = list(dict.fromkeys(i.strip() for i in item_ids if i.strip()))
    total = len(unique_ids)
    if total == 0:
        return []

    found_entries: list[tuple[int, str, str, RadarItem]] = []
    outcomes_by_idx: dict[int, PromoteOutcome] = {}
    for idx, iid in enumerate(unique_ids):
        found = store.find_item(iid)
        if not found:
            outcomes_by_idx[idx] = PromoteOutcome(item_id=iid, title=iid, ok=False, error="Item ID not found")
            if item_stage_cb:
                item_stage_cb(iid, "error", "未找到该条目")
            continue
        digest_date, item = found
        found_entries.append((idx, iid, digest_date, item))

    if not found_entries:
        return [outcomes_by_idx[i] for i in range(total)]

    # Fast single-item path with rich 4-stage progress callbacks
    if len(found_entries) == 1:
        idx, iid, digest_date, item = found_entries[0]

        def _emit_single(stage: str, msg: str) -> None:
            if item_stage_cb:
                item_stage_cb(item.id, stage, msg)
            if progress_cb:
                progress_cb(0 if stage != "done" else 1, total, msg)

        _emit_single("fetching", f"正在抓取一手全文：{item.title[:54]}")
        try:
            raw_file = _stage_item_for_compile(vault, item)
            res: CompileResult = compile_raw_file(
                vault,
                wiki_cfg,
                raw_file,
                force=force,
                llm_client=llm_client,
                stage_cb=_emit_single,
            )
            item.status = "ingested"
            item.ingested_page = res.primary_rel_path
            item.ingested_slug = Path(res.primary_rel_path).stem if res.primary_rel_path else ""
            item.error_msg = ""
            store.update_item(digest_date, item)
            outcomes_by_idx[idx] = PromoteOutcome(
                item_id=item.id,
                title=item.title,
                ok=True,
                ingested_page=item.ingested_page,
                ingested_slug=item.ingested_slug,
                skipped=res.skipped,
            )
        except Exception as exc:
            item.status = "error"
            item.error_msg = str(exc)[:300]
            store.update_item(digest_date, item)
            if item_stage_cb:
                item_stage_cb(item.id, "error", str(exc)[:160])
            outcomes_by_idx[idx] = PromoteOutcome(item_id=item.id, title=item.title, ok=False, error=str(exc))
        return [outcomes_by_idx[i] for i in range(total)]

    # Multi-item path: 1) concurrent source staging -> 2) cache-friendly concurrent batch compile
    workers = max(1, min(wiki_cfg.compile.batch_workers, len(found_entries)))
    staged: list[tuple[int, str, RadarItem, Path]] = []
    if progress_cb:
        progress_cb(0, total, f"并发抓取 {len(found_entries)} 条一手正文…")

    def _stage_one(entry: tuple[int, str, str, RadarItem]) -> tuple[int, str, RadarItem, Path]:
        i_orig, _iid, d_date, it = entry
        if item_stage_cb:
            item_stage_cb(it.id, "fetching", "正在抓取一手全文…")
        rf = _stage_item_for_compile(vault, it)
        return i_orig, d_date, it, rf

    staged_cnt = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        fut_map = {pool.submit(_stage_one, e): e for e in found_entries}
        for fut in as_completed(fut_map):
            i_orig, _iid, d_date, it = fut_map[fut]
            staged_cnt += 1
            try:
                staged.append(fut.result())
                if item_stage_cb:
                    item_stage_cb(it.id, "preparing", "正文已就绪，等待批量编译…")
                if progress_cb:
                    progress_cb(staged_cnt, total, f"已抓取 ({staged_cnt}/{len(found_entries)}): {it.title[:48]}")
            except Exception as exc:
                it.status = "error"
                it.error_msg = str(exc)[:300]
                store.update_item(d_date, it)
                if item_stage_cb:
                    item_stage_cb(it.id, "error", str(exc)[:160])
                outcomes_by_idx[i_orig] = PromoteOutcome(item_id=it.id, title=it.title, ok=False, error=str(exc))

    staged.sort(key=lambda x: x[0])
    if staged:
        raw_files = [x[3] for x in staged]
        rf_to_item_id = {x[3].resolve(): x[2].id for x in staged}

        def _on_batch_item_stage(rf: Path, stage: str, msg: str) -> None:
            if not item_stage_cb:
                return
            mapped_id = rf_to_item_id.get(rf.resolve())
            if mapped_id:
                item_stage_cb(mapped_id, stage, msg)

        batch_res = compile_raw_batch(
            vault,
            wiki_cfg,
            raw_files,
            force=force,
            llm_client=llm_client,
            progress_cb=(
                (lambda cur, tot, msg: progress_cb(cur, total, f"批量编译 ({cur}/{tot}): {msg}"))
                if progress_cb
                else None
            ),
            item_stage_cb=_on_batch_item_stage if item_stage_cb else None,
        )
        for (i_orig, d_date, it, _rf), (_out_rf, outcome_or_exc) in zip(staged, batch_res):
            if isinstance(outcome_or_exc, Exception):
                it.status = "error"
                it.error_msg = str(outcome_or_exc)[:300]
                store.update_item(d_date, it)
                if item_stage_cb:
                    item_stage_cb(it.id, "error", str(outcome_or_exc)[:160])
                outcomes_by_idx[i_orig] = PromoteOutcome(
                    item_id=it.id,
                    title=it.title,
                    ok=False,
                    error=str(outcome_or_exc),
                )
            else:
                res_obj: CompileResult = outcome_or_exc
                it.status = "ingested"
                it.ingested_page = res_obj.primary_rel_path
                it.ingested_slug = Path(res_obj.primary_rel_path).stem if res_obj.primary_rel_path else ""
                it.error_msg = ""
                store.update_item(d_date, it)
                outcomes_by_idx[i_orig] = PromoteOutcome(
                    item_id=it.id,
                    title=it.title,
                    ok=True,
                    ingested_page=it.ingested_page,
                    ingested_slug=it.ingested_slug,
                    skipped=res_obj.skipped,
                )

    return [outcomes_by_idx[i] for i in range(total)]


def _load_hash_set(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return dict(data) if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_hash_set(path: Path, data: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def scan_inbox_drops(
    vault_path: Path,
    wiki_cfg: WikiConfig,
    *,
    compile_now: bool = False,
    use_llm: bool = True,
    llm_client: BaseLLMClient | None = None,
) -> tuple[list[RadarItem], int]:
    """Scan <vault>/inbox/drops/ for new PDFs, Markdown/text notes, or urls.txt lists."""
    vault = vault_path.expanduser().resolve()
    drops_dir = vault / "inbox" / "drops"
    drops_dir.mkdir(parents=True, exist_ok=True)

    seen_path = vault / ".wiki" / "radar" / "inbox_seen.json"
    seen = _load_hash_set(seen_path)
    added: list[RadarItem] = []
    skipped = 0
    today = date.today().isoformat()
    store = RadarStore(vault)

    for fpath in sorted(drops_dir.rglob("*")):
        if not fpath.is_file():
            continue
        if fpath.name.startswith(".") or fpath.name.lower() in {"readme.md", "agents.md"}:
            continue
        suffix = fpath.suffix.lower()
        if suffix not in {".pdf", ".md", ".txt"}:
            continue

        file_hash = hashlib.sha256(fpath.read_bytes()).hexdigest()
        rel_key = to_posix_rel(vault, fpath)
        if seen.get(rel_key) == file_hash:
            skipped += 1
            continue

        if fpath.name.lower() == "urls.txt":
            lines = [
                ln.strip()
                for ln in fpath.read_text(encoding="utf-8", errors="replace").splitlines()
                if ln.strip() and not ln.strip().startswith("#")
            ]
            for ln in lines:
                line_hash = hashlib.sha256(ln.encode("utf-8")).hexdigest()[:16]
                if f"url:{line_hash}" in seen:
                    skipped += 1
                    continue
                item, _ = stage_inbox_item(
                    vault,
                    wiki_cfg,
                    text_or_url=ln,
                    origin="inbox",
                    source_name="inbox/drops/urls.txt",
                    compile_now=compile_now,
                    use_llm=use_llm,
                    llm_client=llm_client,
                )
                added.append(item)
                seen[f"url:{line_hash}"] = today
            seen[rel_key] = file_hash
            continue

        if suffix == ".pdf":
            staged = normalize_input_to_raw(vault, str(fpath))
            for rf in staged:
                item = RadarItem(
                    id=make_radar_id(str(rf), fpath.stem),
                    date=today,
                    title=fpath.stem,
                    url="",
                    primary_url="",
                    source_name=f"Local PDF · {fpath.name}",
                    category="paper",
                    origin="inbox",
                    published=today,
                    score=9.0,
                    industry_signal="medium",
                    status="pending",
                    raw_rel_path=to_posix_rel(vault, rf),
                )
                store.upsert_items(today, [item])
                if compile_now:
                    promote_radar_items(vault, wiki_cfg, [item.id], llm_client=llm_client)
                    refreshed = store.find_item(item.id)
                    if refreshed:
                        item = refreshed[1]
                added.append(item)
            seen[rel_key] = file_hash
            continue

        # .md / .txt note or pasted WeChat article
        content = fpath.read_text(encoding="utf-8", errors="replace").strip()
        if not content:
            seen[rel_key] = file_hash
            continue
        item, _ = stage_inbox_item(
            vault,
            wiki_cfg,
            text_or_url=content,
            title=fpath.stem,
            origin="inbox",
            source_name=f"Local Drop · {fpath.name}",
            compile_now=compile_now,
            use_llm=use_llm,
            llm_client=llm_client,
        )
        added.append(item)
        seen[rel_key] = file_hash

    _save_hash_set(seen_path, seen)
    return added, skipped


def split_gdocs_inbox_entries(markdown_text: str) -> list[str]:
    """Split a Google Doc inbox document into individual capture entries.

    Recognizes entries separated by `---` horizontal rules or `## ` headings, skipping
    top-level doc title/instruction blocks.
    """
    text = markdown_text.lstrip("\ufeff").replace("\r\n", "\n").strip()
    if not text:
        return []

    # Normalize Google Docs escaped horizontal rules like `\-\-\-`
    text = re.sub(r"(?m)^\\-\\-\\-+$", "---", text)

    # First split by horizontal rules (--- / *** / * * *)
    chunks = re.split(r"\n\s*(?:---+|___+|\*\*\*+|\*\s+\*\s+\*)\s*\n", text)
    entries: list[str] = []
    for chunk in chunks:
        # Within each chunk, further split on level-2 headings `## `
        subchunks = re.split(r"(?m)(?=^##\s+)", chunk.strip())
        for sub in subchunks:
            cleaned = sub.strip()
            if not cleaned:
                continue
            # Skip pure template/instruction blocks marked with <!-- template --> or header-only titles
            low = cleaned.lower()
            if "<!-- llm-wiki-inbox-guide -->" in low or "使用说明" in cleaned.splitlines()[0]:
                continue
            non_heading_lines = [
                ln.strip() for ln in cleaned.splitlines() if ln.strip() and not ln.strip().startswith("# ")
            ]
            if not non_heading_lines:
                continue
            # If the entry is just multiple bare URLs one per line, split them into individual items
            if all(_URL_RE.fullmatch(ln) for ln in non_heading_lines):
                entries.extend(non_heading_lines)
            else:
                entries.append(cleaned)
    return entries


_GDOC_ID_URL_RE = re.compile(r"docs\.google\.com/document/(?:u/\d+/)?d/([A-Za-z0-9_-]{16,})", re.I)
_GDOC_BARE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,}$")


def extract_gdoc_id(url_or_id: str) -> str:
    """Extract a Google Docs document ID from a full URL or validate a bare ID."""
    raw = url_or_id.strip()
    m = _GDOC_ID_URL_RE.search(raw)
    if m:
        return m.group(1)
    if _GDOC_BARE_ID_RE.match(raw):
        return raw
    raise ValueError(
        f"Invalid Google Docs URL or document ID: `{url_or_id}`. "
        "Expected a URL like `https://docs.google.com/document/d/<DOC_ID>/edit`."
    )


def _resolve_optional_proxy(explicit_proxy: str | None = None) -> str | None:
    if explicit_proxy and explicit_proxy.strip():
        return explicit_proxy.strip()
    # If env vars are already present, let httpx's trust_env=True handle them natively.
    if any(os.environ.get(k) for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")):
        return None
    sys_proxies = urllib.request.getproxies()
    return sys_proxies.get("https") or sys_proxies.get("http") or None


def fetch_gdoc_markdown(
    url_or_id: str,
    *,
    proxy: str | None = None,
    timeout: float = 20.0,
) -> str:
    """Download a Google Doc as Markdown (with plain-text fallback) via standard HTTP/proxy."""
    doc_id = extract_gdoc_id(url_or_id)
    resolved_proxy = _resolve_optional_proxy(proxy)
    client_kwargs: dict[str, Any] = {
        "follow_redirects": True,
        "timeout": timeout,
        "headers": {"User-Agent": _USER_AGENT},
    }
    if resolved_proxy:
        client_kwargs["proxy"] = resolved_proxy

    last_err = ""
    with httpx.Client(**client_kwargs) as client:
        for fmt in ("md", "txt"):
            export_url = f"https://docs.google.com/document/d/{doc_id}/export?format={fmt}"
            resp = client.get(export_url)
            final_host = (urlparse(str(resp.url)).hostname or "").lower()
            ctype = (resp.headers.get("content-type") or "").lower()
            body = resp.text

            if "accounts.google.com" in final_host or (
                "text/html" in ctype and ("servicelogin" in body.lower() or "<html" in body[:300].lower())
            ):
                raise RuntimeError(
                    "Google Docs 需要登录权限，无法匿名导出。请确认该收件箱文档已设为「知道链接的任何人均可查看」"
                    "（仅存放公开链接、文章摘录和公开笔记，勿放密码等隐私），或手动下载 .md 后用 `wiki inbox import-gdoc-md` 导入。"
                )

            if resp.status_code == 200 and "text/html" not in ctype:
                return body.lstrip("\ufeff")
            last_err = f"HTTP {resp.status_code} ({fmt})"

    raise RuntimeError(f"Failed to export Google Doc `{doc_id}`: {last_err}")


def pull_gdocs_inbox(
    vault_path: Path,
    wiki_cfg: WikiConfig,
    *,
    doc_url_or_id: str = "",
    doc_title: str = "",
    save_to_config: bool = False,
    compile_now: bool = False,
    use_llm: bool = True,
    llm_client: BaseLLMClient | None = None,
    fetcher: Callable[[str], str] | None = None,
) -> tuple[str, list[RadarItem], int]:
    """Fetch a Google Docs inbox directly over HTTPS/proxy and incrementally import new entries."""
    vault = vault_path.expanduser().resolve()
    radar_cfg = load_radar_config(vault)
    raw_ref = doc_url_or_id.strip() or radar_cfg.gdocs_inbox_id.strip()
    if not raw_ref:
        raise ValueError(
            "No Google Docs URL/ID configured. Pass a URL once with `wiki inbox pull-gdoc <DOC_URL> --save`."
        )

    doc_id = extract_gdoc_id(raw_ref)
    title = doc_title.strip() or radar_cfg.gdocs_inbox_title.strip() or "Google Docs Inbox"

    if save_to_config or not radar_cfg.gdocs_inbox_id.strip():
        radar_cfg.gdocs_inbox_id = doc_id
        radar_cfg.gdocs_inbox_title = title
        save_radar_config(vault, radar_cfg)

    md_text = fetcher(doc_id) if fetcher else fetch_gdoc_markdown(doc_id)

    # Keep a local snapshot under .wiki/radar/ for debugging/inspection
    snap_path = vault / ".wiki" / "radar" / "gdocs-inbox-latest.md"
    snap_path.parent.mkdir(parents=True, exist_ok=True)
    snap_path.write_text(md_text, encoding="utf-8")

    added, skipped = import_gdocs_inbox_markdown(
        vault,
        wiki_cfg,
        md_text,
        doc_title=title,
        compile_now=compile_now,
        use_llm=use_llm,
        llm_client=llm_client,
    )
    return doc_id, added, skipped


def import_gdocs_inbox_markdown(
    vault_path: Path,
    wiki_cfg: WikiConfig,
    markdown_text: str,
    *,
    doc_title: str = "Google Docs Inbox",
    compile_now: bool = False,
    use_llm: bool = True,
    llm_client: BaseLLMClient | None = None,
) -> tuple[list[RadarItem], int]:
    """Import new entries from a Google Doc inbox Markdown export with content-hash deduplication."""
    vault = vault_path.expanduser().resolve()
    seen_path = vault / ".wiki" / "radar" / "gdocs_seen.json"
    seen = _load_hash_set(seen_path)

    entries = split_gdocs_inbox_entries(markdown_text)
    added: list[RadarItem] = []
    skipped = 0
    today = date.today().isoformat()

    for entry in entries:
        h = hashlib.sha256(entry.strip().encode("utf-8")).hexdigest()[:20]
        if h in seen:
            skipped += 1
            continue
        first_line = entry.splitlines()[0].strip().lstrip("# ").strip()
        title_hint = "" if first_line.startswith(("http://", "https://")) else first_line[:90]
        item, _ = stage_inbox_item(
            vault,
            wiki_cfg,
            text_or_url=entry,
            title=title_hint,
            origin="gdocs",
            source_name=doc_title,
            compile_now=compile_now,
            use_llm=use_llm,
            llm_client=llm_client,
        )
        added.append(item)
        seen[h] = today

    _save_hash_set(seen_path, seen)
    return added, skipped
