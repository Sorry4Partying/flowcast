"""Capacity-aware flow optimizer.

Formulation: path-based multi-commodity min-cost flow by service level, solved as an LP.

    min  sum_p c_p x_p + sum_a f y_a + sum_k M_s(k) u_k
    s.t. sum_{p in P(k)} x_p + u_k = demand_k                     for each commodity k = (o, d, s)
         sum_{p ni a} x_p - y_a  <= cap_a                          for each arc a (y_a only on air arcs)
         sum_{p through h} x_p   <= sort_h                         for each hub sort h
         sum_a y_a               <= flex_pool                      (charter-lift budget)
         x, y, u >= 0

``P(k)`` holds only paths that keep service level s's time commitment (see ``products.py``):
1DA gets one overnight-air sort, 2DA/3DA may add a sort, deferred day air and ground-assisted
legs. ``u_k`` is pieces that miss their commitment, penalised by ``M_s`` per service level, and
``y_a`` is flexible overnight lift drawn from a shared pool. Duals on the arc and sort rows give
the marginal value of one more piece of capacity, which is what a planner needs when deciding
where to add lift.

The model is assembled once in a solver-neutral sparse form (:class:`LinearProgram`)
and handed to one of two backends:

* ``"glop"``: Google OR-Tools GLOP (default, ships with ``ortools``)
* ``"highs"``: HiGHS through ``highspy`` (``pip install flowcast[highs]``)

Both return primal values and row duals; the test-suite checks they agree.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Literal

from .network import ArcKey, Commodity, Network, Path, arc_label
from .products import PRODUCT_BY_CODE

Solver = Literal["glop", "highs"]
SOLVERS: tuple[Solver, ...] = ("glop", "highs")
INF = math.inf


# --------------------------------------------------------------------------- results


@dataclass
class ArcReport:
    """Per-arc outcome of a solve. Flows are pieces per day."""

    arc: str
    flow: float
    capacity: float
    added: float
    utilization: float
    marginal_value: float  # cost saved per extra piece of capacity (from LP duals)
    mode: str = "air"
    by_product: dict[str, float] = field(default_factory=dict)


@dataclass
class HubReport:
    hub: str
    throughput: float
    capacity: float
    utilization: float
    marginal_value: float  # cost saved per extra piece of sort capacity


@dataclass
class ProductReport:
    product: str
    demand: float
    served: float
    unserved: float
    transport_cost: float

    @property
    def service_level(self) -> float:
        return self.served / self.demand if self.demand else 1.0


@dataclass
class OptimizeResult:
    """Outcome of :func:`optimize_flows`. Monetary values are in synthetic cost units."""

    status: str
    total_cost: float
    transport_cost: float
    demand: float
    served: float
    unserved: float
    flex_used: float
    arcs: list[ArcReport] = field(default_factory=list)
    hubs: list[HubReport] = field(default_factory=list)
    products: list[ProductReport] = field(default_factory=list)
    path_flows: dict[str, float] = field(default_factory=dict)
    solver: str = "glop"

    @property
    def service_level(self) -> float:
        return self.served / self.demand if self.demand else 1.0

    def bottlenecks(self, top: int = 5) -> list[ArcReport]:
        """Arcs that are full or have positive marginal value, most valuable first."""
        hot = [a for a in self.arcs if a.utilization >= 0.98 or a.marginal_value > 1e-6]
        return sorted(hot, key=lambda a: (-a.marginal_value, -a.utilization))[:top]

    def hot_hubs(self, top: int = 3) -> list[HubReport]:
        hot = [h for h in self.hubs if h.utilization >= 0.98 or h.marginal_value > 1e-6]
        return sorted(hot, key=lambda h: (-h.marginal_value, -h.utilization))[:top]

    def to_dict(self, top: int = 5) -> dict[str, Any]:
        return {
            "status": self.status,
            "solver": self.solver,
            "units": "pieces",
            "total_cost": round(self.total_cost, 2),
            "transport_cost": round(self.transport_cost, 2),
            "demand": round(self.demand),
            "served": round(self.served),
            "unserved": round(self.unserved, 1),
            "service_level": round(self.service_level, 5),
            "flex_capacity_used": round(self.flex_used),
            "by_product": [
                {
                    "product": p.product,
                    "demand": round(p.demand),
                    "unserved": round(p.unserved, 1),
                    "service_level": round(p.service_level, 5),
                }
                for p in self.products
            ],
            "bottlenecks": [
                {
                    "arc": a.arc,
                    "utilization": round(a.utilization, 3),
                    "flow": round(a.flow),
                    "capacity": a.capacity,
                    "added_capacity": round(a.added),
                    "marginal_value_per_piece": round(a.marginal_value, 3),
                }
                for a in self.bottlenecks(top)
            ],
            "hub_sorts": [
                {
                    "hub": h.hub,
                    "utilization": round(h.utilization, 3),
                    "marginal_value_per_piece": round(h.marginal_value, 3),
                }
                for h in self.hot_hubs()
            ],
        }


# ------------------------------------------------------------- solver-neutral LP model


@dataclass
class LinearProgram:
    """``min c'x  s.t.  row_lo <= A x <= row_hi,  col_lo <= x <= col_hi`` in row-wise sparse form."""

    cost: list[float] = field(default_factory=list)
    col_lo: list[float] = field(default_factory=list)
    col_hi: list[float] = field(default_factory=list)
    rows: list[dict[int, float]] = field(default_factory=list)
    row_lo: list[float] = field(default_factory=list)
    row_hi: list[float] = field(default_factory=list)

    def add_col(self, cost: float, lo: float = 0.0, hi: float = INF) -> int:
        self.cost.append(cost)
        self.col_lo.append(lo)
        self.col_hi.append(hi)
        return len(self.cost) - 1

    def add_row(self, coefs: dict[int, float], lo: float, hi: float) -> int:
        self.rows.append(coefs)
        self.row_lo.append(lo)
        self.row_hi.append(hi)
        return len(self.rows) - 1


