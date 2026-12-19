# Scaling and limitations

Cocytus is a local single-process prototype. The following scenarios are projections of workload increases, not clinical readiness or production capacity claims.

| Area | At 10× workload | At 100× workload |
| --- | --- | --- |
| Solving | More products and quotes increase integer variables and constraints; log per-stage status and elapsed time, bound solves, inspect gaps. | Consider solver decomposition or specialized algorithms only if measured time or feasibility requires it. Preserve tier precedence. |
| SQLite writes | One writer serializes approvals. Measure transaction wait and use short transactions. | If independent concurrent clinics genuinely need higher write capacity, evaluate a server database with transactional budget reservations. |
| Inventory | More receipt events require indexed dataset queries and reconciled batch IDs; current batches are receipt-derived snapshots. | An inventory system would need consumption/dispensing, adjustments, expiry and batch reconciliation as first-class movements. |
| Forecasts | Collect longer, contiguous histories and backtest by product and time period. | Evaluate distribution shift and model uncertainty, with clinical validation and monitoring before any operational use. |
| Artifacts | Generate PDF bytes on demand; clean regenerable files as needed. | Profile PDF generation and consider durable storage/caching when downloads materially affect latency. |
| Deployment | Keep the prototype on loopback. | Multi-user operation requires authentication, authorization, tenant isolation, audit controls, and operational validation as separate work. |

Measure wall-clock solver time, gap/stage status, SQLite write lock wait, read query plans and forecast MAE/WAPE. The current synthetic benchmarks cover narrow development workloads only.


## Async solve jobs

One in-process worker claims queued jobs atomically in SQLite. Running jobs found after restart are marked failed rather than silently retried; clients can submit a new idempotency key. Completion and plan persistence share a transaction. The worker enforces the solver's 30-second limit and rejects results that complete beyond its wall-clock allowance. Native solver calls are cooperative; a thread cannot forcibly interrupt an arbitrary blocked operation. At measured saturation, move the same job contract to a separate bounded worker process, with leases/heartbeats and controlled retries before considering any external broker.

## Cached scenarios and copilot

The cache is a SQLite lookup of verified pending plans. At higher scale measure growth, add retention, and use a consistent database snapshot for cache inputs across distributed workers. The copilot uses the same job queue and an explicit approval endpoint; model calls can eventually move to a bounded pool if observed queue delays justify it.
