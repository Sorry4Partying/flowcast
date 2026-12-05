"""Charts, an animated flow map and a static HTML dashboard (matplotlib, headless).

Install with ``pip install flowcast[viz]`` and run ``flowcast report --out docs``.
Every figure is computed from a live run of the forecaster and optimizer. Maps use the
vendored contiguous-US basemap (Albers equal-area, see ``geo.py``); volumes are synthetic.
"""

from __future__ import annotations

import base64
import html
import io
import json
from dataclasses import dataclass
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt  # noqa: E402
import matplotlib.ticker  # noqa: E402
import numpy as np  # noqa: E402
from matplotlib import animation  # noqa: E402
from matplotlib.axes import Axes  # noqa: E402
from matplotlib.collections import LineCollection  # noqa: E402
from matplotlib.colors import LinearSegmentedColormap, Normalize  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402

from .geo import projected_arc  # noqa: E402
from .network import Network  # noqa: E402
from .optimize import OptimizeResult, optimize_flows  # noqa: E402
from .products import PRODUCTS  # noqa: E402
from .tools import PlanningSession  # noqa: E402

BG = "#05060c"
INK = "#e8ecff"
MUTED = "#8a90b2"
PRODUCT_COLOR = {"1DA": "#ff2bd6", "2DA": "#22e4ff", "3DA": "#00ff9c"}
CMAP = LinearSegmentedColormap.from_list("neon", ["#00ff9c", "#2f7bff", "#a855f7", "#ff2bd6"])
NODE_STYLE: dict[str, dict[str, Any]] = {
    "superhub": {"s": 150, "color": "#ffffff", "edge": "#ff2bd6"},
    "regional": {"s": 70, "color": "#22e4ff", "edge": "#22e4ff"},
    "gateway": {"s": 18, "color": "#2f7bff", "edge": "#2f7bff"},
}

plt.rcParams.update(
    {
        "font.family": "DejaVu Sans",
        "font.size": 10,
        "figure.facecolor": BG,
        "axes.facecolor": BG,
        "savefig.facecolor": BG,
        "axes.edgecolor": "#2a2f55",
        "axes.labelcolor": INK,
        "text.color": INK,
        "axes.titleweight": "bold",
        "axes.titlesize": 12,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "xtick.color": MUTED,
        "ytick.color": MUTED,
        "figure.dpi": 110,
    }
)


def millions(v: float, _pos: int | None = None) -> str:
    """Tick/label formatter: 1_420_000 -> '1.42M', 25_000 -> '25k'."""
    if abs(v) >= 1e6:
        return f"{v / 1e6:.2f}M"
    if abs(v) >= 1e3:
        return f"{v / 1e3:.0f}k"
    return f"{v:,.0f}"


@cache
def _basemap() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(resources.files("flowcast").joinpath("data/us_states.json").read_text())
    return data


def draw_basemap(ax: Axes) -> None:
    geo = _basemap()
    w, h = geo["frame"]
    for s in geo["states"]:
        for ring in s["rings"]:
            xy = np.asarray(ring).reshape(-1, 2)
            ax.plot(xy[:, 0], xy[:, 1], color="#22e4ff", lw=0.35, alpha=0.35, zorder=1)
    for ring in geo["nation"]:
        xy = np.asarray(ring).reshape(-1, 2)
        ax.fill(xy[:, 0], xy[:, 1], color="#0d0f24", zorder=0)
        ax.plot(xy[:, 0], xy[:, 1], color="#a855f7", lw=0.9, alpha=0.8, zorder=1)
    ax.set_xlim(0, w)
    ax.set_ylim(h, 0)
    ax.set_aspect("equal")
    ax.axis("off")


