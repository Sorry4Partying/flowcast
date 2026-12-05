"""Offline evaluation suite: agent tool use + optimizer invariants.

Two families of cases:

* **Agent cases** check that, for a planner's question, the agent calls the right tools
  with the right arguments and that the answer is grounded in the tool output. Offline
  they score the rule-based :class:`~flowcast.agent.MockPlanner`; with ``XAI_API_KEY``
  set (``flowcast eval --live``) the *same* cases score Grok, which is the point of the
  harness.
* **Optimizer cases** check mathematical invariants of the LP on the synthetic network:
  demand conservation, arc and hub-sort capacity, flex-pool budget, complementary slackness
  of the reported marginal values, monotonicity under more capacity / more demand, service
  commitments on every candidate path, hub-weather rerouting, and agreement between the
  GLOP and HiGHS backends.

Run with ``flowcast eval`` (exit code 1 on any failure).
"""

from __future__ import annotations

import itertools
import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from .agent import Backend, FlowCastAgent, MockPlanner, make_backend
from .network import Commodity, parse_arc
from .optimize import OptimizeResult, Solver, highs_available, optimize_flows, what_if_capacity
from .products import PRODUCTS
from .tools import PlanningSession

TOL = 1e-6


@dataclass(frozen=True)
class AgentCase:
    id: str
    question: str
    must_call: tuple[str, ...]
    must_not_call: tuple[str, ...] = ()
    expect_args: dict[str, dict[str, Any]] = field(default_factory=dict)  # tool -> subset of args
    answer_contains: tuple[str, ...] = ()


AGENT_CASES: tuple[AgentCase, ...] = (
    AgentCase(
        "forecast-only",
        "Give me the volume forecast for next week.",
        ("forecast_volume",),
        must_not_call=("what_if_capacity",),
        answer_contains=("peak day", "1DA"),
    ),
    AgentCase(
        "network-size",
        "How big is the network? How many hubs and gateways do we have?",
        ("network_summary",),
        must_not_call=("optimize_network",),
        answer_contains=("hubs", "gateways"),
    ),
    AgentCase(
        "what-if-add",
        "What happens to cost if we add 50,000 pieces of capacity on SDF->SEA?",
        ("what_if_capacity",),
        expect_args={"what_if_capacity": {"arc": "SDF->SEA", "delta": 50_000}},
        answer_contains=("SDF->SEA",),
    ),
    AgentCase(
        "what-if-cut",
        "What if ORD->SDF loses 30k pieces of capacity?",
        ("what_if_capacity",),
        expect_args={"what_if_capacity": {"arc": "ORD->SDF", "delta": -30_000}},
        answer_contains=("ORD->SDF",),
    ),
    AgentCase(
        "what-if-ground",
        "What if we cut CVG->IND:ground by 10,000 pieces?",
        ("what_if_capacity",),
        expect_args={"what_if_capacity": {"arc": "CVG->IND:ground", "delta": -10_000}},
        answer_contains=("CVG->IND:ground",),
    ),
    AgentCase(
        "stress-pct",
        "Demand runs 30% hot on the peak day. Can we still serve it?",
        ("optimize_network",),
        expect_args={"optimize_network": {"demand_multiplier": 1.3}},
        answer_contains=("service level",),
    ),
    AgentCase(
        "stress-x",
        "Stress test the plan at 1.5x demand.",
        ("optimize_network",),
        expect_args={"optimize_network": {"demand_multiplier": 1.5}},
        answer_contains=("unserved",),
    ),
    AgentCase(
        "flex-alloc",
        "We have 250,000 pieces of flex lift. Where should it go?",
        ("optimize_network",),
        expect_args={"optimize_network": {"flex_capacity": 250_000}},
        answer_contains=("flex",),
    ),
    AgentCase(
        "hub-weather",
        "A storm hits MEM and its sort capacity is down 40%. What happens to service?",
        ("optimize_network",),
        must_not_call=("what_if_capacity",),
        expect_args={"optimize_network": {"weather_hub": "MEM", "sort_capacity_pct": 60}},
        answer_contains=("Weather at MEM",),
    ),
    AgentCase(
        "playbook-surge",
        "What does the playbook say about surge buffers?",
        ("search_playbook",),
        must_not_call=("what_if_capacity",),
        answer_contains=("surge",),
    ),
    AgentCase(
        "playbook-ground",
        "How should we respond to a saturated ground-assisted leg?",
        ("search_playbook",),
        answer_contains=("ground",),
    ),
    AgentCase(
        "full-plan",
        "Plan next week's peak day and recommend actions.",
        ("forecast_volume", "optimize_network"),
        answer_contains=("Peak plan", "Recommendation"),
    ),
    AgentCase(
        "forecast-quality",
        "Is the forecast more accurate than a naive baseline?",
        ("forecast_volume",),
        answer_contains=("WAPE",),
    ),
    AgentCase(
        "bottleneck-value",
        "Which arc is the biggest bottleneck and what is one more piece of capacity worth?",
        ("optimize_network",),
        answer_contains=("marginal value",),
    ),
)


