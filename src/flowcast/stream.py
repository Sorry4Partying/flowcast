"""Event-driven intraday volume: running totals, nowcast and re-forecast triggers.

The planning forecast says how many pieces a service level will ship *today*. This module watches
the day happen, one event at a time, and answers "are we on forecast?" long before the day ends.

Three event types per service level (all timestamps are integer **milliseconds** after local
midnight of the business day):

* ``label_created``: a shipper manifests labels (a batch of pieces from one origin airport's catchment),
* ``picked_up``: a pickup stop tenders pieces to the network (labels lead pickups by hours, and some
  labels are never tendered),
* ``origin_scan``: the first scan of those pieces at the origin facility (follows pickup by minutes
  to hours).

Pieces: one event carries a *batch* (a manifest upload, a pickup stop, an origin scan session) of
``pieces`` pieces, so a 6M-piece day is about 75k events rather than 18M. The processing path is
O(1) per event with plain Python numbers, so a laptop sustains hundreds of thousands of events per
second (``flowcast stream`` prints the measured rate). Nothing here needs a broker: the engine consumes any
``EventSource`` (see below), and a Kafka consumer or an HTTP webhook handler is a few lines of adapter.

Model, in four parts (all synthetic and seeded):

1. **Generator** (``generate_day``). Labels follow a per-product mixture of time-of-day curves
   (an overnight batch-upload bump plus morning, afternoon and evening waves, cut off at 20:00).
   Pickups lag labels (lognormal) inside a 09:00-20:30 pickup window; origin scans lag pickups.
   Each day draws its own bias, curve shift, lag stretch and tender rate, and may carry a demand
   surge, so the forecast is usually a little wrong and sometimes badly wrong.
2. **Nominal curves** (``nominal_curves``). The expected cumulative share of the day's label volume
   at each minute and stage: what "on forecast" looks like at 14:20.
3. **Nowcast** (``nowcast``). A ratio estimator with shrinkage. Observed-to-expected cumulative
   volume at this minute, blended with a small prior mass, scales the *remaining* expected volume
   of each stage; each stage's prior ratio is the stage upstream's ratio, so pickups and scans inherit
   what the labels already say. End-of-day (EOD) projection = observed + remaining x ratio.
   ``calibrate_bands`` replays seeded random days to turn the nowcast's error by hour into q80 / q95 bands.
4. **Monitor** (``Monitor``). Once a minute it compares the labels nowcast with the forecast.
   A deviation beyond the threshold that persists for ``confirm_min`` minutes fires a ``reforecast``
   trigger (and fires again only if the deviation drifts a further ``step`` away). A large
   deviation fires ``reoptimize`` with per-product demand multipliers that can be fed straight to
   the LP (``optimize_flows``) so the plan is re-solved on the nowcast volumes.

``flowcast stream`` replays a day through ``StreamProcessor`` and prints the running totals.
"""

from __future__ import annotations

import json
import queue
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from functools import cache
from typing import IO, Any, Protocol

import numpy as np

from .products import PRODUCT_CODES

STAGES: tuple[str, ...] = ("label_created", "picked_up", "origin_scan")
STAGE_NAMES: dict[str, str] = {
    "label_created": "Labels created",
    "picked_up": "Picked up",
    "origin_scan": "First origin scan",
}
DAY_MS = 86_400_000
MIN_MS = 60_000
N_PROD = len(PRODUCT_CODES)
N_STAGE = len(STAGES)
PROD_INDEX = {c: i for i, c in enumerate(PRODUCT_CODES)}
STAGE_INDEX = {s: i for i, s in enumerate(STAGES)}

# ----------------------------------------------------------------------------- events


@dataclass(frozen=True, slots=True)
class Event:
    """One stream event. ``ts_ms`` is milliseconds after local midnight of the business day."""

    ts_ms: int
    stage: str
    product: str
    pieces: int
    origin: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "ts_ms": self.ts_ms,
            "stage": self.stage,
            "product": self.product,
            "pieces": self.pieces,
            "origin": self.origin,
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> Event:
        stage, product = str(d["stage"]), str(d["product"])
        if stage not in STAGE_INDEX or product not in PROD_INDEX:
            raise ValueError(f"unknown stage/product in event: {d!r}")
        return cls(int(d["ts_ms"]), stage, product, int(d["pieces"]), str(d["origin"]))


