"""Per-product forecaster with top-down lane allocation.

Each service level's national daily series is forecast with Holt-Winters exponential smoothing
(damped additive trend, weekly seasonality), with a seasonal-naive fallback when a series is
too short or the fit fails. Lane volumes are the product forecast times the lane's recent share
(top-down, a standard hierarchical-forecasting approach that keeps lanes summing to the
national number). A rolling-origin backtest reports WAPE against seasonal naive, and its errors
give empirical 80% / 95% bands per product.
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass

import numpy as np
import pandas as pd
from statsmodels.tsa.holtwinters import ExponentialSmoothing

from .demand import DemandHistory
from .network import Commodity, Lane
from .products import Product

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
    return backtest_detail(history, horizon, folds)[0]


def backtest_detail(history: np.ndarray, horizon: int = 7, folds: int = 3) -> tuple[dict[str, float], np.ndarray]:
    """Backtest WAPEs plus every Holt-Winters relative error ``(pred - actual) / actual``."""
    hw_err, naive_err, rel = [], [], []
    for k in range(folds, 0, -1):
        cut = len(history) - k * horizon
        if cut < 3 * SEASON:
            continue
        train, test = history[:cut], history[cut : cut + horizon]
        hw, _ = forecast_series(train, len(test))
        hw_err.append(wape(test, hw))
        naive_err.append(wape(test, seasonal_naive(train, len(test))))
        rel.extend((hw - test) / np.maximum(test, 1.0))
    if not hw_err:
        return {"holt_winters": float("nan"), "seasonal_naive": float("nan")}, np.array([])
    return {"holt_winters": float(np.mean(hw_err)), "seasonal_naive": float(np.mean(naive_err))}, np.asarray(rel)


@dataclass
class ProductForecast:
    product: Product
    values: np.ndarray  # pieces per day over the horizon
    method: str
    backtest_wape: dict[str, float]
    band: dict[str, float]  # q80 / q95 of |relative error|, samples, bias


@dataclass
class NetworkForecast:
    horizon: int
    dates: pd.DatetimeIndex
    products: list[ProductForecast]
    lanes: list[Lane]
    shares: np.ndarray  # (L, P) recent lane shares

    @property
    def backtest_wape(self) -> dict[str, float]:
        """Volume-weighted WAPE across products."""
        w = np.array([pf.values.sum() for pf in self.products])
        out = {}
        for key in ("holt_winters", "seasonal_naive"):
            vals = np.array([pf.backtest_wape.get(key, np.nan) for pf in self.products])
            out[key] = float(np.average(vals, weights=w)) if np.all(np.isfinite(vals)) else float("nan")
        return out

    def by_product(self) -> dict[str, np.ndarray]:
        return {pf.product.code: pf.values for pf in self.products}

    def daily_totals(self) -> pd.Series:
        total = np.sum(np.vstack([pf.values for pf in self.products]), axis=0)
        return pd.Series(total, index=self.dates, name="forecast")

    def peak_day_index(self) -> int:
        return int(np.argmax(self.daily_totals().to_numpy()))

    def lane_volumes(self, day_index: int) -> dict[Commodity, float]:
        out: dict[Commodity, float] = {}
        for p_i, pf in enumerate(self.products):
            vols = pf.values[day_index] * self.shares[:, p_i]
            for (o, d), v in zip(self.lanes, vols, strict=True):
                out[(o, d, pf.product.code)] = float(v)
        return out


def forecast_network(demand: DemandHistory, horizon: int = 7, backtest_folds: int = 6) -> NetworkForecast:
    """Forecast every product nationally, then allocate to lanes by recent share."""
    out = []
    for p_i, prod in enumerate(demand.products):
        hist = demand.national[:, p_i].astype(float)
        fc, method = forecast_series(hist, horizon)
        bt, rel = backtest_detail(hist, horizon, backtest_folds) if backtest_folds else ({}, np.array([]))
        a = np.abs(rel)
        band = (
            {
                "q80": float(np.quantile(a, 0.80)),
                "q95": float(np.quantile(a, 0.95)),
                "samples": int(a.size),
                "bias": float(rel.mean()),
            }
            if a.size
            else {}
        )
        out.append(ProductForecast(prod, fc, method, bt, band))
    dates = pd.date_range(demand.dates[-1] + pd.Timedelta(days=1), periods=horizon, freq="D")
    return NetworkForecast(horizon, dates, out, list(demand.lanes), demand.recent_shares())
