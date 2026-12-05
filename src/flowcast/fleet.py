"""Aircraft capacity against live volume: departures, deck positions and an early-warning check.

Every origin node (gateway or hub) has *pairs* (origin, destination, mode) that the optimal plan flies, and
each pair has scheduled *sections* (flights) with a generic fleet type and a synthetic tail-style ID. As the
streaming nowcast moves each node's projected volume, :func:`check_pair` re-runs a priority fill of the sections:

* pieces become available to a flight by its freight-close time (the scan curve at gateways, a ramp at hubs);
* a section is filled in priority order 1DA, then 2DA, then 3DA until its volume (ULD positions at the target
  cube utilization) or its structural payload is used up; what does not fit rolls to the next section of the pair;
* whatever is left after the last section is the projected shortfall, with a lead time before departure.

Status is **green** (fits, also in the upper nowcast band), **amber** (fits only with denser packing or in the
band's lower half) or **red** (does not fit even at the highest achievable cube utilization, or over payload).
:func:`mitigations` ranks fixes: denser packing, an upgauge, an extra section from an available spare, a
re-route to the other hub, or rolling the lowest priority products to the next bank (3DA, then 2DA, never 1DA first).

The same arithmetic is re-implemented in ``docs/assets/live.js`` for the live dashboard and checked against this
module. Tails, spares, groundings and departure times are synthetic.
"""

from __future__ import annotations

import math
import random
from typing import Any

from . import uld
from .network import parse_arc
from .optimize import OptimizeResult
from .products import PRODUCT_CODES

N_PROD = len(PRODUCT_CODES)
DAY = 1440
FLEET_ORDER = ("Heavy-100", "Large-65", "Medium-45", "Feeder-12")
PLAN_LOAD_FACTOR = 0.93  # sections are sized so the forecast fills about 93% of the pair's capacity at target packing
UTIL_HEADROOM = 0.08  # highest achievable cube utilization = target + 8 points
CLOSE_MIN = {"gateway": 60, "hub": 45}  # freight-close lead before departure
RAMP_MIN = 300  # hubs: pieces become boardable over the 5 h before close as inbound lands
TAIL_LETTERS = "BCGHJKLMNRSTV"
LEAD_AMBER_RATIO = 0.97
NODE_SHRINK_PIECES = 30_000.0


CubeUtil = float | str | None  # None: planned target; "hist": what recent weeks achieved; float: one value for all


def _util(code: str, cube_util: CubeUtil) -> float:
    p = uld.DEFAULT_PROFILES[code]
    if cube_util is None:
        return p.target_util
    if cube_util == "hist":
        return p.hist_util
    return float(cube_util)


def _cube(code: str, cube_util: CubeUtil) -> float:
    """ULD volume one piece of ``code`` consumes (m3) at the chosen cube utilization basis."""
    return uld.DEFAULT_PROFILES[code].cube_m3 / _util(code, cube_util)


def type_capacity(type_name: str) -> tuple[float, float]:
    ac = uld.REFERENCE_AIRCRAFT[type_name]
    return ac.volume_m3, ac.payload_kg


def _tail(rng: random.Random, used: set[str]) -> str:
    while True:
        t = f"N{rng.randint(100, 899)}{rng.choice(TAIL_LETTERS)}{rng.choice(TAIL_LETTERS)}"
        if t not in used:
            used.add(t)
            return t


def size_sections(base: list[float], load_factor: float = PLAN_LOAD_FACTOR) -> list[str]:
    """Fleet types for the sections that carry ``base`` pieces (1DA/2DA/3DA) at the plan load factor.

    Full heavy sections first, then the smallest type whose volume *and* payload cover the remainder.
    """
    need_v = sum(b * _cube(c, None) for b, c in zip(base, PRODUCT_CODES, strict=True)) / load_factor
    need_w = sum(b * uld.DEFAULT_PROFILES[c].avg_kg for b, c in zip(base, PRODUCT_CODES, strict=True)) / load_factor
    out: list[str] = []
    big_v, big_w = type_capacity(FLEET_ORDER[0])
    while need_v > big_v or need_w > big_w:
        out.append(FLEET_ORDER[0])
        need_v -= big_v
        need_w -= big_w
    if need_v > 0 or need_w > 0 or not out:
        fit = [t for t in reversed(FLEET_ORDER) if type_capacity(t)[0] >= need_v and type_capacity(t)[1] >= need_w]
        out.append(fit[0] if fit else FLEET_ORDER[0])
    return out


