# Forecast quality checks

## Benchmark against seasonal naive
A forecast is only useful if it beats seasonal naive (same weekday last week). Report weighted absolute percentage error (WAPE) for both on a rolling-origin backtest and flag any lane where the model loses.

## Volume-weighted error
Weight lane errors by recent volume. A 40% miss on a tiny lane matters less than a 10% miss on a top lane that drives hub sort capacity.

## Bias
Persistent under-forecasting is more expensive than over-forecasting in a capacity-constrained network, because the shortfall turns into unserved volume or expensive bypass moves.
