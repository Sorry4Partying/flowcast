# FlowCast design

This document covers the planning problem, the forecasting and optimization models, the agent and
tool contract, and how the system is evaluated. Airport locations and cargo rankings are real public
data. Every volume, capacity, cost and schedule is synthetic.

## 1. Problem

The model is **a plausible national hub-and-gateway air network on real US cargo airports**:

* **2 national super-hubs** of comparable size: SDF and MEM.
* **7 regional hubs**: ONT, OAK, DFW, RFD, IND, PHL, MIA.
* **30 gateways**, each homed on its nearest regional hub (ORD, LAX, ATL, SEA, JFK, DEN and others).

Nodes sit at their real latitude and longitude. Hub roles, arc capacities, costs and demand come from
seeded generators and do not describe any real operator.

Three service levels share the network:

| Product | Pieces per day (synthetic range) | Commitment rules in the model |
| --- | --- | --- |
| Next-Day Air (1DA) | 1.0M – 2.0M | overnight air legs only, at most one hub sort |
| 2-Day Air (2DA) | 2.0M – 3.0M | air, deferred day air, or ground legs up to 900 km; up to two sorts |
| 3-Day Air (3DA) | 0.75M – 1.25M | any mode, ground legs up to 2,200 km; up to two sorts |

The planner asks three questions every day:

1. *How many pieces of each product are coming, and on which lanes, over the next week?* (forecasting)
2. *Given that volume and today's lift and sort capacity, what is the cheapest routing that keeps
   commitments, and what misses?* (optimization)
3. *If demand runs hot, a hub loses sort capacity, or I can buy flexible lift, what changes and why?*
   (what-if and explanation)

FlowCast answers 1 and 2 with classical models that are exact and testable. It answers 3 with a Grok
agent that composes those models through typed tools and explains the result.

## 2. Geography and public data

| Item | Source |
| --- | --- |
| Airport ranking | FAA, *CY 2023 Qualifying Cargo Airports, Rank Order, and Percent Change from 2022* (final, published 27 August 2024), ranked by landed weight. The 60 highest-ranked continental airports are labelled, plus every major California airport (ONT, LAX, OAK, SFO, SJC, SMF, SAN, SBD, MHR, FAT, SCK, SNA, LGB, BUR, PSP, BFL). |
| Airport coordinates | OurAirports (public domain). |
| State outlines | US Census cartographic boundaries via us-atlas v3 (ISC licence), vendored in `data/geo/`. |

`scripts/build_geo.py` turns those inputs into the package data (`src/flowcast/data/airports.json`,
`us_states.json`) and the dashboard basemap (`docs/assets/geo/us-states.json`):

* **Projection.** Albers equal-area conic (standard parallels 29.5°N and 45.5°N, central meridian
  96°W, origin 23°N; Snyder 1987), fitted to a 960×600 frame. It is implemented in `geo.py` with no
  GIS dependency.
* **Simplification.** Douglas-Peucker at 0.3 px, after splitting each closed ring at its farthest
  vertex so small rings survive.
* **Arcs.** Air legs follow great circles (slerp), projected point by point. Distances are haversine.

The dashboard reads the projected frame and only scales and translates it. Labels are placed
greedily in priority order: super-hubs, regional hubs (ONT first), gateways, then other airports by
FAA rank. Each label tries 12 offsets at 6 radii and falls back to a leader line. Airports in the
dense Southern California cluster get leader lines when they need them. Every network or California
airport is always labelled. Label size grows with zoom.

## 3. Synthetic demand

| Component | Generator (`demand.py`) |
| --- | --- |
| National series per product | `u = 0.05 + 0.62·weekly + 0.25·season + noise`, clipped to [0.02, 0.98], then `pieces = lo + (hi − lo)·u`, so every day lands inside the product's range |
| Weekly pattern | Mon 1.00, Tue 0.86, Wed 0.82, Thu 0.80, Fri 0.84, Sat 0.30, Sun 0.12: Monday peaks, light weekends |
| Season | Peak in mid-December with a spring bump; history runs 182 days to 29 Nov 2026 |
| Noise | Gaussian (σ = 0.045 of the range) plus 4% chance of a 4–10% surge |
| Lane split | Gravity model on FAA landed weight^0.55, with distance decay that grows with product speed (1DA flattest, 3DA steepest) and 5% lognormal share noise, renormalised daily |

A unit test checks that every generated day of every product stays inside its range for several
seeds. Weight is a stated synthetic average of **2.0 kg per piece**, which SkyForge uses to turn
pieces into tonnage.

