#!/usr/bin/env python3
"""Build the dashboard basemap and airport table from public-domain sources.

Inputs
  data/geo/states-10m.json   us-atlas v3 TopoJSON (ISC licence; geometry from the US Census
                             Bureau cartographic boundary files, public domain). Vendored.
  --faa FILE                 optional: FAA "CY 2023 Qualifying Cargo Airports" table as JSON
  --ourairports FILE         optional: OurAirports airports.csv (public domain) for lat/lon
Outputs
  <package>/data/us_states.json    contiguous-US states + coastline, Albers-projected into the
                                   shared 960x600 frame and simplified (Douglas-Peucker, 0.3 px)
  docs/assets/geo/us-states.json   copy of the above for the web dashboard
  <package>/data/airports.json     only rebuilt when --faa and --ourairports are given

Run from the repository root:  python scripts/build_geo.py --package src/flowcast
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

NOT_CONTIGUOUS = {"02", "15", "60", "66", "69", "72", "78"}  # AK, HI and territories

# Labelled cargo airports: FAA-ranked continental airports plus California coverage.
CALIFORNIA = [
    "ONT",
    "LAX",
    "OAK",
    "SBD",
    "SFO",
    "SMF",
    "SAN",
    "MHR",
    "SJC",
    "SCK",
    "FAT",
    "SNA",
    "LGB",
    "BUR",
    "PSP",
    "BFL",
]
TOP_N_RANK = 60


def load_geo(package: Path) -> Any:
    spec = importlib.util.spec_from_file_location("geo", package / "geo.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def decode_arcs(topo: dict[str, Any]) -> list[list[tuple[float, float]]]:
    (sx, sy), (tx, ty) = topo["transform"]["scale"], topo["transform"]["translate"]
    out = []
    for arc in topo["arcs"]:
        x = y = 0
        pts = []
        for dx, dy in arc:
            x, y = x + dx, y + dy
            pts.append((x * sx + tx, y * sy + ty))
        out.append(pts)
    return out


def ring(arcs: list[list[tuple[float, float]]], idx: list[int]) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for i in idx:
        seg = arcs[i] if i >= 0 else arcs[~i][::-1]
        pts.extend(seg[1:] if pts else seg)
    return pts


def polygons(geom: dict[str, Any]) -> list[list[list[int]]]:
    return [geom["arcs"]] if geom["type"] == "Polygon" else list(geom["arcs"])


def simplify(pts: list[tuple[float, float]], eps: float) -> list[tuple[float, float]]:
    """Douglas-Peucker. Closed rings are split at the vertex farthest from the start."""
    if len(pts) < 3:
        return pts
    if pts[0] == pts[-1]:
        x0, y0 = pts[0]
        m = max(range(len(pts)), key=lambda i: (pts[i][0] - x0) ** 2 + (pts[i][1] - y0) ** 2)
        if 0 < m < len(pts) - 1:
            return _dp(pts[: m + 1], eps) + _dp(pts[m:], eps)[1:]
    return _dp(pts, eps)


def _dp(pts: list[tuple[float, float]], eps: float) -> list[tuple[float, float]]:
    if len(pts) < 3:
        return pts
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        (x1, y1), (x2, y2) = pts[a], pts[b]
        dx, dy = x2 - x1, y2 - y1
        norm = (dx * dx + dy * dy) ** 0.5 or 1e-12
        best, idx = 0.0, -1
        for i in range(a + 1, b):
            d = abs(dy * (pts[i][0] - x1) - dx * (pts[i][1] - y1)) / norm
            if d > best:
                best, idx = d, i
        if best > eps and idx > 0:
            keep[idx] = True
            stack += [(a, idx), (idx, b)]
    return [p for p, k in zip(pts, keep, strict=True) if k]


def build_basemap(geo: Any, topo_path: Path, out: Path, eps: float = 0.3) -> None:
    topo = json.loads(topo_path.read_text())
    arcs = decode_arcs(topo)

    def proj_rings(geom: dict[str, Any], contiguous_only: bool) -> list[list[float]]:
        rings = []
        for poly in polygons(geom):
            outer = ring(arcs, poly[0])
            if contiguous_only and not (-125.5 < outer[0][0] < -66 and 24 < outer[0][1] < 50):
                continue
            for r in poly:
                pts = simplify([geo.project(lon, lat) for lon, lat in ring(arcs, r)], eps)
                if len(pts) >= 4:
                    rings.append([round(v, 1) for p in pts for v in p])
        return rings

    states = [
        {"id": g["id"], "name": g["properties"]["name"], "rings": proj_rings(g, False)}
        for g in topo["objects"]["states"]["geometries"]
        if g["id"] not in NOT_CONTIGUOUS
    ]
    nation = [r for g in topo["objects"]["nation"]["geometries"] for r in proj_rings(g, True)]
    payload = {
        "frame": [geo.FRAME_W, geo.FRAME_H],
        "projection": "Albers equal-area conic, parallels 29.5/45.5, central meridian -96",
        "source": "us-atlas v3 states-10m (ISC); US Census Bureau cartographic boundaries (public domain)",
        "states": states,
        "nation": nation,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, separators=(",", ":")))
    print(f"wrote {out} ({out.stat().st_size / 1024:.0f} KB, {len(states)} states)")


def build_airports(faa_path: Path, oa_path: Path, out: Path) -> None:
    faa = {r["code"]: r for r in json.loads(faa_path.read_text())}
    coords: dict[str, dict[str, Any]] = {}
    with oa_path.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            code = row["iata_code"]
            if code and row["iso_country"] == "US" and row["type"] in ("large_airport", "medium_airport"):
                coords[code] = {
                    "lat": float(row["latitude_deg"]),
                    "lon": float(row["longitude_deg"]),
                    "city": row["municipality"],
                }
    contiguous = [
        r for r in sorted(faa.values(), key=lambda r: r["rank"]) if r["state"] not in ("AK", "HI", "PR", "VI", "GU")
    ]
    wanted = [r["code"] for r in contiguous if r["rank"] <= TOP_N_RANK] + CALIFORNIA
    rows = []
    for code in dict.fromkeys(wanted):
        c = coords[code]
        f = faa.get(code)
        rows.append(
            {
                "code": code,
                "name": f"{c['city']}, {f['state'] if f else 'CA'}",
                "state": f["state"] if f else "CA",
                "lat": round(c["lat"], 4),
                "lon": round(c["lon"], 4),
                "faa_cargo_rank_2023": f["rank"] if f else None,
                "landed_weight_lb_2023": f["landed_lb_2023"] if f else None,
            }
        )
    out.write_text(json.dumps(rows, indent=1) + "\n")
    print(f"wrote {out} ({len(rows)} airports)")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--package", required=True, help="package dir containing geo.py and data/")
    ap.add_argument("--topo", default="data/geo/states-10m.json")
    ap.add_argument("--out", default="docs/assets/geo/us-states.json")
    ap.add_argument("--faa")
    ap.add_argument("--ourairports")
    a = ap.parse_args()
    pkg = Path(a.package)
    build_basemap(load_geo(pkg), Path(a.topo), pkg / "data" / "us_states.json")
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_bytes((pkg / "data" / "us_states.json").read_bytes())
    if a.faa and a.ourairports:
        build_airports(Path(a.faa), Path(a.ourairports), pkg / "data" / "airports.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
