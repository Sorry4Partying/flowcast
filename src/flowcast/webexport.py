"""Export real model runs to JSON for the animated web dashboard (``docs/index.html``).

Every number the dashboard shows comes from this file: the network on real airport
locations, the per-product demand history, the per-product forecasts with their empirical
error bands, LP solves for each scenario and each forecast day, the agent's answer and the
eval summary. Volumes, capacities and costs are synthetic.

Run ``flowcast export-web`` (or ``make web``) to regenerate ``docs/data/flowcast.json``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import __version__
from .geo import projected_arc
from .liveview import build_live
from .network import airports, arc_label
from .optimize import OptimizeResult, optimize_flows
from .products import KG_PER_PIECE, PRODUCTS
from .tools import PlanningSession

HISTORY_DAYS = 56
ARC_FIELDS = ["flow", "capacity", "added", "utilization", "marginal_value", *[f"flow_{p.code}" for p in PRODUCTS]]
DAY_ARC_FIELDS = ["flow", "utilization", *[f"flow_{p.code}" for p in PRODUCTS]]


def _r(v: float, nd: int = 0) -> float:
    return round(float(v), nd) if nd else float(round(float(v)))


def _solve_payload(session: PlanningSession, res: OptimizeResult, full: bool = True) -> dict[str, Any]:
    order = [arc_label(k) for k in session.network.arcs]
    by = {a.arc: a for a in res.arcs}
    rows = []
    for label in order:
        a = by[label]
        prod = [_r(a.by_product.get(p.code, 0.0)) for p in PRODUCTS]
        if full:
            rows.append([_r(a.flow), _r(a.capacity), _r(a.added), _r(a.utilization, 4), _r(a.marginal_value, 4), *prod])
        else:
            rows.append([_r(a.flow), _r(a.utilization, 4), *prod])
    out: dict[str, Any] = {
        "kpis": {
            "total_cost": _r(res.total_cost),
            "transport_cost": _r(res.transport_cost),
            "demand": _r(res.demand),
            "served": _r(res.served),
            "unserved": _r(res.unserved),
            "service_level": _r(res.service_level, 6),
            "flex_used": _r(res.flex_used),
        },
        "products": {
            p.product: {
                "demand": _r(p.demand),
                "served": _r(p.served),
                "unserved": _r(p.unserved),
                "service_level": _r(p.service_level, 6),
            }
            for p in res.products
        },
        "arcs": rows,
        "hubs": {
            h.hub: {
                "throughput": _r(h.throughput),
                "capacity": _r(h.capacity),
                "utilization": _r(h.utilization, 4),
                "marginal_value": _r(h.marginal_value, 4),
            }
            for h in res.hubs
        },
    }
    if full:
        out["bottlenecks"] = [
            {
                "arc": b.arc,
                "utilization": _r(b.utilization, 4),
                "marginal_value": _r(b.marginal_value, 4),
                "added": _r(b.added),
            }
            for b in res.bottlenecks(10)
        ]
    return out


def build_payload(
    session: PlanningSession,
    flex_pool: float = 300_000.0,
    surge: float = 1.25,
    weather_hub: str = "MEM",
    weather_pct: float = 60.0,
    evals: tuple[int, int] | None = None,
    live: bool = True,
) -> dict[str, Any]:
    net = session.network
    fc = session.ensure_forecast(7)
    peak = fc.peak_day_index()
    peak_date = fc.dates[peak]
    _, base_vols = session.volumes(peak)
    surge_vols = {k: v * surge for k, v in base_vols.items()}
    solver = session.solver
    weather_cap = net.sort_capacity[weather_hub] * weather_pct / 100
    runs = {
        "base": (optimize_flows(net, base_vols, solver=solver), "Base plan", "forecast peak day as forecast"),
        "surge": (
            optimize_flows(net, surge_vols, solver=solver),
            f"Peak season +{round((surge - 1) * 100)}%",
            f"every commodity x{surge:g}, no extra lift",
        ),
        "flex": (
            optimize_flows(net, surge_vols, flex_pool=flex_pool, solver=solver),
            f"Peak +{round((surge - 1) * 100)}% + flex lift",
            f"x{surge:g} demand with a {flex_pool / 1e3:.0f}k-piece pool of flexible overnight lift",
        ),
        "weather": (
            optimize_flows(net, base_vols, sort_overrides={weather_hub: weather_cap}, solver=solver),
            f"Hub weather: {weather_hub} −{round(100 - weather_pct)}%",
            f"{weather_hub} sort capacity cut to {weather_pct:g}% on the peak day",
        ),
    }
    scenarios = {}
    for key, (res, label, desc) in runs.items():
        scenarios[key] = {"label": label, "description": desc, **_solve_payload(session, res)}
    scenarios["flex"]["flex_pool"] = flex_pool
    scenarios["weather"]["weather"] = {"hub": weather_hub, "sort_capacity_pct": weather_pct}

    days = []
    for i, date in enumerate(fc.dates):
        _, vols = session.volumes(i)
        res = optimize_flows(net, vols, solver=solver)
        days.append({"date": date.strftime("%Y-%m-%d"), **_solve_payload(session, res, full=False)})

    agent_q = "Plan next week's peak day and tell me where to put flexible lift."
    from .agent import FlowCastAgent, MockPlanner

    agent = FlowCastAgent(session, MockPlanner()).run(agent_q)
    hist = session.demand.national_frame().tail(HISTORY_DAYS)
    roles = {n.id: n.kind for n in net.nodes.values()}
    return {
        "meta": {
            "project": "flowcast",
            "version": __version__,
            "solver": solver,
            "data": "synthetic",
            "units": "pieces",
            "kg_per_piece": KG_PER_PIECE,
            "note": "Airport locations and FAA cargo ranks are real public data. Hub roles, capacities, costs and "
            "all volumes are synthetic, produced by flowcast export-web from a seeded generator.",
        },
        "products": [{"code": p.code, "name": p.name, "range": [p.lo, p.hi]} for p in PRODUCTS],
        "airports": [
            {
                "code": a.code,
                "name": a.name,
                "x": round(xy[0], 1),
                "y": round(xy[1], 1),
                "rank": a.faa_cargo_rank_2023,
                "role": roles.get(a.code),
                "state": a.state,
                "prominent": a.code == "ONT",
                "mustLabel": a.state == "CA" or a.code in roles,
            }
            for a in airports().values()
            for xy in [_xy(a.lon, a.lat)]
        ],
        "network": {
            "nodes": [
                {"id": n.id, "kind": n.kind, "name": n.name, "x": n.x, "y": n.y, "home": n.home}
                for n in net.nodes.values()
            ],
            "arcs": [
                {
                    "id": a.label,
                    "src": a.src,
                    "dst": a.dst,
                    "mode": a.mode,
                    "km": a.km,
                    "cost": a.cost,
                    "path": projected_arc(
                        net.nodes[a.src].lon, net.nodes[a.src].lat, net.nodes[a.dst].lon, net.nodes[a.dst].lat, 20
                    ),
                }
                for a in net.arcs.values()
            ],
            "arc_fields": ARC_FIELDS,
            "day_arc_fields": DAY_ARC_FIELDS,
            "sort_capacity": net.sort_capacity,
        },
        "history": {
            "dates": [d.strftime("%Y-%m-%d") for d in hist.index],
            "by_product": {c: [_r(v) for v in hist[c]] for c in hist.columns},
        },
        "forecast": {
            "dates": [d.strftime("%Y-%m-%d") for d in fc.dates],
            "peak_index": peak,
            "peak_date": peak_date.strftime("%Y-%m-%d"),
            "backtest_wape": {k: round(v, 5) for k, v in fc.backtest_wape.items()},
            "by_product": {
                pf.product.code: {
                    "values": [_r(v) for v in pf.values],
                    "method": pf.method,
                    "wape": {k: round(v, 5) for k, v in pf.backtest_wape.items()},
                    "band": {k: (round(v, 5) if isinstance(v, float) else v) for k, v in pf.band.items()},
                }
                for pf in fc.products
            },
            "band_method": "empirical quantiles of |relative error| from a 6-fold, 7-day rolling-origin backtest",
        },
        "scenarios": scenarios,
        "order": list(scenarios),
        "days": days,
        "agent": {
            "backend": agent.backend,
            "question": agent_q,
            "tools": [t["tool"] for t in agent.trace],
            "answer": agent.answer,
        },
        "evals": {"passed": evals[0], "total": evals[1]} if evals else None,
        "live": build_live(session) if live else None,
    }


def _xy(lon: float, lat: float) -> tuple[float, float]:
    from .geo import project

    return project(lon, lat)


def write_payload(session: PlanningSession, path: Path, flex_pool: float = 300_000.0, run_evals: bool = True) -> Path:
    evals = None
    if run_evals:
        from .evaluation import run_suite

        results = run_suite(PlanningSession.synthetic(seed=7, solver=session.solver))
        evals = (sum(r.passed for r in results), len(results))
    payload = build_payload(session, flex_pool=flex_pool, evals=evals)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, separators=(",", ":")) + "\n")
    return path
