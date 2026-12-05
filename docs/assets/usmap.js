/* USMap: neon contiguous-US basemap with collision-avoiding airport labels, zoom and pan.
 * Geometry is pre-projected (Albers equal-area conic) into a 960x600 frame by scripts/build_geo.py,
 * so the browser only scales and translates. No dependencies, no network calls beyond the JSON files.
 */
(() => {
  "use strict";

  const FONT = '"JetBrains Mono", ui-monospace, Menlo, Consolas, monospace';

  function create(canvas, basemap, airports, opts = {}) {
    const [FW, FH] = basemap.frame;
    const map = {
      canvas, basemap, airports, w: 0, h: 0, dpr: 1, k: 1, ox: 0, oy: 0,
      zoom: 1, panX: 0, panY: 0, labels: [], bg: document.createElement("canvas"),
      onChange: opts.onChange || (() => {}),
      nodeRadius: opts.nodeRadius || (() => 3),
    };

    map.toScreen = (x, y) => [map.ox + x * map.k, map.oy + y * map.k];
    map.toFrame = (sx, sy) => [(sx - map.ox) / map.k, (sy - map.oy) / map.k];

    function fit(keepView) {
      const r = canvas.getBoundingClientRect();
      map.dpr = Math.min(2, devicePixelRatio || 1);
      map.w = r.width; map.h = r.height;
      canvas.width = r.width * map.dpr; canvas.height = r.height * map.dpr;
      map.k0 = Math.min(r.width / FW, r.height / FH);
      map.k = map.k0 * map.zoom;
      if (!keepView || map.zoom === 1) {
        map.zoom = keepView ? map.zoom : 1;
        map.k = map.k0 * map.zoom;
        map.ox = (r.width - FW * map.k) / 2; map.oy = (r.height - FH * map.k) / 2;
      }
      renderBackground();
      layoutLabels();
      map.onChange();
    }

    function tracePath(ctx, rings) {
      for (const ring of rings) {
        for (let i = 0; i < ring.length; i += 2) {
          const [sx, sy] = map.toScreen(ring[i], ring[i + 1]);
          if (i === 0) ctx.moveTo(sx, sy); else ctx.lineTo(sx, sy);
        }
        ctx.closePath();
      }
    }

    function renderBackground() {
      const bg = map.bg, dpr = map.dpr;
      bg.width = map.w * dpr; bg.height = map.h * dpr;
      const ctx = bg.getContext("2d");
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      // land fill + outer glow
      ctx.save();
      ctx.beginPath(); tracePath(ctx, basemap.nation);
      const g = ctx.createLinearGradient(0, 0, map.w, map.h);
      g.addColorStop(0, "rgba(20,10,40,0.85)"); g.addColorStop(0.5, "rgba(8,14,34,0.85)"); g.addColorStop(1, "rgba(18,6,30,0.85)");
      ctx.fillStyle = g; ctx.fill();
      ctx.shadowColor = "rgba(168,85,247,0.8)"; ctx.shadowBlur = 18;
      ctx.strokeStyle = "rgba(190,120,255,0.75)"; ctx.lineWidth = 1.6; ctx.stroke();
      ctx.restore();
      // state borders
      ctx.save();
      ctx.beginPath();
      for (const s of basemap.states) tracePath(ctx, s.rings);
      ctx.shadowColor = "rgba(34,228,255,0.55)"; ctx.shadowBlur = 6;
      ctx.strokeStyle = "rgba(34,228,255,0.30)"; ctx.lineWidth = 0.7; ctx.stroke();
      ctx.restore();
      // graticule-ish scanlines for texture
      ctx.fillStyle = "rgba(255,255,255,0.015)";
      for (let y = 0; y < map.h; y += 3) ctx.fillRect(0, y, map.w, 1);
    }

    /* ---------------- labels: greedy placement with candidate offsets and leader lines */
    function layoutLabels() {
      const placed = [], out = [], dots = [];
      const items = airports.map((a) => {
        const [sx, sy] = map.toScreen(a.x, a.y);
        return { a, sx, sy };
      });
      for (const it of items) dots.push({ x: it.sx, y: it.sy, r: map.nodeRadius(it.a) + 2 });
      const tier = (a) => (a.role === "superhub" ? 0 : a.role === "regional" ? 1 : a.role === "gateway" ? 2 : 3);
      items.sort((p, q) => tier(p.a) - tier(q.a) || (p.a.prominent ? -1 : q.a.prominent ? 1 : 0) || (p.a.rank ?? 999) - (q.a.rank ?? 999));
      const ctx = canvas.getContext("2d");
      const dirs = [[1, -1], [1, 1], [-1, -1], [-1, 1], [1, 0], [-1, 0], [0, -1], [0, 1], [2, -1], [-2, -1], [2, 1], [-2, 1]];
      const radii = [5, 12, 22, 34, 48, 64];
      const hit = (b) => placed.some((p) => b.x < p.x + p.w + 2 && b.x + b.w + 2 > p.x && b.y < p.y + p.h + 1 && b.y + b.h + 1 > p.y)
        || dots.some((d) => d.x > b.x - d.r && d.x < b.x + b.w + d.r && d.y > b.y - d.r && d.y < b.y + b.h + d.r)
        || b.x < 2 || b.y < 2 || b.x + b.w > map.w - 2 || b.y + b.h > map.h - 2;
      for (const it of items) {
        const t = tier(it.a), size = (it.a.prominent ? 14 : [13, 12, 10.5, it.a.mustLabel ? 10.5 : 9.5][t]) * Math.min(1.35, Math.sqrt(map.zoom));
        ctx.font = `${t <= 1 || it.a.prominent ? 700 : 600} ${size}px ${FONT}`;
        const w = ctx.measureText(it.a.code).width + 2, h = size + 1;
        let best = null;
        outer: for (const r of radii) {
          for (const [dx, dy] of dirs) {
            const cx = it.sx + dx * r * (dx === 0 ? 0 : 1), cy = it.sy + dy * r * 0.8;
            const x = dx > 0 ? cx + 3 : dx < 0 ? cx - w - 3 : cx - w / 2;
            const y = dy > 0 ? cy + 2 : dy < 0 ? cy - h - 2 : cy - h / 2;
            const box = { x, y, w, h };
            if (!hit(box)) { best = { box, leader: r > 12 }; break outer; }
          }
        }
        if (!best) {
          if (t === 3 && !it.a.mustLabel) continue;
          best = { box: { x: it.sx + 4, y: it.sy - h - 2, w, h }, leader: false };
        }
        placed.push(best.box);
        out.push({ ...it, ...best, size, t, vis: t === 3 && it.a.mustLabel ? 2 : t });
      }
      map.labels = out;
    }

    map.labelFor = (code) => map.labels.find((l) => l.a.code === code) || null;
    map.drawBase = (ctx) => {
      ctx.drawImage(map.bg, 0, 0, map.w, map.h);
    };

    map.drawAirports = (ctx, now) => {
      for (const l of map.labels) {
        if (l.a.role) continue;
        ctx.fillStyle = "rgba(200,190,255,0.55)";
        ctx.beginPath(); ctx.arc(l.sx, l.sy, 1.8, 0, Math.PI * 2); ctx.fill();
      }
      for (const a of airports) {
        if (a.role || map.labels.some((l) => l.a === a)) continue;
        const [sx, sy] = map.toScreen(a.x, a.y);
        ctx.fillStyle = "rgba(200,190,255,0.4)";
        ctx.beginPath(); ctx.arc(sx, sy, 1.5, 0, Math.PI * 2); ctx.fill();
      }
    };

    map.drawLabels = (ctx) => {
      ctx.textBaseline = "top"; ctx.textAlign = "left";
      for (const l of map.labels) {
        const { box } = l;
        if (l.leader) {
          const cx = Math.max(box.x, Math.min(l.sx, box.x + box.w)), cy = Math.max(box.y, Math.min(l.sy, box.y + box.h));
          ctx.strokeStyle = l.t <= 2 ? "rgba(34,228,255,0.55)" : "rgba(160,150,220,0.35)"; ctx.lineWidth = 0.8;
          ctx.beginPath(); ctx.moveTo(l.sx, l.sy); ctx.lineTo(cx, cy); ctx.stroke();
        }
        const color = l.a.prominent ? "#ffffff" : l.t === 3 && l.vis === 2 ? "#ecd9ff" : ["#ffffff", "#e9fbff", "#bfefff", "rgba(190,180,240,0.62)"][l.t];
        const glow = l.t === 0 || l.a.prominent ? "rgba(255,43,214,0.95)" : l.t === 1 ? "rgba(34,228,255,0.9)" : l.t === 2 ? "rgba(47,123,255,0.7)" : l.vis === 2 ? "rgba(168,85,247,0.85)" : "rgba(0,0,0,0)";
        ctx.font = `${l.t <= 1 || l.a.prominent ? 700 : 600} ${l.size}px ${FONT}`;
        if (l.vis === 2 && l.t === 3) { ctx.fillStyle = "rgba(236,217,255,0.9)"; ctx.beginPath(); ctx.arc(l.sx, l.sy, 2.2, 0, Math.PI * 2); ctx.fill(); }
        ctx.shadowColor = glow; ctx.shadowBlur = l.t <= 1 || l.a.prominent ? 10 : l.vis === 2 ? 5 : 0;
        ctx.lineWidth = 3; ctx.strokeStyle = "rgba(4,5,12,0.85)"; ctx.lineJoin = "round";
        const sb = ctx.shadowBlur; ctx.shadowBlur = 0; ctx.strokeText(l.a.code, box.x + 1, box.y); ctx.shadowBlur = sb;
        ctx.fillStyle = color; ctx.fillText(l.a.code, box.x + 1, box.y);
      }
      ctx.shadowBlur = 0; ctx.textBaseline = "alphabetic";
    };

    /* ---------------- zoom & pan */
    function zoomAt(sx, sy, factor) {
      const nz = Math.max(1, Math.min(6, map.zoom * factor));
      if (nz === 1) { map.zoom = 1; fit(false); return; }
      const fx = (sx - map.ox) / map.k, fy = (sy - map.oy) / map.k;
      map.zoom = nz; map.k = map.k0 * nz;
      map.ox = sx - fx * map.k; map.oy = sy - fy * map.k;
      fit(true);
    }
    canvas.addEventListener("wheel", (e) => { e.preventDefault(); const r = canvas.getBoundingClientRect(); zoomAt(e.clientX - r.left, e.clientY - r.top, e.deltaY < 0 ? 1.18 : 1 / 1.18); }, { passive: false });
    let drag = null;
    canvas.addEventListener("mousedown", (e) => { drag = { x: e.clientX, y: e.clientY, ox: map.ox, oy: map.oy }; });
    addEventListener("mouseup", () => { drag = null; });
    addEventListener("mousemove", (e) => {
      if (!drag || map.zoom === 1) return;
      map.ox = drag.ox + e.clientX - drag.x; map.oy = drag.oy + e.clientY - drag.y; fit(true);
    });
    canvas.addEventListener("dblclick", () => fit(false));
    map.zoomTo = (fx, fy, z) => {
      map.zoom = Math.max(1, Math.min(6, z)); map.k = map.k0 * map.zoom;
      map.ox = map.w / 2 - fx * map.k; map.oy = map.h / 2 - fy * map.k;
      fit(true);
    };
    map.reset = () => fit(false);

    map.fit = fit;
    fit(false);
    addEventListener("resize", () => fit(true));
    return map;
  }

  window.USMap = { create, load: (url) => fetch(url).then((r) => r.json()) };
})();
