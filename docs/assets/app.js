/* FlowCast animated dashboard.
 * Reads data/flowcast.json (written by `flowcast export-web` from real model runs) and animates it.
 * No dependencies, no server: canvas for the network, SVG for the forecast.
 */
(() => {
  "use strict";

  const C = {
    green: "#00ff9c", blue: "#2f7bff", cyan: "#22e4ff", purple: "#a855f7",
    fuchsia: "#ff2bd6", gold: "#ffc53d", ink: "#e8ecff", muted: "#8a90b2", dim: "#4b5175",
  };
  const RAMP = [[0, [0, 255, 156]], [0.5, [47, 123, 255]], [0.78, [168, 85, 247]], [1, [255, 43, 214]]];
  const params = new URLSearchParams(location.search);
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const $ = (id) => document.getElementById(id);
  const lerp = (a, b, t) => a + (b - a) * t;
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const ease = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
  const fmt = (v, d = 0) => v.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
  const pct = (v, d = 1) => `${(v * 100).toFixed(d)}%`;
  const fmtDate = (s, opts) => new Date(`${s}T12:00:00`).toLocaleDateString("en-US", opts);

  function rampRGB(u) {
    u = clamp(u, 0, 1);
    for (let i = 1; i < RAMP.length; i++) {
      if (u <= RAMP[i][0]) {
        const [u0, c0] = RAMP[i - 1], [u1, c1] = RAMP[i];
        const t = (u - u0) / (u1 - u0);
        return c0.map((c, k) => Math.round(lerp(c, c1[k], t)));
      }
    }
    return RAMP[RAMP.length - 1][1];
  }
  const rgba = (rgb, a) => `rgba(${rgb[0]},${rgb[1]},${rgb[2]},${a})`;

  /* ------------------------------------------------------------------ matrix rain */
  function startRain() {
    const cv = $("rain"), ctx = cv.getContext("2d");
    const glyphs = "アイウエオカキクケコサシスセソタチツテトナニヌネノ0123456789ΣΔπ∞<>{}=+".split("");
    let cols = [], size = 16;
    const resize = () => {
      cv.width = innerWidth; cv.height = innerHeight;
      cols = Array.from({ length: Math.ceil(cv.width / size) }, () => Math.random() * -50);
    };
    resize(); addEventListener("resize", resize);
    let last = 0;
    const tick = (ts) => {
      if (ts - last > 55) {
        last = ts;
        ctx.fillStyle = "rgba(4,5,10,0.12)"; ctx.fillRect(0, 0, cv.width, cv.height);
        ctx.font = `${size - 2}px monospace`;
        cols.forEach((y, i) => {
          const ch = glyphs[(Math.random() * glyphs.length) | 0];
          ctx.fillStyle = Math.random() < 0.04 ? C.fuchsia : Math.random() < 0.08 ? C.cyan : C.green;
          ctx.fillText(ch, i * size, y * size);
          cols[i] = y * size > cv.height && Math.random() > 0.975 ? 0 : y + 1;
        });
      }
      if (!reduceMotion) requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  }

  /* ------------------------------------------------------------------ tweened state */
  const state = {
    data: null, view: "base", dayIndex: null, transition: null,
    arcs: {},      // id -> {flow, util, mv, added} currently displayed
    hubs: {},      // hub -> util displayed
    kpi: {},       // displayed KPI numbers
    particles: {}, // arc id -> [{t, a, born}]
    unitsPerParticle: 1,
  };

  function targetFor(view, dayIndex) {
    const d = state.data;
    if (dayIndex !== null) return { ...d.days[dayIndex], label: `Base plan · ${fmtDate(d.days[dayIndex].date, { weekday: "short", day: "2-digit", month: "short" })}` };
    const s = d.scenarios[view];
    const date = d.forecast.dates[d.forecast.peak_index];
    return { ...s, label: `${s.label} · peak day ${fmtDate(date, { weekday: "short", day: "2-digit", month: "short" })}` };
  }

  function setView(view, dayIndex = null) {
    const tgt = targetFor(view, dayIndex);
    const from = { arcs: JSON.parse(JSON.stringify(state.arcs)), hubs: { ...state.hubs }, kpi: { ...state.kpi } };
    state.view = view; state.dayIndex = dayIndex;
    state.transition = { from, to: tgt, start: performance.now(), dur: reduceMotion ? 1 : 1400 };
    document.querySelectorAll("#scenarioButtons button").forEach((b) => b.classList.toggle("on", dayIndex === null && b.dataset.view === view));
    document.querySelectorAll(".day").forEach((el, i) => el.classList.toggle("on", i === dayIndex));
    $("mapSub").textContent = tgt.label;
    renderBars(tgt);
    renderKpiSubs(tgt);
    drawSurgeMarker(dayIndex === null && view === "surge");
  }

  function stepTransition(now) {
    const tr = state.transition;
    if (!tr) return;
    const t = ease(clamp((now - tr.start) / tr.dur, 0, 1));
    for (const id in tr.to.arcs) {
      const a = tr.from.arcs[id] || { flow: 0, util: 0, mv: 0, added: 0 }, b = tr.to.arcs[id];
      state.arcs[id] = {
        flow: lerp(a.flow, b.flow, t), util: lerp(a.util, b.utilization, t),
        mv: lerp(a.mv, b.marginal_value, t), added: lerp(a.added, b.added, t), capacity: b.capacity,
      };
    }
    for (const h in tr.to.hubs) state.hubs[h] = lerp(tr.from.hubs[h] || 0, tr.to.hubs[h], t);
    const k = tr.to.kpis;
    const base = state.data.scenarios.base.kpis;
    const targets = {
      demand: k.demand, cost: k.total_cost, service: k.service_level, unserved: k.unserved,
      flex: k.flex_used, delta: k.total_cost - (state.dayIndex === null ? base.total_cost : k.total_cost),
    };
    for (const key in targets) state.kpi[key] = lerp(tr.from.kpi[key] ?? 0, targets[key], t);
    updateKpis();
    if (t >= 1) state.transition = null;
  }

  /* ------------------------------------------------------------------ KPIs */
  const KPI_DEFS = [
    ["demand", "Peak-day demand", C.cyan, (v) => fmt(v)],
    ["cost", "Plan cost / day", C.fuchsia, (v) => fmt(v)],
    ["service", "Service level", C.green, (v) => pct(v, 2)],
    ["unserved", "Unserved units", C.gold, (v) => fmt(v, 1)],
    ["flex", "Flex capacity used", C.purple, (v) => fmt(v)],
    ["delta", "Δ cost vs base", C.blue, (v) => `${v > 0.5 ? "+" : ""}${fmt(v)}`],
  ];
  function buildKpis() {
    $("kpis").innerHTML = KPI_DEFS.map(([key, label, color]) =>
      `<div class="kpi" style="--accent:${color}"><div class="k">${label}</div><div class="v" id="kv-${key}">–</div><div class="s" id="ks-${key}">&nbsp;</div></div>`).join("");
  }
  function updateKpis() {
    for (const [key, , , f] of KPI_DEFS) $(`kv-${key}`).textContent = f(state.kpi[key] ?? 0);
  }
  function renderKpiSubs(tgt) {
    const d = state.data, k = tgt.kpis;
    $("ks-demand").textContent = state.dayIndex === null ? `${tgt.label.split("·")[1].trim()}` : "forecast for this day";
    $("ks-cost").textContent = `transport ${fmt(k.transport_cost)}`;
    $("ks-service").textContent = `${fmt(k.served)} of ${fmt(k.demand)} units served`;
    $("ks-unserved").textContent = k.unserved > 0.05 ? "capacity exhausted on some lanes" : "every lane fully served";
    $("ks-flex").textContent = state.dayIndex === null && state.view === "flex" ? `of a ${fmt(tgt.flex_pool)}-unit pool` : "no flex pool in this view";
    const dc = k.total_cost - d.scenarios.base.kpis.total_cost;
    $("ks-delta").innerHTML = state.dayIndex !== null ? "week view: n/a" :
      dc > 0.5 ? `<span class="up">costlier than base</span>` : dc < -0.5 ? `<span class="down">saving vs base</span>` : "this is the base plan";
  }

  /* ------------------------------------------------------------------ network canvas */
  const net = { cv: null, ctx: null, w: 0, h: 0, dpr: 1, pos: {}, geom: {}, hover: null };

  function layout() {
    const wrap = net.cv.parentElement;
    net.dpr = Math.min(window.devicePixelRatio || 1, 2);
    net.w = wrap.clientWidth; net.h = wrap.clientHeight;
    net.cv.width = net.w * net.dpr; net.cv.height = net.h * net.dpr;
    net.ctx.setTransform(net.dpr, 0, 0, net.dpr, 0, 0);
    const nodes = state.data.network.nodes;
    const xs = nodes.map((n) => n.x), ys = nodes.map((n) => n.y);
    const pad = 38, minX = Math.min(...xs), maxX = Math.max(...xs), minY = Math.min(...ys), maxY = Math.max(...ys);
    const s = Math.min((net.w - 2 * pad) / (maxX - minX), (net.h - 2 * pad) / (maxY - minY));
    const ox = (net.w - s * (maxX - minX)) / 2, oy = (net.h - s * (maxY - minY)) / 2;
    for (const n of nodes) net.pos[n.id] = { x: ox + (n.x - minX) * s, y: net.h - (oy + (n.y - minY) * s), kind: n.kind };
    for (const a of state.data.network.arcs) {
      const p = net.pos[a.src], q = net.pos[a.dst];
      const mx = (p.x + q.x) / 2, my = (p.y + q.y) / 2, dx = q.x - p.x, dy = q.y - p.y;
      const len = Math.hypot(dx, dy);
      const c = { x: mx - dy * 0.12, y: my + dx * 0.12 }; // bend left, matches the static charts
      net.geom[a.id] = { p, q, c, len: len * 1.02, src: a.src, dst: a.dst };
    }
  }

  const bez = (g, t) => {
    const u = 1 - t;
    return { x: u * u * g.p.x + 2 * u * t * g.c.x + t * t * g.q.x, y: u * u * g.p.y + 2 * u * t * g.c.y + t * t * g.q.y };
  };
  const bezTan = (g, t) => ({ x: 2 * (1 - t) * (g.c.x - g.p.x) + 2 * t * (g.q.x - g.c.x), y: 2 * (1 - t) * (g.c.y - g.p.y) + 2 * t * (g.q.y - g.c.y) });

  function syncParticles(dt) {
    for (const id in state.arcs) {
      const want = Math.round(state.arcs[id].flow / state.unitsPerParticle);
      const list = (state.particles[id] ||= []);
      const alive = list.filter((p) => !p.dying);
      if (alive.length < want) {
        for (let i = alive.length; i < want; i++) list.push({ t: Math.random(), a: 0, dying: false });
      } else if (alive.length > want) {
        for (let i = 0; i < alive.length - want; i++) alive[i].dying = true;
      }
      const g = net.geom[id], speed = 62 / g.len; // ~62 px/s along the arc
      for (const p of list) {
        p.t += speed * dt;
        if (p.t > 1) p.t -= 1;
        p.a = p.dying ? p.a - dt * 2.2 : Math.min(1, p.a + dt * 1.6);
      }
      state.particles[id] = list.filter((p) => p.a > 0 || !p.dying);
    }
  }

  function drawNetwork(now, dt) {
    const ctx = net.ctx;
    ctx.clearRect(0, 0, net.w, net.h);
    const maxFlow = state.maxFlow;
    // arcs
    ctx.lineCap = "round";
    for (const id in net.geom) {
      const g = net.geom[id], a = state.arcs[id];
      ctx.beginPath(); ctx.moveTo(g.p.x, g.p.y); ctx.quadraticCurveTo(g.c.x, g.c.y, g.q.x, g.q.y);
      if (!a || a.flow < 0.5) {
        ctx.strokeStyle = "rgba(120,120,190,0.10)"; ctx.lineWidth = 0.8; ctx.shadowBlur = 0; ctx.stroke();
        continue;
      }
      const rgb = rampRGB(a.util), w = 0.8 + 4.2 * (a.flow / maxFlow);
      const hot = a.util >= 0.98;
      ctx.strokeStyle = rgba(rgb, hot ? 0.55 + 0.25 * Math.sin(now / 260) : 0.38);
      ctx.lineWidth = w; ctx.shadowColor = rgba(rgb, 0.9); ctx.shadowBlur = hot ? 16 : 8;
      if (net.hover && net.hover.type === "arc" && net.hover.id === id) { ctx.lineWidth = w + 2.5; ctx.strokeStyle = rgba(rgb, 0.95); }
      ctx.stroke();
      if (a.added > 0.5) { // flex capacity: dashed gold sleeve
        ctx.setLineDash([4, 6]); ctx.lineDashOffset = -now / 40; ctx.strokeStyle = "rgba(255,197,61,0.75)";
        ctx.lineWidth = w + 5; ctx.shadowColor = C.gold; ctx.shadowBlur = 10; ctx.stroke(); ctx.setLineDash([]);
      }
    }
    // particles ("packages")
    syncParticles(dt);
    ctx.shadowBlur = 10;
    for (const id in state.particles) {
      const g = net.geom[id], a = state.arcs[id];
      if (!a) continue;
      const rgb = rampRGB(a.util);
      for (const p of state.particles[id]) {
        const pt = bez(g, p.t), tan = bezTan(g, p.t), ang = Math.atan2(tan.y, tan.x);
        ctx.save(); ctx.translate(pt.x, pt.y); ctx.rotate(ang);
        ctx.globalAlpha = p.a; ctx.fillStyle = "#ffffff"; ctx.shadowColor = rgba(rgb, 1);
        ctx.fillRect(-2.6, -1.8, 5.2, 3.6);
        ctx.restore();
      }
    }
    ctx.globalAlpha = 1;
    // nodes
    for (const id in net.pos) {
      const n = net.pos[id];
      if (n.kind === "hub") {
        const u = state.hubs[id] || 0, rgb = rampRGB(u);
        const pulse = 1 + (0.06 + 0.22 * u) * (0.5 + 0.5 * Math.sin(now / (520 - 300 * u)));
        const r = 17;
        const grd = ctx.createRadialGradient(n.x, n.y, 2, n.x, n.y, r * 2.6 * pulse);
        grd.addColorStop(0, rgba(rgb, 0.55)); grd.addColorStop(1, rgba(rgb, 0));
        ctx.fillStyle = grd; ctx.shadowBlur = 0;
        ctx.beginPath(); ctx.arc(n.x, n.y, r * 2.6 * pulse, 0, Math.PI * 2); ctx.fill();
        ctx.fillStyle = "#0b1030"; ctx.strokeStyle = C.blue; ctx.lineWidth = 2; ctx.shadowColor = C.blue; ctx.shadowBlur = 14;
        ctx.beginPath(); ctx.arc(n.x, n.y, r, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
        ctx.strokeStyle = rgba(rgb, 1); ctx.lineWidth = 3.5; ctx.shadowColor = rgba(rgb, 1); // utilization ring
        ctx.beginPath(); ctx.arc(n.x, n.y, r + 5, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * u); ctx.stroke();
        ctx.shadowBlur = 0; ctx.fillStyle = "#fff"; ctx.font = "700 11px JetBrains Mono, monospace"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
        ctx.fillText(id, n.x, n.y);
        ctx.fillStyle = rgba(rgb, 1); ctx.font = "600 10px JetBrains Mono, monospace";
        ctx.fillText(pct(u, 0), n.x, n.y + r + 15);
      } else {
        const col = n.kind === "origin" ? C.cyan : C.purple;
        ctx.fillStyle = col; ctx.shadowColor = col; ctx.shadowBlur = 12;
        ctx.beginPath();
        if (n.kind === "origin") ctx.rect(n.x - 6, n.y - 6, 12, 12);
        else { ctx.moveTo(n.x, n.y - 8); ctx.lineTo(n.x + 7.5, n.y + 6); ctx.lineTo(n.x - 7.5, n.y + 6); ctx.closePath(); }
        ctx.fill();
        ctx.shadowBlur = 0; ctx.fillStyle = C.ink; ctx.font = "600 10.5px JetBrains Mono, monospace"; ctx.textAlign = "center"; ctx.textBaseline = "bottom";
        ctx.fillText(id, n.x, n.y - 10);
      }
    }
    ctx.shadowBlur = 0;
  }

  function hitTest(mx, my) {
    for (const id in net.pos) {
      const n = net.pos[id];
      if (Math.hypot(mx - n.x, my - n.y) < (n.kind === "hub" ? 22 : 10)) return { type: "node", id };
    }
    let best = null, bd = 7;
    for (const id in net.geom) {
      const a = state.arcs[id]; if (!a || a.flow < 0.5) continue;
      for (let i = 0; i <= 24; i++) {
        const pt = bez(net.geom[id], i / 24), d = Math.hypot(mx - pt.x, my - pt.y);
        if (d < bd) { bd = d; best = { type: "arc", id }; }
      }
    }
    return best;
  }
  function onMove(ev) {
    const r = net.cv.getBoundingClientRect(), mx = ev.clientX - r.left, my = ev.clientY - r.top;
    net.hover = hitTest(mx, my);
    const tip = $("tip");
    if (!net.hover) { tip.style.opacity = 0; return; }
    let html = "";
    if (net.hover.type === "arc") {
      const a = state.arcs[net.hover.id];
      html = `<b>${net.hover.id}</b><br>flow ${fmt(a.flow)} / cap ${fmt(a.capacity)}${a.added > 0.5 ? ` + ${fmt(a.added)} flex` : ""}<br>utilization ${pct(a.util, 0)} · marginal value ${a.mv.toFixed(2)}/unit`;
    } else {
      const id = net.hover.id, kind = net.pos[id].kind;
      const out = Object.entries(state.arcs).filter(([k]) => k.startsWith(`${id}->`)).reduce((s, [, v]) => s + v.flow, 0);
      const inn = Object.entries(state.arcs).filter(([k]) => k.endsWith(`->${id}`)).reduce((s, [, v]) => s + v.flow, 0);
      html = `<b>${id}</b> · ${kind}<br>inbound ${fmt(inn)} · outbound ${fmt(out)}` + (kind === "hub" ? `<br>inbound utilization ${pct(state.hubs[id], 0)}` : "");
    }
    tip.innerHTML = html; tip.style.opacity = 1;
    tip.style.left = `${clamp(mx + 14, 0, net.w - 220)}px`; tip.style.top = `${clamp(my + 12, 0, net.h - 70)}px`;
  }

  /* ------------------------------------------------------------------ forecast SVG */
  const SVGNS = "http://www.w3.org/2000/svg";
  const el = (tag, attrs, parent) => {
    const e = document.createElementNS(SVGNS, tag);
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  };
  const fcGeom = {};

  function drawForecast() {
    const d = state.data, svg = $("fc");
    svg.innerHTML = "";
    const W = 640, H = 270, L = 52, R = 14, T = 16, B = 28;
    const hist = d.history.slice(-35), f = d.forecast, q80 = f.band.q80, q95 = f.band.q95;
    const xsN = hist.length + f.values.length;
    const surge = d.scenarios.surge ? d.scenarios.surge.kpis.demand : 0;
    const allY = [...hist.map((h) => h.value), ...f.values.map((v) => v * (1 + q95)), ...f.values.map((v) => v * (1 - q95)), surge];
    const ymin = Math.min(...allY.filter((v) => v > 0)) * 0.92, ymax = Math.max(...allY) * 1.06;
    const X = (i) => L + (i / (xsN - 1)) * (W - L - R), Y = (v) => T + (1 - (v - ymin) / (ymax - ymin)) * (H - T - B);
    Object.assign(fcGeom, { X, Y, hist });
    const defs = el("defs", {}, svg);
    const glow = el("filter", { id: "glow", x: "-20%", y: "-20%", width: "140%", height: "140%" }, defs);
    el("feGaussianBlur", { stdDeviation: "3", result: "b" }, glow);
    const m = el("feMerge", {}, glow); el("feMergeNode", { in: "b" }, m); el("feMergeNode", { in: "SourceGraphic" }, m);
    const gg = el("g", { class: "grid" }, svg);
    for (let i = 0; i <= 4; i++) {
      const v = ymin + ((ymax - ymin) * i) / 4;
      el("line", { x1: L, x2: W - R, y1: Y(v), y2: Y(v) }, gg);
      el("text", { x: L - 8, y: Y(v) + 4, "text-anchor": "end" }, gg).textContent = fmt(Math.round(v / 100) * 100);
    }
    hist.forEach((h, i) => {
      if ((hist.length - 1 - i) % 7 === 0)
        el("text", { x: X(i), y: H - 8, "text-anchor": "middle" }, gg).textContent = fmtDate(h.date, { day: "2-digit", month: "short" });
    });
    el("text", { x: X(hist.length + f.values.length - 1), y: H - 8, "text-anchor": "end", fill: C.fuchsia }, gg).textContent = fmtDate(f.dates[f.dates.length - 1], { day: "2-digit", month: "short" });
    // forecast region
    el("rect", { x: X(hist.length - 0.5), y: T, width: X(xsN - 1) - X(hist.length - 0.5) + 6, height: H - T - B, fill: "rgba(255,43,214,0.05)" }, svg);
    // bands
    const idx = f.values.map((_, i) => hist.length + i);
    const band = (q, fill) => {
      const up = idx.map((x, i) => `${X(x)},${Y(f.values[i] * (1 + q))}`);
      const dn = idx.map((x, i) => `${X(x)},${Y(f.values[i] * (1 - q))}`).reverse();
      const anchor = `${X(hist.length - 1)},${Y(hist[hist.length - 1].value)}`;
      return el("polygon", { points: [anchor, ...up, ...dn].join(" "), fill, opacity: 0, style: "transition:opacity 1.2s ease 2.2s" }, svg);
    };
    const b95 = band(q95, "rgba(168,85,247,0.16)"), b80 = band(q80, "rgba(168,85,247,0.30)");
    const path = (pts, color, width, delay, dur) => {
      const p = el("path", { d: `M${pts.join(" L")}`, fill: "none", stroke: color, "stroke-width": width, "stroke-linejoin": "round", filter: "url(#glow)" }, svg);
      const len = p.getTotalLength();
      p.style.strokeDasharray = `${len}`; p.style.strokeDashoffset = `${len}`;
      p.style.transition = `stroke-dashoffset ${dur}s cubic-bezier(.4,.1,.2,1) ${delay}s`;
      return p;
    };
    const hp = path(hist.map((h, i) => `${X(i)},${Y(h.value)}`), C.green, 1.8, 0.1, 2.0);
    const fp = path([`${X(hist.length - 1)},${Y(hist[hist.length - 1].value)}`, ...idx.map((x, i) => `${X(x)},${Y(f.values[i])}`)], C.fuchsia, 2.6, 2.0, 1.2);
    const pk = hist.length + f.peak_index;
    const peak = el("circle", { cx: X(pk), cy: Y(f.values[f.peak_index]), r: 5, fill: C.fuchsia, filter: "url(#glow)", opacity: 0, style: "transition:opacity .5s ease 3.1s" }, svg);
    const pl = el("text", { x: X(pk) - 6, y: Y(f.values[f.peak_index] * (1 + q95)) - 8, "text-anchor": "end", fill: C.fuchsia, opacity: 0, style: "transition:opacity .5s ease 3.2s" }, svg);
    pl.textContent = `peak ${fmt(f.values[f.peak_index])}`;
    fcGeom.surge = el("g", { opacity: 0, style: "transition:opacity .6s" }, svg);
    requestAnimationFrame(() => requestAnimationFrame(() => {
      [hp, fp].forEach((p) => (p.style.strokeDashoffset = "0"));
      [b95, b80, peak, pl].forEach((e) => e.setAttribute("opacity", 1));
      peak.classList.add("pulse");
      if (!reduceMotion) peak.animate([{ r: 5 }, { r: 9 }, { r: 5 }], { duration: 1600, iterations: Infinity, delay: 3200 });
    }));
    const w = f.backtest_wape;
    $("fcSub").textContent = "per-lane Holt-Winters";
    $("fcNote").innerHTML = `Bands: <b>80%</b> ±${pct(q80)} and <b>95%</b> ±${pct(q95)}, ${f.band.method} (${f.band.samples} samples). ` +
      `Backtest WAPE <b>${pct(w.holt_winters)}</b> vs seasonal naive ${pct(w.seasonal_naive)}.`;
  }

  function drawSurgeMarker(on) {
    const g = fcGeom.surge; if (!g) return;
    g.innerHTML = "";
    if (on) {
      const f = state.data.forecast, s = state.data.scenarios.surge.kpis.demand, i = fcGeom.hist.length + f.peak_index;
      el("line", { x1: fcGeom.X(i), x2: fcGeom.X(i), y1: fcGeom.Y(f.values[f.peak_index]), y2: fcGeom.Y(s), stroke: C.gold, "stroke-dasharray": "3 3" }, g);
      el("circle", { cx: fcGeom.X(i), cy: fcGeom.Y(s), r: 5, fill: C.gold, filter: "url(#glow)" }, g);
      el("text", { x: fcGeom.X(i) - 8, y: fcGeom.Y(s) + 4, "text-anchor": "end", fill: C.gold }, g).textContent = `stress test ${fmt(s)}`;
    }
    g.setAttribute("opacity", on ? 1 : 0);
  }

  /* ------------------------------------------------------------------ bottleneck bars */
  const barRows = {};
  function renderBars(tgt) {
    const box = $("bars");
    const ranked = Object.entries(tgt.arcs).filter(([, a]) => a.marginal_value > 1e-6)
      .sort((x, y) => y[1].marginal_value - x[1].marginal_value).slice(0, 8);
    const maxMv = Math.max(...ranked.map(([, a]) => a.marginal_value), 1e-9);
    const maxAdd = Math.max(...ranked.map(([, a]) => a.added), 1);
    box.style.height = `${8 * 32}px`;
    const keep = new Set(ranked.map(([id]) => id));
    for (const id in barRows) if (!keep.has(id)) { barRows[id].style.opacity = 0; barRows[id].style.transform += " translateX(30px)"; }
    ranked.forEach(([id, a], i) => {
      let row = barRows[id];
      if (!row) {
        row = document.createElement("div"); row.className = "bar-row";
        row.innerHTML = `<span class="lbl">${id}</span><div class="bar-track"><div class="bar-fill"></div><div class="bar-flex"></div></div><span class="val"></span>`;
        row.style.transform = `translateY(${i * 32}px) translateX(-30px)`; row.style.opacity = 0;
        box.appendChild(row); barRows[id] = row;
      }
      requestAnimationFrame(() => {
        row.style.transform = `translateY(${i * 32}px)`; row.style.opacity = 1;
        row.querySelector(".bar-fill").style.width = `${(a.marginal_value / maxMv) * 100}%`;
        row.querySelector(".bar-flex").style.width = `${a.added > 0.5 ? (a.added / maxAdd) * 100 : 0}%`;
        row.querySelector(".val").textContent = a.added > 0.5 ? `${a.marginal_value.toFixed(2)} · +${fmt(a.added)}` : a.marginal_value.toFixed(2);
      });
    });
    if (!ranked.length) box.style.height = "40px";
  }

  /* ------------------------------------------------------------------ week strip */
  function buildWeek() {
    const d = state.data, max = Math.max(...d.days.map((x) => x.kpis.demand));
    $("week").innerHTML = d.days.map((day, i) => `
      <div class="day${i === d.forecast.peak_index ? " peak" : ""}" data-i="${i}">
        <span class="dv">${fmt(day.kpis.demand)}</span>
        <div class="col-bar" style="height:${(day.kpis.demand / max) * 120}px"></div>
        <span class="dl">${fmtDate(day.date, { weekday: "short" })}</span>
        <span class="ds">${pct(day.kpis.service_level, 1)} · ${day.bottlenecks.length} hot</span>
      </div>`).join("");
    document.querySelectorAll(".day").forEach((elx) => elx.addEventListener("click", () => { stopAuto(); setView("base", +elx.dataset.i); }));
  }

  /* ------------------------------------------------------------------ agent panel */
  let typeTimer = null;
  function playAgent() {
    const a = state.data.agent, out = $("agent"), tools = $("tools");
    const uniq = [...new Set(a.tools)];
    tools.innerHTML = uniq.map((t) => `<span class="tool" data-t="${t}">${t}()</span>`).join("");
    $("agentSub").textContent = `${a.backend === "mock" ? "offline planner (deterministic) · Grok when XAI_API_KEY is set" : a.backend}`;
    out.innerHTML = `<span style="color:#8a90b2">› ${a.question}</span>\n\n<span class="cursor"></span>`;
    let k = 0;
    a.tools.forEach((t, i) => setTimeout(() => tools.querySelector(`[data-t="${t}"]`).classList.add("lit"), 500 + i * 450));
    clearInterval(typeTimer);
    const text = a.answer, start = 600 + a.tools.length * 450;
    setTimeout(() => {
      typeTimer = setInterval(() => {
        k = Math.min(text.length, k + 4);
        out.innerHTML = `<span style="color:#8a90b2">› ${a.question}</span>\n\n${text.slice(0, k).replace(/</g, "&lt;")}<span class="cursor"></span>`;
        out.scrollTop = out.scrollHeight;
        if (k >= text.length) clearInterval(typeTimer);
      }, 16);
    }, start);
  }

  /* ------------------------------------------------------------------ tour / week playback */
  let autoTimer = null;
  function stopAuto() { clearInterval(autoTimer); autoTimer = null; $("playWeek").classList.remove("on"); $("tour").classList.remove("on"); $("status").textContent = ""; }
  function playWeek() {
    stopAuto(); let i = 0; $("playWeek").classList.add("on");
    const step = () => { setView("base", i); $("status").textContent = `day ${i + 1} / 7`; i++; if (i >= state.data.days.length) { clearInterval(autoTimer); setTimeout(() => { stopAuto(); }, 2400); } };
    step(); autoTimer = setInterval(step, 2400);
  }
  function tour() {
    stopAuto(); $("tour").classList.add("on");
    const seq = ["base", "surge", "flex"]; let i = 0;
    const step = () => { setView(seq[i % seq.length]); $("status").textContent = `tour · ${state.data.scenarios[seq[i % seq.length]].label}`; i++; };
    step(); autoTimer = setInterval(step, Number(params.get("interval")) || 4200);
  }

  /* ------------------------------------------------------------------ boot */
  async function boot() {
    startRain();
    const res = await fetch("data/flowcast.json", { cache: "no-cache" });
    state.data = await res.json();
    const d = state.data;
    $("chipSolver").textContent = `solver: ${d.meta.solver}`;
    $("chipEvals").textContent = `evals ${d.evals.passed}/${d.evals.total} passing`;
    // particle scale from the largest flow across all solved states
    const allFlows = [...Object.values(d.scenarios), ...d.days].flatMap((s) => Object.values(s.arcs).map((a) => a.flow));
    state.maxFlow = Math.max(...allFlows);
    state.unitsPerParticle = Math.max(1, Math.round(state.maxFlow / 14));
    $("unitsPerParticle").textContent = fmt(state.unitsPerParticle);
    for (const a of d.network.arcs) state.arcs[a.id] = { flow: 0, util: 0, mv: 0, added: 0, capacity: a.capacity };
    $("scenarioButtons").innerHTML = Object.entries(d.scenarios).map(([k, s]) => `<button type="button" data-view="${k}">${s.label}</button>`).join("");
    document.querySelectorAll("#scenarioButtons button").forEach((b) => b.addEventListener("click", () => { stopAuto(); setView(b.dataset.view); }));
    $("playWeek").addEventListener("click", playWeek);
    $("tour").addEventListener("click", () => (autoTimer && $("tour").classList.contains("on") ? stopAuto() : tour()));
    buildKpis(); buildWeek();
    net.cv = $("net"); net.ctx = net.cv.getContext("2d");
    layout(); addEventListener("resize", layout);
    net.cv.addEventListener("mousemove", onMove); net.cv.addEventListener("mouseleave", () => { net.hover = null; $("tip").style.opacity = 0; });
    drawForecast();
    setView("base");
    playAgent();
    if (params.get("demo") === "tour") tour();
    if (params.get("demo") === "week") playWeek();
    let last = performance.now();
    const frame = (now) => {
      const dt = Math.min(0.05, (now - last) / 1000); last = now;
      stepTransition(now);
      drawNetwork(now, reduceMotion ? 0 : dt);
      requestAnimationFrame(frame);
    };
    requestAnimationFrame(frame);
    window.__flowcastReady = true;
  }
  boot().catch((err) => { document.body.insertAdjacentHTML("beforeend", `<p style="color:#ff2bd6;padding:20px">Failed to load data: ${err}</p>`); console.error(err); });
})();
