"""Daily multi-source tech/AI radar: fetch, deduplicate, LLM-triage, and digest storage."""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import tomllib
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpx
import tomli_w
from pydantic import BaseModel, Field

from llm_wiki.config import WikiConfig
from llm_wiki.llm import create_llm_client
from llm_wiki.llm.base import BaseLLMClient
from llm_wiki.models import LLMUsage
from llm_wiki.tracing import trace_scope

RadarCategory = Literal[
    "ai_infra",
    "agentic_rl",
    "tech_blog",
    "industry_news",
    "paper",
    "inbox",
]
RadarOrigin = Literal["radar", "inbox", "gdocs", "chat"]
RadarStatus = Literal["pending", "selected", "ingested", "dismissed", "error"]
IndustrySignal = Literal["high", "medium", "low", "unknown"]

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "ref",
    "source",
    "fbclid",
    "gclid",
    "mc_cid",
    "mc_eid",
}

_ARXIV_ID_RE = re.compile(r"(?:arxiv\.org/(?:abs|pdf|html)/|ar5iv\.labs\.arxiv\.org/html/)(\d{4}\.\d{4,5})(?:v\d+)?", re.I)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")

DEFAULT_FOCUS_PROMPT = """你是一位偏向工业界与一线工程实践的技术情报主编，帮用户从每日资讯中筛选高信噪比条目。

核心关注方向（按优先级排序）：
1. **AI Infra（高优先级）**：大模型推理/服务引擎（vLLM、SGLang、TensorRT-LLM、LMCache、Mooncake 等）、分布式训练（Megatron/FSDP/DeepSpeed/EP）、GPU/CUDA/Triton 算子优化、KV-Cache 管理、量化与低精度部署、算力集群调度与成本优化、真实线上架构复盘。
2. **Agentic RL（高优先级）**：面向上下文/工具调用/多轮决策的强化学习工程框架（verl、OpenRLHF、SkyRL、Slime 等）、RLVR / GRPO / DAPO 等后训练实战经验、大规模 Rollout 推理与训练协同架构、环境与奖励建模的工业级实践。
3. **AI Agent / Memory / Context Engineering**：生产级 Agent 架构、长期记忆、检索与上下文工程、Coding Agent 实践。
4. **泛科技与 AI 行业重要动态**：头部模型与开源发布（OpenAI、Anthropic、DeepSeek、Qwen、Google、Meta、NVIDIA、ByteDance Seed 等）、重要算力/芯片/基础设施动向与有实质技术内容的行业新闻。

打分准则（0-10 分，严格区分“工业界实践”与“实验室灌水”）：
- **强烈加分（8.0-10.0）**：开源核心系统发布/架构升级、工业界一线工程博客与生产踩坑复盘、头部团队带代码/系统的硬核技术报告、显著改变推理/训练效率或 Agentic RL 范式的突破。
- **中等价值（6.0-7.9）**：有明确工程启发的实践文章、高质量行业动态、具开源实现且方法扎实的新论文。
- **明显降权（0.0-5.5）**：纯学院派玩具基准微调、无开源代码且缺乏系统落地的增量刷榜论文、纯公关软文/标题党/二手情绪化新闻。
"""


class FeedSource(BaseModel):
    name: str
    url: str
    category: RadarCategory = "industry_news"
    enabled: bool = True
    max_items: int = Field(default=8, ge=1, le=30)


class ArxivQueryConfig(BaseModel):
    name: str
    query: str
    category: RadarCategory = "paper"
    max_results: int = Field(default=8, ge=1, le=30)
    enabled: bool = True


