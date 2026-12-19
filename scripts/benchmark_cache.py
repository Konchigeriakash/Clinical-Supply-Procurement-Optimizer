"""Measure end-to-end cold and warm jobs on the bundled dataset."""
import json
import statistics
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient

from cocytus.api import create_app


def measure(client, budget):
    started = time.perf_counter()
    response = client.post("/api/run", json={"dataset_dir": str(Path("data").resolve()), "budget_inr": budget})
    response.raise_for_status()
    job = response.json()
    while time.perf_counter() - started < 45:
        job = client.get(f"/api/jobs/{job['job_id']}").json()
        if job["status"] == "done":
            return (time.perf_counter() - started) * 1000, job
        assert job["status"] in {"queued", "running"}, job
        time.sleep(0.005)
    raise RuntimeError("Job did not finish")


if __name__ == "__main__":
    cold, warm = [], []
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        app = create_app(data_dir=Path("data").resolve(), runtime_datasets_dir=root / "datasets",
                         plans_dir=root / "plans", orders_dir=root / "orders",
                         audit_log_path=root / "audit.jsonl", db_path=root / "db.sqlite")
        with TestClient(app) as client:
            for i in range(6):
                elapsed, first = measure(client, 160000 + i * 1000)
                cached, second = measure(client, 160000 + i * 1000)
                assert not first["cache_hit"] and second["cache_hit"]
                assert first["plan_id"] == second["plan_id"]
                cold.append(round(elapsed, 2))
                warm.append(round(cached, 2))
    print("COCYTUS_CACHE_BENCHMARK", json.dumps({"cold_ms": cold, "warm_ms": warm,
          "cold_median_ms": statistics.median(cold), "warm_median_ms": statistics.median(warm)}))
