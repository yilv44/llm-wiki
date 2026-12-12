"""OpenAI-compatible LLM provider (default preset: DeepSeek API) with full trace capture."""

from __future__ import annotations

import json
import time
import traceback
from typing import Any, Callable, TypeVar

from openai import OpenAI
from pydantic import BaseModel

from llm_wiki.config import LLMSettings
from llm_wiki.llm.base import BaseLLMClient, ChatTurnResult, ToolCallSpec, parse_pydantic_json
from llm_wiki.models import LLMUsage
from llm_wiki.tracing import TraceStore

T = TypeVar("T", bound=BaseModel)


class OpenAICompatClient(BaseLLMClient):
    """Works with DeepSeek, OpenAI, OpenRouter, Ollama, or any OpenAI-compatible endpoint."""

    def __init__(self, settings: LLMSettings, trace_store: TraceStore | None = None) -> None:
        self.settings = settings
        self.model_name = settings.model
        self.trace_store = trace_store
        api_key = settings.resolve_api_key()
        kwargs: dict[str, object] = {"api_key": api_key}
        if settings.base_url:
            kwargs["base_url"] = settings.base_url
        self._client = OpenAI(**kwargs)  # type: ignore[arg-type]

    @staticmethod
    def _extract_usage(resp: object) -> LLMUsage:
        usage = getattr(resp, "usage", None)
        if usage is None:
            return LLMUsage()

        prompt = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion = int(getattr(usage, "completion_tokens", 0) or 0)
        total = int(getattr(usage, "total_tokens", 0) or (prompt + completion))

        # DeepSeek reports prompt_cache_hit_tokens & prompt_cache_miss_tokens at top level (often in model_extra)
        extra = getattr(usage, "model_extra", None) or {}
        cache_hit = getattr(usage, "prompt_cache_hit_tokens", None)
        if cache_hit is None:
            cache_hit = extra.get("prompt_cache_hit_tokens")
        if cache_hit is None:
            details = getattr(usage, "prompt_tokens_details", None)
            cache_hit = getattr(details, "cached_tokens", None) if details is not None else None
        cache_hit_int = int(cache_hit or 0)

        cache_miss = getattr(usage, "prompt_cache_miss_tokens", None)
        if cache_miss is None:
            cache_miss = extra.get("prompt_cache_miss_tokens")
        if cache_miss is None:
            cache_miss_int = max(0, prompt - cache_hit_int) if prompt > 0 else 0
        else:
            cache_miss_int = int(cache_miss or 0)

        return LLMUsage(
            prompt_tokens=prompt,
            cache_hit_tokens=cache_hit_int,
            cache_miss_tokens=cache_miss_int,
            completion_tokens=completion,
            total_tokens=total,
        )

    @staticmethod
    def _extract_reasoning(resp: object) -> str | None:
        try:
            msg = resp.choices[0].message  # type: ignore[attr-defined]
        except Exception:
            return None
        reasoning = getattr(msg, "reasoning_content", None)
        if reasoning is None:
            extra = getattr(msg, "model_extra", None) or {}
            reasoning = extra.get("reasoning_content")
        return str(reasoning).strip() if reasoning else None

    def generate_text(self, system: str, user: str) -> tuple[str, LLMUsage]:
        t0 = time.perf_counter()
        try:
            resp = self._client.chat.completions.create(
                model=self.settings.model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                temperature=self.settings.temperature,
                max_tokens=self.settings.max_tokens,
            )
            latency_ms = int((time.perf_counter() - t0) * 1000)
            text = (resp.choices[0].message.content or "").strip()
            usage = self._extract_usage(resp)
            reasoning = self._extract_reasoning(resp)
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
                    reasoning_content=reasoning,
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

    def generate_text_stream(
        self,
        system: str,
        user: str,
        *,
        on_chunk: Callable[[str], None] | None = None,
    ) -> tuple[str, LLMUsage]:
        """Stream text tokens incrementally while still capturing full usage, cache hits, and trace spans."""
        t0 = time.perf_counter()
        chunks: list[str] = []
        reasoning_chunks: list[str] = []
        usage = LLMUsage()
        try:
            stream = self._client.chat.completions.create(
                model=self.settings.model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                temperature=self.settings.temperature,
                max_tokens=self.settings.max_tokens,
                stream=True,
                stream_options={"include_usage": True},
            )
            for event in stream:
                if getattr(event, "usage", None) is not None:
                    usage = self._extract_usage(event)
                choices = getattr(event, "choices", None) or []
                if not choices:
                    continue
                delta = getattr(choices[0], "delta", None)
                if delta is None:
                    continue
                piece = getattr(delta, "content", None)
                if piece:
                    chunks.append(piece)
                    if on_chunk is not None:
                        on_chunk(piece)
                r_piece = getattr(delta, "reasoning_content", None)
                if r_piece is None:
                    extra = getattr(delta, "model_extra", None) or {}
                    r_piece = extra.get("reasoning_content")
                if r_piece:
                    reasoning_chunks.append(str(r_piece))

            latency_ms = int((time.perf_counter() - t0) * 1000)
            full_text = "".join(chunks).strip()
            reasoning = "".join(reasoning_chunks).strip() or None
            if self.trace_store is not None:
                self.trace_store.record_span(
                    provider=self.settings.provider,
                    model=self.settings.model,
                    stage="generate_text_stream",
                    attempt=1,
                    status="ok",
                    latency_ms=latency_ms,
                    usage=usage,
                    system_prompt=system,
                    user_prompt=user,
                    raw_response=full_text,
                    reasoning_content=reasoning,
                )
            return full_text, usage
        except Exception as exc:
            latency_ms = int((time.perf_counter() - t0) * 1000)
            if self.trace_store is not None:
                self.trace_store.record_span(
                    provider=self.settings.provider,
                    model=self.settings.model,
                    stage="generate_text_stream",
                    attempt=1,
                    status="error",
                    latency_ms=latency_ms,
                    usage=usage,
                    system_prompt=system,
                    user_prompt=user,
                    raw_response="".join(chunks),
                    error=str(exc),
                    error_traceback=traceback.format_exc(),
                )
            raise

    def chat_stream_with_tools(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str = "auto",
        on_chunk: Callable[[str], None] | None = None,
        stage: str = "agent_turn",
    ) -> ChatTurnResult:
        """Native streaming chat with OpenAI/DeepSeek function calling and full trace logging."""
        t0 = time.perf_counter()
        chunks: list[str] = []
        reasoning_chunks: list[str] = []
        tc_acc: dict[int, dict[str, str]] = {}
        usage = LLMUsage()

        req_kwargs: dict[str, Any] = {
            "model": self.settings.model,
            "messages": messages,
            "temperature": self.settings.temperature,
            "max_tokens": self.settings.max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            req_kwargs["tools"] = tools
            req_kwargs["tool_choice"] = tool_choice

        sys_dump = "\n\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "system")
        user_dump = json.dumps([m for m in messages if m.get("role") != "system"], ensure_ascii=False)[:16000]

        try:
            stream = self._client.chat.completions.create(**req_kwargs)
            for event in stream:
                if getattr(event, "usage", None) is not None:
                    usage = self._extract_usage(event)
                choices = getattr(event, "choices", None) or []
                if not choices:
                    continue
                delta = getattr(choices[0], "delta", None)
                if delta is None:
                    continue

                piece = getattr(delta, "content", None)
                if piece:
                    chunks.append(piece)
                    if on_chunk is not None:
                        on_chunk(piece)

                r_piece = getattr(delta, "reasoning_content", None)
                if r_piece is None:
                    extra = getattr(delta, "model_extra", None) or {}
                    r_piece = extra.get("reasoning_content")
                if r_piece:
                    reasoning_chunks.append(str(r_piece))

                for tc_delta in getattr(delta, "tool_calls", None) or []:
                    idx = int(getattr(tc_delta, "index", 0) or 0)
                    slot = tc_acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                    if getattr(tc_delta, "id", None):
                        slot["id"] = str(tc_delta.id)
                    fn = getattr(tc_delta, "function", None)
                    if fn is not None:
                        if getattr(fn, "name", None):
                            slot["name"] += str(fn.name)
                        if getattr(fn, "arguments", None):
                            slot["arguments"] += str(fn.arguments)

            latency_ms = int((time.perf_counter() - t0) * 1000)
            full_text = "".join(chunks).strip()
            reasoning = "".join(reasoning_chunks).strip() or None
            tool_calls = [
                ToolCallSpec(
                    id=slot["id"] or f"call_{idx}",
                    name=slot["name"].strip(),
                    arguments=slot["arguments"].strip() or "{}",
                )
                for idx, slot in sorted(tc_acc.items())
                if slot["name"].strip()
            ]

            raw_resp = (
                json.dumps(
                    {
                        "content": full_text,
                        "tool_calls": [
                            {"id": tc.id, "name": tc.name, "arguments": tc.arguments} for tc in tool_calls
                        ],
                    },
                    ensure_ascii=False,
                )
                if tool_calls
                else full_text
            )
            if self.trace_store is not None:
                self.trace_store.record_span(
                    provider=self.settings.provider,
                    model=self.settings.model,
                    stage=stage,
                    attempt=1,
                    status="ok",
                    latency_ms=latency_ms,
                    usage=usage,
                    system_prompt=sys_dump,
                    user_prompt=user_dump,
                    raw_response=raw_resp,
                    reasoning_content=reasoning,
                )
            return ChatTurnResult(content=full_text, tool_calls=tool_calls, usage=usage, reasoning=reasoning)
        except Exception as exc:
            latency_ms = int((time.perf_counter() - t0) * 1000)
            if self.trace_store is not None:
                self.trace_store.record_span(
                    provider=self.settings.provider,
                    model=self.settings.model,
                    stage=stage,
                    attempt=1,
                    status="error",
                    latency_ms=latency_ms,
                    usage=usage,
                    system_prompt=sys_dump,
                    user_prompt=user_dump,
                    raw_response="".join(chunks),
                    error=str(exc),
                    error_traceback=traceback.format_exc(),
                )
            raise

    def generate_json(self, system: str, user: str, schema: type[T]) -> tuple[T, LLMUsage]:
        schema_json = json.dumps(schema.model_json_schema(), ensure_ascii=False, indent=2)
        strict_system = (
            f"{system}\n\n"
            "You MUST respond with a single valid JSON object matching this exact JSON Schema "
            "(no markdown commentary outside the JSON):\n"
            f"```json\n{schema_json}\n```"
        )

        total_usage = LLMUsage()
        last_error: Exception | None = None
        messages: list[dict[str, str]] = [
            {"role": "system", "content": strict_system},
            {"role": "user", "content": user},
        ]

        for attempt_idx in range(2):
            attempt_num = attempt_idx + 1
            t0 = time.perf_counter()
            raw_text = ""
            reasoning: str | None = None
            u = LLMUsage()
            try:
                resp = self._client.chat.completions.create(
                    model=self.settings.model,
                    messages=messages,  # type: ignore[arg-type]
                    temperature=self.settings.temperature,
                    max_tokens=self.settings.max_tokens,
                    response_format={"type": "json_object"},
                )
                latency_ms = int((time.perf_counter() - t0) * 1000)
                u = self._extract_usage(resp)
                total_usage.prompt_tokens += u.prompt_tokens
                total_usage.cache_hit_tokens += u.cache_hit_tokens
                total_usage.cache_miss_tokens += u.cache_miss_tokens
                total_usage.completion_tokens += u.completion_tokens
                total_usage.total_tokens += u.total_tokens

                raw_text = (resp.choices[0].message.content or "").strip()
                finish_reason = getattr(resp.choices[0], "finish_reason", None)
                reasoning = self._extract_reasoning(resp)
                if finish_reason == "length":
                    raise ValueError(
                        f"Model output was truncated at max_tokens={self.settings.max_tokens} before closing JSON."
                    )
                parsed = parse_pydantic_json(raw_text, schema)

                if self.trace_store is not None:
                    self.trace_store.record_span(
                        provider=self.settings.provider,
                        model=self.settings.model,
                        stage="generate_json",
                        attempt=attempt_num,
                        status="ok",
                        latency_ms=latency_ms,
                        usage=u,
                        system_prompt=strict_system,
                        user_prompt=messages[-1]["content"],
                        raw_response=raw_text,
                        reasoning_content=reasoning,
                    )
                return parsed, total_usage
            except Exception as exc:
                latency_ms = int((time.perf_counter() - t0) * 1000)
                last_error = exc
                will_retry = attempt_idx == 0 and bool(raw_text)
                if self.trace_store is not None:
                    self.trace_store.record_span(
                        provider=self.settings.provider,
                        model=self.settings.model,
                        stage="generate_json",
                        attempt=attempt_num,
                        status="retry" if will_retry else "error",
                        latency_ms=latency_ms,
                        usage=u,
                        system_prompt=strict_system,
                        user_prompt=messages[-1]["content"],
                        raw_response=raw_text,
                        reasoning_content=reasoning,
                        error=str(exc),
                        error_traceback=traceback.format_exc(),
                    )
                if will_retry:
                    if "truncated at max_tokens" in str(exc):
                        # Reset to original prompt instead of echoing the truncated giant JSON back
                        messages = [
                            {"role": "system", "content": strict_system},
                            {
                                "role": "user",
                                "content": (
                                    f"{user}\n\n"
                                    "CRITICAL LENGTH CONSTRAINT: Your previous JSON response exceeded "
                                    f"max_tokens={self.settings.max_tokens} and was cut off. "
                                    "Produce a MUCH MORE CONCISE complete JSON response (under 3,500 tokens total): "
                                    "keep each markdown body tight (~400-700 Chinese chars, bullet tables, zero repetition) "
                                    "so the JSON closes cleanly."
                                ),
                            },
                        ]
                    else:
                        messages.append({"role": "assistant", "content": raw_text})
                        messages.append(
                            {
                                "role": "user",
                                "content": (
                                    f"The previous JSON failed validation: {exc}\n"
                                    "Please return ONLY a valid, complete JSON object matching the schema."
                                ),
                            }
                        )
                else:
                    raise

        raise RuntimeError(f"Failed to parse structured JSON after retry: {last_error}")
