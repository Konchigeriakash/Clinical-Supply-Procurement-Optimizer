"""Canonical CSV loading, cross-file validation, and SHA-256 dataset hashing."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import TypeVar

import pandas as pd
from pydantic import BaseModel, ValidationError

from cocytus.models import (
    Batch,
    Config,
    Dataset,
    InTransit,
    MonthlyBudgetRecord,
    Product,
    PurchaseOrderRecord,
    Quote,
    QuoteHistory,
    Supplier,
    Usage,
)

ModelT = TypeVar("ModelT", bound=BaseModel)

DEFAULT_DATA_DIR = Path("data")

CORE_CSV_FILES: tuple[str, ...] = (
    "products.csv",
    "suppliers.csv",
    "stock_batches.csv",
    "usage_history.csv",
    "supplier_quotes.csv",
    "in_transit.csv",
    "config.csv",
    "quote_history.csv",
)

LEDGER_CSV_FILES: tuple[str, ...] = (
    "monthly_budget.csv",
    "purchase_orders.csv",
)

CSV_FILES: tuple[str, ...] = CORE_CSV_FILES + LEDGER_CSV_FILES

_REQUIRED_COLUMNS: dict[str, tuple[str, ...]] = {
    "products.csv": (
        "product_id",
        "name",
        "priority",
        "unit",
        "safety_stock_qty",
        "safety_stock_days",
    ),
    "suppliers.csv": (
        "supplier_id",
        "name",
        "eligible",
        "reliability_pct",
        "default_lead_days",
        "location",
    ),
    "stock_batches.csv": ("product_id", "batch_id", "qty", "expiry_date"),
    "usage_history.csv": ("product_id", "month", "units"),
    "supplier_quotes.csv": (
        "product_id",
        "supplier_id",
        "unit_price_inr",
        "min_order_qty",
        "pack_size",
        "lead_days",
        "delay_days",
        "additional_cost_inr",
        "valid_until",
        "in_stock",
        "max_available_qty",
    ),
    "in_transit.csv": ("product_id", "supplier_id", "qty", "arrival_date"),
    "config.csv": ("key", "value"),
    "quote_history.csv": (
        "product_id",
        "supplier_id",
        "previous_unit_price_inr",
        "previous_date",
    ),
    "monthly_budget.csv": ("month", "allocated_budget_inr", "committed_budget_inr"),
    "purchase_orders.csv": (
        "po_number",
        "plan_id",
        "month",
        "supplier_id",
        "product_id",
        "product_name",
        "qty",
        "unit_price_inr",
        "additional_cost_inr",
        "total_cost_inr",
        "order_date",
        "expected_arrival_date",
        "is_late_approved",
        "status",
    ),
}

_REQUIRED_CONFIG_KEYS: tuple[str, ...] = (
    "planning_date",
    "monthly_budget_inr",
    "order_cycle_days",
    "forecast_window_months",
    "min_reliability_critical",
    "min_reliability_essential",
    "min_reliability_routine",
    "expiry_warning_days",
    "quote_jump_threshold_pct",
)


class DataValidationError(ValueError):
    """Raised when an input CSV file, schema, or cross-file reference fails validation."""


def compute_dataset_hash(data_dir: str | Path = DEFAULT_DATA_DIR) -> str:
    """Return deterministic SHA-256 hex digest over all core input CSV files in data_dir."""
    directory = Path(data_dir)
    hasher = hashlib.sha256()
    for filename in CORE_CSV_FILES + ("monthly_budget.csv",):
        file_path = directory / filename
        hasher.update(filename.encode("utf-8"))
        hasher.update(b"\x00")
        if file_path.is_file():
            hasher.update(file_path.read_bytes())
        hasher.update(b"\x00")
    return hasher.hexdigest()


def _read_csv_frame(data_dir: Path, filename: str, *, required: bool = True) -> pd.DataFrame | None:
    path = data_dir / filename
    if not path.is_file():
        if required:
            raise DataValidationError(f"{filename}: file not found in {data_dir}")
        return None

    try:
        df = pd.read_csv(path, dtype=str, keep_default_na=False)
    except Exception as exc:
        raise DataValidationError(f"{filename}: failed to read CSV ({exc})") from exc

    df.columns = [str(col).strip() for col in df.columns]
    expected = _REQUIRED_COLUMNS[filename]
    missing = [col for col in expected if col not in df.columns]
    if missing:
        raise DataValidationError(
            f"{filename}: missing required columns: {', '.join(missing)}"
        )
    return df


def _format_pydantic_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err.get("loc", ()))
        msg = err.get("msg", "invalid value")
        parts.append(f"{loc}: {msg}" if loc else msg)
    return "; ".join(parts)


def _parse_bool_strict(raw: str, filename: str, row_num: int, field_name: str) -> bool:
    normalized = raw.strip().lower()
    if normalized in {"true", "1", "yes"}:
        return True
    if normalized in {"false", "0", "no"}:
        return False
    raise DataValidationError(
        f"{filename} row {row_num}: invalid boolean for '{field_name}': '{raw}'"
    )


def _parse_rows(
    df: pd.DataFrame,
    filename: str,
    model_cls: type[ModelT],
    *,
    bool_fields: tuple[str, ...] = (),
    nullable_fields: tuple[str, ...] = (),
) -> list[ModelT]:
    items: list[ModelT] = []
    for idx, row in df.iterrows():
        row_num = int(idx) + 2
        payload: dict[str, object] = {col: str(val).strip() for col, val in row.items()}
        for bool_col in bool_fields:
            if bool_col in payload:
                payload[bool_col] = _parse_bool_strict(
                    str(payload[bool_col]), filename, row_num, bool_col
                )
        for null_col in nullable_fields:
            if null_col in payload and payload[null_col] == "":
                payload[null_col] = None
        try:
            items.append(model_cls.model_validate(payload))
        except ValidationError as exc:
            raise DataValidationError(
                f"{filename} row {row_num}: {_format_pydantic_error(exc)}"
            ) from exc
    return items


def _parse_config(df: pd.DataFrame) -> Config:
    raw_params: dict[str, str] = {}
    param_rows: dict[str, int] = {}

    for idx, row in df.iterrows():
        row_num = int(idx) + 2
        key = str(row["key"]).strip()
        value = str(row["value"]).strip()
        if not key:
            raise DataValidationError(f"config.csv row {row_num}: empty key")
        if key in raw_params:
            raise DataValidationError(f"config.csv row {row_num}: duplicate key '{key}'")
        raw_params[key] = value
        param_rows[key] = row_num

    missing = [k for k in _REQUIRED_CONFIG_KEYS if k not in raw_params]
    if missing:
        raise DataValidationError(
            f"config.csv: missing required keys: {', '.join(missing)}"
        )

    parsed_payload: dict[str, object] = dict(raw_params)
    try:
        return Config.model_validate(parsed_payload)
    except ValidationError as exc:
        err = exc.errors()[0]
        field_name = str(err["loc"][0]) if err.get("loc") else ""
        row_num = param_rows.get(field_name)
        prefix = f"config.csv row {row_num}" if row_num is not None else "config.csv"
        raise DataValidationError(f"{prefix}: {_format_pydantic_error(exc)}") from exc


def _validate_cross_file(
    products: list[Product],
    suppliers: list[Supplier],
    batches: list[Batch],
    usage: list[Usage],
    quotes: list[Quote],
    in_transit: list[InTransit],
    quote_history: list[QuoteHistory],
    monthly_budgets: list[MonthlyBudgetRecord],
) -> None:
    seen_products: dict[str, int] = {}
    for idx, prod in enumerate(products):
        row_num = idx + 2
        if prod.product_id in seen_products:
            raise DataValidationError(
                f"products.csv row {row_num}: duplicate product_id '{prod.product_id}' "
                f"(first seen at row {seen_products[prod.product_id]})"
            )
        seen_products[prod.product_id] = row_num
    product_ids = set(seen_products)

    seen_suppliers: dict[str, int] = {}
    for idx, sup in enumerate(suppliers):
        row_num = idx + 2
        if sup.supplier_id in seen_suppliers:
            raise DataValidationError(
                f"suppliers.csv row {row_num}: duplicate supplier_id '{sup.supplier_id}' "
                f"(first seen at row {seen_suppliers[sup.supplier_id]})"
            )
        seen_suppliers[sup.supplier_id] = row_num
    supplier_ids = set(seen_suppliers)

    seen_batches: dict[tuple[str, str], int] = {}
    for idx, batch in enumerate(batches):
        row_num = idx + 2
        if batch.product_id not in product_ids:
            raise DataValidationError(
                f"stock_batches.csv row {row_num}: unknown product_id '{batch.product_id}'"
            )
        batch_key = (batch.product_id, batch.batch_id)
        if batch_key in seen_batches:
            raise DataValidationError(
                f"stock_batches.csv row {row_num}: duplicate (product_id, batch_id) {batch_key} "
                f"(first seen at row {seen_batches[batch_key]})"
            )
        seen_batches[batch_key] = row_num

    for idx, rec in enumerate(usage):
        if rec.product_id not in product_ids:
            raise DataValidationError(
                f"usage_history.csv row {idx + 2}: unknown product_id '{rec.product_id}'"
            )

    seen_quotes: dict[tuple[str, str], int] = {}
    for idx, quote in enumerate(quotes):
        row_num = idx + 2
        if quote.product_id not in product_ids:
            raise DataValidationError(
                f"supplier_quotes.csv row {row_num}: unknown product_id '{quote.product_id}'"
            )
        if quote.supplier_id not in supplier_ids:
            raise DataValidationError(
                f"supplier_quotes.csv row {row_num}: unknown supplier_id '{quote.supplier_id}'"
            )
        pair = (quote.product_id, quote.supplier_id)
        if pair in seen_quotes:
            raise DataValidationError(
                f"supplier_quotes.csv row {row_num}: duplicate quote for {pair} "
                f"(first seen at row {seen_quotes[pair]})"
            )
        seen_quotes[pair] = row_num

    for idx, transit in enumerate(in_transit):
        row_num = idx + 2
        if transit.product_id not in product_ids:
            raise DataValidationError(
                f"in_transit.csv row {row_num}: unknown product_id '{transit.product_id}'"
            )
        if transit.supplier_id not in supplier_ids:
            raise DataValidationError(
                f"in_transit.csv row {row_num}: unknown supplier_id '{transit.supplier_id}'"
            )

    for idx, hist in enumerate(quote_history):
        row_num = idx + 2
        if hist.product_id not in product_ids:
            raise DataValidationError(
                f"quote_history.csv row {row_num}: unknown product_id '{hist.product_id}'"
            )
        if hist.supplier_id not in supplier_ids:
            raise DataValidationError(
                f"quote_history.csv row {row_num}: unknown supplier_id '{hist.supplier_id}'"
            )

    seen_months: dict[str, int] = {}
    for idx, mb in enumerate(monthly_budgets):
        row_num = idx + 2
        if mb.month in seen_months:
            raise DataValidationError(
                f"monthly_budget.csv row {row_num}: duplicate month '{mb.month}'"
            )
        seen_months[mb.month] = row_num


def load_dataset(data_dir: str | Path = DEFAULT_DATA_DIR) -> Dataset:
    """Load, validate, and cross-check all CSV files in data_dir."""
    directory = Path(data_dir)
    if not directory.is_dir():
        raise DataValidationError(f"Dataset directory not found: {directory}")

    frames: dict[str, pd.DataFrame] = {}
    for filename in CORE_CSV_FILES:
        df = _read_csv_frame(directory, filename, required=True)
        assert df is not None
        frames[filename] = df

    mb_df = _read_csv_frame(directory, "monthly_budget.csv", required=False)
    po_df = _read_csv_frame(directory, "purchase_orders.csv", required=False)

    config = _parse_config(frames["config.csv"])
    products = _parse_rows(frames["products.csv"], "products.csv", Product)
    suppliers = _parse_rows(
        frames["suppliers.csv"],
        "suppliers.csv",
        Supplier,
        bool_fields=("eligible",),
    )
    batches = _parse_rows(frames["stock_batches.csv"], "stock_batches.csv", Batch)
    usage = _parse_rows(frames["usage_history.csv"], "usage_history.csv", Usage)
    quotes = _parse_rows(
        frames["supplier_quotes.csv"],
        "supplier_quotes.csv",
        Quote,
        bool_fields=("in_stock",),
        nullable_fields=("valid_until",),
    )
    in_transit = _parse_rows(frames["in_transit.csv"], "in_transit.csv", InTransit)
    quote_history = _parse_rows(
        frames["quote_history.csv"], "quote_history.csv", QuoteHistory
    )
    monthly_budgets = (
        _parse_rows(mb_df, "monthly_budget.csv", MonthlyBudgetRecord)
        if mb_df is not None
        else []
    )
    purchase_orders = (
        _parse_rows(
            po_df,
            "purchase_orders.csv",
            PurchaseOrderRecord,
            bool_fields=("is_late_approved",),
        )
        if po_df is not None
        else []
    )

    if not products:
        raise DataValidationError("products.csv: must contain at least one product")
    if not suppliers:
        raise DataValidationError("suppliers.csv: must contain at least one supplier")

    _validate_cross_file(
        products=products,
        suppliers=suppliers,
        batches=batches,
        usage=usage,
        quotes=quotes,
        in_transit=in_transit,
        quote_history=quote_history,
        monthly_budgets=monthly_budgets,
    )

    dataset_hash = compute_dataset_hash(directory)
    return Dataset(
        config=config,
        products=products,
        suppliers=suppliers,
        batches=batches,
        usage=usage,
        quotes=quotes,
        in_transit=in_transit,
        quote_history=quote_history,
        monthly_budgets=monthly_budgets,
        purchase_orders=purchase_orders,
        dataset_hash=dataset_hash,
    )


def validate_dataset(data_dir: str | Path = DEFAULT_DATA_DIR) -> dict[str, object]:
    """Validate dataset and return a structured readiness summary for UI setup checks."""
    ds = load_dataset(data_dir)
    active_month = ds.config.procurement_month
    mb = ds.budget_for_month(active_month)
    return {
        "valid": True,
        "dataset_dir": str(Path(data_dir).resolve()),
        "dataset_hash": ds.dataset_hash,
        "planning_date": ds.config.planning_date.isoformat(),
        "procurement_month": active_month,
        "product_count": len(ds.products),
        "supplier_count": len(ds.suppliers),
        "eligible_supplier_count": sum(1 for s in ds.suppliers if s.eligible),
        "quote_count": len(ds.quotes),
        "usage_row_count": len(ds.usage),
        "batch_count": len(ds.batches),
        "in_transit_count": len(ds.in_transit),
        "allocated_budget_inr": mb.allocated_budget_inr if mb else ds.config.monthly_budget_inr,
        "committed_budget_inr": mb.committed_budget_inr if mb else 0.0,
        "available_budget_inr": (
            mb.remaining_budget_inr if mb else ds.config.monthly_budget_inr
        ),
    }
