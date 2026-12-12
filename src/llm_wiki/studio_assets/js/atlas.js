(() => {
  "use strict";

  const S = window.Studio;
  const { nodeColor } = S.utils;

  let atlasAnimId = 0;

  function initFullAtlas() {
    cancelAnimationFrame(atlasAnimId);
    const canvas = document.getElementById("atlas-canvas");
    if (!canvas) return;
    const rect = canvas.parentElement.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const W = rect.width;
    const H = rect.height;
    canvas.width = W * dpr;
    canvas.height = H * dpr;
    const ctx = canvas.getContext("2d");

    const pages = S.data.pages;
    const nodes = pages.map((p, i) => {
      const angle = i * 2.39996;
      const r = 26 * Math.sqrt(i + 1);
      const deg = (p.outlinks?.length || 0) + (p.backlinks?.length || 0);
      return {
        slug: p.slug,
        page: p,
        x: W / 2 + r * Math.cos(angle),
        y: H / 2 + r * Math.sin(angle),
        vx: 0,
        vy: 0,
        deg,
      };
    });

    const nmap = new Map(nodes.map(n => [n.slug, n]));
    const edges = [];
    pages.forEach(p => {
      (p.outlinks || []).forEach(t => {
        if (nmap.has(p.slug) && nmap.has(t) && p.slug !== t) {
          edges.push([nmap.get(p.slug), nmap.get(t)]);
        }
      });
    });

    let camX = 0, camY = 0, scale = 1.0;
    let dragging = false, lastX = 0, lastY = 0, moved = false;
    let hovered = null;

    const toWorld = (sx, sy) => [
      (sx - W / 2) / scale + W / 2 - camX,
      (sy - H / 2) / scale + H / 2 - camY,
    ];

    canvas.onwheel = e => {
      e.preventDefault();
      scale = Math.max(0.35, Math.min(3.2, scale * (e.deltaY < 0 ? 1.12 : 0.89)));
    };
    canvas.onmousedown = e => {
      dragging = true;
      moved = false;
      lastX = e.clientX;
      lastY = e.clientY;
      canvas.style.cursor = "grabbing";
    };
    window.onmouseup = () => {
      dragging = false;
      canvas.style.cursor = hovered ? "pointer" : "grab";
    };
    canvas.onmousemove = e => {
      const r = canvas.getBoundingClientRect();
      if (dragging) {
        const dx = (e.clientX - lastX) / scale;
        const dy = (e.clientY - lastY) / scale;
        if (Math.hypot(e.clientX - lastX, e.clientY - lastY) > 3) moved = true;
        camX += dx;
        camY += dy;
        lastX = e.clientX;
        lastY = e.clientY;
        return;
      }
      const [wx, wy] = toWorld(e.clientX - r.left, e.clientY - r.top);
      hovered = nodes.find(n => Math.hypot(n.x - wx, n.y - wy) < Math.max(7, 4 + Math.sqrt(n.deg) * 1.4)) || null;
      canvas.style.cursor = hovered ? "pointer" : "grab";
    };
    canvas.onclick = () => {
      if (!moved && hovered) {
        S.router.switchView("wiki");
        S.router.navigateToPage(hovered.slug);
      }
    };

    let simStep = 0;
    function frame() {
      if (S.state.currentView !== "atlas") return;
      simStep++;
      if (simStep < 220) {
        for (let i = 0; i < nodes.length; i++) {
          for (let j = i + 1; j < nodes.length; j++) {
            const a = nodes[i], b = nodes[j];
            const dx = b.x - a.x, dy = b.y - a.y;
            const d2 = dx * dx + dy * dy + 4;
            if (d2 > 90000) continue;
            const f = 520 / d2;
            a.vx -= dx * f; a.vy -= dy * f;
            b.vx += dx * f; b.vy += dy * f;
          }
        }
        edges.forEach(([a, b]) => {
          const dx = b.x - a.x, dy = b.y - a.y;
          const d = Math.hypot(dx, dy) || 1;
          const f = (d - 95) * 0.014;
          a.vx += (dx / d) * f; a.vy += (dy / d) * f;
          b.vx -= (dx / d) * f; b.vy -= (dy / d) * f;
        });
        nodes.forEach(n => {
          n.vx = (n.vx + (W / 2 - n.x) * 0.0022) * 0.82;
          n.vy = (n.vy + (H / 2 - n.y) * 0.0022) * 0.82;
          n.x += n.vx;
          n.y += n.vy;
        });
      }

      const isDark = document.documentElement.getAttribute("data-theme") === "dark";
      ctx.save();
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, W, H);
      ctx.translate(W / 2, H / 2);
      ctx.scale(scale, scale);
      ctx.translate(-W / 2 + camX, -H / 2 + camY);

      const neighborSet = new Set();
      if (hovered) {
        neighborSet.add(hovered.slug);
        edges.forEach(([a, b]) => {
          if (a === hovered) neighborSet.add(b.slug);
          if (b === hovered) neighborSet.add(a.slug);
        });
      }

      edges.forEach(([a, b]) => {
        const activeEdge = hovered && (a === hovered || b === hovered);
        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.lineTo(b.x, b.y);
        ctx.lineWidth = activeEdge ? 1.6 : 0.8;
        ctx.strokeStyle = activeEdge
          ? "#2563EB"
          : (hovered
              ? (isDark ? "rgba(255,255,255,0.04)" : "rgba(15,23,42,0.04)")
              : (isDark ? "rgba(255,255,255,0.12)" : "rgba(15,23,42,0.12)"));
        ctx.stroke();
      });

      nodes.forEach(n => {
        const dimmed = hovered && !neighborSet.has(n.slug);
        const r = Math.min(13, 4.2 + Math.sqrt(n.deg) * 1.25);
        ctx.globalAlpha = dimmed ? 0.18 : 1.0;
        ctx.beginPath();
        ctx.arc(n.x, n.y, r, 0, Math.PI * 2);
        ctx.fillStyle = nodeColor(n.page);
        ctx.fill();
        if (hovered === n || n.page.project_role === "overview") {
          ctx.lineWidth = 2;
          ctx.strokeStyle = isDark ? "#ECE8E1" : "#1C1917";
          ctx.stroke();
        }
        if (
          hovered === n
          || (!hovered && (n.deg >= 7 || n.page.type === "paper" || n.page.project_role === "overview"))
          || (hovered && neighborSet.has(n.slug))
        ) {
          ctx.font = hovered === n ? "600 12px Inter, PingFang SC, sans-serif" : "400 10.5px Inter, PingFang SC, sans-serif";
          ctx.fillStyle = isDark ? "#ECE8E1" : "#1C1917";
          ctx.fillText(n.page.title.slice(0, 26), n.x + r + 5, n.y + 3.5);
        }
      });

      ctx.globalAlpha = 1.0;
      ctx.restore();
      atlasAnimId = requestAnimationFrame(frame);
    }
    frame();
  }

  S.atlas = { initFullAtlas };
})();