def build_fleet(res: OptimizeResult, kinds: dict[str, str], seed: int = 11) -> dict[str, Any]:
    """Synthetic schedule: pairs and sections per origin node from a plan, plus spares and groundings."""
    rng = random.Random(seed)
    used: set[str] = set()
    pairs: dict[str, dict[tuple[str, str, str], list[float]]] = {}
    for a in res.arcs:
        src, dst, _ = parse_arc(a.arc)
        mode = a.mode
        if mode not in ("air", "day"):
            continue
        row = pairs.setdefault(src, {}).setdefault((src, dst, mode), [0.0] * N_PROD)
        for i, c in enumerate(PRODUCT_CODES):
            row[i] += a.by_product.get(c, 0.0)
    nodes: dict[str, Any] = {}
    n_flight = 0
    for src in sorted(pairs):
        hub = kinds[src] != "gateway"
        plist: list[dict[str, Any]] = []
        for (_, dst, mode), base in sorted(pairs[src].items()):
            if sum(base) < 1:
                continue
            types = size_sections(base)
            if mode == "day":
                t0, step = 780, 25  # deferred day bank, 13:00 onward
            elif hub:
                t0, step = DAY + 90, 25  # hub sort bank, 01:30 next day onward
            else:
                t0, step = 1380, 20  # gateway night bank, 23:00 onward
            jitter = rng.randint(0, 10)
            flights = []
            for i, tname in enumerate(types):
                n_flight += 1
                flights.append(
                    {
                        "id": f"FC{n_flight + 1000}",
                        "dep": t0 + jitter + step * (i % 6),
                        "type": tname,
                        "tail": _tail(rng, used),
                    }
                )
            plist.append({"dest": dst, "mode": mode, "base": [round(b) for b in base], "flights": flights})
        n_f = sum(len(p["flights"]) for p in plist)
        top = min((str(f["type"]) for p in plist for f in p["flights"]), key=FLEET_ORDER.index, default="Medium-45")
        spares = [
            {
                "tail": _tail(rng, used),
                "type": top if rng.random() < 0.6 else FLEET_ORDER[min(2, FLEET_ORDER.index(top) + 1)],
            }
            for _ in range(max(1, round(n_f * 0.14)) if rng.random() < 0.8 else 0)
        ]
        aog = (
            [{"tail": _tail(rng, used), "type": top, "eta_h": rng.choice([6, 12, 18, 30])}]
            if rng.random() < 0.22
            else []
        )
        nodes[src] = {"kind": "hub" if hub else "gateway", "pairs": plist, "spares": spares, "aog": aog}
    return {
        "nodes": nodes,
        "cfg": {
            "plan_load_factor": PLAN_LOAD_FACTOR,
            "util_headroom": UTIL_HEADROOM,
            "close_min": CLOSE_MIN,
            "ramp_min": RAMP_MIN,
            "priority": list(PRODUCT_CODES),
        },
        "types": [
            {
                "code": a.code,
                "name": a.name,
                "model_class": a.model_class,
                "main_positions": a.main_positions,
                "lower_positions": a.lower_positions,
                "main_type": a.main_type,
                "lower_type": a.lower_type,
                "payload_kg": a.payload_kg,
                "volume_m3": round(a.volume_m3, 3),
            }
            for a in uld.REFERENCE_AIRCRAFT.values()
        ],
        "source": (
            "Synthetic schedule and tails built from the optimal plan's air and day-air arcs; "
            "fleet types are generic size classes."
        ),
    }


