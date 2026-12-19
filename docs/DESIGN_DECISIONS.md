# Design decisions

| Decision | Alternative considered | Reason and trade-off |
| --- | --- | --- |
| Deterministic service modules | Let an LLM select quantities/vendors | Python computes authoritative numbers, supplier eligibility and risk flags; the optional copilot may propose whitelisted scenario settings and supply explanation text only. |
| SMA demand estimate | Complex ML forecasting | Simple, transparent baseline for a short dataset. Rolling-origin backtesting evaluates naive and SMA without changing the planner. |
| FEFO expiry-aware stock simulation | Count every batch as usable | Separates expired and projected-waste inventory and estimates stock coverage. The assumptions are planning approximations. |
| SciPy/HiGHS integer optimization | Greedy cheapest-vendor selection | Enforces pack/MOQ, availability, deadline and global cost constraints while optimizing priorities lexicographically. |
| Sequential objectives with proven locks | Weighted sum of priorities | Explicit tier precedence; later objectives run only after the previous stage is proven optimal. Incomplete solves have explicit status and stage results. |
| SQLite stored monthly cap | Caller-provided scenario budget as policy | The canonical dataset policy is recorded per dataset/month, and approval checks aggregate commitments inside one write transaction. |
| SQLite authoritative approval | Claim status, generate files, then compensate | One durable transaction commits plan, commitment, order index, incoming quantities and audit; files are regenerable. |
| Partial receipts and mandatory expiry | Mark an entire shipment as received | Actual integer quantity reduces outstanding stock with zero over-receipt tolerance. Expiry-dated batches become on-hand as of the planning date. |
| In-memory order downloads | Create files during GET | GET reads SQLite and regenerates response bytes without changing database or artifact files. |
| Local-only API | Public demo with a hastily added auth system | The prototype is intentionally isolated on loopback. Docker publishes only to the host loopback interface. |
| Compound incoming stock index | Full scan and temporary sort | Matches dataset filter and arrival/PO ordering, reducing measured lookup latency at the cost of index maintenance. |

Alternatives describe design trade-offs. Only the documented [forecast](FORECAST_BACKTEST.md) and [performance](PERFORMANCE.md) comparisons have measured results.

## Content-addressed scenarios

Cache only verified pending plans. The key hashes source CSVs, normalized scenario configuration, code, committed budget, stock and inbound receipts. Approved, edited or rejected plans are never reused. Live LLM runs bypass the cache to avoid reusing generated text. SQLite stores the pointer atomically with the plan and job. Scenario comparison submits independent jobs and reads canonical outcomes.

## Optional what-if copilot

Use the existing SDK adapter and durable job/approval flow. See [comparison](COPILOT_DESIGN.md). The model receives no dataset text, and its tool arguments are validated against a strict schema allowing budget and month only. An audit entry captures input, output and validation. Explanations are attached to jobs, separate from canonical plans.
