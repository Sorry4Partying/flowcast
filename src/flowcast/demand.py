"""Synthetic demand: national daily pieces per service level, split across lanes.

National series are built inside each product's stated range (see ``products.py``):

    u(t) = 0.05 + 0.62 * weekly(dow) + 0.25 * season(t) + noise,   clipped to [0.02, 0.98]
    volume(t) = lo + (hi - lo) * u(t)

``weekly`` peaks on Monday and is light at weekends, ``season`` is a smooth annual cycle that
peaks in mid-December with a small spring bump, and noise is Gaussian with a few positive surge
days. Lane shares come from a gravity model on real airport cargo mass (``network.gravity_weights``)
with small day-to-day noise and are renormalised every day, so lanes always sum to the national
total. Everything is seeded and synthetic.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .network import Lane, Network, gravity_weights
from .products import PRODUCTS, Product

# Monday..Sunday, 1.0 = Monday peak.
WEEKLY_INDEX = np.array([1.00, 0.86, 0.82, 0.80, 0.84, 0.30, 0.12])


@dataclass
class DemandHistory:
    """National totals (days x products) and lane shares (days x lanes x products)."""

    dates: pd.DatetimeIndex
    products: tuple[Product, ...]
    lanes: list[Lane]
    national: np.ndarray  # shape (days, P)
    shares: np.ndarray  # shape (days, L, P), each [t, :, p] sums to 1

    def national_frame(self) -> pd.DataFrame:
        return pd.DataFrame(self.national, index=self.dates, columns=[p.code for p in self.products])

    def total_series(self) -> pd.Series:
        return pd.Series(self.national.sum(axis=1), index=self.dates, name="pieces")

    def lane_volumes(self, day: int) -> dict[tuple[str, str, str], float]:
        out: dict[tuple[str, str, str], float] = {}
        for p_i, p in enumerate(self.products):
            vols = self.national[day, p_i] * self.shares[day, :, p_i]
            for (o, d), v in zip(self.lanes, vols, strict=True):
                out[(o, d, p.code)] = float(v)
        return out

    def recent_shares(self, window: int = 28) -> np.ndarray:
        s = self.shares[-window:].mean(axis=0)
        return s / s.sum(axis=0, keepdims=True)


def season_index(dates: pd.DatetimeIndex) -> np.ndarray:
    doy = dates.day_of_year.to_numpy(dtype=float)
    peak = 0.5 + 0.5 * np.cos(2 * np.pi * (doy - 350) / 365.25)  # max mid-December
    spring = 0.25 * np.exp(-(((doy - 100) / 18) ** 2))  # small pre-summer bump
    return np.clip(peak**2 + spring, 0, 1)


def national_series(product: Product, dates: pd.DatetimeIndex, rng: np.random.Generator) -> np.ndarray:
    dow = dates.day_of_week.to_numpy()
    noise = rng.normal(0, 0.045, len(dates)) + np.where(rng.random(len(dates)) < 0.04, rng.uniform(0.04, 0.10), 0)
    u = np.clip(0.05 + 0.62 * WEEKLY_INDEX[dow] + 0.25 * season_index(dates) + noise, 0.02, 0.98)
    return np.asarray(product.lo + (product.hi - product.lo) * u, dtype=float)


def generate_demand(
    network: Network, days: int = 182, end: str = "2026-11-29", seed: int = 11, share_noise: float = 0.05
) -> DemandHistory:
    """Daily history ending on ``end`` (a Sunday by default, so the forecast week starts Monday)."""
    rng = np.random.default_rng(seed)
    dates = pd.date_range(end=end, periods=days, freq="D")
    national = np.column_stack([national_series(p, dates, rng) for p in PRODUCTS]).round()
    base = np.column_stack([gravity_weights(network.nodes, network.lanes, p) for p in PRODUCTS])
    shares = base[None, :, :] * rng.lognormal(0.0, share_noise, size=(days, len(network.lanes), len(PRODUCTS)))
    shares /= shares.sum(axis=1, keepdims=True)
    return DemandHistory(dates, PRODUCTS, list(network.lanes), national, shares.astype(np.float64))