class RadarConfig(BaseModel):
    focus_prompt: str = DEFAULT_FOCUS_PROMPT
    max_items_per_run: int = Field(default=35, ge=5, le=120)
    triage_batch_size: int = Field(default=15, ge=5, le=30)
    min_score_to_show: float = Field(default=5.0, ge=0.0, le=10.0)
    lookback_days: int = Field(default=3, ge=1, le=14)
    hn_enabled: bool = True
    hn_min_points: int = Field(default=80, ge=10, le=1000)
    hn_max_items: int = Field(default=12, ge=1, le=40)
    hn_keywords: list[str] = Field(
        default_factory=lambda: [
            "llm",
            "ai",
            "gpu",
            "cuda",
            "triton",
            "vllm",
            "sglang",
            "inference",
            "kv cache",
            "kv-cache",
            "rl",
            "reinforcement",
            "agent",
            "agentic",
            "training",
            "kernel",
            "deepseek",
            "qwen",
            "openai",
            "anthropic",
            "gemini",
            "nvidia",
            "pytorch",
            "distributed",
            "quantization",
            "memory",
            "compiler",
            "model",
        ]
    )
    hf_daily_papers: bool = True
    hf_max_items: int = Field(default=10, ge=1, le=30)
    github_releases: list[str] = Field(
        default_factory=lambda: [
            "vllm-project/vllm",
            "sgl-project/sglang",
            "volcengine/verl",
            "OpenRLHF/OpenRLHF",
            "LMCache/LMCache",
            "NVIDIA/TensorRT-LLM",
            "kvcache-ai/Mooncake",
        ]
    )
    arxiv_queries: list[ArxivQueryConfig] = Field(
        default_factory=lambda: [
            ArxivQueryConfig(
                name="arXiv AI Infra",
                query='(ti:"inference" OR ti:"serving" OR ti:"KV cache" OR ti:"CUDA" OR ti:"kernel" OR ti:"distributed training") AND (cat:cs.DC OR cat:cs.LG OR cat:cs.AR)',
                category="ai_infra",
                max_results=6,
            ),
            ArxivQueryConfig(
                name="arXiv Agentic RL",
                query='(ti:"agentic" OR ti:"GRPO" OR ti:"RLVR" OR ti:"reinforcement learning") AND (abs:"agent" OR abs:"tool" OR abs:"rollout" OR abs:"verifiable") AND (cat:cs.AI OR cat:cs.LG OR cat:cs.CL)',
                category="agentic_rl",
                max_results=6,
            ),
        ]
    )
    feeds: list[FeedSource] = Field(
        default_factory=lambda: [
            FeedSource(
                name="vLLM Blog",
                url="https://vllm.ai/blog/rss.xml",
                category="ai_infra",
                max_items=5,
            ),
            FeedSource(
                name="Meta Engineering AI",
                url="https://engineering.fb.com/category/ml-applications/feed/",
                category="ai_infra",
                max_items=5,
            ),
            FeedSource(
                name="PyTorch Blog",
                url="https://pytorch.org/blog/feed.xml",
                category="ai_infra",
                max_items=5,
            ),
            FeedSource(
                name="Hugging Face Blog",
                url="https://huggingface.co/blog/feed.xml",
                category="tech_blog",
                max_items=6,
            ),
            FeedSource(
                name="NVIDIA Developer Blog",
                url="https://developer.nvidia.com/blog/feed/",
                category="ai_infra",
                max_items=5,
            ),
            FeedSource(
                name="Simon Willison",
                url="https://simonwillison.net/atom/everything/",
                category="tech_blog",
                max_items=6,
            ),
            FeedSource(
                name="OpenAI News",
                url="https://openai.com/news/rss.xml",
                category="industry_news",
                max_items=5,
            ),
            FeedSource(
                name="TechCrunch AI",
                url="https://techcrunch.com/category/artificial-intelligence/feed/",
                category="industry_news",
                max_items=6,
            ),
            FeedSource(
                name="The Verge AI",
                url="https://www.theverge.com/rss/ai-artificial-intelligence/index.xml",
                category="industry_news",
                max_items=5,
            ),
            FeedSource(
                name="MIT Tech Review AI",
                url="https://www.technologyreview.com/topic/artificial-intelligence/feed",
                category="industry_news",
                max_items=5,
            ),
        ]
    )
    gdocs_inbox_id: str = ""
    gdocs_inbox_title: str = ""


class RadarItem(BaseModel):
    id: str
    date: str
    title: str
    url: str
    primary_url: str = ""
    source_name: str = ""
    category: RadarCategory = "industry_news"
    origin: RadarOrigin = "radar"
    published: str = ""
    raw_snippet: str = ""
    score: float = 0.0
    industry_signal: IndustrySignal = "unknown"
    summary_zh: str = ""
    why_it_matters: str = ""
    related_slugs: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    status: RadarStatus = "pending"
    ingested_page: str = ""
    ingested_slug: str = ""
    error_msg: str = ""
    raw_rel_path: str = ""


class _TriageItemDecision(BaseModel):
    id: str
    score: float = Field(ge=0.0, le=10.0)
    industry_signal: IndustrySignal = "medium"
    category: RadarCategory = "industry_news"
    summary_zh: str = ""
    why_it_matters: str = ""
    related_slugs: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


class _TriageBatchResponse(BaseModel):
    items: list[_TriageItemDecision] = Field(default_factory=list)


@dataclass
class SourceFetchStat:
    name: str
    ok: bool
    fetched: int = 0
    error: str = ""


@dataclass
class RadarFetchResult:
    digest_date: str
    new_items: list[RadarItem] = field(default_factory=list)
    skipped_duplicates: int = 0
    source_stats: list[SourceFetchStat] = field(default_factory=list)
    usage: LLMUsage = field(default_factory=LLMUsage)
    markdown_path: Path | None = None


