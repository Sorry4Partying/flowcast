"""Offline evaluation suite: agent tool use + optimizer invariants.

Two families of cases:

* **Agent cases** check that, for a planner's question, the agent calls the right tools
  with the right arguments and that the answer is grounded in the tool output. Offline
  they score the rule-based :class:`~flowcast.agent.MockPlanner`; with ``XAI_API_KEY``
  set (``flowcast eval --live``) the *same* cases score Grok, which is the point of the
  harness.
* **Optimizer cases** check mathematical invariants of the LP on the synthetic network:
  demand conservation, capacity feasibility, flex-pool budget, complementary slackness of
  the reported marginal values, monotonicity under more capacity / more demand, and
  agreement between the GLOP and HiGHS backends.

Run with ``flowcast eval`` (exit code 1 on any failure).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from .agent import Backend, FlowCastAgent, MockPlanner, make_backend
from .network import Lane
from .optimize import OptimizeResult, Solver, highs_available, optimize_flows, what_if_capacity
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
        answer_contains=("peak day",),
    ),
    AgentCase(
        "network-size",
        "How big is the network? How many hubs do we have?",
        ("network_summary",),
        must_not_call=("optimize_network",),
        answer_contains=("hubs",),
    ),
    AgentCase(
        "what-if-add",
        "What happens to cost if we add 100 units on H1->D1?",
        ("what_if_capacity",),
        expect_args={"what_if_capacity": {"arc": "H1->D1", "delta": 100}},
        answer_contains=("H1->D1",),
    ),
    AgentCase(
        "what-if-cut",
        "What if O3->D2 loses 50 units of capacity?",
        ("what_if_capacity",),
        expect_args={"what_if_capacity": {"arc": "O3->D2", "delta": -50}},
        answer_contains=("O3->D2",),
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
        "We have 250 units of flex capacity. Where should it go?",
        ("optimize_network",),
        expect_args={"optimize_network": {"flex_capacity": 250}},
        answer_contains=("flex",),
    ),
    AgentCase(
        "playbook-surge",
        "What does the playbook say about surge buffers?",
        ("search_playbook",),
        must_not_call=("what_if_capacity",),
        answer_contains=("surge",),
    ),
    AgentCase(
        "playbook-bypass",
        "How should we respond to a saturated direct bypass arc?",
        ("search_playbook",),
        answer_contains=("bypass",),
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
        "Which arc is the biggest bottleneck and what is one more unit of capacity worth?",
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
    if abs(res.served + res.unserved - res.demand) > 1e-4:
        out.append("demand not conserved")
    for a in res.arcs:
        if a.flow > a.capacity + a.added + 1e-4:
            out.append(f"{a.arc} over capacity")
        if a.marginal_value > 1e-4 and a.flow < a.capacity + a.added - 1e-3:
            out.append(f"{a.arc} has marginal value but slack (complementary slackness)")
    if res.flex_used > flex_pool + 1e-4:
        out.append("flex pool exceeded")
    return out


def _optimizer_cases(session: PlanningSession) -> list[tuple[str, Callable[[], list[str]]]]:
    session.ensure_forecast(7)
    _, peak = session.volumes("peak")
    net = session.network

    def scaled(m: float) -> dict[Lane, float]:
        return {k: v * m for k, v in peak.items()}

    def invariants(mult: float, flex: float, solver: Solver) -> Callable[[], list[str]]:
        return lambda: _check_invariants(optimize_flows(net, scaled(mult), flex_pool=flex, solver=solver), flex)

    def more_flex_never_hurts() -> list[str]:
        costs = [optimize_flows(net, peak, flex_pool=f).total_cost for f in (0, 100, 300, 600)]
        return [] if all(b <= a + TOL for a, b in zip(costs, costs[1:], strict=False)) else [f"costs {costs}"]

    def more_demand_costs_more() -> list[str]:
        costs = [optimize_flows(net, scaled(m)).total_cost for m in (0.8, 1.0, 1.2, 1.4)]
        return [] if all(b >= a - TOL for a, b in zip(costs, costs[1:], strict=False)) else [f"costs {costs}"]

    def capacity_add_never_hurts() -> list[str]:
        base = optimize_flows(net, peak)
        out = []
        for b in base.bottlenecks(3):
            src, dst = b.arc.split("->")
            w = what_if_capacity(net, peak, (src, dst), 50)
            if w["cost_delta"] > TOL:
                out.append(f"{b.arc}: +50 raised cost by {w['cost_delta']}")
        return out

    def dual_predicts_small_change() -> list[str]:
        """For a tiny capacity increase the cost drop should match the marginal value."""
        base = optimize_flows(net, peak)
        top = base.bottlenecks(1)[0]
        src, dst = top.arc.split("->")
        eps = 0.5
        w = what_if_capacity(net, peak, (src, dst), eps)
        predicted = -top.marginal_value * eps
        return [] if abs(w["cost_delta"] - predicted) <= 0.05 + 1e-6 else [f"{w['cost_delta']} vs {predicted:.3f}"]

    def surge_creates_unserved() -> list[str]:
        r = optimize_flows(net, scaled(1.6))
        return [] if r.unserved > 0 else ["expected unserved volume at 1.6x demand"]

    cases: list[tuple[str, Callable[[], list[str]]]] = [
        ("invariants-base-glop", invariants(1.0, 0, "glop")),
        ("invariants-flex300-glop", invariants(1.0, 300, "glop")),
        ("invariants-surge1.4-glop", invariants(1.4, 0, "glop")),
        ("monotone-flex", more_flex_never_hurts),
        ("monotone-demand", more_demand_costs_more),
        ("what-if-add-capacity", capacity_add_never_hurts),
        ("dual-predicts-cost", dual_predicts_small_change),
        ("surge-unserved", surge_creates_unserved),
    ]
    if highs_available():

        def solvers_agree() -> list[str]:
            out = []
            for m, f in ((1.0, 0), (1.0, 300), (1.4, 0)):
                a = optimize_flows(net, scaled(m), flex_pool=f, solver="glop").total_cost
                b = optimize_flows(net, scaled(m), flex_pool=f, solver="highs").total_cost
                if abs(a - b) > 1e-6 * max(1.0, abs(a)):
                    out.append(f"x{m} flex {f}: glop {a:.4f} != highs {b:.4f}")
            return out

        cases += [("invariants-flex300-highs", invariants(1.0, 300, "highs")), ("glop-highs-agree", solvers_agree)]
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
    return results


def format_report(results: list[CaseResult], backend_name: str) -> str:
    passed = sum(r.passed for r in results)
    lines = [f"FlowCast eval ({backend_name}): {passed}/{len(results)} passed", ""]
    lines.append(f"{'family':<10} {'case':<26} {'result':<6} detail")
    for r in results:
        lines.append(f"{r.family:<10} {r.id:<26} {'PASS' if r.passed else 'FAIL':<6} {r.detail}")
    return "\n".join(lines)


def main(live: bool = False, json_out: str | None = None) -> int:
    backend = make_backend() if live else MockPlanner()
    results = run_suite(backend=backend)
    print(format_report(results, backend.name))
    if json_out:
        with open(json_out, "w", encoding="utf-8") as fh:
            json.dump({"backend": backend.name, "results": [asdict(r) for r in results]}, fh, indent=2)
    return 0 if all(r.passed for r in results) else 1
