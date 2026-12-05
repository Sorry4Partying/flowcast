"""The ``live`` block of the dashboard JSON: one replayed intraday day, per location.

Takes the planning session's forecast for a day, generates the seeded synthetic event stream for it,
pushes every event through :class:`~flowcast.stream.StreamProcessor` (national running totals, nowcast
and triggers) and also keeps per-origin series for the clickable airports. Gateways originate volume.
Hubs are sort nodes, so their live numbers are their *catchment*: each gateway's pieces split by the share
of its first-hop flow the optimal plan sends into that hub. When a re-optimize trigger fires the LP is
re-solved on the nowcast volumes. Everything is synthetic and seeded; see ``docs/DESIGN.md``.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from . import stream as st
from .fleet import build_fleet, check_node, node_ratios
from .network import parse_arc
from .optimize import OptimizeResult, optimize_flows
from .products import PRODUCT_CODES
from .tools import PlanningSession
from .uld import export_config

LIVE_DAY_INDEX = 4  # Friday 4 Dec 2026 in the default forecast week
STEP_MS = 3 * st.MIN_MS  # national sampling
ORIGIN_STEP_MIN = 30  # per-location sampling
TARGET_SAMPLED_EVENTS = 1500


def _node_flows(res: OptimizeResult) -> dict[str, dict[str, list[int]]]:
    out: dict[str, dict[str, list[int]]] = {}
    for a in res.arcs:
        src, dst, _ = parse_arc(a.arc)
        v = [a.by_product.get(c, 0.0) for c in PRODUCT_CODES]
        for node, key in ((src, "out"), (dst, "in")):
            row = out.setdefault(node, {"in": [0] * len(v), "out": [0] * len(v)})
            row[key] = [row[key][i] + round(v[i]) for i in range(len(v))]
    return out


def _plan_payload(res: OptimizeResult) -> dict[str, Any]:
    return {
        "total_cost": round(res.total_cost),
        "demand": round(res.demand),
        "served": round(res.served),
        "unserved": round(res.unserved),
        "service_level": round(res.service_level, 5),
        "nodes": _node_flows(res),
    }


def _hub_catchment(net: Any, res: OptimizeResult, gateways: list[str]) -> dict[str, np.ndarray]:
    """For each hub, a (gateways x products) matrix: share of a gateway's first-hop flow that enters the hub."""
    hubs = [n for n, v in net.nodes.items() if v.kind != "gateway"]
    gi = {g: i for i, g in enumerate(gateways)}
    first = np.zeros((len(gateways), len(hubs), len(PRODUCT_CODES)))
    hi = {h: i for i, h in enumerate(hubs)}
    for a in res.arcs:
        src, dst, _ = parse_arc(a.arc)
        if src in gi and dst in hi:
            first[gi[src], hi[dst]] += [a.by_product.get(c, 0.0) for c in PRODUCT_CODES]
    tot = first.sum(axis=1, keepdims=True)
    share = np.divide(first, tot, out=np.zeros_like(first), where=tot > 0)
    return {h: share[:, hi[h], :] for h in hubs}


PARITY_CASES = (("PHX", 28, "hist"), ("SDF", 40, None), ("ONT", 34, 0.7))


def _parity(live: dict[str, Any]) -> list[dict[str, Any]]:
    """Reference results the browser re-computes and must match (pair status, shortfall, ratios)."""
    loc, fl = live["locations"], live["fleet"]
    fst = [live["forecast_stage_eod"][c][2] for c in PRODUCT_CODES]
    out = []
    for node, mark, util in PARITY_CASES:
        i = loc["ids"].index(node)
        k = min(live["n"] - 1, mark * 10)
        national = [live["nowcast"][p][2][k] / fst[p] for p in range(st.N_PROD)]
        ratio = node_ratios(loc, i, mark, fst, loc["weight"][i], national)
        band = [live["band"][p][2][k] for p in range(st.N_PROD)]
        res = check_node(fl, node, mark * loc["step_min"], ratio, band, fl["scan_curve"], util)
        out.append(
            {
                "node": node,
                "mark": mark,
                "util": util,
                "pairs": [
                    {
                        "dest": p["dest"],
                        "mode": p["mode"],
                        "status": p["status"],
                        "short": sum(p["short"]),
                        "pos": round(p["pos_ratio"], 4),
                    }
                    for p in res["pairs"]
                ],
            }
        )
    return out


