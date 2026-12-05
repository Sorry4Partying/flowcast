import json

from flowcast.products import PRODUCTS
from flowcast.webexport import ARC_FIELDS, build_payload


def test_payload_is_complete_and_in_pieces(session):
    p = build_payload(session, evals=(26, 26))
    json.dumps(p)
    assert p["meta"]["data"] == "synthetic" and p["meta"]["units"] == "pieces"
    assert set(p["scenarios"]) == {"base", "surge", "flex", "weather"} and p["order"][0] == "base"
    n_arcs = len(p["network"]["arcs"])
    for s in p["scenarios"].values():
        assert len(s["arcs"]) == n_arcs and all(len(r) == len(ARC_FIELDS) for r in s["arcs"])
        assert s["kpis"]["demand"] > 5_000_000
        assert set(s["products"]) == {q.code for q in PRODUCTS}
    assert len(p["days"]) == 7
    # flex scenario uses flex lift and beats the same-demand surge plan
    assert p["scenarios"]["flex"]["kpis"]["flex_used"] > 0
    assert p["scenarios"]["flex"]["kpis"]["total_cost"] < p["scenarios"]["surge"]["kpis"]["total_cost"]
    assert p["scenarios"]["weather"]["kpis"]["unserved"] > p["scenarios"]["base"]["kpis"]["unserved"]
    # per-product forecasts with bands, within the stated ranges
    for q in PRODUCTS:
        f = p["forecast"]["by_product"][q.code]
        assert len(f["values"]) == 7 and 0 < f["band"]["q80"] <= f["band"]["q95"]
        assert all(q.lo * 0.9 <= v <= q.hi * 1.1 for v in f["values"])
        assert all(q.lo <= v <= q.hi for v in p["history"]["by_product"][q.code])


def test_arcs_have_projected_paths_and_airports_are_labelled(session):
    p = build_payload(session)
    for a in p["network"]["arcs"][:20]:
        assert len(a["path"]) >= 2 and all(0 <= x <= 960 and 0 <= y <= 600 for x, y in a["path"])
    codes = {a["code"] for a in p["airports"]}
    assert {"SDF", "MEM", "ONT", "LAX", "BUR", "PSP"} <= codes
    roles = {a["code"]: a["role"] for a in p["airports"]}
    assert roles["SDF"] == roles["MEM"] == "superhub"
    assert next(a for a in p["airports"] if a["code"] == "ONT")["prominent"] is True
    assert p["evals"] is None
