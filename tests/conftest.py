"""Shared pytest fixtures and synthetic dataset builders for Cocytus tests."""

from __future__ import annotations

import os
import shutil
import tempfile
from datetime import date
from pathlib import Path

import pytest

# Isolate module-level FastAPI import DB initialization away from runtime/cocytus.db
_TEST_SESSION_DB = Path(tempfile.gettempdir()) / "cocytus_pytest_session.db"
os.environ.setdefault("COCYTUS_DB", str(_TEST_SESSION_DB))

from cocytus.loader import DEFAULT_DATA_DIR, load_dataset  # noqa: E402
from cocytus.models import (  # noqa: E402
    Batch,
    Config,
    Dataset,
    InTransit,
    MonthlyBudgetRecord,
    Product,
    Quote,
    QuoteHistory,
    Supplier,
    Usage,
)


@pytest.fixture(scope="session")
def canonical_data_dir() -> Path:
    return DEFAULT_DATA_DIR


@pytest.fixture(scope="session")
def canonical_dataset(canonical_data_dir: Path) -> Dataset:
    return load_dataset(canonical_data_dir)


@pytest.fixture()
def copied_data_dir(tmp_path: Path, canonical_data_dir: Path) -> Path:
    dest = tmp_path / "data"
    shutil.copytree(canonical_data_dir, dest)
    return dest


@pytest.fixture()
def config_factory():
    return make_config


@pytest.fixture()
def dataset_factory():
    return make_dataset


def make_config(
    *,
    planning_date: date = date(2026, 12, 1),
    procurement_month: str = "2026-12",
    monthly_budget_inr: float = 50000.0,
    order_cycle_days: int = 30,
    forecast_window_months: int = 6,
    safety_stock_policy: str = "max",
    safety_stock_days: int = 0,
    delivery_buffer_days: int = 0,
    min_reliability_critical: float = 90.0,
    min_reliability_essential: float = 85.0,
    min_reliability_routine: float = 80.0,
    expiry_warning_days: int = 14,
    quote_jump_threshold_pct: float = 15.0,
    overbuy_warning_days: int = 60,
    low_buffer_days: int = 1,
    max_split_suppliers: int = 4,
) -> Config:
    return Config(
        planning_date=planning_date,
        procurement_month=procurement_month,
        monthly_budget_inr=monthly_budget_inr,
        order_cycle_days=order_cycle_days,
        forecast_window_months=forecast_window_months,
        safety_stock_policy=safety_stock_policy,  # type: ignore[arg-type]
        safety_stock_days=safety_stock_days,
        delivery_buffer_days=delivery_buffer_days,
        min_reliability_critical=min_reliability_critical,
        min_reliability_essential=min_reliability_essential,
        min_reliability_routine=min_reliability_routine,
        expiry_warning_days=expiry_warning_days,
        quote_jump_threshold_pct=quote_jump_threshold_pct,
        overbuy_warning_days=overbuy_warning_days,
        low_buffer_days=low_buffer_days,
        max_split_suppliers=max_split_suppliers,
    )


def make_dataset(
    *,
    config: Config | None = None,
    products: list[Product] | None = None,
    suppliers: list[Supplier] | None = None,
    batches: list[Batch] | None = None,
    usage: list[Usage] | None = None,
    quotes: list[Quote] | None = None,
    in_transit: list[InTransit] | None = None,
    quote_history: list[QuoteHistory] | None = None,
    monthly_budgets: list[MonthlyBudgetRecord] | None = None,
    dataset_hash: str = "test-hash-0001",
) -> Dataset:
    cfg = config or make_config()
    return Dataset(
        config=cfg,
        products=products or [],
        suppliers=suppliers or [],
        batches=batches or [],
        usage=usage or [],
        quotes=quotes or [],
        in_transit=in_transit or [],
        quote_history=quote_history or [],
        monthly_budgets=monthly_budgets or [],
        dataset_hash=dataset_hash,
    )
