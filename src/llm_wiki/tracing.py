"""Lightweight local LLM tracing (daily JSONL metadata + gzipped payload blobs)."""

from __future__ import annotations

import contextlib
import contextvars
import gzip
import json
import sys
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from llm_wiki.config import TraceSettings
from llm_wiki.models import LLMUsage, TraceSpan


@dataclass
class TraceContext:
    trace_id: str
    op: str = "unknown"
    stage: str = ""
    target: str = ""


_CURRENT_TRACE: contextvars.ContextVar[TraceContext | None] = contextvars.ContextVar(
    "llm_wiki_trace_context", default=None
)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def get_trace_context() -> TraceContext:
    ctx = _CURRENT_TRACE.get()
    if ctx is not None:
        return ctx
    return TraceContext(trace_id=new_id("tr"))


@contextlib.contextmanager
def trace_scope(
    *,
    op: str,
    stage: str = "",
    target: str = "",
    trace_id: str | None = None,
) -> Iterator[TraceContext]:
    """Attach operation metadata to all downstream LLM calls inside this block."""
    parent = _CURRENT_TRACE.get()
    ctx = TraceContext(
        trace_id=trace_id or (parent.trace_id if parent else new_id("tr")),
        op=op or (parent.op if parent else "unknown"),
        stage=stage or (parent.stage if parent else ""),
        target=target or (parent.target if parent else ""),
    )
    token = _CURRENT_TRACE.set(ctx)
    try:
        yield ctx
    finally:
        _CURRENT_TRACE.reset(token)


def estimate_cost_cny(usage: LLMUsage, settings: TraceSettings) -> float:
    """Estimate CNY cost accounting for DeepSeek KV-Cache hit/miss pricing."""
    if usage.cache_hit_tokens > 0 or usage.cache_miss_tokens > 0:
        hit = usage.cache_hit_tokens
        miss = usage.cache_miss_tokens
    else:
        hit = 0
        miss = usage.prompt_tokens

    cost = (
        (hit * settings.price_cache_hit_per_1m_cny)
        + (miss * settings.price_cache_miss_per_1m_cny)
        + (usage.completion_tokens * settings.price_output_per_1m_cny)
    ) / 1_000_000.0
    return round(cost, 6)


def _truncate_text(text: str | None, max_chars: int) -> str | None:
    if text is None:
        return None
    if len(text) <= max_chars:
        return text
    head = int(max_chars * 0.75)
    tail = max_chars - head
    omitted = len(text) - max_chars
    return f"{text[:head]}\n\n... [{omitted:,} chars truncated] ...\n\n{text[-tail:]}"


@dataclass
class TraceStats:
    total_calls: int = 0
    ok_calls: int = 0
    retry_calls: int = 0
    error_calls: int = 0
    total_prompt_tokens: int = 0
    total_cache_hit_tokens: int = 0
    total_cache_miss_tokens: int = 0
    total_completion_tokens: int = 0
    total_tokens: int = 0
    avg_cache_hit_rate: float = 0.0
    avg_latency_ms: int = 0
    p95_latency_ms: int = 0
    total_cost_cny: float = 0.0
    by_op: dict[str, dict[str, Any]] = field(default_factory=dict)
    by_model: dict[str, dict[str, Any]] = field(default_factory=dict)


