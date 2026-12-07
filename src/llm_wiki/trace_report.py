"""Single-file offline HTML Trace Replay Dashboard generator (zero external dependencies)."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from llm_wiki.tracing import TraceStore

_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>llm-wiki Trace Dashboard</title>
<style>
  :root {
    --bg: #0f172a;
    --panel: #1e293b;
    --panel-alt: #162033;
    --border: #334155;
    --text: #e2e8f0;
    --muted: #94a3b8;
    --accent: #38bdf8;
    --green: #34d399;
    --amber: #fbbf24;
    --red: #f87171;
    --purple: #c084fc;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    background: var(--bg);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
    font-size: 14px;
    line-height: 1.5;
  }
  header {
    padding: 18px 24px;
    border-bottom: 1px solid var(--border);
    display: flex;
    justify-content: space-between;
    align-items: center;
    background: var(--panel-alt);
  }
  header h1 { margin: 0; font-size: 18px; letter-spacing: 0.3px; }
  header .sub { color: var(--muted); font-size: 12px; }
  main { padding: 20px 24px; max-width: 1520px; margin: 0 auto; }

  .kpi-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
    gap: 14px;
    margin-bottom: 18px;
  }
  .kpi {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 14px 16px;
  }
  .kpi .label { color: var(--muted); font-size: 12px; margin-bottom: 6px; }
  .kpi .value { font-size: 22px; font-weight: 700; font-variant-numeric: tabular-nums; }
  .kpi .detail { color: var(--muted); font-size: 12px; margin-top: 4px; }
  .bar-track { height: 6px; background: #0f172a; border-radius: 99px; overflow: hidden; margin-top: 8px; }
  .bar-fill { height: 100%; background: var(--green); border-radius: 99px; }

  .controls {
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
    align-items: center;
    margin-bottom: 14px;
  }
  .btn-group { display: inline-flex; gap: 4px; background: var(--panel); padding: 3px; border-radius: 8px; border: 1px solid var(--border); }
  .btn-filter {
    background: transparent;
    color: var(--muted);
    border: none;
    padding: 5px 12px;
    border-radius: 6px;
    cursor: pointer;
    font-size: 13px;
  }
  .btn-filter.active { background: var(--accent); color: #0f172a; font-weight: 600; }
  select, input[type="search"] {
    background: var(--panel);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 6px 10px;
    font-size: 13px;
  }
  input[type="search"] { min-width: 260px; flex: 1; max-width: 420px; }

  .table-wrap {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 10px;
    overflow: hidden;
    margin-bottom: 18px;
  }
  table { width: 100%; border-collapse: collapse; }
  th, td { padding: 10px 12px; text-align: left; border-bottom: 1px solid var(--border); }
  th { background: var(--panel-alt); color: var(--muted); font-size: 12px; font-weight: 600; }
  tbody tr { cursor: pointer; transition: background 0.12s; }
  tbody tr:hover { background: rgba(56, 189, 248, 0.08); }
  tbody tr.selected { background: rgba(56, 189, 248, 0.16); }
  .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; }
  .pill {
    display: inline-block;
    padding: 2px 8px;
    border-radius: 99px;
    font-size: 11px;
    font-weight: 600;
  }
  .pill-ok { background: rgba(52, 211, 153, 0.15); color: var(--green); }
  .pill-retry { background: rgba(251, 191, 36, 0.16); color: var(--amber); }
  .pill-error { background: rgba(248, 113, 113, 0.16); color: var(--red); }
  .pill-op { background: rgba(56, 189, 248, 0.14); color: var(--accent); }
  .pill-reason { background: rgba(192, 132, 252, 0.16); color: var(--purple); margin-left: 4px; }
  .lat-bar { display: inline-block; height: 6px; border-radius: 3px; background: var(--accent); vertical-align: middle; margin-right: 6px; }
  .truncate { max-width: 340px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

  .inspector {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 16px;
    display: none;
  }
  .inspector.visible { display: block; }
  .inspector-head {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 10px;
    padding-bottom: 12px;
    margin-bottom: 14px;
    border-bottom: 1px solid var(--border);
  }
  .meta-tags { display: flex; flex-wrap: wrap; gap: 8px; font-size: 12px; color: var(--muted); }
  .meta-tags span { background: var(--panel-alt); padding: 3px 8px; border-radius: 6px; border: 1px solid var(--border); }
  .split {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 14px;
  }
  @media (max-width: 980px) { .split { grid-template-columns: 1fr; } }
  .pane {
    background: var(--panel-alt);
    border: 1px solid var(--border);
    border-radius: 8px;
    display: flex;
    flex-direction: column;
    min-height: 360px;
    max-height: 620px;
  }
  .pane-bar {
    padding: 8px 12px;
    border-bottom: 1px solid var(--border);
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
  }
  .pane-tabs { display: flex; gap: 6px; }
  .tab-btn, .small-btn {
    background: var(--panel);
    color: var(--muted);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 3px 9px;
    font-size: 12px;
    cursor: pointer;
  }
  .tab-btn.active { color: #0f172a; background: var(--accent); border-color: var(--accent); font-weight: 600; }
  .small-btn:hover { color: var(--text); border-color: var(--accent); }
  pre {
    margin: 0;
    padding: 12px;
    overflow: auto;
    flex: 1;
    white-space: pre-wrap;
    word-break: break-word;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12.5px;
    line-height: 1.55;
  }
  .empty { padding: 36px; text-align: center; color: var(--muted); }
</style>
</head>
<body>
<header>
  <div>
    <h1>llm-wiki Trace Dashboard</h1>
    <div class="sub" id="header-sub"></div>
  </div>
  <div class="sub" id="generated-at"></div>
</header>

<main>
  <section class="kpi-grid" id="kpi-grid"></section>

  <section class="controls">
    <div class="btn-group" id="op-filters">
      <button class="btn-filter active" data-op="">All</button>
      <button class="btn-filter" data-op="ingest">ingest</button>
      <button class="btn-filter" data-op="query">query</button>
      <button class="btn-filter" data-op="lint">lint</button>
      <button class="btn-filter" data-op="project-plan">project-plan</button>
      <button class="btn-filter" data-op="project-compile">project-compile</button>
    </div>
    <select id="status-filter">
      <option value="">Status: All</option>
      <option value="ok">ok</option>
      <option value="retry">retry</option>
      <option value="error">error</option>
    </select>
    <input type="search" id="search-box" placeholder="搜索 target / model / span_id / 输出页面..." />
  </section>

  <section class="table-wrap">
    <table>
      <thead>
        <tr>
          <th>Time</th>
          <th>Op / Stage</th>
          <th>Target</th>
          <th>Model</th>
          <th>Status</th>
          <th>Latency</th>
          <th>Tokens (Cache Hit%)</th>
          <th>Cost (¥)</th>
        </tr>
      </thead>
      <tbody id="trace-tbody"></tbody>
    </table>
    <div id="empty-state" class="empty" style="display:none;">暂无匹配的 Trace 记录</div>
  </section>

  <section class="inspector" id="inspector">
    <div class="inspector-head">
      <div>
        <strong id="ins-title"></strong>
        <div class="meta-tags" id="ins-meta" style="margin-top:6px;"></div>
      </div>
      <div class="meta-tags" id="ins-pages"></div>
    </div>
    <div class="split">
      <div class="pane">
        <div class="pane-bar">
          <div class="pane-tabs">
            <button class="tab-btn active" id="tab-user">User Prompt</button>
            <button class="tab-btn" id="tab-system">System Prompt</button>
          </div>
          <button class="small-btn" id="copy-left">Copy</button>
        </div>
        <pre id="left-pre"></pre>
      </div>
      <div class="pane">
        <div class="pane-bar">
          <div class="pane-tabs">
            <button class="tab-btn active" id="tab-response">Raw Response</button>
            <button class="tab-btn" id="tab-reasoning">Reasoning</button>
            <button class="tab-btn" id="tab-error">Error</button>
          </div>
          <div>
            <button class="small-btn" id="pretty-json">Pretty JSON</button>
            <button class="small-btn" id="copy-right">Copy</button>
          </div>
        </div>
        <pre id="right-pre"></pre>
      </div>
    </div>
  </section>
</main>

<script id="trace-data" type="application/json">__TRACE_PAYLOAD__</script>
<script>
const DATA = JSON.parse(document.getElementById("trace-data").textContent);
const SPANS = DATA.spans || [];

document.getElementById("header-sub").textContent = `Vault: ${DATA.vault} · Showing ${SPANS.length} recent spans`;
document.getElementById("generated-at").textContent = `Generated: ${DATA.generated_at}`;

let filterOp = "";
let filterStatus = "";
let filterQuery = "";
let selectedSpanId = null;
let leftMode = "user";
let rightMode = "response";
let prettyMode = false;

function fmtNum(n) { return Number(n || 0).toLocaleString(); }
function fmtPct(r) { return (Number(r || 0) * 100).toFixed(1) + "%"; }
function fmtCost(c) { return "¥" + Number(c || 0).toFixed(4); }

function renderKPIs(list) {
  const total = list.length;
  const ok = list.filter(s => s.status === "ok").length;
  const retry = list.filter(s => s.status === "retry").length;
  const err = list.filter(s => s.status === "error").length;
  const totalTok = list.reduce((a, s) => a + (s.total_tokens || 0), 0);
  const promptTok = list.reduce((a, s) => a + (s.prompt_tokens || 0), 0);
  const hitTok = list.reduce((a, s) => a + (s.cache_hit_tokens || 0), 0);
  const outTok = list.reduce((a, s) => a + (s.completion_tokens || 0), 0);
  const hitRate = promptTok > 0 ? hitTok / promptTok : 0;
  const avgLat = total > 0 ? Math.round(list.reduce((a, s) => a + (s.latency_ms || 0), 0) / total) : 0;
  const cost = list.reduce((a, s) => a + (s.est_cost_cny || 0), 0);

  document.getElementById("kpi-grid").innerHTML = `
    <div class="kpi">
      <div class="label">Total Calls</div>
      <div class="value">${fmtNum(total)}</div>
      <div class="detail">ok ${ok} · retry ${retry} · error ${err}</div>
    </div>
    <div class="kpi">
      <div class="label">Total Tokens</div>
      <div class="value">${fmtNum(totalTok)}</div>
      <div class="detail">in ${fmtNum(promptTok)} · out ${fmtNum(outTok)}</div>
    </div>
    <div class="kpi">
      <div class="label">DeepSeek KV-Cache Hit Rate</div>
      <div class="value" style="color:var(--green)">${fmtPct(hitRate)}</div>
      <div class="detail">hit ${fmtNum(hitTok)} / prompt ${fmtNum(promptTok)}</div>
      <div class="bar-track"><div class="bar-fill" style="width:${Math.min(100, hitRate * 100).toFixed(1)}%"></div></div>
    </div>
    <div class="kpi">
      <div class="label">Avg Latency</div>
      <div class="value">${(avgLat / 1000).toFixed(2)}s</div>
      <div class="detail">${fmtNum(avgLat)} ms / call</div>
    </div>
    <div class="kpi">
      <div class="label">Estimated Cost</div>
      <div class="value" style="color:var(--accent)">${fmtCost(cost)}</div>
      <div class="detail">Based on wiki.toml pricing</div>
    </div>
  `;
}

function getFiltered() {
  return SPANS.filter(s => {
    if (filterOp && s.op !== filterOp) return false;
    if (filterStatus && s.status !== filterStatus) return false;
    if (filterQuery) {
      const hay = [s.span_id, s.trace_id, s.op, s.stage, s.target, s.model, (s.output_pages || []).join(" ")].join(" ").toLowerCase();
      if (!hay.includes(filterQuery)) return false;
    }
    return true;
  });
}

function renderTable() {
  const rows = getFiltered();
  renderKPIs(rows);
  const tbody = document.getElementById("trace-tbody");
  const empty = document.getElementById("empty-state");
  if (!rows.length) {
    tbody.innerHTML = "";
    empty.style.display = "block";
    return;
  }
  empty.style.display = "none";
  const maxLat = Math.max(1, ...rows.map(r => r.latency_ms || 0));

  tbody.innerHTML = rows.map(s => {
    const barW = Math.max(4, Math.round(((s.latency_ms || 0) / maxLat) * 64));
    const statusCls = s.status === "ok" ? "pill-ok" : (s.status === "retry" ? "pill-retry" : "pill-error");
    const att = s.attempt > 1 ? ` #${s.attempt}` : "";
    const reasonBadge = s.has_reasoning ? `<span class="pill pill-reason">R1</span>` : "";
    const sel = s.span_id === selectedSpanId ? "selected" : "";
    const tsShort = (s.timestamp || "").replace("T", " ").slice(0, 19);
    const esc = str => String(str || "").replace(/[&<>"]/g, c => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;" }[c]));
    return `
      <tr class="${sel}" data-id="${esc(s.span_id)}">
        <td class="mono">${esc(tsShort)}</td>
        <td><span class="pill pill-op">${esc(s.op)}</span> <span class="mono" style="color:var(--muted)">${esc(s.stage)}</span></td>
        <td class="truncate" title="${esc(s.target)}">${esc(s.target || "-")}</td>
        <td class="mono">${esc(s.model)}${reasonBadge}</td>
        <td><span class="pill ${statusCls}">${esc(s.status)}${att}</span></td>
        <td class="mono"><span class="lat-bar" style="width:${barW}px"></span>${(s.latency_ms / 1000).toFixed(2)}s</td>
        <td class="mono">${fmtNum(s.total_tokens)} <span style="color:var(--green)">(${fmtPct(s.cache_hit_rate)})</span></td>
        <td class="mono">${fmtCost(s.est_cost_cny)}</td>
      </tr>
    `;
  }).join("");

  tbody.querySelectorAll("tr").forEach(tr => {
    tr.addEventListener("click", () => {
      selectedSpanId = tr.dataset.id;
      renderTable();
      renderInspector();
    });
  });
}

function renderInspector() {
  const panel = document.getElementById("inspector");
  const span = SPANS.find(s => s.span_id === selectedSpanId);
  if (!span) { panel.classList.remove("visible"); return; }
  panel.classList.add("visible");

  document.getElementById("ins-title").textContent = `${span.op} / ${span.stage} — ${span.target || span.span_id}`;
  document.getElementById("ins-meta").innerHTML = `
    <span>trace: ${span.trace_id}</span>
    <span>span: ${span.span_id}</span>
    <span>model: ${span.provider}/${span.model}</span>
    <span>attempt: ${span.attempt}</span>
    <span>hit/miss/out: ${fmtNum(span.cache_hit_tokens)} / ${fmtNum(span.cache_miss_tokens)} / ${fmtNum(span.completion_tokens)}</span>
    <span>cost: ${fmtCost(span.est_cost_cny)}</span>
  `;
  const pages = span.output_pages || [];
  document.getElementById("ins-pages").innerHTML = pages.length
    ? pages.map(p => `<span style="color:var(--green)">→ ${p}</span>`).join("")
    : `<span>no linked wiki output</span>`;

  const blob = span._blob || {};
  const leftText = leftMode === "user"
    ? (blob.user_prompt || "(Payload not saved or pruned)")
    : (blob.system_prompt || "(No system prompt saved)");
  document.getElementById("left-pre").textContent = leftText;

  let rightText = "";
  if (rightMode === "response") {
    rightText = blob.raw_response || "(Empty response)";
    if (prettyMode) {
      try { rightText = JSON.stringify(JSON.parse(rightText), null, 2); } catch (_) {}
    }
  } else if (rightMode === "reasoning") {
    rightText = blob.reasoning_content || "(No reasoning_content returned by this model)";
  } else {
    rightText = blob.error_traceback || span.error || "(No errors)";
  }
  document.getElementById("right-pre").textContent = rightText;

  document.getElementById("tab-user").classList.toggle("active", leftMode === "user");
  document.getElementById("tab-system").classList.toggle("active", leftMode === "system");
  document.getElementById("tab-response").classList.toggle("active", rightMode === "response");
  document.getElementById("tab-reasoning").classList.toggle("active", rightMode === "reasoning");
  document.getElementById("tab-error").classList.toggle("active", rightMode === "error");
}

document.querySelectorAll("#op-filters .btn-filter").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("#op-filters .btn-filter").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    filterOp = btn.dataset.op || "";
    renderTable();
  });
});
document.getElementById("status-filter").addEventListener("change", e => { filterStatus = e.target.value; renderTable(); });
document.getElementById("search-box").addEventListener("input", e => { filterQuery = e.target.value.trim().toLowerCase(); renderTable(); });

document.getElementById("tab-user").addEventListener("click", () => { leftMode = "user"; renderInspector(); });
document.getElementById("tab-system").addEventListener("click", () => { leftMode = "system"; renderInspector(); });
document.getElementById("tab-response").addEventListener("click", () => { rightMode = "response"; renderInspector(); });
document.getElementById("tab-reasoning").addEventListener("click", () => { rightMode = "reasoning"; renderInspector(); });
document.getElementById("tab-error").addEventListener("click", () => { rightMode = "error"; renderInspector(); });
document.getElementById("pretty-json").addEventListener("click", () => { prettyMode = !prettyMode; renderInspector(); });
document.getElementById("copy-left").addEventListener("click", () => navigator.clipboard.writeText(document.getElementById("left-pre").textContent));
document.getElementById("copy-right").addEventListener("click", () => navigator.clipboard.writeText(document.getElementById("right-pre").textContent));

renderTable();
if (SPANS.length) {
  selectedSpanId = SPANS[0].span_id;
  renderTable();
  renderInspector();
}
</script>
</body>
</html>
"""


def generate_trace_dashboard(
    store: TraceStore,
    *,
    limit: int = 100,
    out_path: Path | None = None,
) -> tuple[Path, int]:
    """Generate a self-contained single-file HTML trace dashboard."""
    spans = store.list_spans(limit=limit)
    enriched: list[dict[str, Any]] = []
    for sp in spans:
        item = sp.model_dump(mode="json")
        item["_blob"] = store.load_blob(sp) or {}
        enriched.append(item)

    payload = {
        "vault": str(store.vault_path),
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "spans": enriched,
    }
    safe_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    html = _HTML_TEMPLATE.replace("__TRACE_PAYLOAD__", safe_json)

    target = out_path.expanduser().resolve() if out_path else (store.traces_dir / "dashboard.html")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(html, encoding="utf-8")
    return target, len(enriched)
