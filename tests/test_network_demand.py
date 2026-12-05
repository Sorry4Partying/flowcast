import numpy as np
import pytest

from flowcast.demand import WEEKLY_INDEX, generate_demand
from flowcast.geo import haversine_km, project
from flowcast.network import GATEWAYS, REGIONAL_HUBS, SUPER_HUBS, airports, arc_label, parse_arc
from flowcast.products import PRODUCT_BY_CODE, PRODUCTS


def test_airports_are_real_continental_locations():
    apts = airports()
    assert len(apts) >= 40
    for a in apts.values():
        assert 24 < a.lat < 50 and -125 < a.lon < -66, a
    # every major California airport is present, with ONT included
    for code in [
        "ONT",
        "BUR",
        "LAX",
        "LGB",
        "SAN",
        "SNA",
        "SBD",
        "FAT",
        "MHR",
        "OAK",
        "SFO",
        "SJC",
        "SMF",
        "PSP",
        "BFL",
        "SCK",
    ]:
        assert code in apts
    assert apts["SDF"].faa_cargo_rank_2023 is not None


def test_projection_fits_frame():
    for a in airports().values():
        x, y = project(a.lon, a.lat)
        assert 0 <= x <= 960 and 0 <= y <= 600
    # west is left, north is up
    assert project(-122.4, 37.6)[0] < project(-73.8, 40.6)[0]
    assert project(-80.3, 25.8)[1] > project(-122.3, 47.4)[1]
    assert haversine_km(-85.74, 38.17, -89.98, 35.04) == pytest.approx(515, rel=0.05)  # SDF-MEM


def test_network_structure(network):
    s = network.summary()
    assert s["super_hubs"] == len(SUPER_HUBS) == 2
    assert s["regional_hubs"] == len(REGIONAL_HUBS)
    assert s["gateways"] == len(GATEWAYS)
    assert set(s["arcs_by_mode"]) == {"air", "day", "ground"}
    # both super-hubs carry comparable sort capacity: neither dominates
    sdf, mem = network.sort_capacity["SDF"], network.sort_capacity["MEM"]
    assert 0.6 < sdf / mem < 1.6
    for g in GATEWAYS:
        assert network.nodes[g].home in REGIONAL_HUBS


def test_arc_label_round_trip(network):
    for key in list(network.arcs)[:50]:
        assert parse_arc(arc_label(key)) == key
    with pytest.raises(ValueError):
        parse_arc("not an arc")


def test_paths_respect_product_rules(network):
    one, three = PRODUCT_BY_CODE["1DA"], PRODUCT_BY_CODE["3DA"]
    p1 = network.paths("SEA", "MIA", one)
    assert p1 and all(network.arcs[k].mode == "air" for path in p1 for k in path)
    assert len(network.paths("SEA", "MIA", three)) >= len(p1)


@pytest.mark.parametrize("seed", [11, 12, 13])
def test_product_volumes_stay_in_range(network, seed):
    """Every generated day of every product stays inside its stated pieces/day range."""
    d = generate_demand(network, days=182, seed=seed)
    nat = d.national_frame()
    for p in PRODUCTS:
        assert nat[p.code].min() >= p.lo and nat[p.code].max() <= p.hi, p.code
    assert PRODUCT_BY_CODE["1DA"].lo == 1_000_000 and PRODUCT_BY_CODE["1DA"].hi == 2_000_000
    assert PRODUCT_BY_CODE["2DA"].lo == 2_000_000 and PRODUCT_BY_CODE["2DA"].hi == 3_000_000
    assert PRODUCT_BY_CODE["3DA"].lo == 750_000 and PRODUCT_BY_CODE["3DA"].hi == 1_250_000


def test_weekly_pattern_and_lane_split(demand):
    nat = demand.national_frame()
    by_dow = nat.groupby(nat.index.day_of_week).mean().sum(axis=1)
    assert by_dow.idxmax() == 0  # Monday peak
    assert by_dow[6] == by_dow.min()  # Sunday lightest
    assert WEEKLY_INDEX[0] == 1.0
    # lane shares sum to one per day and product; lane volumes sum to the national total
    assert np.allclose(demand.shares.sum(axis=1), 1.0)
    vols = demand.lane_volumes(-1)
    total = sum(v for (_, _, p), v in vols.items() if p == "1DA")
    assert total == pytest.approx(nat["1DA"].iloc[-1], rel=1e-6)


def test_demand_is_seeded(network):
    a = generate_demand(network, days=30, seed=3).national
    b = generate_demand(network, days=30, seed=3).national
    assert np.array_equal(a, b)
