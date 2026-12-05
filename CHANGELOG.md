# Changelog

All notable changes to this project are documented here. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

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
