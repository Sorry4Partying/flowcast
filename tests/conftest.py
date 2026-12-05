import pytest

from flowcast.demand import generate_demand
from flowcast.network import generate_network
from flowcast.tools import PlanningSession


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    # Tests must never hit the network: force the mock planner.
    monkeypatch.delenv("XAI_API_KEY", raising=False)


@pytest.fixture(scope="session")
def network():
    return generate_network(seed=7)


@pytest.fixture(scope="session")
def demand(network):
    return generate_demand(network, days=182, seed=11)


@pytest.fixture(scope="session")
def shared_session(network, demand):
    s = PlanningSession(network=network, demand=demand, backtest_folds=3)
    s.ensure_forecast(7)
    return s


@pytest.fixture()
def session(network, demand, shared_session):
    s = PlanningSession(network=network, demand=demand, backtest_folds=3)
    s.forecast = shared_session.forecast
    return s


@pytest.fixture(scope="session")
def peak_volumes(shared_session):
    return shared_session.volumes("peak")[1]


@pytest.fixture(scope="session")
def live_payload(shared_session):
    from flowcast.liveview import build_live

    return build_live(shared_session)
