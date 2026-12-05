import pytest

from flowcast.demand import generate_demand
from flowcast.network import generate_network
from flowcast.tools import PlanningSession


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    # Tests must never hit the network: force the mock planner.
    monkeypatch.delenv("XAI_API_KEY", raising=False)


@pytest.fixture(scope="session")
def small_network():
    return generate_network(n_origins=3, n_hubs=2, n_dests=4, seed=3)


@pytest.fixture(scope="session")
def small_demand(small_network):
    return generate_demand(small_network, days=70, seed=5)


@pytest.fixture()
def session(small_network, small_demand):
    return PlanningSession(network=small_network, demand=small_demand, backtest_folds=2)
