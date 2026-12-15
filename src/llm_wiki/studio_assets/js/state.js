(() => {
  "use strict";

  const raw = window.__WIKI_STUDIO_DATA__ || {
    pages: [],
    spans: [],
    radar: [],
  };
  const pages = raw.pages || [];
  const spans = raw.spans || [];
  const pageMap = new Map(pages.map(p => [p.slug.toLowerCase(), p]));
  pages.forEach(p => {
    const titleKey = (p.title || "").trim().toLowerCase();
    if (titleKey && !pageMap.has(titleKey)) pageMap.set(titleKey, p);
  });

  const defaultDomains = [
    { id: "ai-infra", label: "AI Infra", description: "" },
    { id: "agentic-rl", label: "Agentic RL", description: "" },
    { id: "agent-memory", label: "Agent Memory", description: "" },
    { id: "general", label: "其他 General", description: "" },
  ];
  const domains = Array.isArray(raw.domains) && raw.domains.length ? raw.domains : defaultDomains;
  const domainColors = {
    "ai-infra": "#EA580C",
    "agentic-rl": "#7C3AED",
    "agent-memory": "#059669",
    "general": "#0284C7",
  };
  const domainMap = new Map(domains.map(d => [d.id, d]));

  const data = {
    raw,
    pages,
    spans,
    domains,
    radarItems: raw.radar || [],
    pageMap,
  };

  const state = {
    currentView: "wiki",
    currentSlug: "",
    interactiveMode: false,
    hasGdocsInbox: false,
    hasWechatSession: false,
    wechatListening: false,
    gitSyncEnabled: false,
    gitSyncWatching: false,
  };

  const esc = s =>
    String(s ?? "").replace(/[&<>"]/g, c => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
    }[c]));

  const fmtNum = n => Number(n || 0).toLocaleString();
  const fmtPct = r => (Number(r || 0) * 100).toFixed(1) + "%";
  const fmtCost = c => "¥" + Number(c || 0).toFixed(4);

  function resolveSlug(target) {
    if (!target) return null;
    const clean = target
      .replace(/\\$/g, "")
      .split("#")[0]
      .split("/")
      .pop()
      .replace(/\.md$/i, "")
      .trim()
      .toLowerCase();
    return data.pageMap.get(clean) || null;
  }

  function domainInfo(domId) {
    const id = (domId || "general").trim() || "general";
    const meta = domainMap.get(id);
    return {
      id,
      label: meta ? meta.label : id,
      description: meta ? (meta.description || "") : "",
      color: domainColors[id] || "#78716C",
    };
  }

  function nodeColor(p) {
    if (p.status === "superseded") return "#A855F7";
    if (p.type === "paper" || p.type === "source") return "#EA580C";
    if (p.type === "concept") return "#059669";
    if (p.type === "synthesis") return "#D97706";
    return "#2563EB";
  }

  function phaseSortNum(p) {
    const matches = [...String(p.slug || "").matchAll(/phase-(\d+)/gi)];
    if (matches.length) return Number(matches[matches.length - 1][1]);
    return 9999;
  }

  function comparePhases(a, b) {
    const na = phaseSortNum(a);
    const nb = phaseSortNum(b);
    if (na !== nb) return na - nb;
    const da = (String(a.title || "").match(/\d{4}-\d{2}-\d{2}/) || [""])[0];
    const db = (String(b.title || "").match(/\d{4}-\d{2}-\d{2}/) || [""])[0];
    if (da && db && da !== db) return da.localeCompare(db);
    return String(a.slug || "").localeCompare(String(b.slug || ""));
  }

  function compareRecentFirst(a, b) {
    const u = String(b.updated || "").localeCompare(String(a.updated || ""));
    if (u !== 0) return u;
    return String(a.title || a.slug).localeCompare(String(b.title || b.slug));
  }

  function updateThemeBtn() {
    const cur = document.documentElement.getAttribute("data-theme");
    const btn = document.getElementById("theme-toggle");
    if (btn) btn.textContent = cur === "dark" ? "☀" : "☾";
  }

  function updateRadarBadge() {
    const el = document.getElementById("cnt-radar");
    if (!el) return;
    const pendingCnt = data.radarItems.filter(x => x.status === "pending").length;
    el.textContent = pendingCnt || data.radarItems.length;
  }

  function initChrome() {
    const savedTheme = localStorage.getItem("llm_wiki_theme") || "light";
    document.documentElement.setAttribute("data-theme", savedTheme);
    updateThemeBtn();

    document.getElementById("brand-name").textContent = raw.vault_name || "Research Wiki";
    document.getElementById("brand-stats").textContent = `${pages.length} pages · ${raw.raw_count || 0} raw sources`;
    document.getElementById("cnt-wiki").textContent = pages.length;
    document.getElementById("cnt-traces").textContent = spans.length;
    updateRadarBadge();

    const projectPages = pages.filter(p => p.type === "project");
    if (projectPages.length === 0) {
      document.getElementById("tab-chronicle").style.display = "none";
    } else {
      const phaseCnt = projectPages.filter(p => p.project_role === "phase").length;
      document.getElementById("cnt-chronicle").textContent = phaseCnt || projectPages.length;
    }
  }

  window.Studio = {
    data,
    state,
    utils: {
      esc,
      fmtNum,
      fmtPct,
      fmtCost,
      resolveSlug,
      domainInfo,
      nodeColor,
      phaseSortNum,
      comparePhases,
      compareRecentFirst,
      updateThemeBtn,
      updateRadarBadge,
      initChrome,
    },
  };
})();