# --------------------------------------------------------------------------- availability


def scan_fraction(curve: list[float], t: float, step: float = 30.0) -> float:
    """Cumulative share (0..1) of a product's daily scans done by minute ``t`` (piecewise linear, ``step`` min grid)."""
    if t <= 0:
        return 0.0
    x = t / step
    if x >= len(curve) - 1:
        return curve[-1]
    i = int(x)
    return curve[i] + (curve[i + 1] - curve[i]) * (x - i)


def avail_fraction(kind: str, mode: str, curve: list[float], t: float, close: float) -> float:
    """Share of the node's daily volume that can be on board by minute ``t`` for a flight closing at ``close``."""
    if kind == "gateway" and mode == "air":
        return scan_fraction(curve, t)
    return min(1.0, max(0.0, (t - (close - RAMP_MIN)) / RAMP_MIN))


# --------------------------------------------------------------------------- check


def _fill(
    pair: dict[str, Any],
    kind: str,
    demand: list[float],
    curves: list[list[float]],
    now: float,
    cube_util: CubeUtil,
    avg_kg: float | None,
    at_departure: bool,
) -> dict[str, Any]:
    cube = [_cube(c, cube_util) for c in PRODUCT_CODES]
    kg = [avg_kg if avg_kg is not None else uld.DEFAULT_PROFILES[c].avg_kg for c in PRODUCT_CODES]
    taken = [0.0] * N_PROD
    rows = []
    close_lead = CLOSE_MIN[kind]
    for f in sorted(pair["flights"], key=lambda x: x["dep"]):
        vol_cap, kg_cap = type_capacity(f["type"])
        close = f["dep"] - close_lead
        t = close if at_departure else min(now, close)
        vol_rem, kg_rem = vol_cap, kg_cap
        load = [0.0] * N_PROD
        for p in range(N_PROD):
            avail = max(0.0, demand[p] * avail_fraction(kind, pair["mode"], curves[p], t, close) - taken[p])
            n = min(avail, math.floor(vol_rem / cube[p]), math.floor(kg_rem / kg[p]))
            n = max(0.0, n)
            load[p] = n
            taken[p] += n
            vol_rem -= n * cube[p]
            kg_rem -= n * kg[p]
        rows.append(
            {
                **f,
                "close": close,
                "load": load,
                "vol": vol_cap - vol_rem,
                "kg": kg_cap - kg_rem,
                "vol_cap": vol_cap,
                "kg_cap": kg_cap,
            }
        )
    last_close = max((r["close"] for r in rows), default=0.0)
    left = [
        max(0.0, demand[p] * avail_fraction(kind, pair["mode"], curves[p], last_close, last_close) - taken[p])
        for p in range(N_PROD)
    ]
    return {"rows": rows, "left": left}


def positions_used(aircraft: str, vol_used: float) -> tuple[int, int]:
    """Main-deck and lower-deck positions a volume of built-up cargo occupies (split by deck volume)."""
    ac = uld.REFERENCE_AIRCRAFT[aircraft]
    mv = uld.ULD_TYPES[ac.main_type].volume_m3
    lv = uld.ULD_TYPES[ac.lower_type].volume_m3
    main_vol, lower_vol = ac.main_positions * mv, ac.lower_positions * lv
    share = main_vol / (main_vol + lower_vol) if lower_vol else 1.0
    m = min(ac.main_positions, math.ceil(vol_used * share / mv - 1e-9)) if vol_used > 0 else 0
    lo = min(ac.lower_positions, math.ceil(vol_used * (1 - share) / lv - 1e-9)) if vol_used > 0 and lower_vol else 0
    return m, lo


