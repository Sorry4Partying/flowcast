# FlowCast

**Grok plans the network. OR-Tools does the math.** FlowCast is an agentic forecasting and flow-optimization engine for logistics networks.

[![CI](https://github.com/Sorry4Partying/flowcast/actions/workflows/ci.yml/badge.svg)](https://github.com/Sorry4Partying/flowcast/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)
![Grok](https://img.shields.io/badge/LLM-Grok%20(xAI%20API)-black)
![Solvers](https://img.shields.io/badge/LP-OR--Tools%20GLOP%20%7C%20HiGHS-4285F4)
![MCP](https://img.shields.io/badge/tools-MCP%20server-purple)
![mypy](https://img.shields.io/badge/mypy-strict-2a6db2)

**The problem.** Every day a network planner has to answer three questions. How much volume is
coming on each lane? What is the cheapest way to move it with today's capacity? Where should a
limited amount of extra capacity go? The forecast, the solver and the explanation usually live
in three different tools, stitched together by hand.

**Why Grok.** Solvers are exact but mute, and LLMs explain well but shouldn't do arithmetic.
FlowCast gives Grok typed tools for forecasting, an LP optimizer with real dual values, what-if
re-solves and a planning playbook. Grok decides which to call, reads the JSON and writes a
recommendation grounded only in tool output. The same tools are served over **MCP**.

[![Animated FlowCast dashboard: packages flow along optimized arcs, hubs pulse with utilization, the forecast draws in with confidence bands and the scenarios animate between solved states](docs/img/dashboard.gif)](https://sorry4partying.github.io/flowcast/)

<sub>**[Open the live dashboard →](https://sorry4partying.github.io/flowcast/)** · [MP4](docs/img/dashboard.mp4) · [still](docs/img/dashboard.png).
Every number and animation is driven by `docs/data/flowcast.json`, written by `flowcast export-web` from real
forecaster, LP and agent runs on the synthetic network (seed 7). All data is synthetic.</sub>

## Quick start

```bash
git clone https://github.com/Sorry4Partying/flowcast.git && cd flowcast
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

flowcast demo                      # forecast -> optimize -> stress test -> agent, fully offline
flowcast eval                      # 22-case eval suite (agent tool use + LP invariants)
flowcast report --out docs/img     # static charts + flow GIF
flowcast export-web                # re-solve every scenario -> docs/data/flowcast.json
make serve                         # animated dashboard at http://localhost:8000

export XAI_API_KEY=...             # from console.x.ai (never commit it)
flowcast ask "Demand runs 30% hot next Monday. Where do we break, and where should 300 flex units go?"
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

`flowcast eval --live` scores Grok on the same 22 cases CI runs offline: does it pick the right
tools, pass the right arguments (for example `what_if_capacity(arc="O3->D2", delta=-50)` for
"what if O3->D2 loses 50 units"), and ground its answer?

## The animated dashboard

`docs/` is a self-contained static web app (vanilla JS + canvas/SVG, no build step, no server) that
GitHub Pages deploys on every push. Nothing in it is decorative-only; each animation maps to a
solved quantity:

| What moves | What it encodes |
| --- | --- |
| Glowing packages on each arc | Optimizer flow on that arc; one particle per ≈47 units, so density is to scale |
| Arc colour and shimmer | Utilization (flow / capacity); saturated arcs shimmer, gold dashed sleeves mark flex capacity the LP added |
| Hub pulse rate, size and ring | Hub inbound utilization from the solved plan |
| Forecast line drawing in, then bands | 7-day Holt-Winters forecast; 80% / 95% bands are empirical quantiles of a 6-fold rolling backtest error |
| Scenario buttons (Base / Demand +25% / Flex pool 300) | Each is a separate LP solve; flows, hubs, bars and KPI counters tween between the solved states |
| Bars that re-sort | LP duals: cost saved per extra unit of capacity on each arc |
| Week strip | Clicking a day loads that day's own peak-day solve; "Play forecast week" walks all seven |
| Agent panel | The offline planner's real tool trace and answer from the same run |

`make web` regenerates the JSON, and `make preview` records the screenshot, GIF and MP4 with headless
Chrome ([`scripts/capture.py`](scripts/capture.py), which fails on any JS console error).

## What it computes

<table>
<tr>
<td width="50%"><img src="docs/img/flows.gif" alt="Animated optimized flows for each day of the forecast week"><br><sub>Optimized flows for each forecast day. Width = flow, colour = utilization.</sub></td>
<td width="50%"><img src="docs/img/forecast.png" alt="Daily network volume with 7-day Holt-Winters forecast"><br><sub>Per-lane Holt-Winters, backtested against seasonal naive (WAPE 8.3% vs 10.9%).</sub></td>
</tr>
<tr>
<td><img src="docs/img/bottlenecks.png" alt="Marginal value of capacity per arc and optimizer's flex allocation"><br><sub>LP duals rank where capacity is worth most, and the optimizer splits a 300-unit flex pool to match.</sub></td>
<td><img src="docs/img/stress.png" alt="Cost and service level vs demand multiplier"><br><sub>Stress test: cost rises steadily, and volume starts going unserved at 1.25× peak demand.</sub></td>
</tr>
</table>

## Architecture

```mermaid
flowchart LR
    D[Lane demand signals<br/>synthetic generator] --> F[Forecaster<br/>Holt-Winters + seasonal naive<br/>rolling backtest]
    F --> O[Optimizer<br/>path-based min-cost flow LP<br/>flex pool + duals<br/>GLOP or HiGHS]
    O --> W[What-if re-solve]
    K[Playbook RAG<br/>BM25 over markdown]
    F & O & W & K --> T[Tool registry<br/>JSON Schema]
    T <--> G[Grok agent<br/>xAI API tool calling]
    T <--> M[MCP server<br/>stdio JSON-RPC]
    G --> P((Planner))
    M <--> C[Any MCP client]
    E[Eval suite<br/>22 cases] -.scores.-> G
    E -.checks.-> O
```

The optimizer solves a path-based multi-commodity min-cost flow:

```
min  Σ c_p·x_p + Σ f·y_a + M·Σ u_l
s.t. Σ_{p∈P(l)} x_p + u_l = d_l      ∀ lanes        (serve or penalise)
     Σ_{p∋a} x_p − y_a ≤ cap_a        ∀ arcs         dual → marginal value of capacity
     Σ y_a ≤ F                                       flex-capacity budget
```

The full formulation, why the duals matter, the tool contract and the eval method are in
**[docs/DESIGN.md](docs/DESIGN.md)**.

| Module | Responsibility |
| --- | --- |
| `network.py`, `demand.py` | Seeded synthetic network (origins, ring of hubs, destinations, bypass arcs) and lane demand with seasonality, trend, noise and surges |
| `forecast.py` | Holt-Winters per lane, seasonal-naive fallback, volume-weighted WAPE backtest |
| `optimize.py` | Solver-neutral `LinearProgram` and the GLOP / HiGHS backends; planning model, what-if |
| `tools.py` | One tool registry exported as xAI function tools *and* MCP tools |
| `agent.py` | xAI backend, offline intent-routing planner, tool-calling loop |
| `rag.py`, `playbooks/` | Dependency-free BM25 over planning playbooks |
| `evaluation.py` | Agent and optimizer eval cases (`flowcast eval`) |
| `mcp_server.py` | MCP over stdio (`initialize`, `tools/list`, `tools/call`) |
| `viz.py` | Static charts, flow GIF, HTML report (`flowcast report`) |
| `webexport.py` | Scenario solves, empirical forecast bands and agent trace → dashboard JSON (`flowcast export-web`) |

## Evals

`flowcast eval` → **22/22 passing offline** ([full table](docs/EVALS.md)).

- **12 agent cases** check required and forbidden tools, argument values and answer grounding.
  Offline they score the rule-based planner. With `--live` they score Grok. A unit test makes
  sure the harness fails an agent that answers without calling tools.
- **10 optimizer cases** check demand conservation, capacity feasibility, the flex budget,
  complementary slackness, monotonicity in flex and in demand, dual-predicted cost change, surge
  behaviour and GLOP/HiGHS agreement.

## CLI

| Command | What it does |
| --- | --- |
| `flowcast demo [--solver highs]` | End-to-end run with printed tables and the agent's answer |
| `flowcast ask "..." [--json]` | Ask the agent. `--json` includes the tool-call trace |
| `flowcast eval [--live] [--json-out f]` | Run the eval suite |
| `flowcast report --out docs/img` | Write static charts, `flows.gif` and `report.html` |
| `flowcast export-web [--out f]` | Re-run every scenario and write the dashboard JSON |
| `flowcast mcp` | Serve the tools over MCP. Client config: `{"command": "flowcast", "args": ["mcp"]}` |

Also: `make check` runs ruff, mypy --strict, pytest and the evals. `docker build -t flowcast . && docker run --rm -e XAI_API_KEY flowcast` runs the demo in a container.

<details>
<summary>Example terminal output (<code>flowcast demo</code>, seed 7, synthetic)</summary>

```text
== Forecast: next 7 days ===========================================
  2026-05-05 (Tue)      4,540
  2026-05-06 (Wed)      4,369
  2026-05-07 (Thu)      4,291
  2026-05-08 (Fri)      4,512
  2026-05-09 (Sat)      3,074
  2026-05-10 (Sun)      2,044
  2026-05-11 (Mon)      4,931
  peak day: 2026-05-11 (Mon)
  backtest WAPE  holt-winters=8.3%  seasonal-naive=10.9%

== Peak-day plan (flex pool = 0) ===================================
  cost=55,383  service=100.0%  unserved=0.0  flex used=0
  O1->D3   util=100%  flow=    84/84     marginal=6.61
  O2->D6   util=100%  flow=    64/64     marginal=4.59
  O2->H1   util=100%  flow=   452/452    marginal=3.05
  H1->D2   util=100%  flow=   317/317    marginal=2.77
  O4->H3   util=100%  flow=   278/278    marginal=2.55

== Peak-day plan (flex pool = 300) =================================
  cost=54,958  service=100.0%  unserved=0.0  flex used=300

== Stress test: demand x1.25 =======================================
  cost=72,459  service=99.9%  unserved=8.1

== Agent (mock) ====================================================
  tools called: forecast_volume, optimize_network, optimize_network, search_playbook

Peak plan: cost 55,383, service level 100.0%, 5 binding arcs.
  - O1->D3: 100% utilised, marginal value 6.61/unit
  - O2->D6: 100% utilised, marginal value 4.59/unit
  - O2->H1: 100% utilised, marginal value 3.05/unit
Rebalancing 300 flex units: optimizer uses 300, net saving 425 per day after flex cost.
Recommendation: put flexible capacity on the highest-marginal-value arcs first; reroute instead
of adding capacity where marginal value is below the flex cost.
```
</details>

## Roadmap

- [x] Synthetic network + demand, Holt-Winters forecaster with backtested benchmark
- [x] Min-cost-flow LP with flex rebalancing and duals; GLOP and HiGHS backends
- [x] Grok tool-calling agent, MCP server, playbook RAG
- [x] Eval suite, charts, Docker, strict typing
- [x] Animated dashboard on GitHub Pages, driven by real solver output
- [ ] Streaming ingestion: rolling re-forecast and re-plan on every demand update
- [ ] Multi-period model with backlog carry-over; trailer step costs (MILP)
- [ ] Quantile forecasts feeding chance-constrained capacity buffers
- [ ] Grok live search for external disruption signals (weather, events)
- [ ] **[SkyForge](https://github.com/Sorry4Partying/skyforge) integration.** SkyForge is the air
  network module (fleet assignment, hub gates, AOG what-ifs). FlowCast forecasts become SkyForge
  demand, and both expose tools to the same Grok agent.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) and the [CHANGELOG](CHANGELOG.md). MIT licensed. All data
in this repository is synthetic.
