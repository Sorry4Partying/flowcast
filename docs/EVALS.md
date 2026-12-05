# Eval results

Output of `flowcast eval` (offline, backend `mock`, seed 7, synthetic data):
**39/39 passed**.

Case definitions live in [`src/flowcast/evaluation.py`](../src/flowcast/evaluation.py) (agent and optimizer) and
[`src/flowcast/evaluation_live.py`](../src/flowcast/evaluation_live.py) (intraday stream and aircraft capacity), and
the methodology is in [DESIGN.md §7](DESIGN.md#7-evaluation). Offline, agent cases score the
rule-based `MockPlanner`. Run `flowcast eval --live` with `XAI_API_KEY` set to score Grok on the
same cases.

Thresholds for the pieces-scale model: flex pools of 0 / 50k / 150k / 300k pieces, a +5,000-piece
capacity what-if, a dual check with ε = 10 pieces and 0.5 cost-unit tolerance, a 1.6× surge that must
leave pieces unserved, and a 40% MEM sort cut that must be respected and push volume to SDF.
Stream thresholds: the nowcast must beat the static forecast by 12:00 and be under 1.5% error by 16:00 on
24 held-out days, the q80 band must cover 65–95% of outcomes, false alarms on forecast-matching days must stay
at or under 20% while a +8% 2DA surge is found at least 80% of the time, and one event must cost under 200 µs.
Capacity thresholds: the plan must fit its own forecast with no warning, projected shortfall must never fall as
demand rises, +30% volume at noon must raise a warning at least 3 h before departure with a mitigation that closes
the gap, overflow must roll 3DA before 1DA, 12 kg pieces must make payload the binding constraint, and the live
scenario must warn by 14:00 without leaving any red alert at end of day.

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
| stream | `stream-conservation` | ✅ | ok |
| stream | `stream-volume-ranges` | ✅ | ok |
| stream | `nowcast-accuracy` | ✅ | scan-stage EOD MAE: static forecast 2.65%, nowcast 2.16% at 12:00, 1.14% at 16:00 |
| stream | `band-coverage` | ✅ | q80 band covered 69% of held-out outcomes at 14:00 |
| stream | `alerts-false-vs-detect` | ✅ | false alarms on 4/24 clean days; +8% 2DA surge found on 24/24, median delay 103 min after the surge starts |
| stream | `event-latency` | ✅ | 74,154 events, 1.8 us/event (545,136 events/s, single thread) |
| stream | `jsonl-roundtrip` | ✅ | ok |
| capacity | `plan-fits-forecast` | ✅ | ok |
| capacity | `shortfall-monotone` | ✅ | ok |
| capacity | `early-warning-lead` | ✅ | ATL->SDF: amber with 11.4 h lead at noon |
| capacity | `priority-rolls-3da-first` | ✅ | ok |
| capacity | `weight-binding` | ✅ | ok |
| capacity | `live-scenario-story` | ✅ | ok |
