"""Sweet-spot Agentic Research QA: KV-Cache static Core Map + 6 orthogonal local tools + bounded streaming loop."""

from __future__ import annotations

import json
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Callable

from llm_wiki.config import WikiConfig
from llm_wiki.llm import create_llm_client
from llm_wiki.llm.base import BaseLLMClient
from llm_wiki.models import LLMUsage, WikiPage
from llm_wiki.query import QueryResult, _estimate_usage_cost_cny, _load_page_by_slug
from llm_wiki.radar import RadarStore
from llm_wiki.retrieval import _local_search_with_link_rrf, extract_relevant_sections
from llm_wiki.store import PageMeta, WikiStore, is_historical_query
from llm_wiki.tracing import trace_scope
from llm_wiki.vault import read_wiki_page, slugify

_LOG_ENTRY_RE = re.compile(r"^##\s+\[(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2})\]\s+([^|\n]+?)\s*\|\s*(.+)$")

AGENT_SYSTEM_PROMPT = """You are a grounded personal research Agent operating over the user's local LLM Wiki workspace (Papers, Articles, Concepts, Syntheses, Project ADRs/Phases, Activity Log, and Daily Radar/Inbox).

You have a **Static Core Map** of non-project wiki pages directly in context, plus **6 fast local read-only tools** (`list_pages`, `search_wiki`, `read_page`, `get_graph_neighbors`, `get_activity_log`, `search_radar`).

### Operating Strategy (Fast, Accurate, Minimal Steps)
1. **Use the Static Core Map first**: If the question is purely about inventory/overview of non-project pages already visible in the map, answer immediately without wasting a tool call.
2. **Batch parallel tool calls**: Whenever you need evidence from multiple sources (e.g., today's ingested pages + activity log + today's Radar highlights, OR reading 2–3 papers to compare them), invoke ALL relevant tools in parallel in ONE turn rather than serially.
3. **Choose the right tool for the question**:
   - Temporal / "today" / "recent" / "what was added" questions: call `get_activity_log` + `list_pages(created_after=...)` + `search_radar(since_date=...)` in parallel! Clearly distinguish: (a) newly ingested formal Wiki pages (`ingest`), (b) maintained/rewritten pages (`concept-rewrite` / `cleanup`), and (c) pending high-score Daily Radar / WeChat / GDocs candidates not yet compiled.
   - Technical / multi-hop / project-history questions: call `search_wiki` (rephrasing bilingual Chinese/English keywords if needed), `get_graph_neighbors` to follow `extends`/`compares`/`applied_in`/`supersedes`, and `read_page` with `section_query` to inspect exact numbers, formulas, or ADRs.
   - Filtered listing / gap analysis (e.g., "which draft papers in ai-infra..."): use `list_pages`.
4. **Grounded Chinese output**:
   - Answer in concise, well-structured Chinese (preserving standard English technical terms).
   - Cite every referenced wiki page using Obsidian wikilinks `[[slug|Title]]` (ONLY use exact slugs verified from the Core Map or tool results).
   - Respect `status`: distinguish `active`/`verified` conclusions from `superseded` historical decisions.
   - Never fabricate papers, scores, dates, or page contents not observed in the Core Map or tool results."""