@dataclass
class CaseResult:
    family: str
    id: str
    passed: bool
    detail: str
    seconds: float


def _args_match(expected: dict[str, Any], actual: dict[str, Any]) -> bool:
    for k, v in expected.items():
        a = actual.get(k)
        if isinstance(v, int | float) and isinstance(a, int | float):
            if abs(float(a) - float(v)) > 1e-6:
                return False
        elif str(a).replace(" ", "") != str(v).replace(" ", ""):
            return False
    return True


def run_agent_case(case: AgentCase, session: PlanningSession, backend: Backend) -> CaseResult:
    t0 = time.perf_counter()
    res = FlowCastAgent(session, backend).run(case.question)
    called = [t["tool"] for t in res.trace]
    problems = [f"missing {t}" for t in case.must_call if t not in called]
    problems += [f"unexpected {t}" for t in case.must_not_call if t in called]
    for tool, exp in case.expect_args.items():
        if not any(t["tool"] == tool and _args_match(exp, t["args"]) for t in res.trace):
            problems.append(f"{tool} never called with {exp}")
    problems += [f"answer lacks {s!r}" for s in case.answer_contains if s.lower() not in res.answer.lower()]
    detail = "; ".join(problems) if problems else "tools: " + ", ".join(dict.fromkeys(called))
    return CaseResult("agent", case.id, not problems, detail, time.perf_counter() - t0)


# ----------------------------------------------------------------- optimizer invariants


def _check_invariants(res: OptimizeResult, flex_pool: float) -> list[str]:
    out = []
    if res.status != "optimal":
        return [f"status {res.status}"]
    if abs(res.served + res.unserved - res.demand) > 1e-6 * max(1.0, res.demand):
        out.append("demand not conserved")
    for a in res.arcs:
        if a.flow > a.capacity + a.added + 1e-3:
            out.append(f"{a.arc} over capacity")
        if a.marginal_value > 1e-4 and a.flow < a.capacity + a.added - 1.0:
            out.append(f"{a.arc} has marginal value but slack (complementary slackness)")
    for h in res.hubs:
        if h.throughput > h.capacity + 1e-3:
            out.append(f"hub {h.hub} over sort capacity")
    if res.flex_used > flex_pool + 1e-3:
        out.append("flex pool exceeded")
    return out


