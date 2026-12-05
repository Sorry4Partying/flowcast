"""A plausible national hub-and-gateway air network on real US cargo airports.

Node locations are real airport coordinates (``data/airports.json``). Everything else here is
synthetic: which airports play which role, arc capacities, unit costs and demand.

Structure
    * two national super-hubs of comparable size;
    * seven regional air hubs;
    * thirty gateways, each homed on its nearest regional hub.
Arcs
    * ``air``: overnight air. Gateway <-> each super-hub, gateway <-> home regional hub,
      regional hub <-> each super-hub, super-hub <-> super-hub.
    * ``day``: deferred day air on hub-to-hub trunks.
    * ``ground``: ground-assisted linehaul where the leg is short enough
      (gateway <-> home hub, gateway <-> super-hub, hub <-> hub).
Capacities are sized from a reference routing of typical high-day demand, with seeded noise,
so that some arcs and sorts bind on a peak Monday and the duals have something to say.
"""

from __future__ import annotations

import itertools
import json
from dataclasses import dataclass, field
from functools import cache
from importlib import resources
from typing import Any

import numpy as np

from .geo import haversine_km, project
from .products import PRODUCTS, Mode, Product

Lane = tuple[str, str]
ArcKey = tuple[str, str, str]  # (src, dst, mode)
Commodity = tuple[str, str, str]  # (origin, dest, product code)

SUPER_HUBS = ("SDF", "MEM")
REGIONAL_HUBS = ("ONT", "OAK", "DFW", "RFD", "IND", "PHL", "MIA")
GATEWAYS = (
    "ORD", "LAX", "RDU", "CVG", "JFK", "ATL", "SEA", "EWR", "IAH", "PHX",
    "PDX", "DEN", "BWI", "BDL", "MCO", "SLC", "BOS", "GSO", "TPA", "SAT",
    "ELP", "CLT", "MSP", "MCI", "DTW", "LAS", "SAN", "SMF", "PIT", "SFO",
)  # fmt: skip

SORT_COST = 0.22  # cost units per piece per hub sort
MODE_COST = {"air": (0.55, 0.00065), "day": (0.40, 0.00045), "ground": (0.12, 0.00018)}  # fixed + per km
GROUND_REACH_KM = {"gateway-hub": 1100.0, "hub-hub": 1000.0}
PATHS_PER_COMMODITY = 6


@dataclass(frozen=True)
class Airport:
    code: str
    name: str
    state: str
    lat: float
    lon: float
    faa_cargo_rank_2023: int | None
    landed_weight_lb_2023: int | None


@cache
def airports() -> dict[str, Airport]:
    """Labelled cargo airports with real coordinates and FAA CY2023 cargo ranks."""
    raw = json.loads(resources.files("flowcast").joinpath("data/airports.json").read_text())
    return {r["code"]: Airport(**r) for r in raw}


@dataclass(frozen=True)
class Node:
    id: str
    kind: str  # "superhub" | "regional" | "gateway"
    name: str
    lon: float
    lat: float
    x: float  # projected frame coordinates (see geo.py)
    y: float
    home: str | None = None  # gateways: home regional hub


@dataclass(frozen=True)
class Arc:
    src: str
    dst: str
    mode: Mode
    capacity: float  # pieces per day
    cost: float  # cost units per piece
    km: float

    @property
    def key(self) -> ArcKey:
        return (self.src, self.dst, self.mode)

    @property
    def label(self) -> str:
        return arc_label(self.key)


def arc_label(key: ArcKey) -> str:
    src, dst, mode = key
    return f"{src}->{dst}" + ("" if mode == "air" else f":{mode}")


def parse_arc(label: str) -> ArcKey:
    """``'ORD->SDF'`` (overnight air) or ``'ORD->RFD:ground'`` / ``'ONT->SDF:day'``."""
    text = label.replace(" ", "").upper()
    body, _, mode = text.partition(":")
    src, _, dst = body.partition("->")
    if not src or not dst:
        raise ValueError(f"arc must look like 'ORD->SDF' or 'ORD->RFD:ground', got {label!r}")
    return src, dst, (mode.lower() or "air")