def draw_network(ax: Axes, network: Network, result: OptimizeResult | None = None, title: str = "") -> None:
    """US map with arcs (width = flow, colour = utilization) and labelled hubs."""
    draw_basemap(ax)
    by_label = {a.arc: a for a in result.arcs} if result else {}
    fmax = max((a.flow for a in result.arcs), default=1.0) if result else 1.0
    segs, widths, colors = [], [], []
    for arc in network.arcs.values():
        a, b = network.nodes[arc.src], network.nodes[arc.dst]
        rep = by_label.get(arc.label)
        flow = rep.flow if rep else 0.0
        if result is not None and flow < 1:
            continue
        pts = projected_arc(a.lon, a.lat, b.lon, b.lat, 16)
        segs.append(pts)
        widths.append(0.4 + 3.0 * np.sqrt(flow / max(fmax, 1.0)) if result else 0.5)
        colors.append(CMAP(rep.utilization if rep else 0.3))
    ax.add_collection(LineCollection(segs, linewidths=widths, colors=colors, alpha=0.75, zorder=2))
    for kind, st in NODE_STYLE.items():
        nodes = [n for n in network.nodes.values() if n.kind == kind]
        ax.scatter(
            [n.x for n in nodes],
            [n.y for n in nodes],
            s=st["s"],
            c=st["color"],
            edgecolors=st["edge"],
            linewidths=1.5,
            zorder=4,
        )
        if kind != "gateway" or len(nodes) < 40:
            for n in nodes:
                ax.annotate(
                    n.id,
                    (n.x, n.y),
                    xytext=(4, 4),
                    textcoords="offset points",
                    fontsize=8.5 if kind != "gateway" else 6.5,
                    fontweight="bold" if kind != "gateway" else "normal",
                    color=INK if kind != "gateway" else "#bfefff",
                    zorder=5,
                )
    if title:
        ax.set_title(title, color=INK, loc="left")


def _utilization_colorbar(fig: Figure, ax: Axes) -> None:
    sm = plt.cm.ScalarMappable(cmap=CMAP, norm=Normalize(0, 1))
    cb = fig.colorbar(sm, ax=ax, fraction=0.03, pad=0.01)
    cb.set_label("Arc utilization (flow / capacity)")
    cb.ax.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0))


@dataclass
class Report:
    """Everything computed for the figures and the dashboard."""

    session: PlanningSession
    base: OptimizeResult
    surge: OptimizeResult
    flex: OptimizeResult
    weather: OptimizeResult
    flex_pool: float
    peak_idx: int
    sweep: list[tuple[float, OptimizeResult]]
    agent_answer: str
    agent_tools: list[str]


def build_report(session: PlanningSession, flex_pool: float = 300_000.0, surge: float = 1.25) -> Report:
    from .agent import FlowCastAgent, MockPlanner

    fc = session.ensure_forecast(7)
    peak_idx = fc.peak_day_index()
    _, vols = session.volumes(peak_idx)
    net, solver = session.network, session.solver
    up = {k: v * surge for k, v in vols.items()}
    base = optimize_flows(net, vols, solver=solver)
    surge_r = optimize_flows(net, up, solver=solver)
    flex = optimize_flows(net, up, flex_pool=flex_pool, solver=solver)
    weather = optimize_flows(net, vols, sort_overrides={"MEM": net.sort_capacity["MEM"] * 0.6}, solver=solver)
    sweep = [
        (float(m), optimize_flows(net, {k: v * m for k, v in vols.items()}, solver=solver))
        for m in np.round(np.arange(0.8, 1.41, 0.1), 2)
    ]
    agent = FlowCastAgent(session, MockPlanner()).run(
        "Plan next week's peak day and tell me where to put flexible lift."
    )
    return Report(
        session,
        base,
        surge_r,
        flex,
        weather,
        flex_pool,
        peak_idx,
        sweep,
        agent.answer,
        list(dict.fromkeys(t["tool"] for t in agent.trace)),
    )


