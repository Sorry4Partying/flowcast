# FlowCast design

This document covers the planning problem, the forecasting and optimization models, the
agent and tool contract, and how the system is evaluated. Everything runs on synthetic data.

## 1. Problem

A parcel-style network moves volume from **origins** (induction points) through **regional hubs**
to **destination terminals**. Small, expensive **direct bypass arcs** connect some origins straight
to nearby destinations. Each arc has a daily capacity and a per-unit cost.

The planner asks three questions every day:

1. *How much volume is coming, lane by lane, over the next week?* (forecasting)
2. *Given that volume and today's capacity, what is the cheapest feasible routing, and what can't
   be served?* (optimization)
3. *If I can add a limited amount of flexible capacity, or demand runs hot, what changes and why?*
   (what-if and explanation)

FlowCast answers 1 and 2 with classical models that are exact and testable. It answers 3 with a
Grok agent that composes those models through typed tools and explains the result.

## 2. Synthetic data

| Component | Generator (`network.py`, `demand.py`) |
| --- | --- |
| Geometry | Hubs on a jittered ring around the centre of a 1000×1000 grid; origins and destinations uniform with a minimum spacing |
| Arcs | origin→hub, hub↔hub trunks (cheaper per unit-distance), hub→destination, and origin→destination bypasses within a radius |
| Cost | `2.0 + rate × distance` per unit (fixed handling + linehaul) |
| Demand | per lane: lognormal base × linear trend × weekday profile^U(0.8,1.2) × lognormal noise × occasional 1.3–1.8× surges |

All generators take a seed, so every figure in the README is reproducible.

## 3. Forecasting

Each lane gets **Holt-Winters exponential smoothing** with damped additive trend and additive
weekly seasonality (`statsmodels`). If a series is shorter than three seasons or the fit fails,
the lane falls back to **seasonal naive** (same weekday last week).

Accuracy is measured with a **rolling-origin backtest** (3 folds × 7-day horizon) and **WAPE**:

```
WAPE = Σ|actual − forecast| / Σ|actual|
```

Lane WAPEs are averaged with weights equal to recent (28-day) lane volume, because errors on big
lanes drive hub capacity. The model is reported next to the seasonal-naive benchmark. A model
that doesn't beat naive shouldn't be trusted.

## 4. Optimization

### 4.1 Formulation

Path-based multi-commodity min-cost flow with a shared flexible-capacity pool:

```
sets     L lanes, A arcs, P(l) candidate paths for lane l (direct, via 1 hub, via 2 hubs)
data     d_l demand, c_p path cost (sum of arc costs), cap_a capacity,
         f flex cost per unit, F flex pool, M unserved penalty

min   Σ_l Σ_{p∈P(l)} c_p x_p  +  Σ_a f y_a  +  M Σ_l u_l

s.t.  Σ_{p∈P(l)} x_p + u_l = d_l                ∀ l ∈ L         (demand)
      Σ_{p∋a} x_p − y_a ≤ cap_a                 ∀ a ∈ A         (capacity)   dual π_a ≤ 0
      Σ_a y_a ≤ F                                               (flex budget)
      x, y, u ≥ 0
```

Path enumeration is exact for this network shape: every loop-free path with at most two hubs is
generated, so the path formulation equals the arc formulation restricted to those paths.

### 4.2 Why duals matter

The **marginal value** of capacity on arc *a* is `−π_a`: the decrease in optimal cost per extra
unit of `cap_a`, valid within the current basis. The planner gets an exact answer to "where
would one more trailer or sort hour help most?" The eval suite checks that a small capacity
change moves cost by `−π_a·ε`, and that only saturated arcs carry positive marginal value
(complementary slackness).

With a flex pool, optimal `y` lands on the arcs with the highest marginal value until those
values drop to the flex cost or the pool runs out. The dashboard's flex-split chart shows exactly
that.

### 4.3 Solvers

The model is built once in a solver-neutral sparse form (`LinearProgram`) and solved with:

* **GLOP** (Google OR-Tools, primal/dual simplex): the default.
* **HiGHS** via `highspy` (`--solver highs`): an independent open-source LP solver.

Both return primal values and row duals. Tests and evals assert that their objectives agree to
1e-7 relative.

## 5. Agent and tools

### 5.1 Tool contract

One registry (`tools.py`) is exported twice: as OpenAI-style function tools for the xAI API, and
as MCP tools (`tools/list`, `tools/call`). Every tool takes JSON-Schema-validated arguments and
returns a JSON object. Errors come back as data (`{"error": ...}`), so the model can recover.

