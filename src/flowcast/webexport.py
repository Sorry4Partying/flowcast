"""Export real model runs to JSON for the animated web dashboard (``docs/index.html``).

Every number the dashboard shows comes from this file: the synthetic network, demand
history, the per-lane forecast and its empirical uncertainty band, optimizer solves for
each scenario and each forecast day, the agent's answer and the eval summary.

Run ``flowcast export-web`` (or ``make web``) to regenerate ``docs/data/flowcast.json``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from . import __version__
from .demand import network_daily_total
from .forecast import forecast_series
from .network import Lane
from .optimize import OptimizeResult, optimize_flows
from .tools import PlanningSession


def empirical_band(session: PlanningSession, horizon: int = 7, folds: int = 6) -> dict[str, Any]:
    """Network-level forecast error from a rolling-origin backtest.

    For each fold the per-lane forecaster is refit on data up to the cut, lane forecasts
    are summed, and the relative error of the network total is recorded for every day of
    the horizon. Quantiles of the absolute relative error give empirical 80% / 95% bands.
    """
    demand = session.demand
    pivot = demand.pivot_table(index="date", columns=["origin", "dest"], values="volume").sort_index()
    errors: list[float] = []
    n = len(pivot)
    for k in range(folds, 0, -1):
        cut = n - k * horizon
        train, test = pivot.iloc[:cut], pivot.iloc[cut : cut + horizon]
        total_fc = np.zeros(len(test))
        for col in pivot.columns:
            fc, _ = forecast_series(train[col].to_numpy(dtype=float), len(test))
            total_fc += fc
        actual = test.sum(axis=1).to_numpy()
        errors.extend(((actual - total_fc) / total_fc).tolist())
    abs_err = np.abs(np.asarray(errors))
    return {
        "method": f"empirical quantiles of |relative error| from a {folds}-fold rolling-origin backtest",
        "samples": int(abs_err.size),
        "q80": float(np.quantile(abs_err, 0.80)),
        "q95": float(np.quantile(abs_err, 0.95)),
        "bias": float(np.mean(errors)),
    }


def _hub_utilization(session: PlanningSession, res: OptimizeResult) -> dict[str, float]:
    """Inbound flow / inbound capacity (incl. flex added) per hub."""
    by_arc = {a.arc: a for a in res.arcs}
    out = {}
    for hub in session.network.of_kind("hub"):
        inbound = [by_arc[a.label] for a in session.network.arcs.values() if a.dst == hub]
        cap = sum(a.capacity + a.added for a in inbound)
        out[hub] = sum(a.flow for a in inbound) / cap if cap else 0.0
    return out


def _solve_payload(session: PlanningSession, res: OptimizeResult) -> dict[str, Any]:
    return {
        "kpis": {
            "demand": res.demand,
            "total_cost": res.total_cost,
            "transport_cost": res.transport_cost,
            "served": res.served,
            "unserved": res.unserved,
            "service_level": res.service_level,
            "flex_used": res.flex_used,
        },
        "arcs": {
            a.arc: {
                "flow": round(a.flow, 3),
                "capacity": a.capacity,
                "added": round(a.added, 3),
                "utilization": round(a.utilization, 4),
                "marginal_value": round(a.marginal_value, 4),
            }
            for a in res.arcs
        },
        "hubs": {h: round(u, 4) for h, u in _hub_utilization(session, res).items()},
        "bottlenecks": [b.arc for b in res.bottlenecks(8)],
    }


def build_payload(session: PlanningSession, flex_pool: float = 300.0, surge: float = 1.25) -> dict[str, Any]:
    from .agent import FlowCastAgent, MockPlanner
    from .evaluation import run_suite

    net = session.network
    fc = session.ensure_forecast(7)
    peak = fc.peak_day_index()
    _, vols = session.volumes(peak)

    def scaled(m: float) -> dict[Lane, float]:
        return {k: v * m for k, v in vols.items()}

    scenarios = {
        "base": ("Base plan", optimize_flows(net, vols, solver=session.solver)),
        "surge": (f"Demand +{round((surge - 1) * 100)}%", optimize_flows(net, scaled(surge), solver=session.solver)),
        "flex": (
            f"Flex pool {flex_pool:.0f}",
            optimize_flows(net, vols, flex_pool=flex_pool, solver=session.solver),
        ),
    }
    days = []
    for i in range(fc.horizon):
        res = optimize_flows(net, session.volumes(i)[1], solver=session.solver)
        days.append({"date": fc.dates[i].strftime("%Y-%m-%d"), **_solve_payload(session, res)})

    hist = network_daily_total(session.demand).tail(56)
    totals = fc.daily_totals()
    question = f"Plan next week's peak day and tell me where {flex_pool:.0f} units of flexible capacity should go."
    agent = FlowCastAgent(session, MockPlanner()).run(question)
    evals = run_suite(session)

    return {
        "meta": {
            "project": "flowcast",
            "version": __version__,
            "solver": session.solver,
            "data": "synthetic",
            "note": "All values are produced by flowcast export-web from a seeded synthetic network.",
        },
        "network": {
            "nodes": [{"id": n.id, "kind": n.kind, "x": round(n.x, 2), "y": round(n.y, 2)} for n in net.nodes.values()],
            "arcs": [
                {"id": a.label, "src": a.src, "dst": a.dst, "capacity": a.capacity, "cost": a.cost}
                for a in net.arcs.values()
            ],
        },
        "history": [
            {"date": d.strftime("%Y-%m-%d"), "value": round(float(v), 1)}
            for d, v in zip(pd.DatetimeIndex(hist.index), hist.to_numpy(), strict=True)
        ],
        "forecast": {
            "dates": [d.strftime("%Y-%m-%d") for d in fc.dates],
            "values": [round(float(v), 1) for v in totals],
            "peak_index": peak,
            "backtest_wape": fc.backtest_wape,
            "band": empirical_band(session),
        },
        "scenarios": {
            key: {"label": label, "flex_pool": flex_pool if key == "flex" else 0.0, **_solve_payload(session, res)}
            for key, (label, res) in scenarios.items()
        },
        "days": days,
        "agent": {
            "backend": agent.backend,
            "question": question,
            "tools": [t["tool"] for t in agent.trace],
            "answer": agent.answer,
        },
        "evals": {"passed": sum(r.passed for r in evals), "total": len(evals)},
    }


def write_payload(session: PlanningSession, out: Path, **kwargs: Any) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(build_payload(session, **kwargs), separators=(",", ":")), encoding="utf-8")
    return out
