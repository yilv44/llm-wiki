(() => {
  "use strict";

  const S = window.Studio;
  const { esc, resolveSlug } = S.utils;

  // Transform Obsidian wikilinks + protect math/code before Markdown parsing
  function renderMarkdownHtml(md) {
    const fences = [];
    const icodes = [];
    const maths = [];

    // 1. Protect fenced code blocks
    let text = (md || "").replace(/```[\s\S]*?```/g, m => {
      fences.push(m);
      return `\x00FENCE_${fences.length - 1}\x00`;
    });

    // 2. Protect inline code spans
    text = text.replace(/`[^`\n]+`/g, m => {
      icodes.push(m);
      return `\x00ICODE_${icodes.length - 1}\x00`;
    });

    // 3. Protect display math $$...$$ and inline math $...$ from Markdown mangling
    text = text.replace(/\$\$([\s\S]+?)\$\$/g, (raw, tex) => {
      maths.push({ raw, tex: tex.trim(), display: true });
      return `%%WIKIMATH${maths.length - 1}%%`;
    });
    text = text.replace(/\$(?!\s)([^\$\n]+?)(?<!\s)\$/g, (raw, tex) => {
      if (/^\d+(?:[.,]\d+)?$/.test(tex)) return raw;
      maths.push({ raw, tex, display: false });
      return `%%WIKIMATH${maths.length - 1}%%`;
    });

    // 4. Replace [[target|alias]] or [[target\|alias]] or [[target]]
    text = text.replace(/\[\[([^\[\]]+)\]\]/g, (_, inner) => {
      const normalized = inner.replace(/\\\|/g, "|");
      const parts = normalized.split("|");
      const rawTarget = parts[0].trim();
      const label = (parts[1] || rawTarget.split("/").pop()).trim();
      const found = resolveSlug(rawTarget);
      if (found) {
        return `<a href="#/page/${encodeURIComponent(found.slug)}" class="wikilink" data-slug="${esc(found.slug)}">${esc(label)}</a>`;
      }
      return `<span class="wikilink broken" title="未找到页面: ${esc(rawTarget)}">${esc(label)}</span>`;
    });

    // 5. Restore inline code & fenced code blocks for Marked
    text = text.replace(/\x00ICODE_(\d+)\x00/g, (_, idx) => icodes[Number(idx)]);
    text = text.replace(/\x00FENCE_(\d+)\x00/g, (_, idx) => fences[Number(idx)]);

    let html = "";
    if (window.marked) {
      window.marked.setOptions({ gfm: true, breaks: false });
      html = window.marked.parse(text);
    } else {
      html = "<div class='raw-pre'>" + esc(text) + "</div>";
    }

    // 6. Render protected math expressions via KaTeX (or escaped fallback offline)
    html = html.replace(/%%WIKIMATH(\d+)%%/g, (_, idx) => {
      const m = maths[Number(idx)];
      if (!m) return "";
      if (window.katex) {
        try {
          return window.katex.renderToString(m.tex, { displayMode: m.display, throwOnError: false });
        } catch (_) {}
      }
      return `<code class="mono">${esc(m.raw)}</code>`;
    });

    // 7. Upgrade Obsidian blockquotes starting with [!WARNING] / [!NOTE] into styled Callouts
    html = html.replace(
      /<blockquote>\s*<p>\[!(WARNING|NOTE|TIP|IMPORTANT|CAUTION)\][ \t]*([^\n]*?)(?:\n([\s\S]*?))?<\/p>([\s\S]*?)<\/blockquote>/gi,
      (_, kind, titleLine, firstBody, moreBlocks) => {
        const k = (kind.toLowerCase() === "warning" || kind.toLowerCase() === "caution") ? "warning" : "note";
        const heading = (titleLine || "").trim() || kind;
        const bodyHtml = (firstBody ? `<p>${firstBody.trim()}</p>` : "") + (moreBlocks || "");
        return `<div class="callout callout-${k}"><div class="callout-title">${heading}</div>${bodyHtml}</div>`;
      }
    );
    // 8. Rewrite Obsidian relative wiki/assets image paths to Studio's wiki-assets/ directory
    html = html.replace(
      /(<img\b[^>]*\bsrc=["'])(?:\.\.\/assets\/|\.\.\/\.\.\/wiki\/assets\/|wiki\/assets\/)([^"']+)(["'])/gi,
      "$1wiki-assets/$2$3"
    );
    return html;
  }

  function bindWikilinks(root) {
    const popEl = document.getElementById("hover-popover");
    root.querySelectorAll("a.wikilink[data-slug]").forEach(a => {
      a.addEventListener("click", e => {
        e.preventDefault();
        popEl.classList.remove("show");
        S.router.navigateToPage(a.dataset.slug);
      });
      a.addEventListener("mouseenter", () => {
        const p = resolveSlug(a.dataset.slug);
        if (!p) return;
        const st = p.status === "superseded" ? `<span class="badge badge-superseded">superseded</span>` : "";
        popEl.innerHTML = `
          <div style="display:flex;gap:6px;align-items:center;">
            <span class="badge badge-${esc(p.type)}">${esc(p.project_role || p.type)}</span>${st}
          </div>
          <div class="pop-title">${esc(p.title)}</div>
          <div class="pop-sum">${esc(p.summary || p.body.slice(0, 140) + "…")}</div>
        `;
        const rect = a.getBoundingClientRect();
        const left = Math.min(window.innerWidth - 360, Math.max(12, rect.left));
        const top = rect.bottom + 8 + 180 > window.innerHeight ? Math.max(12, rect.top - 150) : rect.bottom + 8;
        popEl.style.left = left + "px";
        popEl.style.top = top + "px";
        popEl.classList.add("show");
      });
      a.addEventListener("mouseleave", () => popEl.classList.remove("show"));
    });
  }

  async function enhanceArticleDom(container) {
    // 1. Convert ```mermaid code blocks into rendered diagrams
    const mermaidBlocks = container.querySelectorAll("pre > code.language-mermaid");
    if (mermaidBlocks.length && window.mermaid) {
      const isDark = document.documentElement.getAttribute("data-theme") === "dark";
      window.mermaid.initialize({
        startOnLoad: false,
        theme: isDark ? "dark" : "neutral",
        fontFamily: "Inter, PingFang SC, sans-serif",
      });
      let idx = 0;
      for (const codeEl of mermaidBlocks) {
        const pre = codeEl.parentElement;
        const box = document.createElement("div");
        box.className = "mermaid-box";
        const graphDef = codeEl.textContent;
        try {
          const { svg } = await window.mermaid.render(`mmd_${Date.now()}_${idx++}`, graphDef);
          box.innerHTML = svg;
          pre.replaceWith(box);
        } catch (_) {}
      }
    }

    // 2. Render LaTeX math via KaTeX auto-render
    if (window.renderMathInElement) {
      try {
        window.renderMathInElement(container, {
          delimiters: [
            { left: "$$", right: "$$", display: true },
            { left: "$", right: "$", display: false },
            { left: "\\[", right: "\\]", display: true },
            { left: "\\(", right: "\\)", display: false },
          ],
          throwOnError: false,
        });
      } catch (_) {}
    }

    // 3. Bind internal wikilinks & hover popovers
    bindWikilinks(container);

    // 4. Bind click-to-zoom lightbox on all rendered figures/images
    const lb = document.getElementById("img-lightbox");
    const lbImg = document.getElementById("img-lightbox-target");
    if (lb && lbImg) {
      container.querySelectorAll("img").forEach(img => {
        img.addEventListener("click", () => {
          lbImg.src = img.src;
          lbImg.alt = img.alt || "";
          lb.classList.add("open");
        });
      });
    }
  }

  S.md = { renderMarkdownHtml, enhanceArticleDom, bindWikilinks };
})();