class EventSource(Protocol):
    """Anything iterable that yields ``Event`` objects in (roughly) timestamp order.

    A Kafka consumer, a Kinesis shard reader or an HTTP webhook handler satisfies this by decoding
    each message with ``Event.from_dict(json.loads(payload))``; see DESIGN.md. Only the standard
    library is imported here.
    """

    def __iter__(self) -> Iterator[Event]: ...


class JsonLinesSource:
    """Newline-delimited JSON events from a file object (a file, a pipe or stdin)."""

    def __init__(self, fh: IO[str]) -> None:
        self.fh = fh

    def __iter__(self) -> Iterator[Event]:
        for line in self.fh:
            line = line.strip()
            if line:
                yield Event.from_dict(json.loads(line))


class QueueSource:
    """Events pushed from another thread (for example a webhook handler); ``None`` ends the stream."""

    def __init__(self, q: queue.Queue[Event | None], timeout: float | None = None) -> None:
        self.q = q
        self.timeout = timeout

    def __iter__(self) -> Iterator[Event]:
        while (ev := self.q.get(timeout=self.timeout)) is not None:
            yield ev


# ----------------------------------------------------------------------------- profiles


@dataclass(frozen=True)
class Profile:
    """Time-of-day behaviour of one service level (minutes after midnight unless noted)."""

    waves: tuple[tuple[float, float, float], ...]  # (weight, mean minute, sd minutes) of label creation
    pickup_lag_median: float  # minutes between label and pickup
    scan_lag_median: float  # minutes between pickup and first origin scan
    tender: float  # share of labelled pieces that are tendered the same day
    scan: float = 0.996  # share of tendered pieces whose first scan is recorded the same day


PROFILES: dict[str, Profile] = {
    "1DA": Profile(
        ((0.10, 150, 80), (0.36, 600, 110), (0.36, 870, 120), (0.18, 1050, 75)),
        pickup_lag_median=150,
        scan_lag_median=38,
        tender=0.975,
    ),
    "2DA": Profile(
        ((0.12, 180, 100), (0.30, 570, 120), (0.33, 810, 140), (0.25, 1020, 110)),
        pickup_lag_median=210,
        scan_lag_median=42,
        tender=0.962,
    ),
    "3DA": Profile(
        ((0.15, 180, 110), (0.30, 600, 130), (0.30, 840, 140), (0.25, 1050, 120)),
        pickup_lag_median=270,
        scan_lag_median=46,
        tender=0.950,
    ),
}
LABEL_CUTOFF_MIN = 20 * 60  # labels created after this roll into the next day's cohort
PICKUP_WINDOW = (9 * 60, 20.5 * 60)
MEAN_BATCH = 240.0  # mean pieces per event
LAST_MS = DAY_MS - 1


@dataclass(frozen=True)
class Surge:
    """An unforecast demand surge: ``pct`` of the day's forecast added as extra labels."""

    product: str
    start_min: float
    duration_min: float
    pct: float


@dataclass(frozen=True)
class DayConfig:
    """How today deviates from the forecast. ``bias`` is the fractional error of the day's volume."""

    bias: Mapping[str, float] = field(default_factory=dict)
    surge: Surge | None = None
    mean_batch: float = MEAN_BATCH
    shift_sd_min: float = 4.0  # day-level shift of the label curves
    noisy: bool = True


# The scenario the dashboard replays: 1DA runs soft, 2DA gets a late-morning order surge.
LIVE_SCENARIO = DayConfig(
    bias={"1DA": -0.034, "2DA": 0.004, "3DA": 0.006},
    surge=Surge("2DA", start_min=10.5 * 60, duration_min=210, pct=0.045),
)


def random_day(rng: np.random.Generator, bias_sd: float = 0.025, surge_prob: float = 0.35) -> DayConfig:
    """A random day for calibration and evals (same generator, different deviations)."""
    bias = {p: float(rng.normal(0.0, bias_sd)) for p in PRODUCT_CODES}
    surge = None
    if rng.random() < surge_prob:
        surge = Surge(
            PRODUCT_CODES[int(rng.integers(N_PROD))],
            float(rng.uniform(8 * 60, 15 * 60)),
            float(rng.uniform(90, 240)),
            float(rng.uniform(0.03, 0.10)),
        )
    return DayConfig(bias=bias, surge=surge)


# ----------------------------------------------------------------------------- generator


def _trunc_normal(rng: np.random.Generator, mu: float, sd: float, lo: float, hi: float, n: int) -> np.ndarray:
    x = rng.normal(mu, sd, n)
    bad = (x < lo) | (x > hi)
    while bad.any():
        x[bad] = rng.normal(mu, sd, int(bad.sum()))
        bad = (x < lo) | (x > hi)
    return x


