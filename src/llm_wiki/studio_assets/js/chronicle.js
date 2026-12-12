(() => {
  "use strict";

  const S = window.Studio;
  const { esc, comparePhases } = S.utils;

  function renderChronicle() {
    const pages = S.data.pages;
    const phases = pages.filter(p => p.type === "project" && p.project_role === "phase").sort(comparePhases);
    const decs = pages.filter(p => p.type === "project" && p.project_role === "decision");
    const exps = pages.filter(p => p.type === "project" && p.project_role === "experiment");
    const overview = pages.find(p => p.type === "project" && p.project_role === "overview");
    if (overview) document.getElementById("chronicle-title").textContent = overview.title;

    const body = document.getElementById("chronicle-body");
    if (!phases.length) {
      body.innerHTML = `<p style="color:var(--ink-muted)">当前知识库暂无项目演进阶段。</p>`;
      return;
    }

    body.innerHTML = phases.map(ph => {
      const outSet = new Set(ph.outlinks || []);
      const phDecs = decs.filter(d => outSet.has(d.slug) || (d.outlinks || []).includes(ph.slug));
      const phExps = exps.filter(e => outSet.has(e.slug) || (e.outlinks || []).includes(ph.slug));
      return `
        <div class="chronicle-phase">
          <div class="phase-card">
            <div class="phase-head">
              <div class="phase-title" data-slug="${esc(ph.slug)}">${esc(ph.title)}</div>
              <span class="mono" style="font-size:12px;color:var(--ink-muted);">${esc(ph.slug)}</span>
            </div>
            <div style="color:var(--ink-secondary);font-size:14px;">${esc(ph.summary)}</div>
            ${(phDecs.length || phExps.length) ? `
              <div class="phase-children">
                ${phDecs.map(d => `
                  <div class="child-pill-card" data-slug="${esc(d.slug)}">
                    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px;">
                      <span class="badge ${d.status === "superseded" ? "badge-superseded" : "badge-active"}">${d.status === "superseded" ? "Superseded ADR" : "Active ADR"}</span>
                    </div>
                    <div style="font-weight:600;font-size:13px;${d.status === "superseded" ? "text-decoration:line-through;opacity:0.78;" : ""}">${esc(d.title)}</div>
                    <div style="font-size:12px;color:var(--ink-muted);margin-top:3px;">${esc((d.summary || "").slice(0, 72))}</div>
                  </div>
                `).join("")}
                ${phExps.map(ex => `
                  <div class="child-pill-card" data-slug="${esc(ex.slug)}">
                    <div style="margin-bottom:4px;"><span class="badge badge-synthesis">Experiment</span></div>
                    <div style="font-weight:600;font-size:13px;">${esc(ex.title)}</div>
                    <div style="font-size:12px;color:var(--ink-muted);margin-top:3px;">${esc((ex.summary || "").slice(0, 72))}</div>
                  </div>
                `).join("")}
              </div>
            ` : ""}
          </div>
        </div>
      `;
    }).join("");

    body.querySelectorAll("[data-slug]").forEach(el => {
      el.addEventListener("click", () => {
        S.router.switchView("wiki");
        S.router.navigateToPage(el.dataset.slug);
      });
    });
  }

  S.chronicle = { renderChronicle };
})();
