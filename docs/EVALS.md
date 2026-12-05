# Eval results

Output of `flowcast eval` (offline, backend `mock`, seed 7, synthetic data):
**22/22 passed**.

Case definitions live in [`src/flowcast/evaluation.py`](../src/flowcast/evaluation.py), and the
methodology is in [DESIGN.md §6](DESIGN.md#6-evaluation). Offline, agent cases score the
rule-based `MockPlanner`. Run `flowcast eval --live` with `XAI_API_KEY` set to score Grok on the
same cases.

| Family | Case | Result | Detail |
| --- | --- | --- | --- |
| agent | `forecast-only` | ✅ | tools: forecast_volume |
| agent | `network-size` | ✅ | tools: network_summary |
| agent | `what-if-add` | ✅ | tools: forecast_volume, what_if_capacity, optimize_network, search_playbook |
| agent | `what-if-cut` | ✅ | tools: forecast_volume, what_if_capacity, optimize_network, search_playbook |
| agent | `stress-pct` | ✅ | tools: forecast_volume, optimize_network, search_playbook |
| agent | `stress-x` | ✅ | tools: forecast_volume, optimize_network, search_playbook |
| agent | `flex-alloc` | ✅ | tools: forecast_volume, optimize_network, search_playbook |
| agent | `playbook-surge` | ✅ | tools: search_playbook |
| agent | `playbook-bypass` | ✅ | tools: search_playbook |
| agent | `full-plan` | ✅ | tools: forecast_volume, optimize_network, search_playbook |
| agent | `forecast-quality` | ✅ | tools: forecast_volume |
| agent | `bottleneck-value` | ✅ | tools: forecast_volume, optimize_network, search_playbook |
| optimizer | `invariants-base-glop` | ✅ | ok |
| optimizer | `invariants-flex300-glop` | ✅ | ok |
| optimizer | `invariants-surge1.4-glop` | ✅ | ok |
| optimizer | `monotone-flex` | ✅ | ok |
| optimizer | `monotone-demand` | ✅ | ok |
| optimizer | `what-if-add-capacity` | ✅ | ok |
| optimizer | `dual-predicts-cost` | ✅ | ok |
| optimizer | `surge-unserved` | ✅ | ok |
| optimizer | `invariants-flex300-highs` | ✅ | ok |
| optimizer | `glop-highs-agree` | ✅ | ok |

Regenerate with `make eval`.
