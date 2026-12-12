"""SQLite-backed plan store preserving save_plan / load_plan / list_plans interface."""

from __future__ import annotations

import os
from pathlib import Path

from cocytus.coordinator.plan import SupplyPlan
from cocytus.db import (
    fetch_all_plans,
    fetch_plan,
    resolve_db_path,
    upsert_plan,
)

DEFAULT_PLANS_DIR = Path("runtime") / "plans"


def _resolve_store_db(
    plans_dir: str | Path = DEFAULT_PLANS_DIR,
    db_path: str | Path | None = None,
) -> Path:
    if db_path is not None:
        return resolve_db_path(db_path)
    if (os.environ.get("COCYTUS_DB") or os.environ.get("CLINIC_DB") or "").strip():
        return resolve_db_path(None)
    pdir = Path(plans_dir)
    if pdir != DEFAULT_PLANS_DIR:
        return pdir if pdir.suffix == ".db" else (pdir / "cocytus.db")
    return resolve_db_path(None)


def save_plan(
    plan: SupplyPlan,
    plans_dir: str | Path = DEFAULT_PLANS_DIR,
    *,
    db_path: str | Path | None = None,
) -> Path:
    """Persist a SupplyPlan to the SQLite plans table and return the database path."""
    target_db = _resolve_store_db(plans_dir, db_path)
    return upsert_plan(plan, db_path=target_db)


def load_plan(
    plan_id: str,
    plans_dir: str | Path = DEFAULT_PLANS_DIR,
    *,
    db_path: str | Path | None = None,
) -> SupplyPlan:
    """Load the latest version of a SupplyPlan by plan_id from SQLite."""
    clean_id = plan_id[:-5] if plan_id.endswith(".json") else plan_id
    target_db = _resolve_store_db(plans_dir, db_path)
    return fetch_plan(clean_id, db_path=target_db)


def list_plans(
    plans_dir: str | Path = DEFAULT_PLANS_DIR,
    *,
    db_path: str | Path | None = None,
) -> list[SupplyPlan]:
    """Return all saved SupplyPlans from SQLite sorted newest-first."""
    target_db = _resolve_store_db(plans_dir, db_path)
    return fetch_all_plans(db_path=target_db)
