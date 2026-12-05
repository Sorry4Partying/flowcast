import numpy as np

from flowcast.demand import generate_demand
from flowcast.network import generate_network


def test_network_is_reproducible():
    a, b = generate_network(seed=1), generate_network(seed=1)
    assert a.arcs == b.arcs
    assert a.summary()["lanes"] == 6 * 8


def test_every_lane_has_a_path(small_network):
    for o, d in small_network.lanes:
        paths = small_network.paths(o, d)
        assert paths, f"no path for {o}->{d}"
        for p in paths:
            assert p[0] == o and p[-1] == d
            assert len(set(p)) == len(p)  # loop-free


def test_demand_shape_and_weekly_seasonality(small_network, small_demand):
    assert set(small_demand.columns) == {"date", "origin", "dest", "volume"}
    assert len(small_demand) == len(small_network.lanes) * 70
    assert (small_demand.volume >= 0).all()
    by_dow = small_demand.groupby(small_demand.date.dt.day_of_week).volume.mean()
    assert by_dow[0] > by_dow[6] * 1.5  # Monday well above Sunday


def test_demand_seeded():
    net = generate_network(n_origins=2, n_hubs=1, n_dests=2)
    a = generate_demand(net, days=14, seed=9)
    b = generate_demand(net, days=14, seed=9)
    assert np.allclose(a.volume, b.volume)