@dataclass
class LPSolution:
    status: str  # "optimal" | "infeasible" | "unbounded" | "error"
    objective: float
    x: list[float]
    row_dual: list[float]  # d(objective)/d(row bound); <= 0 for a binding "<=" row when minimising


def _solve_glop(lp: LinearProgram) -> LPSolution:
    from ortools.linear_solver import pywraplp

    solver = pywraplp.Solver.CreateSolver("GLOP")
    if solver is None:  # pragma: no cover - GLOP ships with OR-Tools
        raise RuntimeError("GLOP solver unavailable")
    inf = solver.infinity()

    def b(v: float) -> float:
        return inf if v == INF else (-inf if v == -INF else v)

    cols = [solver.NumVar(b(lo), b(hi), f"x{j}") for j, (lo, hi) in enumerate(zip(lp.col_lo, lp.col_hi, strict=True))]
    cons = []
    for coefs, lo, hi in zip(lp.rows, lp.row_lo, lp.row_hi, strict=True):
        ct = solver.Constraint(b(lo), b(hi))
        for j, a in coefs.items():
            ct.SetCoefficient(cols[j], a)
        cons.append(ct)
    obj = solver.Objective()
    for j, c in enumerate(lp.cost):
        obj.SetCoefficient(cols[j], c)
    obj.SetMinimization()
    code = solver.Solve()
    status = {
        pywraplp.Solver.OPTIMAL: "optimal",
        pywraplp.Solver.INFEASIBLE: "infeasible",
        pywraplp.Solver.UNBOUNDED: "unbounded",
    }.get(code, "error")
    if status != "optimal":
        return LPSolution(status, math.nan, [], [])
    return LPSolution(status, obj.Value(), [v.solution_value() for v in cols], [c.dual_value() for c in cons])


