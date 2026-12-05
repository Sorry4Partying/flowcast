# Bottleneck response

## Read the duals first
Sort constrained arcs by marginal value. The top arc is where one more unit of capacity buys the most. Utilization alone is misleading: an arc can be 100% full with zero marginal value if a near-equal-cost alternative path exists.

## Direct bypass arcs
Small direct origin-to-destination arcs are expensive per unit but relieve hub load. If a direct arc is saturated with high marginal value, check whether the hub path it bypasses is also near capacity before adding capacity.

## Explain the trade-off
Every recommendation should state the cost delta, the service impact (unserved volume), and which lanes move to a different path.
