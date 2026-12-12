(() => {
  "use strict";

  const S = window.Studio;
  const { esc, fmtNum, fmtCost, resolveSlug, domainInfo } = S.utils;

  let isOpen = false;
  let isWide = false;
  let fastMode = true;
  let scopeDomain = "all";
  let pinnedSlug = "";
  let streaming = false;
  let abortCtrl = null;
  let turns = []; // { id, question, answer, pages, retrievalMs, latencyMs, usage, cost, traceId, savedSlug, error }

  function renderScopeControls() {
    const domSel = document.getElementById("ask-domain-sel");
    if (domSel && domSel.options.length <= 1) {
      domSel.innerHTML = `<option value="all">全部领域</option>` +
        S.data.domains.map(d => `<option value="${esc(d.id)}">${esc(d.label)}</option>`).join("");
      domSel.value = scopeDomain;
    }

    const pinHost = document.getElementById("ask-pin-slot");
    if (!pinHost) return;
    const pinnedPage = pinnedSlug ? resolveSlug(pinnedSlug) : null;
    if (pinnedPage) {
      const info = domainInfo(pinnedPage.domain);
      pinHost.innerHTML = `<span class="ask-pin-chip" style="border-color:${info.color}55;background:${info.color}14;color:${info.color};">
        📌 <span class="ask-pin-text" title="${esc(pinnedPage.title)}">${esc(pinnedPage.title)}</span>
        <button class="ask-pin-clear" id="btn-ask-unpin" title="取消绑定当前页">✕</button>
      </span>`;
      document.getElementById("btn-ask-unpin")?.addEventListener("click", () => {
        pinnedSlug = "";
        renderScopeControls();
      });
    } else if (S.state.currentSlug) {
      const cur = resolveSlug(S.state.currentSlug);
      pinHost.innerHTML = cur
        ? `<button class="ask-pin-btn" id="btn-ask-pin-cur" title="将当前阅读页面固定为首要参考上下文">＋ 绑定当前页</button>`
        : "";
      document.getElementById("btn-ask-pin-cur")?.addEventListener("click", () => {
        pinnedSlug = cur.slug;
        renderScopeControls();
      });
    } else {
      pinHost.innerHTML = "";
    }
  }

  function renderTurnRetrievedBar(pages, retrievalMs, routeMode) {
    if (!pages || !pages.length) return "";
    const chips = pages.map(p => {
      const info = domainInfo(p.domain);
      return `<a class="ask-ref-chip" href="#/page/${encodeURIComponent(p.slug)}" data-ask-slug="${esc(p.slug)}" title="${esc(p.title)}">
        <span class="mini-dot" style="background:${info.color};"></span>
        <span>${esc(p.title.slice(0, 26))}${p.title.length > 26 ? "…" : ""}</span>
      </a>`;
    }).join("");
    const msTxt = retrievalMs != null ? `${retrievalMs}ms ` : "";
    const modeLbl = routeMode === "fts5" ? "SQLite BM25" : (routeMode || "hybrid");
    return `<div class="ask-retrieved">
      <div class="ask-retrieved-head">🔎 ${esc(msTxt)}召回 ${pages.length} 篇参考（${esc(modeLbl)}）</div>
      <div class="ask-ref-list">${chips}</div>
    </div>`;
  }

  function bindMessageLinks(container) {
    container.querySelectorAll("[data-ask-slug]").forEach(el => {
      el.addEventListener("click", e => {
        e.preventDefault();
        S.router.navigateToPage(el.dataset.askSlug);
      });
    });
    S.md.bindWikilinks(container);
  }

  function renderMessages() {
    const box = document.getElementById("ask-messages");
    if (!box) return;

    if (!turns.length) {
      const curPage = S.state.currentSlug ? resolveSlug(S.state.currentSlug) : null;
      const prompts = [
        curPage ? `总结《${curPage.title.slice(0, 24)}》的核心机制、关键取舍和适用边界` : null,
        "对比知识库中 AI Infra 训练/推理框架的核心架构取舍",
        "梳理 Agent Memory 检索与记忆巩固路线的核心演进与对比",
        "总结我项目里已经验证有效的关键决策（Active ADR）",
      ].filter(Boolean);

      box.innerHTML = `<div class="ask-empty">
        <div class="ask-empty-icon">✦</div>
        <div class="ask-empty-title">向你的个人研究知识库提问</div>
        <div class="ask-empty-sub">52ms 本地检索召回 + DeepSeek 实时流式解答，所有结论均带可点击 <code>[[引用]]</code>，点击直接在左侧打开原文对照。</div>
        <div class="ask-starter-list">
          ${prompts.map(q => `<button class="ask-starter-btn" data-starter="${esc(q)}">${esc(q)}</button>`).join("")}
        </div>
      </div>`;
      box.querySelectorAll("[data-starter]").forEach(btn => {
        btn.addEventListener("click", () => {
          const inp = document.getElementById("ask-input");
          if (inp) inp.value = btn.dataset.starter;
          submitQuestion();
        });
      });
      return;
    }

    box.innerHTML = turns.map((t, idx) => {
      const isLastStreaming = streaming && idx === turns.length - 1;
      const metaBits = [];
      if (t.latencyMs) metaBits.push(`${(t.latencyMs / 1000).toFixed(1)}s`);
      if (t.usage && t.usage.total_tokens) metaBits.push(`${fmtNum(t.usage.total_tokens)} tok`);
      if (t.cost != null && t.cost > 0) metaBits.push(fmtCost(t.cost));

      const bodyHtml = t.error
        ? `<div class="ask-error">✕ ${esc(t.error)}</div>`
        : (t.answer
            ? S.md.renderMarkdownHtml(t.answer)
            : `<div class="ask-thinking"><span class="radar-spinner sm"></span>正在检索并组织回答…</div>`);

      const saveBtn = t.savedSlug
        ? `<button class="ask-mini-btn saved" data-open-saved="${esc(t.savedSlug)}">✓ 打开已存笔记 →</button>`
        : `<button class="ask-mini-btn" data-save-turn="${idx}" ${isLastStreaming || !t.answer ? "disabled" : ""}>💾 存为笔记</button>`;

      return `<div class="ask-turn" data-turn-idx="${idx}">
        <div class="ask-q">${esc(t.question)}</div>
        <div class="ask-a">
          <div class="ask-ret-slot">${renderTurnRetrievedBar(t.pages, t.retrievalMs, t.routeMode)}</div>
          <div class="ask-prose prose" data-turn-body="${idx}">${bodyHtml}</div>
          ${!isLastStreaming && t.answer ? `
            <div class="ask-turn-foot">
              <span class="mono ask-turn-meta">${esc(metaBits.join(" · "))}</span>
              <div class="ask-turn-ops">
                ${saveBtn}
                <button class="ask-mini-btn" data-copy-turn="${idx}">复制</button>
              </div>
            </div>` : ""}
        </div>
      </div>`;
    }).join("");

    bindMessageLinks(box);
    box.querySelectorAll("[data-copy-turn]").forEach(btn => {
      btn.addEventListener("click", () => {
        const t = turns[Number(btn.dataset.copyTurn)];
        if (t && t.answer) {
          navigator.clipboard?.writeText(t.answer);
          S.radar.showToast("已复制 Markdown 回答");
        }
      });
    });
    box.querySelectorAll("[data-save-turn]").forEach(btn => {
      btn.addEventListener("click", () => saveTurnToNote(Number(btn.dataset.saveTurn), btn));
    });
    box.querySelectorAll("[data-open-saved]").forEach(btn => {
      btn.addEventListener("click", () => {
        location.hash = `#/page/${encodeURIComponent(btn.dataset.openSaved)}`;
        location.reload();
      });
    });
    box.scrollTop = box.scrollHeight;
  }

  async function saveTurnToNote(idx, btn) {
    const t = turns[idx];
    if (!t || !t.answer) return;
    btn.disabled = true;
    btn.textContent = "保存中…";
    try {
      const r = await fetch("/api/ask/save", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          question: t.question,
          answer: t.answer,
          page_slugs: (t.pages || []).map(p => p.slug),
          domain: scopeDomain === "all" ? "" : scopeDomain,
          trace_id: t.traceId || "",
        }),
      });
      const data = await r.json();
      if (!r.ok || !data.ok) {
        S.radar.showToast(`保存失败：${data.error || r.status}`);
        btn.disabled = false;
        btn.textContent = "💾 存为笔记";
        return;
      }
      t.savedSlug = data.slug;
      S.radar.showToast(`✓ 已存为笔记：${data.rel_path}`, 3600);
      renderMessages();
    } catch (err) {
      S.radar.showToast(`保存请求失败：${err}`);
      btn.disabled = false;
      btn.textContent = "💾 存为笔记";
    }
  }

  function setSendUi(running) {
    streaming = running;
    const sendBtn = document.getElementById("btn-ask-send");
    const stopBtn = document.getElementById("btn-ask-stop");
    if (sendBtn) sendBtn.style.display = running ? "none" : "inline-flex";
    if (stopBtn) stopBtn.style.display = running ? "inline-flex" : "none";
  }

  async function submitQuestion() {
    if (streaming) return;
    const inp = document.getElementById("ask-input");
    const question = (inp?.value || "").trim();
    if (!question) return;

    if (!S.state.interactiveMode) {
      S.radar.showToast("请通过 `wiki site serve` 启动本地服务后使用实时问答", 3800);
      return;
    }

    const history = [];
    turns.slice(-3).forEach(t => {
      if (t.question) history.push({ role: "user", content: t.question });
      if (t.answer) history.push({ role: "assistant", content: t.answer.slice(0, 700) });
    });

    const turn = {
      question,
      answer: "",
      pages: [],
      retrievalMs: null,
      routeMode: "",
      latencyMs: 0,
      usage: null,
      cost: 0,
      traceId: "",
      savedSlug: "",
      error: "",
    };
    turns.push(turn);
    const turnIdx = turns.length - 1;
    inp.value = "";
    inp.style.height = "";
    setSendUi(true);
    renderMessages();

    abortCtrl = new AbortController();
    let renderTick = 0;
    const box = document.getElementById("ask-messages");

    const flushBody = () => {
      const el = box?.querySelector(`[data-turn-body="${turnIdx}"]`);
      if (el) {
        el.innerHTML = S.md.renderMarkdownHtml(turn.answer);
        box.scrollTop = box.scrollHeight;
      }
    };

    try {
      const resp = await fetch("/api/ask", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          question,
          fast: fastMode,
          domain: scopeDomain === "all" ? "" : scopeDomain,
          focus_slug: pinnedSlug || "",
          history,
        }),
        signal: abortCtrl.signal,
      });

      if (!resp.ok || !resp.body) {
        const errData = await resp.json().catch(() => ({}));
        turn.error = errData.error || `HTTP ${resp.status}`;
        setSendUi(false);
        renderMessages();
        return;
      }

      const reader = resp.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buf = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const frames = buf.split("\n\n");
        buf = frames.pop() || "";

        for (const frame of frames) {
          let evName = "message";
          let dataLines = [];
          for (const line of frame.split("\n")) {
            if (line.startsWith("event:")) evName = line.slice(6).trim();
            else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
          }
          if (!dataLines.length) continue;
          let payload = {};
          try {
            payload = JSON.parse(dataLines.join("\n"));
          } catch (_) {
            continue;
          }

          if (evName === "retrieved") {
            turn.pages = payload.pages || [];
            turn.retrievalMs = payload.retrieval_ms;
            turn.routeMode = payload.route_mode || "";
            const retSlot = box?.querySelector(`.ask-turn[data-turn-idx="${turnIdx}"] .ask-ret-slot`);
            if (retSlot) {
              retSlot.innerHTML = renderTurnRetrievedBar(turn.pages, turn.retrievalMs, turn.routeMode);
              bindMessageLinks(retSlot);
            }
          } else if (evName === "chunk") {
            turn.answer += payload.delta || "";
            const now = Date.now();
            if (now - renderTick > 60) {
              renderTick = now;
              flushBody();
            }
          } else if (evName === "done") {
            if (payload.answer) turn.answer = payload.answer;
            if (payload.pages) turn.pages = payload.pages;
            turn.latencyMs = payload.latency_ms || 0;
            turn.usage = payload.usage || null;
            turn.cost = payload.est_cost_cny || 0;
            turn.traceId = payload.trace_id || "";
          } else if (evName === "error") {
            turn.error = payload.error || "回答生成失败";
          }
        }
      }
    } catch (err) {
      if (err.name === "AbortError") {
        if (!turn.answer) turn.error = "已手动停止生成";
      } else {
        turn.error = `连接中断：${err}`;
      }
    } finally {
      abortCtrl = null;
      setSendUi(false);
      renderMessages();
      const finalEl = box?.querySelector(`[data-turn-body="${turnIdx}"]`);
      if (finalEl && turn.answer) {
        await S.md.enhanceArticleDom(finalEl);
      }
    }
  }

  function openAskDrawer(opts = {}) {
    isOpen = true;
    if (opts.pinSlug) pinnedSlug = opts.pinSlug;
    const drawer = document.getElementById("ask-drawer");
    if (drawer) {
      drawer.classList.add("open");
      drawer.classList.toggle("wide", isWide);
    }
    renderScopeControls();
    renderMessages();
    setTimeout(() => document.getElementById("ask-input")?.focus(), 40);
  }

  function closeAskDrawer() {
    isOpen = false;
    document.getElementById("ask-drawer")?.classList.remove("open");
  }

  function toggleAskDrawer() {
    if (isOpen) closeAskDrawer();
    else openAskDrawer();
  }

  function bind() {
    document.getElementById("open-ask")?.addEventListener("click", toggleAskDrawer);
    document.getElementById("ask-close")?.addEventListener("click", closeAskDrawer);
    document.getElementById("ask-wide-toggle")?.addEventListener("click", () => {
      isWide = !isWide;
      document.getElementById("ask-drawer")?.classList.toggle("wide", isWide);
    });
    document.getElementById("ask-clear")?.addEventListener("click", () => {
      if (streaming && abortCtrl) abortCtrl.abort();
      turns = [];
      renderMessages();
    });
    document.querySelectorAll("#ask-mode-switch .ask-mode-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        fastMode = btn.dataset.fast === "1";
        document.querySelectorAll("#ask-mode-switch .ask-mode-btn").forEach(b => {
          b.classList.toggle("active", b === btn);
        });
      });
    });
    document.getElementById("ask-domain-sel")?.addEventListener("change", e => {
      scopeDomain = e.target.value || "all";
    });
    document.getElementById("btn-ask-send")?.addEventListener("click", submitQuestion);
    document.getElementById("btn-ask-stop")?.addEventListener("click", () => {
      if (abortCtrl) abortCtrl.abort();
    });
    const inp = document.getElementById("ask-input");
    if (inp) {
      inp.addEventListener("keydown", e => {
        if (e.key === "Enter" && !e.shiftKey) {
          e.preventDefault();
          submitQuestion();
        }
      });
    }
  }

  S.ask = { openAskDrawer, closeAskDrawer, toggleAskDrawer, renderScopeControls, bind };
})();
