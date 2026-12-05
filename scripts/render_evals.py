"""Render docs/EVALS.md from eval-results.json (written by ``flowcast eval --json-out eval-results.json``)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

HEAD = """# Eval results

Output of `flowcast eval` (offline, backend `{backend}`, seed 7, synthetic data):
**{passed}/{total} passed**.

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
"""


def main(src: str = "eval-results.json", out: str = "docs/EVALS.md") -> int:
    data = json.loads(Path(src).read_text())
    rows = data["results"]
    passed = sum(r["passed"] for r in rows)
    lines = [HEAD.format(backend=data["backend"], passed=passed, total=len(rows))]
    for r in rows:
        lines.append(f"| {r['family']} | `{r['id']}` | {'✅' if r['passed'] else '❌'} | {r['detail']} |\n")
    Path(out).write_text("".join(lines))
    print(f"wrote {out}: {passed}/{len(rows)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:3]))