@dataclass
class _Product:
    t_label: np.ndarray  # minutes
    p_label: np.ndarray  # pieces
    origin: np.ndarray  # index
    t_pick: np.ndarray
    p_pick: np.ndarray
    t_scan: np.ndarray
    p_scan: np.ndarray


def _gen_product(
    rng: np.random.Generator,
    prof: Profile,
    volume: float,
    cfg: DayConfig,
    origin_w: np.ndarray,
    surge: Surge | None,
) -> _Product:
    noisy = cfg.noisy
    shift = rng.normal(0.0, cfg.shift_sd_min) if noisy else 0.0
    lag_stretch = float(np.exp(rng.normal(0.0, 0.08))) if noisy else 1.0
    tender = float(np.clip(prof.tender + (rng.normal(0.0, 0.004) if noisy else 0.0), 0.5, 1.0))

    waves = [(w * (float(np.exp(rng.normal(0.0, 0.04))) if noisy else 1.0), m, s) for w, m, s in prof.waves]
    total_w = sum(w for w, _, _ in waves)
    base_volume = volume - (volume * surge.pct if surge else 0.0)
    comps: list[tuple[float, float, float, float]] = [(base_volume * w / total_w, m, s, 0.0) for w, m, s in waves]
    if surge:
        comps.append((volume * surge.pct, surge.start_min + surge.duration_min / 2, surge.duration_min / 4, 0.0))

    t_parts, p_parts = [], []
    for vol, mu, sd, _ in comps:
        n = max(1, round(vol / cfg.mean_batch))
        raw = rng.lognormal(np.log(cfg.mean_batch) - 0.405, 0.9, n)  # sigma 0.9 -> mean = cfg.mean_batch
        pieces = np.maximum(1.0, np.round(raw * vol / raw.sum())) if noisy else raw * vol / raw.sum()
        t_parts.append(_trunc_normal(rng, mu + shift, sd, 0.0, LABEL_CUTOFF_MIN, n))
        p_parts.append(pieces)
    t_l = np.concatenate(t_parts)
    p_l = np.concatenate(p_parts)
    n = len(t_l)
    origin = rng.choice(len(origin_w), size=n, p=origin_w)

    lag = prof.pickup_lag_median * lag_stretch * np.exp(rng.normal(0.0, 0.45, n))
    t_p = t_l + lag
    lo_w, hi_w = PICKUP_WINDOW
    early = t_p < lo_w
    t_p[early] = lo_w + rng.uniform(0.0, 120.0, int(early.sum()))
    late = t_p > hi_w
    t_p[late] = hi_w - np.abs(rng.normal(0.0, 35.0, int(late.sum())))
    t_p = np.maximum(t_p, t_l + 5.0)

    t_s = np.minimum(t_p + np.maximum(3.0, prof.scan_lag_median * np.exp(rng.normal(0.0, 0.5, n))), 1439.9)
    if noisy:
        p_p = rng.binomial(p_l.astype(np.int64), tender).astype(float)
        p_s = rng.binomial(p_p.astype(np.int64), prof.scan).astype(float)
    else:
        p_p = p_l * tender
        p_s = p_p * prof.scan
    return _Product(t_l, p_l, origin, t_p, p_p, t_s, p_s)


