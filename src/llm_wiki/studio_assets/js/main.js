(() => {
  "use strict";

  const S = window.Studio;
  const { resolveSlug, updateThemeBtn, initChrome } = S.utils;

  function switchView(view) {
    S.state.currentView = view;
    document.querySelectorAll("#main-tabs .nav-tab").forEach(b => b.classList.toggle("active", b.dataset.view === view));
    document.querySelectorAll(".view-section").forEach(s => s.classList.toggle("active", s.id === `view-${view}`));
    if (view === "radar") S.radar.renderRadar();
    else if (view === "chronicle") S.chronicle.renderChronicle();
    else if (view === "atlas") S.atlas.initFullAtlas();
    else if (view === "traces") S.traces.renderTraces();
    else if (view === "wiki" && S.state.currentSlug) S.wiki.renderArticle(S.state.currentSlug);
  }

  function navigateToPage(slug) {
    const p = resolveSlug(slug);
    if (!p) {
      if (S.state.interactiveMode && slug) {
        location.hash = `#/page/${encodeURIComponent(slug)}`;
        location.reload();
      }
      return;
    }
    if (S.state.currentView !== "wiki") switchView("wiki");
    history.replaceState(null, "", `#/page/${encodeURIComponent(p.slug)}`);
    S.wiki.renderArticle(p.slug);
  }

  S.router = { switchView, navigateToPage };

  function bindGlobalEvents() {
    document.querySelectorAll("#main-tabs .nav-tab").forEach(btn => {
      btn.addEventListener("click", () => switchView(btn.dataset.view));
    });
    document.getElementById("brand-home").addEventListener("click", () => switchView("wiki"));
    document.getElementById("jump-atlas").addEventListener("click", e => {
      e.preventDefault();
      switchView("atlas");
    });

    document.getElementById("theme-toggle").addEventListener("click", () => {
      const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
      document.documentElement.setAttribute("data-theme", next);
      localStorage.setItem("llm_wiki_theme", next);
      updateThemeBtn();
      if (S.state.currentView === "wiki" && S.state.currentSlug) {
        S.wiki.renderArticle(S.state.currentSlug);
      }
    });

    window.addEventListener("keydown", e => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        const isOpen = document.getElementById("cmd-backdrop").classList.contains("open");
        isOpen ? S.nav.closeCmd() : S.nav.openCmd();
      } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "j") {
        e.preventDefault();
        S.ask?.toggleAskDrawer();
      } else if (e.key === "Escape") {
        S.nav.closeCmd();
        S.nav.closeConceptModal();
        S.traces.closeTraceDrawer();
        S.ask?.closeAskDrawer();
        document.getElementById("img-lightbox")?.classList.remove("open");
      }
    });

    document.getElementById("img-lightbox")?.addEventListener("click", () => {
      document.getElementById("img-lightbox")?.classList.remove("open");
    });

    window.addEventListener("hashchange", () => {
      const h = location.hash || "";
      if (h.startsWith("#/radar")) switchView("radar");
      else if (h.startsWith("#/traces")) switchView("traces");
      else if (h.startsWith("#/atlas")) switchView("atlas");
      else if (h.startsWith("#/chronicle")) switchView("chronicle");
      else if (h.startsWith("#/page/")) {
        const targetSlug = decodeURIComponent(h.slice("#/page/".length));
        navigateToPage(targetSlug);
      }
    });
  }

  function boot() {
    initChrome();
    bindGlobalEvents();
    S.nav.bind();
    S.traces.bind();
    S.radar.bind();
    S.ask?.bind();

    const defaultView = document.body.dataset.defaultView || "wiki";
    const defaultHash = defaultView === "traces" ? "#/traces" : (defaultView === "radar" ? "#/radar" : "");
    const hash = location.hash || defaultHash;

    const pages = S.data.pages;
    const defaultLanding =
      pages.find(p => p.project_role === "overview") ||
      pages.find(p => p.type === "paper") ||
      pages[0];

    if (hash.startsWith("#/radar")) {
      if (defaultLanding) S.state.currentSlug = defaultLanding.slug;
      S.nav.renderNavTree();
      switchView("radar");
    } else if (hash.startsWith("#/traces")) {
      if (defaultLanding) S.state.currentSlug = defaultLanding.slug;
      S.nav.renderNavTree();
      switchView("traces");
    } else if (hash.startsWith("#/atlas")) {
      if (defaultLanding) S.state.currentSlug = defaultLanding.slug;
      S.nav.renderNavTree();
      switchView("atlas");
    } else if (hash.startsWith("#/chronicle")) {
      if (defaultLanding) S.state.currentSlug = defaultLanding.slug;
      S.nav.renderNavTree();
      switchView("chronicle");
    } else if (hash.startsWith("#/page/")) {
      const targetSlug = decodeURIComponent(hash.slice("#/page/".length));
      S.wiki.renderArticle(targetSlug);
    } else if (defaultLanding) {
      S.wiki.renderArticle(defaultLanding.slug);
    } else {
      S.nav.renderNavTree();
    }

    S.radar.probeInteractiveServer();
  }

  boot();
})();
