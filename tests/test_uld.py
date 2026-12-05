import math

import pytest

from flowcast import uld


def test_hand_checked_counts():
    prof = uld.DEFAULT_PROFILES["2DA"]  # 34 x 26 x 18 cm = 0.015912 m3, 2.0 kg
    r = uld.required_ulds(100_000, "AMJ", prof)
    assert r.cube_count == math.ceil(100_000 * 0.015912 / (16.0 * 0.76))  # 131
    assert r.cube_count == 131 and r.weight_count == math.ceil(100_000 * 2.0 / (6800 - 305))
    assert r.required == 131 and r.binding == "cube"
    assert 0.74 < r.cube_util <= 0.76 and r.weight_util < 0.5


def test_required_is_max_of_cube_and_weight():
    prof = uld.DEFAULT_PROFILES["1DA"]
    for code in uld.ULD_TYPES:
        r = uld.required_ulds(54_321, code, prof)
        assert r.required == max(r.cube_count, r.weight_count) and r.binding in ("cube", "weight")


def test_heavy_pieces_flip_to_weight_binding():
    prof = uld.DEFAULT_PROFILES["2DA"]
    light = uld.required_ulds(50_000, "AKE", prof)
    heavy = uld.required_ulds(50_000, "AKE", prof, avg_kg=9.0)
    assert light.binding == "cube" and heavy.binding == "weight" and heavy.required > light.required


def test_target_vs_historical_utilization_saves_ulds():
    prof = uld.DEFAULT_PROFILES["3DA"]
    r = uld.required_ulds(250_000, "AMJ", prof)
    assert r.required_at_hist > r.required and r.saved_vs_hist == r.required_at_hist - r.required
    flat = uld.required_ulds(250_000, "AMJ", prof, cube_util=prof.hist_util)
    assert flat.required == r.required_at_hist and flat.saved_vs_hist == 0


def test_zero_and_invalid_inputs():
    prof = uld.DEFAULT_PROFILES["1DA"]
    assert uld.required_ulds(0, "AKE", prof).required == 0
    with pytest.raises(ValueError):
        uld.required_ulds(10, "AKE", prof, cube_util=1.5)


def test_plan_mix_totals_and_recommendation():
    plan = uld.plan_mix({"1DA": 100_000, "2DA": 150_000, "3DA": 60_000})
    t = plan["totals"]
    assert t["ulds"] == t["main"] + t["lower"] and t["saved_vs_hist"] >= 0
    assert 0 < plan["main_share"] < 1
    assert "ULDs" in uld.recommendation(plan)
    assert uld.deck_share(uld.REFERENCE_AIRCRAFT["Feeder-12"]) == 1.0  # no lower deck


def test_fleet_types_match_the_shared_size_classes():
    ref = uld.REFERENCE_AIRCRAFT
    assert {k: v.payload_kg / 1000 for k, v in ref.items()} == {
        "Heavy-100": 100,
        "Large-65": 65,
        "Medium-45": 45,
        "Feeder-12": 12,
    }
    for a in ref.values():
        assert a.volume_m3 > 0 and a.main_type in uld.ULD_TYPES and a.lower_type in uld.ULD_TYPES


def test_export_config_is_json_ready_and_carrier_neutral():
    import json

    cfg = json.dumps(uld.export_config()).lower()
    assert "iata" in cfg and "synthetic" in cfg
    assert {t["code"] for t in uld.export_config()["types"]} >= {"AKE", "AKH", "AMJ", "AAX", "AMP", "PMC", "PAG"}
