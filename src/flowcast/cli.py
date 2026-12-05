"""Command-line entry point: ``flowcast demo | ask | mcp``."""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Iterable, Iterator
from typing import Any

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


def _hhmm(ms: int) -> str:
    m = ms // 60_000
    return f"{m // 60:02d}:{m % 60:02d}"


def cmd_stream(args: argparse.Namespace) -> int:
    import numpy as np

    from . import stream as st
    from .products import PRODUCT_CODES

    session = PlanningSession.synthetic(seed=args.seed, days=args.days, solver=args.solver)
    fc = session.ensure_forecast(7)
    forecast = {pf.product.code: float(pf.values[args.day]) for pf in fc.products}
    gateways = tuple(sorted({o for o, _ in session.network.lanes}))
    weights = {c: np.ones(len(gateways)) / len(gateways) for c in PRODUCT_CODES}
    if args.jsonl:
        fh = sys.stdin if args.jsonl == "-" else open(args.jsonl, encoding="utf-8")
        source: Iterable[st.Event] = st.JsonLinesSource(fh)
        origin = f"JSON Lines from {'stdin' if args.jsonl == '-' else args.jsonl}"
    else:
        cfg = st.LIVE_SCENARIO if args.scenario == "live" else st.DayConfig()
        day = st.generate_day(forecast, weights, gateways, seed=args.stream_seed, cfg=cfg)
        source = day.events() if args.dump is None else _tee(day, args.dump)
        origin = f"synthetic day (seed {args.stream_seed}, {args.scenario} scenario)"
    print(f"flowcast stream: {origin}")
    print("forecast labels: " + "  ".join(f"{c} {_short(v)}" for c, v in forecast.items()))
    bands = st.calibrate_bands(forecast)
    fired: list[st.Trigger] = []

    def on_trigger(t: st.Trigger) -> None:
        fired.append(t)
        print(f"  !! {t.message()}")

    proc = st.StreamProcessor(forecast, bands=bands, on_trigger=on_trigger)
    print(
        f"\n{'time':>5}  "
        + "  ".join(f"{c} lbl/pick/scan (M)".ljust(22) for c in PRODUCT_CODES)
        + "  nowcast EOD vs forecast"
    )

    def row(snap: st.Snapshot) -> None:
        if snap.ts_ms % (args.every * 60_000) or snap.ts_ms == 0:
            return
        cells = "  ".join(
            "/".join(f"{snap.totals[p, s] / 1e6:5.2f}" for s in range(3)).ljust(22) for p in range(len(PRODUCT_CODES))
        )
        dev = "  ".join(f"{c} {snap.eod[p, 0] / forecast[c] - 1:+.1%}" for p, c in enumerate(PRODUCT_CODES))
        print(f"{_hhmm(snap.ts_ms):>5}  {cells}  {dev}")
        if args.throttle:
            time.sleep(args.throttle)

    res = st.run_stream(source, proc, sample_every_ms=60_000, on_sample=row)
    fin = proc.snapshot()
    print(
        "\nend of day (pieces): "
        + "  ".join(
            f"{c} {fin.totals[p, 0]:,.0f}/{fin.totals[p, 1]:,.0f}/{fin.totals[p, 2]:,.0f}"
            for p, c in enumerate(PRODUCT_CODES)
        )
    )
    print(
        f"{res.events:,} events in {res.seconds:.2f}s = {res.events_per_second:,.0f} events/s "
        f"({1e6 / res.events_per_second:.1f} us/event); {len(fired)} triggers"
    )
    return 0


def _tee(day: Any, path: str) -> Iterable[Any]:
    import json

    class _Tee:
        def __iter__(self) -> Iterator[Any]:
            with open(path, "w", encoding="utf-8") as fh:
                for ev in day.events():
                    fh.write(json.dumps(ev.to_dict()) + "\n")
                    yield ev

    return _Tee()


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

    t = sub.add_parser("stream", help="replay a synthetic intraday event stream: running totals, nowcast and triggers")
    common(t)
    t.add_argument("--day", type=int, default=4, help="forecast day index (0 = tomorrow)")
    t.add_argument("--stream-seed", type=int, default=1, help="seed of the event stream")
    t.add_argument("--scenario", choices=("live", "clean"), default="live", help="live: 2DA surge and soft 1DA")
    t.add_argument("--every", type=int, default=60, help="minutes between table rows")
    t.add_argument("--throttle", type=float, default=0.0, help="seconds to sleep per table row (watch it tick)")
    t.add_argument(
        "--jsonl", default=None, help="read events from a JSON Lines file ('-' = stdin) instead of generating"
    )
    t.add_argument("--dump", default=None, help="also write the generated events as JSON Lines")
    t.set_defaults(func=cmd_stream)

    m = sub.add_parser("mcp", help="serve the planning tools over MCP (stdio)")
    common(m)
    m.set_defaults(func=cmd_mcp)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