@dataclass
class DayStream:
    """A generated day: parallel arrays sorted by timestamp. Pieces are batch sizes."""

    ts_ms: np.ndarray  # int64
    stage: np.ndarray  # int8 index into STAGES
    prod: np.ndarray  # int8 index into PRODUCT_CODES
    pieces: np.ndarray  # int64
    origin: np.ndarray  # int16 index into ``origins``
    origins: tuple[str, ...]
    config: DayConfig
    forecast: dict[str, float]

    def __len__(self) -> int:
        return int(self.ts_ms.size)

    def events(self) -> Iterator[Event]:
        stages, prods, origins = STAGES, PRODUCT_CODES, self.origins
        for t, s, p, n, o in zip(
            self.ts_ms.tolist(),
            self.stage.tolist(),
            self.prod.tolist(),
            self.pieces.tolist(),
            self.origin.tolist(),
            strict=True,
        ):
            yield Event(t, stages[s], prods[p], n, origins[o])

    def cumulative_by_origin(self, minutes: np.ndarray) -> np.ndarray:
        """Cumulative pieces per origin at each minute mark, shape (len(minutes), origins, products, stages)."""
        marks = np.asarray(minutes, dtype=float) * MIN_MS
        n_o = len(self.origins)
        key = self.origin.astype(np.int64) * (N_PROD * N_STAGE) + self.prod.astype(np.int64) * N_STAGE + self.stage
        cuts = np.concatenate([[0], np.searchsorted(self.ts_ms, marks, side="right")])
        out = np.zeros((len(marks), n_o * N_PROD * N_STAGE))
        run = np.zeros(n_o * N_PROD * N_STAGE)
        for i in range(len(marks)):
            lo, hi = cuts[i], cuts[i + 1]
            if hi > lo:
                run = run + np.bincount(key[lo:hi], weights=self.pieces[lo:hi], minlength=run.size)
            out[i] = run
        return out.reshape(len(marks), n_o, N_PROD, N_STAGE)

    def totals(self) -> np.ndarray:
        """End-of-day pieces, shape (products, stages)."""
        out = np.zeros((N_PROD, N_STAGE))
        np.add.at(out, (self.prod, self.stage), self.pieces)
        return out

    def cumulative(self, minutes: np.ndarray) -> np.ndarray:
        """Cumulative pieces at each minute mark, shape (len(minutes), products, stages)."""
        marks = np.asarray(minutes, dtype=float) * MIN_MS
        out = np.zeros((len(marks), N_PROD, N_STAGE))
        for p in range(N_PROD):
            for s in range(N_STAGE):
                sel = (self.prod == p) & (self.stage == s)
                ts = self.ts_ms[sel]
                csum = np.concatenate([[0.0], np.cumsum(self.pieces[sel])])
                out[:, p, s] = csum[np.searchsorted(ts, marks, side="right")]
        return out


def generate_day(
    forecast: Mapping[str, float],
    origin_weights: Mapping[str, np.ndarray],
    origins: tuple[str, ...],
    seed: int = 1,
    cfg: DayConfig | None = None,
) -> DayStream:
    """Generate one business day of events. ``forecast`` is the day's forecast label volume by product."""
    cfg = cfg or DayConfig()
    rng = np.random.default_rng(seed)
    ts, st, pr, pc, og = [], [], [], [], []
    for p, code in enumerate(PRODUCT_CODES):
        bias = cfg.bias.get(code, 0.0)
        volume = forecast[code] * (1.0 + bias) + (
            forecast[code] * cfg.surge.pct if cfg.surge and cfg.surge.product == code else 0.0
        )
        surge = cfg.surge if cfg.surge and cfg.surge.product == code else None
        g = _gen_product(rng, PROFILES[code], volume, cfg, np.asarray(origin_weights[code], dtype=float), surge)
        for s, (t, n) in enumerate(((g.t_label, g.p_label), (g.t_pick, g.p_pick), (g.t_scan, g.p_scan))):
            keep = n > 0
            ms = np.minimum((t[keep] * MIN_MS).astype(np.int64), LAST_MS)
            ts.append(ms)
            st.append(np.full(ms.size, s, dtype=np.int8))
            pr.append(np.full(ms.size, p, dtype=np.int8))
            pc.append(np.round(n[keep]).astype(np.int64))
            og.append(g.origin[keep].astype(np.int16))
    ts_a, st_a = np.concatenate(ts), np.concatenate(st)
    order = np.lexsort((st_a, ts_a))
    return DayStream(
        ts_a[order],
        st_a[order],
        np.concatenate(pr)[order],
        np.concatenate(pc)[order],
        np.concatenate(og)[order],
        origins,
        cfg,
        dict(forecast),
    )


# ----------------------------------------------------------------------------- nominal curves and nowcast

_REF_VOLUME = 2.0e7


@cache
def nominal_curves() -> np.ndarray:
    """Expected cumulative pieces per minute as a share of the day's label volume, shape (P, S, 1441)."""
    grid = np.arange(0, 1441, dtype=float) * MIN_MS
    out = np.zeros((N_PROD, N_STAGE, 1441))
    cfg = DayConfig(noisy=False, mean_batch=200.0)
    for p, code in enumerate(PRODUCT_CODES):
        rng = np.random.default_rng(1000 + p)
        g = _gen_product(rng, PROFILES[code], _REF_VOLUME, cfg, np.ones(1), None)
        for s, (t, n) in enumerate(((g.t_label, g.p_label), (g.t_pick, g.p_pick), (g.t_scan, g.p_scan))):
            order = np.argsort(t)
            csum = np.concatenate([[0.0], np.cumsum(n[order])])
            out[p, s] = csum[np.searchsorted(t[order] * MIN_MS, grid, side="right")] / _REF_VOLUME
    return out


