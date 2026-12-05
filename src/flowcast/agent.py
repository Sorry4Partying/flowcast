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
import uuid
from dataclasses import dataclass, field
from typing import Protocol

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
    arguments: dict


@dataclass
class Reply:
    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)


class Backend(Protocol):
    name: str

    def chat(self, messages: list[dict], tools: list[dict]) -> Reply: ...


class XAIBackend:
    """Grok via the OpenAI-compatible xAI endpoint."""

    def __init__(self, api_key: str, model: str | None = None, base_url: str = XAI_BASE_URL):
        from openai import OpenAI

        self.client = OpenAI(api_key=api_key, base_url=base_url)
        self.model = model or os.getenv("XAI_MODEL", DEFAULT_MODEL)
        self.name = f"xai:{self.model}"

    def chat(self, messages: list[dict], tools: list[dict]) -> Reply:
        resp = self.client.chat.completions.create(
            model=self.model, messages=messages, tools=tools, tool_choice="auto", temperature=0.2
        )
        msg = resp.choices[0].message
        calls = [
            ToolCall(c.id, c.function.name, json.loads(c.function.arguments or "{}"))
            for c in (msg.tool_calls or [])
        ]
        return Reply(msg.content, calls)


class MockPlanner:
    """Deterministic offline stand-in for Grok.

    It walks the same plan a planner would (summary -> forecast -> plan -> what-if on
    the top bottleneck -> playbook) and composes the answer from the tool results.
    It exists so CI and first-time users can see the full loop without an API key.
    """

    name = "mock"

    def __init__(self, flex_capacity: float = 300.0):
        self.flex = flex_capacity

    @staticmethod
    def _results(messages: list[dict]) -> dict[str, list[dict]]:
        names = {}
        for m in messages:
            for c in m.get("tool_calls") or []:
                names[c["id"]] = c["function"]["name"]
        out: dict[str, list[dict]] = {}
        for m in messages:
            if m.get("role") == "tool":
                out.setdefault(names.get(m["tool_call_id"], "?"), []).append(json.loads(m["content"]))
        return out

    @staticmethod
    def _call(name: str, **args) -> ToolCall:
        return ToolCall(f"call_{uuid.uuid4().hex[:8]}", name, args)

    def chat(self, messages: list[dict], tools: list[dict]) -> Reply:
        r = self._results(messages)
        if "forecast_volume" not in r:
            return Reply(None, [self._call("network_summary"), self._call("forecast_volume", horizon_days=7)])
        if "optimize_network" not in r:
            return Reply(None, [self._call("optimize_network", day="peak", flex_capacity=0)])
        base = r["optimize_network"][0]
        if len(r["optimize_network"]) == 1:
            calls = [self._call("optimize_network", day="peak", flex_capacity=self.flex)]
            if base["bottlenecks"]:
                calls.append(self._call("what_if_capacity", arc=base["bottlenecks"][0]["arc"], delta=100))
            calls.append(self._call("search_playbook", query="rebalance capacity bottleneck marginal value"))
            return Reply(None, calls)
        return Reply(self._compose(r), [])

    def _compose(self, r: dict[str, list[dict]]) -> str:
        net = r["network_summary"][0]
        fc = r["forecast_volume"][0]
        base, flex = r["optimize_network"][0], r["optimize_network"][1]
        wape = fc.get("backtest_wape", {})
        lines = [
            f"Network: {net['origins']} origins, {net['hubs']} hubs, {net['destinations']} destinations, "
            f"{net['arcs']} arcs (synthetic data).",
            f"Forecast: peak day is {fc['peak_day']['date']} at "
            f"{max(fc['daily_totals'].values()):,.0f} units.",
        ]
        if wape:
            lines.append(
                f"Forecast quality: backtest WAPE {wape['holt_winters']:.1%} (Holt-Winters) vs "
                f"{wape['seasonal_naive']:.1%} (seasonal naive)."
            )
        lines.append(
            f"Peak plan: cost {base['total_cost']:,.0f}, service level {base['service_level']:.1%}, "
            f"{len(base['bottlenecks'])} binding arcs."
        )
        for b in base["bottlenecks"][:3]:
            lines.append(
                f"  - {b['arc']}: {b['utilization']:.0%} utilised, marginal value "
                f"{b['marginal_value_per_unit']:.2f}/unit"
            )
        saved = base["total_cost"] - flex["total_cost"]
        lines.append(
            f"Rebalancing {flex['flex_capacity_pool']:.0f} flex units: optimizer uses "
            f"{flex['flex_capacity_used']:.0f}, net saving {saved:,.0f} per day after flex cost."
        )
        if r.get("what_if_capacity"):
            w = r["what_if_capacity"][0]
            lines.append(
                f"What-if: +{w['capacity_after'] - w['capacity_before']:.0f} on {w['arc']} changes cost by "
                f"{w['cost_delta']:,.0f}."
            )
        if r.get("search_playbook") and r["search_playbook"][0]["results"]:
            top = r["search_playbook"][0]["results"][0]
            lines.append(f"Playbook ({top['doc']} / {top['section']}): {top['text'][:160]}...")
        lines.append("Recommendation: allocate flex capacity to the top-marginal-value arcs above; "
                     "reroute rather than add capacity where marginal value is below flex cost.")
        return "\n".join(lines)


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
    trace: list[dict]


class FlowCastAgent:
    def __init__(self, session: PlanningSession, backend: Backend | None = None, max_steps: int = 8):
        self.session = session
        self.tools: dict[str, Tool] = build_tools(session)
        self.backend = backend or make_backend()
        self.max_steps = max_steps

    def run(self, question: str) -> AgentResult:
        messages: list[dict] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": question},
        ]
        specs = openai_tool_specs(self.tools)
        trace: list[dict] = []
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
                messages.append(
                    {"role": "tool", "tool_call_id": c.id, "content": json.dumps(result, default=str)}
                )
        return AgentResult("Stopped: step limit reached.", self.backend.name, self.max_steps, trace)
