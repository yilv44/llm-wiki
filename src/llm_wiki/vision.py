"""Multimodal screenshot/image analyzer using OpenAI-compatible vision models (default: deepseek-flash)."""

from __future__ import annotations

import base64
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from openai import OpenAI

from llm_wiki.config import WikiConfig
from llm_wiki.models import LLMUsage
from llm_wiki.tracing import TraceStore, trace_scope

_VISION_SYSTEM_PROMPT = """你是一位精通 AI Infra、Agentic RL 与前沿工程技术的视觉情报解析专家。
用户发来了一张截图（可能是微信公众号文章、技术博客、论文片段、架构图、GitHub 仓库、聊天记录或社媒动态）。

请准确提取截图中的高价值信息，严格按以下 Markdown 结构输出（严禁编造截图中不存在的 URL、论文号或数字）：
1. 第一行给出简洁标题（`# <标题>`）。
2. 如果图中可见任何链接、arXiv 编号（如 `2501.12345`）、GitHub 仓库名（`owner/repo`）、英文原论文标题、项目/模型/作者名，务必在 `## 溯源线索` 中逐条原样列出。
3. 在 `## 核心内容摘录` 中整理截图中所有关键文字、数据指标、架构要点与结论（中文为主，保留英文专有名词与代码/公式）。
"""


@dataclass
class VisionAnalysisResult:
    extracted_markdown: str
    model: str
    usage: LLMUsage


def detect_image_mime(data: bytes, suffix: str = "") -> tuple[str, str]:
    """Detect image MIME type and file extension from magic bytes (fallback to suffix)."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif", ".gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", ".webp"
    ext = suffix.lower()
    mapping = {
        ".jpg": ("image/jpeg", ".jpg"),
        ".jpeg": ("image/jpeg", ".jpg"),
        ".png": ("image/png", ".png"),
        ".gif": ("image/gif", ".gif"),
        ".webp": ("image/webp", ".webp"),
    }
    return mapping.get(ext, ("image/jpeg", ".jpg"))


def analyze_image_with_vision(
    image_path: Path,
    wiki_cfg: WikiConfig,
    *,
    caption: str = "",
    vault_path: Path | None = None,
    vision_model: str | None = None,
) -> VisionAnalysisResult:
    """Send a local image/screenshot to an OpenAI-compatible vision model (default: deepseek-flash)."""
    path = image_path.expanduser().resolve()
    raw_bytes = path.read_bytes()
    mime, _ = detect_image_mime(raw_bytes, path.suffix)
    b64 = base64.b64encode(raw_bytes).decode("ascii")

    model_name = (vision_model or wiki_cfg.llm.vision_model or "deepseek-flash").strip()
    api_key = wiki_cfg.llm.resolve_api_key()
    base_url = wiki_cfg.llm.base_url or "https://api.deepseek.com"

    user_instruction = "请解析这张截图，提取所有可见的标题、原论文/GitHub 溯源线索以及核心技术内容。"
    if caption.strip():
        user_instruction += f"\n\n用户附言：{caption.strip()}"

    client = OpenAI(api_key=api_key, base_url=base_url)
    t0 = time.perf_counter()
    trace_store = (
        TraceStore(vault_path, wiki_cfg.trace)
        if (vault_path is not None and wiki_cfg.trace.enabled)
        else None
    )

    with trace_scope(op="inbox", stage="vision_ocr", target=path.name):
        try:
            resp = client.chat.completions.create(
                model=model_name,
                temperature=0.1,
                max_tokens=2048,
                messages=[
                    {"role": "system", "content": _VISION_SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": user_instruction},
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:{mime};base64,{b64}"},
                            },
                        ],
                    },
                ],
            )
            content = (resp.choices[0].message.content or "").strip()
            raw_usage: Any = resp.usage
            prompt_tokens = int(getattr(raw_usage, "prompt_tokens", 0) or 0)
            completion_tokens = int(getattr(raw_usage, "completion_tokens", 0) or 0)
            total_tokens = int(getattr(raw_usage, "total_tokens", 0) or (prompt_tokens + completion_tokens))
            hit = int(getattr(raw_usage, "prompt_cache_hit_tokens", 0) or 0)
            miss = int(getattr(raw_usage, "prompt_cache_miss_tokens", 0) or max(0, prompt_tokens - hit))
            usage = LLMUsage(
                prompt_tokens=prompt_tokens,
                cache_hit_tokens=hit,
                cache_miss_tokens=miss,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
            )
            if trace_store is not None:
                trace_store.record_span(
                    provider=wiki_cfg.llm.provider,
                    model=model_name,
                    stage="vision_ocr",
                    attempt=1,
                    status="ok",
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                    usage=usage,
                    system_prompt=_VISION_SYSTEM_PROMPT,
                    user_prompt=f"[Image: {path.name}, {len(raw_bytes)} bytes]\n{user_instruction}",
                    raw_response=content,
                )
            return VisionAnalysisResult(extracted_markdown=content, model=model_name, usage=usage)
        except Exception as exc:
            if trace_store is not None:
                trace_store.record_span(
                    provider=wiki_cfg.llm.provider,
                    model=model_name,
                    stage="vision_ocr",
                    attempt=1,
                    status="error",
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                    usage=LLMUsage(),
                    system_prompt=_VISION_SYSTEM_PROMPT,
                    user_prompt=f"[Image: {path.name}, {len(raw_bytes)} bytes]\n{user_instruction}",
                    error=str(exc),
                )
            raise
