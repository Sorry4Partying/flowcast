"""Evals for the intraday stream and the aircraft capacity check (family ``stream`` and ``capacity``).

All inputs are synthetic and seeded; each case returns a list of problems (empty = pass), like the
optimizer invariants in :mod:`flowcast.evaluation`.
"""

from __future__ import annotations

import io
import time
from collections.abc import Callable
from typing import Any

import numpy as np

from . import fleet as fl
from . import stream as st
from .liveview import build_live
from .products import PRODUCT_CODES, PRODUCTS
from .tools import PlanningSession

Case = tuple[str, str, Callable[[], list[str]]]  # (family, id, check)

HELD_OUT_DAYS = 24
INFO: dict[str, str] = {}  # measured numbers shown in the detail column when a case passes
F = {"1DA": 1.86e6, "2DA": 2.82e6, "3DA": 1.17e6}


def _held_out() -> list[tuple[st.DayStream, np.ndarray]]:
    rng = np.random.default_rng(321)
    w = {c: np.ones(1) for c in PRODUCT_CODES}
    out = []
    for d in range(HELD_OUT_DAYS):
        day = st.generate_day(F, w, ("A",), seed=5000 + d, cfg=st.random_day(rng))
        out.append((day, day.cumulative(np.array([720.0, 840.0, 960.0, 1080.0]))))
    return out


