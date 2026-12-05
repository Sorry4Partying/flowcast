"""Tool layer shared by the Grok agent and the MCP server.

Each tool has a name, a description and a JSON Schema for its arguments, so the
same registry is exposed as OpenAI-style function tools (xAI API) and as MCP
tools (`tools/list`, `tools/call`). Tools are pure Python over a `PlanningSession`
and always return JSON-serialisable dicts.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from .demand import generate_demand
from .forecast import NetworkForecast, forecast_network
from .network import Lane, Network, generate_network
from .optimize import OptimizeResult, Solver, optimize_flows, what_if_capacity
from .rag import KnowledgeBase


@dataclass
class PlanningSession:
    """Holds the network, demand history and the latest forecast / plan."""

    network: Network
    demand: pd.DataFrame
    kb: KnowledgeBase = field(default_factory=KnowledgeBase)
    forecast: NetworkForecast | None = None
    plan: OptimizeResult | None = None
    plan_day: int | None = None
    backtest_folds: int = 3
    solver: Solver = "glop"

    @classmethod
    def synthetic(cls, seed: int = 7, days: int = 120, **kw: Any) -> PlanningSession:
        net = generate_network(seed=seed)
        return cls(network=net, demand=generate_demand(net, days=days, seed=seed + 4), **kw)

    def ensure_forecast(self, horizon: int = 7) -> NetworkForecast:
        if self.forecast is None or self.forecast.horizon != horizon:
            self.forecast = forecast_network(
                self.demand, self.network.lanes, horizon, backtest_folds=self.backtest_folds
            )
        return self.forecast

    def volumes(self, day: int | str = "peak", multiplier: float = 1.0) -> tuple[int, dict[Lane, float]]:
        fc = self.ensure_forecast(self.forecast.horizon if self.forecast else 7)
        idx = fc.peak_day_index() if day == "peak" else int(day)
        idx = max(0, min(idx, fc.horizon - 1))
        return idx, {k: v * multiplier for k, v in fc.lane_volumes(idx).items()}


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    fn: Callable[..., dict[str, Any]]


def _parse_arc(label: str) -> tuple[str, str]:
    a, _, b = label.replace(" ", "").partition("->")
    if not a or not b:
        raise ValueError(f"arc must look like 'H1->D3', got {label!r}")
    return a, b


def build_tools(session: PlanningSession) -> dict[str, Tool]:
    def network_summary() -> dict[str, Any]:
        hist = session.demand.groupby("date")["volume"].sum()
        return {
            **session.network.summary(),
            "history_days": int(hist.size),
            "avg_daily_volume_last_28d": round(float(hist.tail(28).mean()), 1),
            "data": "synthetic",
        }

    def forecast_volume(horizon_days: int = 7, top_lanes: int = 5) -> dict[str, Any]:
        fc = session.ensure_forecast(int(horizon_days))
        totals = fc.daily_totals()
        peak = fc.peak_day_index()
        lane_tot = sorted(
            ((f"{o}->{d}", float(v.sum())) for (o, d), v in fc.by_lane.items()),
            key=lambda x: -x[1],
        )[: int(top_lanes)]
        return {
            "horizon_days": fc.horizon,
            "daily_totals": {
                d.strftime("%Y-%m-%d (%a)"): round(float(v), 1) for d, v in zip(fc.dates, totals, strict=True)
            },
            "peak_day": {"index": peak, "date": fc.dates[peak].strftime("%Y-%m-%d (%a)")},
            "top_lanes": [{"lane": lane, "volume": round(v, 1)} for lane, v in lane_tot],
            "backtest_wape": {k: round(v, 4) for k, v in fc.backtest_wape.items()},
            "methods": dict(Counter(fc.methods.values())),
        }

    def optimize_network(
        day: int | str = "peak", flex_capacity: float = 0.0, demand_multiplier: float = 1.0
    ) -> dict[str, Any]:
        idx, vols = session.volumes(day, float(demand_multiplier))
        res = optimize_flows(session.network, vols, flex_pool=float(flex_capacity), solver=session.solver)
        session.plan, session.plan_day = res, idx
        assert session.forecast is not None
        return {
            "day": session.forecast.dates[idx].strftime("%Y-%m-%d (%a)"),
            "flex_capacity_pool": float(flex_capacity),
            "demand_multiplier": float(demand_multiplier),
            **res.to_dict(),
        }

    def what_if(arc: str, delta: float, day: int | str = "peak") -> dict[str, Any]:
        _, vols = session.volumes(day)
        return what_if_capacity(session.network, vols, _parse_arc(arc), float(delta), solver=session.solver)

    def search_playbook(query: str, k: int = 3) -> dict[str, Any]:
        hits = session.kb.search(query, int(k))
        return {
            "query": query,
            "results": [{"doc": p.doc, "section": p.heading, "score": round(s, 3), "text": p.text} for s, p in hits],
        }

    specs = [
        Tool(
            "network_summary",
            "Describe the logistics network: node counts, arcs, lanes and recent volume.",
            {"type": "object", "properties": {}, "additionalProperties": False},
            network_summary,
        ),
        Tool(
            "forecast_volume",
            "Forecast lane-level volume for the next N days (Holt-Winters with a "
            "seasonal-naive fallback). Returns daily totals, the peak day, top lanes "
            "and backtest WAPE versus seasonal naive.",
            {
                "type": "object",
                "properties": {
                    "horizon_days": {"type": "integer", "minimum": 1, "maximum": 28, "default": 7},
                    "top_lanes": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
                },
                "additionalProperties": False,
            },
            forecast_volume,
        ),
        Tool(
            "optimize_network",
            "Solve the capacity-constrained min-cost flow for one forecast day. Optionally "
            "allocate a pool of flexible capacity and stress-test with a demand multiplier. "
            "Returns cost, service level and bottleneck arcs ranked by marginal value.",
            {
                "type": "object",
                "properties": {
                    "day": {
                        "description": "'peak' or a 0-based day index into the forecast horizon",
                        "anyOf": [{"type": "integer", "minimum": 0}, {"type": "string", "enum": ["peak"]}],
                        "default": "peak",
                    },
                    "flex_capacity": {"type": "number", "minimum": 0, "default": 0},
                    "demand_multiplier": {"type": "number", "minimum": 0.1, "maximum": 3, "default": 1},
                },
                "additionalProperties": False,
            },
            optimize_network,
        ),
        Tool(
            "what_if_capacity",
            "Re-solve with capacity on one arc changed by `delta` units/day and report the "
            "cost and service impact. Arc format: 'H1->D3'.",
            {
                "type": "object",
                "properties": {
                    "arc": {"type": "string"},
                    "delta": {"type": "number"},
                    "day": {
                        "anyOf": [{"type": "integer", "minimum": 0}, {"type": "string", "enum": ["peak"]}],
                        "default": "peak",
                    },
                },
                "required": ["arc", "delta"],
                "additionalProperties": False,
            },
            what_if,
        ),
        Tool(
            "search_playbook",
            "Retrieve relevant guidance from the planning knowledge base (RAG).",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "k": {"type": "integer", "minimum": 1, "maximum": 8, "default": 3},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            search_playbook,
        ),
    ]
    return {t.name: t for t in specs}


def openai_tool_specs(tools: dict[str, Tool]) -> list[dict[str, Any]]:
    return [
        {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
        for t in tools.values()
    ]


def mcp_tool_specs(tools: dict[str, Tool]) -> list[dict[str, Any]]:
    return [{"name": t.name, "description": t.description, "inputSchema": t.parameters} for t in tools.values()]


def call_tool(tools: dict[str, Tool], name: str, args: dict[str, Any] | None) -> dict[str, Any]:
    if name not in tools:
        return {"error": f"unknown tool {name!r}", "available": sorted(tools)}
    try:
        return tools[name].fn(**(args or {}))
    except Exception as exc:  # noqa: BLE001 - errors go back to the model as data
        return {"error": f"{type(exc).__name__}: {exc}"}
