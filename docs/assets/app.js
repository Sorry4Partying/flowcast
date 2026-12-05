/* FlowCast animated dashboard.
 * Reads data/flowcast.json (written by `flowcast export-web` from real model runs) and animates it on
 * a neon map of the contiguous United States (assets/geo/us-states.json, pre-projected Albers).
 * No dependencies, no server: canvas for the map, SVG and DOM for the charts.
 */
(() => {
  "use strict";

  const C = {
    green: "#00ff9c", blue: "#2f7bff", cyan: "#22e4ff", purple: "#a855f7",
    fuchsia: "#ff2bd6", lime: "#e6ff3d", ink: "#e8ecff", muted: "#8a90b2", dim: "#4b5175", miss: "#ff3c78",
  };
  const PRODUCT_COLOR = { "1DA": C.fuchsia, "2DA": C.cyan, "3DA": C.green };
  const PRODUCT_RGB = { "1DA": [255, 43, 214], "2DA": [34, 228, 255], "3DA": [0, 255, 156] };
  const params = new URLSearchParams(location.search);
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const $ = (id) => document.getElementById(id);
  const lerp = (a, b, t) => a + (b - a) * t;
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const ease = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
  const pct = (v, d = 1) => `${(v * 100).toFixed(d)}%`;
  const fmtDate = (s, opts) => new Date(`${s}T12:00:00`).toLocaleDateString("en-US", opts);
  function M(v, d = 2) {
    const a = Math.abs(v), s = v < 0 ? "−" : "";
    if (a >= 1e6) return `${s}${(a / 1e6).toFixed(d)}M`;
    if (a >= 1e3) return `${s}${(a / 1e3).toFixed(a >= 1e5 ? 0 : 1)}k`;
    return `${s}${a.toFixed(0)}`;
  }

  /* ------------------------------------------------------------------ matrix rain */
  function startRain() {
    const cv = $("rain"), ctx = cv.getContext("2d");
    const glyphs = "アイウエオカキクケコサシスセソタチツテトナニヌネノ0123456789ΣΔπ∞<>{}=+".split("");
    let cols = [], size = 16;
    const resize = () => { cv.width = innerWidth; cv.height = innerHeight; cols = Array.from({ length: Math.ceil(cv.width / size) }, () => Math.random() * -50); };
    resize(); addEventListener("resize", resize);
    let last = 0;
    const tick = (ts) => {
      if (ts - last > 55) {
        last = ts;
        ctx.fillStyle = "rgba(4,5,10,0.12)"; ctx.fillRect(0, 0, cv.width, cv.height);
        ctx.font = `${size - 2}px monospace`;
        cols.forEach((y, i) => {
          ctx.fillStyle = Math.random() < 0.04 ? C.fuchsia : Math.random() < 0.08 ? C.cyan : C.green;
          ctx.fillText(glyphs[(Math.random() * glyphs.length) | 0], i * size, y * size);
          cols[i] = y * size > cv.height && Math.random() > 0.975 ? 0 : y + 1;
        });
      }
      if (!reduceMotion) requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  }

  /* ------------------------------------------------------------------ state */
  const state = {
    data: null, view: "base", dayIndex: null, transition: null, products: [], enabled: {},
    cur: null, // per-arc displayed values {flow, util, mv, added, p:[...]}
    hubs: {}, kpi: {}, particles: [], upp: 10000, maxFlow: 1, screen: [], target: null,
  };

  function rowsToArcs(rows, full) {
    const P = state.products.length;
    return rows.map((r) => full
      ? { flow: r[0], capacity: r[1], added: r[2], util: r[3], mv: r[4], p: r.slice(5, 5 + P) }
      : { flow: r[0], util: r[1], added: 0, mv: 0, p: r.slice(2, 2 + P) });
  }

  function targetFor(view, dayIndex) {
    const d = state.data;
    if (dayIndex !== null) {
      const day = d.days[dayIndex];
      return { ...day, key: `day${dayIndex}`, arcsT: rowsToArcs(day.arcs, false), label: `Base plan · ${fmtDate(day.date, { weekday: "short", day: "2-digit", month: "short" })}` };
    }
    const s = d.scenarios[view];
    const date = d.forecast.peak_date;
    return { ...s, key: view, arcsT: rowsToArcs(s.arcs, true), label: `${s.label} · peak day ${fmtDate(date, { weekday: "short", day: "2-digit", month: "short" })}` };
  }

  function setView(view, dayIndex = null) {
    const tgt = targetFor(view, dayIndex);
    const from = { arcs: state.cur.map((a) => ({ ...a, p: [...a.p] })), hubs: { ...state.hubs }, kpi: { ...state.kpi } };
    state.view = view; state.dayIndex = dayIndex; state.target = tgt;
    state.transition = { from, to: tgt, start: performance.now(), dur: reduceMotion ? 1 : 1400 };
    document.querySelectorAll("#scenarioButtons button").forEach((b) => b.classList.toggle("on", dayIndex === null && b.dataset.view === view));
    document.querySelectorAll(".day").forEach((el, i) => el.classList.toggle("on", i === dayIndex));
    $("mapSub").textContent = tgt.label;
    renderBars(tgt); renderProducts(tgt); renderScenarioStack(); renderKpiSubs(tgt);
  }

  function stepTransition(now) {
    const tr = state.transition;
    if (!tr) return;
    const t = ease(clamp((now - tr.start) / tr.dur, 0, 1));
    tr.to.arcsT.forEach((b, i) => {
      const a = tr.from.arcs[i];
      const c = state.cur[i];
      c.flow = lerp(a.flow, b.flow, t); c.util = lerp(a.util, b.util, t); c.mv = lerp(a.mv, b.mv, t);
      c.added = lerp(a.added, b.added, t); c.p = b.p.map((v, k) => lerp(a.p[k], v, t));
    });
    for (const h in tr.to.hubs) state.hubs[h] = lerp(tr.from.hubs[h] ?? 0, tr.to.hubs[h].utilization, t);
    const k = tr.to.kpis, base = state.data.scenarios.base.kpis;
    const targets = {
      demand: k.demand, cost: k.total_cost, service: k.service_level, unserved: k.unserved,
      flex: k.flex_used, delta: state.dayIndex === null ? k.total_cost - base.total_cost : 0,
    };
    for (const key in targets) state.kpi[key] = lerp(tr.from.kpi[key] ?? 0, targets[key], t);
    updateKpis();
    if (t >= 1) state.transition = null;
  }

  /* ------------------------------------------------------------------ KPIs */
  const KPI_DEFS = [
    ["demand", "Peak-day pieces", C.cyan, (v) => M(v)],
    ["cost", "Plan cost / day", C.fuchsia, (v) => M(v)],
    ["service", "Commitments met", C.green, (v) => pct(v, 2)],
    ["unserved", "Pieces missing commitment", C.lime, (v) => M(v)],
    ["flex", "Flex lift used", C.purple, (v) => M(v)],
    ["delta", "Δ cost vs base", C.blue, (v) => `${v > 0.5 ? "+" : ""}${M(v)}`],
  ];
  function buildKpis() {
    $("kpis").innerHTML = KPI_DEFS.map(([key, label, color]) =>
      `<div class="kpi" style="--accent:${color}"><div class="k">${label}</div><div class="v" id="kv-${key}">–</div><div class="s" id="ks-${key}">&nbsp;</div></div>`).join("");
  }
  function updateKpis() { for (const [key, , , f] of KPI_DEFS) $(`kv-${key}`).textContent = f(state.kpi[key] ?? 0); }
  function renderKpiSubs(tgt) {
    const k = tgt.kpis, pr = tgt.products;
    $("ks-demand").textContent = state.products.map((p) => `${p.code} ${M(pr[p.code].demand)}`).join(" · ");
    $("ks-cost").textContent = `transport ${M(k.transport_cost)} + penalties (synthetic)`;
    $("ks-service").textContent = state.products.map((p) => `${p.code} ${pct(pr[p.code].service_level, 1)}`).join(" · ");
    $("ks-unserved").textContent = "penalised by service level";
    $("ks-flex").textContent = tgt.flex_pool ? `of a ${M(tgt.flex_pool)}-piece pool` : "no flex pool in this view";
    $("ks-delta").textContent = state.dayIndex === null ? "same day, base plan" : "day view (no comparison)";
  }

  /* ------------------------------------------------------------------ map */
  const net = { cv: null, ctx: null, map: null, hover: null, nodes: {} };

  function computeScreen() {
    const map = net.map, d = state.data;
    const off = 2.2 * Math.sqrt(map.zoom);
    state.screen = d.network.arcs.map((a) => {
      const pts = a.path.map(([x, y]) => map.toScreen(x, y));
      // offset to the right of travel so opposing directions don't overlap
      const out = pts.map((p, i) => {
        const q = pts[Math.min(i + 1, pts.length - 1)], r = pts[Math.max(i - 1, 0)];
        const dx = q[0] - r[0], dy = q[1] - r[1], L = Math.hypot(dx, dy) || 1;
        return [p[0] - (dy / L) * off, p[1] + (dx / L) * off];
      });
      const cum = [0];
      for (let i = 1; i < out.length; i++) cum.push(cum[i - 1] + Math.hypot(out[i][0] - out[i - 1][0], out[i][1] - out[i - 1][1]));
      return { pts: out, cum, len: cum[cum.length - 1] };
    });
    net.nodes = {};
    for (const n of d.network.nodes) { const [sx, sy] = map.toScreen(n.x, n.y); net.nodes[n.id] = { ...n, sx, sy }; }
  }

  function pointAt(s, t) {
    const target = t * s.len, cum = s.cum;
    let i = 1;
    while (i < cum.length - 1 && cum[i] < target) i++;
    const seg = cum[i] - cum[i - 1] || 1, u = (target - cum[i - 1]) / seg;
    const a = s.pts[i - 1], b = s.pts[i];
    return [lerp(a[0], b[0], u), lerp(a[1], b[1], u)];
  }

  function enabledFlow(c) { return state.products.reduce((acc, p, k) => acc + (state.enabled[p.code] ? c.p[k] : 0), 0); }

  const SPEED = { air: 70, day: 46, ground: 26 };
  function updateParticles(dt) {
    const arcs = state.data.network.arcs;
    state.cur.forEach((c, i) => {
      const s = state.screen[i]; if (!s) return;
      const list = state.particles[i];
      const want = Math.min(40, Math.round(enabledFlow(c) / state.upp));
      for (const p of list) p.t += (dt * SPEED[arcs[i].mode] * Math.sqrt(net.map.zoom)) / Math.max(30, s.len);
      for (let j = list.length - 1; j >= 0; j--) if (list[j].t >= 1) { if (list.length > want) list.splice(j, 1); else { list[j].t -= 1; list[j].prod = pickProduct(c); } }
      while (list.length < want) list.push({ t: list.length === 0 && dt === 0 ? Math.random() : Math.random() * (dt === 0 ? 1 : 0.05), prod: pickProduct(c) });
      if (!state.products.every((p) => state.enabled[p.code])) for (const p of list) if (!state.enabled[p.prod]) p.prod = pickProduct(c);
    });
  }
  function pickProduct(c) {
    const tot = enabledFlow(c); let r = Math.random() * tot;
    for (let k = 0; k < state.products.length; k++) {
      const code = state.products[k].code; if (!state.enabled[code]) continue;
      r -= c.p[k]; if (r <= 0) return code;
    }
    return state.products.find((p) => state.enabled[p.code])?.code ?? state.products[0].code;
  }

  function drawNetwork(now, dt) {
    const { ctx, map } = net, d = state.data;
    ctx.setTransform(map.dpr, 0, 0, map.dpr, 0, 0);
    ctx.clearRect(0, 0, map.w, map.h);
    map.drawBase(ctx);
    const arcs = d.network.arcs, z = Math.sqrt(map.zoom);
    // arc tracks
    ctx.lineCap = "round";
    state.cur.forEach((c, i) => {
      const s = state.screen[i], a = arcs[i];
      const f = enabledFlow(c);
      ctx.setLineDash(a.mode === "day" ? [6, 4] : a.mode === "ground" ? [1.5, 3.5] : []);
      ctx.beginPath(); s.pts.forEach((p, j) => (j ? ctx.lineTo(p[0], p[1]) : ctx.moveTo(p[0], p[1])));
      if (f < 1) { ctx.strokeStyle = "rgba(130,140,220,0.07)"; ctx.lineWidth = 0.6; ctx.stroke(); return; }
      const w = (0.5 + 3.4 * Math.sqrt(f / state.maxFlow)) * z;
      const hot = c.util > 0.985 && c.mv > 0.5;
      ctx.lineWidth = w;
      ctx.strokeStyle = hot ? `rgba(255,120,235,${0.42 + 0.22 * Math.sin(now / 260)})` : `rgba(${lerp(120, 235, c.util) | 0},${lerp(140, 240, c.util) | 0},255,${0.10 + 0.38 * c.util})`;
      if (hot) { ctx.shadowColor = C.fuchsia; ctx.shadowBlur = 12; }
      ctx.stroke(); ctx.shadowBlur = 0;
      if (c.added > 1) {
        ctx.setLineDash([]); ctx.strokeStyle = "rgba(230,255,61,0.85)"; ctx.lineWidth = w + 2.2 * z;
        ctx.shadowColor = C.lime; ctx.shadowBlur = 10; ctx.globalAlpha = 0.45 + 0.25 * Math.sin(now / 300); ctx.stroke();
        ctx.globalAlpha = 1; ctx.shadowBlur = 0;
      }
    });
    ctx.setLineDash([]);
    // particles
    updateParticles(dt);
    ctx.globalCompositeOperation = "lighter";
    const ps = 2.3 * z;
    state.particles.forEach((list, i) => {
      const s = state.screen[i];
      for (const p of list) {
        const [x, y] = pointAt(s, p.t), rgb = PRODUCT_RGB[p.prod];
        ctx.fillStyle = `rgba(${rgb[0]},${rgb[1]},${rgb[2]},0.22)`; ctx.fillRect(x - ps * 1.6, y - ps * 1.6, ps * 3.2, ps * 3.2);
        ctx.fillStyle = `rgb(${rgb[0]},${rgb[1]},${rgb[2]})`; ctx.fillRect(x - ps / 2, y - ps / 2, ps, ps);
      }
    });
    ctx.globalCompositeOperation = "source-over";
    // airports + hubs
    map.drawAirports(ctx, now);
    const weather = state.dayIndex === null && state.target?.weather ? state.target.weather.hub : null;
    for (const n of Object.values(net.nodes)) {
      const r = (n.kind === "superhub" ? 7 : n.kind === "regional" ? 5 : 3) * z;
      const u = state.hubs[n.id];
      if (u !== undefined && n.kind !== "gateway") {
        ctx.strokeStyle = "rgba(255,255,255,0.12)"; ctx.lineWidth = 2.6 * z;
        ctx.beginPath(); ctx.arc(n.sx, n.sy, r + 5 * z, 0, Math.PI * 2); ctx.stroke();
        ctx.strokeStyle = u > 0.985 ? C.fuchsia : u > 0.85 ? C.purple : C.cyan; ctx.shadowColor = ctx.strokeStyle; ctx.shadowBlur = 10;
        ctx.beginPath(); ctx.arc(n.sx, n.sy, r + 5 * z, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * clamp(u, 0, 1)); ctx.stroke(); ctx.shadowBlur = 0;
      }
      const pulse = n.kind === "superhub" ? 1 + 0.25 * Math.sin(now / 420) : 1;
      ctx.fillStyle = n.kind === "superhub" ? "#fff" : n.kind === "regional" ? C.cyan : C.blue;
      ctx.shadowColor = n.kind === "superhub" ? C.fuchsia : ctx.fillStyle; ctx.shadowBlur = n.kind === "gateway" ? 6 : 16;
      ctx.beginPath(); ctx.arc(n.sx, n.sy, r * pulse * (n.kind === "gateway" ? 1 : 0.8), 0, Math.PI * 2); ctx.fill(); ctx.shadowBlur = 0;
      if (n.id === weather) {
        ctx.save(); ctx.translate(n.sx, n.sy); ctx.rotate(now / 900);
        ctx.strokeStyle = "rgba(160,200,255,0.85)"; ctx.lineWidth = 1.6 * z; ctx.setLineDash([5 * z, 5 * z]);
        ctx.beginPath(); ctx.arc(0, 0, r + 14 * z, 0, Math.PI * 2); ctx.stroke();
        ctx.beginPath(); ctx.arc(0, 0, r + 20 * z, 0, Math.PI * 2); ctx.stroke(); ctx.restore(); ctx.setLineDash([]);
        ctx.font = `700 ${11 * z}px "JetBrains Mono",monospace`; ctx.fillStyle = "#cfe3ff"; ctx.shadowColor = C.blue; ctx.shadowBlur = 8;
        ctx.fillText(`⛈ sort ${state.target.weather.sort_capacity_pct}%`, n.sx + r + 22 * z, n.sy + 26 * z); ctx.shadowBlur = 0;
      }
    }
    window.FlowLive?.drawOverlay(ctx, now, dt);
    map.drawLabels(ctx);
    if (net.hover) drawHover(net.hover);
  }

  function drawHover(h) {
    const { ctx } = net;
    if (h.type === "arc") {
      const s = state.screen[h.i];
      ctx.strokeStyle = "#fff"; ctx.lineWidth = 2; ctx.shadowColor = C.cyan; ctx.shadowBlur = 12;
      ctx.beginPath(); s.pts.forEach((p, j) => (j ? ctx.lineTo(p[0], p[1]) : ctx.moveTo(p[0], p[1]))); ctx.stroke(); ctx.shadowBlur = 0;
    }
  }

  function onMove(e) {
    const r = net.cv.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top;
    const tip = $("tip"), d = state.data;
    let best = null, bd = 12;
    for (const n of Object.values(net.nodes)) { const dd = Math.hypot(n.sx - x, n.sy - y); if (dd < bd) { bd = dd; best = { type: "node", n }; } }
    if (!best) {
      bd = 7;
      state.screen.forEach((s, i) => {
        if (state.cur[i].flow < 1) return;
        for (let j = 0; j < s.pts.length; j += 1) { const dd = Math.hypot(s.pts[j][0] - x, s.pts[j][1] - y); if (dd < bd) { bd = dd; best = { type: "arc", i }; } }
      });
    }
    if (!best) {
      for (const a of d.airports) { const [sx, sy] = net.map.toScreen(a.x, a.y); if (Math.hypot(sx - x, sy - y) < 8) best = { type: "apt", a }; }
    }
    net.hover = best;
    if (!best) { tip.style.opacity = 0; return; }
    let html = "";
    if (best.type === "node") {
      const n = best.n, apt = d.airports.find((a) => a.code === n.id), h = state.target.hubs[n.id];
      html = `<b>${n.id}</b> · ${apt ? apt.name : ""}<br>${n.kind === "superhub" ? "national super-hub" : n.kind === "regional" ? "regional hub" : `gateway → ${n.home}`}` +
        (apt && apt.rank ? `<br>FAA CY2023 cargo rank #${apt.rank}` : "") +
        (h ? `<br>sort ${M(h.throughput)} / ${M(h.capacity)} (${pct(h.utilization, 0)})${h.marginal_value > 0.01 ? `<br>marginal value ${h.marginal_value.toFixed(2)}/piece` : ""}` : "");
    } else if (best.type === "arc") {
      const a = d.network.arcs[best.i], c = state.cur[best.i], cap = state.target.arcsT[best.i].capacity;
      html = `<b>${a.src} → ${a.dst}</b> · ${a.mode === "air" ? "overnight air" : a.mode === "day" ? "deferred day air" : "ground-assisted"} · ${a.km.toFixed(0)} km<br>` +
        `flow <b>${M(c.flow)}</b>${cap ? ` / ${M(cap + c.added)} (${pct(c.util, 0)})` : ` (${pct(c.util, 0)})`}<br>` +
        state.products.map((p, k) => `<span style="color:${PRODUCT_COLOR[p.code]}">${p.code} ${M(c.p[k])}</span>`).join(" · ") +
        (c.mv > 0.01 ? `<br>marginal value ${c.mv.toFixed(2)}/piece` : "") + (c.added > 1 ? `<br><span style="color:${C.lime}">+${M(c.added)} flex lift</span>` : "");
    } else {
      const a = best.a;
      html = `<b>${a.code}</b> · ${a.name}${a.rank ? `<br>FAA CY2023 cargo rank #${a.rank}` : "<br>California airport (not in the FAA top list)"}<br>not in this synthetic network`;
    }
    tip.innerHTML = html; tip.style.opacity = 1;
    tip.style.left = `${Math.min(x + 14, r.width - 260)}px`; tip.style.top = `${Math.max(4, y - 10)}px`;
  }

  /* ------------------------------------------------------------------ bottleneck bars */
  const barEls = {};
  function renderBars(tgt) {
    const d = state.data, wrap = $("bars");
    const items = [];
    tgt.arcsT.forEach((a, i) => { if (a.mv > 0.01) items.push({ key: d.network.arcs[i].id, mv: a.mv, util: a.util, added: a.added, kind: "arc" }); });
    for (const [h, v] of Object.entries(tgt.hubs)) if (v.marginal_value > 0.01) items.push({ key: `${h} sort`, mv: v.marginal_value, util: v.utilization, added: 0, kind: "hub" });
    items.sort((a, b) => b.mv - a.mv);
    const top = items.slice(0, 8), mx = Math.max(1e-9, ...top.map((t) => t.mv));
    wrap.style.height = `${Math.max(1, top.length) * 34}px`;
    const keep = new Set(top.map((t) => t.key));
    for (const k in barEls) if (!keep.has(k)) { barEls[k].style.opacity = 0; const el = barEls[k]; delete barEls[k]; setTimeout(() => el.remove(), 600); }
    top.forEach((t, i) => {
      let el = barEls[t.key];
      if (!el) {
        el = document.createElement("div"); el.className = "bar-row"; el.style.opacity = 0;
        el.innerHTML = `<span class="lbl"></span><div class="bar-track"><div class="bar-fill" style="width:0"></div><div class="bar-flex" style="width:0"></div></div><span class="val"></span>`;
        el.style.transform = `translateY(${i * 34}px)`; wrap.appendChild(el); barEls[t.key] = el;
        requestAnimationFrame(() => (el.style.opacity = 1));
      }
      el.querySelector(".lbl").textContent = t.key.replace("->", "→").replace(":ground", " gnd").replace(":day", " day");
      el.style.transform = `translateY(${i * 34}px)`;
      el.querySelector(".bar-fill").style.width = `${(t.mv / mx) * 100}%`;
      el.querySelector(".bar-flex").style.width = t.added > 0 ? `${Math.min(100, (t.mv / mx) * 100)}%` : "0";
      el.querySelector(".val").textContent = `${t.mv.toFixed(2)}/pc · ${pct(t.util, 0)}`;
    });
    if (!top.length) wrap.innerHTML = `<div class="note">No binding capacity in this view.</div>`;
  }

  /* ------------------------------------------------------------------ products */
  function maxDemand() {
    const d = state.data;
    return Math.max(...Object.values(d.scenarios).flatMap((s) => Object.values(s.products).map((p) => p.demand)));
  }
  function renderProducts(tgt) {
    const mx = maxDemand();
    $("prodBars").innerHTML ||= state.products.map((p) =>
      `<div class="prow" data-p="${p.code}" style="--c:${PRODUCT_COLOR[p.code]}"><span class="nm">${p.name.replace(/ \(.*\)/, "")}<small>${p.code} · range ${M(p.range[0], 2)}–${M(p.range[1], 2)}/day</small></span>` +
      `<div class="ptrack"><div class="pfill" style="width:0"></div><div class="pmiss" style="left:0;width:0"></div></div><span class="pv"></span></div>`).join("");
    for (const p of state.products) {
      const row = document.querySelector(`.prow[data-p="${p.code}"]`), v = tgt.products[p.code];
      row.classList.toggle("off", !state.enabled[p.code]);
      row.querySelector(".pfill").style.width = `${(v.served / mx) * 100}%`;
      const m = row.querySelector(".pmiss"); m.style.left = `${(v.served / mx) * 100}%`; m.style.width = `${(v.unserved / mx) * 100}%`;
      row.querySelector(".pv").innerHTML = `${M(v.served)} / ${M(v.demand)}<small>${pct(v.service_level, 2)} on commitment</small>`;
    }
    $("prodSub").textContent = tgt.label;
  }
  function renderScenarioStack() {
    const d = state.data, mx = Math.max(...Object.values(d.scenarios).map((s) => s.kpis.demand));
    $("scnStack").innerHTML = d.order.map((k) => {
      const s = d.scenarios[k];
      const segs = state.products.map((p) => `<i style="--c:${PRODUCT_COLOR[p.code]};width:${(state.enabled[p.code] ? s.products[p.code].served / mx : 0) * 100}%"></i>`).join("");
      return `<div class="srow ${state.dayIndex === null && state.view === k ? "on" : ""}" data-view="${k}"><span>${s.label}</span><div class="strack">${segs}<i class="miss" style="width:${(s.kpis.unserved / mx) * 100}%"></i></div><span class="sv">${pct(s.kpis.service_level, 1)}</span></div>`;
    }).join("");
    document.querySelectorAll(".srow").forEach((el) => el.addEventListener("click", () => { stopAuto(); setView(el.dataset.view); }));
  }

  /* ------------------------------------------------------------------ forecast chart */
  function drawForecast() {
    const d = state.data, svg = $("fc"), W = 640, H = 290, L = 54, R = 12, T = 14, B = 26;
    const hist = d.history, fc = d.forecast, nh = 35;
    const hd = hist.dates.slice(-nh), fd = fc.dates, n = nh + fd.length;
    const on = state.products.filter((p) => state.enabled[p.code]);
    let lo = Infinity, hi = -Infinity;
    for (const p of on) {
      const band = fc.by_product[p.code].band;
      for (const v of hist.by_product[p.code].slice(-nh)) { lo = Math.min(lo, v); hi = Math.max(hi, v); }
      for (const v of fc.by_product[p.code].values) { lo = Math.min(lo, v * (1 - band.q95)); hi = Math.max(hi, v * (1 + band.q95)); }
    }
    if (!on.length) { lo = 0; hi = 1; }
    const pad = (hi - lo) * 0.08; lo = Math.max(0, lo - pad); hi += pad;
    const X = (i) => L + (i / (n - 1)) * (W - L - R), Y = (v) => T + (1 - (v - lo) / (hi - lo)) * (H - T - B);
    let g = `<g class="grid">`;
    for (let k = 0; k <= 4; k++) { const v = lo + ((hi - lo) * k) / 4; g += `<line x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}"/><text x="${L - 6}" y="${Y(v) + 4}" text-anchor="end">${M(v, 1)}</text>`; }
    g += `</g>`;
    const xf = X(nh - 0.5);
    g += `<rect x="${xf}" y="${T}" width="${W - R - xf}" height="${H - T - B}" fill="rgba(168,85,247,0.07)"/><line x1="${xf}" x2="${xf}" y1="${T}" y2="${H - B}" stroke="rgba(168,85,247,.6)" stroke-dasharray="3 3"/>`;
    g += `<text x="${W - R - 4}" y="${H - B - 6}" text-anchor="end" fill="${C.purple}">forecast</text>`;
    [0, 14, 28].forEach((i) => (g += `<text x="${X(i)}" y="${H - 8}" text-anchor="middle">${fmtDate(hd[i], { month: "short", day: "numeric" })}</text>`));
    g += `<text x="${X(n - 1)}" y="${H - 8}" text-anchor="end">${fmtDate(fd[fd.length - 1], { month: "short", day: "numeric" })}</text>`;
    for (const p of on) {
      const col = PRODUCT_COLOR[p.code], f = fc.by_product[p.code], b = f.band, hv = hist.by_product[p.code].slice(-nh);
      const band = (q) => {
        const up = f.values.map((v, i) => `${X(nh + i)},${Y(v * (1 + q))}`), dn = f.values.map((v, i) => `${X(nh + i)},${Y(v * (1 - q))}`).reverse();
        return `${X(nh - 1)},${Y(hv[nh - 1])} ${up.join(" ")} ${dn.join(" ")}`;
      };
      g += `<polygon points="${band(b.q95)}" fill="${col}" opacity="0.10"/><polygon points="${band(b.q80)}" fill="${col}" opacity="0.18"/>`;
      g += `<polyline class="ln-h" points="${hv.map((v, i) => `${X(i)},${Y(v)}`).join(" ")}" fill="none" stroke="${col}" stroke-width="1.6" opacity="0.75"/>`;
      g += `<polyline class="ln-f" points="${[`${X(nh - 1)},${Y(hv[nh - 1])}`, ...f.values.map((v, i) => `${X(nh + i)},${Y(v)}`)].join(" ")}" fill="none" stroke="${col}" stroke-width="2.4" stroke-dasharray="5 3" style="filter:drop-shadow(0 0 4px ${col})"/>`;
      const pk = f.values[fc.peak_index];
      g += `<circle cx="${X(nh + fc.peak_index)}" cy="${Y(pk)}" r="3.5" fill="${col}"/><text x="${X(nh + fc.peak_index) + 6}" y="${Y(pk) - 6}" fill="${col}">${M(pk)}</text>`;
    }
    svg.innerHTML = g;
    svg.querySelectorAll(".ln-h").forEach((el) => {
      if (reduceMotion) return;
      const len = el.getTotalLength(); el.style.strokeDasharray = len; el.style.strokeDashoffset = len;
      el.getBoundingClientRect(); el.style.transition = "stroke-dashoffset 1.6s ease-out"; el.style.strokeDashoffset = 0;
    });
    const w = fc.backtest_wape;
    $("fcSub").textContent = `last ${nh} days + ${fd.length}-day forecast · bands = empirical 80% / 95%`;
    $("fcNote").innerHTML = state.products.map((p) => {
      const f = fc.by_product[p.code];
      return `<span style="color:${PRODUCT_COLOR[p.code]}">${p.code}</span> WAPE <b>${pct(f.wape.holt_winters, 1)}</b> (naive ${pct(f.wape.seasonal_naive, 1)}), ±${pct(f.band.q80, 1)} @80%`;
    }).join(" · ") + ` · weighted <b>${pct(w.holt_winters, 1)}</b>`;
  }

  /* ------------------------------------------------------------------ week */
  function buildWeek() {
    const d = state.data, fc = d.forecast;
    const totals = fc.dates.map((_, i) => state.products.reduce((a, p) => a + (state.enabled[p.code] ? fc.by_product[p.code].values[i] : 0), 0));
    const mx = Math.max(1, ...fc.dates.map((_, i) => state.products.reduce((a, p) => a + fc.by_product[p.code].values[i], 0)));
    $("week").innerHTML = fc.dates.map((dt, i) => {
      const segs = state.products.map((p) => `<i style="--c:${PRODUCT_COLOR[p.code]};height:${state.enabled[p.code] ? (fc.by_product[p.code].values[i] / mx) * 100 : 0}%"></i>`).join("");
      return `<div class="day ${i === fc.peak_index ? "peak" : ""} ${state.dayIndex === i ? "on" : ""}" data-i="${i}"><span class="dv">${M(totals[i])}</span>` +
        `<div class="stack" style="height:${(totals[i] / mx) * 128}px">${segs.replace(/height:([\d.]+)%/g, (m, h) => `height:${totals[i] ? (Number(h) * mx) / totals[i] : 0}%`)}</div>` +
        `<span class="dl">${fmtDate(dt, { weekday: "short" })}</span><span class="ds">${pct(d.days[i].kpis.service_level, 1)}</span></div>`;
    }).join("");
    document.querySelectorAll(".day").forEach((el) => el.addEventListener("click", () => { stopAuto(); setView("base", Number(el.dataset.i)); }));
  }

  /* ------------------------------------------------------------------ products toggles */
  function buildToggles() {
    $("prodToggles").innerHTML = state.products.map((p) => `<button type="button" class="prod on" data-p="${p.code}" style="--c:${PRODUCT_COLOR[p.code]}" title="${p.name}">${p.code}</button>`).join("");
    $("prodLegend").innerHTML = state.products.map((p) => `<span class="pdot" style="--c:${PRODUCT_COLOR[p.code]}"></span>${p.name}`).join("");
    document.querySelectorAll(".prod").forEach((b) => b.addEventListener("click", () => {
      const code = b.dataset.p;
      if (state.enabled[code] && Object.values(state.enabled).filter(Boolean).length === 1) return; // keep one on
      state.enabled[code] = !state.enabled[code]; b.classList.toggle("on", state.enabled[code]);
      drawForecast(); buildWeek(); renderProducts(state.target); renderScenarioStack();
    }));
  }

  /* ------------------------------------------------------------------ agent */
  function playAgent() {
    const a = state.data.agent, out = $("agent");
    $("agentSub").textContent = `backend: ${a.backend} · "${a.question}"`;
    $("tools").innerHTML = a.tools.map((t, i) => `<span class="tool" id="tool${i}">${t}</span>`).join("");
    if (reduceMotion) { out.textContent = a.answer; a.tools.forEach((_, i) => $(`tool${i}`).classList.add("lit")); return; }
    let i = 0, ti = 0;
    const type = () => {
      const chunk = 3 + ((Math.random() * 4) | 0);
      i = Math.min(a.answer.length, i + chunk);
      out.innerHTML = `${a.answer.slice(0, i).replace(/&/g, "&amp;").replace(/</g, "&lt;")}<span class="cursor"></span>`;
      out.scrollTop = out.scrollHeight;
      if (ti < a.tools.length && i > ((ti + 1) * a.answer.length) / (a.tools.length + 1)) $(`tool${ti++}`).classList.add("lit");
      if (i < a.answer.length) setTimeout(type, 18); else a.tools.forEach((_, k) => $(`tool${k}`).classList.add("lit"));
    };
    setTimeout(type, 600);
  }

  /* ------------------------------------------------------------------ tour / week playback */
  let autoTimer = null;
  function stopAuto() { clearInterval(autoTimer); autoTimer = null; $("playWeek").classList.remove("on"); $("tour").classList.remove("on"); $("status").textContent = ""; }
  function playWeek() {
    stopAuto(); let i = 0; $("playWeek").classList.add("on");
    const step = () => { setView("base", i); $("status").textContent = `day ${i + 1} / 7`; i++; if (i >= state.data.days.length) { clearInterval(autoTimer); setTimeout(stopAuto, 2400); } };
    step(); autoTimer = setInterval(step, Number(params.get("interval")) || 2400);
  }
  function tour() {
    stopAuto(); $("tour").classList.add("on");
    const seq = state.data.order; let i = 0;
    const step = () => { const k = seq[i % seq.length]; setView(k); $("status").textContent = `tour · ${state.data.scenarios[k].label}`; i++; };
    step(); autoTimer = setInterval(step, Number(params.get("interval")) || 4200);
  }

  /* ------------------------------------------------------------------ boot */
  function nice(v) {
    const steps = [1000, 2000, 2500, 5000, 10000, 20000, 25000, 50000, 100000];
    return steps.find((s) => s >= v) ?? 100000;
  }
  async function boot() {
    startRain();
    const [data, basemap] = await Promise.all([
      fetch("data/flowcast.json", { cache: "no-cache" }).then((r) => r.json()),
      window.USMap.load("assets/geo/us-states.json"),
    ]);
    state.data = data;
    const d = data;
    state.products = d.products;
    for (const p of d.products) state.enabled[p.code] = true;
    $("chipSolver").textContent = `solver: ${d.meta.solver}`;
    $("chipEvals").textContent = d.evals ? `evals ${d.evals.passed}/${d.evals.total} passing` : "evals: not run";
    const flows = [...Object.values(d.scenarios).flatMap((s) => s.arcs.map((r) => r[0])), ...d.days.flatMap((s) => s.arcs.map((r) => r[0]))];
    state.maxFlow = Math.max(1, ...flows);
    state.upp = nice(state.maxFlow / 16);
    $("unitsPerParticle").textContent = `${state.upp / 1000} thousand`;
    state.cur = d.network.arcs.map(() => ({ flow: 0, util: 0, mv: 0, added: 0, p: d.products.map(() => 0) }));
    state.particles = d.network.arcs.map(() => []);
    $("scenarioButtons").innerHTML = d.order.map((k) => `<button type="button" data-view="${k}">${d.scenarios[k].label}</button>`).join("");
    document.querySelectorAll("#scenarioButtons button").forEach((b) => b.addEventListener("click", () => { stopAuto(); setView(b.dataset.view); }));
    $("playWeek").addEventListener("click", playWeek);
    $("tour").addEventListener("click", () => ($("tour").classList.contains("on") ? stopAuto() : tour()));
    buildKpis(); buildToggles(); buildWeek();
    net.cv = $("net"); net.ctx = net.cv.getContext("2d");
    const radius = { superhub: 15, regional: 12, gateway: 5 };
    net.map = window.USMap.create(net.cv, basemap, d.airports, { onChange: () => { if (net.map) computeScreen(); }, nodeRadius: (a) => radius[a.role] ?? 2 });
    computeScreen();
    const byCode = Object.fromEntries(d.airports.map((a) => [a.code, a]));
    $("zoomSoCal").addEventListener("click", () => net.map.zoomTo(byCode.ONT.x - 4, byCode.ONT.y + 2, 3.2));
    $("zoomEast").addEventListener("click", () => net.map.zoomTo(byCode.PHL.x - 10, byCode.PHL.y + 10, 2.4));
    $("zoomReset").addEventListener("click", () => net.map.reset());
    net.cv.addEventListener("mousemove", onMove);
    net.cv.addEventListener("mouseleave", () => { net.hover = null; $("tip").style.opacity = 0; });
    drawForecast();
    const startView = d.scenarios[params.get("view")] ? params.get("view") : "base";
    state.target = targetFor(startView, null);
    setView(startView);
    if (params.get("zoom") === "socal") $("zoomSoCal").click();
    if (params.get("zoom") === "east") $("zoomEast").click();
    playAgent();
    if (params.get("demo") === "tour") tour();
    if (params.get("demo") === "week") playWeek();
    let last = performance.now(), first = true;
    const frame = (now) => {
      const dt = first ? 0 : Math.min(0.05, (now - last) / 1000); last = now; first = false;
      stepTransition(now);
      drawNetwork(now, reduceMotion ? 0 : dt);
      requestAnimationFrame(frame);
    };
    requestAnimationFrame(frame);
    window.__flowcast = { state, net };
    window.FlowLive?.init({ state, net, C, PRODUCT_COLOR, PRODUCT_RGB, M, pct, $, clamp, lerp, params });
    window.__flowcastReady = true;
  }
  boot().catch((err) => { document.body.insertAdjacentHTML("beforeend", `<p style="color:#ff2bd6;padding:20px">Failed to load data: ${err}</p>`); console.error(err); });
})();