AGENT_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_pages",
            "description": "Structured metadata query over SQLite pages table. Ideal for filtering by date (created_after/updated_after), domain, page_type, or status, and for vault inventory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "domain": {"type": "string", "description": "Optional domain id: ai-infra | agentic-rl | agent-memory | general | all"},
                    "page_type": {"type": "string", "description": "Optional type: paper | source | concept | synthesis | project | all"},
                    "status": {"type": "string", "description": "Optional status: draft | active | verified | superseded | all"},
                    "created_after": {"type": "string", "description": "Filter pages created on or after YYYY-MM-DD"},
                    "updated_after": {"type": "string", "description": "Filter pages updated on or after YYYY-MM-DD"},
                    "sort_by": {"type": "string", "enum": ["updated", "created", "title"], "default": "updated"},
                    "limit": {"type": "integer", "default": 20},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_wiki",
            "description": "Full-text BM25 + 1-hop wikilink graph RRF search across ALL wiki pages (including all project phases, ADRs, experiments, papers, and concepts). Supports bilingual queries.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Concise search keywords (Chinese or English terms, method names, metrics)"},
                    "domain": {"type": "string", "description": "Optional domain id filter"},
                    "page_type": {"type": "string", "description": "Optional page_type filter"},
                    "limit": {"type": "integer", "default": 8},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_page",
            "description": "Read a specific wiki page's full body (or most relevant sections via section_query) plus frontmatter metadata and relations.",
            "parameters": {
                "type": "object",
                "properties": {
                    "slug": {"type": "string", "description": "Exact page slug (without .md)"},
                    "section_query": {"type": "string", "description": "Optional focus keywords to extract only the most relevant ## sections"},
                },
                "required": ["slug"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_graph_neighbors",
            "description": "Traverse the SQLite knowledge graph for a page: returns typed outgoing/incoming relations (extends, compares, applied_in, supersedes) and wikilink backlinks/outlinks.",
            "parameters": {
                "type": "object",
                "properties": {
                    "slug": {"type": "string", "description": "Exact page slug (without .md)"},
                },
                "required": ["slug"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_activity_log",
            "description": "Read structured entries from wiki/log.md (ingest, concept-rewrite, concept-cleanup, project-compile, query-save) filtered by date or operation type.",
            "parameters": {
                "type": "object",
                "properties": {
                    "since_date": {"type": "string", "description": "Filter log entries on or after YYYY-MM-DD"},
                    "op": {"type": "string", "description": "Optional op filter: ingest | concept-rewrite | concept-cleanup | project-compile | query-save"},
                    "limit": {"type": "integer", "default": 25},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_radar",
            "description": "Query the Daily Radar & Inbox candidate queue (including WeChat ClawBot forwards, Google Docs inbox, and automated tech/paper radar) by date, score, category, origin, status, or keyword.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Optional keyword filter across title/summary/tags"},
                    "status": {"type": "string", "description": "pending | ingested | dismissed | all (default: all)"},
                    "category": {"type": "string", "description": "Optional category: ai_infra | agentic_rl | paper | tech_blog | industry_news | inbox | all"},
                    "origin": {"type": "string", "description": "Optional origin: radar | chat | gdocs | inbox | all"},
                    "since_date": {"type": "string", "description": "Filter items on or after YYYY-MM-DD"},
                    "min_score": {"type": "number", "description": "Minimum relevance score (e.g. 8.0 for featured highlights)"},
                    "limit": {"type": "integer", "default": 15},
                },
            },
        },
    },
]


@dataclass
class AgentStepRecord:
    tool: str
    args: dict[str, Any]
    label: str
    summary: str
    elapsed_ms: int = 0
    slugs: list[str] = field(default_factory=list)


def _parse_activity_log(
    vault: Path,
    *,
    since_date: str | None = None,
    op: str | None = None,
    limit: int = 25,
) -> list[dict[str, str]]:
    log_path = vault / "wiki" / "log.md"
    if not log_path.is_file():
        return []
    entries: list[dict[str, str]] = []
    cur: dict[str, Any] | None = None
    for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = _LOG_ENTRY_RE.match(line.strip())
        if m:
            if cur is not None:
                entries.append(
                    {
                        "date": cur["date"],
                        "time": cur["time"],
                        "op": cur["op"],
                        "title": cur["title"],
                        "details": "\n".join(cur["details"]).strip()[:360],
                    }
                )
            cur = {
                "date": m.group(1),
                "time": m.group(2),
                "op": m.group(3).strip(),
                "title": m.group(4).strip(),
                "details": [],
            }
        elif cur is not None and line.strip():
            cur["details"].append(line.strip())
    if cur is not None:
        entries.append(
            {
                "date": cur["date"],
                "time": cur["time"],
                "op": cur["op"],
                "title": cur["title"],
                "details": "\n".join(cur["details"]).strip()[:360],
            }
        )

    # Newest first
    entries.reverse()
    out: list[dict[str, str]] = []
    since_clean = (since_date or "").strip()[:10]
    op_clean = (op or "").strip().lower()
    for e in entries:
        if since_clean and e["date"] < since_clean:
            continue
        if op_clean and op_clean != "all" and op_clean not in e["op"].lower():
            continue
        out.append(e)
        if len(out) >= max(1, min(limit, 60)):
            break
    return out