def fig_network(rep: Report) -> Figure:
    fig, ax = plt.subplots(figsize=(11, 7.2))
    fc = rep.session.forecast
    assert fc is not None
    draw_network(
        ax,
        rep.session.network,
        rep.base,
        f"Peak-day plan {fc.dates[rep.peak_idx]:%a %d %b}: {millions(rep.base.demand)} pieces, "
        f"service {rep.base.service_level:.2%} (synthetic volumes)",
    )
    _utilization_colorbar(fig, ax)
    fig.tight_layout()
    return fig


def fig_forecast(rep: Report) -> Figure:
    fc = rep.session.forecast
    assert fc is not None
    hist = rep.session.demand.national_frame().tail(42)
    fig, axes = plt.subplots(len(PRODUCTS), 1, figsize=(8.4, 7.2), sharex=True)
    for ax, pf in zip(np.atleast_1d(axes), fc.products, strict=True):
        code = pf.product.code
        col = PRODUCT_COLOR[code]
        ax.plot(hist.index, hist[code], color=col, lw=1.4, alpha=0.8, label="history")
        x = fc.dates
        vals = np.asarray(pf.values)
        for q, a in (("q95", 0.12), ("q80", 0.22)):
            band = float(pf.band[q])
            ax.fill_between(x, vals * (1 - band), vals * (1 + band), color=col, alpha=a, lw=0)
        ax.plot(x, vals, color=col, lw=2.2, ls="--", label="forecast")
        ax.axhspan(pf.product.lo, pf.product.hi, color="#ffffff", alpha=0.03)
        ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(millions))
        ax.set_title(
            f"{pf.product.name}: WAPE {pf.backtest_wape['holt_winters']:.1%} "
            f"(naive {pf.backtest_wape['seasonal_naive']:.1%}), band ±{float(pf.band['q80']):.1%} @80%",
            loc="left",
            fontsize=10,
            color=col,
        )
        ax.grid(alpha=0.12)
    fig.autofmt_xdate()
    fig.suptitle("Pieces per day by service level, 7-day forecast (synthetic)", x=0.01, ha="left", color=INK)
    fig.tight_layout()
    return fig


def fig_products(rep: Report) -> Figure:
    runs = [("Base", rep.base), ("Peak +25%", rep.surge), ("Peak +25% + flex", rep.flex), ("MEM weather", rep.weather)]
    fig, ax = plt.subplots(figsize=(8.4, 4.2))
    width = 0.26
    for k, p in enumerate(PRODUCTS):
        vals = [next(x.service_level for x in r.products if x.product == p.code) for _, r in runs]
        xs = np.arange(len(runs)) + (k - 1) * width
        ax.bar(xs, vals, width=width, color=PRODUCT_COLOR[p.code], label=p.name, alpha=0.85)
    ax.set_xticks(np.arange(len(runs)), [r[0] for r in runs])
    ax.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0))
    ax.set_ylim(0.4, 1.02)
    ax.set_title("Pieces delivered on commitment, by service level and scenario", loc="left")
    ax.legend(frameon=False, ncols=3, loc="lower left", fontsize=8.5)
    ax.grid(axis="y", alpha=0.12)
    fig.tight_layout()
    return fig


def fig_bottlenecks(rep: Report, top: int = 8) -> Figure:
    rows = rep.base.bottlenecks(top)
    fig, ax = plt.subplots(figsize=(7.6, 4.0))
    labels = [r.arc.replace("->", " → ") for r in rows][::-1]
    vals = [r.marginal_value for r in rows][::-1]
    ax.barh(labels, vals, color="#ff2bd6", alpha=0.85)
    for i, v in enumerate(vals):
        ax.text(v, i, f" {v:.2f}", va="center", fontsize=9, color=INK)
    ax.set_xlabel("Marginal value of one extra piece of capacity (LP dual, synthetic cost units)")
    ax.set_title("Where capacity is worth most (peak-day base plan)", loc="left")
    fig.tight_layout()
    return fig