Path = tuple[ArcKey, ...]


@dataclass
class Network:
    nodes: dict[str, Node]
    arcs: dict[ArcKey, Arc]
    lanes: list[Lane]
    sort_capacity: dict[str, float]  # hub -> pieces per day
    _paths: dict[Commodity, list[Path]] = field(default_factory=dict, repr=False)

    def of_kind(self, kind: str) -> list[str]:
        return [n.id for n in self.nodes.values() if n.kind == kind]

    @property
    def hubs(self) -> list[str]:
        return [n.id for n in self.nodes.values() if n.kind != "gateway"]

    def path_cost(self, path: Path) -> float:
        return sum(self.arcs[a].cost for a in path) + SORT_COST * (len(path) - 1)

    def paths(self, origin: str, dest: str, product: Product) -> list[Path]:
        """Cheapest eligible paths for one commodity (cached)."""
        key = (origin, dest, product.code)
        if key not in self._paths:
            self._paths[key] = self._enumerate(origin, dest, product)
        return self._paths[key]

    def _legs(self, a: str, b: str, product: Product) -> list[ArcKey]:
        out = []
        for mode in product.modes:
            arc = self.arcs.get((a, b, mode))
            if arc is None:
                continue
            if mode == "ground" and arc.km > product.ground_km:
                continue
            out.append(arc.key)
        return out

    def _enumerate(self, o: str, d: str, product: Product) -> list[Path]:
        ho, hd = self.nodes[o].home, self.nodes[d].home
        seqs: list[tuple[str, ...]] = [(o, s, d) for s in SUPER_HUBS]
        if ho == hd and ho is not None:
            seqs.append((o, ho, d))
        if product.max_sorts >= 2:
            for s in SUPER_HUBS:
                if ho:
                    seqs.append((o, ho, s, d))
                if hd:
                    seqs.append((o, s, hd, d))
            seqs += [(o, s1, s2, d) for s1, s2 in itertools.permutations(SUPER_HUBS, 2)]
        cands: set[Path] = set()
        for seq in seqs:
            options = [self._legs(a, b, product) for a, b in itertools.pairwise(seq)]
            if all(options):
                cands.update(itertools.product(*options))
        return sorted(cands, key=lambda p: (self.path_cost(p), p))[:PATHS_PER_COMMODITY]

    def summary(self) -> dict[str, Any]:
        modes: dict[str, int] = {}
        for a in self.arcs.values():
            modes[a.mode] = modes.get(a.mode, 0) + 1
        return {
            "super_hubs": len(self.of_kind("superhub")),
            "regional_hubs": len(self.of_kind("regional")),
            "hubs": len(self.hubs),
            "gateways": len(self.of_kind("gateway")),
            "arcs": len(self.arcs),
            "arcs_by_mode": modes,
            "lanes": len(self.lanes),
            "commodities": len(self.lanes) * len(PRODUCTS),
            "air_capacity_pieces": round(sum(a.capacity for a in self.arcs.values() if a.mode == "air")),
            "hub_sort_capacity_pieces": {h: round(c) for h, c in self.sort_capacity.items()},
        }


def gravity_weights(nodes: dict[str, Node], lanes: list[Lane], product: Product) -> np.ndarray:
    """Lane shares of national volume: airport cargo mass, decaying with distance.

    Masses use public FAA CY2023 landed weight (a real, public size signal); the exponents and
    the per-product distance decay are synthetic. Deferred products skew to shorter lanes.
    """
    ap = airports()
    mass = {c: float(ap[c].landed_weight_lb_2023 or 2e8) ** 0.55 for c in nodes}
    decay = {"1DA": 0.15, "2DA": 0.35, "3DA": 0.60}[product.code]
    w = np.array(
        [
            mass[o] * mass[d] / haversine_km(nodes[o].lon, nodes[o].lat, nodes[d].lon, nodes[d].lat) ** decay
            for o, d in lanes
        ]
    )
    return w / w.sum()


