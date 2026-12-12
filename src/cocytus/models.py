"""Canonical Pydantic v2 domain models for the Clinical Supply Procurement System."""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field, PrivateAttr, field_validator, model_validator

Priority = Literal["critical", "essential", "routine"]

PRIORITY_ORDER: tuple[Priority, ...] = ("critical", "essential", "routine")


def _require_non_empty(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must not be empty")
    return cleaned


class Product(BaseModel):
    """Single product master record from products.csv."""

    product_id: str
    name: str
    priority: Priority
    unit: str
    safety_stock_qty: int = Field(default=0, ge=0)
    safety_stock_days: int = Field(default=0, ge=0)

    @field_validator("product_id", "name", "unit")
    @classmethod
    def _non_empty_strings(cls, value: str, info) -> str:
        return _require_non_empty(value, info.field_name)


class Supplier(BaseModel):
    """Single supplier master record from suppliers.csv."""

    supplier_id: str
    name: str
    eligible: bool = True
    reliability_pct: float = Field(ge=0, le=100)
    default_lead_days: int = Field(default=3, ge=0)
    location: str = ""

    @field_validator("supplier_id", "name")
    @classmethod
    def _non_empty_strings(cls, value: str, info) -> str:
        return _require_non_empty(value, info.field_name)


class Batch(BaseModel):
    """Single inventory batch row from stock_batches.csv."""

    product_id: str
    batch_id: str
    qty: int = Field(ge=0)
    expiry_date: date

    @field_validator("product_id", "batch_id")
    @classmethod
    def _non_empty_strings(cls, value: str, info) -> str:
        return _require_non_empty(value, info.field_name)


class Usage(BaseModel):
    """Single monthly consumption row from usage_history.csv."""

    product_id: str
    month: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    units: int = Field(ge=0)

    @field_validator("product_id")
    @classmethod
    def _non_empty_product_id(cls, value: str, info) -> str:
        return _require_non_empty(value, info.field_name)

    @property
    def year_month(self) -> tuple[int, int]:
        """Return (year, month) as an integer tuple."""
        year_str, month_str = self.month.split("-")
        return int(year_str), int(month_str)


class Quote(BaseModel):
    """Single product-supplier quotation from supplier_quotes.csv."""

    product_id: str
    supplier_id: str
    unit_price_inr: float = Field(gt=0)
    min_order_qty: int = Field(ge=1)
    pack_size: int = Field(default=1, ge=1)
    lead_days: int = Field(ge=0)
    delay_days: int = Field(default=0, ge=0)
    additional_cost_inr: float = Field(default=0.0, ge=0)
    valid_until: date | None = None
    in_stock: bool = True
    max_available_qty: int = Field(ge=0)

    @field_validator("product_id", "supplier_id")
    @classmethod
    def _non_empty_strings(cls, value: str, info) -> str:
        return _require_non_empty(value, info.field_name)

    @property
    def total_days(self) -> int:
        """Return expected total delivery days including known supplier delay."""
        return self.lead_days + self.delay_days


class InTransit(BaseModel):
    """Confirmed incoming shipment from in_transit.csv."""

    product_id: str
    supplier_id: str
    qty: int = Field(gt=0)
    arrival_date: date
    po_number: str = ""

    @field_validator("product_id", "supplier_id")
    @classmethod
    def _non_empty_strings(cls, value: str, info) -> str:
        return _require_non_empty(value, info.field_name)


class QuoteHistory(BaseModel):
    """Prior supplier unit price record from quote_history.csv."""

    product_id: str
    supplier_id: str
    previous_unit_price_inr: float = Field(gt=0)
    previous_date: date

    @field_validator("product_id", "supplier_id")
    @classmethod
    def _non_empty_strings(cls, value: str, info) -> str:
        return _require_non_empty(value, info.field_name)


class MonthlyBudgetRecord(BaseModel):
    """Allocated and committed monthly expenditure from monthly_budget.csv."""

    month: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    allocated_budget_inr: float = Field(ge=0)
    committed_budget_inr: float = Field(default=0.0, ge=0)

    @property
    def remaining_budget_inr(self) -> float:
        """Return unspent allocated budget for the month."""
        return round(max(0.0, self.allocated_budget_inr - self.committed_budget_inr), 2)


class PurchaseOrderRecord(BaseModel):
    """Persisted purchase order line record from purchase_orders.csv."""

    po_number: str
    plan_id: str
    month: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    supplier_id: str
    product_id: str
    product_name: str
    qty: int = Field(ge=1)
    unit_price_inr: float = Field(gt=0)
    additional_cost_inr: float = Field(default=0.0, ge=0)
    total_cost_inr: float = Field(ge=0)
    order_date: date
    expected_arrival_date: date
    is_late_approved: bool = False
    status: str = "SIMULATED, NOT SENT"


class Config(BaseModel):
    """Configurable clinic procurement policies from config.csv."""

    planning_date: date
    procurement_month: str = Field(default="", pattern=r"^(\d{4}-(0[1-9]|1[0-2]))?$")
    monthly_budget_inr: float = Field(ge=0)
    order_cycle_days: int = Field(default=30, ge=1)
    forecast_window_months: int = Field(default=6, ge=1)
    safety_stock_policy: Literal["fixed_qty", "days_of_cover", "max"] = "max"
    safety_stock_days: int = Field(default=0, ge=0)
    delivery_buffer_days: int = Field(default=0, ge=0)
    max_buffer_pct: float = Field(default=20.0, ge=0)
    min_reliability_critical: float = Field(default=90.0, ge=0, le=100)
    min_reliability_essential: float = Field(default=85.0, ge=0, le=100)
    min_reliability_routine: float = Field(default=80.0, ge=0, le=100)
    expiry_warning_days: int = Field(default=14, ge=0)
    quote_jump_threshold_pct: float = Field(default=15.0, ge=0)
    overbuy_warning_days: int = Field(default=60, ge=1)
    low_buffer_days: int = Field(default=1, ge=0)
    max_split_suppliers: int = Field(default=4, ge=1)

    @model_validator(mode="after")
    def _default_month(self) -> Config:
        if not self.procurement_month:
            self.procurement_month = self.planning_date.strftime("%Y-%m")
        return self

    def min_reliability(self, priority: Priority) -> float:
        """Return configured minimum reliability percentage for the given priority tier."""
        mapping: dict[Priority, float] = {
            "critical": self.min_reliability_critical,
            "essential": self.min_reliability_essential,
            "routine": self.min_reliability_routine,
        }
        return mapping[priority]


class Dataset(BaseModel):
    """Complete validated clinical supply dataset snapshot with SHA-256 hash."""

    config: Config
    products: list[Product]
    suppliers: list[Supplier]
    batches: list[Batch]
    usage: list[Usage]
    quotes: list[Quote]
    in_transit: list[InTransit] = Field(default_factory=list)
    quote_history: list[QuoteHistory] = Field(default_factory=list)
    monthly_budgets: list[MonthlyBudgetRecord] = Field(default_factory=list)
    purchase_orders: list[PurchaseOrderRecord] = Field(default_factory=list)
    dataset_hash: str = ""

    _index_sig: tuple[Any, ...] = PrivateAttr(default=())
    _by_id: dict[str, Product] = PrivateAttr(default_factory=dict)
    _suppliers_by_id: dict[str, Supplier] = PrivateAttr(default_factory=dict)
    _batches_by_id: dict[str, list[Batch]] = PrivateAttr(default_factory=dict)
    _usage_by_id: dict[str, list[Usage]] = PrivateAttr(default_factory=dict)
    _quotes_by_id: dict[str, list[Quote]] = PrivateAttr(default_factory=dict)
    _transit_by_id: dict[str, list[InTransit]] = PrivateAttr(default_factory=dict)
    _history_by_id: dict[str, list[QuoteHistory]] = PrivateAttr(default_factory=dict)
    _budgets_by_month: dict[str, MonthlyBudgetRecord] = PrivateAttr(default_factory=dict)

    def _ensure_indexes(self) -> None:
        sig = (
            id(self.products),
            id(self.suppliers),
            id(self.batches),
            id(self.usage),
            id(self.quotes),
            id(self.in_transit),
            id(self.quote_history),
            id(self.monthly_budgets),
            len(self.products),
            len(self.suppliers),
            len(self.batches),
            len(self.usage),
            len(self.quotes),
            len(self.in_transit),
            len(self.quote_history),
            len(self.monthly_budgets),
        )
        if self._index_sig == sig:
            return
        self._by_id = {p.product_id: p for p in self.products}
        self._suppliers_by_id = {s.supplier_id: s for s in self.suppliers}

        batches_map: dict[str, list[Batch]] = {}
        for b in self.batches:
            batches_map.setdefault(b.product_id, []).append(b)
        self._batches_by_id = batches_map

        usage_map: dict[str, list[Usage]] = {}
        for u in self.usage:
            usage_map.setdefault(u.product_id, []).append(u)
        for rows in usage_map.values():
            rows.sort(key=lambda u: u.month)
        self._usage_by_id = usage_map

        quotes_map: dict[str, list[Quote]] = {}
        for q in self.quotes:
            quotes_map.setdefault(q.product_id, []).append(q)
        self._quotes_by_id = quotes_map

        transit_map: dict[str, list[InTransit]] = {}
        for t in self.in_transit:
            transit_map.setdefault(t.product_id, []).append(t)
        self._transit_by_id = transit_map

        hist_map: dict[str, list[QuoteHistory]] = {}
        for qh in self.quote_history:
            hist_map.setdefault(qh.product_id, []).append(qh)
        self._history_by_id = hist_map

        self._budgets_by_month = {b.month: b for b in self.monthly_budgets}
        self._index_sig = sig

    @model_validator(mode="after")
    def _check_refs(self) -> Dataset:
        product_ids = [p.product_id for p in self.products]
        id_set = set(product_ids)
        if len(id_set) != len(product_ids):
            raise ValueError("duplicate product_id in products")

        supplier_ids = [s.supplier_id for s in self.suppliers]
        sup_set = set(supplier_ids)
        if len(sup_set) != len(supplier_ids):
            raise ValueError("duplicate supplier_id in suppliers")

        batch_pairs = [(b.product_id, b.batch_id) for b in self.batches]
        if len(set(batch_pairs)) != len(batch_pairs):
            raise ValueError("duplicate (product_id, batch_id) in stock_batches")

        quote_pairs = [(q.product_id, q.supplier_id) for q in self.quotes]
        if len(set(quote_pairs)) != len(quote_pairs):
            raise ValueError("duplicate (product_id, supplier_id) in supplier_quotes")

        budget_months = [b.month for b in self.monthly_budgets]
        if len(set(budget_months)) != len(budget_months):
            raise ValueError("duplicate month in monthly_budget")

        for table_name in ("batches", "usage", "quotes", "in_transit", "quote_history"):
            for row in getattr(self, table_name):
                if row.product_id not in id_set:
                    raise ValueError(f"{table_name}: unknown product_id '{row.product_id}'")

        for table_name in ("quotes", "in_transit", "quote_history"):
            for row in getattr(self, table_name):
                if row.supplier_id not in sup_set:
                    raise ValueError(f"{table_name}: unknown supplier_id '{row.supplier_id}'")

        return self

    def product_ids(self) -> list[str]:
        """Return product IDs in catalog order."""
        return [p.product_id for p in self.products]

    def product_by_id(self, product_id: str) -> Product:
        """Return the Product record for product_id."""
        self._ensure_indexes()
        product = self._by_id.get(product_id)
        if product is None:
            raise KeyError(f"Unknown product_id: {product_id}")
        return product

    def supplier_by_id(self, supplier_id: str) -> Supplier:
        """Return the Supplier record for supplier_id."""
        self._ensure_indexes()
        supplier = self._suppliers_by_id.get(supplier_id)
        if supplier is None:
            raise KeyError(f"Unknown supplier_id: {supplier_id}")
        return supplier

    def batches_for(self, product_id: str) -> list[Batch]:
        """Return all stock batches for product_id."""
        self.product_by_id(product_id)
        return list(self._batches_by_id.get(product_id, ()))

    def usage_for(self, product_id: str) -> list[Usage]:
        """Return usage history records for product_id sorted chronologically."""
        self.product_by_id(product_id)
        return list(self._usage_by_id.get(product_id, ()))

    def quotes_for(self, product_id: str) -> list[Quote]:
        """Return supplier quotes for product_id."""
        self.product_by_id(product_id)
        return list(self._quotes_by_id.get(product_id, ()))

    def in_transit_for(self, product_id: str) -> list[InTransit]:
        """Return in-transit shipments for product_id."""
        self.product_by_id(product_id)
        return list(self._transit_by_id.get(product_id, ()))

    def quote_history_for(
        self,
        product_id: str,
        supplier_id: str | None = None,
    ) -> list[QuoteHistory]:
        """Return prior quote history entries for product_id (optionally filtered by supplier_id)."""
        self.product_by_id(product_id)
        entries = self._history_by_id.get(product_id, ())
        if supplier_id is None:
            return list(entries)
        return [qh for qh in entries if qh.supplier_id == supplier_id]

    def budget_for_month(self, month: str) -> MonthlyBudgetRecord | None:
        """Return MonthlyBudgetRecord for YYYY-MM if present."""
        self._ensure_indexes()
        return self._budgets_by_month.get(month)
