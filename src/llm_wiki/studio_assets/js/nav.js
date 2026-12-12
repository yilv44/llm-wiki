(() => {
  "use strict";

  const S = window.Studio;
  const { esc, resolveSlug, domainInfo, phaseSortNum, comparePhases, compareRecentFirst } = S.utils;

  let railFilterText = "";
  let railGroupMode = localStorage.getItem("llm_wiki_nav_mode") || "domain";
  let railTypeFilter = "all";
  let railDomainFilter = "all";
  const navFolderOpen = new Map();

  let cmdIndex = 0;
  let cmdMatches = [];

  function isFolderOpen(key, defaultOpen) {
    if (railFilterText.trim()) return true;
    if (navFolderOpen.has(key)) return Boolean(navFolderOpen.get(key));
    return defaultOpen;
  }

  function ensureActivePathOpen(slug) {
    const p = resolveSlug(slug);
    if (!p) return;
    const dom = p.domain || "general";
    if (railGroupMode === "domain") {
      if (railDomainFilter !== "all" && dom !== railDomainFilter) {
        railDomainFilter = "all";
      }
      navFolderOpen.set(`dom:${dom}`, true);
      if (p.type === "project") {
        const pName = p.project || "project";
        navFolderOpen.set(`dom:${dom}:proj:${pName}`, true);
        if (p.project_role === "phase") navFolderOpen.set(`dom:${dom}:proj:${pName}:phases`, true);
        else if (p.project_role === "decision") {
          navFolderOpen.set(`dom:${dom}:proj:${pName}:decisions`, true);
          if (p.status === "superseded") navFolderOpen.set(`dom:${dom}:proj:${pName}:decisions_sup`, true);
        } else if (p.project_role === "experiment") navFolderOpen.set(`dom:${dom}:proj:${pName}:experiments`, true);
        else if (p.project_role !== "overview" && p.project_role !== "timeline") {
          navFolderOpen.set(`dom:${dom}:proj:${pName}:notes`, true);
        }
      } else if (p.type === "concept") navFolderOpen.set(`dom:${dom}:concepts`, true);
      else if (p.type === "synthesis") navFolderOpen.set(`dom:${dom}:synthesis`, true);
      else navFolderOpen.set(`dom:${dom}:sources`, true);
      return;
    }

    if (railTypeFilter !== "all" && p.type !== railTypeFilter) {
      railTypeFilter = "all";
    }
    if (p.type === "project") {
      const pName = p.project || "project";
      navFolderOpen.set(`proj:${pName}`, true);
      if (p.project_role === "phase") navFolderOpen.set(`proj:${pName}:phases`, true);
      else if (p.project_role === "decision") {
        navFolderOpen.set(`proj:${pName}:decisions`, true);
        if (p.status === "superseded") navFolderOpen.set(`proj:${pName}:decisions_sup`, true);
      } else if (p.project_role === "experiment") navFolderOpen.set(`proj:${pName}:experiments`, true);
      else if (p.project_role !== "overview" && p.project_role !== "timeline") {
        navFolderOpen.set(`proj:${pName}:notes`, true);
      }
    } else if (p.type === "paper") navFolderOpen.set("sec:paper", true);
    else if (p.type === "concept") navFolderOpen.set("sec:concept", true);
    else if (p.type === "synthesis") navFolderOpen.set("sec:synthesis", true);
    else navFolderOpen.set("sec:source", true);
  }

  function syncModeButtons() {
    document.querySelectorAll("#rail-mode-switch .rail-mode-btn").forEach(btn => {
      btn.classList.toggle("active", btn.dataset.mode === railGroupMode);
    });
  }

  function renderRailTabs() {
    const tabsEl = document.getElementById("rail-tabs");
    if (!tabsEl) return;
    const pages = S.data.pages;

    if (railGroupMode === "domain") {
      const counts = new Map();
      pages.forEach(p => {
        const d = p.domain || "general";
        counts.set(d, (counts.get(d) || 0) + 1);
      });
      const ordered = S.data.domains.map(d => d.id);
      for (const k of counts.keys()) {
        if (!ordered.includes(k)) ordered.push(k);
      }
      const defs = [["all", "全部", pages.length]];
      ordered.forEach(id => {
        const c = counts.get(id) || 0;
        if (c > 0) defs.push([id, domainInfo(id).label.replace(/\s+General$/, ""), c]);
      });
      tabsEl.innerHTML = defs.map(([k, label, c]) =>
        `<button class="rail-tab ${railDomainFilter === k ? "active" : ""}" data-rdom="${esc(k)}">${esc(label)}<span class="cnt">${c}</span></button>`
      ).join("");
      tabsEl.querySelectorAll("[data-rdom]").forEach(btn => {
        btn.addEventListener("click", () => {
          railDomainFilter = btn.dataset.rdom;
          renderNavTree();
        });
      });
      return;
    }

    const counts = { all: pages.length, paper: 0, concept: 0, synthesis: 0, project: 0, source: 0 };
    pages.forEach(p => { if (counts[p.type] !== undefined) counts[p.type]++; });
    const defs = [
      ["all", "全部", counts.all],
      ["paper", "论文", counts.paper],
      ["source", "文章", counts.source],
      ["synthesis", "综合", counts.synthesis],
      ["concept", "概念", counts.concept],
      ["project", "项目", counts.project],
    ].filter(([k, , c]) => k === "all" || c > 0);

    tabsEl.innerHTML = defs.map(([k, label, c]) =>
      `<button class="rail-tab ${railTypeFilter === k ? "active" : ""}" data-rtype="${k}">${label}<span class="cnt">${c}</span></button>`
    ).join("");
    tabsEl.querySelectorAll("[data-rtype]").forEach(btn => {
      btn.addEventListener("click", () => {
        railTypeFilter = btn.dataset.rtype;
        renderNavTree();
      });
    });
  }

  function formatSidebarTitle(p) {
    let shortTitle = p.title || p.slug;
    if (p.type === "project" && p.project) {
      const projPattern = p.project
        .replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
        .replace(/[-_\s]+/g, "[-_\\s]*");
      shortTitle = shortTitle.replace(new RegExp(`^${projPattern}\\s*[:：].*?—\\s*`, "i"), "");
      if (p.project_role === "phase") {
        shortTitle = shortTitle.replace(/\s*\(\d{4}-\d{2}-\d{2}(?:\s*[~～-]\s*\d{4}-\d{2}-\d{2})?\)\s*$/, "");
      }
    }
    return shortTitle;
  }

  function itemHtml(p, prefixHtml = "") {
    const isAct = p.slug === S.state.currentSlug ? "active" : "";
    const isSup = p.status === "superseded" ? "superseded" : "";
    return `<div class="tree-item ${isAct} ${isSup}" data-slug="${esc(p.slug)}" title="${esc(p.title)}">
      ${prefixHtml}<span class="tree-item-title">${esc(formatSidebarTitle(p))}</span>
    </div>`;
  }

  function renderGroup(key, label, dotColor, count, innerHtml, defaultOpen) {
    const open = isFolderOpen(key, defaultOpen);
    return `<div class="tree-group ${open ? "" : "collapsed"}" data-folder="${esc(key)}">
      <div class="tree-header">
        <span class="tree-header-left">
          <span class="tree-chevron">▾</span>
          ${dotColor ? `<span class="mini-dot" style="background:${dotColor};"></span>` : ""}
          <span>${esc(label)}</span>
        </span>
        <span class="tree-count">${count}</span>
      </div>
      <div class="tree-items">${innerHtml}</div>
    </div>`;
  }

  function renderSubgroup(key, label, count, innerHtml, defaultOpen, muted = false) {
    const open = isFolderOpen(key, defaultOpen);
    return `<div class="tree-subgroup ${open ? "" : "collapsed"}" data-folder="${esc(key)}">
      <div class="tree-subhead ${muted ? "muted-sub" : ""}">
        <span class="tree-header-left">
          <span class="tree-chevron">▾</span>
          <span>${esc(label)}</span>
        </span>
        <span class="tree-count">${count}</span>
      </div>
      <div class="tree-subitems">${innerHtml}</div>
    </div>`;
  }

  function renderProjectBlock(prefixKey, projName, list, expandPhasesByDefault) {
    const entries = list.filter(p => p.project_role === "overview" || p.project_role === "timeline");
    const phases = list.filter(p => p.project_role === "phase").sort(comparePhases);
    const decs = list.filter(p => p.project_role === "decision");
    const activeDecs = decs.filter(p => p.status !== "superseded");
    const supDecs = decs.filter(p => p.status === "superseded");
    const exps = list.filter(p => p.project_role === "experiment");
    const knownRoles = new Set(["overview", "timeline", "phase", "decision", "experiment"]);
    const others = list.filter(p => !knownRoles.has(p.project_role));

    let inner = entries.map(p => itemHtml(p)).join("");
    if (phases.length) {
      const phHtml = phases.map((p, i) => {
        const num = phaseSortNum(p);
        const idxLabel = num < 9999 ? String(num).padStart(2, "0") : String(i + 1).padStart(2, "0");
        return itemHtml(p, `<span class="tree-idx">${idxLabel}</span>`);
      }).join("");
      inner += renderSubgroup(`${prefixKey}:phases`, "Phases 阶段", phases.length, phHtml, expandPhasesByDefault);
    }
    if (decs.length) {
      let decInner = activeDecs.map(p => itemHtml(p)).join("");
      if (supDecs.length) {
        decInner += renderSubgroup(
          `${prefixKey}:decisions_sup`,
          "已替代决策",
          supDecs.length,
          supDecs.map(p => itemHtml(p)).join(""),
          false,
          true
        );
      }
      inner += renderSubgroup(`${prefixKey}:decisions`, "Decisions (ADR)", decs.length, decInner, false);
    }
    if (exps.length) {
      inner += renderSubgroup(`${prefixKey}:experiments`, "Experiments 实验", exps.length, exps.map(p => itemHtml(p)).join(""), false);
    }
    if (others.length) {
      inner += renderSubgroup(`${prefixKey}:notes`, "Notes", others.length, others.map(p => itemHtml(p)).join(""), false);
    }
    return inner;
  }

  function renderDomainTreeHtml(matchedPages) {
    const byDom = new Map();
    S.data.domains.forEach(d => byDom.set(d.id, []));
    matchedPages.forEach(p => {
      const dom = p.domain || "general";
      if (!byDom.has(dom)) byDom.set(dom, []);
      byDom.get(dom).push(p);
    });

    const singleDom = railDomainFilter !== "all";
    let html = "";
    for (const [domId, list] of byDom.entries()) {
      if (!list.length) continue;
      if (singleDom && domId !== railDomainFilter) continue;

      const info = domainInfo(domId);
      const syntheses = list.filter(p => p.type === "synthesis").sort(compareRecentFirst);
      const sources = list.filter(p => p.type === "paper" || p.type === "source").sort(compareRecentFirst);
      const concepts = list.filter(p => p.type === "concept").sort(compareRecentFirst);
      const projMap = new Map();
      list.filter(p => p.type === "project").forEach(p => {
        const pn = p.project || "project";
        if (!projMap.has(pn)) projMap.set(pn, []);
        projMap.get(pn).push(p);
      });

      let inner = "";
      if (syntheses.length) {
        inner += renderSubgroup(
          `dom:${domId}:synthesis`,
          "总览对比 Synthesis",
          syntheses.length,
          syntheses.map(p => itemHtml(p)).join(""),
          singleDom || syntheses.length <= 2
        );
      }
      if (sources.length) {
        inner += renderSubgroup(
          `dom:${domId}:sources`,
          "论文与精读",
          sources.length,
          sources.map(p => itemHtml(p)).join(""),
          true
        );
      }
      if (concepts.length) {
        inner += renderSubgroup(
          `dom:${domId}:concepts`,
          "核心概念 Concepts",
          concepts.length,
          concepts.map(p => itemHtml(p)).join(""),
          singleDom || concepts.length <= 5
        );
      }
      for (const [projName, plist] of projMap.entries()) {
        const pKey = `dom:${domId}:proj:${projName}`;
        inner += renderSubgroup(
          pKey,
          `实战项目 · ${projName}`,
          plist.length,
          renderProjectBlock(pKey, projName, plist, false),
          true
        );
      }

      html += renderGroup(`dom:${domId}`, info.label, info.color, list.length, inner, true);
    }
    return html;
  }

  function renderTypeTreeHtml(matchedPages) {
    const projects = new Map();
    const papers = [];
    const concepts = [];
    const syntheses = [];
    const sources = [];

    matchedPages.forEach(p => {
      if (p.type === "project") {
        const pName = p.project || "project";
        if (!projects.has(pName)) projects.set(pName, []);
        projects.get(pName).push(p);
      } else if (p.type === "paper") papers.push(p);
      else if (p.type === "concept") concepts.push(p);
      else if (p.type === "synthesis") syntheses.push(p);
      else sources.push(p);
    });

    papers.sort(compareRecentFirst);
    syntheses.sort(compareRecentFirst);
    concepts.sort(compareRecentFirst);
    sources.sort(compareRecentFirst);

    let html = "";
    const singleType = railTypeFilter !== "all";
    const sections = [
      ["sec:paper", "论文 Papers", "#B85A3A", papers, true],
      ["sec:source", "文章 Sources", "#78716C", sources, true],
      ["sec:synthesis", "综合 Synthesis", "#9A6700", syntheses, singleType],
      ["sec:concept", "概念 Concepts", "#2D6A54", concepts, singleType],
    ];
    for (const [key, label, dot, arr, defOpen] of sections) {
      if (!arr.length) continue;
      html += renderGroup(key, label, dot, arr.length, arr.map(p => itemHtml(p)).join(""), defOpen);
    }

    for (const [projName, list] of projects.entries()) {
      const pKey = `proj:${projName}`;
      html += renderGroup(pKey, `Project · ${projName}`, "#44403C", list.length, renderProjectBlock(pKey, projName, list, singleType), true);
    }
    return html;
  }

  function renderNavTree(opts = {}) {
    syncModeButtons();
    renderRailTabs();
    const kw = railFilterText.trim().toLowerCase();
    const matchedPages = S.data.pages.filter(p => {
      if (railGroupMode === "type" && railTypeFilter !== "all" && p.type !== railTypeFilter) return false;
      if (railGroupMode === "domain" && railDomainFilter !== "all" && (p.domain || "general") !== railDomainFilter) return false;
      if (!kw) return true;
      return (p.title || "").toLowerCase().includes(kw)
        || (p.slug || "").toLowerCase().includes(kw)
        || (p.domain || "").toLowerCase().includes(kw)
        || (p.tags || []).some(t => t.toLowerCase().includes(kw));
    });

    const html = railGroupMode === "domain"
      ? renderDomainTreeHtml(matchedPages)
      : renderTypeTreeHtml(matchedPages);

    const treeEl = document.getElementById("nav-tree");
    treeEl.innerHTML = html || `<div style="padding:12px;color:var(--ink-muted);font-size:12.5px;">无匹配页面</div>`;
    treeEl.querySelectorAll(".tree-header, .tree-subhead").forEach(h => {
      h.addEventListener("click", () => {
        const box = h.parentElement;
        const key = box.dataset.folder;
        const nextCollapsed = !box.classList.contains("collapsed");
        box.classList.toggle("collapsed", nextCollapsed);
        if (key) navFolderOpen.set(key, !nextCollapsed);
      });
    });
    treeEl.querySelectorAll(".tree-item[data-slug]").forEach(el => {
      el.addEventListener("click", () => S.router.navigateToPage(el.dataset.slug));
    });
    if (opts.scrollActive) {
      const act = treeEl.querySelector(".tree-item.active");
      if (act) act.scrollIntoView({ block: "nearest" });
    }
  }

  // Command Palette (Ctrl+K)
  function renderCmdList() {
    const cmdResults = document.getElementById("cmd-results");
    cmdResults.innerHTML = cmdMatches.map((p, idx) => `
      <div class="cmd-item ${idx === cmdIndex ? "selected" : ""}" data-slug="${esc(p.slug)}">
        <div style="min-width:0;">
          <div class="cmd-item-title">${esc(p.title)}</div>
          <div class="cmd-item-sub">${esc(p.summary || p.rel_path)}</div>
        </div>
        <span class="badge badge-${esc(p.type)}">${esc(p.project_role || p.type)}</span>
      </div>
    `).join("") || `<div style="padding:18px;text-align:center;color:var(--ink-muted);">未找到相关页面</div>`;

    cmdResults.querySelectorAll(".cmd-item[data-slug]").forEach(el => {
      el.addEventListener("click", () => {
        closeCmd();
        S.router.navigateToPage(el.dataset.slug);
      });
    });
  }

  function updateCmdResults() {
    const cmdInput = document.getElementById("cmd-input");
    const q = cmdInput.value.trim().toLowerCase();
    const pages = S.data.pages;
    if (!q) {
      cmdMatches = pages.slice(0, 20);
    } else {
      const scored = [];
      for (const p of pages) {
        let sc = 0;
        if (p.title.toLowerCase().includes(q)) sc += 10;
        if (p.slug.toLowerCase().includes(q)) sc += 8;
        if ((p.domain || "").toLowerCase().includes(q)) sc += 6;
        if ((p.summary || "").toLowerCase().includes(q)) sc += 5;
        if ((p.tags || []).some(t => t.toLowerCase().includes(q))) sc += 4;
        if (p.body.toLowerCase().includes(q)) sc += 2;
        if (sc > 0) scored.push([sc, p]);
      }
      scored.sort((a, b) => b[0] - a[0]);
      cmdMatches = scored.slice(0, 25).map(x => x[1]);
    }
    cmdIndex = 0;
    renderCmdList();
  }

  function openCmd() {
    const cmdBackdrop = document.getElementById("cmd-backdrop");
    const cmdInput = document.getElementById("cmd-input");
    cmdBackdrop.classList.add("open");
    cmdInput.value = "";
    updateCmdResults();
    setTimeout(() => cmdInput.focus(), 10);
  }

  function closeCmd() {
    document.getElementById("cmd-backdrop").classList.remove("open");
  }

  function openConceptModal() {
    const bd = document.getElementById("concept-modal-backdrop");
    const sel = document.getElementById("concept-domain-sel");
    const inp = document.getElementById("concept-topic-input");
    const notes = document.getElementById("concept-notes-input");
    const st = document.getElementById("concept-modal-status");
    const submitBtn = document.getElementById("concept-modal-submit");
    if (!bd || !sel) return;
    sel.innerHTML = S.data.domains.map(d => `<option value="${esc(d.id)}">领域：${esc(d.label)}</option>`).join("");
    inp.value = "";
    notes.value = "";
    st.style.display = "none";
    submitBtn.disabled = false;
    bd.classList.add("open");
    setTimeout(() => inp.focus(), 10);
  }

  function closeConceptModal() {
    document.getElementById("concept-modal-backdrop")?.classList.remove("open");
  }

  async function submitConceptModal() {
    const topic = document.getElementById("concept-topic-input").value.trim();
    const domain = document.getElementById("concept-domain-sel").value;
    const notes = document.getElementById("concept-notes-input").value.trim();
    const st = document.getElementById("concept-modal-status");
    const submitBtn = document.getElementById("concept-modal-submit");
    if (!topic) return;
    submitBtn.disabled = true;
    st.style.display = "block";
    st.innerHTML = `<span class="radar-spinner"></span>正在结合库内文献精写概念百科「${esc(topic)}」（约 10–18 秒）…`;
    try {
      const r = await fetch("/api/concept/author", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ topic, domain, notes }),
      });
      const data = await r.json();
      if (!r.ok) {
        st.textContent = data.error || "生成启动失败";
        submitBtn.disabled = false;
        return;
      }
      const timer = setInterval(async () => {
        try {
          const jr = await fetch("/api/job", { cache: "no-store" });
          if (!jr.ok) return;
          const jd = await jr.json();
          const job = jd.job || {};
          if (job.status !== "running") {
            clearInterval(timer);
            const firstOk = (job.results || []).find(x => x.ok && x.slug);
            if (job.status === "done" && firstOk) {
              location.hash = `#/page/${encodeURIComponent(firstOk.slug)}`;
              location.reload();
            } else {
              st.textContent = job.message || "生成失败";
              submitBtn.disabled = false;
            }
          }
        } catch (_) {}
      }, 1200);
    } catch (err) {
      st.textContent = `请求出错：${err}`;
      submitBtn.disabled = false;
    }
  }

  function refreshInteractiveControls() {
    const btn = document.getElementById("rail-new-concept");
    if (btn) btn.style.display = S.state.interactiveMode ? "grid" : "none";
  }

  function bind() {
    document.querySelectorAll("#rail-mode-switch .rail-mode-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        railGroupMode = btn.dataset.mode || "domain";
        localStorage.setItem("llm_wiki_nav_mode", railGroupMode);
        if (S.state.currentSlug) ensureActivePathOpen(S.state.currentSlug);
        renderNavTree({ scrollActive: true });
      });
    });

    document.getElementById("rail-filter").addEventListener("input", e => {
      railFilterText = e.target.value;
      renderNavTree();
    });
    document.getElementById("rail-collapse-all").addEventListener("click", () => {
      document.querySelectorAll("#nav-tree [data-folder]").forEach(el => {
        navFolderOpen.set(el.dataset.folder, false);
      });
      renderNavTree();
    });

    document.getElementById("rail-new-concept")?.addEventListener("click", openConceptModal);
    document.getElementById("concept-modal-close")?.addEventListener("click", closeConceptModal);
    document.getElementById("concept-modal-cancel")?.addEventListener("click", closeConceptModal);
    document.getElementById("concept-modal-backdrop")?.addEventListener("click", e => {
      if (e.target.id === "concept-modal-backdrop") closeConceptModal();
    });
    document.getElementById("concept-modal-submit")?.addEventListener("click", submitConceptModal);

    const cmdBackdrop = document.getElementById("cmd-backdrop");
    const cmdInput = document.getElementById("cmd-input");
    document.getElementById("open-cmd").addEventListener("click", openCmd);
    cmdBackdrop.addEventListener("click", e => { if (e.target === cmdBackdrop) closeCmd(); });
    cmdInput.addEventListener("input", updateCmdResults);
    cmdInput.addEventListener("keydown", e => {
      if (e.key === "ArrowDown") { e.preventDefault(); cmdIndex = Math.min(cmdMatches.length - 1, cmdIndex + 1); renderCmdList(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); cmdIndex = Math.max(0, cmdIndex - 1); renderCmdList(); }
      else if (e.key === "Enter" && cmdMatches[cmdIndex]) { closeCmd(); S.router.navigateToPage(cmdMatches[cmdIndex].slug); }
      else if (e.key === "Escape") closeCmd();
    });
  }

  S.nav = { renderNavTree, ensureActivePathOpen, openCmd, closeCmd, closeConceptModal, refreshInteractiveControls, bind };
})();
