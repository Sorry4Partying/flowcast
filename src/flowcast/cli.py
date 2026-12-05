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


def cmd_demo(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    session = PlanningSession.synthetic(seed=args.seed, days=args.days, solver=args.solver)
    tools = build_tools(session)

    _rule("Network (synthetic)")
    print(json.dumps(call_tool(tools, "network_summary", {}), indent=2))

    _rule(f"Forecast: next {args.horizon} days")
    fc = call_tool(tools, "forecast_volume", {"horizon_days": args.horizon})
    for day, vol in fc["daily_totals"].items():
        print(f"  {day}  {vol:>9,.0f}")
    bt = fc["backtest_wape"]
    print(f"  peak day: {fc['peak_day']['date']}")
    print(f"  backtest WAPE  holt-winters={bt['holt_winters']:.1%}  seasonal-naive={bt['seasonal_naive']:.1%}")

    for flex in (0.0, args.flex):
        _rule(f"Peak-day plan (flex pool = {flex:.0f})")
        plan = call_tool(tools, "optimize_network", {"day": "peak", "flex_capacity": flex})
        print(
            f"  cost={plan['total_cost']:,.0f}  service={plan['service_level']:.1%}  "
            f"unserved={plan['unserved']:,.1f}  flex used={plan['flex_capacity_used']:,.0f}"
        )
        for b in plan["bottlenecks"]:
            print(
                f"  {b['arc']:<8} util={b['utilization']:.0%}  flow={b['flow']:>6,.0f}/"
                f"{b['capacity'] + b['added_capacity']:<6,.0f} marginal={b['marginal_value_per_unit']:.2f}"
            )

    _rule(f"Stress test: demand x{args.surge}")
    surge = call_tool(tools, "optimize_network", {"day": "peak", "demand_multiplier": args.surge})
    print(f"  cost={surge['total_cost']:,.0f}  service={surge['service_level']:.1%}  unserved={surge['unserved']:,.1f}")

    agent = FlowCastAgent(session, make_backend(args.model))
    _rule(f"Agent ({agent.backend.name})")
    result = agent.run(args.question)
    print("  tools called: " + ", ".join(t["tool"] for t in result.trace))
    print()
    print(result.answer)
    print(f"\n(done in {time.perf_counter() - t0:.1f}s; all data synthetic)")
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
    p = argparse.ArgumentParser(prog="flowcast", description="Agentic logistics forecasting + optimization.")
    p.add_argument("--version", action="version", version=f"flowcast {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--seed", type=int, default=7, help="synthetic network/demand seed")
        sp.add_argument("--days", type=int, default=120, help="days of synthetic history")
        sp.add_argument("--model", default=None, help="xAI model (default: $XAI_MODEL or grok-4.7)")
        sp.add_argument("--solver", choices=SOLVERS, default="glop", help="LP backend (highs needs highspy)")

    d = sub.add_parser("demo", help="end-to-end run: forecast -> optimize -> agent")
    common(d)
    d.add_argument("--horizon", type=int, default=7)
    d.add_argument("--flex", type=float, default=300.0, help="flexible capacity pool (units/day)")
    d.add_argument("--surge", type=float, default=1.25, help="demand multiplier for the stress test")
    d.add_argument(
        "--question",
        default="Plan next week's peak day and tell me where to put flexible capacity.",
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
    r.add_argument("--flex", type=float, default=300.0)
    r.add_argument("--no-gif", action="store_true")
    r.set_defaults(func=cmd_report)

    w = sub.add_parser("export-web", help="export real model runs to JSON for the animated dashboard")
    common(w)
    w.add_argument("--out", default="docs/data/flowcast.json")
    w.add_argument("--flex", type=float, default=300.0)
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
