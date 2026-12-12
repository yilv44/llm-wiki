(() => {
  "use strict";

  const S = window.Studio;
  const { esc, fmtNum, fmtPct, fmtCost } = S.utils;

  let traceOp = "";
  let traceStatus = "";
  let traceKw = "";
  let activeSpan = null;
  let leftTab = "user";
  let rightTab = "response";
  let leftRendered = false;
  let rightPretty = true;

  function syntaxHighlightJson(raw) {
    let pretty = raw;
    try {
      pretty = JSON.stringify(JSON.parse(raw), null, 2);
    } catch (_) {
      return null;
    }
    const escaped = esc(pretty);
    return escaped.replace(
      /("(\\u[a-zA-Z0-9]{4}|\\[^u]|[^\\"])*"(\s*:)?|\b(true|false|null)\b|-?\d+(?:\.\d*)?(?:[eE][+\-]?\d+)?)/g,
      match => {
        let cls = "json-num";
        if (/^"/.test(match)) cls = /:$/.test(match) ? "json-key" : "json-str";
        else if (/true|false|null/.test(match)) cls = "json-bool";
        return `<span class="${cls}">${match}</span>`;
      }
    );
  }

  function renderTraces() {
    const filtered = S.data.spans.filter(s => {
      if (traceOp && s.op !== traceOp) return false;
      if (traceStatus && s.status !== traceStatus) return false;
      if (traceKw) {
        const hay = [s.span_id, s.trace_id, s.op, s.stage, s.target, s.model, (s.output_pages || []).join(" ")]
          .join(" ")
          .toLowerCase();
        if (!hay.includes(traceKw)) return false;
      }
      return true;
    });

    const total = filtered.length;
    const ok = filtered.filter(s => s.status === "ok").length;
    const retry = filtered.filter(s => s.status === "retry").length;
    const err = filtered.filter(s => s.status === "error").length;
    const totTok = filtered.reduce((a, s) => a + (s.total_tokens || 0), 0);
    const inTok = filtered.reduce((a, s) => a + (s.prompt_tokens || 0), 0);
    const hitTok = filtered.reduce((a, s) => a + (s.cache_hit_tokens || 0), 0);
    const outTok = filtered.reduce((a, s) => a + (s.completion_tokens || 0), 0);
    const hitRate = inTok > 0 ? hitTok / inTok : 0;
    const avgLat = total > 0 ? Math.round(filtered.reduce((a, s) => a + (s.latency_ms || 0), 0) / total) : 0;
    const cost = filtered.reduce((a, s) => a + (s.est_cost_cny || 0), 0);

    document.getElementById("trace-kpis").innerHTML = `
      <div class="kpi-cell">
        <div class="kpi-label">LLM Calls</div>
        <div class="kpi-val">${fmtNum(total)}</div>
        <div class="kpi-sub">${ok} ok · ${retry} retry · ${err} error</div>
      </div>
      <div class="kpi-cell">
        <div class="kpi-label">Token Volume</div>
        <div class="kpi-val">${fmtNum(totTok)}</div>
        <div class="kpi-sub">in ${fmtNum(inTok)} · out ${fmtNum(outTok)}</div>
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
        <div class="kpi-sub">${fmtNum(avgLat)} ms / request</div>
      </div>
      <div class="kpi-cell">
        <div class="kpi-label">Total Expenditure</div>
        <div class="kpi-val" style="color:var(--accent)">${fmtCost(cost)}</div>
        <div class="kpi-sub">CNY (cache-aware billing)</div>
      </div>
    `;

    const seenTraceFirst = new Set();
    const maxLat = Math.max(1, ...filtered.map(s => s.latency_ms || 0));
    const tbody = document.getElementById("trace-tbody");
    tbody.innerHTML = filtered.map(s => {
      const isChild = seenTraceFirst.has(s.trace_id);
      seenTraceFirst.add(s.trace_id);
      const stCls = s.status === "ok" ? "dot-ok" : (s.status === "retry" ? "dot-retry" : "dot-error");
      const att = s.attempt > 1 ? ` #${s.attempt}` : "";
      const latPct = Math.max(4, Math.round(((s.latency_ms || 0) / maxLat) * 100));
      const ts = (s.timestamp || "").replace("T", " ").slice(0, 19);
      const sel = activeSpan && activeSpan.span_id === s.span_id ? "selected" : "";
      return `
        <tr class="${isChild ? "trace-child" : ""} ${sel}" data-span="${esc(s.span_id)}">
          <td class="mono" style="font-size:12px;color:var(--ink-muted);white-space:nowrap;">${esc(ts)}</td>
          <td style="white-space:nowrap;"><span class="badge badge-project">${esc(s.op)}</span> <span class="mono" style="font-size:11.5px;color:var(--ink-muted);">${esc(s.stage)}</span></td>
          <td style="max-width:300px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;" title="${esc(s.target)}">${esc(s.target || "—")}</td>
          <td class="mono" style="font-size:12px;">${esc(s.model)}</td>
          <td><span class="status-dot ${stCls}">● ${esc(s.status)}${att}</span></td>
          <td class="mono" style="font-size:12px;white-space:nowrap;"><span class="lat-track"><span class="lat-fill" style="width:${latPct}%"></span></span>${(s.latency_ms / 1000).toFixed(2)}s</td>
          <td class="mono" style="font-size:12px;white-space:nowrap;">${fmtNum(s.total_tokens)} <span style="color:var(--sage)">(${fmtPct(s.cache_hit_rate)})</span></td>
          <td class="mono" style="font-size:12px;">${fmtCost(s.est_cost_cny)}</td>
        </tr>
      `;
    }).join("") || `<tr><td colspan="8" style="text-align:center;padding:36px;color:var(--ink-muted);">无匹配的调用记录</td></tr>`;

    tbody.querySelectorAll("tr[data-span]").forEach(tr => {
      tr.addEventListener("click", () => openTraceDrawer(tr.dataset.span));
    });
  }

  function renderDrawerPanes() {
    if (!activeSpan) return;
    const blob = activeSpan._blob || {};
    const leftRaw = leftTab === "user"
      ? (blob.user_prompt || "(No user prompt saved)")
      : (blob.system_prompt || "(No system prompt saved)");
    const leftEl = document.getElementById("dr-left");
    if (leftRendered) {
      leftEl.innerHTML = `<div class="prose" style="font-size:13.5px">${S.md.renderMarkdownHtml(leftRaw)}</div>`;
      S.md.bindWikilinks(leftEl);
    } else {
      leftEl.innerHTML = `<pre class="raw-pre">${esc(leftRaw)}</pre>`;
    }

    let rightRaw = "";
    if (rightTab === "response") rightRaw = blob.raw_response || "(Empty response)";
    else if (rightTab === "reasoning") rightRaw = blob.reasoning_content || "(No reasoning_content on this call)";
    else rightRaw = blob.error_traceback || activeSpan.error || "(No error)";

    const rightEl = document.getElementById("dr-right");
    if (rightPretty && rightTab === "response") {
      const highlighted = syntaxHighlightJson(rightRaw);
      if (highlighted) {
        rightEl.innerHTML = `<pre class="raw-pre">${highlighted}</pre>`;
      } else {
        rightEl.innerHTML = `<div class="prose" style="font-size:13.5px">${S.md.renderMarkdownHtml(rightRaw)}</div>`;
        S.md.bindWikilinks(rightEl);
      }
    } else {
      rightEl.innerHTML = `<pre class="raw-pre">${esc(rightRaw)}</pre>`;
    }

    document.querySelectorAll("[data-left]").forEach(b => b.classList.toggle("active", b.dataset.left === leftTab));
    document.querySelectorAll("[data-right]").forEach(b => b.classList.toggle("active", b.dataset.right === rightTab));
    document.getElementById("toggle-left-render").classList.toggle("active", leftRendered);
    document.getElementById("toggle-right-pretty").classList.toggle("active", rightPretty);
  }

  function openTraceDrawer(spanId) {
    const sp = S.data.spans.find(s => s.span_id === spanId);
    if (!sp) return;
    activeSpan = sp;
    if (S.state.currentView === "traces") renderTraces();

    document.getElementById("dr-title").textContent = `${sp.op} / ${sp.stage} — ${sp.target || sp.span_id}`;
    document.getElementById("dr-pills").innerHTML = `
      <span class="mono">trace: ${esc(sp.trace_id)}</span>
      <span class="mono">span: ${esc(sp.span_id)}</span>
      <span class="mono">${esc(sp.provider)}/${esc(sp.model)}</span>
      <span class="mono">${(sp.latency_ms / 1000).toFixed(2)}s</span>
      <span class="mono">hit ${fmtNum(sp.cache_hit_tokens)} / miss ${fmtNum(sp.cache_miss_tokens)} / out ${fmtNum(sp.completion_tokens)}</span>
      <span class="mono" style="color:var(--accent)">${fmtCost(sp.est_cost_cny)}</span>
    `;

    const outs = sp.output_pages || [];
    const outEl = document.getElementById("dr-outputs");
    if (!outs.length) {
      outEl.style.display = "none";
    } else {
      outEl.style.display = "flex";
      outEl.innerHTML = `<span style="color:var(--ink-muted)">Generated Wiki Pages:</span>` + outs.map(op => {
        const stem = op.split("/").pop().replace(/\.md$/i, "");
        return `<span class="out-chip" data-slug="${esc(stem)}">→ ${esc(op)}</span>`;
      }).join("");
      outEl.querySelectorAll(".out-chip[data-slug]").forEach(ch => {
        ch.addEventListener("click", () => {
          closeTraceDrawer();
          S.router.switchView("wiki");
          S.router.navigateToPage(ch.dataset.slug);
        });
      });
    }

    renderDrawerPanes();
    document.getElementById("drawer-backdrop").classList.add("open");
    document.getElementById("trace-drawer").classList.add("open");
  }

  function closeTraceDrawer() {
    document.getElementById("drawer-backdrop").classList.remove("open");
    document.getElementById("trace-drawer").classList.remove("open");
  }

  function bind() {
    document.querySelectorAll("#trace-op-pills .filter-pill").forEach(b => {
      b.addEventListener("click", () => {
        document.querySelectorAll("#trace-op-pills .filter-pill").forEach(x => x.classList.remove("active"));
        b.classList.add("active");
        traceOp = b.dataset.op || "";
        renderTraces();
      });
    });
    document.getElementById("trace-status-sel").addEventListener("change", e => {
      traceStatus = e.target.value;
      renderTraces();
    });
    document.getElementById("trace-search").addEventListener("input", e => {
      traceKw = e.target.value.trim().toLowerCase();
      renderTraces();
    });

    document.getElementById("dr-close").addEventListener("click", closeTraceDrawer);
    document.getElementById("drawer-backdrop").addEventListener("click", closeTraceDrawer);
    document.querySelectorAll("[data-left]").forEach(b => b.addEventListener("click", () => {
      leftTab = b.dataset.left;
      renderDrawerPanes();
    }));
    document.querySelectorAll("[data-right]").forEach(b => b.addEventListener("click", () => {
      rightTab = b.dataset.right;
      renderDrawerPanes();
    }));
    document.getElementById("toggle-left-render").addEventListener("click", () => {
      leftRendered = !leftRendered;
      renderDrawerPanes();
    });
    document.getElementById("toggle-right-pretty").addEventListener("click", () => {
      rightPretty = !rightPretty;
      renderDrawerPanes();
    });
    document.getElementById("copy-left").addEventListener("click", () => {
      navigator.clipboard?.writeText(document.getElementById("dr-left").innerText);
    });
    document.getElementById("copy-right").addEventListener("click", () => {
      navigator.clipboard?.writeText(document.getElementById("dr-right").innerText);
    });
  }

  S.traces = { renderTraces, openTraceDrawer, closeTraceDrawer, bind };
})();
