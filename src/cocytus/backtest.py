"""Rolling-origin one-month demand backtest, separate from procurement decisions."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from dataclasses import dataclass

from cocytus.loader import DEFAULT_DATA_DIR, load_dataset
from cocytus.models import Usage


@dataclass(frozen=True)
class ForecastObservation:
    product_id: str
    month: str
    actual: int
    naive: float
    moving_average: float


def month_index(month: str) -> int:
    year, number = map(int, month.split("-"))
    return year * 12 + number - 1


def rolling_origin(usage: list[Usage], window: int) -> tuple[list[ForecastObservation], int]:
    """Evaluate known months using only contiguous observations preceding the target."""
    if window < 1:
        raise ValueError("window must be positive")
    series: dict[str, dict[int, Usage]] = defaultdict(dict)
    for record in usage:
        index = month_index(record.month)
        if index in series[record.product_id]:
            raise ValueError(f"Duplicate usage record for {record.product_id} {record.month}")
        series[record.product_id][index] = record
    observations = []
    skipped = 0
    for product_id, records in sorted(series.items()):
        for target, actual in sorted(records.items()):
            previous = target - 1
            if previous not in records:
                skipped += 1
                continue
            history = []
            for offset in range(1, window + 1):
                if target - offset not in records:
                    break
                history.append(records[target - offset].units)
            observations.append(ForecastObservation(
                product_id, actual.month, actual.units, float(history[0]), sum(history) / len(history)
            ))
    return observations, skipped


def summarize(observations: list[ForecastObservation], model: str) -> dict:
    if model not in {"naive", "moving_average"}:
        raise ValueError("Unknown forecast model")
    errors = [abs(getattr(row, model) - row.actual) for row in observations]
    total = sum(row.actual for row in observations)
    return {
        "observations": len(observations),
        "mae": sum(errors) / len(errors) if errors else None,
        "wape_pct": 100 * sum(errors) / total if total else None,
    }


def backtest(usage: list[Usage], window: int) -> dict:
    rows, skipped = rolling_origin(usage, window)
    return {
        "window": window,
        "missing_month_policy": "Skip targets without a previous calendar month; reset moving average after gaps; never impute missing usage as zero.",
        "skipped_observed_targets": skipped,
        "products_evaluated": len({row.product_id for row in rows}),
        "naive": summarize(rows, "naive"),
        "moving_average": summarize(rows, "moving_average"),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR))
    parser.add_argument("--window", type=int, default=None)
    args = parser.parse_args()
    dataset = load_dataset(args.data_dir)
    result = backtest(dataset.usage, args.window if args.window is not None else dataset.config.forecast_window_months)
    print("COCYTUS_BACKTEST " + json.dumps({"dataset": args.data_dir, **result}, sort_keys=True))


if __name__ == "__main__":
    main()
