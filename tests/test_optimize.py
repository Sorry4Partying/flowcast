import pytest

from flowcast.network import Arc, Network, Node
from flowcast.optimize import optimize_flows, what_if_capacity


def tiny() -> Network:
    """SEA -> MIA for next-day air, via SDF (cheap, 50 pieces of lift) or via MEM (dearer)."""

    def node(code: str, kind: str, home: str | None = None) -> Node:
        return Node(code, kind, code, 0.0, 0.0, 0.0, 0.0, home)

    nodes = {
        "SDF": node("SDF", "superhub"),
        "MEM": node("MEM", "superhub"),
        "SEA": node("SEA", "gateway", "OAK"),
        "MIA": node("MIA", "gateway", "PHL"),
    }
    arcs = {
        a.key: a
        for a in [
            Arc("SEA", "SDF", "air", 50, 1.0, 1),
            Arc("SDF", "MIA", "air", 200, 1.0, 1),
            Arc("SEA", "MEM", "air", 200, 2.5, 1),
            Arc("MEM", "MIA", "air", 200, 1.5, 1),
        ]
    }
    return Network(nodes, arcs, [("SEA", "MIA")], {"SDF": 1000, "MEM": 1000})


VOL = {("SEA", "MIA", "1DA"): 70.0}


def test_prefers_cheap_path_until_capacity():
    res = optimize_flows(tiny(), VOL)
    assert res.status == "optimal"
    sdf = next(a for a in res.arcs if a.arc == "SEA->SDF")
    mem = next(a for a in res.arcs if a.arc == "SEA->MEM")
    assert sdf.flow == pytest.approx(50) and mem.flow == pytest.approx(20)
    # 50 x (2.0 + sort) + 20 x (4.0 + sort)
    assert res.total_cost == pytest.approx(50 * 2.22 + 20 * 4.22)
    top = res.bottlenecks()[0]
    assert top.arc == "SEA->SDF" and top.marginal_value == pytest.approx(2.0)
    assert sdf.by_product["1DA"] == pytest.approx(50)


def test_unserved_and_service_level():
    net = tiny()
    res = optimize_flows(net, VOL, sort_overrides={"SDF": 40, "MEM": 20})
    assert res.unserved == pytest.approx(10)
    assert res.service_level == pytest.approx(60 / 70)
    assert {h.hub: h.utilization for h in res.hubs}["SDF"] == pytest.approx(1.0)


def test_flex_pool_relieves_bottleneck():
    base = optimize_flows(tiny(), VOL)
    flex = optimize_flows(tiny(), VOL, flex_pool=20, flex_cost=0.5)
    assert flex.flex_used == pytest.approx(20)
    assert flex.total_cost == pytest.approx(base.total_cost - 20 * (2.0 - 0.5))


def test_what_if():
    out = what_if_capacity(tiny(), VOL, ("SEA", "SDF", "air"), 10)
    assert out["cost_delta"] == pytest.approx(-20)


def test_synthetic_network_solves_with_commitments(shared_session, peak_volumes):
    res = optimize_flows(shared_session.network, peak_volumes)
    assert res.status == "optimal"
    assert res.demand > 5_000_000  # millions of pieces
    assert res.served + res.unserved == pytest.approx(res.demand)
    assert all(a.flow <= a.capacity + a.added + 1e-3 for a in res.arcs)
    assert all(a.flow < 1 for a in res.arcs if a.mode != "air" and a.by_product.get("1DA", 0) > 1) is True
    one = next(p for p in res.products if p.product == "1DA")
    assert one.service_level > 0.999


def test_next_day_air_never_rides_the_ground(shared_session, peak_volumes):
    res = optimize_flows(shared_session.network, {k: v * 1.25 for k, v in peak_volumes.items()})
    for a in res.arcs:
        if a.mode != "air":
            assert a.by_product.get("1DA", 0.0) < 1e-6
    # under stress, deferred products give way first
    sl = {p.product: p.service_level for p in res.products}
    assert sl["1DA"] >= sl["2DA"] >= sl["3DA"]


@pytest.mark.parametrize("solver", ["glop", "highs"])
def test_backends_agree_on_tiny_network(solver):
    res = optimize_flows(tiny(), VOL, solver=solver)
    assert res.solver == solver
    assert res.total_cost == pytest.approx(50 * 2.22 + 20 * 4.22)
    assert res.bottlenecks()[0].marginal_value == pytest.approx(2.0)


def test_glop_and_highs_match_on_synthetic_network(shared_session, peak_volumes):
    for flex in (0.0, 150_000.0):
        a = optimize_flows(shared_session.network, peak_volumes, flex_pool=flex, solver="glop")
        b = optimize_flows(shared_session.network, peak_volumes, flex_pool=flex, solver="highs")
        assert a.total_cost == pytest.approx(b.total_cost, rel=1e-6)
        assert a.unserved == pytest.approx(b.unserved, abs=1.0)


def test_unknown_solver_rejected():
    with pytest.raises(ValueError):
        optimize_flows(tiny(), VOL, solver="nope")  # type: ignore[arg-type]