def build_live(
    session: PlanningSession,
    day: int = LIVE_DAY_INDEX,
    seed: int = 1,
    cfg: st.DayConfig | None = None,
    reoptimize: bool = True,
) -> dict[str, Any]:
    cfg = cfg or st.LIVE_SCENARIO
    net = session.network
    fc = session.ensure_forecast(7)
    forecast = {pf.product.code: float(pf.values[day]) for pf in fc.products}
    gateways = sorted({o for o, _ in net.lanes})
    gi = {g: i for i, g in enumerate(gateways)}
    n_l = len(net.lanes)
    w = np.zeros((len(gateways), len(PRODUCT_CODES)))  # originating share by gateway
    t = np.zeros_like(w)  # terminating share
    for li, (o, d) in enumerate(net.lanes):
        w[gi[o]] += fc.shares[li]
        t[gi[d]] += fc.shares[li]
    assert fc.shares.shape[0] == n_l
    origin_w = {c: w[:, p] / w[:, p].sum() for p, c in enumerate(PRODUCT_CODES)}

    stream = st.generate_day(forecast, origin_w, tuple(gateways), seed=seed, cfg=cfg)
    bands = st.calibrate_bands(forecast)
    triggers: list[st.Trigger] = []
    proc = st.StreamProcessor(forecast, bands=bands, on_trigger=triggers.append)
    result = st.run_stream(stream.events(), proc, sample_every_ms=STEP_MS)
    snaps = result.snapshots
    n = len(snaps)
    minutes = np.array([s.ts_ms / st.MIN_MS for s in snaps])
    actual = np.stack([s.totals for s in snaps])  # (T, P, S)
    eod = np.stack([s.eod for s in snaps])
    band = np.stack([s.band for s in snaps])
    curves = st.nominal_curves()
    f = np.array([forecast[c] for c in PRODUCT_CODES])
    fcum = np.stack([f[:, None] * st._curve_at(curves, m) for m in minutes])  # (T, P, S)

    def series(a: np.ndarray, nd: int = 0) -> list[list[list[float]]]:
        return [[[round(float(a[i, p, s]), nd) for i in range(n)] for s in range(st.N_STAGE)] for p in range(st.N_PROD)]

    # per-location series (30 min)
    marks = np.arange(0, 24 * 60 + 1, ORIGIN_STEP_MIN, dtype=float)
    obs_g = stream.cumulative_by_origin(marks)  # (T, G, P, S)
    plan_res = optimize_flows(net, session.volumes(day)[1], solver=session.solver)
    catch = _hub_catchment(net, plan_res, gateways)
    locations: list[str] = [*gateways, *catch]
    obs = np.concatenate([obs_g, *[np.einsum("gp,tgps->tps", m, obs_g)[:, None] for m in catch.values()]], axis=1)
    weight = np.concatenate([w, *[(m * w).sum(axis=0, keepdims=True) for m in catch.values()]], axis=0)
    term = np.concatenate([t, *[np.zeros((1, st.N_PROD)) for _ in catch]], axis=0)
    loc_eod = np.zeros_like(obs)
    for li in range(len(locations)):
        f_l = f * weight[li]
        loc_eod[:, li] = st.nowcast(obs[:, li], f_l, marks, curves)[0]

    def loc_series(a: np.ndarray) -> list[list[list[list[int]]]]:
        return [
            [[[round(float(v)) for v in a[:, li, p, s]] for s in range(st.N_STAGE)] for p in range(st.N_PROD)]
            for li in range(len(locations))
        ]

    # sampled events for the map
    every = max(1, len(stream) // TARGET_SAMPLED_EVENTS)
    pick = slice(0, None, every)
    events = [
        [int(a), int(b), int(c), int(d), int(e)]
        for a, b, c, d, e in zip(
            stream.ts_ms[pick].tolist(),
            stream.stage[pick].tolist(),
            stream.prod[pick].tolist(),
            stream.origin[pick].tolist(),
            stream.pieces[pick].tolist(),
            strict=True,
        )
    ]

    reopt = None
    first = next((x for x in triggers if x.kind == "reoptimize"), None)
    if reoptimize and first is not None:
        vols = {k: v * first.multipliers[k[2]] for k, v in session.volumes(day)[1].items()}
        res = optimize_flows(net, vols, solver=session.solver)
        reopt = {
            "ts_ms": first.ts_ms,
            "multipliers": {k: round(v, 4) for k, v in first.multipliers.items()},
            **_plan_payload(res),
        }

    totals = stream.totals()
    fleet_block = {
        **build_fleet(plan_res, {n: v.kind for n, v in net.nodes.items()}),
        "scan_curve": [
            [round(float(curves[p, 2, int(m)] / curves[p, 2, -1]), 5) for m in marks] for p in range(st.N_PROD)
        ],
    }
    by_stage = {s: int((stream.stage == i).sum()) for i, s in enumerate(st.STAGES)}
    payload: dict[str, Any] = {
        "date": fc.dates[day].strftime("%Y-%m-%d"),
        "scenario": {
            "bias": {k: round(v, 4) for k, v in cfg.bias.items()},
            "surge": None
            if cfg.surge is None
            else {
                "product": cfg.surge.product,
                "start_min": cfg.surge.start_min,
                "duration_min": cfg.surge.duration_min,
                "pct": cfg.surge.pct,
            },
            "seed": seed,
            "note": "synthetic: 1DA runs soft, 2DA gets a late-morning order surge the forecast did not see",
        },
        "stages": [{"code": s, "name": st.STAGE_NAMES[s]} for s in st.STAGES],
        "step_ms": STEP_MS,
        "n": n,
        "forecast_eod": {c: round(forecast[c]) for c in PRODUCT_CODES},
        "forecast_stage_eod": {
            c: [round(float(forecast[c] * curves[p, s, -1])) for s in range(st.N_STAGE)]
            for p, c in enumerate(PRODUCT_CODES)
        },
        "final": {c: [round(float(totals[p, s])) for s in range(st.N_STAGE)] for p, c in enumerate(PRODUCT_CODES)},
        "actual": series(actual),
        "forecast": series(fcum),
        "nowcast": series(eod),
        "band": series(band, 4),
        "tender_rate": [[round(float(s.tender_rate[p]), 4) for s in snaps] for p in range(st.N_PROD)],
        "scan_rate": [[round(float(s.scan_rate[p]), 4) for s in snaps] for p in range(st.N_PROD)],
        "triggers": [x.to_dict() for x in triggers],
        "events": {
            "total": result.events,
            "by_stage": by_stage,
            "sample_every": every,
            "mean_batch": cfg.mean_batch,
            "rows": events,
        },
        "locations": {
            "ids": locations,
            "kinds": [net.nodes[c].kind for c in locations],
            "step_min": ORIGIN_STEP_MIN,
            "weight": [[round(float(x), 6) for x in r] for r in weight],
            "terminating": [[round(float(x * f[p])) for p, x in enumerate(r)] for r in term],
            "actual": loc_series(obs),
            "nowcast": loc_series(loc_eod),
            "catchment_note": (
                "Hubs sort rather than originate: their live numbers are the gateway pieces whose first hop "
                "enters the hub in the optimal plan."
            ),
        },
        "plan": {"forecast": _plan_payload(plan_res), "reopt": reopt},
        "fleet": fleet_block,
        "uld": export_config(),
    }
    payload["fleet"]["parity"] = _parity(payload)
    return payload
