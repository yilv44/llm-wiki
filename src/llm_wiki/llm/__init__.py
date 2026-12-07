"""LLM client factory with automatic local tracing attachment."""

from __future__ import annotations

from pathlib import Path

from llm_wiki.config import LLMSettings, TraceSettings
from llm_wiki.llm.base import BaseLLMClient
from llm_wiki.llm.gemini import GeminiClient
from llm_wiki.llm.openai_compat import OpenAICompatClient
from llm_wiki.tracing import TraceStore


def create_llm_client(
    settings: LLMSettings,
    *,
    vault_path: Path | None = None,
    trace_settings: TraceSettings | None = None,
) -> BaseLLMClient:
    trace_store: TraceStore | None = None
    if vault_path is not None and (trace_settings is None or trace_settings.enabled):
        trace_store = TraceStore(vault_path, trace_settings)

    if settings.provider == "gemini":
        return GeminiClient(settings, trace_store=trace_store)
    return OpenAICompatClient(settings, trace_store=trace_store)