## 4. Forecasting

Each product's national series gets **Holt-Winters exponential smoothing** (damped additive trend,
additive weekly seasonality, `statsmodels`). Short series fall back to **seasonal naive**. Lane
forecasts are allocated top-down from each lane's 28-day share.

Accuracy comes from a **rolling-origin backtest** (6 folds × 7-day horizon) scored with **WAPE**:

```
WAPE = Σ|actual − forecast| / Σ|actual|
```

Results at seed 7 (Holt-Winters vs seasonal naive):

| Product | WAPE | Naive | 80% band |
| --- | --- | --- | --- |
| 1DA | 2.3% | 2.7% | ±4.0% |
| 2DA | 1.3% | 1.5% | ±1.8% |
| 3DA | 2.2% | 3.1% | ±3.8% |

The volume-weighted WAPE is 1.8%. The 80% and 95% bands are empirical quantiles of the absolute
relative backtest error (42 samples per product). They are calibration bands from history, not
model-implied intervals. Aggregate national series are smooth by construction, so these errors are
lower than lane-level errors would be.

## 5. Optimization

### 5.1 Formulation

A commodity is (origin gateway, destination gateway, product): 870 lanes × 3 products = 2,610
commodities. Arcs are keyed (from, to, mode) with modes `air` (overnight), `day` (deferred day air)
and `ground`. That gives 364 arcs: 210 air, 30 day, 124 ground.

```
sets   K commodities, P(k) ≤ 6 cheapest eligible paths for k, A arcs, H hubs
data   d_k pieces, c_p path cost (arc costs + 0.22 per sort), cap_a lift, s_h sort capacity,
       f flex cost per piece, F flex pool, M_k unserved penalty (1DA 25, 2DA 15, 3DA 10)

min   Σ_k Σ_{p∈P(k)} c_p x_p + Σ_{a∈air} f y_a + Σ_k M_k u_k

s.t.  Σ_{p∈P(k)} x_p + u_k = d_k              ∀ k        (deliver or miss the commitment)
      Σ_{p∋a} x_p − y_a ≤ cap_a                ∀ a        (lift)          dual → value per piece
      Σ_{p sorts at h} x_p ≤ s_h               ∀ h        (hub sort)      dual → value per piece
      Σ_a y_a ≤ F                                         (flex budget, air legs only)
      x, y, u ≥ 0
```

Eligible paths come from `Network.paths`. For 1DA these are gateway → super-hub → gateway, or via
the shared regional hub, on air legs only. For 2DA and 3DA they also include two-sort paths via a
regional hub or both super-hubs, with deferred or ground legs inside each product's reach. Different
penalties make the LP protect next-day air first when capacity runs short.

Unit costs (synthetic, per piece): air `0.55 + 0.00065·km`, day `0.40 + 0.00045·km`, ground
`0.12 + 0.00018·km`, sort `0.22`, flex lift `0.9`.

Capacities are sized from a reference routing (every commodity on its cheapest path at mid-range
volume × 1.12), with per-arc noise. Air legs have a floor of 25,000 pieces, about one 50 t freighter
at 2 kg per piece. That leaves a base plan with a handful of binding legs, as a real plan would have.

### 5.2 Why duals matter

The **marginal value** of capacity on arc *a* (or hub *h*) is the decrease in optimal cost per extra
piece of capacity, valid within the current basis. The planner gets an exact answer to "where would
one more aircraft position or sort hour help most?" The eval suite checks that a small capacity
change moves cost by the dual times the change, and that only saturated rows carry positive value
(complementary slackness).

### 5.3 Results at seed 7 (peak day Mon 30 Nov 2026, 6.06M pieces)

| Scenario | Cost / day | 1DA | 2DA | 3DA | Missed |
| --- | --- | --- | --- | --- | --- |
| Base | 13.13M | 100.0% | 99.92% | 100.0% | 2.4k |
| Peak season +25% | 25.04M | 97.0% | 93.4% | 63.3% | 873k |
| Peak +25% + 300k flex lift | 23.46M | 100.0% | 96.8% | 53.3% | 830k |
| MEM sort −40% (weather) | 17.35M | 100.0% | 99.92% | 54.7% | 556k |

Costs include unserved penalties. The flex pool goes to 1DA and 2DA first; that is why 3DA service
drops further while total cost falls. Each solve takes about 0.2–0.4 s with GLOP or HiGHS.

### 5.4 Solvers