class TraceStore:
    """Manages `.wiki/traces/YYYY-MM-DD.jsonl` and compressed payload blobs."""

    def __init__(self, vault_path: Path, settings: TraceSettings | None = None) -> None:
        self.vault_path = vault_path.resolve()
        self.settings = settings or TraceSettings()
        self.traces_dir = self.vault_path / ".wiki" / "traces"
        self.blobs_dir = self.traces_dir / "blobs"

    def record_span(
        self,
        *,
        provider: str,
        model: str,
        stage: str,
        attempt: int,
        status: Literal["ok", "retry", "error"],
        latency_ms: int,
        usage: LLMUsage,
        system_prompt: str = "",
        user_prompt: str = "",
        raw_response: str = "",
        reasoning_content: str | None = None,
        error: str | None = None,
        error_traceback: str | None = None,
        output_pages: list[str] | None = None,
    ) -> TraceSpan | None:
        """Persist one LLM call span safely (never raises to break main workflow)."""
        if not self.settings.enabled:
            return None
        try:
            ctx = get_trace_context()
            now = datetime.now().astimezone()
            span_id = new_id("sp")

            prompt_total = usage.prompt_tokens or (usage.cache_hit_tokens + usage.cache_miss_tokens)
            cache_rate = round(usage.cache_hit_tokens / prompt_total, 4) if prompt_total > 0 else 0.0
            cost = estimate_cost_cny(usage, self.settings)

            blob_rel: str | None = None
            if self.settings.save_payload != "none":
                self.blobs_dir.mkdir(parents=True, exist_ok=True)
                if self.settings.save_payload == "truncated":
                    lim = self.settings.max_truncated_chars
                    payload = {
                        "span_id": span_id,
                        "trace_id": ctx.trace_id,
                        "system_prompt": _truncate_text(system_prompt, lim),
                        "user_prompt": _truncate_text(user_prompt, lim),
                        "raw_response": _truncate_text(raw_response, lim),
                        "reasoning_content": _truncate_text(reasoning_content, lim),
                        "error_traceback": _truncate_text(error_traceback, lim),
                    }
                else:
                    payload = {
                        "span_id": span_id,
                        "trace_id": ctx.trace_id,
                        "system_prompt": system_prompt,
                        "user_prompt": user_prompt,
                        "raw_response": raw_response,
                        "reasoning_content": reasoning_content,
                        "error_traceback": error_traceback,
                    }
                blob_file = self.blobs_dir / f"{span_id}.json.gz"
                with gzip.open(blob_file, "wt", encoding="utf-8") as gz:
                    json.dump(payload, gz, ensure_ascii=False)
                blob_rel = f".wiki/traces/blobs/{span_id}.json.gz"

            span = TraceSpan(
                trace_id=ctx.trace_id,
                span_id=span_id,
                timestamp=now.isoformat(timespec="seconds"),
                op=ctx.op,
                stage=ctx.stage or stage,
                target=ctx.target,
                provider=provider,
                model=model,
                attempt=attempt,
                status=status,
                latency_ms=max(0, int(latency_ms)),
                prompt_tokens=usage.prompt_tokens,
                cache_hit_tokens=usage.cache_hit_tokens,
                cache_miss_tokens=usage.cache_miss_tokens,
                completion_tokens=usage.completion_tokens,
                total_tokens=usage.total_tokens,
                cache_hit_rate=cache_rate,
                est_cost_cny=cost,
                has_reasoning=bool(reasoning_content and reasoning_content.strip()),
                output_pages=list(output_pages or []),
                error=error,
                blob_rel_path=blob_rel,
            )

            self.traces_dir.mkdir(parents=True, exist_ok=True)
            day_file = self.traces_dir / f"{now.strftime('%Y-%m-%d')}.jsonl"
            with day_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(span.model_dump(mode="json"), ensure_ascii=False) + "\n")
            return span
        except Exception as exc:
            print(f"[llm-wiki trace warning] failed to record span: {exc}", file=sys.stderr)
            return None

    def attach_output_pages(self, trace_id: str, output_pages: list[str]) -> None:
        """Back-fill generated wiki page paths onto spans matching `trace_id`."""
        if not output_pages or not self.traces_dir.is_dir():
            return
        try:
            jsonl_files = sorted(self.traces_dir.glob("*.jsonl"), reverse=True)[:3]
            for jf in jsonl_files:
                lines = jf.read_text(encoding="utf-8", errors="replace").splitlines()
                changed = False
                new_lines: list[str] = []
                for line in lines:
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        new_lines.append(line)
                        continue
                    if obj.get("trace_id") == trace_id and obj.get("status") == "ok":
                        existing = list(obj.get("output_pages") or [])
                        merged = list(dict.fromkeys(existing + output_pages))
                        obj["output_pages"] = merged
                        changed = True
                        new_lines.append(json.dumps(obj, ensure_ascii=False))
                    else:
                        new_lines.append(line)
                if changed:
                    jf.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
        except Exception as exc:
            print(f"[llm-wiki trace warning] failed to attach output pages: {exc}", file=sys.stderr)

    def list_spans(
        self,
        *,
        limit: int = 50,
        op: str | None = None,
        status: str | None = None,
        days: int | None = None,
        search: str | None = None,
    ) -> list[TraceSpan]:
        """Load trace spans in reverse chronological order."""
        if not self.traces_dir.is_dir():
            return []

        cutoff_date: str | None = None
        if days is not None and days > 0:
            cutoff_date = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")

        spans: list[TraceSpan] = []
        kw = search.strip().lower() if search else None

        for jf in sorted(self.traces_dir.glob("*.jsonl"), reverse=True):
            if cutoff_date and jf.stem < cutoff_date:
                continue
            lines = jf.read_text(encoding="utf-8", errors="replace").splitlines()
            for line in reversed(lines):
                if not line.strip():
                    continue
                try:
                    span = TraceSpan.model_validate_json(line)
                except Exception:
                    continue
                if op and span.op != op:
                    continue
                if status and span.status != status:
                    continue
                if kw:
                    hay = " ".join(
                        [span.span_id, span.trace_id, span.op, span.target, span.model, " ".join(span.output_pages)]
                    ).lower()
                    if kw not in hay:
                        continue
                spans.append(span)
                if len(spans) >= limit:
                    return spans
        return spans

    def find_span(self, id_prefix: str) -> TraceSpan | None:
        prefix = id_prefix.strip().lower()
        if not prefix:
            return None
        for span in self.list_spans(limit=2000):
            if span.span_id.lower().startswith(prefix) or span.trace_id.lower().startswith(prefix):
                return span
        return None

    def load_blob(self, span: TraceSpan) -> dict[str, Any] | None:
        if not span.blob_rel_path:
            return None
        blob_path = self.vault_path / span.blob_rel_path
        if not blob_path.is_file():
            return None
        try:
            with gzip.open(blob_path, "rt", encoding="utf-8") as gz:
                data = json.load(gz)
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def compute_stats(self, days: int = 30) -> TraceStats:
        spans = self.list_spans(limit=10000, days=days)
        stats = TraceStats()
        if not spans:
            return stats

        latencies: list[int] = []
        for sp in spans:
            stats.total_calls += 1
            if sp.status == "ok":
                stats.ok_calls += 1
            elif sp.status == "retry":
                stats.retry_calls += 1
            else:
                stats.error_calls += 1

            stats.total_prompt_tokens += sp.prompt_tokens
            stats.total_cache_hit_tokens += sp.cache_hit_tokens
            stats.total_cache_miss_tokens += sp.cache_miss_tokens
            stats.total_completion_tokens += sp.completion_tokens
            stats.total_tokens += sp.total_tokens
            stats.total_cost_cny += sp.est_cost_cny
            latencies.append(sp.latency_ms)

            for bucket_map, key in ((stats.by_op, sp.op), (stats.by_model, sp.model)):
                b = bucket_map.setdefault(
                    key,
                    {"calls": 0, "tokens": 0, "cache_hit": 0, "prompt": 0, "cost_cny": 0.0, "errors": 0},
                )
                b["calls"] += 1
                b["tokens"] += sp.total_tokens
                b["cache_hit"] += sp.cache_hit_tokens
                b["prompt"] += sp.prompt_tokens
                b["cost_cny"] = round(b["cost_cny"] + sp.est_cost_cny, 6)
                if sp.status == "error":
                    b["errors"] += 1

        if stats.total_prompt_tokens > 0:
            stats.avg_cache_hit_rate = round(stats.total_cache_hit_tokens / stats.total_prompt_tokens, 4)

        latencies.sort()
        stats.avg_latency_ms = int(sum(latencies) / len(latencies))
        p95_idx = min(len(latencies) - 1, int(len(latencies) * 0.95))
        stats.p95_latency_ms = latencies[p95_idx]
        stats.total_cost_cny = round(stats.total_cost_cny, 6)
        return stats

    def prune_blobs(self, keep_days: int = 30) -> tuple[int, int]:
        """Delete gzipped payload blobs older than `keep_days`, preserving JSONL metrics."""
        if not self.blobs_dir.is_dir():
            return 0, 0
        cutoff_ts = (datetime.now() - timedelta(days=max(0, keep_days))).timestamp()
        deleted = 0
        freed_bytes = 0
        for blob in self.blobs_dir.glob("*.json.gz"):
            try:
                st = blob.stat()
                if st.st_mtime < cutoff_ts:
                    freed_bytes += st.st_size
                    blob.unlink()
                    deleted += 1
            except OSError:
                continue
        return deleted, freed_bytes