def _solve_highs(lp: LinearProgram) -> LPSolution:
    try:
        import highspy
    except ImportError as exc:  # pragma: no cover - exercised only without the extra
        raise RuntimeError("HiGHS backend needs `pip install flowcast[highs]` (highspy)") from exc

    h = highspy.Highs()  # type: ignore[no-untyped-call]
    h.setOptionValue("output_flag", False)
    model = highspy.HighsLp()
    n, m = len(lp.cost), len(lp.rows)
    model.num_col_, model.num_row_ = n, m
    model.col_cost_ = lp.cost
    model.col_lower_ = lp.col_lo
    model.col_upper_ = [highspy.kHighsInf if v == INF else v for v in lp.col_hi]
    model.row_lower_ = [-highspy.kHighsInf if v == -INF else v for v in lp.row_lo]
    model.row_upper_ = [highspy.kHighsInf if v == INF else v for v in lp.row_hi]
    # Column-wise (CSC) matrix.
    by_col: list[list[tuple[int, float]]] = [[] for _ in range(n)]
    for i, coefs in enumerate(lp.rows):
        for j, a in coefs.items():
            by_col[j].append((i, a))
    start, index, value = [0], [], []
    for entries in by_col:
        for i, a in entries:
            index.append(i)
            value.append(a)
        start.append(len(index))
    model.a_matrix_.format_ = highspy.MatrixFormat.kColwise
    model.a_matrix_.start_ = start
    model.a_matrix_.index_ = index
    model.a_matrix_.value_ = value
    h.passModel(model)
    h.run()
    ms = h.getModelStatus()
    if ms == highspy.HighsModelStatus.kOptimal:
        sol = h.getSolution()
        return LPSolution("optimal", h.getInfo().objective_function_value, list(sol.col_value), list(sol.row_dual))
    status = {
        highspy.HighsModelStatus.kInfeasible: "infeasible",
        highspy.HighsModelStatus.kUnbounded: "unbounded",
    }.get(ms, "error")
    return LPSolution(status, math.nan, [], [])


def solve_lp(lp: LinearProgram, solver: Solver = "glop") -> LPSolution:
    if solver == "glop":
        return _solve_glop(lp)
    if solver == "highs":
        return _solve_highs(lp)
    raise ValueError(f"unknown solver {solver!r}; choose one of {SOLVERS}")


def highs_available() -> bool:
    try:
        import highspy  # noqa: F401
    except ImportError:
        return False
    return True


# ------------------------------------------------------------------- planning model