| Tool | Arguments | Returns |
| --- | --- | --- |
| `network_summary` | none | node, arc and lane counts, recent average volume |
| `forecast_volume` | `horizon_days` (1–28), `top_lanes` | daily totals, peak day, top lanes, backtest WAPE vs naive |
| `optimize_network` | `day` ("peak" or index), `flex_capacity`, `demand_multiplier` | cost, service level, unserved, bottlenecks with marginal values |
| `what_if_capacity` | `arc` ("H1->D3"), `delta`, `day` | cost and unserved before/after |
| `search_playbook` | `query`, `k` | ranked passages from the planning playbooks (BM25) |

### 5.2 Loop

```
messages = [system, user]
repeat ≤ max_steps:
    reply = backend.chat(messages, tool_specs)        # Grok (xAI API) or MockPlanner
    if no tool_calls: return reply.content
    append assistant message with tool_calls
    for each call: result = registry[call.name](**call.args); append tool message
```

The system prompt tells Grok to ground every number in tool output and to work like a planner:
forecast, then plan against the peak, read bottlenecks by marginal value, check the playbook,
then recommend.

### 5.3 Offline mode

Without `XAI_API_KEY`, `MockPlanner` stands in for Grok. It is a transparent rule-based intent
parser: it pulls out arcs, deltas, demand multipliers and flex amounts with regular expressions,
calls the matching tools over two rounds, and builds the answer only from tool results. It isn't
meant to be smart. It lets CI, the demo and the eval harness run the real tool path
deterministically.

### 5.4 MCP

`flowcast mcp` serves the same registry over stdio JSON-RPC 2.0 (`initialize`, `tools/list`,
`tools/call`, `ping`). Any MCP client can then drive the planner.

## 6. Evaluation

`flowcast eval` runs 22 cases (see [EVALS.md](EVALS.md)):

**Agent cases (12).** Each case is a planner's question with expectations:
* `must_call`: tools that have to appear in the trace;
* `must_not_call`: tools that would be wrong or wasteful for this question;
* `expect_args`: argument subsets, e.g. `what_if_capacity(arc="O3->D2", delta=-50)` for "what if
  O3->D2 loses 50 units";
* `answer_contains`: grounding phrases that must show up in the final answer.

Offline these score the rule-based planner, which mostly validates the harness and the tools.
With a key, `flowcast eval --live` runs the **same cases against Grok**, which is the actual use:
it catches tool-selection or argument regressions when prompts, tools or models change. A test
checks that the harness fails an agent that answers without calling tools.

**Optimizer cases (10).** These are mathematical invariants on the synthetic network: demand
conservation, capacity feasibility, flex budget, complementary slackness, monotonicity in flex
and in demand, "adding capacity never raises cost", dual-predicted cost change, unserved volume
under a 1.6× surge, and GLOP/HiGHS agreement.

## 7. Limitations and next steps

* Single-day snapshot: no inventory or backlog carry-over between days. A multi-period model is
  on the roadmap.
* Point forecasts only. Quantile forecasts would support chance-constrained buffers.
* BM25 over a small playbook. A vector store becomes worthwhile once the corpus grows.
* Linear costs. Step costs for trailers would make the model a MILP.

## Dashboard data contract

The animated dashboard never computes anything itself. `flowcast export-web`
([`webexport.py`](../src/flowcast/webexport.py)) runs the real pipeline and writes
`docs/data/flowcast.json`:

| Key | Produced by |
| --- | --- |
| `network` | the seeded generator (node positions, arc capacities and unit costs) |
| `history`, `forecast` | network-level daily volume and the per-lane Holt-Winters forecast summed to the network, with backtest WAPE |
| `forecast.band` | empirical 80% / 95% quantiles of absolute relative error over a 6-fold, 7-day-horizon rolling-origin backtest (42 samples at seed 7). These are calibration bands from history, not model-implied intervals |
| `scenarios.base / surge / flex` | three independent LP solves on the peak day: as forecast, demand ×1.25, and a 300-unit flex pool. Each carries KPIs, per-arc flow / capacity / added flex / utilization / marginal value (−dual), hub inbound utilization and the top bottlenecks |
| `days` | one base solve per forecast day, for the week strip |
| `agent` | the offline planner's tool trace and answer for the standard question |
| `evals` | the pass count of the 22-case suite at export time |

Particle count on an arc is `flow / u`, with `u = round(max flow / 14)` across all scenarios, so
particle density is comparable between scenarios. Hub pulse frequency and amplitude are linear in
hub utilization. Transitions interpolate between two solved states for display only; the
intermediate frames are not solver outputs.
