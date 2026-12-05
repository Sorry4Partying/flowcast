"""Capacity-aware flow optimizer (OR-Tools).

Formulation: path-based multi-commodity min-cost flow, solved as an LP with GLOP.

    min  sum_p c_p x_p + sum_a f_a y_a + M * sum_l u_l
    s.t. sum_{p in P(l)} x_p + u_l = demand_l                     for each lane l
         sum_{p ni a} x_p - y_a  <= cap_a                          for each arc a
         sum_a y_a               <= flex_pool                      (rebalancing budget)
         x, y, u >= 0

x_p = volume on path p, u_l = unserved volume on lane l (penalised), y_a = flexible
capacity added to arc a (e.g. extra trailers or sort hours drawn from a shared pool).
Dual values on the arc-capacity rows give the marginal value of one more unit of
capacity on that arc, which is exactly what a planner wants to know when deciding
where to rebalance.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ortools.linear_solver import pywraplp

from .network import ArcKey, Lane, Network


@dataclass
class ArcReport:
    arc: str
    flow: float
    capacity: float
    added: float
    utilization: float
    marginal_value: float  # cost saved per extra unit of capacity (from LP duals)


@dataclass
class OptimizeResult:
    status: str
    total_cost: float
    transport_cost: float
    demand: float
    served: float
    unserved: float
    flex_used: float
    arcs: list[ArcReport] = field(default_factory=list)
    path_flows: dict[str, float] = field(default_factory=dict)

    @property
    def service_level(self) -> float:
        return self.served / self.demand if self.demand else 1.0

    def bottlenecks(self, top: int = 5) -> list[ArcReport]:
        hot = [a for a in self.arcs if a.utilization >= 0.98 or a.marginal_value > 1e-6]
        return sorted(hot, key=lambda a: (-a.marginal_value, -a.utilization))[:top]

    def to_dict(self, top: int = 5) -> dict:
        return {
            "status": self.status,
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


def optimize_flows(
    network: Network,
    lane_volumes: dict[Lane, float],
    flex_pool: float = 0.0,
    flex_cost: float = 1.5,
    unserved_penalty: float = 60.0,
    capacity_overrides: dict[ArcKey, float] | None = None,
) -> OptimizeResult:
    solver = pywraplp.Solver.CreateSolver("GLOP")
    if solver is None:  # pragma: no cover - GLOP ships with OR-Tools
        raise RuntimeError("GLOP solver unavailable")
    inf = solver.infinity()
    caps = {k: a.capacity for k, a in network.arcs.items()}
    if capacity_overrides:
        caps.update(capacity_overrides)

    x: dict[tuple[Lane, int], pywraplp.Variable] = {}
    paths: dict[Lane, list[list[str]]] = {}
    u: dict[Lane, pywraplp.Variable] = {}
    arc_terms: dict[ArcKey, list[pywraplp.Variable]] = {k: [] for k in network.arcs}
    objective = solver.Objective()

    for lane, vol in lane_volumes.items():
        ps = network.paths(*lane)
        paths[lane] = ps
        u[lane] = solver.NumVar(0, inf, f"u_{lane[0]}_{lane[1]}")
        objective.SetCoefficient(u[lane], unserved_penalty)
        row = solver.Constraint(vol, vol, f"dem_{lane[0]}_{lane[1]}")
        row.SetCoefficient(u[lane], 1)
        for i, p in enumerate(ps):
            v = solver.NumVar(0, inf, f"x_{lane[0]}_{lane[1]}_{i}")
            x[(lane, i)] = v
            objective.SetCoefficient(v, network.path_cost(p))
            row.SetCoefficient(v, 1)
            for a, b in zip(p, p[1:], strict=False):
                arc_terms[(a, b)].append(v)

    y = {k: solver.NumVar(0, inf, f"y_{k[0]}_{k[1]}") for k in network.arcs}
    cap_rows = {}
    for k, terms in arc_terms.items():
        row = solver.Constraint(-inf, caps[k], f"cap_{k[0]}_{k[1]}")
        for v in terms:
            row.SetCoefficient(v, 1)
        row.SetCoefficient(y[k], -1)
        objective.SetCoefficient(y[k], flex_cost)
        cap_rows[k] = row
    pool = solver.Constraint(-inf, max(0.0, flex_pool), "flex_pool")
    for v in y.values():
        pool.SetCoefficient(v, 1)
    objective.SetMinimization()

    code = solver.Solve()
    status = {
        pywraplp.Solver.OPTIMAL: "optimal",
        pywraplp.Solver.FEASIBLE: "feasible",
        pywraplp.Solver.INFEASIBLE: "infeasible",
        pywraplp.Solver.UNBOUNDED: "unbounded",
    }.get(code, "error")
    if status not in ("optimal", "feasible"):
        return OptimizeResult(status, float("nan"), float("nan"), 0, 0, 0, 0)

    demand = sum(lane_volumes.values())
    unserved = sum(v.solution_value() for v in u.values())
    transport = 0.0
    path_flows: dict[str, float] = {}
    for (lane, i), v in x.items():
        val = v.solution_value()
        if val > 1e-6:
            p = paths[lane][i]
            transport += val * network.path_cost(p)
            path_flows["-".join(p)] = path_flows.get("-".join(p), 0.0) + val

    reports = []
    for k, arc in network.arcs.items():
        flow = sum(v.solution_value() for v in arc_terms[k])
        added = y[k].solution_value()
        cap = caps[k]
        reports.append(
            ArcReport(
                arc=arc.label,
                flow=flow,
                capacity=cap,
                added=added,
                utilization=flow / (cap + added) if cap + added > 0 else 0.0,
                marginal_value=max(0.0, -cap_rows[k].dual_value()),
            )
        )

    return OptimizeResult(
        status=status,
        total_cost=solver.Objective().Value(),
        transport_cost=transport,
        demand=demand,
        served=demand - unserved,
        unserved=unserved,
        flex_used=sum(v.solution_value() for v in y.values()),
        arcs=reports,
        path_flows=path_flows,
    )


def what_if_capacity(
    network: Network,
    lane_volumes: dict[Lane, float],
    arc: ArcKey,
    delta: float,
    **kwargs,
) -> dict:
    """Re-solve with capacity on one arc changed by `delta` and report the impact."""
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