def check_pair(
    pair: dict[str, Any],
    kind: str,
    now: float,
    ratio: list[float],
    band: list[float],
    curves: list[list[float]],
    cube_util: CubeUtil = None,
    avg_kg: float | None = None,
) -> dict[str, Any]:
    """Capacity check of one (origin, destination, mode) pair at minute ``now`` for the live ``ratio`` and ``band``."""
    base = pair["base"]
    demand = [base[p] * ratio[p] for p in range(N_PROD)]
    upper = [demand[p] * (1 + band[p]) for p in range(N_PROD)]
    proj = _fill(pair, kind, demand, curves, now, cube_util, avg_kg, True)
    live = _fill(pair, kind, demand, curves, now, cube_util, avg_kg, False)
    hi = _fill(pair, kind, upper, curves, now, cube_util, avg_kg, True)
    cube = [_cube(c, cube_util) for c in PRODUCT_CODES]
    raw = [uld.DEFAULT_PROFILES[c].cube_m3 for c in PRODUCT_CODES]
    kg = [avg_kg if avg_kg is not None else uld.DEFAULT_PROFILES[c].avg_kg for c in PRODUCT_CODES]
    flights = sorted(pair["flights"], key=lambda x: x["dep"])
    last_close = flights[-1]["dep"] - CLOSE_MIN[kind]
    vol_cap = sum(type_capacity(f["type"])[0] for f in flights)
    kg_cap = sum(type_capacity(f["type"])[1] for f in flights)
    frac = [avail_fraction(kind, pair["mode"], curves[p], last_close, last_close) for p in range(N_PROD)]
    dem_vol = sum(demand[p] * frac[p] * cube[p] for p in range(N_PROD))
    dem_kg = sum(demand[p] * frac[p] * kg[p] for p in range(N_PROD))
    dem_raw = sum(demand[p] * frac[p] * raw[p] for p in range(N_PROD))
    pos_ratio, wt_ratio = dem_vol / vol_cap, dem_kg / kg_cap
    tgt = [uld.DEFAULT_PROFILES[c].target_util for c in PRODUCT_CODES]
    avg_tgt = sum(demand[p] * frac[p] * raw[p] * tgt[p] for p in range(N_PROD)) / dem_raw if dem_raw else tgt[0]
    max_util = min(1.0, avg_tgt + UTIL_HEADROOM)
    cube_ratio = dem_raw / (vol_cap * max_util)
    hi_ratio = max(sum(upper[p] * frac[p] * cube[p] for p in range(N_PROD)) / vol_cap, wt_ratio * (1 + max(band)))
    if wt_ratio > 1 or cube_ratio > 1:
        status, binding = "red", "weight" if wt_ratio >= cube_ratio else "cube"
    elif pos_ratio > 1 or wt_ratio > LEAD_AMBER_RATIO:
        status, binding = "amber", "weight" if wt_ratio > pos_ratio else "positions"
    elif hi_ratio > 1:
        status, binding = "amber", "positions"
    else:
        status, binding = "green", "none"
    departed = now >= flights[-1]["dep"]
    left = proj["left"]
    short = [round(x) for x in left]
    for r in proj["rows"]:
        r["load"] = [round(x) for x in r["load"]]
    out_rows = []
    for rp, rl in zip(proj["rows"], live["rows"], strict=True):
        main, lower = positions_used(rp["type"], rp["vol"])
        main_now, lower_now = positions_used(rl["type"], rl["vol"])
        out_rows.append(
            {
                "id": rp["id"],
                "tail": rp["tail"],
                "type": rp["type"],
                "dep": rp["dep"],
                "close": rp["close"],
                "state": "departed" if now >= rp["dep"] else "closed" if now >= rp["close"] else "loading",
                "fill": rp["vol"] / rp["vol_cap"],
                "fill_now": rl["vol"] / rl["vol_cap"],
                "weight_fill": rp["kg"] / rp["kg_cap"],
                "load": rp["load"],
                "load_now": [round(x) for x in rl["load"]],
                "main": main,
                "lower": lower,
                "main_now": main_now,
                "lower_now": lower_now,
            }
        )
    return {
        "dest": pair["dest"],
        "mode": pair["mode"],
        "status": status,
        "binding": binding,
        "avg_util": sum(demand[p] * frac[p] * raw[p] for p in range(N_PROD)) / dem_vol if dem_vol else 0.0,
        "pos_ratio": pos_ratio,
        "cube_ratio": cube_ratio,
        "weight_ratio": wt_ratio,
        "upper_ratio": hi_ratio,
        "demand": [round(demand[p] * frac[p]) for p in range(N_PROD)],
        "short": short if (sum(short) > 0) else [0] * N_PROD,
        "short_vol": sum(left[p] * cube[p] for p in range(N_PROD)),
        "overflow_upper": sum(hi["left"]),
        "lead_min": (flights[-1]["dep"] - now) if not departed else 0,
        "departed": departed,
        "flights": out_rows,
    }


