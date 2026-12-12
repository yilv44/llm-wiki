(() => {
  "use strict";

  const S = window.Studio;
  const { esc, fmtNum, fmtPct, fmtCost, resolveSlug, domainInfo, nodeColor } = S.utils;

  let localAnimId = 0;

  function drawLocalGraph(centerPage) {
    cancelAnimationFrame(localAnimId);
    const canvas = document.getElementById("local-graph");
    if (!canvas) return;
    const rect = canvas.parentElement.getBoundingClientRect();
    if (rect.width < 20) return;

    const dpr = window.devicePixelRatio || 1;
    const W = rect.width;
    const H = rect.height;
    canvas.width = W * dpr;
    canvas.height = H * dpr;
    const ctx = canvas.getContext("2d");
    ctx.scale(dpr, dpr);

    const neighborSlugs = Array.from(new Set([...(centerPage.outlinks || []), ...(centerPage.backlinks || [])]))
      .filter(s => s !== centerPage.slug)
      .slice(0, 18);

    const nodes = [{ slug: centerPage.slug, page: centerPage, x: W / 2, y: H / 2, vx: 0, vy: 0, center: true }];
    neighborSlugs.forEach((s, idx) => {
      const p = resolveSlug(s);
      if (!p) return;
      const angle = (2 * Math.PI * idx) / Math.max(1, neighborSlugs.length);
      const r = Math.min(W, H) * 0.34;
      nodes.push({
        slug: p.slug,
        page: p,
        x: W / 2 + r * Math.cos(angle),
        y: H / 2 + r * Math.sin(angle),
        vx: 0,
        vy: 0,
        center: false,
      });
    });

    const nodeSet = new Map(nodes.map(n => [n.slug, n]));
    const edges = [];
    nodes.forEach(n => {
      (n.page.outlinks || []).forEach(t => {
        if (nodeSet.has(t) && n.slug !== t) edges.push([n, nodeSet.get(t)]);
      });
    });

    let hoverNode = null;
    canvas.onmousemove = e => {
      const r = canvas.getBoundingClientRect();
      const mx = e.clientX - r.left;
      const my = e.clientY - r.top;
      hoverNode = nodes.find(n => Math.hypot(n.x - mx, n.y - my) < (n.center ? 11 : 8)) || null;
      canvas.style.cursor = hoverNode ? "pointer" : "default";
    };
    canvas.onclick = () => {
      if (hoverNode && !hoverNode.center) S.router.navigateToPage(hoverNode.slug);
    };

    let ticks = 0;
    function step() {
      ticks++;
      if (ticks < 90) {
        for (let i = 0; i < nodes.length; i++) {
          for (let j = i + 1; j < nodes.length; j++) {
            const a = nodes[i], b = nodes[j];
            const dx = b.x - a.x, dy = b.y - a.y;
            const d2 = dx * dx + dy * dy + 1;
            const f = 260 / d2;
            a.vx -= dx * f; a.vy -= dy * f;
            b.vx += dx * f; b.vy += dy * f;
          }
        }
        edges.forEach(([a, b]) => {
          const dx = b.x - a.x, dy = b.y - a.y;
          const dist = Math.hypot(dx, dy) || 1;
          const force = (dist - 66) * 0.025;
          const fx = (dx / dist) * force, fy = (dy / dist) * force;
          a.vx += fx; a.vy += fy; b.vx -= fx; b.vy -= fy;
        });
        nodes.forEach(n => {
          if (n.center) { n.x = W / 2; n.y = H / 2; return; }
          n.vx = (n.vx + (W / 2 - n.x) * 0.005) * 0.78;
          n.vy = (n.vy + (H / 2 - n.y) * 0.005) * 0.78;
          n.x = Math.max(20, Math.min(W - 20, n.x + n.vx));
          n.y = Math.max(18, Math.min(H - 18, n.y + n.vy));
        });
      }

      const isDark = document.documentElement.getAttribute("data-theme") === "dark";
      ctx.clearRect(0, 0, W, H);
      ctx.strokeStyle = isDark ? "rgba(255,255,255,0.13)" : "rgba(28,25,23,0.13)";
      ctx.lineWidth = 1;
      edges.forEach(([a, b]) => {
        ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
      });

      nodes.forEach(n => {
        ctx.beginPath();
        const rad = n.center ? 7.5 : (hoverNode === n ? 6.5 : 4.8);
        ctx.arc(n.x, n.y, rad, 0, Math.PI * 2);
        ctx.fillStyle = n.center ? "#2563EB" : nodeColor(n.page);
        ctx.fill();
        if (n.center || hoverNode === n) {
          ctx.lineWidth = 2;
          ctx.strokeStyle = isDark ? "#ECE8E1" : "#FFFFFF";
          ctx.stroke();
        }
      });

      const labelTarget = hoverNode || nodes[0];
      if (labelTarget) {
        const txt = labelTarget.page.title.slice(0, 26);
        ctx.font = "500 11px Inter, PingFang SC, sans-serif";
        ctx.fillStyle = isDark ? "#ECE8E1" : "#1C1917";
        ctx.textAlign = "center";
        ctx.fillText(txt, W / 2, H - 8);
      }

      if (ticks < 100 || hoverNode) localAnimId = requestAnimationFrame(step);
    }
    step();
  }

  async function pollConceptJobUntilDone(onStatus, onDone) {
    const timer = setInterval(async () => {
      try {
        const r = await fetch("/api/job", { cache: "no-store" });
        if (!r.ok) return;
        const data = await r.json();
        const job = data.job || {};
        onStatus(job);
        if (job.status !== "running") {
          clearInterval(timer);
          onDone(job);
        }
      } catch (_) {}
    }, 1200);
  }

  async function renderArticle(slug) {
    const page = resolveSlug(slug) || S.data.pages[0];
    if (!page) {
      document.getElementById("article-wrap").innerHTML = `<p style="color:var(--ink-muted)">知识库暂无编译页面。</p>`;
      return;
    }

    S.state.currentSlug = page.slug;
    S.nav.ensureActivePathOpen(page.slug);
    S.nav.renderNavTree({ scrollActive: true });

    const statusBadge = page.status === "superseded"
      ? `<span class="badge badge-superseded">Superseded</span>`
      : (page.status === "active" || page.status === "verified"
          ? `<span class="badge badge-active">${esc(page.status)}</span>`
          : `<span class="badge badge-draft">${esc(page.status)}</span>`);

    const roleLabel = page.project ? `${page.project} · ${page.project_role || "note"}` : page.type;
    let supBanner = "";
    const bodyHasSupCallout = /\[!WARNING\][^\n]*(?:Superseded|已被替代)/i.test(page.body || "");
    if (page.status === "superseded" && page.superseded_by && !bodyHasSupCallout) {
      const rep = resolveSlug(page.superseded_by);
      const linkHtml = rep
        ? `<a href="#/page/${encodeURIComponent(rep.slug)}" class="wikilink" data-slug="${esc(rep.slug)}">${esc(rep.title)}</a>`
        : `<code>${esc(page.superseded_by)}</code>`;
      supBanner = `<div class="superseded-banner"><strong>历史方案（已被推翻/替代）</strong> — 该决策已被 ${linkHtml} 取代，保留用于演进溯源。</div>`;
    }

    const metaBits = [];
    if (page.year) metaBits.push(`<span>Year: <strong>${esc(page.year)}</strong></span>`);
    if (page.authors && page.authors.length) {
      metaBits.push(`<span>Authors: ${esc(page.authors.slice(0, 4).join(", "))}${page.authors.length > 4 ? " et al." : ""}</span>`);
    }
    metaBits.push(`<span class="mono">Updated ${esc(page.updated)}</span>`);
    if (page.sources && page.sources.length) {
      metaBits.push(`<span class="mono" title="${esc(page.sources.join(", "))}">Source: ${esc(page.sources[0].split("/").pop())}</span>`);
    }
    const tagsHtml = (page.tags || []).map(t => `<span class="tag-chip">#${esc(t)}</span>`).join(" ");

    let colophonHtml = "";
    if (page.compiled_by) {
      const cb = page.compiled_by;
      colophonHtml = `
        <div class="trace-colophon">
          <div>
            <span>Compiled by <strong class="mono">${esc(cb.model)}</strong></span> ·
            <span class="mono">${fmtNum(cb.total_tokens)} tok (${fmtPct(cb.cache_hit_rate)} KV-Cache)</span> ·
            <span class="mono">${fmtCost(cb.est_cost_cny)}</span>
          </div>
          <button class="colophon-btn" data-span="${esc(cb.span_id)}">Inspect Trace (${esc(cb.span_id.slice(0, 9))}) →</button>
        </div>
      `;
    }

    const domInfo = domainInfo(page.domain);
    const conceptActions = (page.type === "concept" && S.state.interactiveMode)
      ? `<button class="article-action-btn" id="btn-concept-rewrite" title="按 7 段百科模板重新精写本概念页（约 10-18 秒）">↻ 百科重写</button>
         <button class="article-action-btn danger" id="btn-concept-archive" title="删除或合并本概念页（自动清理所有 wikilink，不留断链）">归档 / 合并</button>`
      : "";
    const askPageBtn = S.state.interactiveMode
      ? `<button class="article-action-btn" id="btn-ask-this-page" title="绑定当前页面向知识库提问">✦ 问本页</button>`
      : "";
    const actionsHtml = (askPageBtn || conceptActions)
      ? `<span class="article-actions">${askPageBtn}${conceptActions}</span>`
      : "";
    let heroFigureHtml = "";
    let bodyForRender = page.body || "";
    if (page.hero_image) {
      const heroFile = String(page.hero_image).split("/").pop();
      const heroSrc = `wiki-assets/${encodeURIComponent(heroFile)}`;
      const capText = page.hero_caption || `${page.title} — 核心架构图`;
      heroFigureHtml = `
        <figure class="hero-figure-card">
          <img src="${heroSrc}" alt="${esc(capText)}" loading="lazy" />
          <figcaption class="hero-figure-caption">
            <span>${esc(capText)}</span>
            <span style="flex-shrink:0;font-size:11px;color:var(--ink-faint);">点击放大 🔍</span>
          </figcaption>
        </figure>
      `;
      // Remove duplicate top-level markdown image pointing to the exact same hero asset (kept in .md for Obsidian)
      const escapedFile = heroFile.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      bodyForRender = bodyForRender.replace(
        new RegExp(`!\\[[^\\]]*\\]\\((?:\\.\\.\\/assets\\/|wiki\\/assets\\/)?${escapedFile}\\)\\s*`, "i"),
        ""
      );
    }

    const wrap = document.getElementById("article-wrap");
    wrap.style.setProperty("--page-accent", domInfo.color);
    wrap.innerHTML = `
      <div class="article-domain-bar"></div>
      <div class="eyebrow">
        <span class="domain-pill" style="border-color:${domInfo.color}44;background:${domInfo.color}14;color:${domInfo.color};"><span class="mini-dot" style="background:${domInfo.color};"></span>${esc(domInfo.label)}</span>
        <span class="badge badge-${esc(page.type)}">${esc(roleLabel)}</span>
        ${statusBadge}
        <span class="mono" style="font-size:11.5px;">${esc(page.rel_path)}</span>
        ${actionsHtml}
      </div>
      <div id="article-inline-status"></div>
      <h1 class="article-title">${esc(page.title)}</h1>
      ${page.summary ? `<p class="article-dek">${esc(page.summary)}</p>` : ""}
      <div class="meta-ribbon">
        ${metaBits.join("<span>·</span>")}
        ${tagsHtml ? `<div style="width:100%;display:flex;flex-wrap:wrap;gap:6px;margin-top:4px;">${tagsHtml}</div>` : ""}
      </div>
      ${supBanner}
      ${heroFigureHtml}
      <div class="prose" id="article-prose">${S.md.renderMarkdownHtml(bodyForRender)}</div>
      ${colophonHtml}
    `;

    await S.md.enhanceArticleDom(wrap);
    const traceBtn = wrap.querySelector(".colophon-btn[data-span]");
    if (traceBtn) {
      traceBtn.addEventListener("click", () => S.traces.openTraceDrawer(traceBtn.dataset.span));
    }
    const askPageEl = document.getElementById("btn-ask-this-page");
    if (askPageEl) {
      askPageEl.addEventListener("click", () => S.ask?.openAskDrawer({ pinSlug: page.slug }));
    }
    S.ask?.renderScopeControls();

    const rewriteBtn = document.getElementById("btn-concept-rewrite");
    if (rewriteBtn) {
      rewriteBtn.addEventListener("click", async () => {
        rewriteBtn.disabled = true;
        const statusHost = document.getElementById("article-inline-status");
        statusHost.innerHTML = `<div class="inline-status-bar"><span class="radar-spinner"></span>正在按 7 段概念百科模板重写「${esc(page.title)}」（约 10–18 秒）…</div>`;
        try {
          const r = await fetch("/api/concept/author", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ topic: page.title, slug: page.slug, domain: page.domain }),
          });
          const data = await r.json();
          if (!r.ok) {
            statusHost.innerHTML = `<div class="inline-status-bar" style="border-color:var(--rust);background:var(--rust-soft);">${esc(data.error || "启动重写失败")}</div>`;
            rewriteBtn.disabled = false;
            return;
          }
          pollConceptJobUntilDone(
            job => {
              if (job.status === "running") {
                statusHost.innerHTML = `<div class="inline-status-bar"><span class="radar-spinner"></span>${esc(job.message || "重写中…")}</div>`;
              }
            },
            job => {
              if (job.status === "done") {
                location.hash = `#/page/${encodeURIComponent(page.slug)}`;
                location.reload();
              } else {
                statusHost.innerHTML = `<div class="inline-status-bar" style="border-color:var(--rust);background:var(--rust-soft);">${esc(job.message || "重写失败")}</div>`;
                rewriteBtn.disabled = false;
              }
            }
          );
        } catch (err) {
          statusHost.innerHTML = `<div class="inline-status-bar" style="border-color:var(--rust);background:var(--rust-soft);">请求出错：${esc(err)}</div>`;
          rewriteBtn.disabled = false;
        }
      });
    }

    const archiveBtn = document.getElementById("btn-concept-archive");
    if (archiveBtn) {
      archiveBtn.addEventListener("click", async () => {
        const mergeTarget = window.prompt(
          `归档/合并概念「${page.title}」(${page.slug})：\n` +
          `• 直接留空并点确定 = 删除该概念页（文中所有引用自动降级为纯文本，不留断链）\n` +
          `• 输入另一个概念 slug = 将所有引用与来源合并到该概念页`,
          ""
        );
        if (mergeTarget === null) return;
        archiveBtn.disabled = true;
        try {
          const r = await fetch("/api/concept/archive", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ slug: page.slug, merge_into: mergeTarget.trim() }),
          });
          const data = await r.json();
          if (!r.ok) {
            window.alert(`操作失败：${data.error || r.status}`);
            archiveBtn.disabled = false;
            return;
          }
          location.hash = data.merged_into ? `#/page/${encodeURIComponent(data.merged_into)}` : "";
          location.reload();
        } catch (err) {
          window.alert(`请求失败：${err}`);
          archiveBtn.disabled = false;
        }
      });
    }

    // Build TOC
    const headings = wrap.querySelectorAll("#article-prose h2, #article-prose h3");
    const tocEl = document.getElementById("toc-list");
    const tocCard = document.getElementById("toc-card");
    if (!headings.length) {
      tocCard.style.display = "none";
    } else {
      tocCard.style.display = "block";
      tocEl.innerHTML = Array.from(headings).map((h, i) => {
        const hid = `sec_${i}`;
        h.id = hid;
        const cls = h.tagName === "H3" ? "toc-h3" : "toc-h2";
        return `<li class="${cls}"><a href="#${hid}" data-hid="${hid}">${esc(h.textContent)}</a></li>`;
      }).join("");
      tocEl.querySelectorAll("a[data-hid]").forEach(a => {
        a.addEventListener("click", e => {
          e.preventDefault();
          document.getElementById(a.dataset.hid)?.scrollIntoView({ behavior: "smooth", block: "start" });
        });
      });
    }

    // Build Grouped Connections (Project Usage -> Typed Evolution/Comparison -> Other Backlinks)
    const relLabelMap = {
      applied_in: ["项目应用", "rel-applied"],
      compares: ["同类对比", "rel-compares"],
      extends: ["技术演进", "rel-extends"],
      supersedes: ["替代演进", "rel-supersedes"],
    };
    const seenConn = new Set();
    const projectLinks = [];
    const typedLinks = [];
    const otherBacklinks = [];

    const addTyped = (entry, dirLabel) => {
      const targetPage = resolveSlug(entry.slug);
      if (!targetPage || targetPage.slug === page.slug) return;
      const key = `${entry.type}:${targetPage.slug}`;
      if (seenConn.has(key)) return;
      seenConn.add(key);
      const [baseLbl, cls] = relLabelMap[entry.type] || [entry.type, ""];
      const item = { page: targetPage, badge: dirLabel || baseLbl, cls, note: entry.note || "" };
      if (entry.type === "applied_in" || (page.type !== "project" && targetPage.type === "project")) {
        projectLinks.push(item);
      } else {
        typedLinks.push(item);
      }
    };

    (page.relations_out || []).forEach(r => addTyped(r, ""));
    (page.relations_in || []).forEach(r => {
      const invLabel = r.type === "extends" ? "被后续扩展" : (r.type === "supersedes" ? "被替代" : "");
      addTyped(r, invLabel);
    });

    const typedSlugSet = new Set([...projectLinks, ...typedLinks].map(x => x.page.slug));
    (page.backlinks || []).forEach(s => {
      const bp = resolveSlug(s);
      if (!bp || bp.slug === page.slug || typedSlugSet.has(bp.slug)) return;
      if (page.type !== "project" && bp.type === "project") {
        projectLinks.push({ page: bp, badge: "项目引用", cls: "rel-applied", note: "" });
      } else {
        otherBacklinks.push({ page: bp, badge: "", cls: "", note: "" });
      }
    });

    const totalConns = projectLinks.length + typedLinks.length + otherBacklinks.length;
    document.getElementById("backlinks-cnt").textContent = totalConns;
    const blEl = document.getElementById("backlinks-list");

    const renderConnCard = it => `
      <div class="backlink-card" data-slug="${esc(it.page.slug)}">
        <div class="backlink-title">${it.badge ? `<span class="rel-tag ${it.cls}">${esc(it.badge)}</span>` : ""}${esc(it.page.title)}</div>
        <div class="backlink-sub">${esc(it.note || it.page.summary || it.page.rel_path)}</div>
      </div>
    `;

    if (!totalConns) {
      blEl.innerHTML = `<div style="font-size:12px;color:var(--ink-faint);">暂无关联页面</div>`;
    } else {
      let cHtml = "";
      if (projectLinks.length) {
        cHtml += `<div class="conn-group-label"><span>我的项目用到它</span><span>${projectLinks.length}</span></div>` +
          projectLinks.slice(0, 8).map(renderConnCard).join("");
      }
      if (typedLinks.length) {
        cHtml += `<div class="conn-group-label"><span>演进与同类对比</span><span>${typedLinks.length}</span></div>` +
          typedLinks.slice(0, 10).map(renderConnCard).join("");
      }
      if (otherBacklinks.length) {
        cHtml += `<div class="conn-group-label"><span>其他反向引用</span><span>${otherBacklinks.length}</span></div>` +
          otherBacklinks.slice(0, 14).map(renderConnCard).join("");
      }
      blEl.innerHTML = cHtml;
      blEl.querySelectorAll(".backlink-card[data-slug]").forEach(c => {
        c.addEventListener("click", () => S.router.navigateToPage(c.dataset.slug));
      });
    }

    drawLocalGraph(page);
    window.scrollTo({ top: 0, behavior: "instant" });
  }

  S.wiki = { renderArticle, drawLocalGraph };
})();
