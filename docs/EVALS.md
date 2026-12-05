# Eval results

Output of `flowcast eval` (offline, backend `mock`, seed 7, synthetic data):
**26/26 passed**.

Case definitions live in [`src/flowcast/evaluation.py`](../src/flowcast/evaluation.py), and the
methodology is in [DESIGN.md §7](DESIGN.md#7-evaluation). Offline, agent cases score the
rule-based `MockPlanner`. Run `flowcast eval --live` with `XAI_API_KEY` set to score Grok on the
same cases.

Thresholds for the pieces-scale model: flex pools of 0 / 50k / 150k / 300k pieces, a +5,000-piece
capacity what-if, a dual check with ε = 10 pieces and 0.5 cost-unit tolerance, a 1.6× surge that must
leave pieces unserved, and a 40% MEM sort cut that must be respected and push volume to SDF.

| Family | Case | Result | Detail |
| --- | --- | --- | --- |
| agent | `forecast-only` | ✅ | tools: forecast_volume |
| agent | `network-size` | ✅ | tools: network_summary |
| agent | `what-if-add` | ✅ | tools: forecast_volume, what_if_capacity, optimize_network, search_playbook |
| agent | `what-if-cut` | ✅ | tools: forecast_volume, what_if_capacity, optimize_network, search_playbook |
| agent | `what-if-ground` | ✅ | tools: what_if_capacity |
| agent | `stress-pct` | ✅ | tools: forecast_volume, optimize_network, search_playbook |
| agent | `stress-x` | ✅ | tools: forecast_volume, optimize_network, search_playbook |
| agent | `flex-alloc` | ✅ | tools: forecast_volume, optimize_network |
| agent | `hub-weather` | ✅ | tools: forecast_volume, optimize_network, search_playbook |
| agent | `playbook-surge` | ✅ | tools: search_playbook |
| agent | `playbook-ground` | ✅ | tools: search_playbook |
| agent | `full-plan` | ✅ | tools: forecast_volume, optimize_network, search_playbook |
| agent | `forecast-quality` | ✅ | tools: forecast_volume |
| agent | `bottleneck-value` | ✅ | tools: forecast_volume, optimize_network, search_playbook |
| optimizer | `invariants-base-glop` | ✅ | ok |
| optimizer | `invariants-flex300k-glop` | ✅ | ok |
| optimizer | `invariants-surge1.4-glop` | ✅ | ok |
| optimizer | `monotone-flex` | ✅ | ok |
| optimizer | `monotone-demand` | ✅ | ok |
| optimizer | `what-if-add-capacity` | ✅ | ok |
| optimizer | `dual-predicts-cost` | ✅ | ok |
| optimizer | `surge-unserved` | ✅ | ok |
| optimizer | `service-commitments` | ✅ | ok |
| optimizer | `hub-weather-reroutes` | ✅ | ok |
| optimizer | `invariants-flex300k-highs` | ✅ | ok |
| optimizer | `glop-highs-agree` | ✅ | ok |