def mitigations(
    res: dict[str, Any],
    pair: dict[str, Any],
    node: dict[str, Any],
    siblings: list[dict[str, Any]],
    now: float,
    kind: str,
    cube_util: CubeUtil = None,
) -> list[dict[str, Any]]:
    """Ranked fixes for a pair that is amber or red; each says whether it closes the projected gap."""
    if res["status"] == "green" or res["departed"]:
        return []
    out: list[dict[str, Any]] = []
    cube = [_cube(c, cube_util) for c in PRODUCT_CODES]
    gap_vol = res["short_vol"]
    last = max(pair["flights"], key=lambda x: x["dep"])
    gap_pcs = sum(res["short"])
    if res["pos_ratio"] > 1 and res["cube_ratio"] <= 1:
        cur = res["avg_util"]
        need = cur * res["pos_ratio"]
        out.append(
            {
                "kind": "pack",
                "text": f"Tighten packing: cube utilization {cur:.1%} to {need:.1%} closes the gap",
                "resolves": True,
                "pieces": gap_pcs,
            }
        )
    if gap_pcs > 0:
        spare_types = sorted(node["spares"], key=lambda s: type_capacity(s["type"])[0])
        close = CLOSE_MIN[kind]
        ok_time = now < last["dep"] + 30 - close
        fit = next((s for s in spare_types if type_capacity(s["type"])[0] >= gap_vol), None)
        if spare_types and ok_time:
            s = fit or spare_types[-1]
            out.append(
                {
                    "kind": "extra",
                    "text": (
                        f"Add an extra section to {pair['dest']} with spare {s['tail']} ({s['type']}) "
                        f"departing {_hm(last['dep'] + 30)}."
                    ),
                    "resolves": fit is not None,
                    "tail": s["tail"],
                    "type": s["type"],
                    "dep": last["dep"] + 30,
                    "pieces": gap_pcs,
                }
            )
        cur_vol = type_capacity(last["type"])[0]
        for s in spare_types:
            if type_capacity(s["type"])[0] >= cur_vol + gap_vol and ok_time:
                out.append(
                    {
                        "kind": "upgauge",
                        "text": f"Upgauge {last['id']} from {last['type']} to {s['type']} using spare {s['tail']}.",
                        "resolves": True,
                        "tail": s["tail"],
                        "type": s["type"],
                        "flight": last["id"],
                        "pieces": gap_pcs,
                    }
                )
                break
        for sib in siblings:
            if sib["dest"] != pair["dest"] and sib["mode"] == pair["mode"] and sib["status"] == "green":
                slack_vol = sum(type_capacity(f["type"])[0] for f in sib["flights"]) - sum(
                    f["fill"] * type_capacity(f["type"])[0] for f in sib["flights"]
                )
                out.append(
                    {
                        "kind": "reroute",
                        "text": (
                            f"Re-route up to {round(slack_vol / (sum(cube) / N_PROD)):,} pieces via {sib['dest']} "
                            "(spare positions on its sections)."
                        ),
                        "resolves": slack_vol >= gap_vol,
                        "dest": sib["dest"],
                        "pieces": gap_pcs,
                    }
                )
                break
        roll = []
        left = list(res["short"])
        for p in range(N_PROD - 1, -1, -1):
            if left[p] > 0:
                roll.append(f"{left[p]:,} {PRODUCT_CODES[p]}")
        out.append(
            {
                "kind": "roll",
                "text": "Roll "
                + " then ".join(roll)
                + " to the next bank, lowest priority first; 1DA is the last to roll.",
                "resolves": True,
                "pieces": gap_pcs,
            }
        )
    return out


