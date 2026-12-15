(() => {
  "use strict";

  const S = window.Studio;
  const { esc, resolveSlug, updateRadarBadge } = S.utils;

  let radarCat = "all";
  let radarTier = "all";
  let radarDate = "all";
  let radarStatus = "pending";
  let radarKw = "";
  let radarLayout = localStorage.getItem("llm_wiki_radar_layout") || "split";
  let focusedId = "";

  let radarPollTimer = null;
  let wechatLiveRefreshTimer = null;
  let elapsedTimer = null;
  let toastTimer = null;

  let currentJob = null;
  let jobStartedClientMs = 0;
  let dockMinimized = false;
  let dockDismissedUpdatedAt = "";

  const radarSelected = new Set();
  const groupOpenState = new Map([
    ["inbox", true],
    ["featured", true],
    ["standard", true],
    ["longtail", false],
  ]);

  const RADAR_CAT_LABELS = {
    ai_infra: "AI Infra",
    agentic_rl: "Agentic RL",
    tech_blog: "Tech Blog",
    industry_news: "News",
    paper: "Paper",
    inbox: "Inbox",
  };

  const COMPILE_STEPS = [
    { key: "fetching", label: "1.抓取全文" },
    { key: "preparing", label: "2.关联召回" },
    { key: "compiling", label: "3.LLM编译" },
    { key: "indexing", label: "4.同步站点" },
  ];

  const STAGE_SHORT = {
    queued: "排队中",
    fetching: "抓取全文",
    preparing: "召回关联",
    compiling: "LLM编译",
    indexing: "更新站点",
    done: "已完成",
    error: "出错",
  };

  function isInboxOrigin(it) {
    return ["inbox", "gdocs", "chat"].includes(it.origin) || it.category === "inbox";
  }

  function formatElapsed(sec) {
    const s = Math.max(0, Math.floor(Number(sec || 0)));
    if (s < 60) return `${s}s`;
    const m = Math.floor(s / 60);
    return `${m}m${String(s % 60).padStart(2, "0")}s`;
  }

  function currentElapsedSec() {
    if (!currentJob) return 0;
    if (currentJob.status === "running" && jobStartedClientMs > 0) {
      return Math.max(Number(currentJob.elapsed_sec || 0), (Date.now() - jobStartedClientMs) / 1000);
    }
    return Number(currentJob.elapsed_sec || 0);
  }

  function isItemActivelyCompiling(id) {
    if (!currentJob || currentJob.status !== "running") return false;
    if (Array.isArray(currentJob.item_ids) && currentJob.item_ids.includes(id)) return true;
    return Boolean(currentJob.item_states && currentJob.item_states[id]);
  }

  function getItemCompileState(id) {
    if (!currentJob) return null;
    if (currentJob.item_states && currentJob.item_states[id]) {
      return currentJob.item_states[id];
    }
    if (Array.isArray(currentJob.item_ids) && currentJob.item_ids.includes(id)) {
      return {
        id,
        stage: currentJob.stage || "fetching",
        step_index: currentJob.step_index || 1,
        step_total: currentJob.step_total || 4,
        message: currentJob.message || "编译中…",
      };
    }
    return null;
  }

  function showToast(msg, durationMs = 3000) {
    const el = document.getElementById("studio-toast");
    if (!el) return;
    el.textContent = msg;
    el.classList.add("show");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("show"), durationMs);
  }

  function pulseDockAttention() {
    const dock = document.getElementById("floating-job-dock");
    if (!dock) return;
    dockMinimized = false;
    dock.classList.remove("minimized", "attention");
    void dock.offsetWidth;
    dock.classList.add("attention");
  }

  function renderStepperHtml(stage, stepIndex, message, status) {
    const elapsedTxt = formatElapsed(currentElapsedSec());
    const effectiveStep = status === "done" ? 5 : Math.max(1, Number(stepIndex || 1));
    const cls = status === "done" ? "done" : (status === "error" ? "error" : "");
    const titlePrefix = status === "done"
      ? "✓ "
      : (status === "error" ? "✕ " : `<span class="radar-spinner sm"></span>`);

    const nodes = COMPILE_STEPS.map((st, idx) => {
      const n = idx + 1;
      let nCls = "";
      if (status === "done" || n < effectiveStep) nCls = "done";
      else if (n === effectiveStep) nCls = status === "error" ? "error" : "active";
      return `<div class="step-node ${nCls}">
        <div class="step-bar"></div>
        <div class="step-label">${esc(st.label)}</div>
      </div>`;
    }).join("");

    return `<div class="compile-stepper ${cls}">
      <div class="stepper-top">
        <span style="display:flex;align-items:center;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
          ${titlePrefix}${esc(message || STAGE_SHORT[stage] || "编译中…")}
        </span>
        <span class="stepper-elapsed" data-job-elapsed>${elapsedTxt}</span>
      </div>
      <div class="stepper-steps">${nodes}</div>
    </div>`;
  }

  function startElapsedTicker() {
    if (elapsedTimer) clearInterval(elapsedTimer);
    elapsedTimer = setInterval(() => {
      if (!currentJob || currentJob.status !== "running") {
        clearInterval(elapsedTimer);
        elapsedTimer = null;
        return;
      }
      const txt = formatElapsed(currentElapsedSec());
      document.querySelectorAll("[data-job-elapsed]").forEach(el => {
        el.textContent = txt;
      });
    }, 1000);
  }

  function syncJobClock(job) {
    if (!job) return;
    if (job.status === "running") {
      const serverElapsed = Number(job.elapsed_sec || 0);
      const inferredStart = Date.now() - serverElapsed * 1000;
      if (!jobStartedClientMs || Math.abs(inferredStart - jobStartedClientMs) > 3500) {
        jobStartedClientMs = inferredStart;
      }
      startElapsedTicker();
    } else if (elapsedTimer) {
      clearInterval(elapsedTimer);
      elapsedTimer = null;
    }
  }

  function renderFloatingDock() {
    const dock = document.getElementById("floating-job-dock");
    if (!dock) return;
    if (!currentJob || currentJob.status === "idle") {
      dock.className = "floating-job-dock";
      dock.innerHTML = "";
      return;
    }
    if (currentJob.status !== "running" && dockDismissedUpdatedAt && dockDismissedUpdatedAt === currentJob.updated_at) {
      dock.className = "floating-job-dock";
      return;
    }

    const st = currentJob.status;
    const isPromote = currentJob.kind === "promote";
    const elapsedTxt = formatElapsed(currentElapsedSec());
    const iconHtml = st === "running"
      ? `<span class="radar-spinner sm"></span>`
      : (st === "done" ? `<span style="color:var(--sage);">✓</span>` : `<span style="color:var(--rust);">✕</span>`);
    const headTitle = st === "running"
      ? (isPromote
          ? (currentJob.total > 1 ? `批量编译中 (${currentJob.current}/${currentJob.total})` : "正在编译入库")
          : (currentJob.kind === "fetch" ? "抓取今日雷达" : "后台任务运行中"))
      : (st === "done" ? "任务已完成" : "任务出错");

    const stepIdx = Number(currentJob.step_index || (st === "running" ? 1 : 4));
    const stepperSection = isPromote
      ? `<div class="stepper-steps" style="margin-bottom:8px;">
          ${COMPILE_STEPS.map((s, i) => {
            const n = i + 1;
            const c = st === "done" || n < stepIdx ? "done" : (n === stepIdx ? (st === "error" ? "error" : "active") : "");
            return `<div class="step-node ${c}"><div class="step-bar"></div><div class="step-label">${esc(s.label)}</div></div>`;
          }).join("")}
        </div>`
      : "";

    const itemEntries = Object.values(currentJob.item_states || {});
    const multiItemsHtml = itemEntries.length > 1
      ? `<div class="dock-item-list">
          ${itemEntries.map(it => {
            const sc = it.stage === "done" ? "done" : (it.stage === "error" ? "error" : "");
            return `<div class="dock-item-row">
              <span class="dock-item-name" title="${esc(it.title)}">${esc(it.title)}</span>
              <span class="dock-item-stage ${sc}">${esc(STAGE_SHORT[it.stage] || it.stage)}</span>
            </div>`;
          }).join("")}
        </div>`
      : "";

    const okResults = (currentJob.results || []).filter(r => r.ok && r.slug);
    const actionsHtml = st !== "running"
      ? `<div class="dock-actions">
          ${okResults.slice(0, 3).map(r =>
            `<button class="studio-btn primary" style="padding:4px 10px;font-size:12px;" data-dock-jump="${esc(r.slug)}">打开 ${esc(r.slug.slice(0, 28))} →</button>`
          ).join("")}
          ${st === "done"
            ? `<button class="studio-btn" style="padding:4px 10px;font-size:12px;" id="btn-dock-reload">刷新站点数据</button>`
            : ""}
        </div>`
      : "";

    dock.className = `floating-job-dock show ${st} ${dockMinimized ? "minimized" : ""}`;
    dock.innerHTML = `
      <div class="dock-head">
        <div class="dock-title">
          ${iconHtml}
          <span class="dock-title-text">${esc(headTitle)}</span>
        </div>
        <div class="dock-head-right">
          <span class="dock-elapsed" data-job-elapsed>${elapsedTxt}</span>
          <button class="dock-icon-btn" id="btn-dock-min" title="${dockMinimized ? "展开" : "收起"}">${dockMinimized ? "▴" : "▾"}</button>
          ${st !== "running" ? `<button class="dock-icon-btn" id="btn-dock-close" title="关闭">✕</button>` : ""}
        </div>
      </div>
      <div class="dock-body">
        <div class="dock-msg">${esc(currentJob.message || "")}</div>
        ${stepperSection}
        ${multiItemsHtml}
        ${actionsHtml}
      </div>
    `;

    document.getElementById("btn-dock-min")?.addEventListener("click", () => {
      dockMinimized = !dockMinimized;
      dock.classList.toggle("minimized", dockMinimized);
      const b = document.getElementById("btn-dock-min");
      if (b) b.textContent = dockMinimized ? "▴" : "▾";
    });
    document.getElementById("btn-dock-close")?.addEventListener("click", () => {
      dockDismissedUpdatedAt = currentJob?.updated_at || String(Date.now());
      dock.className = "floating-job-dock";
    });
    dock.querySelectorAll("[data-dock-jump]").forEach(btn => {
      btn.addEventListener("click", () => {
        location.hash = `#/page/${encodeURIComponent(btn.dataset.dockJump)}`;
        location.reload();
      });
    });
    document.getElementById("btn-dock-reload")?.addEventListener("click", () => {
      location.reload();
    });
  }

  function applyJobSnapshot(job) {
    if (!job) return;
    const prevRunning = currentJob?.status === "running";
    if (job.status === "running") {
      dockDismissedUpdatedAt = "";
    }
    currentJob = job;
    S.state.activeJob = job;
    syncJobClock(job);
    renderFloatingDock();
    updateRadarActionButtons();

    if (S.state.currentView === "radar") {
      if (job.status === "running") {
        syncLiveCompileIndicators();
      } else if (prevRunning) {
        renderRadar();
      }
    }
  }

  function populateRadarDates() {
    const sel = document.getElementById("radar-date-sel");
    if (!sel) return;
    const prev = sel.value || "all";
    const dates = [...new Set(S.data.radarItems.map(x => x.date).filter(Boolean))].sort().reverse();
    sel.innerHTML = `<option value="all">日期：最近 (${dates.length}天)</option>` +
      dates.map(d => `<option value="${esc(d)}">${esc(d)}</option>`).join("");
    sel.value = dates.includes(prev) ? prev : "all";
    radarDate = sel.value;
  }

  function baseScopedItems() {
    return S.data.radarItems.filter(it => {
      if (radarDate !== "all" && it.date !== radarDate) return false;
      if (radarStatus !== "all" && it.status !== radarStatus) return false;
      if (radarTier === "featured" && !isInboxOrigin(it) && Number(it.score || 0) < 7.5) return false;
      if (radarTier === "industry_high" && it.industry_signal !== "high") return false;
      if (radarKw) {
        const hay = [
          it.title,
          it.summary_zh,
          it.why_it_matters,
          it.source_name,
          (it.tags || []).join(" "),
          it.url,
          it.primary_url,
        ].join(" ").toLowerCase();
        if (!hay.includes(radarKw)) return false;
      }
      return true;
    });
  }

  function filteredRadarItems() {
    const scoped = baseScopedItems();
    if (radarCat === "all") return scoped;
    if (radarCat === "inbox") return scoped.filter(isInboxOrigin);
    return scoped.filter(it => it.category === radarCat);
  }

  function updateRadarStatsAndPills() {
    const allItems = S.data.radarItems;
    const pending = allItems.filter(x => x.status === "pending");
    const hotCnt = pending.filter(x => Number(x.score || 0) >= 8.0 && !isInboxOrigin(x)).length;
    const inboxCnt = pending.filter(isInboxOrigin).length;
    const latestDate = [...new Set(allItems.map(x => x.date).filter(Boolean))].sort().reverse()[0] || "";
    const todayCnt = latestDate ? pending.filter(x => x.date === latestDate).length : 0;

    const kpiEl = document.getElementById("radar-kpi-strip");
    if (kpiEl) {
      kpiEl.innerHTML = `
        <span class="radar-kpi-pill">待审 <strong>${pending.length}</strong></span>
        <span class="radar-kpi-pill hot">🔥 精选≥8.0 <strong>${hotCnt}</strong></span>
        ${inboxCnt > 0 ? `<span class="radar-kpi-pill inbox">📥 投喂 <strong>${inboxCnt}</strong></span>` : ""}
        ${todayCnt > 0 ? `<span class="radar-kpi-pill">今日 <strong>+${todayCnt}</strong></span>` : ""}
      `;
    }

    const scoped = baseScopedItems();
    const catCounts = {
      all: scoped.length,
      inbox: scoped.filter(isInboxOrigin).length,
      ai_infra: scoped.filter(x => x.category === "ai_infra").length,
      agentic_rl: scoped.filter(x => x.category === "agentic_rl").length,
      paper: scoped.filter(x => x.category === "paper").length,
      tech_blog: scoped.filter(x => x.category === "tech_blog").length,
      industry_news: scoped.filter(x => x.category === "industry_news").length,
    };
    document.querySelectorAll("[data-cat-cnt]").forEach(el => {
      const k = el.dataset.catCnt;
      const n = catCounts[k] || 0;
      el.textContent = n > 0 ? String(n) : "";
    });
  }

  function updateRadarActionButtons() {
    const cnt = radarSelected.size;
    const { interactiveMode, hasWechatSession, wechatListening, gitSyncEnabled, gitSyncWatching } = S.state;
    const running = currentJob?.status === "running";

    const promoteBtn = document.getElementById("btn-radar-promote");
    const dismissBtn = document.getElementById("btn-radar-dismiss");
    const fetchBtn = document.getElementById("btn-radar-fetch");
    const wechatBtn = document.getElementById("btn-pull-wechat");
    const gdocBtn = document.getElementById("btn-pull-gdoc");
    const gitBtn = document.getElementById("btn-sync-git");
    const inboxBtn = document.getElementById("btn-toggle-inbox");

    if (running && currentJob?.kind === "promote") {
      promoteBtn.innerHTML = `<span class="radar-spinner sm light"></span>编译中…`;
      promoteBtn.disabled = true;
    } else {
      promoteBtn.textContent = `编译选中 (${cnt})`;
      promoteBtn.disabled = !interactiveMode || cnt === 0 || running;
    }

    fetchBtn.disabled = !interactiveMode || running;
    wechatBtn.disabled = !interactiveMode || !hasWechatSession;
    if (wechatListening) {
      wechatBtn.textContent = "● 微信监听中";
      wechatBtn.style.borderColor = "var(--sage)";
      wechatBtn.style.color = "var(--sage)";
      wechatBtn.title = "微信 ClawBot 正在后台实时长轮询，手机转发后几秒内自动出现";
    } else {
      wechatBtn.textContent = "↓ 同步微信";
      wechatBtn.title = hasWechatSession ? "拉取微信 ClawBot 未读转发与截图" : "请先运行 uv run wiki wechat login 扫码绑定";
    }
    gdocBtn.disabled = !interactiveMode || running;
    if (gitBtn) {
      gitBtn.disabled = !interactiveMode || !gitSyncEnabled || running;
      if (gitSyncWatching) {
        gitBtn.textContent = "⇄ GitHub 自动同步";
        gitBtn.style.borderColor = "var(--accent)";
        gitBtn.style.color = "var(--accent)";
        gitBtn.title = "后台已开启私有 GitHub 双向自动同步（点击立即同步一次）";
      } else {
        gitBtn.textContent = "⇄ 同步 GitHub";
        gitBtn.title = gitSyncEnabled
          ? "立即与私有 GitHub 双向同步（拉取 inbox/drops 并推送最新 Wiki）"
          : "运行 uv run wiki sync setup --remote-url <私有仓库URL> 开启 Muse 双向同步";
      }
    }
    inboxBtn.disabled = !interactiveMode;
    dismissBtn.disabled = !interactiveMode || cnt === 0;
  }

  function groupRadarItems(rows) {
    const useTiers = (radarStatus === "pending" || radarStatus === "all") && radarCat !== "inbox";
    if (!useTiers) {
      return [{
        key: "flat",
        title: radarStatus === "ingested" ? "✓ 已入库条目" : (radarStatus === "dismissed" ? "已忽略条目" : "筛选结果"),
        tierCls: "",
        items: rows,
        defaultOpen: true,
        canBulkDismiss: false,
      }];
    }

    const inbox = [];
    const featured = [];
    const standard = [];
    const longtail = [];
    rows.forEach(it => {
      const sc = Number(it.score || 0);
      if (isInboxOrigin(it)) inbox.push(it);
      else if (sc >= 8.0) featured.push(it);
      else if (sc >= 6.5) standard.push(it);
      else longtail.push(it);
    });

    const groups = [];
    if (inbox.length) {
      groups.push({
        key: "inbox",
        title: "📥 主动投喂（微信 / Google 文档 / 手动）",
        tierCls: "tier-inbox",
        items: inbox,
        defaultOpen: true,
        canBulkDismiss: false,
      });
    }
    if (featured.length) {
      groups.push({
        key: "featured",
        title: "🔥 今日精选（≥ 8.0）",
        tierCls: "tier-featured",
        items: featured,
        defaultOpen: true,
        canBulkDismiss: false,
      });
    }
    if (standard.length) {
      groups.push({
        key: "standard",
        title: "📋 常规候选（6.5 – 7.9）",
        tierCls: "",
        items: standard,
        defaultOpen: true,
        canBulkDismiss: false,
      });
    }
    if (longtail.length) {
      const onlyLongtail = groups.length === 0;
      groups.push({
        key: "longtail",
        title: "🌫 长尾弱信号（< 6.5）",
        tierCls: "",
        hint: "默认折叠降噪",
        items: longtail,
        defaultOpen: onlyLongtail,
        canBulkDismiss: S.state.interactiveMode && radarStatus === "pending",
      });
    }
    return groups;
  }

  function isGroupOpen(g) {
    if (radarKw) return true;
    if (g.key === "flat") return true;
    if (g.key === "longtail" && g.defaultOpen) return true;
    if (groupOpenState.has(g.key)) return Boolean(groupOpenState.get(g.key));
    return g.defaultOpen;
  }

  function scoreClass(val) {
    const n = Number(val || 0);
    if (n >= 8.5) return "hot";
    if (n >= 7.5) return "high";
    if (n >= 6.5) return "mid";
    return "";
  }

  function renderCompactRowHtml(it) {
    const checked = radarSelected.has(it.id);
    const active = it.id === focusedId;
    const compiling = isItemActivelyCompiling(it.id);
    const cst = compiling ? getItemCompileState(it.id) : null;
    const scoreVal = Number(it.score || 0);
    const scoreCls = scoreClass(scoreVal);
    const scoreTxt = scoreVal > 0 ? scoreVal.toFixed(1) : "NEW";
    const snippet = (it.summary_zh || it.why_it_matters || it.raw_snippet || "").replace(/\s+/g, " ").trim();
    const { interactiveMode } = S.state;

    let opsHtml = "";
    if (compiling) {
      const stgLbl = STAGE_SHORT[cst?.stage] || "编译中";
      opsHtml = `<span class="row-op-btn" style="border-color:var(--ochre);color:var(--ochre);background:var(--surface);cursor:default;">
        <span class="radar-spinner sm"></span>${esc(stgLbl)}
      </span>`;
    } else if (it.status === "ingested" && it.ingested_slug) {
      opsHtml = `<button class="row-op-btn ingested-btn" data-open-slug="${esc(it.ingested_slug)}">打开 Wiki →</button>`;
    } else if (it.status === "dismissed" && interactiveMode) {
      opsHtml = `<button class="row-op-btn" data-restore-id="${esc(it.id)}">恢复</button>`;
    } else if (interactiveMode) {
      opsHtml = `<button class="row-op-btn primary" data-promote-one="${esc(it.id)}" title="编译入正式 Wiki (C)">⚡ 编译</button>
                 <button class="row-op-btn dismiss" data-dismiss-one="${esc(it.id)}" title="忽略此条 (E)">✕</button>`;
    }

    const pct = cst ? Math.min(100, Math.max(15, Math.round((Number(cst.step_index || 1) / Number(cst.step_total || 4)) * 100))) : 25;
    const compileStrip = compiling
      ? `<div class="row-compile-strip" data-row-compile="${esc(it.id)}">
           <div class="row-compile-bar"><div class="row-compile-fill" style="width:${pct}%"></div></div>
           <span>${esc(cst?.message || "正在编译…")}</span>
           <span class="mono" style="margin-left:auto;" data-job-elapsed>${formatElapsed(currentElapsedSec())}</span>
         </div>`
      : "";

    const originTag = isInboxOrigin(it)
      ? `<span class="radar-cat origin-${esc(it.origin)}">${esc(it.origin === "gdocs" ? "GDocs" : (it.origin === "chat" ? "微信" : "Inbox"))}</span>`
      : "";
    const sigDot = it.industry_signal === "high"
      ? `<span style="color:var(--ochre);font-weight:600;" title="工业界强信号">★</span>`
      : "";

    return `<div class="radar-row ${active ? "active" : ""} ${checked ? "selected" : ""} ${esc(it.status)} ${compiling ? "is-compiling" : ""}" data-id="${esc(it.id)}">
      <input type="checkbox" class="radar-check" data-check-id="${esc(it.id)}" ${checked ? "checked" : ""} ${it.status === "ingested" ? "disabled" : ""} />
      <div class="radar-row-main">
        <div class="radar-row-top">
          <span class="radar-score ${scoreCls}">${scoreTxt}</span>
          ${sigDot}
          ${originTag}
          <span class="radar-row-title" title="${esc(it.title)}">${esc(it.title)}</span>
          <div class="radar-row-ops">${opsHtml}</div>
        </div>
        <div class="radar-row-sub">
          <span class="radar-cat">${esc(RADAR_CAT_LABELS[it.category] || it.category)}</span>
          <span>${esc(it.source_name || it.origin)}</span>
          <span class="mono" style="font-size:11px;">${esc((it.published || it.date || "").slice(5))}</span>
          ${snippet ? `<span class="radar-row-snippet">${esc(snippet)}</span>` : ""}
        </div>
        ${compileStrip}
      </div>
    </div>`;
  }

  function renderFullCardHtml(it) {
    const checked = radarSelected.has(it.id);
    const compiling = isItemActivelyCompiling(it.id);
    const cst = compiling ? getItemCompileState(it.id) : null;
    const scoreVal = Number(it.score || 0);
    const scoreCls = scoreClass(scoreVal);
    const scoreTxt = scoreVal > 0 ? scoreVal.toFixed(1) : "NEW";
    const targetUrl = it.primary_url || it.url || "";
    const hasResolvedPrimary = it.primary_url && it.url && it.primary_url !== it.url;
    const { interactiveMode } = S.state;

    const sigBadge = it.industry_signal === "high"
      ? `<span class="radar-cat sig-high">工业界强信号</span>`
      : (it.industry_signal === "low" ? `<span class="radar-cat">偏学术</span>` : "");
    const originBadge = it.origin && it.origin !== "radar"
      ? `<span class="radar-cat origin-${esc(it.origin)}">${esc(it.origin === "gdocs" ? "Google Docs" : (it.origin === "chat" ? "微信" : it.origin.toUpperCase()))}</span>`
      : "";
    const relPills = (it.related_slugs || []).map(s => {
      const found = resolveSlug(s);
      return `<a class="radar-rel-pill" data-slug="${esc(found ? found.slug : s)}">[[${esc(found ? found.title : s)}]]</a>`;
    }).join("");

    let statusControls = "";
    if (compiling) {
      statusControls = `<button class="studio-btn" disabled style="border-color:var(--ochre);color:var(--ochre);"><span class="radar-spinner sm"></span>编译中 <span data-job-elapsed>${formatElapsed(currentElapsedSec())}</span></button>`;
    } else if (it.status === "ingested" && it.ingested_slug) {
      statusControls = `<button class="studio-btn" data-open-slug="${esc(it.ingested_slug)}" style="border-color:var(--sage);color:var(--sage);">打开 Wiki 页 →</button>`;
    } else if (it.status === "dismissed" && interactiveMode) {
      statusControls = `<button class="studio-btn" data-restore-id="${esc(it.id)}">恢复待审</button>`;
    } else if (interactiveMode) {
      statusControls = `<button class="studio-btn primary" data-promote-one="${esc(it.id)}">⚡ 单独编译</button>
                        <button class="studio-btn" data-dismiss-one="${esc(it.id)}">忽略</button>`;
    }

    return `<div class="radar-card ${checked ? "selected" : ""} ${esc(it.status)} ${compiling ? "is-compiling" : ""}" data-id="${esc(it.id)}">
      <input type="checkbox" class="radar-check" data-check-id="${esc(it.id)}" ${checked ? "checked" : ""} ${it.status === "ingested" ? "disabled" : ""} />
      <div class="radar-card-body">
        ${compiling ? renderStepperHtml(cst?.stage || "fetching", cst?.step_index || 1, cst?.message || "正在编译…", "running") : ""}
        <div class="radar-card-head">
          <span class="radar-score ${scoreCls}">${scoreTxt}</span>
          <span class="radar-cat">${esc(RADAR_CAT_LABELS[it.category] || it.category)}</span>
          ${sigBadge}
          ${originBadge}
          ${it.status === "ingested" ? `<span class="radar-cat" style="background:var(--sage-soft);color:var(--sage);border-color:transparent;">✓ 已入库</span>` : ""}
          ${it.status === "error" ? `<span class="radar-cat" style="background:var(--rust-soft);color:var(--rust);border-color:transparent;">出错: ${esc(it.error_msg || "")}</span>` : ""}
        </div>
        ${targetUrl
          ? `<a class="radar-title" href="${esc(targetUrl)}" target="_blank" rel="noopener">${esc(it.title)}</a>`
          : `<div class="radar-title">${esc(it.title)}</div>`}
        ${it.summary_zh
          ? `<p class="radar-summary">${esc(it.summary_zh)}</p>`
          : (it.raw_snippet ? `<p class="radar-summary" style="color:var(--ink-muted);">${esc(it.raw_snippet.slice(0, 220))}</p>` : "")}
        ${it.why_it_matters ? `<div class="radar-why">工程/行业价值：${esc(it.why_it_matters)}</div>` : ""}
        ${hasResolvedPrimary ? `<div class="radar-provenance">一手溯源：<a href="${esc(it.primary_url)}" target="_blank" rel="noopener" style="color:var(--sage);">${esc(it.primary_url)}</a> <span style="color:var(--ink-faint);">（原入口：${esc(it.url.length > 64 ? it.url.slice(0, 64) + "…" : it.url)}）</span></div>` : ""}
        <div class="radar-footer">
          <div class="radar-meta">
            <span>${esc(it.source_name || it.origin)}</span>
            <span>${esc(it.published || it.date)}</span>
            ${(it.tags || []).slice(0, 4).map(t => `<span class="tag">#${esc(t)}</span>`).join("")}
            ${relPills}
          </div>
          <div style="display:flex;gap:6px;align-items:center;">${statusControls}</div>
        </div>
      </div>
    </div>`;
  }

  function renderDetailPane(item) {
    const pane = document.getElementById("radar-detail-pane");
    if (!pane) return;
    if (!item) {
      pane.innerHTML = `<div style="padding:48px 24px;text-align:center;color:var(--ink-muted);font-size:13px;">
        选择左侧任意一条候选，即可在此查看完整摘要、工程价值与一手溯源。
      </div>`;
      return;
    }

    const { interactiveMode } = S.state;
    const compiling = isItemActivelyCompiling(item.id);
    const cst = getItemCompileState(item.id);
    const scoreVal = Number(item.score || 0);
    const scoreCls = scoreClass(scoreVal);
    const scoreTxt = scoreVal > 0 ? scoreVal.toFixed(1) : "NEW";
    const targetUrl = item.primary_url || item.url || "";
    const hasResolvedPrimary = item.primary_url && item.url && item.primary_url !== item.url;

    const sigBadge = item.industry_signal === "high"
      ? `<span class="radar-cat sig-high">🏭 工业界强信号</span>`
      : (item.industry_signal === "low" ? `<span class="radar-cat">偏学术</span>` : "");
    const originBadge = item.origin && item.origin !== "radar"
      ? `<span class="radar-cat origin-${esc(item.origin)}">${esc(item.origin === "gdocs" ? "Google Docs 投喂" : (item.origin === "chat" ? "微信 ClawBot" : item.origin.toUpperCase()))}</span>`
      : "";
    const relPills = (item.related_slugs || []).map(s => {
      const found = resolveSlug(s);
      return `<a class="radar-rel-pill" data-slug="${esc(found ? found.slug : s)}">[[${esc(found ? found.title : s)}]]</a>`;
    }).join("");

    let stepperBlock = "";
    if (compiling) {
      stepperBlock = renderStepperHtml(cst?.stage || "fetching", cst?.step_index || 1, cst?.message || "正在编译…", "running");
    } else if (cst && cst.stage === "done" && currentJob?.status === "done") {
      stepperBlock = renderStepperHtml("done", 4, "已编译入正式 Wiki", "done");
    } else if (item.status === "error" && item.error_msg) {
      stepperBlock = `<div class="compile-stepper error"><div class="stepper-top" style="margin-bottom:0;"><span>✕ 上次编译出错：${esc(item.error_msg)}</span></div></div>`;
    }

    let primaryAction = "";
    if (compiling) {
      primaryAction = `<button class="studio-btn primary" disabled style="background:var(--ochre);border-color:var(--ochre);">
        <span class="radar-spinner sm light"></span>编译中 <span data-job-elapsed>${formatElapsed(currentElapsedSec())}</span>
      </button>`;
    } else if (item.status === "ingested" && item.ingested_slug) {
      primaryAction = `<button class="studio-btn primary" data-open-slug="${esc(item.ingested_slug)}" style="background:var(--sage);border-color:var(--sage);">✓ 打开 Wiki 页 →</button>`;
    } else if (item.status === "dismissed" && interactiveMode) {
      primaryAction = `<button class="studio-btn primary" data-restore-id="${esc(item.id)}">恢复为待审</button>`;
    } else if (interactiveMode) {
      primaryAction = `<button class="studio-btn primary" data-promote-one="${esc(item.id)}">⚡ 编译入正式 Wiki</button>`;
    }

    const secondaryDismiss = (interactiveMode && item.status === "pending" && !compiling)
      ? `<button class="studio-btn" data-dismiss-one="${esc(item.id)}">✕ 忽略</button>`
      : "";

    pane.innerHTML = `
      <div class="radar-detail-scroll">
        <div id="detail-stepper-slot">${stepperBlock}</div>
        <div class="radar-detail-head">
          <span class="radar-score ${scoreCls}">${scoreTxt}</span>
          <span class="radar-cat">${esc(RADAR_CAT_LABELS[item.category] || item.category)}</span>
          ${sigBadge}
          ${originBadge}
          ${item.status === "ingested" ? `<span class="radar-cat" style="background:var(--sage-soft);color:var(--sage);border-color:transparent;">✓ 已入库</span>` : ""}
        </div>

        ${targetUrl
          ? `<a class="radar-detail-title" href="${esc(targetUrl)}" target="_blank" rel="noopener">${esc(item.title)}</a>`
          : `<h2 class="radar-detail-title">${esc(item.title)}</h2>`}

        <div class="radar-meta" style="margin-bottom:12px;">
          <span>${esc(item.source_name || item.origin)}</span>
          <span>·</span>
          <span class="mono">${esc(item.published || item.date)}</span>
          ${(item.tags || []).map(t => `<span class="tag">#${esc(t)}</span>`).join("")}
        </div>

        <div class="radar-detail-section-label">核心摘要</div>
        <p class="radar-detail-summary">${esc(item.summary_zh || item.raw_snippet || "（暂无摘要，点击打开原文查看）")}</p>

        ${item.why_it_matters ? `
          <div class="radar-detail-section-label">工程 / 行业价值</div>
          <div class="radar-detail-why">${esc(item.why_it_matters)}</div>
        ` : ""}

        ${targetUrl ? `
          <div class="radar-detail-section-label">${hasResolvedPrimary ? "一手溯源 & 原入口" : "原始链接"}</div>
          <div class="radar-detail-provenance">
            <div><strong>一手：</strong><a href="${esc(targetUrl)}" target="_blank" rel="noopener">${esc(targetUrl)}</a></div>
            ${hasResolvedPrimary ? `<div style="margin-top:4px;color:var(--ink-muted);"><strong>原入口：</strong><a href="${esc(item.url)}" target="_blank" rel="noopener" style="color:var(--ink-muted);">${esc(item.url.length > 78 ? item.url.slice(0, 78) + "…" : item.url)}</a></div>` : ""}
          </div>
        ` : ""}

        ${relPills ? `
          <div class="radar-detail-section-label">库内关联笔记</div>
          <div style="display:flex;flex-wrap:wrap;gap:6px;">${relPills}</div>
        ` : ""}
      </div>

      <div class="radar-detail-footer">
        <div class="radar-detail-actions">
          ${primaryAction}
          ${targetUrl ? `<a class="studio-btn" href="${esc(targetUrl)}" target="_blank" rel="noopener" style="text-decoration:none;">打开原文 ↗</a>` : ""}
          ${secondaryDismiss}
        </div>
        <div class="radar-kbd-hint">
          <span><span class="kbd">J</span>/<span class="kbd">K</span> 切条</span>
          <span><span class="kbd">C</span> 编译</span>
          <span><span class="kbd">E</span> 忽略</span>
          <span><span class="kbd">O</span> 原文</span>
          <span><span class="kbd">Space</span> 多选</span>
        </div>
      </div>
    `;

    pane.querySelectorAll(".radar-rel-pill[data-slug]").forEach(el => {
      el.addEventListener("click", e => { e.preventDefault(); S.router.navigateToPage(el.dataset.slug); });
    });
    pane.querySelectorAll("[data-open-slug]").forEach(btn => {
      btn.addEventListener("click", () => S.router.navigateToPage(btn.dataset.openSlug));
    });
    pane.querySelectorAll("[data-promote-one]").forEach(btn => {
      btn.addEventListener("click", () => triggerRadarPromote([btn.dataset.promoteOne]));
    });
    pane.querySelectorAll("[data-dismiss-one]").forEach(btn => {
      btn.addEventListener("click", () => triggerRadarDismiss([btn.dataset.dismissOne], { advanceFocus: true }));
    });
    pane.querySelectorAll("[data-restore-id]").forEach(btn => {
      btn.addEventListener("click", () => triggerRadarRestore([btn.dataset.restoreId]));
    });
  }

  function syncLiveCompileIndicators() {
    if (!currentJob) return;
    const activeIds = new Set(currentJob.item_ids || []);
    Object.keys(currentJob.item_states || {}).forEach(id => activeIds.add(id));

    document.querySelectorAll("#radar-list .radar-row[data-id], #radar-list .radar-card[data-id]").forEach(el => {
      const id = el.dataset.id;
      const isAct = currentJob.status === "running" && activeIds.has(id);
      if (!isAct) return;
      const cst = getItemCompileState(id);
      const stgLbl = STAGE_SHORT[cst?.stage] || "编译中";
      const pct = Math.min(100, Math.max(15, Math.round((Number(cst?.step_index || 1) / Number(cst?.step_total || 4)) * 100)));

      el.classList.add("is-compiling");
      const opsEl = el.querySelector(".radar-row-ops");
      if (opsEl) {
        opsEl.innerHTML = `<span class="row-op-btn" style="border-color:var(--ochre);color:var(--ochre);background:var(--surface);cursor:default;">
          <span class="radar-spinner sm"></span>${esc(stgLbl)}
        </span>`;
      }
      if (el.classList.contains("radar-row")) {
        let strip = el.querySelector("[data-row-compile]");
        if (!strip) {
          strip = document.createElement("div");
          strip.className = "row-compile-strip";
          strip.dataset.rowCompile = id;
          el.querySelector(".radar-row-main")?.appendChild(strip);
        }
        strip.innerHTML = `
          <div class="row-compile-bar"><div class="row-compile-fill" style="width:${pct}%"></div></div>
          <span>${esc(cst?.message || "正在编译…")}</span>
          <span class="mono" style="margin-left:auto;" data-job-elapsed>${formatElapsed(currentElapsedSec())}</span>
        `;
      } else if (el.classList.contains("radar-card")) {
        const body = el.querySelector(".radar-card-body");
        if (body) {
          const existing = body.querySelector(".compile-stepper");
          const html = renderStepperHtml(cst?.stage || "fetching", cst?.step_index || 1, cst?.message || "正在编译…", "running");
          if (existing) existing.outerHTML = html;
          else body.insertAdjacentHTML("afterbegin", html);
        }
        const cardBtn = el.querySelector("[data-promote-one]");
        if (cardBtn) {
          cardBtn.disabled = true;
          cardBtn.classList.remove("primary");
          cardBtn.style.borderColor = "var(--ochre)";
          cardBtn.style.color = "var(--ochre)";
          cardBtn.innerHTML = `<span class="radar-spinner sm"></span>编译中 <span data-job-elapsed>${formatElapsed(currentElapsedSec())}</span>`;
        }
      }
    });

    if (radarLayout === "split" && focusedId && activeIds.has(focusedId)) {
      const item = S.data.radarItems.find(x => x.id === focusedId);
      if (item) renderDetailPane(item);
    }
  }

  function getVisibleOrderedItems() {
    const rows = filteredRadarItems();
    const groups = groupRadarItems(rows);
    const visible = [];
    groups.forEach(g => {
      if (isGroupOpen(g)) visible.push(...g.items);
    });
    return visible.length ? visible : rows;
  }

  function focusItem(id, { scrollIntoView = false } = {}) {
    if (!id) return;
    focusedId = id;
    document.querySelectorAll("#radar-list .radar-row[data-id]").forEach(el => {
      el.classList.toggle("active", el.dataset.id === id);
    });
    const item = S.data.radarItems.find(x => x.id === id) || null;
    if (radarLayout === "split") renderDetailPane(item);
    if (scrollIntoView) {
      const targetEl = document.querySelector(`#radar-list .radar-row[data-id="${CSS.escape(id)}"]`);
      if (targetEl) targetEl.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
  }

  function syncLayoutButtons() {
    const wb = document.getElementById("radar-workbench");
    if (wb) wb.classList.toggle("layout-cards", radarLayout === "cards");
    document.querySelectorAll("#radar-layout-toggle .layout-btn").forEach(btn => {
      btn.classList.toggle("active", btn.dataset.layout === radarLayout);
    });
  }

  function renderRadar() {
    populateRadarDates();
    updateRadarBadge();
    updateRadarStatsAndPills();
    updateRadarActionButtons();
    syncLayoutButtons();

    const listEl = document.getElementById("radar-list");
    const rows = filteredRadarItems();

    if (!rows.length) {
      focusedId = "";
      listEl.innerHTML = `<div class="radar-empty">
        <div style="font-size:15px;font-weight:500;color:var(--ink);margin-bottom:6px;">当前筛选下暂无候选条目</div>
        <div style="font-size:12.5px;">点击右上角 <strong>↻ 抓雷达</strong>，或在微信直接转发链接/截图。</div>
      </div>`;
      if (radarLayout === "split") renderDetailPane(null);
      return;
    }

    const groups = groupRadarItems(rows);
    const flatVisible = [];
    groups.forEach(g => { if (isGroupOpen(g)) flatVisible.push(...g.items); });
    const fallbackPool = flatVisible.length ? flatVisible : rows;

    if (!focusedId || !rows.some(r => r.id === focusedId)) {
      focusedId = fallbackPool[0].id;
    }

    listEl.innerHTML = groups.map(g => {
      const open = isGroupOpen(g);
      const bodyHtml = radarLayout === "split"
        ? g.items.map(renderCompactRowHtml).join("")
        : g.items.map(renderFullCardHtml).join("");
      const bulkBtn = g.canBulkDismiss
        ? `<button class="group-mini-btn" data-bulk-dismiss-group="${esc(g.key)}">一键忽略 (${g.items.length})</button>`
        : "";

      return `<div class="radar-group ${g.tierCls} ${open ? "" : "collapsed"}" data-group-key="${esc(g.key)}">
        <div class="radar-group-head" data-toggle-group="${esc(g.key)}">
          <div class="radar-group-title">
            <span class="radar-group-chevron">▾</span>
            <span>${esc(g.title)}</span>
            <span class="radar-group-count">${g.items.length}</span>
            ${g.hint && !open ? `<span class="radar-group-hint">点击展开</span>` : ""}
          </div>
          <div class="radar-group-actions">${bulkBtn}</div>
        </div>
        <div class="radar-group-body">${bodyHtml}</div>
      </div>`;
    }).join("");

    // Group expand / collapse
    listEl.querySelectorAll("[data-toggle-group]").forEach(head => {
      head.addEventListener("click", e => {
        if (e.target.closest("[data-bulk-dismiss-group]")) return;
        const key = head.dataset.toggleGroup;
        const box = head.closest(".radar-group");
        const nextOpen = box.classList.contains("collapsed");
        box.classList.toggle("collapsed", !nextOpen);
        groupOpenState.set(key, nextOpen);
      });
    });

    // Group bulk dismiss (e.g. < 6.5 long-tail cleanup)
    listEl.querySelectorAll("[data-bulk-dismiss-group]").forEach(btn => {
      btn.addEventListener("click", e => {
        e.stopPropagation();
        const key = btn.dataset.bulkDismissGroup;
        const targetGroup = groups.find(g => g.key === key);
        if (!targetGroup || !targetGroup.items.length) return;
        const ids = targetGroup.items.map(x => x.id);
        if (ids.length > 5) {
          const ok = window.confirm(`确定将这 ${ids.length} 条低分候选 (<6.5) 全部标记为忽略吗？\n（随时可在「已忽略 Dismissed」中恢复）`);
          if (!ok) return;
        }
        triggerRadarDismiss(ids, { advanceFocus: true });
      });
    });

    // Row click -> focus in detail pane
    listEl.querySelectorAll(".radar-row[data-id]").forEach(rowEl => {
      rowEl.addEventListener("click", e => {
        if (e.target.closest("input, button, a")) return;
        focusItem(rowEl.dataset.id);
      });
    });

    listEl.querySelectorAll("[data-check-id]").forEach(cb => {
      cb.addEventListener("change", e => {
        e.stopPropagation();
        if (cb.checked) radarSelected.add(cb.dataset.checkId);
        else radarSelected.delete(cb.dataset.checkId);
        cb.closest(".radar-row, .radar-card")?.classList.toggle("selected", cb.checked);
        updateRadarActionButtons();
      });
    });
    listEl.querySelectorAll(".radar-rel-pill[data-slug]").forEach(el => {
      el.addEventListener("click", e => { e.preventDefault(); S.router.navigateToPage(el.dataset.slug); });
    });
    listEl.querySelectorAll("[data-open-slug]").forEach(btn => {
      btn.addEventListener("click", e => { e.stopPropagation(); S.router.navigateToPage(btn.dataset.openSlug); });
    });
    listEl.querySelectorAll("[data-promote-one]").forEach(btn => {
      btn.addEventListener("click", e => {
        e.stopPropagation();
        focusItem(btn.dataset.promoteOne);
        triggerRadarPromote([btn.dataset.promoteOne]);
      });
    });
    listEl.querySelectorAll("[data-dismiss-one]").forEach(btn => {
      btn.addEventListener("click", e => {
        e.stopPropagation();
        triggerRadarDismiss([btn.dataset.dismissOne], { advanceFocus: true });
      });
    });
    listEl.querySelectorAll("[data-restore-id]").forEach(btn => {
      btn.addEventListener("click", e => {
        e.stopPropagation();
        triggerRadarRestore([btn.dataset.restoreId]);
      });
    });

    if (radarLayout === "split") {
      const focusedItem = rows.find(r => r.id === focusedId) || fallbackPool[0];
      renderDetailPane(focusedItem);
    }
  }

  function radarItemsFingerprint(items) {
    return (items || []).map(x => `${x.id}:${x.status}:${x.ingested_slug || ""}`).join("|");
  }

  async function refreshRadarFromApi({ onlyIfChanged = false } = {}) {
    if (!S.state.interactiveMode) return;
    try {
      const r = await fetch("/api/radar", { cache: "no-store" });
      if (!r.ok) return;
      const data = await r.json();
      if (Array.isArray(data.items)) {
        const changed = radarItemsFingerprint(S.data.radarItems) !== radarItemsFingerprint(data.items);
        S.data.radarItems = data.items;
        if (!onlyIfChanged || changed) renderRadar();
      }
      if (data.job && (!onlyIfChanged || data.job.updated_at !== currentJob?.updated_at)) {
        applyJobSnapshot(data.job);
      }
    } catch (_) {}
  }

  function startJobPolling() {
    if (radarPollTimer) clearInterval(radarPollTimer);
    radarPollTimer = setInterval(async () => {
      try {
        const r = await fetch("/api/job", { cache: "no-store" });
        if (!r.ok) return;
        const data = await r.json();
        if (data.job) {
          applyJobSnapshot(data.job);
          if (data.job.status !== "running") {
            clearInterval(radarPollTimer);
            radarPollTimer = null;
            radarSelected.clear();
            await refreshRadarFromApi();
            const okCnt = (data.job.results || []).filter(x => x.ok).length;
            if (data.job.kind === "promote" && okCnt > 0) {
              showToast(`✓ 编译完成（成功 ${okCnt} 条），可直接在卡片或右下角打开 Wiki`, 4200);
            }
          }
        }
      } catch (_) {}
    }, 800);
  }

  async function postJson(url, payload) {
    const r = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await r.json().catch(() => ({}));
    return { ok: r.ok, status: r.status, data };
  }

  async function triggerRadarFetch() {
    if (currentJob?.status === "running") {
      showToast("当前已有后台任务运行中，请等待完成");
      pulseDockAttention();
      return;
    }
    const { ok, status, data } = await postJson("/api/radar/fetch", { use_llm: true });
    if (data.job) applyJobSnapshot(data.job);
    if (ok) {
      startJobPolling();
    } else if (status === 409) {
      showToast("已有任务运行中，请稍候");
      pulseDockAttention();
    }
  }

  async function triggerRadarPromote(ids) {
    const cleanIds = [...new Set(ids.filter(Boolean))];
    if (!cleanIds.length) return;
    if (currentJob?.status === "running") {
      showToast("已有编译任务运行中，请等待当前任务完成，或勾选多条后批量编译", 3600);
      pulseDockAttention();
      return;
    }

    // 0ms Optimistic UI: instantly show inline row spinner, detail stepper & floating dock
    const itemStates = {};
    cleanIds.forEach(iid => {
      const found = S.data.radarItems.find(x => x.id === iid);
      itemStates[iid] = {
        id: iid,
        title: found ? found.title : iid,
        stage: "fetching",
        step_index: 1,
        step_total: 4,
        message: "正在连接并抓取一手正文…",
        slug: "",
        error: "",
      };
    });
    const firstTitle = itemStates[cleanIds[0]].title;
    jobStartedClientMs = Date.now();
    dockMinimized = false;
    applyJobSnapshot({
      status: "running",
      kind: "promote",
      message: cleanIds.length === 1 ? `正在抓取一手全文：${firstTitle.slice(0, 48)}` : `准备批量编译 ${cleanIds.length} 条…`,
      current: 0,
      total: cleanIds.length,
      stage: "fetching",
      step_index: 1,
      step_total: 4,
      elapsed_sec: 0,
      item_ids: cleanIds,
      item_states: itemStates,
      results: [],
      updated_at: "",
    });

    try {
      const { ok, status, data } = await postJson("/api/radar/promote", { ids: cleanIds });
      if (data.job) applyJobSnapshot(data.job);
      if (ok) {
        startJobPolling();
      } else {
        if (status === 409) {
          showToast("已有编译任务进行中，请稍候");
          pulseDockAttention();
          startJobPolling();
        } else {
          showToast(`启动编译失败：${data.error || status}`);
          currentJob = null;
          renderFloatingDock();
          renderRadar();
        }
      }
    } catch (err) {
      showToast(`无法连接本地服务：${err}`);
      currentJob = null;
      renderFloatingDock();
      renderRadar();
    }
  }

  async function triggerRadarDismiss(ids, { advanceFocus = false } = {}) {
    const cleanIds = [...new Set(ids.filter(Boolean))];
    if (!cleanIds.length) return;

    let nextFocus = focusedId;
    if (advanceFocus && cleanIds.includes(focusedId)) {
      const visible = getVisibleOrderedItems();
      const idx = visible.findIndex(x => x.id === focusedId);
      const after = visible.slice(idx + 1).find(x => !cleanIds.includes(x.id));
      const before = visible.slice(0, Math.max(0, idx)).reverse().find(x => !cleanIds.includes(x.id));
      nextFocus = (after || before)?.id || "";
    }

    const { ok } = await postJson("/api/radar/dismiss", { ids: cleanIds });
    if (ok) {
      cleanIds.forEach(id => radarSelected.delete(id));
      focusedId = nextFocus;
      showToast(cleanIds.length > 1 ? `已忽略 ${cleanIds.length} 条候选（可在 Dismissed 恢复）` : "已忽略该条目");
      await refreshRadarFromApi();
    }
  }

  async function triggerRadarRestore(ids) {
    const { ok } = await postJson("/api/radar/restore", { ids });
    if (ok) {
      showToast("已恢复为待审");
      await refreshRadarFromApi();
    }
  }

  async function triggerInboxSubmit() {
    const text = document.getElementById("inbox-text-input").value.trim();
    const title = document.getElementById("inbox-title-input").value.trim();
    const compileNow = document.getElementById("inbox-compile-now").checked;
    if (!text) return;
    const { ok, status, data } = await postJson("/api/inbox/add", { text, title, compile_now: compileNow });
    if (data.job) applyJobSnapshot(data.job);
    if (ok) {
      document.getElementById("inbox-text-input").value = "";
      document.getElementById("inbox-title-input").value = "";
      document.getElementById("inbox-composer").classList.remove("open");
      startJobPolling();
    } else if (status === 409) {
      showToast("已有后台任务运行中，请稍候");
      pulseDockAttention();
    }
  }

  async function triggerPullWechat() {
    const { ok, data } = await postJson("/api/inbox/pull-wechat", {});
    if (data.already_listening) {
      showToast("微信实时监听运行中：手机转发后几秒内自动同步", 3200);
      await refreshRadarFromApi();
      return;
    }
    if (data.job) applyJobSnapshot(data.job);
    if (ok) startJobPolling();
  }

  async function triggerPullGdoc() {
    let docUrl = "";
    if (!S.state.hasGdocsInbox) {
      const entered = window.prompt("粘贴你的 Google 文档收件箱链接（首次配置后会自动保存到本地 radar.toml）：", "");
      if (!entered || !entered.trim()) return;
      docUrl = entered.trim();
    }
    const { ok, status, data } = await postJson("/api/inbox/pull-gdoc", { doc_url: docUrl });
    if (data.job) applyJobSnapshot(data.job);
    if (ok) {
      if (docUrl) S.state.hasGdocsInbox = true;
      startJobPolling();
    } else if (status === 409) {
      showToast("已有后台任务运行中，请稍候");
      pulseDockAttention();
    }
  }

  async function triggerGitSync() {
    if (currentJob?.status === "running") {
      showToast("已有后台任务运行中，请稍候");
      pulseDockAttention();
      return;
    }
    const { ok, status, data } = await postJson("/api/sync/git", {});
    if (data.job) applyJobSnapshot(data.job);
    if (ok) {
      startJobPolling();
    } else if (status === 409) {
      showToast("已有后台任务运行中，请稍候");
      pulseDockAttention();
    }
  }

  async function probeInteractiveServer() {
    if (!location.protocol.startsWith("http")) return;
    try {
      const r = await fetch("/api/health", { cache: "no-store" });
      if (!r.ok) return;
      const data = await r.json();
      if (data && data.interactive) {
        S.state.interactiveMode = true;
        S.state.hasGdocsInbox = Boolean(data.has_gdocs_inbox);
        S.state.hasWechatSession = Boolean(data.has_wechat_session);
        S.state.wechatListening = Boolean(data.wechat_listening);
        S.state.gitSyncEnabled = Boolean(data.git_sync_enabled);
        S.state.gitSyncWatching = Boolean(data.git_sync_watching);
        const pill = document.getElementById("radar-mode-pill");
        pill.textContent = S.state.wechatListening ? "● 本地交互 + 微信实时监听" : "● 本地交互已就绪";
        pill.classList.add("live");
        updateRadarActionButtons();
        S.nav.refreshInteractiveControls();
        if (S.state.currentView === "wiki" && S.state.currentSlug) {
          S.wiki.renderArticle(S.state.currentSlug);
        }
        if (S.state.wechatListening && !wechatLiveRefreshTimer) {
          wechatLiveRefreshTimer = setInterval(() => {
            if (S.state.currentView === "radar" && !radarPollTimer && currentJob?.status !== "running") {
              refreshRadarFromApi({ onlyIfChanged: true });
            }
          }, 8000);
        }
        if (data.job && data.job.status === "running") {
          applyJobSnapshot(data.job);
          startJobPolling();
        }
        if (S.state.currentView === "radar") renderRadar();
      }
    } catch (_) {}
  }

  function handleRadarKeydown(e) {
    if (S.state.currentView !== "radar") return;
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const tag = (document.activeElement?.tagName || "").toLowerCase();
    if (["input", "textarea", "select"].includes(tag) || document.activeElement?.isContentEditable) return;
    if (document.getElementById("cmd-backdrop")?.classList.contains("open")) return;
    if (document.getElementById("concept-modal-backdrop")?.classList.contains("open")) return;
    if (document.getElementById("trace-drawer")?.classList.contains("open")) return;

    const visible = getVisibleOrderedItems();
    if (!visible.length) return;
    const curIdx = visible.findIndex(x => x.id === focusedId);
    const key = e.key;

    if (key === "j" || key === "ArrowDown") {
      e.preventDefault();
      const next = visible[Math.min(visible.length - 1, curIdx < 0 ? 0 : curIdx + 1)];
      if (next) focusItem(next.id, { scrollIntoView: true });
    } else if (key === "k" || key === "ArrowUp") {
      e.preventDefault();
      const prev = visible[Math.max(0, curIdx <= 0 ? 0 : curIdx - 1)];
      if (prev) focusItem(prev.id, { scrollIntoView: true });
    } else if (key === " " && focusedId) {
      const it = visible.find(x => x.id === focusedId);
      if (!it || it.status === "ingested") return;
      e.preventDefault();
      if (radarSelected.has(focusedId)) radarSelected.delete(focusedId);
      else radarSelected.add(focusedId);
      const row = document.querySelector(`#radar-list [data-id="${CSS.escape(focusedId)}"]`);
      if (row) {
        row.classList.toggle("selected", radarSelected.has(focusedId));
        const cb = row.querySelector("[data-check-id]");
        if (cb) cb.checked = radarSelected.has(focusedId);
      }
      updateRadarActionButtons();
    } else if (key.toLowerCase() === "c" && focusedId && S.state.interactiveMode) {
      const it = visible.find(x => x.id === focusedId);
      if (it && it.status !== "ingested") {
        e.preventDefault();
        triggerRadarPromote([focusedId]);
      }
    } else if (key.toLowerCase() === "e" && focusedId && S.state.interactiveMode) {
      const it = visible.find(x => x.id === focusedId);
      if (it && it.status === "pending") {
        e.preventDefault();
        triggerRadarDismiss([focusedId], { advanceFocus: true });
      }
    } else if (key.toLowerCase() === "o" && focusedId) {
      const it = visible.find(x => x.id === focusedId);
      const url = it && (it.primary_url || it.url);
      if (url) {
        e.preventDefault();
        window.open(url, "_blank", "noopener");
      }
    }
  }

  function bind() {
    document.querySelectorAll("#radar-cat-pills .filter-pill").forEach(b => {
      b.addEventListener("click", () => {
        document.querySelectorAll("#radar-cat-pills .filter-pill").forEach(x => x.classList.remove("active"));
        b.classList.add("active");
        radarCat = b.dataset.cat || "all";
        renderRadar();
      });
    });
    document.getElementById("radar-tier-sel")?.addEventListener("change", e => {
      radarTier = e.target.value;
      renderRadar();
    });
    document.getElementById("radar-date-sel").addEventListener("change", e => {
      radarDate = e.target.value;
      renderRadar();
    });
    document.getElementById("radar-status-sel").addEventListener("change", e => {
      radarStatus = e.target.value;
      renderRadar();
    });
    document.getElementById("radar-search").addEventListener("input", e => {
      radarKw = e.target.value.trim().toLowerCase();
      renderRadar();
    });
    document.querySelectorAll("#radar-layout-toggle .layout-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        radarLayout = btn.dataset.layout || "split";
        localStorage.setItem("llm_wiki_radar_layout", radarLayout);
        renderRadar();
      });
    });
    document.getElementById("btn-radar-sel-all").addEventListener("click", () => {
      const visible = getVisibleOrderedItems().filter(x => x.status !== "ingested");
      const allSel = visible.length > 0 && visible.every(x => radarSelected.has(x.id));
      visible.forEach(x => allSel ? radarSelected.delete(x.id) : radarSelected.add(x.id));
      renderRadar();
    });
    document.getElementById("btn-radar-fetch").addEventListener("click", triggerRadarFetch);
    document.getElementById("btn-pull-wechat").addEventListener("click", triggerPullWechat);
    document.getElementById("btn-pull-gdoc").addEventListener("click", triggerPullGdoc);
    document.getElementById("btn-sync-git")?.addEventListener("click", triggerGitSync);
    document.getElementById("btn-radar-promote").addEventListener("click", () => triggerRadarPromote([...radarSelected]));
    document.getElementById("btn-radar-dismiss").addEventListener("click", () => triggerRadarDismiss([...radarSelected], { advanceFocus: true }));
    document.getElementById("btn-toggle-inbox").addEventListener("click", () => {
      document.getElementById("inbox-composer").classList.toggle("open");
    });
    document.getElementById("btn-close-inbox").addEventListener("click", () => {
      document.getElementById("inbox-composer").classList.remove("open");
    });
    document.getElementById("btn-inbox-submit").addEventListener("click", triggerInboxSubmit);
    window.addEventListener("keydown", handleRadarKeydown);
  }

  S.radar = { renderRadar, probeInteractiveServer, showToast, bind };
})();
