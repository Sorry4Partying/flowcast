"""Capacity-aware flow optimizer.

Formulation: path-based multi-commodity min-cost flow, solved as a linear program.

    min  sum_p c_p x_p + sum_a f y_a + M * sum_l u_l
    s.t. sum_{p in P(l)} x_p + u_l = demand_l                     for each lane l
         sum_{p ni a} x_p - y_a  <= cap_a                          for each arc a
         sum_a y_a               <= flex_pool                      (rebalancing budget)
         x, y, u >= 0

``x_p`` is the volume on path p, ``u_l`` the unserved volume on lane l (penalised) and
``y_a`` the flexible capacity added to arc a (extra trailers or sort hours drawn from a
shared pool). Dual values on the arc-capacity rows give the marginal value of one more
unit of capacity on that arc, which is what a planner needs when deciding where to
rebalance.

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

from .network import ArcKey, Lane, Network

Solver = Literal["glop", "highs"]
SOLVERS: tuple[Solver, ...] = ("glop", "highs")
INF = math.inf


# --------------------------------------------------------------------------- results


@dataclass
class ArcReport:
    """Per-arc outcome of a solve."""

    arc: str
    flow: float
    capacity: float
    added: float
    utilization: float
    marginal_value: float  # cost saved per extra unit of capacity (from LP duals)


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
    path_flows: dict[str, float] = field(default_factory=dict)
    solver: str = "glop"

    @property
    def service_level(self) -> float:
        return self.served / self.demand if self.demand else 1.0

    def bottlenecks(self, top: int = 5) -> list[ArcReport]:
        """Arcs that are full or have positive marginal value, most valuable first."""
        hot = [a for a in self.arcs if a.utilization >= 0.98 or a.marginal_value > 1e-6]
        return sorted(hot, key=lambda a: (-a.marginal_value, -a.utilization))[:top]

    def to_dict(self, top: int = 5) -> dict[str, Any]:
        return {
            "status": self.status,
            "solver": self.solver,
            "total_cost": round(self.total_cost, 2),
            "transport_cost": round(self.transport_cost, 2),
            "demand": round(self.demand, 1),
            "served": round(self.served, 1),
            "unserved": round(self.unserved, 1),
            "service_level": round(self.service_level, 4),
            "flex_capacity_used": round(self.flex_used, 1),
            "bottlenecks": [
                {
                    "arc": a.arc,
                    "utilization": round(a.utilization, 3),
                    "flow": round(a.flow, 1),
                    "capacity": a.capacity,
                    "added_capacity": round(a.added, 1),
                    "marginal_value_per_unit": round(a.marginal_value, 2),
                }
                for a in self.bottlenecks(top)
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
    lane_volumes: dict[Lane, float],
    flex_pool: float = 0.0,
    flex_cost: float = 1.5,
    unserved_penalty: float = 60.0,
    capacity_overrides: dict[ArcKey, float] | None = None,
    solver: Solver = "glop",
) -> OptimizeResult:
    """Route forecast lane volumes through the network at minimum cost.

    Args:
        network: the network to plan on.
        lane_volumes: units to move per (origin, destination) lane.
        flex_pool: total flexible capacity (units/day) the optimizer may add across arcs.
        flex_cost: cost per unit of flexible capacity used.
        unserved_penalty: cost per unit of volume left unserved; keep it above any path cost.
        capacity_overrides: per-arc capacity replacements for what-if analysis.
        solver: ``"glop"`` (OR-Tools) or ``"highs"`` (highspy).
    """
    caps = {k: a.capacity for k, a in network.arcs.items()}
    if capacity_overrides:
        caps.update(capacity_overrides)

    lp = LinearProgram()
    path_cols: list[tuple[list[str], int]] = []
    unserved_cols: list[int] = []
    arc_terms: dict[ArcKey, list[int]] = {k: [] for k in network.arcs}

    for (o, d), vol in lane_volumes.items():
        u = lp.add_col(unserved_penalty)
        unserved_cols.append(u)
        coefs = {u: 1.0}
        for p in network.paths(o, d):
            j = lp.add_col(network.path_cost(p))
            path_cols.append((p, j))
            coefs[j] = 1.0
            for a, b in zip(p, p[1:], strict=False):
                arc_terms[(a, b)].append(j)
        lp.add_row(coefs, vol, vol)

    flex_cols = {k: lp.add_col(flex_cost) for k in network.arcs}
    cap_rows: dict[ArcKey, int] = {}
    for k, terms in arc_terms.items():
        coefs = dict.fromkeys(terms, 1.0)
        coefs[flex_cols[k]] = -1.0
        cap_rows[k] = lp.add_row(coefs, -INF, caps[k])
    lp.add_row(dict.fromkeys(flex_cols.values(), 1.0), -INF, max(0.0, flex_pool))

    sol = solve_lp(lp, solver)
    if sol.status != "optimal":
        return OptimizeResult(sol.status, math.nan, math.nan, 0.0, 0.0, 0.0, 0.0, solver=solver)

    x = sol.x
    demand = float(sum(lane_volumes.values()))
    unserved = sum(x[j] for j in unserved_cols)
    transport = 0.0
    path_flows: dict[str, float] = {}
    for p, j in path_cols:
        if x[j] > 1e-6:
            transport += x[j] * network.path_cost(p)
            key = "-".join(p)
            path_flows[key] = path_flows.get(key, 0.0) + x[j]

    reports = []
    for k, arc in network.arcs.items():
        flow = sum(x[j] for j in arc_terms[k])
        added = x[flex_cols[k]]
        cap = caps[k]
        reports.append(
            ArcReport(
                arc=arc.label,
                flow=flow,
                capacity=cap,
                added=added,
                utilization=flow / (cap + added) if cap + added > 0 else 0.0,
                marginal_value=max(0.0, -sol.row_dual[cap_rows[k]]),
            )
        )

    return OptimizeResult(
        status=sol.status,
        total_cost=sol.objective,
        transport_cost=transport,
        demand=demand,
        served=demand - unserved,
        unserved=unserved,
        flex_used=sum(x[j] for j in flex_cols.values()),
        arcs=reports,
        path_flows=path_flows,
        solver=solver,
    )


def what_if_capacity(
    network: Network,
    lane_volumes: dict[Lane, float],
    arc: ArcKey,
    delta: float,
    **kwargs: Any,
) -> dict[str, Any]:
    """Re-solve with capacity on one arc changed by ``delta`` and report the impact."""
    if arc not in network.arcs:
        raise ValueError(f"unknown arc {arc[0]}->{arc[1]}")
    base = optimize_flows(network, lane_volumes, **kwargs)
    new_cap = max(0.0, network.arcs[arc].capacity + delta)
    alt = optimize_flows(network, lane_volumes, capacity_overrides={arc: new_cap}, **kwargs)
    return {
        "arc": f"{arc[0]}->{arc[1]}",
        "capacity_before": network.arcs[arc].capacity,
        "capacity_after": new_cap,
        "total_cost_before": round(base.total_cost, 2),
        "total_cost_after": round(alt.total_cost, 2),
        "cost_delta": round(alt.total_cost - base.total_cost, 2),
        "unserved_before": round(base.unserved, 1),
        "unserved_after": round(alt.unserved, 1),
    }
