"""Tool layer shared by the Grok agent and the MCP server.

Each tool has a name, a description and a JSON Schema for its arguments, so the
same registry is exposed as OpenAI-style function tools (xAI API) and as MCP
tools (`tools/list`, `tools/call`). Tools are pure Python over a `PlanningSession`
and always return JSON-serialisable dicts.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .demand import DemandHistory, generate_demand
from .forecast import NetworkForecast, forecast_network
from .network import Commodity, Network, generate_network, parse_arc
from .optimize import OptimizeResult, Solver, optimize_flows, what_if_capacity
from .rag import KnowledgeBase


@dataclass
class PlanningSession:
    """Holds the network, demand history and the latest forecast / plan."""

    network: Network
    demand: DemandHistory
    kb: KnowledgeBase = field(default_factory=KnowledgeBase)
    forecast: NetworkForecast | None = None
    plan: OptimizeResult | None = None
    plan_day: int | None = None
    backtest_folds: int = 6
    solver: Solver = "glop"

    @classmethod
    def synthetic(cls, seed: int = 7, days: int = 182, **kw: Any) -> PlanningSession:
        net = generate_network(seed=seed)
        return cls(network=net, demand=generate_demand(net, days=days, seed=seed + 4), **kw)

    def ensure_forecast(self, horizon: int = 7) -> NetworkForecast:
        if self.forecast is None or self.forecast.horizon != horizon:
            self.forecast = forecast_network(self.demand, horizon, backtest_folds=self.backtest_folds)
        return self.forecast

    def volumes(self, day: int | str = "peak", multiplier: float = 1.0) -> tuple[int, dict[Commodity, float]]:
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


def build_tools(session: PlanningSession) -> dict[str, Tool]:
    def network_summary() -> dict[str, Any]:
        nat = session.demand.national_frame()
        return {
            **session.network.summary(),
            "history_days": int(len(nat)),
            "avg_daily_pieces_last_28d": {c: round(float(v)) for c, v in nat.tail(28).mean().items()},
            "units": "pieces",
            "data": "synthetic",
        }

    def forecast_volume(horizon_days: int = 7, top_lanes: int = 5) -> dict[str, Any]:
        fc = session.ensure_forecast(int(horizon_days))
        totals = fc.daily_totals()
        peak = fc.peak_day_index()
        lane_vol: dict[str, float] = {}
        for (o, d, _), v in fc.lane_volumes(peak).items():
            lane_vol[f"{o}->{d}"] = lane_vol.get(f"{o}->{d}", 0.0) + v
        top = sorted(lane_vol.items(), key=lambda x: -x[1])[: int(top_lanes)]
        return {
            "horizon_days": fc.horizon,
            "units": "pieces",
            "daily_totals": {
                d.strftime("%Y-%m-%d (%a)"): round(float(v)) for d, v in zip(fc.dates, totals, strict=True)
            },
            "by_product": {
                pf.product.code: {
                    "name": pf.product.name,
                    "daily": [round(float(v)) for v in pf.values],
                    "method": pf.method,
                    "backtest_wape": {k: round(v, 4) for k, v in pf.backtest_wape.items()},
                    "band_q80_q95": [
                        round(pf.band.get("q80", float("nan")), 4),
                        round(pf.band.get("q95", float("nan")), 4),
                    ],
                }
                for pf in fc.products
            },
            "peak_day": {"index": peak, "date": fc.dates[peak].strftime("%Y-%m-%d (%a)")},
            "top_lanes_on_peak_day": [{"lane": lane, "pieces": round(v)} for lane, v in top],
            "backtest_wape": {k: round(v, 4) for k, v in fc.backtest_wape.items()},
            "data": "synthetic",
        }

    def optimize_network(
        day: int | str = "peak",
        flex_capacity: float = 0.0,
        demand_multiplier: float = 1.0,
        weather_hub: str | None = None,
        sort_capacity_pct: float = 100.0,
    ) -> dict[str, Any]:
        idx, vols = session.volumes(day, float(demand_multiplier))
        sort_overrides = None
        if weather_hub:
            hub = weather_hub.upper()
            if hub not in session.network.sort_capacity:
                raise ValueError(f"unknown hub {weather_hub!r}; hubs are {session.network.hubs}")
            sort_overrides = {hub: session.network.sort_capacity[hub] * float(sort_capacity_pct) / 100}
        res = optimize_flows(
            session.network, vols, flex_pool=float(flex_capacity), sort_overrides=sort_overrides, solver=session.solver
        )
        session.plan, session.plan_day = res, idx
        assert session.forecast is not None
        return {
            "day": session.forecast.dates[idx].strftime("%Y-%m-%d (%a)"),
            "flex_capacity_pool": float(flex_capacity),
            "demand_multiplier": float(demand_multiplier),
            "weather_hub": weather_hub.upper() if weather_hub else None,
            "sort_capacity_pct": float(sort_capacity_pct) if weather_hub else 100.0,
            **res.to_dict(),
        }

    def what_if(arc: str, delta: float, day: int | str = "peak") -> dict[str, Any]:
        _, vols = session.volumes(day)
        return what_if_capacity(session.network, vols, parse_arc(arc), float(delta), solver=session.solver)

    def search_playbook(query: str, k: int = 3) -> dict[str, Any]:
        hits = session.kb.search(query, int(k))
        return {
            "query": query,
            "results": [{"doc": p.doc, "section": p.heading, "score": round(s, 3), "text": p.text} for s, p in hits],
        }

    specs = [
        Tool(
            "network_summary",
            "Describe the air network: super-hubs, regional hubs, gateways, arcs by mode, hub sort "
            "capacity and recent daily pieces per service level (1DA, 2DA, 3DA).",
            {"type": "object", "properties": {}, "additionalProperties": False},
            network_summary,
        ),
        Tool(
            "forecast_volume",
            "Forecast daily pieces per service level for the next N days (Holt-Winters with a "
            "seasonal-naive fallback, allocated to lanes by recent share). Returns per-product and "
            "total daily pieces, the peak day, top lanes, backtest WAPE versus seasonal naive and "
            "empirical error bands.",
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
            "Solve the multi-commodity min-cost flow by service level for one forecast day, "
            "respecting each level's time commitment (1DA: one overnight-air sort). Optionally add "
            "a pool of flexible overnight lift (pieces), stress-test with a demand multiplier, or "
            "cut one hub's sort capacity (weather). Returns cost, service level per product, "
            "bottleneck arcs and hub sorts ranked by marginal value per piece.",
            {
                "type": "object",
                "properties": {
                    "day": {
                        "description": "'peak' or a 0-based day index into the forecast horizon",
                        "anyOf": [{"type": "integer", "minimum": 0}, {"type": "string", "enum": ["peak"]}],
                        "default": "peak",
                    },
                    "flex_capacity": {"type": "number", "minimum": 0, "default": 0, "description": "pieces/day"},
                    "demand_multiplier": {"type": "number", "minimum": 0.1, "maximum": 3, "default": 1},
                    "weather_hub": {"type": "string", "description": "hub code whose sort is reduced, e.g. 'MEM'"},
                    "sort_capacity_pct": {"type": "number", "minimum": 0, "maximum": 100, "default": 100},
                },
                "additionalProperties": False,
            },
            optimize_network,
        ),
        Tool(
            "what_if_capacity",
            "Re-solve with capacity on one arc changed by `delta` pieces/day and report the cost "
            "and service impact. Arc format: 'ORD->SDF' (overnight air), 'ORD->RFD:ground' or "
            "'ONT->SDF:day'.",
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