KAPPA = 0.15  # prior mass of the nowcast, as a share of the stage's day volume
DOWNSTREAM_KAPPA = 3.0  # pickups and scans lean on the label-stage ratio
COMPLETION_POWER = 8


def _curve_at(curves: np.ndarray, minute: np.ndarray | float) -> np.ndarray:
    """Interpolate curves (P, S, 1441) at ``minute`` (scalar -> (P, S); array (T,) -> (T, P, S))."""
    m = np.clip(np.asarray(minute, dtype=float), 0.0, 1440.0)
    i = np.minimum(np.floor(m).astype(int), 1439)
    f = m - i
    lo, hi = curves[..., i], curves[..., i + 1]
    out = lo * (1 - f) + hi * f
    return np.moveaxis(out, -1, 0) if np.ndim(m) else np.asarray(out)


def nowcast(
    observed: np.ndarray,
    forecast: np.ndarray,
    minute: np.ndarray | float,
    curves: np.ndarray | None = None,
    kappa: float = KAPPA,
) -> tuple[np.ndarray, np.ndarray]:
    """End-of-day projection of every stage, and the observed-to-expected ratio behind it.

    ``observed`` is cumulative pieces, shape (..., P, S); ``forecast`` the day's forecast label volume
    per product, shape (P,); ``minute`` the clock (scalar or one per leading index).
    Returns ``(eod, ratio)`` with the same shape as ``observed``.
    """
    curves = nominal_curves() if curves is None else curves
    c = _curve_at(curves, minute)  # (..., P, S) share of label volume expected by now
    c_end = curves[:, :, -1]  # (P, S)
    f = np.asarray(forecast, dtype=float)[:, None]
    expected = f * c
    end = f * c_end
    ratio = np.ones_like(observed, dtype=float)
    prev = np.ones(observed.shape[:-1])
    for s in range(N_STAGE):
        prior = (kappa if s == 0 else DOWNSTREAM_KAPPA) * end[:, s]
        num, den = observed[..., s] + prior * prev, expected[..., s] + prior
        r = np.divide(num, den, out=np.ones_like(num, dtype=float), where=den > 0)
        ratio[..., s] = r
        prev = r
    eod = observed + (end - expected) * ratio
    # Pickups and scans run ahead of or behind their curve by timing alone, which is not a volume signal. Until a
    # downstream stage is nearly complete, its end-of-day is the label-stage level times its own conversion; as it
    # completes, the timing-corrected observed-plus-remaining estimate takes over.
    for s in range(1, N_STAGE):
        done = np.divide(expected[..., s], end[:, s], out=np.ones_like(expected[..., s]), where=end[:, s] > 0)
        q = np.clip(done, 0.0, 1.0) ** COMPLETION_POWER
        eod[..., s] = end[:, s] * ratio[..., 0] * (1 - q) + eod[..., s] * q
    return eod, ratio


@dataclass
class Bands:
    """Relative nowcast error quantiles by hour: arrays of shape (P, S, 25)."""

    q80: np.ndarray
    q95: np.ndarray
    noise95: (
        np.ndarray
    )  # (P, 25): q95 of |nowcast / forecast - 1| on days that match the forecast (the false-alarm floor)

    @staticmethod
    def _lerp(a: np.ndarray, minute: float) -> np.ndarray:
        h = float(np.clip(minute / 60.0, 0.0, 24.0))
        i = min(int(h), 23)
        f = h - i
        return np.asarray(a[..., i] * (1 - f) + a[..., i + 1] * f)

    def at(self, minute: float) -> tuple[np.ndarray, np.ndarray]:
        return self._lerp(self.q80, minute), self._lerp(self.q95, minute)

    def noise_at(self, minute: float) -> np.ndarray:
        return self._lerp(self.noise95, minute)


