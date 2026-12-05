"""Charts, animated flow map and a static HTML dashboard (matplotlib, headless).

Install with ``pip install flowcast[viz]`` and run ``flowcast report --out docs``.
Every figure is computed from a live run of the forecaster and optimizer on the
synthetic network; nothing is hand-drawn.
"""

from __future__ import annotations

import base64
import html
import io
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")

import matplotlib.dates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import matplotlib.ticker  # noqa: E402
import numpy as np  # noqa: E402
from matplotlib import animation  # noqa: E402
from matplotlib.axes import Axes  # noqa: E402
from matplotlib.colors import Normalize  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402

from .demand import network_daily_total  # noqa: E402
from .network import Network  # noqa: E402
from .optimize import OptimizeResult, optimize_flows  # noqa: E402
from .tools import PlanningSession  # noqa: E402

INK = "#1f2933"
MUTED = "#7b8794"
ACCENT = "#2f6fed"
CMAP = plt.get_cmap("RdYlGn_r")
NODE_STYLE = {
    "origin": {"marker": "s", "color": "#3e4c59", "size": 90, "label": "Origin"},
    "hub": {"marker": "o", "color": ACCENT, "size": 420, "label": "Hub"},
    "dest": {"marker": "^", "color": "#8e44ad", "size": 110, "label": "Destination"},
}

plt.rcParams.update(
    {
        "font.family": "DejaVu Sans",
        "font.size": 10,
        "axes.edgecolor": "#cbd2d9",
        "axes.labelcolor": INK,
        "axes.titleweight": "bold",
        "axes.titlesize": 12,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "xtick.color": MUTED,
        "ytick.color": MUTED,
        "figure.dpi": 110,
    }
)


def draw_network(ax: Axes, network: Network, result: OptimizeResult | None = None, title: str = "") -> None:
    """Draw nodes and arcs; with a result, arc width = flow and colour = utilization."""
    norm = Normalize(0.0, 1.0)
    by_label = {a.arc: a for a in result.arcs} if result else {}
    flows = [a.flow for a in result.arcs] if result else [1.0]
    fmax = max(max(flows), 1e-9)
    for arc in network.arcs.values():
        a, b = network.nodes[arc.src], network.nodes[arc.dst]
        rep = by_label.get(arc.label)
        if rep is None or rep.flow < 1e-6:
            ax.plot([a.x, b.x], [a.y, b.y], color="#e4e7eb", lw=0.6, zorder=1)
            continue
        ax.annotate(
            "",
            xy=(b.x, b.y),
            xytext=(a.x, a.y),
            arrowprops={
                "arrowstyle": "-|>",
                "color": CMAP(norm(rep.utilization)),
                "lw": 0.6 + 3.6 * rep.flow / fmax,
                "shrinkA": 9,
                "shrinkB": 9,
                "mutation_scale": 9,
                "connectionstyle": "arc3,rad=0.12",
                "alpha": 0.9,
            },
            zorder=2,
        )
    for kind, st in NODE_STYLE.items():
        pts = [n for n in network.nodes.values() if n.kind == kind]
        ax.scatter(
            [n.x for n in pts],
            [n.y for n in pts],
            s=st["size"],
            marker=str(st["marker"]),
            c=str(st["color"]),
            edgecolors="white",
            linewidths=1.5,
            zorder=3,
        )
        for n in pts:
            ax.text(
                n.x,
                n.y + (0 if kind == "hub" else 26),
                n.id,
                ha="center",
                va="center" if kind == "hub" else "bottom",
                fontsize=8 if kind != "hub" else 8.5,
                color="white" if kind == "hub" else INK,
                weight="bold",
                zorder=4,
            )
    ax.set_xlim(-40, 1040)
    ax.set_ylim(-40, 1060)
    ax.set_aspect("equal")
    ax.set_xticks([])
    ax.set_yticks([])
    for s in ax.spines.values():
        s.set_visible(False)
    if title:
        ax.set_title(title, loc="left")
    handles = [
        Line2D([], [], marker=str(st["marker"]), ls="", color=str(st["color"]), markersize=8, label=str(st["label"]))
        for st in NODE_STYLE.values()
    ]
    ax.legend(handles=handles, loc="lower left", frameon=False, fontsize=8, ncol=3)


def _utilization_colorbar(fig: Figure, ax: Axes) -> None:
    sm = plt.cm.ScalarMappable(cmap=CMAP, norm=Normalize(0, 1))
    cb = fig.colorbar(sm, ax=ax, fraction=0.035, pad=0.01)
    cb.set_label("Arc utilization (flow / capacity)")
    cb.ax.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0))