def fig_stress(rep: Report) -> Figure:
    fig, ax = plt.subplots(figsize=(7.6, 4.0))
    ms = [m for m, _ in rep.sweep]
    for p in PRODUCTS:
        ax.plot(
            ms,
            [next(x.service_level for x in r.products if x.product == p.code) for _, r in rep.sweep],
            marker="o",
            color=PRODUCT_COLOR[p.code],
            label=p.name,
        )
    ax.set_xlabel("Demand multiplier on the forecast peak day")
    ax.set_ylabel("On commitment")
    ax.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0))
    ax2 = ax.twinx()
    ax2.plot(ms, [r.total_cost for _, r in rep.sweep], color="#e6ff3d", ls=":", label="total cost")
    ax2.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(millions))
    ax2.set_ylabel("Total cost / day (synthetic)", color="#e6ff3d")
    ax.set_title("Stress test: the network protects next-day air first", loc="left")
    ax.legend(frameon=False, loc="lower left", fontsize=8.5)
    ax.grid(alpha=0.12)
    fig.tight_layout()
    return fig


def save_flow_animation(session: PlanningSession, path: Path, fps: int = 1) -> None:
    """Animated GIF: optimized flows on the US map for each day of the forecast horizon."""
    fc = session.ensure_forecast(7)
    results = [optimize_flows(session.network, session.volumes(i)[1], solver=session.solver) for i in range(fc.horizon)]
    fig, ax = plt.subplots(figsize=(9.6, 6.2))

    def frame(i: int) -> list[Any]:
        ax.clear()
        r = results[i]
        draw_network(
            ax,
            session.network,
            r,
            f"{fc.dates[i]:%a %d %b}: {millions(r.demand)} pieces, {len(r.bottlenecks(999))} binding legs, "
            f"service {r.service_level:.2%}",
        )
        return []

    fig.tight_layout()
    anim = animation.FuncAnimation(fig, frame, frames=fc.horizon, blit=False)
    anim.save(str(path), writer=animation.PillowWriter(fps=fps), dpi=72)
    plt.close(fig)


def _b64(fig: Figure) -> str:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight")
    return base64.b64encode(buf.getvalue()).decode()


