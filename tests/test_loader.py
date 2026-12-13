"""Tests for canonical CSV loading, validation, and SHA-256 hashing."""

from __future__ import annotations

from pathlib import Path

import pytest

from cocytus.loader import (
    DataValidationError,
    compute_dataset_hash,
    load_dataset,
    validate_dataset,
)


def test_load_canonical_dataset(canonical_data_dir: Path) -> None:
    ds = load_dataset(canonical_data_dir)
    assert len(ds.products) == 20
    assert len(ds.suppliers) == 8
    assert len(ds.quotes) == 80
    assert ds.config.procurement_month == "2026-12"
    assert len(ds.dataset_hash) == 64
    assert ds.dataset_hash == compute_dataset_hash(canonical_data_dir)


def test_validate_dataset_summary(canonical_data_dir: Path) -> None:
    summary = validate_dataset(canonical_data_dir)
    assert summary["valid"] is True
    assert summary["product_count"] == 20
    assert summary["supplier_count"] == 8
    assert summary["quote_count"] == 80
    assert summary["procurement_month"] == "2026-12"


def test_missing_required_csv_raises(copied_data_dir: Path) -> None:
    (copied_data_dir / "products.csv").unlink()
    with pytest.raises(DataValidationError, match="products.csv"):
        load_dataset(copied_data_dir)


def test_missing_required_column_raises(copied_data_dir: Path) -> None:
    products_csv = copied_data_dir / "products.csv"
    lines = products_csv.read_text(encoding="utf-8").splitlines()
    # Drop the 'priority' header column
    lines[0] = "product_id,name,unit,safety_stock_qty,safety_stock_days"
    products_csv.write_text("\n".join(lines) + "\n", encoding="utf-8")

    with pytest.raises(DataValidationError, match="missing required columns"):
        load_dataset(copied_data_dir)
