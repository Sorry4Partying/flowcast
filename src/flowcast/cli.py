"""Command-line entry point: ``flowcast demo | ask | mcp``."""

from __future__ import annotations

import argparse
import json
import sys
import time

from . import __version__
from .agent import FlowCastAgent, make_backend
from .optimize import SOLVERS
from .tools import PlanningSession, build_tools, call_tool


def _rule(title: str) -> None:
    print(f"\n== {title} " + "=" * max(0, 64 - len(title)))


def _short(v: float) -> str:
    return f"{v / 1e6:.2f}M" if abs(v) >= 1e6 else f"{v / 1e3:.1f}k" if abs(v) >= 1e3 else f"{v:,.0f}"


def _plan_line(plan: dict[str, object]) -> str:
    by = plan["by_product"]
    assert isinstance(by, list)
    sl = "  ".join(f"{b['product']} {b['service_level']:.2%}" for b in by)
    return (
        f"  cost={plan['total_cost']:,.0f}  service={plan['service_level']:.2%} ({sl})\n"
        f"  unserved={_short(float(plan['unserved']))}  flex used={_short(float(plan['flex_capacity_used']))}"  # type: ignore[arg-type]
    )


def cmd_demo(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    session = PlanningSession.synthetic(seed=args.seed, days=args.days, solver=args.solver)
    tools = build_tools(session)

    _rule("Network (real airport locations, synthetic volumes)")
    n = call_tool(tools, "network_summary", {})
    print(
        f"  {n['super_hubs']} super-hubs, {n['regional_hubs']} regional hubs, {n['gateways']} gateways, "
        f"{n['arcs']} arcs {n['arcs_by_mode']}, {n['commodities']:,} commodities"
    )
    print(
        "  avg pieces/day, last 28d: "
        + "  ".join(f"{c} {_short(v)}" for c, v in n["avg_daily_pieces_last_28d"].items())
    )

    _rule(f"Forecast: next {args.horizon} days (pieces)")
    fc = call_tool(tools, "forecast_volume", {"horizon_days": args.horizon})
    codes = list(fc["by_product"])
    print("  " + " " * 16 + "".join(f"{c:>9}" for c in codes) + f"{'total':>9}")
    for i, (day, vol) in enumerate(fc["daily_totals"].items()):
        print(
            f"  {day}" + "".join(f"{_short(fc['by_product'][c]['daily'][i]):>9}" for c in codes) + f"{_short(vol):>9}"
        )
    bt = fc["backtest_wape"]
    print(f"  peak day: {fc['peak_day']['date']}")
    print(f"  backtest WAPE  holt-winters={bt['holt_winters']:.1%}  seasonal-naive={bt['seasonal_naive']:.1%}")

    _rule("Peak-day plan")
    plan = call_tool(tools, "optimize_network", {"day": "peak"})
    print(_plan_line(plan))
    for b in plan["bottlenecks"]:
        print(
            f"  {b['arc']:<16} util={b['utilization']:.0%}  flow={_short(b['flow']):>7}/"
            f"{_short(b['capacity'] + b['added_capacity']):<7} marginal={b['marginal_value_per_piece']:.2f}/piece"
        )

    _rule(f"Stress test: demand x{args.surge}")
    print(_plan_line(call_tool(tools, "optimize_network", {"day": "peak", "demand_multiplier": args.surge})))
    _rule(f"Stress test x{args.surge} + flex lift pool {_short(args.flex)}")
    print(
        _plan_line(
            call_tool(
                tools, "optimize_network", {"day": "peak", "demand_multiplier": args.surge, "flex_capacity": args.flex}
            )
        )
    )
    _rule(f"Hub weather: {args.weather_hub} sort at {args.weather_pct:.0f}%")
    print(
        _plan_line(
            call_tool(
                tools,
                "optimize_network",
                {"day": "peak", "weather_hub": args.weather_hub, "sort_capacity_pct": args.weather_pct},
            )
        )
    )

    agent = FlowCastAgent(session, make_backend(args.model))
    _rule(f"Agent ({agent.backend.name})")
    result = agent.run(args.question)
    print("  tools called: " + ", ".join(t["tool"] for t in result.trace))
    print()
    print(result.answer)
    print(f"\n(done in {time.perf_counter() - t0:.1f}s; all volumes synthetic)")
    return 0


def cmd_ask(args: argparse.Namespace) -> int:
    session = PlanningSession.synthetic(seed=args.seed, days=args.days, solver=args.solver)
    agent = FlowCastAgent(session, make_backend(args.model))
    result = agent.run(args.question)
    if args.json:
        print(json.dumps({"backend": result.backend, "answer": result.answer, "trace": result.trace}, indent=2))
    else:
        print(result.answer)
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    from .mcp_server import MCPServer

    MCPServer(PlanningSession.synthetic(seed=args.seed, days=args.days, solver=args.solver)).serve()
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    from .evaluation import main as eval_main

    return eval_main(live=args.live, json_out=args.json_out)


def cmd_report(args: argparse.Namespace) -> int:
    from pathlib import Path

    from .viz import write_report

    session = PlanningSession.synthetic(seed=args.seed, days=args.days, solver=args.solver)
    for path in write_report(session, Path(args.out), flex_pool=args.flex, gif=not args.no_gif):
        print(f"wrote {path}")
    return 0


def cmd_export_web(args: argparse.Namespace) -> int:
    from pathlib import Path

    from .webexport import write_payload

    session = PlanningSession.synthetic(seed=args.seed, days=args.days, solver=args.solver)
    print(f"wrote {write_payload(session, Path(args.out), flex_pool=args.flex)}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="flowcast", description="Agentic air-network forecasting + optimization.")
    p.add_argument("--version", action="version", version=f"flowcast {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--seed", type=int, default=7, help="synthetic network/demand seed")
        sp.add_argument("--days", type=int, default=182, help="days of synthetic history")
        sp.add_argument("--model", default=None, help="xAI model (default: $XAI_MODEL or grok-4.7)")
        sp.add_argument("--solver", choices=SOLVERS, default="glop", help="LP backend (highs needs highspy)")

    d = sub.add_parser("demo", help="end-to-end run: forecast -> optimize -> agent")
    common(d)
    d.add_argument("--horizon", type=int, default=7)
    d.add_argument("--flex", type=float, default=300_000.0, help="flexible overnight lift pool (pieces/day)")
    d.add_argument("--surge", type=float, default=1.25, help="demand multiplier for the stress test")
    d.add_argument("--weather-hub", default="MEM", help="hub whose sort is reduced in the weather scenario")
    d.add_argument("--weather-pct", type=float, default=60.0, help="weather sort capacity, percent of normal")
    d.add_argument(
        "--question",
        default="Plan next week's peak day and tell me where to put flexible lift.",
    )
    d.set_defaults(func=cmd_demo)

    a = sub.add_parser("ask", help="ask the planning agent a question")
    common(a)
    a.add_argument("question")
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=cmd_ask)

    e = sub.add_parser("eval", help="run the offline eval suite (agent tool use + optimizer invariants)")
    e.add_argument("--live", action="store_true", help="score Grok instead of the mock (needs XAI_API_KEY)")
    e.add_argument("--json-out", default=None, help="write results as JSON")
    e.set_defaults(func=cmd_eval)

    r = sub.add_parser("report", help="write charts, flow GIF and an HTML dashboard (needs flowcast[viz])")
    common(r)
    r.add_argument("--out", default="docs/img")
    r.add_argument("--flex", type=float, default=300_000.0)
    r.add_argument("--no-gif", action="store_true")
    r.set_defaults(func=cmd_report)

    w = sub.add_parser("export-web", help="export real model runs to JSON for the animated dashboard")
    common(w)
    w.add_argument("--out", default="docs/data/flowcast.json")
    w.add_argument("--flex", type=float, default=300_000.0)
    w.set_defaults(func=cmd_export_web)

    m = sub.add_parser("mcp", help="serve the planning tools over MCP (stdio)")
    common(m)
    m.set_defaults(func=cmd_mcp)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
