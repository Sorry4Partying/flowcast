# Forecast quality checks

## Benchmark against seasonal naive
A forecast is only useful if it beats seasonal naive (same weekday last week). Report weighted absolute percentage error (WAPE) for both on a rolling-origin backtest, per service level.

## Volume-weighted error
Weight errors by recent volume. A miss on 2DA, the largest product, moves more pieces than the same percentage miss on 3DA, and drives hub sort capacity.

## Bias
Persistent under-forecasting is more expensive than over-forecasting in a capacity-constrained network, because the shortfall turns into missed commitments or expensive charters.