def _build_static_core_map(all_metas: list[PageMeta], config: WikiConfig, *, max_chars: int = 12000) -> str:
    """Build a deterministic, KV-Cache-stable Core Map of non-project pages + vault counts."""
    type_counts = Counter(m.page_type for m in all_metas)
    dom_counts = Counter(m.domain or "general" for m in all_metas)
    dom_registry = ", ".join(f"`{d.id}` ({d.label})" for d in config.vault.domains)

    lines = [
        f"## Workspace Snapshot (Today: {date.today().isoformat()})",
        f"- Total Wiki Pages: {len(all_metas)} | By Type: "
        + ", ".join(f"{k}={v}" for k, v in sorted(type_counts.items())),
        f"- Domains: {dom_registry}",
        "- By Domain: " + ", ".join(f"{k}={v}" for k, v in sorted(dom_counts.items())),
        "",
        "## Core Non-Project Wiki Map (use exact `[[slug]]` with `read_page` / `get_graph_neighbors`; project pages live in tools)",
    ]

    core = [m for m in all_metas if m.page_type != "project"]
    core.sort(key=lambda m: (m.page_type, m.domain, m.slug))
    used = sum(len(x) + 1 for x in lines)
    omitted = 0
    for m in core:
        summ = (m.summary or "").strip().replace("\n", " ")
        if len(summ) > 66:
            summ = summ[:66] + "…"
        line = f"- [[{m.slug}]] ({m.page_type} | {m.domain} | {m.status} | c:{m.created or m.updated} u:{m.updated}): {m.title}"
        if summ:
            line += f" — {summ}"
        if used + len(line) + 1 > max_chars:
            omitted += 1
            continue
        lines.append(line)
        used += len(line) + 1
    if omitted:
        lines.append(f"... ({omitted} more non-project pages queryable via `list_pages` / `search_wiki`)")

    proj_overviews = [m for m in all_metas if m.page_type == "project" and m.project_role in {"overview", "timeline"}]
    if proj_overviews:
        lines.append("")
        lines.append("## Project Entry Points (use `search_wiki` / `list_pages(page_type='project')` for phases, ADRs & experiments)")
        for m in sorted(proj_overviews, key=lambda x: x.slug):
            lines.append(f"- [[{m.slug}]] ({m.project_role} | {m.domain} | u:{m.updated}): {m.title}")

    return "\n".join(lines)


def _format_step_label(tool_name: str, args: dict[str, Any]) -> str:
    if tool_name == "get_activity_log":
        bits = [args.get("since_date"), args.get("op")]
        suffix = " · ".join(str(b) for b in bits if b)
        return f"查操作日志 ({suffix})" if suffix else "查最近操作日志"
    if tool_name == "list_pages":
        bits = []
        if args.get("created_after"):
            bits.append(f"新建≥{args['created_after']}")
        if args.get("updated_after"):
            bits.append(f"更新≥{args['updated_after']}")
        if args.get("domain"):
            bits.append(str(args["domain"]))
        if args.get("page_type"):
            bits.append(str(args["page_type"]))
        if args.get("status"):
            bits.append(str(args["status"]))
        return f"筛选页面 ({' · '.join(bits)})" if bits else "列出页面清单"
    if tool_name == "search_wiki":
        return f"检索 Wiki「{str(args.get('query', ''))[:28]}」"
    if tool_name == "read_page":
        sec = f" · {str(args['section_query'])[:16]}" if args.get("section_query") else ""
        return f"精读 `{str(args.get('slug', ''))[:32]}`{sec}"
    if tool_name == "get_graph_neighbors":
        return f"查图谱关系 `{str(args.get('slug', ''))[:32]}`"
    if tool_name == "search_radar":
        bits = []
        if args.get("since_date"):
            bits.append(f"≥{args['since_date']}")
        if args.get("min_score"):
            bits.append(f"≥{args['min_score']}分")
        if args.get("origin") and args.get("origin") != "all":
            bits.append(str(args["origin"]))
        if args.get("query"):
            bits.append(f"「{str(args['query'])[:16]}」")
        return f"查 Radar 候选 ({' · '.join(bits)})" if bits else "查 Radar 候选池"
    return tool_name


