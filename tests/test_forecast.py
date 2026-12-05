import numpy as np

from flowcast.forecast import backtest, forecast_series, seasonal_naive, wape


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


def test_network_forecast_per_product(shared_session):
    nf = shared_session.forecast
    assert len(nf.dates) == 7 and [p.product.code for p in nf.products] == ["1DA", "2DA", "3DA"]
    for pf in nf.products:
        assert len(pf.values) == 7 and (np.asarray(pf.values) > 0).all()
        assert 0 < pf.band["q80"] <= pf.band["q95"] < 0.25
        assert pf.backtest_wape["holt_winters"] < 0.08
        # forecasts stay near the product's stated range
        assert pf.product.lo * 0.9 <= min(pf.values) and max(pf.values) <= pf.product.hi * 1.1
    assert nf.dates[nf.peak_day_index()].day_of_week == 0  # Monday peak
    lanes = nf.lane_volumes(nf.peak_day_index())
    assert abs(sum(lanes.values()) - nf.daily_totals().iloc[nf.peak_day_index()]) < 1.0


def test_backtest_keys():
    rng = np.random.default_rng(0)
    hist = 50 + 10 * np.sin(np.arange(70) * 2 * np.pi / 7) + rng.normal(0, 1, 70)
    bt = backtest(hist, 7, 2)
    assert bt["holt_winters"] < 0.1
