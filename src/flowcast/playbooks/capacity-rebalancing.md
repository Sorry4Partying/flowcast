# Capacity rebalancing playbook

## When to add lift
Add lift when an overnight air leg runs at or above 98% planned utilization on the forecast peak day, or when its marginal value (the LP dual on its capacity row) exceeds the per-piece cost of flexible lift. A positive marginal value means each extra piece of capacity on that leg lowers total network cost by roughly that amount.

## Where flexible lift comes from
Typical levers are an ad-hoc charter, an up-gauge to a larger aircraft on the same rotation, or an extra section on a busy gateway. Treat them as a shared pool with a per-piece cost and let the optimizer allocate the pool to the legs with the highest marginal value.

## Guardrails
Never add lift to a leg whose marginal value is below the flex cost; reroute instead. Lift only helps if the hub sort it feeds has room, so check hub sort utilization before buying aircraft.
