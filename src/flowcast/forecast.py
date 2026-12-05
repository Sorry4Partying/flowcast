"""Baseline lane forecaster.

Holt-Winters exponential smoothing (additive trend, weekly seasonality) per lane,
with a seasonal-naive fallback when a series is too short or the fit fails. A
rolling-origin backtest reports WAPE for both so you can see whether the model
actually beats the naive benchmark on your data.
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass

import numpy as np
import pandas as pd
from statsmodels.tsa.holtwinters import ExponentialSmoothing

from .demand import lane_series
from .network import Lane

SEASON = 7


def seasonal_naive(history: np.ndarray, horizon: int, season: int = SEASON) -> np.ndarray:
    last = history[-season:]
    reps = int(np.ceil(horizon / season))
    return np.tile(last, reps)[:horizon]


def holt_winters(history: np.ndarray, horizon: int, season: int = SEASON) -> np.ndarray:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        model = ExponentialSmoothing(
            history,
            trend="add",
            damped_trend=True,
            seasonal="add",
            seasonal_periods=season,
            initialization_method="estimated",
        ).fit(optimized=True)
        fc = model.forecast(horizon)
    return np.maximum(0.0, np.asarray(fc, dtype=float))


def forecast_series(history: np.ndarray, horizon: int) -> tuple[np.ndarray, str]:
    if len(history) < 3 * SEASON:
        return seasonal_naive(history, horizon), "seasonal_naive"
    try:
        fc = holt_winters(history, horizon)
        if not np.all(np.isfinite(fc)):
            raise ValueError("non-finite forecast")
        return fc, "holt_winters"
    except Exception:  # noqa: BLE001 - any fit failure falls back to the benchmark
        return seasonal_naive(history, horizon), "seasonal_naive"


def wape(actual: np.ndarray, pred: np.ndarray) -> float:
    denom = float(np.abs(actual).sum())
    return float(np.abs(actual - pred).sum() / denom) if denom else 0.0


def backtest(history: np.ndarray, horizon: int = 7, folds: int = 3) -> dict[str, float]:
    """Rolling-origin backtest: compare Holt-Winters against seasonal naive."""
    hw_err, naive_err = [], []
    for k in range(folds, 0, -1):
        cut = len(history) - k * horizon
        if cut < 3 * SEASON:
            continue
        train, test = history[:cut], history[cut : cut + horizon]
        hw, _ = forecast_series(train, len(test))
        hw_err.append(wape(test, hw))
        naive_err.append(wape(test, seasonal_naive(train, len(test))))
    if not hw_err:
        return {"holt_winters": float("nan"), "seasonal_naive": float("nan")}
    return {"holt_winters": float(np.mean(hw_err)), "seasonal_naive": float(np.mean(naive_err))}


@dataclass
class NetworkForecast:
    horizon: int
    dates: pd.DatetimeIndex
    by_lane: dict[Lane, np.ndarray]
    methods: dict[Lane, str]
    backtest_wape: dict[str, float]

    def to_frame(self) -> pd.DataFrame:
        rows = []
        for (o, d), fc in self.by_lane.items():
            for date, v in zip(self.dates, fc, strict=True):
                rows.append({"date": date, "origin": o, "dest": d, "forecast": float(v)})
        return pd.DataFrame(rows)

    def daily_totals(self) -> pd.Series:
        total = np.sum(np.vstack(list(self.by_lane.values())), axis=0)
        return pd.Series(total, index=self.dates, name="forecast")

    def peak_day_index(self) -> int:
        return int(np.argmax(self.daily_totals().to_numpy()))

    def lane_volumes(self, day_index: int) -> dict[Lane, float]:
        return {lane: float(fc[day_index]) for lane, fc in self.by_lane.items()}


def forecast_network(
    demand: pd.DataFrame, lanes: list[Lane], horizon: int = 7, backtest_folds: int = 3
) -> NetworkForecast:
    by_lane: dict[Lane, np.ndarray] = {}
    methods: dict[Lane, str] = {}
    hw_scores, naive_scores, weights = [], [], []
    last_date: pd.Timestamp | None = None
    for o, d in lanes:
        s = lane_series(demand, o, d)
        hist = s.to_numpy(dtype=float)
        last_date = s.index[-1]
        fc, method = forecast_series(hist, horizon)
        by_lane[(o, d)] = fc
        methods[(o, d)] = method
        if backtest_folds:
            bt = backtest(hist, horizon, backtest_folds)
            if np.isfinite(bt["holt_winters"]):
                hw_scores.append(bt["holt_winters"])
                naive_scores.append(bt["seasonal_naive"])
                weights.append(hist[-28:].mean())
    if last_date is None:
        raise ValueError("no lanes to forecast")
    dates = pd.date_range(last_date + pd.Timedelta(days=1), periods=horizon, freq="D")
    if weights:
        w = np.asarray(weights)
        bt_summary = {
            "holt_winters": float(np.average(hw_scores, weights=w)),
            "seasonal_naive": float(np.average(naive_scores, weights=w)),
        }
    else:
        bt_summary = {}
    return NetworkForecast(horizon, dates, by_lane, methods, bt_summary)