def _optimizer_cases(session: PlanningSession) -> list[tuple[str, Callable[[], list[str]]]]:
    session.ensure_forecast(7)
    _, peak = session.volumes("peak")
    net = session.network

    def scaled(m: float) -> dict[Commodity, float]:
        return {k: v * m for k, v in peak.items()}

    def invariants(mult: float, flex: float, solver: Solver) -> Callable[[], list[str]]:
        return lambda: _check_invariants(optimize_flows(net, scaled(mult), flex_pool=flex, solver=solver), flex)

    def more_flex_never_hurts() -> list[str]:
        costs = [optimize_flows(net, peak, flex_pool=f).total_cost for f in (0, 50_000, 150_000, 300_000)]
        return [] if all(b <= a + TOL for a, b in itertools.pairwise(costs)) else [f"costs {costs}"]

    def more_demand_costs_more() -> list[str]:
        costs = [optimize_flows(net, scaled(m)).total_cost for m in (0.8, 1.0, 1.2, 1.4)]
        return [] if all(b >= a - TOL for a, b in itertools.pairwise(costs)) else [f"costs {costs}"]

    def capacity_add_never_hurts() -> list[str]:
        base = optimize_flows(net, peak)
        out = []
        for b in base.bottlenecks(3):
            w = what_if_capacity(net, peak, parse_arc(b.arc), 5_000)
            if w["cost_delta"] > 1e-3:
                out.append(f"{b.arc}: +5,000 raised cost by {w['cost_delta']}")
        return out

    def dual_predicts_small_change() -> list[str]:
        """For a small capacity increase the cost drop should match the marginal value."""
        base = optimize_flows(net, peak)
        top = base.bottlenecks(1)[0]
        eps = 10.0
        w = what_if_capacity(net, peak, parse_arc(top.arc), eps)
        predicted = -top.marginal_value * eps
        return [] if abs(w["cost_delta"] - predicted) <= 0.5 else [f"{w['cost_delta']} vs {predicted:.3f}"]

    def surge_creates_unserved() -> list[str]:
        r = optimize_flows(net, scaled(1.6))
        return [] if r.unserved > 0 else ["expected unserved volume at 1.6x demand"]

    def commitments_respected() -> list[str]:
        """Every candidate path keeps its service level's time commitment."""
        out = []
        for prod in PRODUCTS:
            for o, d in net.lanes:
                for p in net.paths(o, d, prod):
                    if len(p) - 1 > prod.max_sorts:
                        out.append(f"{prod.code} {o}->{d}: {len(p) - 1} sorts")
                    for a in p:
                        arc = net.arcs[a]
                        if arc.mode not in prod.modes or (arc.mode == "ground" and arc.km > prod.ground_km):
                            out.append(f"{prod.code} {o}->{d} uses {arc.label}")
        return out[:5]

    def weather_reroutes() -> list[str]:
        """Cutting one super-hub's sort pushes volume to the other super-hub and never over the cut."""
        base = optimize_flows(net, peak)
        cut = net.sort_capacity["MEM"] * 0.6
        alt = optimize_flows(net, peak, sort_overrides={"MEM": cut})
        thr = {h.hub: h.throughput for h in base.hubs}
        thr_alt = {h.hub: h.throughput for h in alt.hubs}
        out = []
        if thr_alt["MEM"] > cut + 1e-3:
            out.append("MEM sort above weather capacity")
        if thr_alt["SDF"] < thr["SDF"] - 1e-3:
            out.append("SDF did not absorb any volume")
        if alt.total_cost < base.total_cost - TOL:
            out.append("weather lowered cost")
        return out

    cases: list[tuple[str, Callable[[], list[str]]]] = [
        ("invariants-base-glop", invariants(1.0, 0, "glop")),
        ("invariants-flex300k-glop", invariants(1.0, 300_000, "glop")),
        ("invariants-surge1.4-glop", invariants(1.4, 0, "glop")),
        ("monotone-flex", more_flex_never_hurts),
        ("monotone-demand", more_demand_costs_more),
        ("what-if-add-capacity", capacity_add_never_hurts),
        ("dual-predicts-cost", dual_predicts_small_change),
        ("surge-unserved", surge_creates_unserved),
        ("service-commitments", commitments_respected),
        ("hub-weather-reroutes", weather_reroutes),
    ]
    if highs_available():

        def solvers_agree() -> list[str]:
            out = []
            for m, f in ((1.0, 0), (1.0, 300_000), (1.4, 0)):
                a = optimize_flows(net, scaled(m), flex_pool=f, solver="glop").total_cost
                b = optimize_flows(net, scaled(m), flex_pool=f, solver="highs").total_cost
                if abs(a - b) > 1e-6 * max(1.0, abs(a)):
                    out.append(f"x{m} flex {f}: glop {a:.4f} != highs {b:.4f}")
            return out

        cases += [("invariants-flex300k-highs", invariants(1.0, 300_000, "highs")), ("glop-highs-agree", solvers_agree)]
    return cases


def run_suite(session: PlanningSession | None = None, backend: Backend | None = None) -> list[CaseResult]:
    session = session or PlanningSession.synthetic()
    backend = backend or MockPlanner()
    results = [run_agent_case(c, session, backend) for c in AGENT_CASES]
    for cid, fn in _optimizer_cases(session):
        t0 = time.perf_counter()
        problems = fn()
        results.append(
            CaseResult("optimizer", cid, not problems, "; ".join(problems) or "ok", time.perf_counter() - t0)
        )
    from .evaluation_live import INFO, live_cases

    for family, cid, fn in live_cases(session):
        t0 = time.perf_counter()
        problems = fn()
        detail = "; ".join(problems) or INFO.get(cid, "ok")
        results.append(CaseResult(family, cid, not problems, detail, time.perf_counter() - t0))
    return results


def format_report(results: list[CaseResult], backend_name: str) -> str:
    passed = sum(r.passed for r in results)
    lines = [f"FlowCast eval ({backend_name}): {passed}/{len(results)} passed", ""]
    lines.append(f"{'family':<10} {'case':<27} {'result':<6} detail")
    for r in results:
        lines.append(f"{r.family:<10} {r.id:<27} {'PASS' if r.passed else 'FAIL':<6} {r.detail}")
    return "\n".join(lines)


def main(live: bool = False, json_out: str | None = None) -> int:
    backend = make_backend() if live else MockPlanner()
    results = run_suite(backend=backend)
    print(format_report(results, backend.name))
    if json_out:
        with open(json_out, "w", encoding="utf-8") as fh:
            json.dump({"backend": backend.name, "results": [asdict(r) for r in results]}, fh, indent=2)
    return 0 if all(r.passed for r in results) else 1