@cache
def _calibrate(
    forecast_key: tuple[tuple[str, float], ...], origin_key: tuple[str, ...], n_days: int, seed: int
) -> Bands:
    forecast = dict(forecast_key)
    uni = {c: np.ones(len(origin_key)) / len(origin_key) for c in PRODUCT_CODES}
    f = np.array([forecast[c] for c in PRODUCT_CODES])
    hours = np.arange(25) * 60.0
    rng = np.random.default_rng(seed)
    rel = np.zeros((n_days, 25, N_PROD, N_STAGE))
    for d in range(n_days):
        cfg = random_day(rng)
        day = generate_day(forecast, uni, origin_key, seed=seed * 7919 + d, cfg=cfg)
        obs = day.cumulative(hours)
        eod, _ = nowcast(obs, f, hours)
        truth = day.totals()
        rel[d] = np.abs(eod / truth - 1.0)
    q80 = np.moveaxis(np.quantile(rel, 0.80, axis=0), 0, -1)
    q95 = np.moveaxis(np.quantile(rel, 0.95, axis=0), 0, -1)
    clean = np.zeros((n_days, 25, N_PROD))
    for d in range(n_days):  # days that match the forecast: only curve shape, lags and tender noise
        day = generate_day(
            forecast, uni, origin_key, seed=seed * 104729 + d, cfg=random_day(rng, bias_sd=0.0, surge_prob=0.0)
        )
        eod, _ = nowcast(day.cumulative(hours), f, hours)
        clean[d] = np.abs(eod[:, :, 0] / f - 1.0)
    noise95 = np.moveaxis(np.quantile(clean, 0.95, axis=0), 0, -1)
    return Bands(q80, q95, noise95)


def calibrate_bands(
    forecast: Mapping[str, float], origins: tuple[str, ...] = ("X",), n_days: int = 60, seed: int = 900
) -> Bands:
    """Replay ``n_days`` seeded random days and take the q80 / q95 of the nowcast's |relative error| per hour."""
    return _calibrate(tuple((c, round(float(forecast[c]))) for c in PRODUCT_CODES), tuple(origins[:1]), n_days, seed)


# ----------------------------------------------------------------------------- monitor


@dataclass(frozen=True)
class MonitorConfig:
    reforecast_pct: float = 0.04  # |nowcast / forecast - 1| that fires a re-forecast
    step_pct: float = 0.025  # a further drift of this size fires again
    reopt_product_pct: float = 0.06  # any product this far off fires a re-optimization
    reopt_total_pct: float = 0.035  # ... or the all-product total this far off
    confirm_min: float = 20.0  # the breach must persist this long
    cooldown_min: float = 90.0  # minimum gap between re-optimizations
    min_label_share: float = 0.20  # ignore the first hours, when almost no labels are in
    noise_mult: float = 1.6  # threshold floor = noise_mult x the clean-day q95 of the nowcast at that minute


