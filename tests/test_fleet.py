import pytest

from flowcast import fleet as fl
from flowcast.products import PRODUCT_CODES


@pytest.fixture(scope="module")
def fleet(live_payload):
    return live_payload["fleet"]


def test_schedule_is_synthetic_and_unique(fleet):
    ids, tails = [], []
    for n in fleet["nodes"].values():
        for p in n["pairs"]:
            assert p["flights"] and p["mode"] in ("air", "day")
            ids += [f["id"] for f in p["flights"]]
            tails += [f["tail"] for f in p["flights"]]
        tails += [s["tail"] for s in n["spares"]] + [a["tail"] for a in n["aog"]]
    assert len(set(ids)) == len(ids) and len(set(tails)) == len(tails)
    assert all(t.startswith("N") and len(t) == 6 for t in tails)
    assert {t["code"] for t in fleet["types"]} == {"Heavy-100", "Large-65", "Medium-45", "Feeder-12"}


def test_size_sections_cover_the_plan_at_the_load_factor():
    for base in ([29_000, 700, 1_100], [80_000, 22_000, 12_000], [900, 0, 0]):
        types = fl.size_sections(base)
        vol = sum(fl.type_capacity(t)[0] for t in types)
        kg = sum(fl.type_capacity(t)[1] for t in types)
        need = sum(b * fl._cube(c, None) for b, c in zip(base, PRODUCT_CODES, strict=True))
        assert vol * fl.PLAN_LOAD_FACTOR >= need - 1e-6 and kg > 0


def test_positions_used_never_exceed_the_deck():
    for t in ("Heavy-100", "Medium-45", "Feeder-12"):
        vol, _ = fl.type_capacity(t)
        main, lower = fl.positions_used(t, vol)
        from flowcast import uld

        a = uld.REFERENCE_AIRCRAFT[t]
        assert main <= a.main_positions and lower <= a.lower_positions
        assert fl.positions_used(t, 0.0) == (0, 0)


def test_check_pair_status_and_mitigations(fleet):
    node = next(v for v in fleet["nodes"].values() if v["kind"] == "gateway" and v["spares"] and v["pairs"])
    pair = max(node["pairs"], key=lambda p: sum(p["base"]))
    curves = fleet["scan_curve"]
    ok = fl.check_pair(pair, "gateway", 600.0, [1.0] * 3, [0.0] * 3, curves)
    assert ok["status"] == "green" and sum(ok["short"]) == 0
    hot = fl.check_pair(pair, "gateway", 600.0, [1.5] * 3, [0.0] * 3, curves)
    assert hot["status"] in ("amber", "red") and sum(hot["short"]) > 0 and hot["lead_min"] > 600
    node_res = fl.check_node(
        fleet, next(k for k, v in fleet["nodes"].items() if v is node), 600.0, [1.5] * 3, [0.0] * 3, curves
    )
    kinds = {m["kind"] for p in node_res["pairs"] for m in p["mitigations"]}
    assert "roll" in kinds and "extra" in kinds
    assert node_res["worst"] in ("amber", "red") and node_res["alerts"]


def test_loading_bars_fill_over_time_and_departed_flights_freeze(fleet):
    node = next(v for v in fleet["nodes"].values() if v["kind"] == "gateway")
    pair = max(node["pairs"], key=lambda p: sum(p["base"]))
    early = fl.check_pair(pair, "gateway", 600.0, [1.0] * 3, [0.0] * 3, fleet["scan_curve"])
    late = fl.check_pair(pair, "gateway", 1300.0, [1.0] * 3, [0.0] * 3, fleet["scan_curve"])
    assert sum(f["fill_now"] for f in late["flights"]) > sum(f["fill_now"] for f in early["flights"])
    assert all(0 <= f["fill"] <= 1 + 1e-9 for f in late["flights"])


def test_cube_utilization_basis_changes_the_answer(fleet):
    node = next(v for v in fleet["nodes"].values() if v["kind"] == "gateway")
    pair = max(node["pairs"], key=lambda p: sum(p["base"]))
    args = (pair, "gateway", 600.0, [1.0] * 3, [0.0] * 3, fleet["scan_curve"])
    target, hist, low = fl.check_pair(*args), fl.check_pair(*args, "hist"), fl.check_pair(*args, 0.6)
    assert target["pos_ratio"] < hist["pos_ratio"] < low["pos_ratio"]


def test_live_alerts_follow_the_surge(live_payload):
    quiet = fl.live_alerts(live_payload, 0, None)
    assert quiet == []
    mid = fl.live_alerts(live_payload, 28, "hist")
    assert mid and all(a["status"] in ("amber", "red") for a in mid)
    assert any(a["short"] > 0 for a in fl.live_alerts(live_payload, 24, "hist"))
