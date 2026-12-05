# Capacity rebalancing playbook

## When to rebalance
Rebalance when an arc runs at or above 98% planned utilization on the forecast peak day, or when its marginal value (the LP dual on its capacity row) exceeds the unit cost of flexible capacity. A positive marginal value means each extra unit of capacity on that arc lowers total network cost by roughly that amount.

## Where flexible capacity comes from
Typical levers are extra trailers on a linehaul, an added sort wave at a hub, or temporary labor at a destination terminal. Treat them as a shared pool with a per-unit cost and let the optimizer allocate the pool to the arcs with the highest marginal value.

## Guardrails
Never add capacity to an arc whose marginal value is below the flex cost; reroute instead. Prefer adding capacity on trunks between hubs, because consolidated trunk moves have the lowest cost per unit.