def _arc(nodes: dict[str, Node], a: str, b: str, mode: Mode) -> Arc:
    na, nb = nodes[a], nodes[b]
    km = haversine_km(na.lon, na.lat, nb.lon, nb.lat)
    fixed, per_km = MODE_COST[mode]
    return Arc(a, b, mode, 0.0, round(fixed + per_km * km, 4), round(km, 1))


def generate_network(seed: int = 7, sizing_factor: float = 1.12) -> Network:
    """Build the network and size capacities from a reference routing of high-day demand.

    ``sizing_factor`` scales mid-range national volume to the "typical busy day" the network is
    built for; peak Mondays then exceed it on some arcs, which is where the bottlenecks come from.
    """
    rng = np.random.default_rng(seed)
    ap = airports()
    nodes: dict[str, Node] = {}
    for code in (*SUPER_HUBS, *REGIONAL_HUBS, *GATEWAYS):
        a = ap[code]
        x, y = project(a.lon, a.lat)
        kind = "superhub" if code in SUPER_HUBS else "regional" if code in REGIONAL_HUBS else "gateway"
        nodes[code] = Node(code, kind, a.name, a.lon, a.lat, round(x, 1), round(y, 1))
    for g in GATEWAYS:
        home = min(REGIONAL_HUBS, key=lambda h: haversine_km(nodes[g].lon, nodes[g].lat, nodes[h].lon, nodes[h].lat))
        nodes[g] = Node(**{**nodes[g].__dict__, "home": home})

    arcs: dict[ArcKey, Arc] = {}

    def both(a: str, b: str, mode: Mode) -> None:
        for s, t in ((a, b), (b, a)):
            arc = _arc(nodes, s, t, mode)
            arcs[arc.key] = arc

    for g in GATEWAYS:
        gh = nodes[g].home
        assert gh is not None
        for s in SUPER_HUBS:
            both(g, s, "air")
            if _arc(nodes, g, s, "ground").km <= GROUND_REACH_KM["gateway-hub"]:
                both(g, s, "ground")
        both(g, gh, "air")
        if _arc(nodes, g, gh, "ground").km <= GROUND_REACH_KM["gateway-hub"]:
            both(g, gh, "ground")
    for r in REGIONAL_HUBS:
        for s in SUPER_HUBS:
            both(r, s, "air")
            both(r, s, "day")
            if _arc(nodes, r, s, "ground").km <= GROUND_REACH_KM["hub-hub"]:
                both(r, s, "ground")
    both(*SUPER_HUBS, "air")
    both(*SUPER_HUBS, "day")
    both(*SUPER_HUBS, "ground")

    lanes = [(o, d) for o in GATEWAYS for d in GATEWAYS if o != d]
    net = Network(nodes, arcs, lanes, {})

    # Reference routing: each commodity on its cheapest eligible path at sizing volume.
    ref_arc = dict.fromkeys(arcs, 0.0)
    ref_hub = dict.fromkeys(net.hubs, 0.0)
    for prod in PRODUCTS:
        for (o, d), w in zip(lanes, gravity_weights(nodes, lanes, prod), strict=True):
            vol = w * prod.mid * sizing_factor
            path = net.paths(o, d, prod)[0]
            for leg in path:
                ref_arc[leg] += vol
            for leg in path[:-1]:
                ref_hub[leg[1]] += vol
    for k, arc in arcs.items():
        lo, hi = {"air": (0.95, 1.3), "day": (0.9, 1.4), "ground": (1.0, 1.6)}[arc.mode]
        floor = {"air": 25000.0, "day": 25000.0, "ground": 10000.0}[arc.mode]  # air: ~one 50 t aircraft
        cap = max(floor, ref_arc[k] * rng.uniform(lo, hi))
        arcs[k] = Arc(arc.src, arc.dst, arc.mode, float(round(cap, -3)), arc.cost, arc.km)
    net.sort_capacity = {h: float(round(max(150_000.0, ref_hub[h] * rng.uniform(1.10, 1.18)), -3)) for h in net.hubs}
    net._paths.clear()
    return net
