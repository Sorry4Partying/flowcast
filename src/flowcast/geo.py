"""Map geometry for the dashboards: Albers equal-area conic projection and great-circle arcs.

The projection is the standard conterminous-US Albers equal-area conic (standard parallels
29.5°N and 45.5°N, central meridian 96°W, latitude of origin 23°N; Snyder, *Map Projections:
A Working Manual*, USGS PP 1395, pp. 98-103). Projected coordinates are fitted into a fixed
``FRAME_W`` x ``FRAME_H`` frame so the Python exporters and the browser share one coordinate system.
"""

from __future__ import annotations

import math

FRAME_W, FRAME_H, FRAME_PAD = 960.0, 600.0, 18.0
EARTH_R_KM = 6371.0088

_PHI1, _PHI2, _PHI0, _LAM0 = (math.radians(v) for v in (29.5, 45.5, 23.0, -96.0))
_N = (math.sin(_PHI1) + math.sin(_PHI2)) / 2
_C = math.cos(_PHI1) ** 2 + 2 * _N * math.sin(_PHI1)
_RHO0 = math.sqrt(_C - 2 * _N * math.sin(_PHI0)) / _N

# Extreme points of the contiguous US (lon, lat), used once to fit the frame.
_EXTREMES = (
    (-124.85, 48.38),
    (-124.41, 40.44),
    (-117.12, 32.53),
    (-97.15, 25.84),
    (-81.80, 24.54),
    (-80.03, 26.70),
    (-66.95, 44.81),
    (-67.79, 47.07),
    (-95.15, 49.38),
    (-104.05, 49.00),
)


def albers_raw(lon: float, lat: float) -> tuple[float, float]:
    """Unit-sphere Albers equal-area conic; y grows northwards."""
    lam, phi = math.radians(lon), math.radians(lat)
    rho = math.sqrt(_C - 2 * _N * math.sin(phi)) / _N
    theta = _N * (lam - _LAM0)
    return rho * math.sin(theta), _RHO0 - rho * math.cos(theta)


def _fit() -> tuple[float, float, float]:
    pts = [albers_raw(lon, lat) for lon, lat in _EXTREMES]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    k = min((FRAME_W - 2 * FRAME_PAD) / (max(xs) - min(xs)), (FRAME_H - 2 * FRAME_PAD) / (max(ys) - min(ys)))
    tx = (FRAME_W - k * (max(xs) - min(xs))) / 2 - k * min(xs)
    ty = (FRAME_H - k * (max(ys) - min(ys))) / 2 + k * max(ys)
    return k, tx, ty


_K, _TX, _TY = _fit()


def project(lon: float, lat: float) -> tuple[float, float]:
    """Project lon/lat (degrees) into frame pixels (x right, y down)."""
    x, y = albers_raw(lon, lat)
    return _K * x + _TX, _TY - _K * y


def haversine_km(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R_KM * math.asin(math.sqrt(a))


def great_circle(lon1: float, lat1: float, lon2: float, lat2: float, n: int = 24) -> list[tuple[float, float]]:
    """``n + 1`` lon/lat points along the great circle between two points (spherical slerp)."""

    def vec(lon: float, lat: float) -> tuple[float, float, float]:
        la, lo = math.radians(lat), math.radians(lon)
        return math.cos(la) * math.cos(lo), math.cos(la) * math.sin(lo), math.sin(la)

    a, b = vec(lon1, lat1), vec(lon2, lat2)
    omega = math.acos(max(-1.0, min(1.0, sum(x * y for x, y in zip(a, b, strict=True)))))
    if omega < 1e-9:
        return [(lon1, lat1)] * (n + 1)
    out = []
    for i in range(n + 1):
        t = i / n
        s1, s2 = math.sin((1 - t) * omega) / math.sin(omega), math.sin(t * omega) / math.sin(omega)
        x, y, z = (s1 * p + s2 * q for p, q in zip(a, b, strict=True))
        out.append((math.degrees(math.atan2(y, x)), math.degrees(math.atan2(z, math.hypot(x, y)))))
    return out


def projected_arc(lon1: float, lat1: float, lon2: float, lat2: float, n: int = 24) -> list[list[float]]:
    """Great-circle arc projected into the frame, rounded to 0.1 px for compact JSON."""
    return [
        [round(x, 1), round(y, 1)] for x, y in (project(lo, la) for lo, la in great_circle(lon1, lat1, lon2, lat2, n))
    ]