def answer_query_agentic(
    vault_path: Path,
    config: WikiConfig,
    question: str,
    *,
    domain: str | None = None,
    focus_slug: str | None = None,
    history: list[dict[str, str]] | None = None,
    max_steps: int = 4,
    max_tool_chars: int = 18000,
    on_chunk: Callable[[str], None] | None = None,
    on_step: Callable[[dict[str, Any]], None] | None = None,
    on_retrieved: Callable[[list[WikiPage], str, str], None] | None = None,
    llm_client: BaseLLMClient | None = None,
) -> QueryResult:
    """Run the sweet-spot bounded Agentic Tool-Use loop over the user's entire Wiki workspace."""
    vault = vault_path.expanduser().resolve()
    store = WikiStore(vault)
    store.ensure_fresh()
    all_metas = store.list_page_metas()
    meta_by_slug = {m.slug: m for m in all_metas}
    lower_slug_map = {m.slug.lower(): m.slug for m in all_metas}

    client = llm_client or create_llm_client(
        config.llm, vault_path=vault, trace_settings=config.trace
    )

    static_core_map = _build_static_core_map(all_metas, config)
    clean_domain = (domain or "").strip().lower()
    if clean_domain == "all":
        clean_domain = ""

    # Track pages actually read or strongly surfaced during the Agent session
    read_slugs: list[str] = []
    touched_slugs: list[str] = []

    def _track_slug(slug: str, *, is_read: bool = False) -> None:
        if slug not in meta_by_slug:
            return
        if is_read and slug not in read_slugs:
            read_slugs.append(slug)
        if slug not in touched_slugs:
            touched_slugs.append(slug)

    def _resolve_meta_slug(raw_slug: str) -> str | None:
        clean = str(raw_slug or "").strip().strip("[]").split("|", 1)[0].split("/")[-1]
        if clean.endswith(".md"):
            clean = clean[:-3]
        return lower_slug_map.get(clean.lower()) or lower_slug_map.get(slugify(clean).lower())

    def _execute_tool(name: str, raw_args: str) -> tuple[str, AgentStepRecord]:
        t0 = time.perf_counter()
        try:
            args = json.loads(raw_args) if raw_args.strip() else {}
            if not isinstance(args, dict):
                args = {}
        except Exception:
            args = {}

        label = _format_step_label(name, args)
        hit_slugs: list[str] = []
        summary = ""
        payload: Any = {}

        try:
            if name == "list_pages":
                eff_dom = str(args.get("domain") or "").strip() or (clean_domain or None)
                rows = store.list_pages_filtered(
                    domain=eff_dom,
                    page_type=args.get("page_type"),
                    status=args.get("status"),
                    created_after=args.get("created_after"),
                    updated_after=args.get("updated_after"),
                    sort_by=str(args.get("sort_by") or "updated"),
                    limit=int(args.get("limit") or 20),
                )
                hit_slugs = [r.slug for r in rows]
                for sl in hit_slugs[:8]:
                    _track_slug(sl)
                payload = {
                    "count": len(rows),
                    "pages": [
                        {
                            "slug": r.slug,
                            "type": r.page_type,
                            "domain": r.domain,
                            "status": r.status,
                            "created": r.created,
                            "updated": r.updated,
                            "title": r.title,
                            "summary": r.summary[:160],
                        }
                        for r in rows
                    ],
                }
                summary = f"命中 {len(rows)} 篇"

            elif name == "search_wiki":
                q = str(args.get("query") or "").strip()
                eff_dom = str(args.get("domain") or "").strip().lower() or clean_domain
                eff_type = str(args.get("page_type") or "").strip().lower()
                lim = max(1, min(int(args.get("limit") or 8), 16))
                ranked_slugs = _local_search_with_link_rrf(
                    vault,
                    config,
                    store,
                    [q],
                    limit=lim + 6,
                    meta_by_slug=meta_by_slug,
                    historical=is_historical_query(q) or is_historical_query(question),
                )
                matched_rows: list[dict[str, Any]] = []
                for sl in ranked_slugs:
                    m = meta_by_slug.get(sl)
                    if not m:
                        continue
                    if eff_dom and eff_dom != "all" and (m.domain or "general").lower() != eff_dom:
                        continue
                    if eff_type and eff_type != "all" and m.page_type.lower() != eff_type:
                        continue
                    hit_slugs.append(sl)
                    _track_slug(sl)
                    matched_rows.append(
                        {
                            "slug": m.slug,
                            "type": m.page_type,
                            "domain": m.domain,
                            "status": m.status,
                            "created": m.created,
                            "updated": m.updated,
                            "title": m.title,
                            "summary": m.summary[:180],
                        }
                    )
                    if len(matched_rows) >= lim:
                        break
                payload = {"query": q, "count": len(matched_rows), "results": matched_rows}
                summary = f"命中 {len(matched_rows)} 篇"

            elif name == "read_page":
                resolved = _resolve_meta_slug(str(args.get("slug") or ""))
                if not resolved:
                    payload = {"error": f"Page slug not found: {args.get('slug')}"}
                    summary = "未找到该页"
                else:
                    page = read_wiki_page(vault, vault / meta_by_slug[resolved].rel_path)
                    _track_slug(resolved, is_read=True)
                    hit_slugs = [resolved]
                    sec_q = str(args.get("section_query") or "").strip()
                    if sec_q:
                        excerpt = extract_relevant_sections(page.body, [sec_q], 4600)
                    else:
                        excerpt = page.body[:5000] + ("\n... [truncated; pass section_query for specific headings]" if len(page.body) > 5000 else "")
                    payload = {
                        "slug": page.slug,
                        "title": page.frontmatter.title,
                        "type": page.frontmatter.type,
                        "domain": page.frontmatter.domain,
                        "status": page.frontmatter.status,
                        "created": page.frontmatter.created,
                        "updated": page.frontmatter.updated,
                        "sources": page.frontmatter.sources,
                        "tags": page.frontmatter.tags,
                        "relations": [r.model_dump(mode="json") for r in page.frontmatter.relations],
                        "body": excerpt,
                    }
                    summary = f"已读 {len(excerpt):,} 字"

            elif name == "get_graph_neighbors":
                resolved = _resolve_meta_slug(str(args.get("slug") or ""))
                if not resolved:
                    payload = {"error": f"Page slug not found: {args.get('slug')}"}
                    summary = "未找到该页"
                else:
                    typed = store.get_typed_links(resolved)
                    outlinks = store.get_outlinks(resolved)
                    backlinks = store.get_backlinks(resolved)

                    def _brief(sl: str) -> dict[str, str]:
                        m = meta_by_slug.get(sl)
                        return {
                            "slug": sl,
                            "title": m.title if m else sl,
                            "type": m.page_type if m else "",
                            "domain": m.domain if m else "",
                            "status": m.status if m else "",
                        }

                    for sl in (outlinks[:4] + backlinks[:4]):
                        _track_slug(sl)
                    hit_slugs = [resolved]
                    payload = {
                        "slug": resolved,
                        "typed_outgoing": [{**r, **_brief(r["slug"])} for r in typed["outgoing"]],
                        "typed_incoming": [{**r, **_brief(r["slug"])} for r in typed["incoming"]],
                        "outlinks": [_brief(s) for s in outlinks[:15]],
                        "backlinks": [_brief(s) for s in backlinks[:15]],
                    }
                    total_n = len(typed["outgoing"]) + len(typed["incoming"]) + len(backlinks)
                    summary = f"关联 {total_n} 条边"

            elif name == "get_activity_log":
                entries = _parse_activity_log(
                    vault,
                    since_date=args.get("since_date"),
                    op=args.get("op"),
                    limit=int(args.get("limit") or 25),
                )
                # Track slugs referenced in log details
                for e in entries:
                    for raw_wl in re.findall(r"\[\[([^\[\]|]+)", e.get("details", "")):
                        rs = _resolve_meta_slug(raw_wl)
                        if rs:
                            _track_slug(rs)
                            if rs not in hit_slugs:
                                hit_slugs.append(rs)
                op_counts = Counter(e["op"] for e in entries)
                payload = {"count": len(entries), "op_counts": dict(op_counts), "entries": entries}
                summary = f"命中 {len(entries)} 条日志"

            elif name == "search_radar":
                rstore = RadarStore(vault)
                st_filter = str(args.get("status") or "all").strip().lower()
                cat_filter = str(args.get("category") or "all").strip().lower()
                orig_filter = str(args.get("origin") or "all").strip().lower()
                since_d = str(args.get("since_date") or "").strip()[:10]
                min_sc = float(args.get("min_score") or 0.0)
                kw = str(args.get("query") or "").strip().lower()
                lim = max(1, min(int(args.get("limit") or 15), 30))

                all_radar = rstore.list_items(days=21, status="all")
                matched_radar = []
                for it in all_radar:
                    if st_filter != "all" and it.status.lower() != st_filter:
                        continue
                    if cat_filter != "all" and it.category.lower() != cat_filter:
                        continue
                    if orig_filter != "all" and it.origin.lower() != orig_filter:
                        continue
                    if since_d and (it.date or "") < since_d:
                        continue
                    if min_sc > 0 and float(it.score or 0.0) < min_sc:
                        continue
                    if kw:
                        hay = f"{it.title} {it.summary_zh} {it.why_it_matters} {' '.join(it.tags)} {it.source_name}".lower()
                        if kw not in hay:
                            continue
                    matched_radar.append(it)

                status_counts = Counter(x.status for x in matched_radar)
                payload = {
                    "total_matched": len(matched_radar),
                    "status_counts": dict(status_counts),
                    "items": [
                        {
                            "id": x.id,
                            "date": x.date,
                            "score": x.score,
                            "category": x.category,
                            "origin": x.origin,
                            "status": x.status,
                            "industry_signal": x.industry_signal,
                            "title": x.title,
                            "summary_zh": x.summary_zh[:180],
                            "why_it_matters": x.why_it_matters[:120],
                            "ingested_slug": x.ingested_slug,
                        }
                        for x in matched_radar[:lim]
                    ],
                }
                summary = f"命中 {len(matched_radar)} 条候选"

            else:
                payload = {"error": f"Unknown tool: {name}"}
                summary = "未知工具"
        except Exception as exc:
            payload = {"error": str(exc)}
            summary = f"执行出错: {str(exc)[:40]}"

        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        raw_out = json.dumps(payload, ensure_ascii=False)
        if len(raw_out) > 5500:
            raw_out = raw_out[:5450] + '... "truncated": true}'
        rec = AgentStepRecord(
            tool=name,
            args=args,
            label=label,
            summary=summary,
            elapsed_ms=elapsed_ms,
            slugs=hit_slugs[:8],
        )
        return raw_out, rec

    # Assemble KV-Cache-friendly messages array:
    #   [0] Static System Prompt + Static Core Map (byte-stable across turns & questions!)
    #   [1..k] Optional recent conversation history
    #   [k+1] Current user question (+ optional domain/focused-page context)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": f"{AGENT_SYSTEM_PROMPT}\n\n{static_core_map}"},
    ]

    if history:
        for turn in history[-6:]:
            role = "user" if turn.get("role") == "user" else "assistant"
            content = str(turn.get("content") or "").strip()[:800]
            if content:
                messages.append({"role": role, "content": content})

    user_parts: list[str] = []
    if clean_domain:
        user_parts.append(f"[Scope Hint: prioritize domain `{clean_domain}`]")
    if focus_slug and focus_slug.strip():
        focused = _load_page_by_slug(vault, focus_slug.strip())
        if focused is not None:
            _track_slug(focused.slug, is_read=True)
            user_parts.append(
                f"[Pinned Open Page: [[{focused.slug}|{focused.frontmatter.title}]] "
                f"({focused.frontmatter.type} | {focused.frontmatter.domain} | {focused.frontmatter.status})]\n"
                f"{focused.body[:3600]}"
            )
    user_parts.append(question)
    messages.append({"role": "user", "content": "\n\n".join(user_parts)})

    total_usage = LLMUsage()
    tool_chars_used = 0
    final_answer = ""
    steps_taken = 0

    with trace_scope(op="query", stage="agentic_qa", target=question[:120]) as tctx:
        trace_id = tctx.trace_id

        for step_idx in range(max_steps + 1):
            force_final = step_idx >= max_steps or tool_chars_used >= max_tool_chars
            res = client.chat_stream_with_tools(
                messages,
                tools=None if force_final else AGENT_TOOLS,
                tool_choice="none" if force_final else "auto",
                on_chunk=on_chunk,
                stage=f"agent_step_{step_idx + 1}",
            )
            total_usage.prompt_tokens += res.usage.prompt_tokens
            total_usage.cache_hit_tokens += res.usage.cache_hit_tokens
            total_usage.cache_miss_tokens += res.usage.cache_miss_tokens
            total_usage.completion_tokens += res.usage.completion_tokens
            total_usage.total_tokens += res.usage.total_tokens

            if not res.tool_calls or force_final:
                final_answer = res.content
                break

            steps_taken += 1
            messages.append(
                {
                    "role": "assistant",
                    "content": res.content or "",
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {"name": tc.name, "arguments": tc.arguments},
                        }
                        for tc in res.tool_calls
                    ],
                }
            )

            for tc in res.tool_calls:
                tool_out, rec = _execute_tool(tc.name, tc.arguments)
                tool_chars_used += len(tool_out)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": tool_out,
                    }
                )
                if on_step is not None:
                    on_step(
                        {
                            "step": steps_taken,
                            "tool": rec.tool,
                            "label": rec.label,
                            "summary": rec.summary,
                            "elapsed_ms": rec.elapsed_ms,
                            "slugs": rec.slugs,
                        }
                    )

    # Collect pages actually cited in the answer + read/touched pages for clickable reference chips
    cited_slugs: list[str] = []
    for raw_wl in re.findall(r"\[\[([^\[\]|]+)", final_answer or ""):
        rs = _resolve_meta_slug(raw_wl)
        if rs and rs not in cited_slugs:
            cited_slugs.append(rs)

    ordered_ref_slugs: list[str] = []
    for sl in read_slugs + cited_slugs + touched_slugs:
        if sl in meta_by_slug and sl not in ordered_ref_slugs:
            ordered_ref_slugs.append(sl)
        if len(ordered_ref_slugs) >= 8:
            break

    ref_pages: list[WikiPage] = []
    for sl in ordered_ref_slugs:
        fp = vault / meta_by_slug[sl].rel_path
        if fp.is_file():
            ref_pages.append(read_wiki_page(vault, fp))

    if on_retrieved is not None:
        on_retrieved(ref_pages, f"agent ({steps_taken} steps)" if steps_taken else "agent (direct map)", "agentic")

    est_cost = _estimate_usage_cost_cny(total_usage, config)
    return QueryResult(
        question=question,
        answer=final_answer,
        pages_used=ref_pages,
        route_mode=f"agent ({steps_taken} steps)" if steps_taken else "agent (direct map)",
        intent="agentic",
        usage=total_usage,
        est_cost_cny=est_cost,
        trace_id=trace_id,
    )
