"""Synthetic multi-echelon logistics network.

Everything here is generated from a seed: origins (induction points) feed regional
hubs, hubs exchange volume, and hubs deliver to destination terminals. A handful of
short direct origin->destination arcs exist as bypass options. No real-world
facilities or data are used.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np

Lane = tuple[str, str]
ArcKey = tuple[str, str]


@dataclass(frozen=True)
class Node:
    id: str
    kind: str  # "origin" | "hub" | "dest"
    x: float
    y: float


@dataclass(frozen=True)
class Arc:
    src: str
    dst: str
    capacity: float  # units per day
    cost: float  # cost per unit moved
    transit_h: float

    @property
    def key(self) -> ArcKey:
        return (self.src, self.dst)

    @property
    def label(self) -> str:
        return f"{self.src}->{self.dst}"


@dataclass
class Network:
    nodes: dict[str, Node]
    arcs: dict[ArcKey, Arc]
    lanes: list[Lane] = field(default_factory=list)

    def of_kind(self, kind: str) -> list[str]:
        return [n.id for n in self.nodes.values() if n.kind == kind]

    def paths(self, origin: str, dest: str) -> list[list[str]]:
        """Enumerate loop-free candidate paths: direct, via one hub, or via two hubs."""
        hubs = self.of_kind("hub")
        out: list[list[str]] = []
        if (origin, dest) in self.arcs:
            out.append([origin, dest])
        for h in hubs:
            if (origin, h) in self.arcs and (h, dest) in self.arcs:
                out.append([origin, h, dest])
        for h1, h2 in itertools.permutations(hubs, 2):
            if (origin, h1) in self.arcs and (h1, h2) in self.arcs and (h2, dest) in self.arcs:
                out.append([origin, h1, h2, dest])
        return out

    def path_cost(self, path: list[str]) -> float:
        return sum(self.arcs[(a, b)].cost for a, b in zip(path, path[1:], strict=False))

    def path_transit(self, path: list[str]) -> float:
        return sum(self.arcs[(a, b)].transit_h for a, b in zip(path, path[1:], strict=False))

    def summary(self) -> dict[str, Any]:
        return {
            "origins": len(self.of_kind("origin")),
            "hubs": len(self.of_kind("hub")),
            "destinations": len(self.of_kind("dest")),
            "arcs": len(self.arcs),
            "lanes": len(self.lanes),
            "total_arc_capacity": round(sum(a.capacity for a in self.arcs.values())),
        }


def _dist(a: Node, b: Node) -> float:
    return math.hypot(a.x - b.x, a.y - b.y)


def generate_network(
    n_origins: int = 6,
    n_hubs: int = 3,
    n_dests: int = 8,
    seed: int = 7,
    direct_radius: float = 260.0,
) -> Network:
    """Build a reproducible synthetic hub-and-spoke network on a 1000x1000 grid."""
    rng = np.random.default_rng(seed)
    nodes: dict[str, Node] = {}

    def place(prefix: str, kind: str, n: int, spread: float, center: tuple[float, float] | None) -> None:
        for i in range(1, n + 1):
            if center is None:
                x, y = rng.uniform(0, 1000, size=2)
            else:
                x, y = np.clip(rng.normal(center, spread), 0, 1000)
            nodes[f"{prefix}{i}"] = Node(f"{prefix}{i}", kind, float(x), float(y))

    place("H", "hub", n_hubs, 120.0, (500.0, 500.0))
    place("O", "origin", n_origins, 0.0, None)
    place("D", "dest", n_dests, 0.0, None)

    origins = [k for k, v in nodes.items() if v.kind == "origin"]
    hubs = [k for k, v in nodes.items() if v.kind == "hub"]
    dests = [k for k, v in nodes.items() if v.kind == "dest"]

    arcs: dict[ArcKey, Arc] = {}

    def add(src: str, dst: str, cap_lo: float, cap_hi: float, rate: float, speed: float) -> None:
        d = _dist(nodes[src], nodes[dst])
        arcs[(src, dst)] = Arc(
            src=src,
            dst=dst,
            capacity=float(round(rng.uniform(cap_lo, cap_hi))),
            cost=round(2.0 + rate * d, 2),  # fixed handling + linehaul per unit
            transit_h=round(1.0 + d / speed, 2),
        )

    for o in origins:
        for h in hubs:
            add(o, h, 260, 560, 0.010, 80.0)
    for h1, h2 in itertools.permutations(hubs, 2):
        add(h1, h2, 500, 1100, 0.006, 90.0)  # consolidated trunk: cheaper per unit-mile
    for h in hubs:
        for d in dests:
            add(h, d, 220, 460, 0.011, 75.0)
    for o in origins:
        for d in dests:
            if _dist(nodes[o], nodes[d]) <= direct_radius:
                add(o, d, 60, 160, 0.016, 70.0)  # small, expensive bypass

    lanes = [(o, d) for o in origins for d in dests]
    return Network(nodes=nodes, arcs=arcs, lanes=lanes)
