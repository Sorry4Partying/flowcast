# Changelog

All notable changes to this project are documented here. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.4.0] - 2026-12-04

### Added
- `flowcast.stream`: an event-at-a-time intraday stream (`label_created`, `picked_up`, `origin_scan` per product,
  millisecond timestamps). Synthetic day generator with time-of-day curves, labels leading pickups by hours, scans
  following pickups and untendered labels. O(1) `StreamProcessor` (about 2 to 4 µs per event), running totals with
  tender and scan rates, a nowcast of the end of day with q80 / q95 bands, and re-forecast / re-optimize triggers.
  Pluggable `EventSource` (JSON Lines, in-process queue; Kafka and webhook sketch in DESIGN, no new dependencies).
- `flowcast stream` and `make stream`.
- Dashboard live panel (neon): ticking Labels / Picked Up / First Scan counters per product in millions, actual vs
  forecast sparklines, end-of-day projection with a ± band, trigger alert flashes, event pops on the map, scrub bar and
  speed controls. URL parameters `t`, `speed`, `paused`, `click`, `demo`.
- Clickable airports: drawer with live totals by product and stage, forecast vs actual, planned inbound and outbound
  (with the re-optimized outbound after the trigger).
- `flowcast.uld`: pieces → ULDs per type (AKE, AKH, AKC, AMJ, AAX, AMP, PMC, PAG) as max(cube, weight) with the
  binding constraint, achieved utilization, target vs historical delta, deck mix and reference aircraft position counts.
  Editable cube-utilization and weight sliders in the drawer.
- `flowcast.fleet`: scheduled flights, spares and AOG tails per origin on four generic freighter types; capacity check
  against positions, payload and cube with lead time, red / amber / green, and mitigations (pack, extra section,
  upgauge, re-route, roll 3DA then 2DA). Departures board with utilization bars and a deck diagram that fills as
  volume accrues; alert flashes on projected shortfalls.
- 13 evals (7 stream, 6 capacity): 39 in total. `scripts/render_evals.py` regenerates `docs/EVALS.md`, which now shows
  measured numbers for passing cases. `scripts/check_live.py` checks the page headlessly (no JS errors, counters tick,
  JS/Python parity).
- New recordings: live panel, airport drawer, hub click with ULD breakdown, capacity warning with a mitigation.
- `live` block in the dashboard JSON.

### Changed
- `webexport.build_payload(..., live=True)` adds the `live` block; `capture.py` gains `--clip-selector`, records
  console errors in video mode and crops GIFs to the clip.
- `make preview` records the new stills and clips.

## [0.3.0] - 2026-12-04

### Added
- Continental US geography: vendored us-atlas state outlines, an in-repo Albers equal-area projection,
  great-circle arcs and 65 real cargo airports (FAA CY2023 ranks, OurAirports coordinates) with
  every major California airport. `scripts/build_geo.py` rebuilds the package data and basemap.
- Three air service levels (`products.py`): Next-Day Air (1DA) 1.0M–2.0M pieces/day, 2-Day Air (2DA)
  2.0M–3.0M and 3-Day Air (3DA) 0.75M–1.25M, with weekly and seasonal shape. A test keeps every
  generated day inside its range.
- Multi-commodity LP by service level: overnight air, deferred day air and ground-assisted legs,
  hub sort-capacity rows with duals, product-specific commitments and penalties.
- Hub weather scenario (`optimize_network(weather_hub=..., sort_capacity_pct=...)`) and offline
  planner support for it.
- Dashboard rewrite: neon US map with zoom and pan, collision-avoided airport labels with leader
  lines, product-coloured particles (1 particle ≈ 25 thousand pieces), 1DA/2DA/3DA toggles,
  per-product forecasts with backtest bands, commitment bars, scenario stack, figures in millions.
- Eval suite grows to 26 cases (hub weather, ground legs, service commitments).

### Changed
- The network is a plausible national hub-and-gateway air network on real US cargo airports: two
  comparable super-hubs, seven regional hubs, 30 gateways. Capacities, costs and volumes are
  synthetic and sized for millions of pieces per day.
- Forecasting moves to per-product national Holt-Winters with top-down lane shares.
- Scenarios: Base, Peak season +25%, Peak +25% + 300k flex lift, Hub weather: MEM −40%.
- Accent colour switches to electric lime (#e6ff3d).

## [0.2.0] - 2026-12-04

### Added
- HiGHS LP backend via `highspy` (`--solver highs`) behind a solver-neutral `LinearProgram`. Tests
  and evals assert GLOP/HiGHS agreement.
- `flowcast eval`: 22-case offline eval suite with agent tool-selection, argument and grounding
  checks, plus LP invariants. `--live` scores Grok on the same cases.
- Intent-routing offline planner, so the mock exercises the right tools per question.
- Animated web dashboard in `docs/` (vanilla JS, canvas + SVG, no build step) deployed to GitHub
  Pages: particles scaled to optimizer flow, hubs pulsing with utilization, a forecast that draws in
  with empirical 80%/95% bands, tweened transitions between Base / Demand +25% / Flex pool scenario
  solves, dual-value bars and a per-day week strip.
- `flowcast export-web` writes the dashboard JSON from real runs; `scripts/capture.py` records the
  screenshot, GIF and MP4 with headless Chrome and fails on JS errors; Pages workflow.
- `flowcast report`: matplotlib charts, an animated per-day flow map (GIF) and an HTML report.
- `docs/DESIGN.md`, `docs/EVALS.md`, Dockerfile, Makefile, CONTRIBUTING, issue/PR templates.
- Strict typing (`mypy --strict` clean). CI now runs lint, typecheck, tests, evals, both solvers
  and a Docker build.

### Changed
- Network generator places hubs on a ring and spaces nodes apart for readable layouts. Seeded
  outputs differ from 0.1.0.

## [0.1.0] - 2026-12-04

### Added
- Synthetic network and demand generator, Holt-Winters forecaster with a backtest.
- OR-Tools min-cost-flow LP with flex-capacity rebalancing and dual-based marginal values.
- Grok tool-calling agent (xAI API) with an offline mock, MCP server, BM25 playbook retrieval and
  CLI.
