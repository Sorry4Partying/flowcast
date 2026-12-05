# FlowCast

**Agentic volume forecasting and flow optimization for logistics networks: Grok decides, OR-Tools solves.**

[![CI](https://github.com/Sorry4Partying/flowcast/actions/workflows/ci.yml/badge.svg)](https://github.com/Sorry4Partying/flowcast/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)
![Grok](https://img.shields.io/badge/LLM-Grok%20(xAI)-black)
![OR-Tools](https://img.shields.io/badge/solver-OR--Tools%20GLOP-4285F4)
![MCP](https://img.shields.io/badge/tools-MCP%20server-purple)

FlowCast turns lane-level demand signals into a capacity plan a planner can act on. A Grok agent
calls typed planning tools to forecast volume, solve a capacity-constrained min-cost flow, run
what-if scenarios and pull guidance from a planning playbook. It then explains where to rebalance
capacity and what that costs. The same tools are served over **MCP**, so any MCP client can drive
the planner.

> All data in this repo is **synthetic** and generated from a seed. No real network, customer or
> company data is used or required.

## Why

Network planning still runs on spreadsheets and gut feel stitched between a forecast and a
solver. Solvers are exact but mute. LLMs explain well but can't be trusted with arithmetic. FlowCast
gives each one its own job:

- **Forecasting** is statistical and gets backtested against a naive benchmark.
- **Optimization** is an LP with real duals, so "where does one more unit of capacity help most?"
  has an exact answer.
- **Grok** orchestrates the tools, reads their JSON and writes the recommendation, grounded only in
  tool output.

## Architecture

```mermaid
flowchart LR
    subgraph Signals
        D[Lane demand stream<br/>synthetic generator]
    end
    subgraph Core["FlowCast core (Python)"]
        F[Forecaster<br/>Holt-Winters + seasonal-naive<br/>rolling backtest]
        O[Optimizer<br/>OR-Tools GLOP<br/>path-based min-cost flow<br/>+ flex-capacity pool + duals]
        W[What-if engine]
        K[Playbook RAG<br/>BM25 over markdown]
    end
    T[Tool registry<br/>JSON-Schema tools]
    G[Grok agent<br/>xAI API, tool calling]
    M[MCP server<br/>stdio JSON-RPC]
    P((Planner))

    D --> F --> O
    O --> W
    F & O & W & K --> T
    T <--> G
    T <--> M
    G --> P
    M <--> C[Any MCP client]
```

| Module | What it does |
| --- | --- |
| `network.py` | Seeded multi-echelon network: origins, hubs and destinations, with hub trunks and small direct bypass arcs |
| `demand.py` | Lane-level daily demand with weekday seasonality, trend, noise and surge events |
| `forecast.py` | Holt-Winters (damped additive trend, weekly seasonality) per lane, seasonal-naive fallback, volume-weighted WAPE backtest |
| `optimize.py` | Multi-commodity min-cost flow LP (GLOP) with unserved-volume penalty, a shared flex-capacity pool and arc **marginal values** from duals |
| `rag.py` + `playbooks/` | Dependency-free BM25 retrieval over planning playbooks |
| `tools.py` | One tool registry exported both as xAI/OpenAI function tools and as MCP tools |
| `agent.py` | Explicit tool-calling loop on `https://api.x.ai/v1`, with a deterministic offline `MockPlanner` |
| `mcp_server.py` | Minimal MCP server (`initialize`, `tools/list`, `tools/call`) over stdio |

### The optimization model

```
min  Σ_p c_p·x_p  +  Σ_a f·y_a  +  M·Σ_l u_l
s.t. Σ_{p∈P(l)} x_p + u_l = demand_l        ∀ lanes l
     Σ_{p∋a} x_p − y_a ≤ cap_a              ∀ arcs a      (dual → marginal value of capacity)
     Σ_a y_a ≤ flex_pool                                  (rebalancing budget)
     x, y, u ≥ 0
```

## Quick start

```bash
git clone https://github.com/Sorry4Partying/flowcast.git
cd flowcast
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

flowcast demo          # end-to-end, runs fully offline with the mock planner
pytest                 # 23 tests, no network access needed
```

### Use Grok

```bash
cp .env.example .env              # or just export the variables
export XAI_API_KEY=...            # from console.x.ai, never commit it
export XAI_MODEL=grok-4.7         # optional; this is the default

flowcast ask "Next week's peak looks heavy. Where should 300 units of flex capacity go, and what if demand runs 25% hot?"
flowcast ask "Which bottleneck matters most and why?" --json   # includes the tool-call trace
```

With a key set, the agent loop sends the tool schemas to Grok and runs whatever tools Grok asks
for. Without a key, the deterministic `MockPlanner` runs the same protocol, so CI and first-time
users see the full loop.

### Serve the tools over MCP

```bash
flowcast mcp    # JSON-RPC 2.0 on stdio
```

Example client config:

```json
{ "mcpServers": { "flowcast": { "command": "flowcast", "args": ["mcp"] } } }
```

Tools: `network_summary`, `forecast_volume`, `optimize_network`, `what_if_capacity`, `search_playbook`.

## Example output

A real local run of `flowcast demo` (offline mock planner, seed 7). Every number comes from **synthetic data**:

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
  cost=55,212  service=100.0%  unserved=0.0  flex used=0
  O3->D2   util=100%  flow=    78/78     marginal=5.02
  H1->D1   util=100%  flow=   455/455    marginal=2.15
  H1->D5   util=100%  flow=   382/382    marginal=1.88
  O5->H1   util=100%  flow=   287/287    marginal=1.14
  H1->D6   util=100%  flow=   256/256    marginal=0.35

== Peak-day plan (flex pool = 300) =================================
  cost=55,057  service=100.0%  unserved=0.0  flex used=297
  ...

== Stress test: demand x1.25 =======================================
  cost=73,489  service=98.7%  unserved=83.1

== Agent (mock) ====================================================
  tools called: network_summary, forecast_volume, optimize_network, optimize_network, what_if_capacity, search_playbook

Peak plan: cost 55,212, service level 100.0%, 5 binding arcs.
  - O3->D2: 100% utilised, marginal value 5.02/unit
  - H1->D1: 100% utilised, marginal value 2.15/unit
  - H1->D5: 100% utilised, marginal value 1.88/unit
Rebalancing 300 flex units: optimizer uses 297, net saving 155 per day after flex cost.
What-if: +100 on O3->D2 changes cost by -90.
Recommendation: allocate flex capacity to the top-marginal-value arcs above; reroute rather than add capacity where marginal value is below flex cost.
```

How to read it: the hub H1 outbound arcs are binding. The direct bypass `O3->D2` has the highest
marginal value, but the what-if shows its value drops fast, because the next units are only worth
the gap to the next-cheapest path. That's the trade-off the agent is meant to surface.

## Project layout

```
src/flowcast/
  network.py  demand.py  forecast.py  optimize.py
  rag.py      playbooks/*.md
  tools.py    agent.py   mcp_server.py   cli.py
tests/        # unit tests for every layer, incl. MCP round-trip and a stubbed xAI client
```

## Roadmap

- [x] Synthetic network + demand generator
- [x] Holt-Winters forecaster with backtested benchmark
- [x] Min-cost flow LP with flex-capacity rebalancing and duals (OR-Tools GLOP)
- [x] Grok tool-calling agent with offline mock, plus MCP server
- [ ] Streaming ingestion (rolling re-forecast and re-plan on every demand update)
- [ ] Multi-day horizon model with inventory and backlog carry-over; HiGHS backend option
- [ ] Probabilistic forecasts (quantiles) feeding chance-constrained capacity buffers
- [ ] Vector RAG over larger planning corpora; Grok live search for external disruption signals
- [ ] **SkyForge integration.** [SkyForge](https://github.com/Sorry4Partying/skyforge) is the air network
  planning module (schedule building, aircraft assignment, hub capacity what-ifs). FlowCast
  forecasts will drive SkyForge's demand inputs, and both expose tools to the same Grok agent.

## License

[MIT](LICENSE)