@dataclass
class Report:
    """Everything computed for the figures and the dashboard."""

    session: PlanningSession
    base: OptimizeResult
    flex: OptimizeResult
    flex_pool: float
    peak_idx: int
    sweep: list[tuple[float, OptimizeResult]]
    agent_answer: str
    agent_tools: list[str]


def build_report(session: PlanningSession, flex_pool: float = 300.0) -> Report:
    from .agent import FlowCastAgent, MockPlanner

    fc = session.ensure_forecast(7)
    peak_idx = fc.peak_day_index()
    _, vols = session.volumes(peak_idx)
    base = optimize_flows(session.network, vols, solver=session.solver)
    flex = optimize_flows(session.network, vols, flex_pool=flex_pool, solver=session.solver)
    sweep = [
        (m, optimize_flows(session.network, {k: v * m for k, v in vols.items()}, solver=session.solver))
        for m in np.round(np.arange(0.8, 1.61, 0.05), 2)
    ]
    agent = FlowCastAgent(session, MockPlanner()).run(
        "Plan next week's peak day and tell me where 300 units of flexible capacity should go."
    )
    return Report(
        session,
        base,
        flex,
        flex_pool,
        peak_idx,
        sweep,
        agent.answer,
        list(dict.fromkeys(t["tool"] for t in agent.trace)),
    )


def fig_network(rep: Report) -> Figure:
    fig, ax = plt.subplots(figsize=(8.6, 7.4))
    date = rep.session.forecast.dates[rep.peak_idx].strftime("%a %d %b") if rep.session.forecast else ""
    draw_network(
        ax,
        rep.session.network,
        rep.base,
        f"Optimized peak-day flows ({date}): {rep.base.demand:,.0f} units, service {rep.base.service_level:.1%}",
    )
    _utilization_colorbar(fig, ax)
    ax.text(0.0, -0.035, "Arc width = flow. Synthetic network.", transform=ax.transAxes, fontsize=8, color=MUTED)
    fig.tight_layout()
    return fig


def fig_forecast(rep: Report) -> Figure:
    fc = rep.session.forecast
    assert fc is not None
    hist = network_daily_total(rep.session.demand).tail(56)
    total = fc.daily_totals()
    fig, ax = plt.subplots(figsize=(9.5, 4.2))
    ax.plot(hist.index, hist.to_numpy(), color=INK, lw=1.6, label="Actual (synthetic)")
    ax.plot(
        [hist.index[-1], *total.index],
        [hist.to_numpy()[-1], *total.to_numpy()],
        color=ACCENT,
        lw=2.2,
        marker="o",
        ms=4,
        label="Forecast (Holt-Winters, per lane)",
    )
    ax.axvspan(total.index[0], total.index[-1], color=ACCENT, alpha=0.07)
    pk = fc.peak_day_index()
    ax.annotate(
        f"Peak {total.iloc[pk]:,.0f}",
        (total.index[pk], total.iloc[pk]),
        xytext=(0, 12),
        textcoords="offset points",
        ha="center",
        color=ACCENT,
        weight="bold",
    )
    w = fc.backtest_wape
    if w:
        ax.text(
            0.01,
            0.015,
            f"Rolling backtest WAPE: Holt-Winters {w['holt_winters']:.1%} vs seasonal naive {w['seasonal_naive']:.1%}",
            transform=ax.transAxes,
            fontsize=9,
            color=MUTED,
        )
    ax.set_title("Daily network volume and 7-day forecast", loc="left")
    ax.set_ylabel("Units per day")
    ax.yaxis.set_major_formatter(matplotlib.ticker.StrMethodFormatter("{x:,.0f}"))
    ax.legend(frameon=False, loc="lower right", bbox_to_anchor=(1.0, 1.0), ncol=2, fontsize=9)
    ax.grid(axis="y", color="#eef0f2")
    ax.xaxis.set_major_locator(matplotlib.dates.WeekdayLocator(byweekday=0))
    ax.xaxis.set_major_formatter(matplotlib.dates.DateFormatter("%d %b"))
    lo, hi = ax.get_ylim()
    ax.set_ylim(lo, hi + 0.08 * (hi - lo))
    fig.tight_layout()
    return fig