def optimize_flows(
    network: Network,
    volumes: dict[Commodity, float],
    flex_pool: float = 0.0,
    flex_cost: float = 0.9,
    capacity_overrides: dict[ArcKey, float] | None = None,
    sort_overrides: dict[str, float] | None = None,
    solver: Solver = "glop",
) -> OptimizeResult:
    """Route forecast pieces per (origin, destination, product) through the network at minimum cost.

    Args:
        network: the network to plan on.
        volumes: pieces to move per commodity ``(origin, dest, product)``.
        flex_pool: total flexible overnight-air lift (pieces/day) the optimizer may add across air arcs.
        flex_cost: cost per piece of flexible lift used.
        capacity_overrides: per-arc capacity replacements for what-if analysis.
        sort_overrides: per-hub sort capacity replacements (e.g. a weather-reduced sort).
        solver: ``"glop"`` (OR-Tools) or ``"highs"`` (highspy).
    """
    caps = {k: a.capacity for k, a in network.arcs.items()}
    caps.update(capacity_overrides or {})
    sorts = dict(network.sort_capacity)
    sorts.update(sort_overrides or {})

    lp = LinearProgram()
    path_cols: list[tuple[Commodity, Path, int]] = []
    unserved_cols: list[tuple[str, int]] = []
    arc_terms: dict[ArcKey, list[int]] = {k: [] for k in network.arcs}
    hub_terms: dict[str, list[int]] = {h: [] for h in network.hubs}

    for (o, d, code), vol in volumes.items():
        prod = PRODUCT_BY_CODE[code]
        u = lp.add_col(prod.unserved_penalty)
        unserved_cols.append((code, u))
        coefs = {u: 1.0}
        for p in network.paths(o, d, prod):
            j = lp.add_col(network.path_cost(p))
            path_cols.append(((o, d, code), p, j))
            coefs[j] = 1.0
            for a in p:
                arc_terms[a].append(j)
            for a in p[:-1]:
                hub_terms[a[1]].append(j)
        lp.add_row(coefs, vol, vol)

    air_arcs = [k for k, a in network.arcs.items() if a.mode == "air"]
    flex_cols = {k: lp.add_col(flex_cost) for k in air_arcs}
    cap_rows: dict[ArcKey, int] = {}
    for k, terms in arc_terms.items():
        coefs = dict.fromkeys(terms, 1.0)
        if k in flex_cols:
            coefs[flex_cols[k]] = -1.0
        cap_rows[k] = lp.add_row(coefs, -INF, caps[k])
    sort_rows = {h: lp.add_row(dict.fromkeys(t, 1.0), -INF, sorts[h]) for h, t in hub_terms.items()}
    lp.add_row(dict.fromkeys(flex_cols.values(), 1.0), -INF, max(0.0, flex_pool))

    sol = solve_lp(lp, solver)
    if sol.status != "optimal":
        return OptimizeResult(sol.status, math.nan, math.nan, 0.0, 0.0, 0.0, 0.0, solver=solver)

    x = sol.x
    demand = float(sum(volumes.values()))
    prod_demand: dict[str, float] = {}
    for (_, _, code), v in volumes.items():
        prod_demand[code] = prod_demand.get(code, 0.0) + v
    prod_unserved: dict[str, float] = dict.fromkeys(prod_demand, 0.0)
    for code, j in unserved_cols:
        prod_unserved[code] += x[j]
    prod_cost: dict[str, float] = dict.fromkeys(prod_demand, 0.0)
    arc_prod: dict[ArcKey, dict[str, float]] = {k: {} for k in network.arcs}
    transport = 0.0
    path_flows: dict[str, float] = {}
    for (_, _, code), p, j in path_cols:
        if x[j] > 1e-6:
            c = x[j] * network.path_cost(p)
            transport += c
            prod_cost[code] += c
            key = " ".join(arc_label(a) for a in p)
            path_flows[key] = path_flows.get(key, 0.0) + x[j]
            for a in p:
                arc_prod[a][code] = arc_prod[a].get(code, 0.0) + x[j]

    reports = []
    for k, arc in network.arcs.items():
        flow = sum(x[j] for j in arc_terms[k])
        added = x[flex_cols[k]] if k in flex_cols else 0.0
        cap = caps[k]
        reports.append(
            ArcReport(
                arc=arc.label,
                flow=flow,
                capacity=cap,
                added=added,
                utilization=flow / (cap + added) if cap + added > 0 else 0.0,
                marginal_value=max(0.0, -sol.row_dual[cap_rows[k]]),
                mode=arc.mode,
                by_product=arc_prod[k],
            )
        )
    hubs = []
    for h, row in sort_rows.items():
        thr = sum(x[j] for j in hub_terms[h])
        hubs.append(HubReport(h, thr, sorts[h], thr / sorts[h] if sorts[h] else 0.0, max(0.0, -sol.row_dual[row])))
    unserved = sum(prod_unserved.values())
    return OptimizeResult(
        status=sol.status,
        total_cost=sol.objective,
        transport_cost=transport,
        demand=demand,
        served=demand - unserved,
        unserved=unserved,
        flex_used=sum(x[j] for j in flex_cols.values()),
        arcs=reports,
        hubs=hubs,
        products=[
            ProductReport(c, prod_demand[c], prod_demand[c] - prod_unserved[c], prod_unserved[c], prod_cost[c])
            for c in prod_demand
        ],
        path_flows=path_flows,
        solver=solver,
    )


def what_if_capacity(
    network: Network,
    volumes: dict[Commodity, float],
    arc: ArcKey,
    delta: float,
    **kwargs: Any,
) -> dict[str, Any]:
    """Re-solve with capacity on one arc changed by ``delta`` pieces and report the impact."""
    if arc not in network.arcs:
        raise ValueError(f"unknown arc {arc_label(arc)}")
    base = optimize_flows(network, volumes, **kwargs)
    new_cap = max(0.0, network.arcs[arc].capacity + delta)
    alt = optimize_flows(network, volumes, capacity_overrides={arc: new_cap}, **kwargs)
    return {
        "arc": arc_label(arc),
        "capacity_before": network.arcs[arc].capacity,
        "capacity_after": new_cap,
        "total_cost_before": round(base.total_cost, 2),
        "total_cost_after": round(alt.total_cost, 2),
        "cost_delta": round(alt.total_cost - base.total_cost, 2),
        "unserved_before": round(base.unserved, 1),
        "unserved_after": round(alt.unserved, 1),
    }
