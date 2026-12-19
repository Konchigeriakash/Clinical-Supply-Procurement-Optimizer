# Rolling-origin forecast evaluation

The [CI backtest](https://github.com/Konchigeriakash/Cocytus/actions/runs/50463310212) compares the previous calendar month's usage (naive) with the average of up to six preceding contiguous observed months. Both predict one month ahead, using exactly the same observed targets. We never use target or future observations.

| Dataset | Products | Origins | Naive MAE (units) | SMA MAE (units) | Naive WAPE | SMA WAPE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Canonical | 20 | 100 | 12.400 | 10.733 | 2.33% | 2.01% |
| Derived clinical sample | 25 | 125 | 113.576 | 105.158 | 21.34% | 19.76% |

Twenty and twenty-five observed targets respectively could not be predicted because there was no immediately preceding observed calendar month. The implementation resets the SMA window after a gap and never substitutes zero for missing records. Observed zero demand remains a real observation. WAPE is summed absolute error divided by summed actual demand, undefined when the denominator is zero.

These small, six-month samples are not evidence of clinical forecast accuracy or future performance. WAPE aggregates heterogeneous item units, so it is dominated by larger-volume products; per-product and longer-horizon evaluations would be necessary before operational use. The procurement forecast calculation remains unchanged.

Reproduce from the repository root:

```bash
python -m cocytus.backtest --data-dir data
python -m cocytus.backtest --data-dir data/real_world_clinical
```
