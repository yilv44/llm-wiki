"""Optional Google Gemini API provider using google-genai (>=3.5.0) Interactions API."""

from __future__ import annotations

import time
import traceback
from typing import TypeVar

from pydantic import BaseModel

from llm_wiki.config import LLMSettings
from llm_wiki.llm.base import BaseLLMClient, parse_pydantic_json
from llm_wiki.models import LLMUsage
from llm_wiki.tracing import TraceStore

T = TypeVar("T", bound=BaseModel)


class GeminiClient(BaseLLMClient):
    """Gemini provider backed by the modern google-genai Interactions API."""

    def __init__(self, settings: LLMSettings, trace_store: TraceStore | None = None) -> None:
        try:
            from google import genai
        except ImportError as exc:
            raise RuntimeError(
                "Gemini SDK not installed. Run `uv sync --extra gemini` to enable Gemini API."
            ) from exc

        self.settings = settings
        self.model_name = settings.model
        self.trace_store = trace_store
        api_key = settings.resolve_api_key()
        self._client = genai.Client(api_key=api_key)

    @staticmethod
    def _extract_usage(interaction: object) -> LLMUsage:
        usage = getattr(interaction, "usage", None)
        if usage is None:
            return LLMUsage()
        prompt = int(getattr(usage, "total_input_tokens", 0) or getattr(usage, "input_tokens", 0) or 0)
        cached = int(getattr(usage, "total_cached_tokens", 0) or getattr(usage, "cached_tokens", 0) or 0)
        completion = int(
            getattr(usage, "total_output_tokens", 0) or getattr(usage, "output_tokens", 0) or 0
        )
        total = int(getattr(usage, "total_tokens", 0) or (prompt + completion))
        return LLMUsage(
            prompt_tokens=prompt,
            cache_hit_tokens=cached,
            cache_miss_tokens=max(0, prompt - cached),
            completion_tokens=completion,
            total_tokens=total,
        )

    def generate_text(self, system: str, user: str) -> tuple[str, LLMUsage]:
        t0 = time.perf_counter()
        try:
            interaction = self._client.interactions.create(
                model=self.settings.model,
                system_instruction=system,
                input=user,
                store=False,
                generation_config={
                    "temperature": self.settings.temperature,
                    "max_output_tokens": self.settings.max_tokens,
                },
            )
            latency_ms = int((time.perf_counter() - t0) * 1000)
            text = (getattr(interaction, "output_text", None) or "").strip()
            usage = self._extract_usage(interaction)
            if self.trace_store is not None:
                self.trace_store.record_span(
                    provider=self.settings.provider,
                    model=self.settings.model,
                    stage="generate_text",
                    attempt=1,
                    status="ok",
                    latency_ms=latency_ms,
                    usage=usage,
                    system_prompt=system,
                    user_prompt=user,
                    raw_response=text,
                )
            return text, usage
        except Exception as exc:
            latency_ms = int((time.perf_counter() - t0) * 1000)
            if self.trace_store is not None:
                self.trace_store.record_span(
                    provider=self.settings.provider,
                    model=self.settings.model,
                    stage="generate_text",
                    attempt=1,
                    status="error",
                    latency_ms=latency_ms,
                    usage=LLMUsage(),
                    system_prompt=system,
                    user_prompt=user,
                    error=str(exc),
                    error_traceback=traceback.format_exc(),
                )
            raise

    def generate_json(self, system: str, user: str, schema: type[T]) -> tuple[T, LLMUsage]:
        t0 = time.perf_counter()
        raw_text = ""
        usage = LLMUsage()
        try:
            interaction = self._client.interactions.create(
                model=self.settings.model,
                system_instruction=system,
                input=user,
                store=False,
                response_format=schema.model_json_schema(),
                response_mime_type="application/json",
                generation_config={
                    "temperature": self.settings.temperature,
                    "max_output_tokens": self.settings.max_tokens,
                },
            )
            latency_ms = int((time.perf_counter() - t0) * 1000)
            raw_text = (getattr(interaction, "output_text", None) or "").strip()
            usage = self._extract_usage(interaction)
            parsed = parse_pydantic_json(raw_text, schema)
            if self.trace_store is not None:
                self.trace_store.record_span(
                    provider=self.settings.provider,
                    model=self.settings.model,
                    stage="generate_json",
                    attempt=1,
                    status="ok",
                    latency_ms=latency_ms,
                    usage=usage,
                    system_prompt=system,
                    user_prompt=user,
                    raw_response=raw_text,
                )
            return parsed, usage
        except Exception as exc:
            latency_ms = int((time.perf_counter() - t0) * 1000)
            if self.trace_store is not None:
                self.trace_store.record_span(
                    provider=self.settings.provider,
                    model=self.settings.model,
                    stage="generate_json",
                    attempt=1,
                    status="error",
                    latency_ms=latency_ms,
                    usage=usage,
                    system_prompt=system,
                    user_prompt=user,
                    raw_response=raw_text,
                    error=str(exc),
                    error_traceback=traceback.format_exc(),
                )
            raise