def render_dashboard(rep: Report, figs: dict[str, Figure]) -> str:
    """Self-contained HTML dashboard (images inlined, no JavaScript, no external assets)."""
    fc = rep.session.forecast
    assert fc is not None
    w = fc.backtest_wape
    by = {p.product: p for p in rep.base.products}
    kpis = [
        ("Peak-day pieces", millions(rep.base.demand), f"{fc.dates[rep.peak_idx]:%a %d %b}"),
        ("Plan cost / day", millions(rep.base.total_cost), "min-cost multi-commodity flow"),
        (
            "On commitment",
            f"{rep.base.service_level:.2%}",
            " · ".join(f"{c} {p.service_level:.1%}" for c, p in by.items()),
        ),
        (
            "Forecast WAPE",
            f"{w.get('holt_winters', float('nan')):.1%}",
            f"naive {w.get('seasonal_naive', float('nan')):.1%}",
        ),
        ("Peak +25% cost", millions(rep.surge.total_cost), f"service {rep.surge.service_level:.1%}"),
        ("MEM weather cost", millions(rep.weather.total_cost), f"service {rep.weather.service_level:.1%}"),
    ]
    rows = "".join(
        f"<tr><td>{html.escape(a.arc)}</td><td>{millions(a.flow)} / {millions(a.capacity)}</td>"
        f"<td>{a.utilization:.0%}</td><td>{a.marginal_value:.2f}</td></tr>"
        for a in rep.base.bottlenecks(8)
    )
    cards = "".join(
        f'<div class="kpi"><div class="k">{html.escape(k)}</div><div class="v">{html.escape(v)}</div>'
        f'<div class="s">{html.escape(s)}</div></div>'
        for k, v, s in kpis
    )
    img = {k: _b64(f) for k, f in figs.items()}
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>FlowCast report</title>
<style>
body{{font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;margin:0;background:#05060c;color:#e8ecff}}
header{{padding:18px 28px;border-bottom:1px solid #22264a}} header h1{{margin:0;font-size:20px;color:#ff2bd6}}
header p{{margin:4px 0 0;color:#8a90b2;font-size:13px}}
main{{padding:20px 28px;display:grid;gap:18px}}
.kpis{{display:grid;grid-template-columns:repeat(6,1fr);gap:12px}}
.kpi{{background:#0b0d1c;border:1px solid #22264a;border-radius:10px;padding:12px 14px}}
.k{{font-size:12px;color:#8a90b2}} .v{{font-size:24px;font-weight:700;margin-top:2px;color:#fff}} .s{{font-size:11px;color:#8a90b2}}
.grid{{display:grid;grid-template-columns:1.3fr 1fr;gap:18px}}
.card{{background:#0b0d1c;border:1px solid #22264a;border-radius:10px;padding:14px}} .card img{{width:100%}}
table{{width:100%;border-collapse:collapse;font-size:13px}} th,td{{text-align:left;padding:6px 8px;border-bottom:1px solid #1a1d38}}
th{{color:#8a90b2;font-weight:600}} pre{{white-space:pre-wrap;font-size:12.5px;background:#070915;padding:12px;border-radius:8px;color:#c9fbe5}}
.tag{{display:inline-block;border:1px solid #22e4ff;color:#22e4ff;border-radius:6px;padding:2px 8px;font-size:11px;margin-right:4px}}
</style></head><body>
<header><h1>FlowCast: peak-day plan</h1>
<p>Grok-orchestrated forecasting + OR-Tools optimization &middot; real US airport locations, synthetic volumes
&middot; solver: {html.escape(rep.base.solver)}</p></header>
<main>
<section class="kpis">{cards}</section>
<section class="grid">
  <div class="card"><img alt="US network map of optimized flows" src="data:image/png;base64,{img["network"]}"></div>
  <div class="card"><img alt="forecast by service level" src="data:image/png;base64,{img["forecast"]}"></div>
</section>
<section class="grid">
  <div class="card"><img alt="service level by scenario" src="data:image/png;base64,{img["products"]}">
    <img alt="stress test" src="data:image/png;base64,{img["stress"]}"></div>
  <div class="card"><h3 style="margin:2px 0 8px">Binding legs</h3>
    <table><tr><th>Leg</th><th>Flow / cap</th><th>Util</th><th>Marginal value</th></tr>{rows}</table>
    <h3 style="margin:14px 0 8px">Agent recommendation <span style="font-weight:400;color:#8a90b2;font-size:12px">offline planner; Grok when XAI_API_KEY is set</span></h3>
    <div>{"".join(f'<span class="tag">{html.escape(t)}</span>' for t in rep.agent_tools)}</div>
    <pre>{html.escape(rep.agent_answer)}</pre></div>
</section>
</main></body></html>"""


def write_report(session: PlanningSession, out: Path, flex_pool: float = 300_000.0, gif: bool = True) -> list[Path]:
    """Compute everything and write PNG charts, the flow GIF and report.html into ``out``."""
    out.mkdir(parents=True, exist_ok=True)
    rep = build_report(session, flex_pool)
    figs = {
        "network": fig_network(rep),
        "forecast": fig_forecast(rep),
        "products": fig_products(rep),
        "bottlenecks": fig_bottlenecks(rep),
        "stress": fig_stress(rep),
    }
    written = []
    for name, fig in figs.items():
        p = out / f"{name}.png"
        fig.savefig(p, bbox_inches="tight", dpi=120)
        written.append(p)
    dash = out / "report.html"
    dash.write_text(render_dashboard(rep, figs), encoding="utf-8")
    written.append(dash)
    for fig in figs.values():
        plt.close(fig)
    if gif:
        p = out / "flows.gif"
        save_flow_animation(session, p)
        written.append(p)
    return written
