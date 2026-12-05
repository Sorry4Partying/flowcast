import json
from pathlib import Path

import pytest

from flowcast.optimize import optimize_flows
from flowcast.webexport import build_payload, empirical_band

DOCS_JSON = Path(__file__).resolve().parents[1] / "docs" / "data" / "flowcast.json"


def test_payload_matches_optimizer(session):
    p = build_payload(session, flex_pool=100)
    assert set(p["scenarios"]) == {"base", "surge", "flex"}
    assert len(p["days"]) == 7 and len(p["forecast"]["values"]) == 7
    _, vols = session.volumes("peak")
    base = optimize_flows(session.network, vols)
    assert p["scenarios"]["base"]["kpis"]["total_cost"] == pytest.approx(base.total_cost)
    assert p["scenarios"]["flex"]["kpis"]["flex_used"] <= 100 + 1e-6
    arc_ids = {a["id"] for a in p["network"]["arcs"]}
    assert set(p["scenarios"]["surge"]["arcs"]) == arc_ids
    for h, u in p["scenarios"]["base"]["hubs"].items():
        assert 0 <= u <= 1 + 1e-9, h
    json.dumps(p)  # serialisable


def test_empirical_band_is_ordered(session):
    band = empirical_band(session, folds=3)
    assert band["samples"] == 21
    assert 0 < band["q80"] <= band["q95"] < 1


def test_committed_dashboard_data_is_well_formed():
    """docs/data/flowcast.json must exist and carry the keys the web app reads."""
    d = json.loads(DOCS_JSON.read_text())
    assert d["meta"]["data"] == "synthetic"
    for key in ("network", "history", "forecast", "scenarios", "days", "agent", "evals"):
        assert key in d
    assert d["evals"]["passed"] == d["evals"]["total"]