def canonicalize_url(url: str) -> str:
    """Normalize a URL for reliable cross-day deduplication."""
    raw = url.strip()
    if not raw:
        return ""
    arxiv_match = _ARXIV_ID_RE.search(raw)
    if arxiv_match:
        return f"https://arxiv.org/abs/{arxiv_match.group(1)}"
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "https").lower()
    netloc = parsed.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    path = parsed.path.rstrip("/") or "/"
    query_pairs = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_PARAMS
    ]
    query_pairs.sort()
    query = urlencode(query_pairs)
    return urlunparse((scheme, netloc, path, "", query, ""))


def normalize_title_key(title: str) -> str:
    cleaned = re.sub(r"[^0-9a-zA-Z\u4e00-\u9fff]+", "", title.lower())
    return cleaned[:100]


def make_radar_id(url: str, title: str) -> str:
    basis = canonicalize_url(url) or normalize_title_key(title) or title
    digest = hashlib.sha256(basis.encode("utf-8")).hexdigest()[:10]
    return f"rd_{digest}"


def _clean_html_snippet(text: str, max_chars: int = 420) -> str:
    if not text:
        return ""
    unescaped = html.unescape(text)
    stripped = _HTML_TAG_RE.sub(" ", unescaped)
    compact = _WS_RE.sub(" ", stripped).strip()
    if len(compact) > max_chars:
        return compact[: max_chars - 1].rstrip() + "…"
    return compact


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _parse_date_str(raw: str) -> str:
    if not raw:
        return ""
    s = raw.strip()
    m = re.match(r"(\d{4}-\d{2}-\d{2})", s)
    if m:
        return m.group(1)
    for fmt in (
        "%a, %d %b %Y %H:%M:%S %z",
        "%a, %d %b %Y %H:%M:%S %Z",
        "%d %b %Y %H:%M:%S %z",
    ):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return s[:10]


def parse_rss_or_atom(
    xml_text: str,
    *,
    source_name: str,
    category: RadarCategory,
    max_items: int = 8,
    digest_date: str | None = None,
) -> list[RadarItem]:
    """Parse RSS 2.0 or Atom XML into RadarItem objects without external dependencies."""
    today = digest_date or date.today().isoformat()
    root = ET.fromstring(xml_text.strip())
    root_name = _local_tag(root.tag)
    items: list[RadarItem] = []

    if root_name == "feed":
        # Atom feed (including GitHub releases and arXiv API)
        for entry in root:
            if _local_tag(entry.tag) != "entry":
                continue
            title = ""
            link = ""
            snippet = ""
            published = ""
            for child in entry:
                cname = _local_tag(child.tag)
                if cname == "title" and child.text:
                    title = _WS_RE.sub(" ", child.text).strip()
                elif cname == "link":
                    href = child.attrib.get("href", "").strip()
                    rel = child.attrib.get("rel", "alternate").lower()
                    if href and (not link or rel == "alternate"):
                        link = href
                elif cname in {"summary", "content"} and child.text and not snippet:
                    snippet = _clean_html_snippet(child.text)
                elif cname in {"published", "updated"} and child.text and not published:
                    published = _parse_date_str(child.text)
            if title and link:
                canon = canonicalize_url(link)
                items.append(
                    RadarItem(
                        id=make_radar_id(canon, title),
                        date=today,
                        title=title,
                        url=link,
                        primary_url=canon,
                        source_name=source_name,
                        category=category,
                        origin="radar",
                        published=published,
                        raw_snippet=snippet,
                    )
                )
            if len(items) >= max_items:
                break
        return items

    # RSS 2.0 / RDF
    channel_items: list[ET.Element] = []
    for elem in root.iter():
        if _local_tag(elem.tag) == "item":
            channel_items.append(elem)

    for entry in channel_items:
        title = ""
        link = ""
        snippet = ""
        published = ""
        for child in entry:
            cname = _local_tag(child.tag)
            if cname == "title" and child.text:
                title = _WS_RE.sub(" ", html.unescape(child.text)).strip()
            elif cname == "link" and child.text and not link:
                link = child.text.strip()
            elif cname in {"description", "encoded", "summary"} and child.text and not snippet:
                snippet = _clean_html_snippet(child.text)
            elif cname in {"pubdate", "date", "published"} and child.text and not published:
                published = _parse_date_str(child.text)
        if title and link:
            canon = canonicalize_url(link)
            items.append(
                RadarItem(
                    id=make_radar_id(canon, title),
                    date=today,
                    title=title,
                    url=link,
                    primary_url=canon,
                    source_name=source_name,
                    category=category,
                    origin="radar",
                    published=published,
                    raw_snippet=snippet,
                )
            )
        if len(items) >= max_items:
            break
    return items


