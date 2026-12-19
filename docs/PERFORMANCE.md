# Incoming stock query performance

## Bottleneck and change

Incoming stock is loaded by dataset and sorted by arrival date and PO number. The original SQLite plan scanned the complete incoming table and built a temporary B-tree for ordering. An [initial baseline](https://github.com/Konchigeriakash/Cocytus/actions/runs/50463590276) measured a median 5.744 ms on 100,000 synthetic rows.

The index `idx_incoming_dataset_arrival(dataset_dir, arrival_date, po_number)` matches both the filter and ordering, preserving result rows. It adds storage and write maintenance.

## Measured comparison

[Same-run CI evidence](https://github.com/Konchigeriakash/Cocytus/actions/runs/50463726266). Both versions used the same Ubuntu runner, Python 3.11, freshly seeded temporary SQLite databases and 100 datasets with 1,000 incoming rows each. Five warm-up queries preceded 30 sequential measurements of the actual repository function.

| Metric | Before | After |
| --- | ---: | ---: |
| Median (ms) | 9.056 | 2.501 |
| p95 (ms) | 9.533 | 2.612 |
| Returned rows | 1,000 | 1,000 |
| Query plan | Full scan + temporary sort | Dataset index search |

Median latency improved approximately 3.6× on this single synthetic workload. The explain plan confirms the query no longer needs a blocking sort. This benchmark excludes network, UI and solver computation; it does not establish clinic-scale throughput.

Reproduce from the locked Python environment:

```bash
python scripts/benchmark_incoming.py
```

The benchmark writes only to a temporary disposable database. The [workflow](../.github/workflows/performance.yml) compares the pinned pre-index source and the candidate on one runner.

See [FORECAST_BACKTEST.md](FORECAST_BACKTEST.md) for the measured forecast quality experiment; it is separate from query latency.

## Content-addressed cache experiment

[GitHub Actions Python 3.11 run](https://github.com/Konchigeriakash/Cocytus/actions/runs/50465889222/job/155715837141): six cold/warm pairs on the bundled dataset using FastAPI TestClient and a temporary SQLite database, measured from POST to completed polling. Cold median **329.64 ms**, warm median **56.115 ms** (5.87x faster). Cold samples (ms): 315.21, 437.62, 323.99, 304.99, 360.77, 335.29. Warm samples: 63.61, 58.39, 55.49, 56.06, 55.84, 56.17. Run `python scripts/benchmark_cache.py`. This includes polling and local process overhead; it is a small CI benchmark, not a production load test.

A [repeat on the final upgrade](https://github.com/Konchigeriakash/Cocytus/actions/runs/50466380571/job/155717364515) measured cold median **213.645 ms** and warm median **29.705 ms** (7.19×). Cold samples (ms): 192.27, 267.79, 212.96, 192.87, 228.45, 214.33. Warm samples (ms): 27.49, 65.94, 30.38, 34.44, 28.48, 29.03. The different absolute times illustrate CI runner variability.