def fig_bottlenecks(rep: Report, top: int = 8) -> Figure:
    arcs = sorted(rep.base.arcs, key=lambda a: -a.marginal_value)[:top]
    arcs = [a for a in arcs if a.marginal_value > 1e-6][::-1]
    added = {a.arc: a.added for a in rep.flex.arcs}
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10, 4.2), gridspec_kw={"width_ratios": [1.2, 1]})
    y = np.arange(len(arcs))
    ax1.barh(y, [a.marginal_value for a in arcs], color=ACCENT)
    ax1.set_yticks(y, [a.arc for a in arcs])
    ax1.set_xlabel("Marginal value (cost saved per extra unit of capacity)")
    ax1.set_title("Where capacity is worth most (LP duals)", loc="left")
    for yi, a in zip(y, arcs, strict=True):
        ax1.text(a.marginal_value, yi, f" {a.marginal_value:.2f}", va="center", fontsize=8, color=INK)
    ax2.barh(y, [added.get(a.arc, 0.0) for a in arcs], color="#27ae60")
    ax2.set_yticks(y, [""] * len(arcs))
    ax2.set_xlabel("Flex units allocated")
    ax2.set_title(f"Optimizer's split of a {rep.flex_pool:.0f}-unit flex pool", loc="left")
    saving = rep.base.total_cost - rep.flex.total_cost
    ax2.text(0.98, 0.03, f"Net saving {saving:,.0f}/day", transform=ax2.transAxes, ha="right", fontsize=9, color=MUTED)
    fig.tight_layout()
    return fig


def fig_stress(rep: Report) -> Figure:
    ms = [m for m, _ in rep.sweep]
    cost = [r.total_cost for _, r in rep.sweep]
    svc = [r.service_level for _, r in rep.sweep]
    fig, ax = plt.subplots(figsize=(9.5, 4.0))
    ax.plot(ms, cost, color=INK, lw=2, marker="o", ms=4, label="Total cost")
    ax.set_xlabel("Demand multiplier on the peak-day forecast")
    ax.set_ylabel("Total daily cost")
    ax.yaxis.set_major_formatter(matplotlib.ticker.StrMethodFormatter("{x:,.0f}"))
    ax2 = ax.twinx()
    ax2.plot(ms, svc, color="#c0392b", lw=2, marker="s", ms=4, label="Service level")
    ax2.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0))
    ax2.set_ylabel("Service level", color="#c0392b")
    ax2.spines["right"].set_visible(True)
    knee = next((m for m, r in rep.sweep if r.unserved > 1e-6), None)
    if knee is not None:
        ax.axvline(knee, color=MUTED, ls="--", lw=1)
        ax.text(knee, min(cost), f"  volume starts going unserved at {knee:.2f}x", color=MUTED, fontsize=9, va="bottom")
    ax.set_title("Stress test: cost and service level as peak demand grows", loc="left")
    lines = ax.get_lines()[:1] + ax2.get_lines()
    ax.legend(lines, [str(ln.get_label()) for ln in lines], frameon=False, loc="center left")
    fig.tight_layout()
    return fig