The model is built once in a solver-neutral sparse form (`LinearProgram`) and solved with **GLOP**
(OR-Tools, the default) or **HiGHS** via `highspy` (`--solver highs`). Both return primal values and
row duals. Tests and evals assert that their objectives agree to 1e-6 relative.

## 6. Agent and tools

### 6.1 Tool contract

One registry (`tools.py`) is exported as OpenAI-style function tools for the xAI API and as MCP
tools. Every tool takes JSON-Schema-validated arguments and returns JSON. Errors come back as data.

| Tool | Arguments | Returns |
| --- | --- | --- |
| `network_summary` | none | hubs, gateways, arcs by mode, sort capacity, recent pieces per product |
| `forecast_volume` | `horizon_days` (1–28), `top_lanes` | per-product daily pieces, method, WAPE and bands; daily totals; peak-day top lanes |
| `optimize_network` | `day`, `flex_capacity`, `demand_multiplier`, `weather_hub`, `sort_capacity_pct` | cost, per-product service, missed pieces, bottlenecks and hub sorts with marginal values |
| `what_if_capacity` | `arc` (`"SDF->SEA"`, `"CVG->IND:ground"`), `delta` (pieces), `day` | cost and missed pieces before and after |
| `search_playbook` | `query`, `k` | ranked passages from the planning playbooks (BM25) |

### 6.2 Loop

```
messages = [system, user]
repeat ≤ max_steps:
    reply = backend.chat(messages, tool_specs)        # Grok (xAI API) or MockPlanner
    if no tool_calls: return reply.content
    append assistant message with tool_calls
    for each call: result = registry[call.name](**call.args); append tool message
```

### 6.3 Offline mode

Without `XAI_API_KEY`, `MockPlanner` stands in for Grok. It is a transparent rule-based intent parser
that reads arcs, piece counts (`50,000`, `30k`, `1.2 million`), demand multipliers, flex amounts and
hub-weather cuts. It calls the matching tools and builds the answer only from tool results.

### 6.4 MCP

`flowcast mcp` serves the same registry over stdio JSON-RPC 2.0.

## 7. Evaluation

`flowcast eval` runs 26 cases (see [EVALS.md](EVALS.md)):

**Agent cases (14).** Required and forbidden tools, argument subsets (for example
`what_if_capacity(arc="ORD->SDF", delta=-30000)` for "what if ORD->SDF loses 30k pieces") and
grounding phrases. Offline they score the rule-based planner. `--live` scores Grok on the same cases.

**Optimizer cases (12).** Demand conservation, lift and sort feasibility, flex budget, complementary
slackness, monotonicity in flex and demand, "adding capacity never raises cost", dual-predicted cost
change (ε = 10 pieces, tolerance 0.5 cost units), unserved volume under a 1.6× surge, service
commitments (every candidate path keeps its product's sort limit, modes and ground reach), hub-weather
rerouting (a 40% MEM sort cut is respected and pushes volume to SDF) and GLOP/HiGHS agreement. A unit
test also checks that 1DA never rides ground or day legs and that service degrades 3DA first. Thresholds were re-derived for the pieces-scale model and are
not tuned to pass.

## 8. Limitations

* Single-day snapshot with no backlog carry-over between days.
* National Holt-Winters with top-down lane shares. Lane-level shocks are not modelled.
* Linear costs. Aircraft step costs belong in SkyForge's MILP.
* Real airport locations, but the network design, capacities, costs and volumes are synthetic.

## Dashboard data contract

The dashboard never computes anything itself. `flowcast export-web`
([`webexport.py`](../src/flowcast/webexport.py)) runs the real pipeline and writes
`docs/data/flowcast.json`:

| Key | Produced by |
| --- | --- |
| `airports` | `airports.json`, projected to the 960×600 frame, with FAA rank and network role |
| `network` | nodes, arcs with great-circle polylines in frame coordinates, sort capacity |
| `history`, `forecast` | last 56 days per product; 7-day per-product forecast with WAPE and empirical bands |
| `scenarios.base / surge / flex / weather` | four LP solves on the peak day. Per-arc rows hold `flow, capacity, added, utilization, marginal_value, flow_1DA, flow_2DA, flow_3DA` |
| `days` | one base solve per forecast day |
| `agent`, `evals` | offline planner trace and answer; eval pass count |

Particles: one particle ≈ *u* pieces, where *u* is the smallest of {5k, 10k, 20k, 25k, 50k, 100k}
that is at least the largest arc flow divided by 16 (25 thousand at seed 7). Each particle's product
is drawn in proportion to that arc's per-product flow. Transitions interpolate between two solved
states for display only.