@dataclass(frozen=True)
class Trigger:
    ts_ms: int
    kind: str  # "reforecast" | "reoptimize"
    product: str  # product code, or "ALL"
    deviation: float  # nowcast / forecast - 1 for that product (or the total)
    forecast_eod: float
    nowcast_eod: float
    band: float  # q80 relative error of the nowcast at that minute
    multipliers: dict[str, float]  # per-product demand multipliers implied by the nowcast
    total_deviation: float = 0.0  # all-product labels nowcast / forecast - 1

    def message(self) -> str:
        h, m = divmod(self.ts_ms // MIN_MS, 60)
        if self.kind == "reforecast":
            return (
                f"{h:02d}:{m:02d} re-forecast {self.product}: nowcast {self.nowcast_eod / 1e6:.2f}M vs forecast "
                f"{self.forecast_eod / 1e6:.2f}M ({self.deviation:+.1%})"
            )
        return (
            f"{h:02d}:{m:02d} re-optimize on nowcast volumes: {self.product} {self.deviation:+.1%}, "
            f"all products {self.total_deviation:+.1%} "
            f"({self.nowcast_eod / 1e6:.2f}M vs {self.forecast_eod / 1e6:.2f}M)"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "ts_ms": self.ts_ms,
            "kind": self.kind,
            "product": self.product,
            "deviation": round(self.deviation, 5),
            "forecast_eod": round(self.forecast_eod),
            "nowcast_eod": round(self.nowcast_eod),
            "band": round(self.band, 5),
            "multipliers": {k: round(v, 4) for k, v in self.multipliers.items()},
            "total_deviation": round(self.total_deviation, 5),
            "text": self.message(),
        }


class Monitor:
    """Compares the labels nowcast with the forecast once a minute and emits triggers."""

    def __init__(
        self,
        forecast: Mapping[str, float],
        curves: np.ndarray | None = None,
        bands: Bands | None = None,
        cfg: MonitorConfig | None = None,
    ) -> None:
        self.f = np.array([forecast[c] for c in PRODUCT_CODES], dtype=float)
        self.curves = nominal_curves() if curves is None else curves
        self.bands = bands
        self.cfg = cfg or MonitorConfig()
        self._since: list[int | None] = [None] * N_PROD
        self._last_dev: list[float | None] = [None] * N_PROD
        self._reopt_since: int | None = None
        self._last_reopt: int | None = None
        self._reopt_mult: np.ndarray | None = None
        self.last_eod = self.f[:, None] * self.curves[:, :, -1]
        self.last_dev = np.zeros(N_PROD)
        self.triggers: list[Trigger] = []

    def check(self, now_ms: int, totals: np.ndarray) -> list[Trigger]:
        """Evaluate the nowcast at ``now_ms`` for cumulative ``totals`` (P, S); return new triggers."""
        cfg = self.cfg
        minute = now_ms / MIN_MS
        eod, _ = nowcast(totals, self.f, minute, self.curves)
        self.last_eod = eod
        dev = eod[:, 0] / self.f - 1.0
        self.last_dev = dev
        band = self.bands.at(minute)[0][:, 0] if self.bands else np.zeros(N_PROD)
        floor = cfg.noise_mult * self.bands.noise_at(minute) if self.bands else np.zeros(N_PROD)
        share = _curve_at(self.curves, minute)[:, 0]
        mult = {c: float(eod[i, 0] / self.f[i]) for i, c in enumerate(PRODUCT_CODES)}
        total_dev = float(eod[:, 0].sum() / float(self.f.sum()) - 1.0)
        fired: list[Trigger] = []
        confirm = cfg.confirm_min * MIN_MS
        for i, code in enumerate(PRODUCT_CODES):
            d = float(dev[i])
            if share[i] < cfg.min_label_share:
                continue
            thr = max(cfg.reforecast_pct, float(floor[i]))
            if abs(d) >= thr:
                if self._since[i] is None:
                    self._since[i] = now_ms
                last = self._last_dev[i]
                if now_ms - (self._since[i] or now_ms) >= confirm and (last is None or abs(d - last) >= cfg.step_pct):
                    fired.append(
                        Trigger(
                            now_ms,
                            "reforecast",
                            code,
                            d,
                            float(self.f[i]),
                            float(eod[i, 0]),
                            float(band[i]),
                            mult,
                            total_dev,
                        )
                    )
                    self._last_dev[i] = d
            elif abs(d) < thr / 2:
                self._since[i] = None
                self._last_dev[i] = None
        ok = share >= cfg.min_label_share
        lim = np.maximum(cfg.reopt_product_pct, floor)
        big_p = ok & (np.abs(dev) >= lim)
        big = bool(big_p.any()) or (bool(ok.all()) and abs(total_dev) >= max(cfg.reopt_total_pct, float(floor.mean())))
        if big:
            if self._reopt_since is None:
                self._reopt_since = now_ms
            driver = int(np.argmax(np.abs(dev) * ok))
            moved = (
                self._reopt_mult is None or float(np.max(np.abs(eod[:, 0] / self.f - self._reopt_mult))) >= cfg.step_pct
            )
            ready = self._last_reopt is None or now_ms - self._last_reopt >= cfg.cooldown_min * MIN_MS
            if ready and moved and now_ms - self._reopt_since >= confirm:
                fired.append(
                    Trigger(
                        now_ms,
                        "reoptimize",
                        PRODUCT_CODES[driver],
                        float(dev[driver]),
                        float(self.f.sum()),
                        float(eod[:, 0].sum()),
                        float(band.mean()),
                        mult,
                        total_dev,
                    )
                )
                self._last_reopt = now_ms
                self._reopt_mult = eod[:, 0] / self.f
        else:
            self._reopt_since = None
            self._reopt_mult = None
        self.triggers.extend(fired)
        return fired


# ----------------------------------------------------------------------------- processor


@dataclass
class Snapshot:
    ts_ms: int
    totals: np.ndarray  # (P, S) cumulative pieces
    eod: np.ndarray  # (P, S) nowcast end-of-day
    band: np.ndarray  # (P, S) q80 relative error (zeros without calibration)
    tender_rate: np.ndarray  # (P,) pickups / labels created one pickup-lag earlier
    scan_rate: np.ndarray  # (P,) scans / pickups one scan-lag earlier


class StreamProcessor:
    """Event-at-a-time engine: O(1) per event, the monitor runs when the minute changes."""

    def __init__(
        self,
        forecast: Mapping[str, float],
        bands: Bands | None = None,
        cfg: MonitorConfig | None = None,
        on_trigger: Callable[[Trigger], None] | None = None,
    ) -> None:
        self.monitor = Monitor(forecast, bands=bands, cfg=cfg)
        self.on_trigger = on_trigger
        self.totals = [[0.0] * N_STAGE for _ in range(N_PROD)]
        self.by_origin: dict[str, list[float]] = {}
        self.now_ms = 0
        self.events = 0
        self._minute = -1
        self._hist: list[list[list[float]]] = []  # totals at the end of each minute (for lagged rates)

    def process(self, ev: Event) -> None:
        """Apply one event. Late events are counted; the clock only moves forward."""
        self.totals[PROD_INDEX[ev.product]][STAGE_INDEX[ev.stage]] += ev.pieces
        row = self.by_origin.get(ev.origin)
        if row is None:
            row = self.by_origin[ev.origin] = [0.0] * N_STAGE
        row[STAGE_INDEX[ev.stage]] += ev.pieces
        self.events += 1
        if ev.ts_ms > self.now_ms:
            self.now_ms = ev.ts_ms
            minute = ev.ts_ms // MIN_MS
            if minute != self._minute:
                self._advance(minute)

    def _advance(self, minute: int) -> None:
        while self._minute < minute - 1:  # carry the last totals through silent minutes
            self._minute += 1
            self._hist.append([r[:] for r in self.totals])
        # totals now include the first event of ``minute``; the monitor wants the state at the boundary
        self._minute = minute
        self._hist.append([r[:] for r in self.totals])
        for tr in self.monitor.check(minute * MIN_MS, np.asarray(self.totals)):
            if self.on_trigger:
                self.on_trigger(tr)

    def _lagged(self, p: int, s_num: int, s_den: int, lag_min: float, minute: int) -> float:
        i = int(minute - lag_min)
        if i < 0 or not self._hist:
            return 0.0
        den = self._hist[min(i, len(self._hist) - 1)][p][s_den]
        return self.totals[p][s_num] / den if den > 0 else 0.0

    def snapshot(self, now_ms: int | None = None) -> Snapshot:
        now = self.now_ms if now_ms is None else now_ms
        totals = np.asarray(self.totals)
        minute = now / MIN_MS
        eod, _ = nowcast(totals, self.monitor.f, minute, self.monitor.curves)
        band = self.monitor.bands.at(minute)[0] if self.monitor.bands else np.zeros((N_PROD, N_STAGE))
        m = int(minute)
        tender = np.array(
            [self._lagged(p, 1, 0, PROFILES[c].pickup_lag_median, m) for p, c in enumerate(PRODUCT_CODES)]
        )
        scan = np.array([self._lagged(p, 2, 1, PROFILES[c].scan_lag_median, m) for p, c in enumerate(PRODUCT_CODES)])
        return Snapshot(now, totals.copy(), eod, band, tender, scan)


@dataclass
class StreamResult:
    snapshots: list[Snapshot]
    triggers: list[Trigger]
    events: int
    seconds: float

    @property
    def events_per_second(self) -> float:
        return self.events / self.seconds if self.seconds > 0 else float("inf")


def run_stream(
    source: Iterable[Event],
    processor: StreamProcessor,
    sample_every_ms: int = 3 * MIN_MS,
    end_ms: int = DAY_MS,
    on_sample: Callable[[Snapshot], None] | None = None,
) -> StreamResult:
    """Drive ``processor`` from ``source``, taking a snapshot at every ``sample_every_ms`` of event time."""
    snaps: list[Snapshot] = []
    nxt = 0
    t0 = time.perf_counter()

    def sample(ts: int) -> None:
        snap = processor.snapshot(ts)
        snaps.append(snap)
        if on_sample:
            on_sample(snap)

    for ev in source:
        while ev.ts_ms >= nxt and nxt <= end_ms:
            sample(nxt)
            nxt += sample_every_ms
        processor.process(ev)
    while nxt <= end_ms:
        sample(nxt)
        nxt += sample_every_ms
    return StreamResult(snaps, list(processor.monitor.triggers), processor.events, time.perf_counter() - t0)


def day_checkpoints(
    day: DayStream, forecast: Mapping[str, float], bands: Bands | None = None, cfg: MonitorConfig | None = None
) -> list[Trigger]:
    """Run the monitor over a generated day from per-minute cumulative totals (no event loop; used by evals)."""
    mon = Monitor(forecast, bands=bands, cfg=cfg)
    minutes = np.arange(0, 1441)
    cum = day.cumulative(minutes)
    for m in minutes:
        mon.check(int(m) * MIN_MS, cum[m])
    return mon.triggers