def save_flow_animation(session: PlanningSession, path: Path, fps: int = 1) -> None:
    """Animated GIF: optimized flows for each day of the forecast horizon."""
    fc = session.ensure_forecast(7)
    results = [optimize_flows(session.network, session.volumes(i)[1], solver=session.solver) for i in range(fc.horizon)]
    fig, ax = plt.subplots(figsize=(7.2, 6.6))

    def frame(i: int) -> list[Any]:
        ax.clear()
        r = results[i]
        draw_network(
            ax,
            session.network,
            r,
            f"{fc.dates[i].strftime('%a %d %b')}: {r.demand:,.0f} units, "
            f"{len(r.bottlenecks(99))} binding arcs, service {r.service_level:.0%}",
        )
        return []

    _utilization_colorbar(fig, ax)
    fig.tight_layout()
    anim = animation.FuncAnimation(fig, frame, frames=fc.horizon, blit=False)
    anim.save(str(path), writer=animation.PillowWriter(fps=fps), dpi=80)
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
    kpis = [
        ("Peak-day demand", f"{rep.base.demand:,.0f}", fc.dates[rep.peak_idx].strftime("%a %d %b")),
        ("Plan cost", f"{rep.base.total_cost:,.0f}", "per day, min-cost flow"),
        ("Service level", f"{rep.base.service_level:.1%}", f"{rep.base.unserved:,.0f} units unserved"),
        (
            "Forecast WAPE",
            f"{w.get('holt_winters', float('nan')):.1%}",
            f"naive {w.get('seasonal_naive', float('nan')):.1%}",
        ),
        ("Flex saving", f"{rep.base.total_cost - rep.flex.total_cost:,.0f}", f"from {rep.flex_pool:.0f} flex units"),
    ]
    rows = "".join(
        f"<tr><td>{html.escape(a.arc)}</td><td>{a.flow:,.0f} / {a.capacity:,.0f}</td>"
        f"<td>{a.utilization:.0%}</td><td>{a.marginal_value:.2f}</td>"
        f"<td>{next((f.added for f in rep.flex.arcs if f.arc == a.arc), 0):,.0f}</td></tr>"
        for a in rep.base.bottlenecks(8)
    )
    cards = "".join(
        f'<div class="kpi"><div class="k">{html.escape(k)}</div><div class="v">{html.escape(v)}</div>'
        f'<div class="s">{html.escape(s)}</div></div>'
        for k, v, s in kpis
    )
    img = {k: _b64(f) for k, f in figs.items()}
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>FlowCast dashboard</title>
<style>
body{{font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;margin:0;background:#f5f7fa;color:#1f2933}}
header{{background:#111827;color:#fff;padding:18px 28px}} header h1{{margin:0;font-size:20px}}
header p{{margin:4px 0 0;color:#9aa5b1;font-size:13px}}
main{{padding:20px 28px;display:grid;gap:18px}}
.kpis{{display:grid;grid-template-columns:repeat(5,1fr);gap:12px}}
.kpi{{background:#fff;border-radius:10px;padding:12px 14px;box-shadow:0 1px 2px #0001}}
.k{{font-size:12px;color:#7b8794}} .v{{font-size:24px;font-weight:700;margin-top:2px}} .s{{font-size:11px;color:#9aa5b1}}
.grid{{display:grid;grid-template-columns:1.05fr 1fr;gap:18px}}
.card{{background:#fff;border-radius:10px;padding:14px;box-shadow:0 1px 2px #0001}} .card img{{width:100%}}
table{{width:100%;border-collapse:collapse;font-size:13px}} th,td{{text-align:left;padding:6px 8px;border-bottom:1px solid #eef0f2}}
th{{color:#7b8794;font-weight:600}} pre{{white-space:pre-wrap;font-size:12.5px;background:#f8fafc;padding:12px;border-radius:8px}}
.tag{{display:inline-block;background:#eef2ff;color:#2f6fed;border-radius:6px;padding:2px 8px;font-size:11px;margin-right:4px}}
</style></head><body>
<header><h1>FlowCast: peak-day plan</h1>
<p>Grok-orchestrated forecasting + OR-Tools optimization &middot; synthetic data &middot; solver: {html.escape(rep.base.solver)}</p></header>
<main>
<section class="kpis">{cards}</section>
<section class="grid">
  <div class="card"><img alt="network flows" src="data:image/png;base64,{img["network"]}"></div>
  <div style="display:grid;gap:18px">
    <div class="card"><img alt="forecast" src="data:image/png;base64,{img["forecast"]}"></div>
    <div class="card"><h3 style="margin:2px 0 8px">Binding arcs</h3>
      <table><tr><th>Arc</th><th>Flow / cap</th><th>Util</th><th>Marginal value</th><th>Flex added</th></tr>{rows}</table></div>
  </div>
</section>
<section class="grid">
  <div class="card"><img alt="bottlenecks" src="data:image/png;base64,{img["bottlenecks"]}"></div>
  <div class="card"><h3 style="margin:2px 0 8px">Agent recommendation <span style="font-weight:400;color:#9aa5b1;font-size:12px">offline planner; Grok when XAI_API_KEY is set</span></h3>
    <div>{"".join(f'<span class="tag">{html.escape(t)}</span>' for t in rep.agent_tools)}</div>
    <pre>{html.escape(rep.agent_answer)}</pre></div>
</section>
</main></body></html>"""


def write_report(session: PlanningSession, out: Path, flex_pool: float = 300.0, gif: bool = True) -> list[Path]:
    """Compute everything and write PNG charts, the flow GIF and dashboard.html into ``out``."""
    out.mkdir(parents=True, exist_ok=True)
    rep = build_report(session, flex_pool)
    figs = {
        "network": fig_network(rep),
        "forecast": fig_forecast(rep),
        "bottlenecks": fig_bottlenecks(rep),
        "stress": fig_stress(rep),
    }
    written = []
    for name, fig in figs.items():
        p = out / f"{name}.png"
        fig.savefig(p, bbox_inches="tight", dpi=130)
        written.append(p)
    dash = out / "dashboard.html"
    dash.write_text(render_dashboard(rep, figs), encoding="utf-8")
    written.append(dash)
    for fig in figs.values():
        plt.close(fig)
    if gif:
        p = out / "flows.gif"
        save_flow_animation(session, p)
        written.append(p)
    return written
