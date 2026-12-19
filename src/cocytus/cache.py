"""Content-addressed pending plans, including mutable runtime inputs."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from cocytus import __version__
from cocytus.db import _read_only, fetch_plan
from cocytus.services import _load_dataset_with_runtime_records


def cache_key(payload: dict, db_path: Path) -> str:
    dataset, committed = _load_dataset_with_runtime_records(
        payload["dataset_dir"], procurement_month=payload.get("procurement_month"),
        budget_inr=payload.get("budget_inr"), db_path=db_path,
    )
    digest = hashlib.sha256(__version__.encode())
    root = Path(__file__).parent
    for path in sorted(root.rglob("*.py")):
        digest.update(str(path.relative_to(root)).encode())
        digest.update(path.read_bytes())
    month_budget = dataset.budget_for_month(dataset.config.procurement_month)
    budget = payload.get("budget_inr")
    effective_budget = budget if budget is not None else (
        month_budget.allocated_budget_inr if month_budget else dataset.config.monthly_budget_inr
    )
    config = dataset.config.model_dump(mode="json")
    config["monthly_budget_inr"] = effective_budget
    material = {
        "code": digest.hexdigest(), "dataset_hash": payload["dataset_hash"],
        "dataset_dir": payload["dataset_dir"], "config": config,
        "committed": committed,
        "monthly_budgets": [row.model_dump(mode="json") for row in dataset.monthly_budgets],
        "batches": sorted(row.model_dump_json() for row in dataset.batches),
        "transit": sorted(row.model_dump_json() for row in dataset.in_transit),
        "overrides": {row["product_id"]: row for row in payload.get("need_overrides", [])},
        "late": {k: sorted(set(v)) for k, v in payload.get("approved_late_suppliers", {}).items() if v},
    }
    return hashlib.sha256(json.dumps(material, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def cached_plan(key: str, db_path: Path):
    with _read_only(db_path) as conn:
        row = conn.execute("SELECT plan_id FROM solve_cache WHERE cache_key=?", (key,)).fetchone()
    if row is None:
        return None
    try:
        plan = fetch_plan(row["plan_id"], db_path=db_path)
    except FileNotFoundError:
        return None
    return plan if plan.status == "pending_approval" else None
