"""Measure dataset-scoped incoming stock lookup on disposable synthetic SQLite data."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import time
from pathlib import Path

from cocytus.db import init_db, query_incoming_po_stock

DATASETS = 100
ROWS_PER_DATASET = 1000
SAMPLES = 30


def main() -> None:
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        db = root / "benchmark.db"
        init_db(db)
        target = str((root / "dataset-50").resolve())
        with sqlite3.connect(db) as conn:
            conn.executemany(
                """INSERT INTO incoming_po_stock
                   (plan_id, po_number, dataset_dir, product_id, supplier_id, qty, arrival_date)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    (f"plan-{d}-{i}", f"PO-{i:05}", str(root / f"dataset-{d}"),
                     f"P{i % 20}", "S1", 1 + i % 100, f"2027-01-{(i % 28) + 1:02}")
                    for d in range(DATASETS) for i in range(ROWS_PER_DATASET)
                ),
            )
            conn.execute("ANALYZE")
            plan = [row[3] for row in conn.execute(
                """EXPLAIN QUERY PLAN SELECT plan_id, po_number, dataset_dir, product_id,
                   supplier_id, qty, arrival_date FROM incoming_po_stock
                   WHERE dataset_dir = ? ORDER BY arrival_date ASC, po_number ASC""", (target,),
            )]
        for _ in range(5):
            assert len(query_incoming_po_stock(target, db_path=db)) == ROWS_PER_DATASET
        durations = []
        for _ in range(SAMPLES):
            start = time.perf_counter()
            rows = query_incoming_po_stock(target, db_path=db)
            durations.append((time.perf_counter() - start) * 1000)
            assert len(rows) == ROWS_PER_DATASET
        durations.sort()
        print("COCYTUS_BENCHMARK " + json.dumps({
            "total_rows": DATASETS * ROWS_PER_DATASET, "returned_rows": len(rows),
            "samples": SAMPLES, "p50_ms": durations[14], "p95_ms": durations[28], "query_plan": plan,
        }))


if __name__ == "__main__":
    main()
