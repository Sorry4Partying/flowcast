# Peak-day planning

## Plan to the peak, staff to the curve
Build the network plan against the forecast peak day of the horizon, then staff each day to its own forecast. Weekday-heavy demand usually peaks Monday, while weekend days can run at less than half of peak.

## Surge buffers
Hold a surge buffer of 8-12% on hub outbound arcs during promotional or weather-recovery periods. Surges show up as sudden lane-level jumps of 30-80% that a smoothing forecaster will lag on for several days.

## Unserved volume
Any unserved volume in the plan is a service failure. Price it well above the most expensive reroute so the optimizer only leaves volume unserved when there is physically no path with capacity.
