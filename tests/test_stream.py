import io
import json
import queue
import threading

import numpy as np
import pytest

from flowcast import stream as st
from flowcast.products import PRODUCT_CODES

F = {"1DA": 1.86e6, "2DA": 2.82e6, "3DA": 1.17e6}
FA = np.array([F[c] for c in PRODUCT_CODES])
W = {c: np.array([0.6, 0.4]) for c in PRODUCT_CODES}


@pytest.fixture(scope="module")
def day():
    return st.generate_day(F, W, ("A", "B"), seed=5, cfg=st.DayConfig())


def test_generation_is_deterministic_and_millisecond_stamped(day):
    again = st.generate_day(F, W, ("A", "B"), seed=5, cfg=st.DayConfig())
    assert np.array_equal(day.ts_ms, again.ts_ms) and np.array_equal(day.pieces, again.pieces)
    assert day.ts_ms.dtype.kind == "i" and day.ts_ms.min() >= 0 and day.ts_ms.max() < st.DAY_MS
    assert np.all(np.diff(day.ts_ms) >= 0)
    other = st.generate_day(F, W, ("A", "B"), seed=6, cfg=st.DayConfig())
    assert not np.array_equal(day.ts_ms[:100], other.ts_ms[:100])


def test_stages_are_causal_and_some_labels_are_never_tendered(day):
    cum = day.cumulative(np.arange(0, 1441, 10.0))
    assert np.all(cum[..., 1] <= cum[..., 0] + 1e-6) and np.all(cum[..., 2] <= cum[..., 1] + 1e-6)
    tot = day.totals()
    tender = tot[:, 1] / tot[:, 0]
    assert np.all((tender > 0.93) & (tender < 0.99))  # a few percent are never tendered
    # labels lead pickups by hours, scans follow pickups by under an hour (medians, from the curves)
    c = st.nominal_curves()
    for p in range(3):
        half = [int(np.searchsorted(c[p, s] / c[p, s, -1], 0.5)) for s in range(3)]
        assert 60 <= half[1] - half[0] <= 400 and 10 <= half[2] - half[1] <= 90


def test_origin_totals_sum_to_national(day):
    by_o = day.cumulative_by_origin(np.array([1440.0]))[0]
    assert by_o.shape == (2, 3, 3)
    assert np.allclose(by_o.sum(axis=0), day.totals())
    assert by_o[0].sum() > by_o[1].sum()  # 60/40 weights


def test_processor_replays_events_to_the_same_totals(day):
    proc = st.StreamProcessor(F)
    for ev in day.events():
        proc.process(ev)
    assert np.allclose(np.asarray(proc.totals), day.totals())
    assert proc.events == len(day) and set(proc.by_origin) == {"A", "B"}


def test_nowcast_boundaries():
    c = st.nominal_curves()
    zero = np.zeros((3, 3))
    eod, r = st.nowcast(zero, FA, 0.0, c)
    assert np.allclose(eod, FA[:, None] * c[:, :, -1])  # nothing seen: the forecast
    full = FA[:, None] * c[:, :, -1]
    eod, r = st.nowcast(full, FA, 1440.0, c)
    assert np.allclose(eod, full, rtol=1e-6)  # day over: the observed total
    on_track = FA[:, None] * st._curve_at(c, 840.0)
    eod, r = st.nowcast(on_track, FA, 840.0, c)
    assert np.allclose(r, 1.0, atol=1e-6) and np.allclose(eod, full, rtol=1e-6)
    hot, _ = st.nowcast(on_track * 1.1, FA, 840.0, c)
    assert np.all(hot[:, 0] > full[:, 0] * 1.05)


def test_nowcast_beats_the_static_forecast_by_noon():
    rng = np.random.default_rng(99)
    c = st.nominal_curves()
    now, base = [], []
    for d in range(10):
        day = st.generate_day(F, {k: np.ones(1) for k in PRODUCT_CODES}, ("A",), seed=40 + d, cfg=st.random_day(rng))
        tot = day.totals()
        cum = day.cumulative(np.array([960.0]))[0]
        now.append(np.abs(st.nowcast(cum, FA, 960.0, c)[0][:, 0] / tot[:, 0] - 1).mean())
        base.append(np.abs(FA / tot[:, 0] - 1).mean())
    assert np.mean(now) < np.mean(base) and np.mean(now) < 0.02


def test_monitor_stays_quiet_on_forecast_and_fires_on_a_surge():
    bands = st.calibrate_bands(F)
    w = {k: np.ones(1) for k in PRODUCT_CODES}
    quiet = st.generate_day(F, w, ("A",), seed=1, cfg=st.DayConfig(noisy=False))
    assert st.day_checkpoints(quiet, F, bands) == []
    surge = st.generate_day(F, w, ("A",), seed=1, cfg=st.DayConfig(surge=st.Surge("2DA", 600, 240, 0.10)))
    trig = st.day_checkpoints(surge, F, bands)
    kinds = {(t.kind, t.product) for t in trig}
    assert ("reforecast", "2DA") in kinds and ("reoptimize", "2DA") in kinds
    first = next(t for t in trig if t.kind == "reforecast")
    assert first.deviation > 0.04 and first.ts_ms / st.MIN_MS > 600  # after the surge starts
    assert "re-forecast 2DA" in first.message() and first.to_dict()["product"] == "2DA"


def test_live_scenario_story():
    day = st.generate_day(F, W, ("A", "B"), seed=1, cfg=st.LIVE_SCENARIO)
    fired = []
    proc = st.StreamProcessor(F, bands=st.calibrate_bands(F), on_trigger=fired.append)
    res = st.run_stream(day.events(), proc)
    assert len(res.snapshots) == 481 and res.snapshots[0].ts_ms == 0
    assert any(t.product == "2DA" and t.kind == "reforecast" for t in fired)
    assert 2.0e6 <= proc.totals[1][0] <= 3.0e6  # 2DA stays in its range
    assert res.events_per_second > 20_000


def test_jsonl_and_queue_sources_round_trip(day):
    evs = [e for _, e in zip(range(2000), day.events(), strict=False)]
    buf = io.StringIO("\n".join(json.dumps(e.to_dict()) for e in evs) + "\n")
    assert list(st.JsonLinesSource(buf)) == evs
    q: queue.Queue[st.Event | None] = queue.Queue()

    def producer():
        for e in evs:
            q.put(e)
        q.put(None)

    threading.Thread(target=producer).start()
    assert list(st.QueueSource(q, timeout=5)) == evs
    with pytest.raises(ValueError):
        st.Event.from_dict({"ts_ms": 1, "stage": "bogus", "product": "1DA", "pieces": 1, "origin": "A"})
