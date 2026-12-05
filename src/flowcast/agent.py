"""Grok planning agent.

A small, explicit tool-calling loop on the xAI API (OpenAI-compatible endpoint
``https://api.x.ai/v1``). Grok decides which planning tools to call, reads their
JSON results and writes the recommendation. When ``XAI_API_KEY`` is not set the
agent swaps in a deterministic ``MockPlanner`` that follows the same protocol, so
the demo and the test-suite run fully offline.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

from .tools import PlanningSession, Tool, build_tools, call_tool, openai_tool_specs

XAI_BASE_URL = "https://api.x.ai/v1"
DEFAULT_MODEL = "grok-4.7"

SYSTEM_PROMPT = """You are FlowCast, a logistics network-planning copilot.
You have tools to summarise the network, forecast lane volume, solve the capacity-
constrained flow plan, run what-if capacity changes and search the planning playbook.
Always ground numbers in tool results; never invent figures. Work like a planner:
forecast first, plan against the peak day, read bottlenecks by marginal value, check
the playbook, then recommend concrete actions with their cost and service impact.
All data in this environment is synthetic. Be concise and use short bullet points."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class Reply:
    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)


class Backend(Protocol):
    name: str

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Reply: ...


class XAIBackend:
    """Grok via the OpenAI-compatible xAI endpoint."""

    def __init__(self, api_key: str, model: str | None = None, base_url: str = XAI_BASE_URL):
        from openai import OpenAI

        self.client = OpenAI(api_key=api_key, base_url=base_url)
        self.model: str = model or os.getenv("XAI_MODEL") or DEFAULT_MODEL
        self.name = f"xai:{self.model}"

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Reply:
        # Messages/tools are plain dicts in OpenAI chat format; the SDK's TypedDict overloads are stricter.
        resp = self.client.chat.completions.create(  # type: ignore[call-overload]
            model=self.model,
            messages=messages,
            tools=tools,
            tool_choice="auto",
            temperature=0.2,
        )
        msg = resp.choices[0].message
        calls = [
            ToolCall(c.id, c.function.name, json.loads(c.function.arguments or "{}")) for c in (msg.tool_calls or [])
        ]
        return Reply(msg.content, calls)


_ARC = re.compile(r"\b([A-Z]\d+)\s*->\s*([A-Z]\d+)\b")
_NUM = r"(\d+(?:\.\d+)?)"


@dataclass(frozen=True)
class Intent:
    """What the offline planner understood from the question."""

    summary: bool = False
    forecast: bool = False
    plan: bool = False
    flex: float | None = None
    multiplier: float | None = None
    what_if: tuple[str, float] | None = None
    playbook: str | None = None


def parse_intent(question: str) -> Intent:
    """Rule-based intent parser used by :class:`MockPlanner`.

    Deliberately simple and transparent: it exists so the agent loop, the tools and the
    eval harness can run offline. With ``XAI_API_KEY`` set, Grok makes these decisions.
    """
    q = question.lower()
    arc = _ARC.search(question)
    what_if = None
    if arc:
        m = re.search(_NUM, question[arc.end() :]) or re.search(_NUM, question[: arc.start()])
        if m:
            negative = re.search(r"\b(lose|loses|losing|cut|remove|reduce|drop|minus)\b|-\s*\d", q)
            delta = float(m.group(1)) * (-1 if negative else 1)
            what_if = (f"{arc.group(1)}->{arc.group(2)}", delta)

    multiplier = None
    if re.search(r"surge|stress|hot|spike|heavier|higher demand|demand (?:up|increase)", q) or re.search(
        r"\d(?:\.\d+)?\s*x\b|\bx\s*\d", q
    ):
        pct = re.search(_NUM + r"\s*%", q)
        mult = re.search(_NUM + r"\s*x\b", q) or re.search(r"\bx\s*" + _NUM, q)
        if pct:
            multiplier = 1 + float(pct.group(1)) / 100
        elif mult:
            multiplier = float(mult.group(1))
        else:
            multiplier = 1.25

    flex = None
    if re.search(r"flex|rebalanc|extra capacity|spare capacity", q):
        m = re.search(_NUM + r"\s*(?:units?|unit-days?)?\s*(?:of\s*)?(?:flex|extra|spare)", q)
        flex = float(m.group(1)) if m else 300.0

    playbook = question if re.search(r"playbook|guidance|best practice|how should|policy|rule of thumb", q) else None
    if playbook and multiplier is not None and not re.search(_NUM + r"\s*(?:%|x\b)", q):
        multiplier = None  # "what does the playbook say about surges" is a lookup, not a stress test
    summary = bool(re.search(r"how (?:big|large)|how many (?:hubs|nodes|lanes|arcs)|network (?:size|summary)", q))
    forecast = bool(re.search(r"forecast|volume|peak day|next week|baseline|wape|accura", q))
    plan = bool(re.search(r"plan|optimi|bottleneck|capacity|route|serve|marginal|recommend|cost", q))
    if not any([summary, forecast, plan, flex, multiplier, what_if, playbook]):
        summary = forecast = plan = True  # open question: run the full planning workflow
    return Intent(summary, forecast, plan, flex, multiplier, what_if, playbook)