def live_cases(session: PlanningSession) -> list[Case]:
    cache: dict[str, Any] = {}

    def live() -> dict[str, Any]:
        if "live" not in cache:
            cache["live"] = build_live(session, reoptimize=False)
        return cache["live"]  # type: ignore[no-any-return]

    def held() -> list[tuple[st.DayStream, np.ndarray]]:
        if "held" not in cache:
            cache["held"] = _held_out()
        return cache["held"]  # type: ignore[no-any-return]

    fa = np.array([F[c] for c in PRODUCT_CODES])
    curves = st.nominal_curves()

    def conservation() -> list[str]:
        day = st.generate_day(
            F, {c: np.ones(3) / 3 for c in PRODUCT_CODES}, ("A", "B", "C"), seed=3, cfg=st.LIVE_SCENARIO
        )
        probs = []
        ts = day.ts_ms
        if not (np.all(np.diff(ts) >= 0) and ts.min() >= 0 and ts.max() < st.DAY_MS):
            probs.append("events not time-ordered inside the day (ms)")
        tot = day.totals()
        if not np.all(tot[:, 0] >= tot[:, 1]) or not np.all(tot[:, 1] >= tot[:, 2]):
            probs.append("a stage exceeds its upstream stage")
        replay = np.zeros_like(tot)
        for ev in day.events():
            replay[st.PROD_INDEX[ev.product], st.STAGE_INDEX[ev.stage]] += ev.pieces
        if not np.allclose(replay, tot):
            probs.append("event replay does not equal the generated totals")
        cum = day.cumulative(np.arange(0, 1441, 15.0))
        if np.any(cum[..., 1] > cum[..., 0] + 1e-6) or np.any(cum[..., 2] > cum[..., 1] + 1e-6):
            probs.append("causality violated: pickups ahead of labels or scans ahead of pickups")
        by_o = day.cumulative_by_origin(np.array([1440.0]))[0].sum(axis=0)
        if not np.allclose(by_o, tot):
            probs.append("per-origin totals do not sum to the national totals")
        return probs

    def ranges() -> list[str]:
        fin = live()["final"]
        return [
            f"{p.code} final labels {fin[p.code][0]:,} outside {p.lo:,.0f}-{p.hi:,.0f}"
            for p in PRODUCTS
            if not (p.lo <= fin[p.code][0] <= p.hi)
        ]

    def nowcast_accuracy() -> list[str]:
        probs = []
        err12, err16, errf = [], [], []
        for day, cum in held():
            tot = day.totals()
            err_f = float(np.abs(fa * curves[:, 2, -1] / tot[:, 2] - 1).mean())
            errf.append(err_f)
            err12.append(float(np.abs(st.nowcast(cum[0], fa, 720, curves)[0][:, 2] / tot[:, 2] - 1).mean()))
            err16.append(float(np.abs(st.nowcast(cum[2], fa, 960, curves)[0][:, 2] / tot[:, 2] - 1).mean()))
        f, a, b = np.mean(errf), np.mean(err12), np.mean(err16)
        if a >= f:
            probs.append(f"12:00 nowcast MAE {a:.2%} not below the static forecast's {f:.2%}")
        if b >= 0.015:
            probs.append(f"16:00 nowcast MAE {b:.2%} is not under 1.5%")
        INFO["nowcast-accuracy"] = (
            f"scan-stage EOD MAE: static forecast {f:.2%}, nowcast {a:.2%} at 12:00, {b:.2%} at 16:00"
        )
        return probs

    def band_coverage() -> list[str]:
        bands = st.calibrate_bands(F)
        hits = []
        for day, cum in held():
            tot = day.totals()
            eod = st.nowcast(cum[1], fa, 840, curves)[0]
            hits.append(np.abs(eod[:, 2] / tot[:, 2] - 1) <= bands.at(840)[0][:, 2])
        cov = float(np.mean(hits))
        INFO["band-coverage"] = f"q80 band covered {cov:.0%} of held-out outcomes at 14:00"
        return [] if 0.65 <= cov <= 0.95 else [f"q80 band covered {cov:.0%} of held-out outcomes at 14:00"]

    def false_alarms_and_detection() -> list[str]:
        bands = st.calibrate_bands(F)
        w = {c: np.ones(1) for c in PRODUCT_CODES}
        n = 24
        false = sum(
            bool(st.day_checkpoints(st.generate_day(F, w, ("A",), seed=7000 + d, cfg=st.DayConfig()), F, bands))
            for d in range(n)
        )
        surge = st.DayConfig(surge=st.Surge("2DA", 600, 240, 0.08))
        det, delays = 0, []
        for d in range(n):
            trig = [
                t
                for t in st.day_checkpoints(st.generate_day(F, w, ("A",), seed=8000 + d, cfg=surge), F, bands)
                if t.product == "2DA" and t.kind == "reforecast" and t.deviation > 0
            ]
            if trig:
                det += 1
                delays.append(trig[0].ts_ms / st.MIN_MS - 600)
        INFO["alerts-false-vs-detect"] = (
            f"false alarms on {false}/{n} clean days; +8% 2DA surge found on {det}/{n}, median delay "
            f"{float(np.median(delays)) if delays else float('nan'):.0f} min after the surge starts"
        )
        probs = []
        if false / n > 0.20:
            probs.append(f"false-alarm rate {false / n:.0%} on days that match the forecast")
        if det / n < 0.8:
            probs.append(f"only {det / n:.0%} of +8% 2DA surges were detected")
        return probs

    def latency() -> list[str]:
        day = st.generate_day(F, {c: np.ones(2) / 2 for c in PRODUCT_CODES}, ("A", "B"), seed=1, cfg=st.LIVE_SCENARIO)
        evs = list(day.events())
        proc = st.StreamProcessor(F, bands=st.calibrate_bands(F))
        t0 = time.perf_counter()
        for ev in evs:
            proc.process(ev)
        us = (time.perf_counter() - t0) / len(evs) * 1e6
        INFO["event-latency"] = f"{len(evs):,} events, {us:.1f} us/event ({1e6 / us:,.0f} events/s, single thread)"
        return [] if us < 200 else [f"{us:.0f} us per event, over the 200 us budget"]

    def jsonl_roundtrip() -> list[str]:
        day = st.generate_day(F, {c: np.ones(2) / 2 for c in PRODUCT_CODES}, ("A", "B"), seed=2, cfg=st.DayConfig())
        evs = [e for _, e in zip(range(5000), day.events(), strict=False)]
        buf = io.StringIO("".join(__import__("json").dumps(e.to_dict()) + "\n" for e in evs))
        back = list(st.JsonLinesSource(buf))
        return [] if back == evs else ["events changed in a JSON Lines round trip"]

    # ---------------------------------------------------------------- capacity

    def alerts_at(mark: int, util: Any = "hist") -> list[dict[str, Any]]:
        return fl.live_alerts(live(), mark, util)

    def plan_fits() -> list[str]:
        lv = live()
        fleet = lv["fleet"]
        probs = []
        curves_ = fleet["scan_curve"]
        for node_id in fleet["nodes"]:
            res = fl.check_node(fleet, node_id, 0.0, [1.0, 1.0, 1.0], [0.0, 0.0, 0.0], curves_)
            for p in res["pairs"]:
                if p["status"] != "green" or sum(p["short"]):
                    probs.append(f"{node_id}->{p['dest']} is {p['status']} at forecast volume and target packing")
        return probs[:5]

    def shortfall_monotone() -> list[str]:
        fleet = live()["fleet"]
        node = max(fleet["nodes"].values(), key=lambda n: len(n["pairs"]))
        pair = max(node["pairs"], key=lambda p: sum(p["base"]))
        prev = -1.0
        probs = []
        for m in (0.9, 1.0, 1.1, 1.2, 1.4, 1.8):
            r = fl.check_pair(pair, node["kind"], 0.0, [m] * 3, [0.0] * 3, fleet["scan_curve"])
            tot = r["short_vol"]
            if tot + 1e-9 < prev:
                probs.append(f"shortfall fell from {prev:.1f} to {tot:.1f} m3 as demand rose to x{m}")
            prev = tot
        if prev <= 0:
            probs.append("x1.8 demand produced no shortfall")
        return probs

    def early_warning() -> list[str]:
        lv = live()
        fleet = lv["fleet"]
        node_id = next(n for n, v in fleet["nodes"].items() if v["kind"] == "gateway" and v["spares"] and v["pairs"])
        now = 12 * 60.0
        res = fl.check_node(fleet, node_id, now, [1.3, 1.3, 1.3], [0.05] * 3, fleet["scan_curve"])
        probs = []
        hot = [p for p in res["pairs"] if p["status"] != "green"]
        if not hot:
            return [f"{node_id}: +30% volume at noon raised no warning"]
        worst = max(hot, key=lambda p: p["pos_ratio"])
        if worst["lead_min"] < 180:
            probs.append(f"warning lead only {worst['lead_min']:.0f} min at noon")
        if not worst["mitigations"]:
            probs.append("a warning came without mitigations")
        elif not any(m["resolves"] for m in worst["mitigations"]):
            probs.append("no mitigation closes the projected gap")
        INFO["early-warning-lead"] = (
            f"{node_id}->{worst['dest']}: {worst['status']} with {worst['lead_min'] / 60:.1f} h lead at noon"
        )
        return probs

    def priority_rolls_last_product_first() -> list[str]:
        fleet = live()["fleet"]
        node = next(v for v in fleet["nodes"].values() if v["kind"] == "gateway" and v["pairs"])
        pair = node["pairs"][0]
        r = fl.check_pair(pair, node["kind"], 0.0, [3.0, 3.0, 3.0], [0.0] * 3, fleet["scan_curve"])
        s = r["short"]
        if sum(s) <= 0:
            return ["no overflow at x3 demand"]
        boarded = [d - x for d, x in zip(r["demand"], s, strict=True)]
        return [] if boarded[0] >= boarded[1] - 1 or s[0] <= s[1] else ["1DA is short while 2DA boards"]

    def weight_binds_for_heavy_pieces() -> list[str]:
        fleet = live()["fleet"]
        node = next(v for v in fleet["nodes"].values() if v["kind"] == "gateway" and v["pairs"])
        pair = max(node["pairs"], key=lambda p: sum(p["base"]))
        light = fl.check_pair(pair, node["kind"], 0.0, [1.0] * 3, [0.0] * 3, fleet["scan_curve"])
        heavy = fl.check_pair(pair, node["kind"], 0.0, [1.0] * 3, [0.0] * 3, fleet["scan_curve"], None, 12.0)
        probs = []
        if heavy["binding"] != "weight" or heavy["status"] == "green":
            probs.append(f"12 kg pieces bind on {heavy['binding']} ({heavy['status']})")
        if heavy["weight_ratio"] <= light["weight_ratio"]:
            probs.append("heavier pieces did not raise the payload ratio")
        return probs

    def scenario_story() -> list[str]:
        early = alerts_at(28)
        late = alerts_at(48)
        probs = []
        if not early:
            probs.append("the live surge raised no capacity warning at 14:00")
        if any(a["status"] == "red" for a in late):
            probs.append("red capacity alerts remain at end of day")
        return probs

    return [
        ("stream", "stream-conservation", conservation),
        ("stream", "stream-volume-ranges", ranges),
        ("stream", "nowcast-accuracy", nowcast_accuracy),
        ("stream", "band-coverage", band_coverage),
        ("stream", "alerts-false-vs-detect", false_alarms_and_detection),
        ("stream", "event-latency", latency),
        ("stream", "jsonl-roundtrip", jsonl_roundtrip),
        ("capacity", "plan-fits-forecast", plan_fits),
        ("capacity", "shortfall-monotone", shortfall_monotone),
        ("capacity", "early-warning-lead", early_warning),
        ("capacity", "priority-rolls-3da-first", priority_rolls_last_product_first),
        ("capacity", "weight-binding", weight_binds_for_heavy_pieces),
        ("capacity", "live-scenario-story", scenario_story),
    ]


__all__ = ["live_cases", "fl"]
