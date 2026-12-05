import numpy as np

from flowcast.forecast import backtest, forecast_network, forecast_series, seasonal_naive, wape


def test_seasonal_naive_repeats_last_week():
    hist = np.arange(14, dtype=float)
    assert list(seasonal_naive(hist, 9)) == [7, 8, 9, 10, 11, 12, 13, 7, 8]


def test_wape():
    assert wape(np.array([10.0, 10.0]), np.array([8.0, 12.0])) == 0.2
    assert wape(np.zeros(3), np.ones(3)) == 0.0


def test_short_series_falls_back():
    fc, method = forecast_series(np.ones(10), 7)
    assert method == "seasonal_naive" and len(fc) == 7


def test_holt_winters_tracks_clean_seasonality():
    t = np.arange(84)
    hist = 100 + 30 * np.sin(2 * np.pi * t / 7)
    fc, method = forecast_series(hist, 7)
    truth = 100 + 30 * np.sin(2 * np.pi * np.arange(84, 91) / 7)
    assert method == "holt_winters"
    assert wape(truth, fc) < 0.05


def test_network_forecast(small_network, small_demand):
    nf = forecast_network(small_demand, small_network.lanes, horizon=7, backtest_folds=2)
    assert len(nf.dates) == 7 and len(nf.by_lane) == len(small_network.lanes)
    assert all((v >= 0).all() for v in nf.by_lane.values())
    assert 0 <= nf.peak_day_index() < 7
    assert set(nf.backtest_wape) == {"holt_winters", "seasonal_naive"}
    assert len(nf.to_frame()) == 7 * len(small_network.lanes)


def test_backtest_keys():
    rng = np.random.default_rng(0)
    hist = 50 + 10 * np.sin(np.arange(70) * 2 * np.pi / 7) + rng.normal(0, 1, 70)
    bt = backtest(hist, 7, 2)
    assert bt["holt_winters"] < 0.1
