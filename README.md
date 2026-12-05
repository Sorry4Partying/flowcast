# FlowCast

**Grok plans the network. OR-Tools does the math.** FlowCast is an agentic forecasting and flow-optimization engine for a national air network: millions of pieces a night, three service levels, real US cargo airports. **New in 0.4:** a millisecond event stream (label created → picked up → first scan) that nowcasts the day, fires re-forecast and re-optimize triggers, and turns the live volume into ULDs and aircraft positions with early capacity warnings.

[![CI](https://github.com/Sorry4Partying/flowcast/actions/workflows/ci.yml/badge.svg)](https://github.com/Sorry4Partying/flowcast/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)
![Grok](https://img.shields.io/badge/LLM-Grok%20(xAI%20API)-black)
![Solvers](https://img.shields.io/badge/LP-OR--Tools%20GLOP%20%7C%20HiGHS-4285F4)
![MCP](https://img.shields.io/badge/tools-MCP%20server-purple)
![mypy](https://img.shields.io/badge/mypy-strict-2a6db2)

**The problem.** Every night a national air network moves millions of pieces through two
super-hubs and a ring of regional hubs. A planner has to answer three questions. How many pieces of
each service level are coming, and on which lanes? What is the cheapest routing that still keeps
every Next-Day, 2-Day and 3-Day commitment with today's lift and sort capacity? Where would a limited
amount of extra lift help most? The forecast, the solver and the explanation usually live in three
different tools, stitched together by hand.

**Why Grok.** Solvers are exact but mute, and LLMs explain well but shouldn't do arithmetic.
FlowCast gives Grok typed tools for forecasting, a multi-commodity LP with real dual values, what-if
re-solves and a planning playbook. Grok decides which to call, reads the JSON and writes a
recommendation grounded only in tool output. The same tools are served over **MCP**.

[![Animated FlowCast dashboard: millions of pieces flow as product-coloured particles along great-circle arcs between real US cargo airports, hubs pulse with sort utilization, per-product forecasts draw in with error bands and scenarios animate between solved states](docs/img/dashboard.gif)](https://sorry4partying.github.io/flowcast/)

[![The live panel: ticking Labels / Picked Up / First Scan counters per product, actual vs forecast sparklines with an end-of-day projection band, and a trigger alert](docs/img/live-panel.gif)](https://sorry4partying.github.io/flowcast/?demo=capacity)

<sub>**[Open the live dashboard →](https://sorry4partying.github.io/flowcast/)** · [MP4](docs/img/dashboard.mp4) · [still](docs/img/dashboard.png) · [live-panel MP4](docs/img/live-panel.mp4) · [hub click → ULDs](docs/img/uld-hub-click.mp4) · [capacity warning → mitigation](docs/img/capacity-warning.mp4).
Every number and animation comes from `docs/data/flowcast.json`, which `flowcast export-web` writes from real
forecaster, LP and agent runs (seed 7). Airport locations and FAA cargo ranks are real public data. Hub roles,
capacities, costs and all volumes are **synthetic**.</sub>

### The network at a glance (seed 7, synthetic volumes)

| | |
| --- | --- |
| Geography | Contiguous US, Albers equal-area projection, real airport lat/lon; 65 labelled cargo airports (FAA CY2023 top 60 continental + all major California airports) |
| Structure | 2 comparable super-hubs (SDF, MEM), 7 regional hubs, 30 gateways; 364 arcs (210 overnight air, 30 deferred day air, 124 ground) |
| Service levels | Next-Day Air (1DA) 1.0M–2.0M pieces/day · 2-Day Air (2DA) 2.0M–3.0M · 3-Day Air (3DA) 0.75M–1.25M |
| Peak day (Mon 30 Nov 2026) | **6.06M pieces**: 1DA 1.92M, 2DA 2.93M, 3DA 1.22M |
| Base plan | cost 13.13M/day, 99.96% of pieces on commitment (1DA 100%, 2DA 99.92%, 3DA 100%) |
| Peak season +25% | cost 25.04M, 873k pieces miss (1DA 97.0%, 2DA 93.4%, 3DA 63.3%) |
| + 300k flexible lift | cost 23.46M (−1.58M), 1DA back to 100%, 2DA 96.8% |
| MEM weather, sort −40% | cost 17.35M, 556k pieces miss, all of it 3DA; 1DA and 2DA held |
| Forecast | per-product Holt-Winters, backtest WAPE 1.3–2.3% vs 1.5–3.1% seasonal naive |

## Quick start

```bash
git clone https://github.com/Sorry4Partying/flowcast.git && cd flowcast
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

flowcast demo                      # forecast -> optimize -> stress test -> agent, fully offline
flowcast eval                      # 39-case eval suite (agent, LP invariants, stream nowcast, aircraft capacity)
flowcast stream --every 120        # replay a synthetic intraday event stream with nowcast and triggers (make stream)
flowcast report --out docs/img     # static charts + flow GIF
flowcast export-web                # re-solve every scenario -> docs/data/flowcast.json
make serve                         # animated dashboard at http://localhost:8000

export XAI_API_KEY=...             # from console.x.ai (never commit it)
flowcast ask "Peak season runs 25% hot next Monday. Where do we break, and where should 300k pieces of flex lift go?"
```

Without a key, a deterministic offline planner drives the same tool loop, so everything above
runs in CI and on a plane.

## Built with Grok

FlowCast talks to Grok through the **xAI API's OpenAI-compatible endpoint** using the official
`openai` SDK. This is the actual code from [`src/flowcast/agent.py`](src/flowcast/agent.py):

```python
XAI_BASE_URL = "https://api.x.ai/v1"
DEFAULT_MODEL = "grok-4.7"  # override with XAI_MODEL


class XAIBackend:
    def __init__(self, api_key: str, model: str | None = None, base_url: str = XAI_BASE_URL):
        from openai import OpenAI

        self.client = OpenAI(api_key=api_key, base_url=base_url)
        self.model: str = model or os.getenv("XAI_MODEL") or DEFAULT_MODEL

    def chat(self, messages, tools) -> Reply:
        resp = self.client.chat.completions.create(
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
```

The agent loop sends five JSON-Schema tools (`network_summary`, `forecast_volume`,
`optimize_network`, `what_if_capacity`, `search_playbook`), runs every call Grok makes, and feeds
results back as `tool` messages until Grok answers:

```python
for step in range(1, self.max_steps + 1):
    reply = self.backend.chat(messages, specs)  # Grok picks tools + arguments
    if not reply.tool_calls:
        return AgentResult(reply.content or "", ...)  # grounded final answer
    messages.append({"role": "assistant", "tool_calls": [...]})
    for c in reply.tool_calls:
        result = call_tool(self.tools, c.name, c.arguments)  # forecaster / LP / RAG
        messages.append({"role": "tool", "tool_call_id": c.id, "content": json.dumps(result)})
```

`flowcast eval --live` scores Grok on the same 26 cases CI runs offline: does it pick the right
tools, pass the right arguments (for example `what_if_capacity(arc="ORD->SDF", delta=-30000)` for
"what if ORD->SDF loses 30k pieces"), and ground its answer?

## Real-time intraday stream

`flowcast stream` replays a synthetic day of about 74 thousand events (`label_created`, `picked_up`, `origin_scan`
per product, millisecond timestamps) through an O(1)-per-event processor. It keeps running totals by product and
stage, compares them with the day's forecast, nowcasts the end of the day with bands and fires re-forecast and
re-optimize triggers on a deviation threshold. Sources are pluggable (`EventSource`: JSON Lines, in-process queue;
Kafka and webhook consumers are a dozen lines, see [DESIGN §8](docs/DESIGN.md#8-intraday-event-stream-streampy)).

```text
 time  1DA lbl/pick/scan (M)   2DA lbl/pick/scan (M)   3DA lbl/pick/scan (M)   nowcast EOD vs forecast
12:00   0.81/ 0.39/ 0.31        1.40/ 0.59/ 0.46        0.54/ 0.20/ 0.16       1DA -3.4%  2DA +4.2%  3DA +1.7%
  !! 13:10 re-forecast 2DA: nowcast 3.02M vs forecast 2.82M (+7.1%)
  !! 13:18 re-optimize on nowcast volumes: 2DA +6.9%, all products +2.2% (5.98M vs 5.85M)
16:00   1.39/ 0.92/ 0.82        2.33/ 1.39/ 1.21        0.89/ 0.45/ 0.38       1DA -2.2%  2DA +5.4%  3DA +0.6%
74,136 events in 0.28s = 269,482 events/s (3.7 us/event); 2 triggers
```

On 24 held-out synthetic days the end-of-day error of the scan stage is 2.65% for the static forecast, 2.16% for
the nowcast at 12:00 and 1.14% at 16:00. A +8% 2DA surge is detected on every day, a median 103 minutes after it starts,
and 4 of 24 forecast-matching days raise a false alarm. All events are synthetic.

## The animated dashboard

`docs/` is a self-contained static web app (vanilla JS + canvas/SVG, no build step, no server) that
GitHub Pages deploys on every push. The map is a neon outline of the contiguous United States built
from vendored Census geometry. Every animation maps to a solved quantity:

| What moves | What it encodes |
| --- | --- |
| Particles on great-circle arcs | Optimizer flow per leg and product; **1 particle ≈ 25 thousand pieces**, coloured fuchsia (1DA), cyan (2DA) or green (3DA) |
| Arc brightness and width | Utilization and flow. Dashed = deferred day air, dotted = ground-assisted; pulsing pink = binding leg worth > 0.5 per piece; lime sleeve = flex lift the LP added |
| Hub rings | Sort utilization at each super-hub and regional hub; a storm ring marks the weather scenario |
| Airport labels | 65 real cargo airports, collision-avoided with leader lines in Southern California; ONT is highlighted. Scroll to zoom, drag to pan, or use the SoCal / East Coast buttons |
| 1DA / 2DA / 3DA toggles | Filter particles, the forecast, the commitment bars and the week strip by service level |
| Forecast chart | Per-product history and 7-day forecast with empirical 80% / 95% backtest bands |
| Scenario buttons | Base, Peak season +25%, Peak +25% + flex lift, Hub weather: MEM −40%. Each is its own LP solve; everything tweens between solved states |
| Commitment bars and scenario stack | Pieces delivered on commitment per product (hatched = missed), compared across scenarios |
| Value bars | LP duals: cost saved per extra piece of lift or sort |
| Week strip | Stacked forecast by product; clicking a day loads that day's own solve |

### Live panel, airport drawer, ULDs and aircraft capacity (0.4)

A **live panel** sits under the KPIs. A simulated clock replays one synthetic day at 15 simulated minutes per second
(`?speed=`, `?t=14:30`, `?paused=1`, scrub bar and ⚡ next-trigger button). For each product it shows ticking
**Labels / Picked Up / First Scan** counters in millions, a sparkline of actual vs forecast, and the end-of-day
projection with a ± band. When a re-forecast or re-optimize trigger fires, the alert strip flashes. On the map,
events pop at their origin (ring = label, square = pickup, diamond = first scan).

**Click any airport** to open a drawer with its live running totals by product and stage, forecast vs actual,
planned inbound and outbound volume (including the re-optimized outbound after the trigger), a **ULD breakdown**
and a **departures board**:

* **ULDs.** Pieces → ULDs by type (AKE/LD3, AKH/LD3-45, AKC, AMJ/AAX, PAG/AMP, PMC) as `max(cube-limited, weight-limited)`
  with the binding constraint, achieved utilization and the delta against target and historical packing.
  Sliders for cube utilization and average weight recompute live as the counters tick; a main-deck vs
  lower-deck mix is recommended and tied to aircraft positions.
* **Aircraft.** Every origin shows scheduled flights (flight ID, destination, departure, aircraft type, synthetic
  tail), available spares and AOG tails, with a utilization bar per flight and a deck diagram that fills as
  volume accrues. The capacity check projects ULDs needed from the live nowcast against positions and
  structural payload, names the binding constraint, shows the lead time before departure and flags
  green / amber / red. Mitigations: pack tighter, add an extra section from a spare, upgauge, re-route via a hub,
  roll 3DA then 2DA before 1DA. Projected shortfalls flash on the map and in the drawer.

`?demo=capacity` and `?demo=uld&click=ONT` replay the two guided demos used for the recordings.

`make web` regenerates the JSON, and `make preview` records the screenshot, GIFs and MP4s with headless
Chrome ([`scripts/capture.py`](scripts/capture.py), which fails on any JS console error).

## What it computes

<table>
<tr>
<td width="50%"><img src="docs/img/flows.gif" alt="Animated US map of optimized flows for each day of the forecast week"><br><sub>Optimized flows for each forecast day on the US map. Width = flow, colour = utilization.</sub></td>
<td width="50%"><img src="docs/img/forecast.png" alt="Pieces per day by service level with 7-day forecasts and error bands"><br><sub>Per-product Holt-Winters with empirical 80% / 95% backtest bands.</sub></td>
</tr>
<tr>
<td><img src="docs/img/products.png" alt="Share of pieces on commitment by service level and scenario"><br><sub>Under stress, the LP protects 1DA first, then 2DA, then 3DA.</sub></td>
<td><img src="docs/img/stress.png" alt="Service by product and total cost vs demand multiplier"><br><sub>Stress test: 3DA gives way first as peak demand rises.</sub></td>
</tr>
</table>

## Architecture

```mermaid
flowchart LR
    D[Per-product demand<br/>1DA / 2DA / 3DA<br/>synthetic, gravity lanes] --> F[Forecaster<br/>Holt-Winters per product<br/>rolling backtest + bands]
    F --> O[Optimizer<br/>multi-commodity LP by service level<br/>lift + sort rows, flex pool, duals<br/>GLOP or HiGHS]
    O --> W[What-if re-solve]
    K[Playbook RAG<br/>BM25 over markdown]
    F & O & W & K --> T[Tool registry<br/>JSON Schema]
    T <--> G[Grok agent<br/>xAI API tool calling]
    T <--> M[MCP server<br/>stdio JSON-RPC]
    G --> P((Planner))
    M <--> C[Any MCP client]
    S[Event stream<br/>label / pickup / first scan<br/>nowcast + triggers] --> O
    S --> U[ULD + aircraft capacity<br/>positions, payload, early warning]
    E[Eval suite<br/>39 cases] -.scores.-> G
    E -.checks.-> O
```

The optimizer solves a path-based multi-commodity min-cost flow, one commodity per
(origin, destination, product):

```
min  Σ c_p·x_p + Σ f·y_a + Σ M_k·u_k
s.t. Σ_{p∈P(k)} x_p + u_k = d_k      ∀ commodities   (deliver or miss; M: 1DA 25 > 2DA 15 > 3DA 10)
     Σ_{p∋a} x_p − y_a ≤ cap_a        ∀ arcs          dual → value of one more piece of lift
     Σ_{p sorts at h} x_p ≤ s_h       ∀ hubs          dual → value of one more piece of sort
     Σ y_a ≤ F                                        flexible-lift budget (air legs only)
```

Eligible paths encode the commitments: 1DA rides overnight air with one sort; 2DA and 3DA may use
deferred day air or ground legs within 900 km and 2,200 km respectively, with up to two sorts.

The full formulation, why the duals matter, the tool contract and the eval method are in
**[docs/DESIGN.md](docs/DESIGN.md)**.

| Module | Responsibility |
| --- | --- |
| `geo.py`, `data/` | Albers equal-area projection, great circles, haversine; vendored airports and state outlines |
| `products.py` | The three service levels: volume ranges, allowed modes, sort limits, ground reach, penalties |
| `network.py`, `demand.py` | Hub-and-gateway network on real airports; per-product national demand with weekly and seasonal shape, split across lanes by a gravity model |
| `forecast.py` | Holt-Winters per product, seasonal-naive fallback, rolling backtest with empirical bands |
| `optimize.py` | Solver-neutral `LinearProgram` and the GLOP / HiGHS backends; multi-commodity model, what-if |
| `tools.py` | One tool registry exported as xAI function tools *and* MCP tools |
| `agent.py` | xAI backend, offline intent-routing planner, tool-calling loop |
| `rag.py`, `playbooks/` | Dependency-free BM25 over planning playbooks |
| `evaluation.py` | Agent and optimizer eval cases (`flowcast eval`) |
| `mcp_server.py` | MCP over stdio (`initialize`, `tools/list`, `tools/call`) |
| `viz.py` | US-map charts, per-product forecast, flow GIF, HTML report (`flowcast report`) |
| `stream.py` | Event-driven intraday stream: `Event`, a synthetic day generator, O(1)-per-event `StreamProcessor`, nowcast with bands, reforecast / reoptimize monitor, pluggable `EventSource` (JSON Lines, in-process queue; Kafka and webhook ready) |
| `uld.py` | Pieces → ULDs by type with cube and weight limits, per-product package profiles, deck mix, reference aircraft position configs |
| `fleet.py` | Departures, sections, spares and AOG tails per origin; capacity check against positions and payload; mitigations; live alerts |
| `liveview.py`, `evaluation_live.py` | Builds the `live` block of the dashboard JSON (national and per-airport time series, plan flows, fleet, ULD export, JS parity cases) and the stream / capacity evals |
| `webexport.py` | Four scenario solves, seven daily solves, projected arcs, forecasts and agent trace → dashboard JSON (`flowcast export-web`) |

## Evals

`flowcast eval` → **39/39 passing offline** ([full table](docs/EVALS.md)).

- **14 agent cases** check required and forbidden tools, argument values (piece counts such as
  `30k` and `50,000`, ground and day legs, hub-weather cuts) and answer grounding. Offline they score
  the rule-based planner. With `--live` they score Grok. A unit test makes sure the harness fails an
  agent that answers without calling tools.
- **7 stream cases** check event conservation (labels ≥ pickups ≥ first scans, ordered, inside the volume ranges),
  nowcast error against the static forecast on 24 held-out days, band coverage, false-alarm and detection rates
  for the triggers, per-event latency and a JSON Lines round trip.
- **6 capacity cases** check that the plan fits its own forecast, that shortfall never falls as demand rises,
  early-warning lead time with a closing mitigation, 3DA-first rolling, weight as the binding constraint for heavy
  pieces, and the live-scenario story.
- **12 optimizer cases** check demand conservation, lift and sort feasibility, the flex budget,
  complementary slackness, monotonicity, dual-predicted cost change, surge behaviour, service
  commitments, hub-weather rerouting and GLOP/HiGHS agreement.

## CLI

| Command | What it does |
| --- | --- |
| `flowcast demo [--solver highs]` | End-to-end run with printed tables and the agent's answer |
| `flowcast ask "..." [--json]` | Ask the agent. `--json` includes the tool-call trace |
| `flowcast eval [--live] [--json-out f]` | Run the eval suite |
| `flowcast report --out docs/img` | Write static charts, `flows.gif` and `report.html` |
| `flowcast export-web [--out f]` | Re-run every scenario and write the dashboard JSON |
| `flowcast stream [--scenario live\|clean] [--every MIN] [--throttle X] [--jsonl F] [--dump F]` | Replay or consume an intraday event stream; prints running totals, the nowcast and trigger alerts |
| `flowcast mcp` | Serve the tools over MCP. Client config: `{"command": "flowcast", "args": ["mcp"]}` |

Also: `make check` runs ruff, mypy --strict, pytest and the evals. `docker build -t flowcast . && docker run --rm -e XAI_API_KEY flowcast` runs the demo in a container.

<details>
<summary>Example terminal output (<code>flowcast demo</code>, seed 7, synthetic)</summary>

```text
== Network (real airport locations, synthetic volumes) =============
  2 super-hubs, 7 regional hubs, 30 gateways, 364 arcs {'air': 210, 'ground': 124, 'day': 30}, 2,610 commodities
  avg pieces/day, last 28d: 1DA 1.71M  2DA 2.69M  3DA 1.10M

== Forecast: next 7 days (pieces) ==================================
                        1DA      2DA      3DA    total
  2026-11-30 (Mon)    1.92M    2.93M    1.22M    6.06M
  2026-12-01 (Tue)    1.86M    2.85M    1.18M    5.89M
  2026-12-02 (Wed)    1.82M    2.82M    1.17M    5.80M
  2026-12-03 (Thu)    1.82M    2.77M    1.16M    5.75M
  2026-12-04 (Fri)    1.86M    2.82M    1.17M    5.85M
  2026-12-05 (Sat)    1.52M    2.51M    1.01M    5.04M
  2026-12-06 (Sun)    1.40M    2.39M   946.5k    4.74M
  peak day: 2026-11-30 (Mon)
  backtest WAPE  holt-winters=1.8%  seasonal-naive=2.2%

== Peak-day plan ===================================================
  cost=13,126,627  service=99.96% (1DA 100.00%  2DA 99.92%  3DA 100.00%)
  unserved=2.4k  flex used=0
  SDF->SEA         util=100%  flow=  64.0k/64.0k   marginal=9.40/piece
  MEM->SEA         util=100%  flow=  94.0k/94.0k   marginal=9.39/piece
  OAK->SEA         util=100%  flow=  25.0k/25.0k   marginal=8.41/piece
  SLC->SDF         util=100%  flow=  40.0k/40.0k   marginal=1.03/piece
  SLC->MEM         util=100%  flow=  69.0k/69.0k   marginal=1.02/piece

== Stress test: demand x1.25 =======================================
  cost=25,035,182  service=88.49% (1DA 97.02%  2DA 93.42%  3DA 63.30%)
  unserved=872.8k  flex used=0

== Stress test x1.25 + flex lift pool 300.0k =======================
  cost=23,457,330  service=89.05% (1DA 100.00%  2DA 96.79%  3DA 53.31%)
  unserved=830.4k  flex used=300.0k

== Hub weather: MEM sort at 60% ====================================
  cost=17,349,124  service=90.83% (1DA 100.00%  2DA 99.92%  3DA 54.71%)
  unserved=555.8k  flex used=0
```
</details>

## Roadmap

- [x] Continental US geography: real cargo airports, Albers projection, great-circle arcs
- [x] Three air service levels at millions of pieces per day, multi-commodity LP with commitments
- [x] Synthetic network + demand, Holt-Winters forecaster with backtested benchmark
- [x] Min-cost-flow LP with flex rebalancing and duals; GLOP and HiGHS backends
- [x] Grok tool-calling agent, MCP server, playbook RAG
- [x] Eval suite, charts, Docker, strict typing
- [x] Animated dashboard on GitHub Pages, driven by real solver output
- [x] Streaming ingestion: event-at-a-time nowcast with re-forecast and re-optimize triggers (0.4)
- [x] ULD conversion and aircraft position capacity with early warnings (0.4)
- [ ] Close the loop: apply a re-optimized plan back into the stream automatically
- [ ] Real Kafka / webhook adapters behind the `EventSource` protocol
- [ ] Multi-period model with backlog carry-over between sorts
- [ ] Quantile forecasts feeding chance-constrained capacity buffers
- [ ] Grok live search for external disruption signals (weather, events)
- [ ] **[SkyForge](https://github.com/Sorry4Partying/skyforge) integration.** SkyForge is the air
  network module (fleet assignment, hub gates, AOG what-ifs). FlowCast forecasts become SkyForge
  demand, and both expose tools to the same Grok agent.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) and the [CHANGELOG](CHANGELOG.md). MIT licensed. Airport
locations and FAA cargo ranks are public data (sources in [DESIGN.md](docs/DESIGN.md) and
[data/geo/LICENSE.md](data/geo/LICENSE.md)). Every volume, capacity, cost and schedule is synthetic.