def _hm(minute: float) -> str:
    d, m = divmod(int(minute), DAY)
    return f"{m // 60:02d}:{m % 60:02d}" + (f" +{d}d" if d else "")


def node_ratios(
    location: dict[str, Any],
    idx: int,
    mark: int,
    forecast_scan_eod: list[float],
    f_weight: list[float],
    national: list[float],
) -> list[float]:
    """Nowcast/forecast ratio per product for a node at the 30-minute ``mark`` (scan stage).

    A small node's own ratio is noisy, so it is shrunk toward the national ratio by the pieces the node has
    scanned so far: ``national + (node - national) * seen / (seen + NODE_SHRINK_PIECES)``.
    """
    out = []
    for p in range(N_PROD):
        denom = forecast_scan_eod[p] * f_weight[p]
        node = location["nowcast"][idx][p][2][mark] / denom if denom > 0 else national[p]
        seen = location["actual"][idx][p][2][mark]
        out.append(national[p] + (node - national[p]) * seen / (seen + NODE_SHRINK_PIECES))
    return out


def check_node(
    fleet: dict[str, Any],
    node_id: str,
    now: float,
    ratio: list[float],
    band: list[float],
    curves: list[list[float]],
    cube_util: CubeUtil = None,
    avg_kg: float | None = None,
) -> dict[str, Any]:
    node = fleet["nodes"].get(node_id)
    if node is None:
        return {"pairs": [], "worst": "green", "alerts": []}
    kind = node["kind"]
    pairs = [check_pair(p, kind, now, ratio, band, curves, cube_util, avg_kg) for p in node["pairs"]]
    alerts = []
    for pr, spec in zip(pairs, node["pairs"], strict=True):
        pr["mitigations"] = mitigations(pr, spec, node, pairs, now, kind, cube_util)
        if pr["status"] != "green" and not pr["departed"]:
            alerts.append(
                {
                    "node": node_id,
                    "dest": pr["dest"],
                    "mode": pr["mode"],
                    "status": pr["status"],
                    "lead_min": pr["lead_min"],
                    "short": sum(pr["short"]),
                }
            )
    rank = {"green": 0, "amber": 1, "red": 2}
    worst = max((p["status"] for p in pairs), key=lambda s: rank[s], default="green")
    return {"pairs": pairs, "worst": worst, "alerts": alerts}


def live_alerts(
    live: dict[str, Any], mark: int, cube_util: CubeUtil = None, avg_kg: float | None = None
) -> list[dict[str, Any]]:
    """Every projected shortfall in the network at the ``mark``-th 30-minute sample of a ``live`` payload."""
    loc = live["locations"]
    ids = loc["ids"]
    fleet = live["fleet"]
    now = mark * loc["step_min"]
    band = [live["band"][p][2][min(live["n"] - 1, mark * 10)] for p in range(N_PROD)]
    fstage = [live["forecast_stage_eod"][c][2] for c in PRODUCT_CODES]
    out: list[dict[str, Any]] = []
    for node_id in fleet["nodes"]:
        i = ids.index(node_id)
        national = [live["nowcast"][p][2][min(live["n"] - 1, mark * 10)] / fstage[p] for p in range(N_PROD)]
        ratio = node_ratios(loc, i, mark, fstage, loc["weight"][i], national)
        out.extend(check_node(fleet, node_id, now, ratio, band, fleet["scan_curve"], cube_util, avg_kg)["alerts"])
    return out