def load_radar_config(vault_path: Path) -> RadarConfig:
    """Load <vault>/radar.toml or return default configuration."""
    cfg_path = vault_path / "radar.toml"
    if not cfg_path.is_file():
        return RadarConfig()
    raw = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    return RadarConfig.model_validate(raw)


def save_radar_config(vault_path: Path, config: RadarConfig) -> Path:
    """Write <vault>/radar.toml."""
    cfg_path = vault_path / "radar.toml"
    cfg_path.write_text(tomli_w.dumps(config.model_dump(mode="json")), encoding="utf-8")
    return cfg_path


def init_radar_config(vault_path: Path, *, force: bool = False) -> Path:
    cfg_path = vault_path / "radar.toml"
    if cfg_path.is_file() and not force:
        return cfg_path
    return save_radar_config(vault_path, RadarConfig())


class RadarStore:
    """File-backed daily digest store under <vault>/.wiki/radar/ + Markdown view in inbox/digests/."""

    def __init__(self, vault_path: Path) -> None:
        self.vault_path = vault_path.expanduser().resolve()
        self.radar_dir = self.vault_path / ".wiki" / "radar"
        self.digests_dir = self.radar_dir / "digests"
        self.seen_path = self.radar_dir / "seen.json"
        self.md_digests_dir = self.vault_path / "inbox" / "digests"

    def _load_seen(self) -> dict[str, dict[str, str]]:
        if not self.seen_path.is_file():
            return {"urls": {}, "titles": {}}
        try:
            data = json.loads(self.seen_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {
                    "urls": dict(data.get("urls") or {}),
                    "titles": dict(data.get("titles") or {}),
                }
        except Exception:
            pass
        return {"urls": {}, "titles": {}}

    def _save_seen(self, seen: dict[str, dict[str, str]]) -> None:
        self.radar_dir.mkdir(parents=True, exist_ok=True)
        self.seen_path.write_text(json.dumps(seen, ensure_ascii=False, indent=2), encoding="utf-8")

    def is_seen(self, url: str, title: str) -> bool:
        seen = self._load_seen()
        canon = canonicalize_url(url)
        tkey = normalize_title_key(title)
        if canon and canon in seen["urls"]:
            return True
        if tkey and len(tkey) >= 12 and tkey in seen["titles"]:
            return True
        return False

    def mark_seen(self, items: list[RadarItem]) -> None:
        seen = self._load_seen()
        for it in items:
            canon = canonicalize_url(it.primary_url or it.url)
            if canon:
                seen["urls"][canon] = it.date
            orig = canonicalize_url(it.url)
            if orig:
                seen["urls"][orig] = it.date
            tkey = normalize_title_key(it.title)
            if tkey and len(tkey) >= 12:
                seen["titles"][tkey] = it.date
        self._save_seen(seen)

    def digest_json_path(self, digest_date: str) -> Path:
        return self.digests_dir / f"{digest_date}.json"

    def load_digest(self, digest_date: str) -> list[RadarItem]:
        p = self.digest_json_path(digest_date)
        if not p.is_file():
            return []
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            return [RadarItem.model_validate(x) for x in raw]
        except Exception:
            return []

    def save_digest(self, digest_date: str, items: list[RadarItem]) -> Path:
        self.digests_dir.mkdir(parents=True, exist_ok=True)
        items_sorted = sorted(
            items,
            key=lambda x: (
                0 if x.origin in {"gdocs", "inbox", "chat"} else 1,
                -x.score,
                x.title.lower(),
            ),
        )
        p = self.digest_json_path(digest_date)
        p.write_text(
            json.dumps([x.model_dump(mode="json") for x in items_sorted], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        self.write_markdown_digest(digest_date, items_sorted)
        return p

    def upsert_items(self, digest_date: str, new_items: list[RadarItem]) -> list[RadarItem]:
        existing = self.load_digest(digest_date)
        by_id = {x.id: x for x in existing}
        for it in new_items:
            if it.id in by_id:
                prev = by_id[it.id]
                # Preserve terminal workflow states
                if prev.status == "ingested":
                    it.status = prev.status
                    it.ingested_page = prev.ingested_page
                    it.ingested_slug = prev.ingested_slug
            by_id[it.id] = it
        merged = list(by_id.values())
        self.save_digest(digest_date, merged)
        self.mark_seen(new_items)
        return merged

    def list_items(
        self,
        *,
        digest_date: str | None = None,
        days: int = 14,
        status: str | None = None,
        category: str | None = None,
    ) -> list[RadarItem]:
        if digest_date:
            items = self.load_digest(digest_date)
        else:
            items = []
            if self.digests_dir.is_dir():
                files = sorted(self.digests_dir.glob("*.json"), reverse=True)[: max(1, days)]
                for jf in files:
                    items.extend(self.load_digest(jf.stem))

        out: list[RadarItem] = []
        for it in items:
            if status and status != "all" and it.status != status:
                continue
            if category and category != "all" and it.category != category:
                continue
            out.append(it)
        return out

    def find_item(self, item_id: str) -> tuple[str, RadarItem] | None:
        key = item_id.strip().lower()
        if not key or not self.digests_dir.is_dir():
            return None
        for jf in sorted(self.digests_dir.glob("*.json"), reverse=True):
            for it in self.load_digest(jf.stem):
                if it.id.lower() == key or it.id.lower().startswith(key):
                    return jf.stem, it
        return None

    def update_item(self, digest_date: str, updated: RadarItem) -> None:
        items = self.load_digest(digest_date)
        replaced = False
        for i, it in enumerate(items):
            if it.id == updated.id:
                items[i] = updated
                replaced = True
                break
        if not replaced:
            items.append(updated)
        self.save_digest(digest_date, items)

    def write_markdown_digest(self, digest_date: str, items: list[RadarItem]) -> Path:
        """Render a human-friendly Obsidian checklist under inbox/digests/YYYY-MM-DD.md."""
        self.md_digests_dir.mkdir(parents=True, exist_ok=True)
        out_path = self.md_digests_dir / f"{digest_date}.md"

        cat_labels = {
            "inbox": "随手投喂 / Google 文档 / 公众号溯源",
            "ai_infra": "AI Infra（推理 / 训练 / 算子 / 集群）",
            "agentic_rl": "Agentic RL（后训练 / Rollout / 框架）",
            "tech_blog": "工业界工程博客与开源动态",
            "industry_news": "泛科技与 AI 行业动态",
            "paper": "高价值系统与前沿论文",
        }
        order = ["inbox", "ai_infra", "agentic_rl", "tech_blog", "industry_news", "paper"]

        lines = [
            f"# Daily Radar & Inbox · {digest_date}",
            "",
            "> 勾选你想正式编译进 Wiki 的条目（将 `- [ ]` 改为 `- [x]`），然后运行：",
            f"> `uv run wiki radar promote --from-md inbox/digests/{digest_date}.md`",
            "> 或直接在 Editorial Studio 网页端 **Radar & Inbox** 标签页勾选并点击编译。",
            "",
        ]

        grouped: dict[str, list[RadarItem]] = {k: [] for k in order}
        for it in items:
            if it.status == "dismissed":
                continue
            bucket = "inbox" if it.origin in {"gdocs", "inbox", "chat"} else it.category
            grouped.setdefault(bucket, []).append(it)

        for key in order:
            bucket_items = grouped.get(key) or []
            if not bucket_items:
                continue
            lines.append(f"## {cat_labels.get(key, key)} ({len(bucket_items)})")
            lines.append("")
            for it in bucket_items:
                checked = "x" if it.status in {"selected", "ingested"} else " "
                status_tag = f" `[已入库 -> [[{it.ingested_slug}]]]`" if it.status == "ingested" and it.ingested_slug else ""
                score_str = f"[{it.score:.1f}]" if it.score > 0 else "[NEW]"
                sig_badge = {"high": " · 工业界强信号", "medium": " · 工程参考", "low": " · 偏学术"}.get(
                    it.industry_signal, ""
                )
                target_url = it.primary_url or it.url
                lines.append(
                    f"- [{checked}] `{it.id}` **{score_str}** [{it.title}]({target_url}) — _{it.source_name}{sig_badge}_{status_tag}"
                )
                if it.summary_zh:
                    lines.append(f"  - 摘要：{it.summary_zh}")
                if it.why_it_matters:
                    lines.append(f"  - 价值：{it.why_it_matters}")
                if it.primary_url and canonicalize_url(it.primary_url) != canonicalize_url(it.url):
                    lines.append(f"  - 一手溯源：{it.primary_url}（原入口：{it.url}）")
                if it.related_slugs:
                    rel_links = " · ".join(f"[[{s}]]" for s in it.related_slugs[:4])
                    lines.append(f"  - 关联库内：{rel_links}")
            lines.append("")

        out_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
        return out_path


def parse_checked_ids_from_markdown(md_path: Path) -> list[str]:
    """Extract checked Radar item IDs (`- [x] `rd_xxxxxxxxxx` ...`) from a digest Markdown file."""
    text = md_path.read_text(encoding="utf-8")
    ids: list[str] = []
    for line in text.splitlines():
        m = re.match(r"^\s*-\s*\[[xX]\]\s*`(rd_[0-9a-f]+)`", line)
        if m:
            ids.append(m.group(1))
    return ids


def _fetch_hacker_news(
    client: httpx.Client,
    cfg: RadarConfig,
    digest_date: str,
) -> list[RadarItem]:
    resp = client.get(
        "https://hn.algolia.com/api/v1/search_by_date",
        params={
            "tags": "story",
            "numericFilters": f"points>{cfg.hn_min_points}",
            "hitsPerPage": 50,
        },
    )
    resp.raise_for_status()
    hits = resp.json().get("hits") or []
    kws = [k.lower() for k in cfg.hn_keywords if k.strip()]
    items: list[RadarItem] = []
    for h in hits:
        title = (h.get("title") or "").strip()
        url = (h.get("url") or "").strip()
        if not title or not url:
            continue
        title_l = title.lower()
        if kws and not any(k in title_l for k in kws):
            continue
        pts = int(h.get("points") or 0)
        cmts = int(h.get("num_comments") or 0)
        created = str(h.get("created_at") or "")[:10]
        canon = canonicalize_url(url)
        items.append(
            RadarItem(
                id=make_radar_id(canon, title),
                date=digest_date,
                title=title,
                url=url,
                primary_url=canon,
                source_name=f"Hacker News ({pts}↑)",
                category="industry_news",
                origin="radar",
                published=created,
                raw_snippet=f"Hacker News score: {pts} points, {cmts} comments. URL: {url}",
            )
        )
        if len(items) >= cfg.hn_max_items:
            break
    return items


def _fetch_hf_daily_papers(
    client: httpx.Client,
    cfg: RadarConfig,
    digest_date: str,
) -> list[RadarItem]:
    resp = client.get("https://huggingface.co/api/daily_papers")
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, list):
        return []
    # Prefer papers with higher upvotes and/or industry orgs / GitHub repos
    scored_entries = sorted(
        data,
        key=lambda e: int((e.get("paper") or {}).get("upvotes") or 0),
        reverse=True,
    )
    items: list[RadarItem] = []
    for entry in scored_entries[: cfg.hf_max_items]:
        paper = entry.get("paper") or {}
        pid = str(paper.get("id") or "").strip()
        title = _WS_RE.sub(" ", str(paper.get("title") or entry.get("title") or "")).strip()
        if not pid or not title:
            continue
        arxiv_url = f"https://arxiv.org/abs/{pid}"
        upvotes = int(paper.get("upvotes") or 0)
        summary = _clean_html_snippet(str(paper.get("summary") or entry.get("summary") or ""), 450)
        org = (entry.get("organization") or {}).get("fullname") or (entry.get("organization") or {}).get("name") or ""
        gh_repo = str(paper.get("githubRepo") or "").strip()
        snippet_parts = []
        if org:
            snippet_parts.append(f"Org: {org}")
        if gh_repo:
            snippet_parts.append(f"GitHub: {gh_repo}")
        snippet_parts.append(f"Upvotes: {upvotes}")
        if summary:
            snippet_parts.append(summary)
        items.append(
            RadarItem(
                id=make_radar_id(arxiv_url, title),
                date=digest_date,
                title=title,
                url=arxiv_url,
                primary_url=arxiv_url,
                source_name=f"HF Daily Papers ({upvotes}↑)" + (f" · {org}" if org else ""),
                category="paper",
                origin="radar",
                published=str(entry.get("publishedAt") or "")[:10],
                raw_snippet=" | ".join(snippet_parts),
            )
        )
    return items


def _fetch_arxiv_query(
    client: httpx.Client,
    qcfg: ArxivQueryConfig,
    digest_date: str,
) -> list[RadarItem]:
    resp = client.get(
        "https://export.arxiv.org/api/query",
        params={
            "search_query": qcfg.query,
            "start": 0,
            "max_results": qcfg.max_results,
            "sortBy": "submittedDate",
            "sortOrder": "descending",
        },
    )
    resp.raise_for_status()
    return parse_rss_or_atom(
        resp.text,
        source_name=qcfg.name,
        category=qcfg.category,
        max_items=qcfg.max_results,
        digest_date=digest_date,
    )


def _compact_wiki_catalog(vault_path: Path, max_chars: int = 5000) -> str:
    idx_path = vault_path / "wiki" / "index.md"
    if not idx_path.is_file():
        return "(Vault index empty)"
    lines = idx_path.read_text(encoding="utf-8", errors="replace").splitlines()
    entries = [ln.strip() for ln in lines if ln.strip().startswith("- [[")]
    out = "\n".join(entries)
    return out[:max_chars] if len(out) > max_chars else out


def _triage_items_with_llm(
    vault_path: Path,
    wiki_cfg: WikiConfig,
    radar_cfg: RadarConfig,
    items: list[RadarItem],
    digest_date: str,
    llm_client: BaseLLMClient | None = None,
) -> LLMUsage:
    if not items:
        return LLMUsage()

    client = llm_client or create_llm_client(
        wiki_cfg.llm, vault_path=vault_path, trace_settings=wiki_cfg.trace
    )
    catalog = _compact_wiki_catalog(vault_path)
    system_prompt = (
        radar_cfg.focus_prompt.strip()
        + "\n\n输出要求：\n"
        + "1. 对每个输入条目给出 `score` (0.0-10.0)、`industry_signal` (`high`/`medium`/`low`)、"
        + "`category` (`ai_infra`/`agentic_rl`/`tech_blog`/`industry_news`/`paper`)。\n"
        + "2. `summary_zh`: 1-2 句精炼中文摘要，直击核心技术或事实（保留英文专有名词）。\n"
        + "3. `why_it_matters`: 一句话说明其工业界/工程落地意义（如纯学院派玩具实验请直说）。\n"
        + "4. `related_slugs`: 从下面提供的现有 Wiki 索引中挑出 0-3 个最相关的精确 slug（没有则空数组，严禁编造）。\n"
        + "5. `tags`: 2-4 个简短英文/中文标签。\n\n"
        + f"## 现有 Wiki 索引（用于匹配 related_slugs）\n{catalog}\n"
    )

    total_usage = LLMUsage()
    by_id = {it.id: it for it in items}
    batch_size = radar_cfg.triage_batch_size

    for start in range(0, len(items), batch_size):
        batch = items[start : start + batch_size]
        lines = [f"请批量评估以下 {len(batch)} 条候选内容（日期 {digest_date}）：", ""]
        for it in batch:
            lines.append(
                f"- id: `{it.id}` | source: {it.source_name} | hint_category: {it.category} | published: {it.published}\n"
                f"  title: {it.title}\n"
                f"  url: {it.primary_url or it.url}\n"
                f"  snippet: {it.raw_snippet[:350]}"
            )
        user_prompt = "\n".join(lines)
        with trace_scope(op="radar", stage="triage", target=f"{digest_date}#b{start // batch_size + 1}"):
            resp, usage = client.generate_json(system_prompt, user_prompt, _TriageBatchResponse)
        total_usage = LLMUsage(
            prompt_tokens=total_usage.prompt_tokens + usage.prompt_tokens,
            cache_hit_tokens=total_usage.cache_hit_tokens + usage.cache_hit_tokens,
            cache_miss_tokens=total_usage.cache_miss_tokens + usage.cache_miss_tokens,
            completion_tokens=total_usage.completion_tokens + usage.completion_tokens,
            total_tokens=total_usage.total_tokens + usage.total_tokens,
        )
        for dec in resp.items:
            target = by_id.get(dec.id)
            if not target:
                continue
            target.score = round(float(dec.score), 1)
            target.industry_signal = dec.industry_signal
            if target.origin == "radar":
                target.category = dec.category
            target.summary_zh = dec.summary_zh.strip()
            target.why_it_matters = dec.why_it_matters.strip()
            target.related_slugs = [s.strip() for s in dec.related_slugs if s.strip()][:4]
            target.tags = [t.strip() for t in dec.tags if t.strip()][:5]

    return total_usage


def fetch_daily_radar(
    vault_path: Path,
    wiki_cfg: WikiConfig,
    *,
    digest_date: str | None = None,
    use_llm: bool = True,
    force: bool = False,
    timeout: float = 15.0,
    llm_client: BaseLLMClient | None = None,
) -> RadarFetchResult:
    """Fetch all configured feeds/APIs, deduplicate, triage with LLM, and persist today's digest."""
    today = digest_date or date.today().isoformat()
    radar_cfg = load_radar_config(vault_path)
    store = RadarStore(vault_path)
    result = RadarFetchResult(digest_date=today)

    raw_candidates: list[RadarItem] = []

    client_kwargs: dict[str, Any] = {
        "follow_redirects": True,
        "timeout": timeout,
        "headers": {"User-Agent": _USER_AGENT},
    }
    if not any(
        os.environ.get(k) for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")
    ):
        sys_proxies = urllib.request.getproxies()
        detected_proxy = sys_proxies.get("https") or sys_proxies.get("http")
        if detected_proxy:
            client_kwargs["proxy"] = detected_proxy

    with httpx.Client(**client_kwargs) as client:
        # 1. GitHub Releases (Industry AI Infra & Agentic RL frameworks)
        for repo in radar_cfg.github_releases:
            repo_clean = repo.strip().strip("/")
            if not repo_clean:
                continue
            src_name = f"GitHub Release · {repo_clean}"
            try:
                resp = client.get(f"https://github.com/{repo_clean}/releases.atom")
                resp.raise_for_status()
                cat: RadarCategory = "agentic_rl" if any(
                    k in repo_clean.lower() for k in ("verl", "rlhf", "rl", "slime", "skyrl")
                ) else "ai_infra"
                fetched = parse_rss_or_atom(
                    resp.text,
                    source_name=src_name,
                    category=cat,
                    max_items=2,
                    digest_date=today,
                )
                for it in fetched:
                    if repo_clean.lower() not in it.title.lower():
                        it.title = f"{repo_clean}: {it.title}"
                raw_candidates.extend(fetched)
                result.source_stats.append(SourceFetchStat(name=src_name, ok=True, fetched=len(fetched)))
            except Exception as exc:
                result.source_stats.append(SourceFetchStat(name=src_name, ok=False, error=str(exc)[:140]))

        # 2. RSS / Atom feeds (Industry engineering blogs + broad AI/Tech news)
        for feed in radar_cfg.feeds:
            if not feed.enabled:
                continue
            try:
                resp = client.get(feed.url)
                resp.raise_for_status()
                fetched = parse_rss_or_atom(
                    resp.text,
                    source_name=feed.name,
                    category=feed.category,
                    max_items=feed.max_items,
                    digest_date=today,
                )
                raw_candidates.extend(fetched)
                result.source_stats.append(SourceFetchStat(name=feed.name, ok=True, fetched=len(fetched)))
            except Exception as exc:
                result.source_stats.append(SourceFetchStat(name=feed.name, ok=False, error=str(exc)[:140]))

        # 3. Hacker News
        if radar_cfg.hn_enabled:
            try:
                fetched = _fetch_hacker_news(client, radar_cfg, today)
                raw_candidates.extend(fetched)
                result.source_stats.append(SourceFetchStat(name="Hacker News", ok=True, fetched=len(fetched)))
            except Exception as exc:
                result.source_stats.append(SourceFetchStat(name="Hacker News", ok=False, error=str(exc)[:140]))

        # 4. HuggingFace Daily Papers
        if radar_cfg.hf_daily_papers:
            try:
                fetched = _fetch_hf_daily_papers(client, radar_cfg, today)
                raw_candidates.extend(fetched)
                result.source_stats.append(SourceFetchStat(name="HF Daily Papers", ok=True, fetched=len(fetched)))
            except Exception as exc:
                result.source_stats.append(SourceFetchStat(name="HF Daily Papers", ok=False, error=str(exc)[:140]))

        # 5. arXiv targeted queries
        for aq in radar_cfg.arxiv_queries:
            if not aq.enabled:
                continue
            try:
                fetched = _fetch_arxiv_query(client, aq, today)
                raw_candidates.extend(fetched)
                result.source_stats.append(SourceFetchStat(name=aq.name, ok=True, fetched=len(fetched)))
            except Exception as exc:
                result.source_stats.append(SourceFetchStat(name=aq.name, ok=False, error=str(exc)[:140]))

    # Cross-source & cross-day deduplication
    deduped: list[RadarItem] = []
    batch_urls: set[str] = set()
    batch_titles: set[str] = set()

    for it in raw_candidates:
        canon = canonicalize_url(it.primary_url or it.url)
        tkey = normalize_title_key(it.title)
        if canon in batch_urls or (tkey and len(tkey) >= 12 and tkey in batch_titles):
            result.skipped_duplicates += 1
            continue
        if not force and store.is_seen(canon, it.title):
            result.skipped_duplicates += 1
            continue
        batch_urls.add(canon)
        if tkey:
            batch_titles.add(tkey)
        deduped.append(it)

    # Cap items sent to LLM while preserving diversity across categories
    capped = _balanced_cap(deduped, radar_cfg.max_items_per_run)

    if use_llm and capped:
        result.usage = _triage_items_with_llm(
            vault_path,
            wiki_cfg,
            radar_cfg,
            capped,
            today,
            llm_client=llm_client,
        )

    if capped:
        store.upsert_items(today, capped)
    elif not store.digest_json_path(today).is_file():
        store.save_digest(today, [])

    result.new_items = sorted(capped, key=lambda x: -x.score)
    result.markdown_path = store.md_digests_dir / f"{today}.md"
    return result


def _balanced_cap(items: list[RadarItem], limit: int) -> list[RadarItem]:
    """Keep up to `limit` items using round-robin across categories so no single source dominates."""
    if len(items) <= limit:
        return items
    buckets: dict[str, list[RadarItem]] = {}
    for it in items:
        buckets.setdefault(it.category, []).append(it)
    order = ["ai_infra", "agentic_rl", "tech_blog", "industry_news", "paper", "inbox"]
    keys = [k for k in order if k in buckets] + [k for k in buckets if k not in order]

    selected: list[RadarItem] = []
    idx = 0
    while len(selected) < limit and keys:
        next_keys: list[str] = []
        for k in keys:
            if idx < len(buckets[k]):
                selected.append(buckets[k][idx])
                if len(selected) >= limit:
                    break
                if idx + 1 < len(buckets[k]):
                    next_keys.append(k)
        keys = next_keys
        idx += 1
    return selected
