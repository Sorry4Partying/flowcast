import pytest

from flowcast.network import Arc, Network, Node
from flowcast.optimize import optimize_flows, what_if_capacity


def tiny() -> Network:
    """O -> D directly (expensive, small) or via hub H (cheap, capacity 50)."""
    nodes = {k: Node(k, kind, 0, 0) for k, kind in [("O", "origin"), ("H", "hub"), ("D", "dest")]}
    arcs = {
        ("O", "H"): Arc("O", "H", 50, 1.0, 1),
        ("H", "D"): Arc("H", "D", 100, 1.0, 1),
        ("O", "D"): Arc("O", "D", 30, 5.0, 1),
    }
    return Network(nodes, arcs, [("O", "D")])


def test_prefers_cheap_path_until_capacity():
    res = optimize_flows(tiny(), {("O", "D"): 70})
    assert res.status == "optimal"
    assert res.path_flows["O-H-D"] == pytest.approx(50)
    assert res.path_flows["O-D"] == pytest.approx(20)
    assert res.total_cost == pytest.approx(50 * 2 + 20 * 5)
    # One more unit on O->H saves 5 - 2 = 3.
    top = res.bottlenecks()[0]
    assert top.arc == "O->H" and top.marginal_value == pytest.approx(3.0)


def test_unserved_when_no_capacity():
    res = optimize_flows(tiny(), {("O", "D"): 100}, unserved_penalty=60)
    assert res.unserved == pytest.approx(20)
    assert res.service_level == pytest.approx(0.8)


def test_flex_pool_relieves_bottleneck():
    base = optimize_flows(tiny(), {("O", "D"): 70})
    flex = optimize_flows(tiny(), {("O", "D"): 70}, flex_pool=20, flex_cost=1.0)
    assert flex.flex_used == pytest.approx(20)
    assert flex.total_cost < base.total_cost


def test_what_if():
    out = what_if_capacity(tiny(), {("O", "D"): 70}, ("O", "H"), 10)
    assert out["cost_delta"] == pytest.approx(-30)


def test_synthetic_network_solves(session):
    session.ensure_forecast(7)
    _, vols = session.volumes("peak")
    res = optimize_flows(session.network, vols)
    assert res.status == "optimal"
    assert res.served + res.unserved == pytest.approx(res.demand)
    assert all(a.flow <= a.capacity + a.added + 1e-6 for a in res.arcs)


@pytest.mark.parametrize("solver", ["glop", "highs"])
def test_backends_agree_on_tiny_network(solver):
    res = optimize_flows(tiny(), {("O", "D"): 70}, solver=solver)
    assert res.solver == solver
    assert res.total_cost == pytest.approx(200)
    assert res.bottlenecks()[0].marginal_value == pytest.approx(3.0)


def test_glop_and_highs_match_on_synthetic_network(session):
    session.ensure_forecast(7)
    _, vols = session.volumes("peak")
    for flex in (0.0, 200.0):
        a = optimize_flows(session.network, vols, flex_pool=flex, solver="glop")
        b = optimize_flows(session.network, vols, flex_pool=flex, solver="highs")
        assert a.total_cost == pytest.approx(b.total_cost, rel=1e-7)
        assert a.unserved == pytest.approx(b.unserved, abs=1e-6)


def test_unknown_solver_rejected():
    with pytest.raises(ValueError):
        optimize_flows(tiny(), {("O", "D"): 1}, solver="nope")  # type: ignore[arg-type]
