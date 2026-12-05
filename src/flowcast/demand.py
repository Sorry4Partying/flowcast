"""Synthetic lane-level demand signals.

Each origin->destination lane gets a daily volume series with a base level,
day-of-week seasonality, gentle trend, multiplicative noise and occasional surge
events (think promotions or weather recovery). Fully seeded and synthetic.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .network import Network

# Monday..Sunday multipliers: weekday-heavy pattern typical of B2B/B2C parcel flow.
WEEKLY_PROFILE = np.array([1.18, 1.10, 1.05, 1.03, 1.08, 0.72, 0.45])


def generate_demand(
    network: Network,
    days: int = 120,
    start: str = "2026-01-05",
    seed: int = 11,
    surge_prob: float = 0.03,
) -> pd.DataFrame:
    """Return a long DataFrame with columns: date, origin, dest, volume."""
    rng = np.random.default_rng(seed)
    dates = pd.date_range(start, periods=days, freq="D")
    dow = dates.day_of_week.to_numpy()
    t = np.arange(days)
    frames = []
    for origin, dest in network.lanes:
        base = rng.lognormal(mean=4.3, sigma=0.45)  # ~75 units/day median per lane
        trend = 1.0 + rng.normal(0.0015, 0.001) * t
        season = WEEKLY_PROFILE[dow] ** rng.uniform(0.8, 1.2)
        noise = rng.lognormal(0.0, 0.08, size=days)
        surge = np.where(rng.random(days) < surge_prob, rng.uniform(1.3, 1.8, size=days), 1.0)
        vol = np.maximum(0.0, base * trend * season * noise * surge)
        frames.append(
            pd.DataFrame({"date": dates, "origin": origin, "dest": dest, "volume": vol.round(1)})
        )
    return pd.concat(frames, ignore_index=True)


def lane_series(demand: pd.DataFrame, origin: str, dest: str) -> pd.Series:
    sub = demand[(demand.origin == origin) & (demand.dest == dest)]
    return sub.set_index("date")["volume"].asfreq("D")


def network_daily_total(demand: pd.DataFrame) -> pd.Series:
    return demand.groupby("date")["volume"].sum()
