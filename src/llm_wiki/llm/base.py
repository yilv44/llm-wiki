"""Base LLM client interface and JSON extraction utilities."""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable, TypeVar

from pydantic import BaseModel

from llm_wiki.models import LLMUsage

T = TypeVar("T", bound=BaseModel)


@dataclass
class ToolCallSpec:
    id: str
    name: str
    arguments: str = "{}"


@dataclass
class ChatTurnResult:
    content: str = ""
    tool_calls: list[ToolCallSpec] = field(default_factory=list)
    usage: LLMUsage = field(default_factory=LLMUsage)
    reasoning: str | None = None

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*\})\s*```", re.DOTALL)


def extract_json_text(raw_text: str) -> str:
    """Extract a clean JSON object string even if wrapped in code fences or commentary."""
    text = raw_text.strip()
    fence = _JSON_FENCE_RE.search(text)
    if fence:
        return fence.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return text[start : end + 1]
    return text


def parse_pydantic_json(raw_text: str, schema: type[T]) -> T:
    """Parse raw JSON string into a validated Pydantic model."""
    cleaned = extract_json_text(raw_text)
    data = json.loads(cleaned)
    return schema.model_validate(data)


class BaseLLMClient(ABC):
    """Minimal provider-agnostic interface for text and structured JSON generation."""

    model_name: str

    @abstractmethod
    def generate_text(self, system: str, user: str) -> tuple[str, LLMUsage]:
        """Generate plain Markdown/text response."""

    def generate_text_stream(
        self,
        system: str,
        user: str,
        *,
        on_chunk: Callable[[str], None] | None = None,
    ) -> tuple[str, LLMUsage]:
        """Generate text with incremental chunk callbacks (falls back to non-streaming by default)."""
        text, usage = self.generate_text(system, user)
        if on_chunk and text:
            on_chunk(text)
        return text, usage

    @abstractmethod
    def generate_json(self, system: str, user: str, schema: type[T]) -> tuple[T, LLMUsage]:
        """Generate structured JSON validated against a Pydantic schema."""

    def chat_stream_with_tools(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str = "auto",
        on_chunk: Callable[[str], None] | None = None,
        stage: str = "agent_turn",
    ) -> ChatTurnResult:
        """Multi-turn chat supporting OpenAI-format tool calling with live content streaming."""
        sys_text = "\n\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "system")
        user_text = "\n\n".join(str(m.get("content") or "") for m in messages if m.get("role") != "system")
        text, usage = self.generate_text_stream(sys_text, user_text, on_chunk=on_chunk)
        return ChatTurnResult(content=text, tool_calls=[], usage=usage)
