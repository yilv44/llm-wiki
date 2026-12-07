"""Single-file offline Editorial HTML Trace Observatory generator."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from llm_wiki.tracing import TraceStore

_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN" data-theme="light">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>LLM Trace Observatory · Editorial Studio</title>
<link rel="preconnect" href="https://fonts.googleapis.com" />
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;500&family=Newsreader:ital,opsz,wght@0,6..72,400;0,6..72,500;0,6..72,600;1,6..72,400&family=Noto+Serif+SC:wght@500;600&display=swap" rel="stylesheet" />
<style>
  :root, [data-theme="light"] {
    --bg: #FAF8F4;
    --bg-subtle: #F3EFE8;
    --bg-hover: #ECE7DD;
    --surface: #FFFFFF;
    --border: #E5DFD3;
    --border-subtle: #EFEAE0;
    --ink: #1C1917;
    --ink-secondary: #44403C;
    --ink-muted: #78716C;
    --ink-faint: #A8A29E;
    --accent: #B85A3A;
    --accent-soft: rgba(184, 90, 58, 0.10);
    --sage: #2D6A54;
    --sage-soft: rgba(45, 106, 84, 0.10);
    --ochre: #9A6700;
    --ochre-soft: rgba(154, 103, 0, 0.10);
    --plum: #6E5678;
    --plum-soft: rgba(110, 86, 120, 0.12);
    --rust: #B42318;
    --rust-soft: rgba(180, 35, 24, 0.10);
    --code-bg: #F4F1EA;
    --shadow-sm: 0 1px 2px rgba(28, 25, 23, 0.04);
    --shadow-lg: 0 20px 48px rgba(28, 25, 23, 0.14), 0 4px 12px rgba(28, 25, 23, 0.06);
    --masthead-bg: rgba(250, 248, 244, 0.88);
  }

  [data-theme="dark"] {
    --bg: #141312;
    --bg-subtle: #1A1917;
    --bg-hover: #24221F;
    --surface: #1E1C1A;
    --border: #2E2B27;
    --border-subtle: #25221F;
    --ink: #ECE8E1;
    --ink-secondary: #C5BFB5;
    --ink-muted: #8E877D;
    --ink-faint: #635D55;
    --accent: #D97757;
    --accent-soft: rgba(217, 119, 87, 0.15);
    --sage: #56A88A;
    --sage-soft: rgba(86, 168, 138, 0.15);
    --ochre: #DDA03A;
    --ochre-soft: rgba(221, 160, 58, 0.15);
    --plum: #B097BE;
    --plum-soft: rgba(176, 151, 190, 0.16);
    --rust: #E05A4E;
    --rust-soft: rgba(224, 90, 78, 0.16);
    --code-bg: #191816;
    --shadow-sm: 0 1px 2px rgba(0, 0, 0, 0.25);
    --shadow-lg: 0 24px 56px rgba(0, 0, 0, 0.58);
    --masthead-bg: rgba(20, 19, 18, 0.88);
  }

  * { box-sizing: border-box; }
  html, body { margin: 0; padding: 0; height: 100%; }
  body {
    background: var(--bg);
    color: var(--ink);
    font-family: "Inter", -apple-system, BlinkMacSystemFont, "PingFang SC", "HarmonyOS Sans SC", "Microsoft YaHei UI", sans-serif;
    font-size: 14px;
    line-height: 1.6;
    -webkit-font-smoothing: antialiased;
  }
  .serif { font-family: "Newsreader", "Noto Serif SC", "Songti SC", Georgia, serif; }
  .mono {
    font-family: "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-variant-numeric: tabular-nums;
  }

  .masthead {
    position: sticky;
    top: 0;
    z-index: 30;
    height: 52px;
    padding: 0 24px;
    background: var(--masthead-bg);
    backdrop-filter: blur(12px);
    border-bottom: 1px solid var(--border);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
  }
  .brand { display: flex; align-items: center; gap: 10px; }
  .brand-mark {
    width: 24px;
    height: 24px;
    border-radius: 6px;
    background: var(--accent);
    color: #FAF8F4;
    display: grid;
    place-items: center;
    font-family: "Newsreader", Georgia, serif;
    font-weight: 600;
    font-size: 14px;
  }
  .brand-title { font-weight: 600; font-size: 16px; }
  .brand-sub {
    font-size: 12px;
    color: var(--ink-muted);
    padding-left: 10px;
    border-left: 1px solid var(--border);
  }
  .masthead-right { display: flex; align-items: center; gap: 10px; }
  .studio-link {
    text-decoration: none;
    color: var(--ink-secondary);
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 7px;
    padding: 5px 11px;
    font-size: 12.5px;
    font-weight: 500;
    transition: all 0.14s;
  }
  .studio-link:hover { border-color: var(--accent); color: var(--accent); }
  .icon-btn {
    width: 32px;
    height: 32px;
    border-radius: 7px;
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--ink-secondary);
    cursor: pointer;
    display: grid;
    place-items: center;
    font-size: 14px;
  }
  .icon-btn:hover { color: var(--ink); border-color: var(--ink-faint); }

  main { max-width: 1260px; margin: 0 auto; padding: 32px 24px 72px; }
  .hero { margin-bottom: 24px; }
  .hero h1 {
    font-family: "Newsreader", "Noto Serif SC", Georgia, serif;
    font-size: 30px;
    font-weight: 600;
    letter-spacing: -0.02em;
    margin: 0 0 6px;
  }
  .hero p { margin: 0; color: var(--ink-muted); font-size: 14px; }

  .kpi-strip {
    display: grid;
    grid-template-columns: repeat(5, 1fr);
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 12px;
    overflow: hidden;
    margin-bottom: 20px;
    box-shadow: var(--shadow-sm);
  }
  @media (max-width: 920px) { .kpi-strip { grid-template-columns: repeat(2, 1fr); } }
  .kpi-cell { padding: 16px 18px; border-right: 1px solid var(--border-subtle); }
  .kpi-cell:last-child { border-right: none; }
  .kpi-label {
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.07em;
    color: var(--ink-muted);
    margin-bottom: 6px;
  }
  .kpi-val {
    font-family: "Newsreader", Georgia, serif;
    font-size: 26px;
    font-weight: 600;
    line-height: 1.1;
    color: var(--ink);
  }
  .kpi-sub { font-size: 11.5px; color: var(--ink-muted); margin-top: 6px; }
  .cache-bar { height: 4px; background: var(--bg-subtle); border-radius: 99px; margin-top: 8px; overflow: hidden; }
  .cache-fill { height: 100%; background: var(--sage); border-radius: 99px; }

  .toolbar {
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
    align-items: center;
    margin-bottom: 14px;
  }
  .filter-pills {
    display: inline-flex;
    background: var(--bg-subtle);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 3px;
    gap: 2px;
  }
  .filter-pill {
    border: none;
    background: transparent;
    color: var(--ink-muted);
    font-size: 12px;
    font-weight: 500;
    padding: 4px 11px;
    border-radius: 6px;
    cursor: pointer;
  }
  .filter-pill:hover { color: var(--ink); }
  .filter-pill.active {
    background: var(--surface);
    color: var(--ink);
    box-shadow: var(--shadow-sm);
  }
  .clean-select, .clean-input {
    background: var(--surface);
    border: 1px solid var(--border);
    color: var(--ink);
    border-radius: 8px;
    padding: 6px 11px;
    font-size: 12.5px;
    outline: none;
  }
  .clean-input { flex: 1; min-width: 240px; }
  .clean-input:focus, .clean-select:focus { border-color: var(--accent); }

  .table-card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 12px;
    overflow: hidden;
    box-shadow: var(--shadow-sm);
  }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th {
    text-align: left;
    padding: 10px 14px;
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--ink-muted);
    background: var(--bg-subtle);
    border-bottom: 1px solid var(--border);
  }
  td { padding: 10px 14px; border-bottom: 1px solid var(--border-subtle); vertical-align: middle; }
  tbody tr { cursor: pointer; transition: background 0.1s; }
  tbody tr:hover { background: var(--bg-subtle); }
  tbody tr.selected { background: var(--accent-soft); }
  .trace-child td:first-child { padding-left: 28px; position: relative; }
  .trace-child td:first-child::before {
    content: "↳";
    position: absolute;
    left: 13px;
    color: var(--ink-faint);
  }

  .badge {
    display: inline-flex;
    align-items: center;
    padding: 2px 8px;
    border-radius: 99px;
    font-size: 11px;
    font-weight: 600;
  }
  .badge-op { background: var(--bg-subtle); color: var(--ink-secondary); border: 1px solid var(--border); }
  .badge-r1 { background: var(--plum-soft); color: var(--plum); margin-left: 5px; }
  .dot-ok { color: var(--sage); font-weight: 600; font-size: 12px; }
  .dot-retry { color: var(--ochre); font-weight: 600; font-size: 12px; }
  .dot-error { color: var(--rust); font-weight: 600; font-size: 12px; }
  .lat-track {
    width: 58px;
    height: 5px;
    background: var(--bg-subtle);
    border-radius: 99px;
    display: inline-block;
    vertical-align: middle;
    margin-right: 7px;
    overflow: hidden;
  }
  .lat-fill { height: 100%; background: var(--accent); border-radius: 99px; display: block; }

  /* Right Slide-Over Inspector Drawer */
  .drawer-backdrop {
    position: fixed;
    inset: 0;
    background: rgba(20, 19, 18, 0.34);
    backdrop-filter: blur(2px);
    z-index: 60;
    opacity: 0;
    pointer-events: none;
    transition: opacity 0.2s ease;
  }
  .drawer-backdrop.open { opacity: 1; pointer-events: auto; }
  .drawer {
    position: fixed;
    top: 0;
    right: 0;
    bottom: 0;
    width: min(880px, 94vw);
    background: var(--bg);
    border-left: 1px solid var(--border);
    box-shadow: var(--shadow-lg);
    z-index: 61;
    transform: translateX(102%);
    transition: transform 0.24s cubic-bezier(0.22, 1, 0.36, 1);
    display: flex;
    flex-direction: column;
  }
  .drawer.open { transform: translateX(0); }
  .drawer-head {
    padding: 16px 22px;
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 12px;
  }
  .drawer-title {
    font-family: "Newsreader", "Noto Serif SC", Georgia, serif;
    font-size: 19px;
    font-weight: 600;
    margin: 0 0 6px;
  }
  .drawer-pills { display: flex; flex-wrap: wrap; gap: 6px; font-size: 11.5px; color: var(--ink-muted); }
  .drawer-pills span {
    background: var(--bg-subtle);
    border: 1px solid var(--border);
    padding: 2px 8px;
    border-radius: 5px;
  }
  .output-links {
    padding: 9px 22px;
    background: var(--sage-soft);
    border-bottom: 1px solid var(--border);
    font-size: 12px;
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
  }
  .out-chip {
    background: var(--surface);
    border: 1px solid var(--border);
    color: var(--sage);
    text-decoration: none;
    padding: 2px 9px;
    border-radius: 99px;
    font-weight: 500;
  }
  .out-chip:hover { border-color: var(--sage); }
  .drawer-body {
    flex: 1;
    display: grid;
    grid-template-rows: 1fr 1fr;
    gap: 12px;
    padding: 14px 20px;
    overflow: hidden;
  }
  .drawer-pane {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }
  .pane-toolbar {
    padding: 7px 12px;
    background: var(--bg-subtle);
    border-bottom: 1px solid var(--border);
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
  }
  .seg-btn {
    border: 1px solid transparent;
    background: transparent;
    color: var(--ink-muted);
    font-size: 12px;
    font-weight: 500;
    padding: 3px 9px;
    border-radius: 5px;
    cursor: pointer;
  }
  .seg-btn.active {
    background: var(--surface);
    border-color: var(--border);
    color: var(--ink);
  }
  .pane-scroll { flex: 1; overflow-y: auto; padding: 13px 15px; }
  pre.raw-pre {
    margin: 0;
    white-space: pre-wrap;
    word-break: break-word;
    font-family: "JetBrains Mono", ui-monospace, Consolas, monospace;
    font-size: 12.2px;
    line-height: 1.6;
    color: var(--ink-secondary);
  }
  .json-key { color: var(--accent); font-weight: 500; }
  .json-str { color: var(--sage); }
  .json-num { color: var(--ochre); }
  .json-bool { color: var(--plum); font-weight: 500; }
</style>
</head>
<body>
<header class="masthead">
  <div class="brand">
    <div class="brand-mark">W</div>
    <span class="brand-title serif">Trace Observatory</span>
    <span class="brand-sub mono" id="header-sub"></span>
  </div>
  <div class="masthead-right">
    <span class="mono" style="font-size:11.5px;color:var(--ink-muted);" id="generated-at"></span>
    <a class="studio-link" href="../site/index.html" title="打开完整知识库工作台 (如已运行 wiki site build)">Knowledge Studio →</a>
    <button class="icon-btn" id="theme-toggle" title="切换纸墨浅色 / 暖曜石深色">☾</button>
  </div>
</header>

<main>
  <section class="hero">
    <h1>LLM Compilation & Retrieval Ledger</h1>
    <p>全链路记录每次摄入、项目演进编译与索引路由检索的 Prompt、推理链、DeepSeek KV-Cache 命中率及费用账单。点击任意调用行滑出右侧检查器。</p>
  </section>

  <section class="kpi-strip" id="kpi-strip"></section>

  <section class="toolbar">
    <div class="filter-pills" id="op-filters">
      <button class="filter-pill active" data-op="">All</button>
      <button class="filter-pill" data-op="ingest">ingest</button>
      <button class="filter-pill" data-op="query">query</button>
      <button class="filter-pill" data-op="project-plan">project-plan</button>
      <button class="filter-pill" data-op="project-compile">project-compile</button>
      <button class="filter-pill" data-op="lint">lint</button>
    </div>
    <select class="clean-select" id="status-filter">
      <option value="">Status: All</option>
      <option value="ok">ok</option>
      <option value="retry">retry</option>
      <option value="error">error</option>
    </select>
    <input type="search" class="clean-input" id="search-box" placeholder="筛选 target / model / span_id / 产出页面…" />
  </section>

  <section class="table-card">
    <table>
      <thead>
        <tr>
          <th>Timestamp</th>
          <th>Operation</th>
          <th>Target</th>
          <th>Model</th>
          <th>Status</th>
          <th>Latency</th>
          <th>Tokens · Cache</th>
          <th>Cost</th>
        </tr>
      </thead>
      <tbody id="trace-tbody"></tbody>
    </table>
  </section>
</main>

<div class="drawer-backdrop" id="drawer-backdrop"></div>
<aside class="drawer" id="trace-drawer">
  <div class="drawer-head">
    <div>
      <h2 class="drawer-title" id="dr-title">Span Inspector</h2>
      <div class="drawer-pills" id="dr-pills"></div>
    </div>
    <button class="icon-btn" id="dr-close" title="关闭 (Esc)">✕</button>
  </div>
  <div class="output-links" id="dr-outputs" style="display:none;"></div>
  <div class="drawer-body">
    <div class="drawer-pane">
      <div class="pane-toolbar">
        <div>
          <button class="seg-btn active" data-left="user">User Prompt</button>
          <button class="seg-btn" data-left="system">System Prompt</button>
        </div>
        <button class="seg-btn" id="copy-left">Copy</button>
      </div>
      <div class="pane-scroll"><pre class="raw-pre" id="dr-left"></pre></div>
    </div>
    <div class="drawer-pane">
      <div class="pane-toolbar">
        <div>
          <button class="seg-btn active" data-right="response">Response</button>
          <button class="seg-btn" data-right="reasoning">Reasoning</button>
          <button class="seg-btn" data-right="error">Error</button>
        </div>
        <div>
          <button class="seg-btn active" id="pretty-json">Formatted JSON</button>
          <button class="seg-btn" id="copy-right">Copy</button>
        </div>
      </div>
      <div class="pane-scroll"><pre class="raw-pre" id="dr-right"></pre></div>
    </div>
  </div>
</aside>

<script id="trace-data" type="application/json">__TRACE_PAYLOAD__</script>
<script>
(() => {
  const DATA = JSON.parse(document.getElementById("trace-data").textContent);
  const SPANS = DATA.spans || [];

  const savedTheme = localStorage.getItem("llm_wiki_theme") || "light";
  document.documentElement.setAttribute("data-theme", savedTheme);
  const themeBtn = document.getElementById("theme-toggle");
  const syncThemeIcon = () => { themeBtn.textContent = document.documentElement.getAttribute("data-theme") === "dark" ? "☀" : "☾"; };
  syncThemeIcon();
  themeBtn.addEventListener("click", () => {
    const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    localStorage.setItem("llm_wiki_theme", next);
    syncThemeIcon();
  });

  document.getElementById("header-sub").textContent = `${DATA.vault} · ${SPANS.length} spans`;
  document.getElementById("generated-at").textContent = DATA.generated_at;

  let filterOp = "", filterStatus = "", filterQuery = "";
  let activeSpan = null, leftTab = "user", rightTab = "response", prettyMode = true;

  const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const fmtNum = n => Number(n || 0).toLocaleString();
  const fmtPct = r => (Number(r || 0) * 100).toFixed(1) + "%";
  const fmtCost = c => "¥" + Number(c || 0).toFixed(4);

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

    document.getElementById("kpi-strip").innerHTML = `
      <div class="kpi-cell">
        <div class="kpi-label">LLM Calls</div>
        <div class="kpi-val">${fmtNum(total)}</div>
        <div class="kpi-sub">${ok} ok · ${retry} retry · ${err} error</div>
      </div>
      <div class="kpi-cell">
        <div class="kpi-label">Token Volume</div>
        <div class="kpi-val">${fmtNum(totalTok)}</div>
        <div class="kpi-sub">in ${fmtNum(promptTok)} · out ${fmtNum(outTok)}</div>
      </div>
      <div class="kpi-cell">
        <div class="kpi-label">DeepSeek KV-Cache Hit</div>
        <div class="kpi-val" style="color:var(--sage)">${fmtPct(hitRate)}</div>
        <div class="kpi-sub">cached ${fmtNum(hitTok)} tok</div>
        <div class="cache-bar"><div class="cache-fill" style="width:${Math.min(100, hitRate * 100).toFixed(1)}%"></div></div>
      </div>
      <div class="kpi-cell">
        <div class="kpi-label">Mean Latency</div>
        <div class="kpi-val">${(avgLat / 1000).toFixed(2)}s</div>
        <div class="kpi-sub">${fmtNum(avgLat)} ms / call</div>
      </div>
      <div class="kpi-cell">
        <div class="kpi-label">Total Expenditure</div>
        <div class="kpi-val" style="color:var(--accent)">${fmtCost(cost)}</div>
        <div class="kpi-sub">CNY (cache-aware billing)</div>
      </div>
    `;
  }

  function renderTable() {
    const rows = SPANS.filter(s => {
      if (filterOp && s.op !== filterOp) return false;
      if (filterStatus && s.status !== filterStatus) return false;
      if (filterQuery) {
        const hay = [s.span_id, s.trace_id, s.op, s.stage, s.target, s.model, (s.output_pages || []).join(" ")].join(" ").toLowerCase();
        if (!hay.includes(filterQuery)) return false;
      }
      return true;
    });
    renderKPIs(rows);

    const tbody = document.getElementById("trace-tbody");
    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="8" style="text-align:center;padding:38px;color:var(--ink-muted);">暂无匹配的 Trace 记录</td></tr>`;
      return;
    }

    const seenTrace = new Set();
    const maxLat = Math.max(1, ...rows.map(r => r.latency_ms || 0));
    tbody.innerHTML = rows.map(s => {
      const isChild = seenTrace.has(s.trace_id);
      seenTrace.add(s.trace_id);
      const latPct = Math.max(4, Math.round(((s.latency_ms || 0) / maxLat) * 100));
      const stCls = s.status === "ok" ? "dot-ok" : (s.status === "retry" ? "dot-retry" : "dot-error");
      const att = s.attempt > 1 ? ` #${s.attempt}` : "";
      const r1 = s.has_reasoning ? `<span class="badge badge-r1">R1</span>` : "";
      const sel = activeSpan && activeSpan.span_id === s.span_id ? "selected" : "";
      const ts = (s.timestamp || "").replace("T", " ").slice(0, 19);
      return `
        <tr class="${isChild ? 'trace-child' : ''} ${sel}" data-id="${esc(s.span_id)}">
          <td class="mono" style="font-size:12px;color:var(--ink-muted);white-space:nowrap;">${esc(ts)}</td>
          <td style="white-space:nowrap;"><span class="badge badge-op">${esc(s.op)}</span> <span class="mono" style="font-size:11.5px;color:var(--ink-muted);">${esc(s.stage)}</span></td>
          <td style="max-width:300px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;" title="${esc(s.target)}">${esc(s.target || "—")}</td>
          <td class="mono" style="font-size:12px;">${esc(s.model)}${r1}</td>
          <td><span class="${stCls}">● ${esc(s.status)}${att}</span></td>
          <td class="mono" style="font-size:12px;white-space:nowrap;"><span class="lat-track"><span class="lat-fill" style="width:${latPct}%"></span></span>${(s.latency_ms / 1000).toFixed(2)}s</td>
          <td class="mono" style="font-size:12px;white-space:nowrap;">${fmtNum(s.total_tokens)} <span style="color:var(--sage)">(${fmtPct(s.cache_hit_rate)})</span></td>
          <td class="mono" style="font-size:12px;">${fmtCost(s.est_cost_cny)}</td>
        </tr>
      `;
    }).join("");

    tbody.querySelectorAll("tr[data-id]").forEach(tr => {
      tr.addEventListener("click", () => openDrawer(tr.dataset.id));
    });
  }

  function highlightJson(raw) {
    let pretty = raw;
    try { pretty = JSON.stringify(JSON.parse(raw), null, 2); } catch (_) { return null; }
    return esc(pretty).replace(/("(\\u[a-zA-Z0-9]{4}|\\[^u]|[^\\"])*"(\s*:)?|\b(true|false|null)\b|-?\d+(?:\.\d*)?(?:[eE][+\-]?\d+)?)/g, m => {
      let cls = "json-num";
      if (/^"/.test(m)) cls = /:$/.test(m) ? "json-key" : "json-str";
      else if (/true|false|null/.test(m)) cls = "json-bool";
      return `<span class="${cls}">${m}</span>`;
    });
  }

  function openDrawer(spanId) {
    const sp = SPANS.find(s => s.span_id === spanId);
    if (!sp) return;
    activeSpan = sp;
    renderTable();

    document.getElementById("dr-title").textContent = `${sp.op} / ${sp.stage} — ${sp.target || sp.span_id}`;
    document.getElementById("dr-pills").innerHTML = `
      <span class="mono">trace: ${esc(sp.trace_id)}</span>
      <span class="mono">span: ${esc(sp.span_id)}</span>
      <span class="mono">${esc(sp.provider)}/${esc(sp.model)}</span>
      <span class="mono">attempt #${esc(sp.attempt)}</span>
      <span class="mono">hit ${fmtNum(sp.cache_hit_tokens)} / miss ${fmtNum(sp.cache_miss_tokens)} / out ${fmtNum(sp.completion_tokens)}</span>
      <span class="mono" style="color:var(--accent)">${fmtCost(sp.est_cost_cny)}</span>
    `;

    const pages = sp.output_pages || [];
    const outEl = document.getElementById("dr-outputs");
    if (!pages.length) {
      outEl.style.display = "none";
    } else {
      outEl.style.display = "flex";
      outEl.innerHTML = `<span style="color:var(--ink-muted)">Output Pages:</span>` + pages.map(p => {
        const stem = p.replace(/\\/g, "/").split("/").pop().replace(/\.md$/i, "");
        return `<a class="out-chip" href="../site/index.html#/page/${encodeURIComponent(stem)}">→ ${esc(p)}</a>`;
      }).join("");
    }

    renderPanes();
    document.getElementById("drawer-backdrop").classList.add("open");
    document.getElementById("trace-drawer").classList.add("open");
  }

  function renderPanes() {
    if (!activeSpan) return;
    const blob = activeSpan._blob || {};
    const leftText = leftTab === "user" ? (blob.user_prompt || "(Payload not saved or pruned)") : (blob.system_prompt || "(No system prompt saved)");
    document.getElementById("dr-left").textContent = leftText;

    let rightText = "";
    if (rightTab === "response") rightText = blob.raw_response || "(Empty response)";
    else if (rightTab === "reasoning") rightText = blob.reasoning_content || "(No reasoning_content returned by this model)";
    else rightText = blob.error_traceback || activeSpan.error || "(No errors)";

    const rightEl = document.getElementById("dr-right");
    if (prettyMode && rightTab === "response") {
      const hl = highlightJson(rightText);
      if (hl) rightEl.innerHTML = hl;
      else rightEl.textContent = rightText;
    } else {
      rightEl.textContent = rightText;
    }

    document.querySelectorAll("[data-left]").forEach(b => b.classList.toggle("active", b.dataset.left === leftTab));
    document.querySelectorAll("[data-right]").forEach(b => b.classList.toggle("active", b.dataset.right === rightTab));
    document.getElementById("pretty-json").classList.toggle("active", prettyMode);
  }

  function closeDrawer() {
    document.getElementById("drawer-backdrop").classList.remove("open");
    document.getElementById("trace-drawer").classList.remove("open");
  }

  document.querySelectorAll("#op-filters .filter-pill").forEach(btn => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#op-filters .filter-pill").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      filterOp = btn.dataset.op || "";
      renderTable();
    });
  });
  document.getElementById("status-filter").addEventListener("change", e => { filterStatus = e.target.value; renderTable(); });
  document.getElementById("search-box").addEventListener("input", e => { filterQuery = e.target.value.trim().toLowerCase(); renderTable(); });
  document.getElementById("dr-close").addEventListener("click", closeDrawer);
  document.getElementById("drawer-backdrop").addEventListener("click", closeDrawer);
  document.querySelectorAll("[data-left]").forEach(b => b.addEventListener("click", () => { leftTab = b.dataset.left; renderPanes(); }));
  document.querySelectorAll("[data-right]").forEach(b => b.addEventListener("click", () => { rightTab = b.dataset.right; renderPanes(); }));
  document.getElementById("pretty-json").addEventListener("click", () => { prettyMode = !prettyMode; renderPanes(); });
  document.getElementById("copy-left").addEventListener("click", () => navigator.clipboard?.writeText(document.getElementById("dr-left").innerText));
  document.getElementById("copy-right").addEventListener("click", () => navigator.clipboard?.writeText(document.getElementById("dr-right").innerText));
  window.addEventListener("keydown", e => { if (e.key === "Escape") closeDrawer(); });

  renderTable();
})();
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
    """Generate a self-contained single-file Editorial HTML trace dashboard."""
    spans = store.list_spans(limit=limit)
    enriched: list[dict[str, Any]] = []
    for sp in spans:
        item = sp.model_dump(mode="json")
        item["_blob"] = store.load_blob(sp) or {}
        enriched.append(item)

    payload = {
        "vault": store.vault_path.name,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "spans": enriched,
    }
    safe_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    html = _HTML_TEMPLATE.replace("__TRACE_PAYLOAD__", safe_json)

    target = out_path.expanduser().resolve() if out_path else (store.traces_dir / "dashboard.html")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(html, encoding="utf-8")
    return target, len(enriched)