class MockPlanner:
    """Deterministic offline stand-in for Grok.

    It parses the question with :func:`parse_intent`, calls the matching tools over two
    rounds (context first, then optimisation), and composes an answer strictly from the
    tool results. It speaks the same protocol as :class:`XAIBackend`, so the agent loop,
    CI and the eval suite exercise the real tool path without an API key.
    """

    name = "mock"

    @staticmethod
    def _results(messages: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
        names: dict[str, str] = {}
        for m in messages:
            for c in m.get("tool_calls") or []:
                names[c["id"]] = c["function"]["name"]
        out: dict[str, list[dict[str, Any]]] = {}
        for m in messages:
            if m.get("role") == "tool":
                out.setdefault(names.get(m["tool_call_id"], "?"), []).append(json.loads(m["content"]))
        return out

    @staticmethod
    def _call(name: str, **args: Any) -> ToolCall:
        return ToolCall(f"call_{uuid.uuid4().hex[:8]}", name, args)

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Reply:
        question = next(m["content"] for m in messages if m["role"] == "user")
        intent = parse_intent(question)
        done = self._results(messages)
        rounds = sum(1 for m in messages if m.get("role") == "assistant")

        if rounds == 0:
            calls = []
            if intent.summary:
                calls.append(self._call("network_summary"))
            if intent.forecast or intent.plan or intent.flex is not None or intent.multiplier:
                calls.append(self._call("forecast_volume", horizon_days=7))
            if intent.playbook:
                calls.append(self._call("search_playbook", query=intent.playbook))
            if intent.what_if:
                arc, delta = intent.what_if
                calls.append(self._call("what_if_capacity", arc=arc, delta=delta))
            if calls:
                return Reply(None, calls)
        if rounds <= 1:
            calls = []
            if intent.plan or intent.flex is not None:
                calls.append(self._call("optimize_network", day="peak", flex_capacity=0))
            if intent.flex is not None:
                calls.append(self._call("optimize_network", day="peak", flex_capacity=intent.flex))
            if intent.multiplier:
                calls.append(self._call("optimize_network", day="peak", demand_multiplier=intent.multiplier))
            if intent.plan and not intent.playbook and "search_playbook" not in done:
                calls.append(self._call("search_playbook", query="rebalance capacity bottleneck marginal value"))
            if calls:
                return Reply(None, calls)
        return Reply(self._compose(done), [])

    @staticmethod
    def _compose(r: dict[str, list[dict[str, Any]]]) -> str:
        lines: list[str] = []
        if "network_summary" in r:
            n = r["network_summary"][0]
            lines.append(
                f"Network: {n['origins']} origins, {n['hubs']} hubs, {n['destinations']} destinations, "
                f"{n['arcs']} arcs, {n['lanes']} lanes (synthetic data)."
            )
        if "forecast_volume" in r:
            fc = r["forecast_volume"][0]
            lines.append(
                f"Forecast: peak day is {fc['peak_day']['date']} at {max(fc['daily_totals'].values()):,.0f} units."
            )
            w = fc.get("backtest_wape") or {}
            if w:
                lines.append(
                    f"Forecast quality: backtest WAPE {w['holt_winters']:.1%} (Holt-Winters) vs "
                    f"{w['seasonal_naive']:.1%} (seasonal naive)."
                )
        plans = r.get("optimize_network", [])
        base = next((p for p in plans if p["flex_capacity_pool"] == 0 and p["demand_multiplier"] == 1), None)
        if base:
            lines.append(
                f"Peak plan: cost {base['total_cost']:,.0f}, service level {base['service_level']:.1%}, "
                f"{len(base['bottlenecks'])} binding arcs."
            )
            for b in base["bottlenecks"][:3]:
                lines.append(
                    f"  - {b['arc']}: {b['utilization']:.0%} utilised, marginal value "
                    f"{b['marginal_value_per_unit']:.2f}/unit"
                )
        for p in plans:
            if p["flex_capacity_pool"] > 0 and base:
                lines.append(
                    f"Rebalancing {p['flex_capacity_pool']:.0f} flex units: optimizer uses "
                    f"{p['flex_capacity_used']:.0f}, net saving {base['total_cost'] - p['total_cost']:,.0f} "
                    "per day after flex cost."
                )
            if p["demand_multiplier"] != 1:
                lines.append(
                    f"Stress test at {p['demand_multiplier']:.2f}x demand: cost {p['total_cost']:,.0f}, "
                    f"service level {p['service_level']:.1%}, unserved {p['unserved']:,.1f} units."
                )
        for w in r.get("what_if_capacity", []):
            if "error" in w:
                lines.append(f"What-if failed: {w['error']}")
                continue
            lines.append(
                f"What-if: {w['arc']} capacity {w['capacity_before']:.0f} -> {w['capacity_after']:.0f} "
                f"changes daily cost by {w['cost_delta']:+,.0f} (unserved {w['unserved_before']:.1f} -> "
                f"{w['unserved_after']:.1f})."
            )
        for pb in r.get("search_playbook", []):
            if pb.get("results"):
                top = pb["results"][0]
                lines.append(f"Playbook ({top['doc']} / {top['section']}): {top['text']}")
        if base and base["bottlenecks"]:
            lines.append(
                "Recommendation: put flexible capacity on the highest-marginal-value arcs first; reroute "
                "instead of adding capacity where marginal value is below the flex cost."
            )
        return "\n".join(lines) if lines else "No tool results to report."


def make_backend(model: str | None = None) -> Backend:
    key = os.getenv("XAI_API_KEY")
    if key:
        return XAIBackend(key, model)
    return MockPlanner()


@dataclass
class AgentResult:
    answer: str
    backend: str
    steps: int
    trace: list[dict[str, Any]]


class FlowCastAgent:
    def __init__(self, session: PlanningSession, backend: Backend | None = None, max_steps: int = 8):
        self.session = session
        self.tools: dict[str, Tool] = build_tools(session)
        self.backend = backend or make_backend()
        self.max_steps = max_steps

    def run(self, question: str) -> AgentResult:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": question},
        ]
        specs = openai_tool_specs(self.tools)
        trace: list[dict[str, Any]] = []
        for step in range(1, self.max_steps + 1):
            reply = self.backend.chat(messages, specs)
            if not reply.tool_calls:
                return AgentResult(reply.content or "", self.backend.name, step, trace)
            messages.append(
                {
                    "role": "assistant",
                    "content": reply.content,
                    "tool_calls": [
                        {
                            "id": c.id,
                            "type": "function",
                            "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
                        }
                        for c in reply.tool_calls
                    ],
                }
            )
            for c in reply.tool_calls:
                result = call_tool(self.tools, c.name, c.arguments)
                trace.append({"step": step, "tool": c.name, "args": c.arguments})
                messages.append({"role": "tool", "tool_call_id": c.id, "content": json.dumps(result, default=str)})
        return AgentResult("Stopped: step limit reached.", self.backend.name, self.max_steps, trace)
