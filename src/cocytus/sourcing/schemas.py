"""Pydantic v2 schemas for Agent 2 (Sourcing Agent) output."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

EligibilityCode = Literal[
    "ELIGIBLE_ON_TIME",
    "LATE_ALTERNATIVE",
    "SUPPLIER_INELIGIBLE",
    "LOW_RELIABILITY",
    "EXPIRED_QUOTE",
    "OUT_OF_STOCK",
    "INSUFFICIENT_STOCK",
]

SourcingStatus = Literal[
    "ON_TIME_OPTIONS_FOUND",
    "PARTIAL_ON_TIME_ONLY",
    "LATE_ONLY",
    "NO_ORDER_NEEDED",
    "NO_VIABLE_SUPPLIER",
]


class QuoteEvaluation(BaseModel):
    """Per-supplier quotation evaluation for a single product."""

    supplier_id: str
    supplier_name: str
    eligible_supplier: bool
    reliability_pct: float = Field(ge=0, le=100)
    unit_price_inr: float = Field(gt=0)
    min_order_qty: int = Field(ge=1)
    pack_size: int = Field(default=1, ge=1)
    effective_moq: int = Field(ge=1)
    max_available_qty: int = Field(ge=0)
    effective_max_qty: int = Field(ge=0)
    lead_days: int = Field(ge=0)
    delay_days: int = Field(ge=0)
    total_days: int = Field(ge=0)
    arrival_date: date
    additional_cost_inr: float = Field(default=0.0, ge=0)
    valid_until: date | None = None
    in_stock: bool
    eligibility_code: EligibilityCode
    is_on_time: bool
    is_late_alternative: bool
    days_late: int = Field(default=0, ge=0)
    estimated_qty_for_need: int = Field(default=0, ge=0)
    estimated_total_cost_inr: float = Field(default=0.0, ge=0)
    reason: str


class Allocation(BaseModel):
    """Single supplier allocation inside a candidate SupplierOption."""

    supplier_id: str
    qty: int = Field(ge=1)
    unit_price_inr: float = Field(gt=0)
    additional_cost_inr: float = Field(default=0.0, ge=0)
    cost_inr: float = Field(ge=0)
    arrival_date: date
    arrival_days: int = Field(ge=0)
    reliability_pct: float = Field(ge=0, le=100)
    is_late: bool = False


class SupplierOption(BaseModel):
    """Feasible procurement option (single-supplier or split) identified by Sourcing Agent."""

    option_label: str = ""
    allocations: list[Allocation] = Field(min_length=1)
    total_qty: int = Field(ge=1)
    covered_qty: int = Field(ge=0)
    shortfall_qty: int = Field(default=0, ge=0)
    partial_supply: bool = False
    total_cost_inr: float = Field(ge=0)
    overbuy_qty: int = Field(default=0, ge=0)
    overbuy_cost_inr: float = Field(default=0.0, ge=0)
    reliability_pct: float = Field(ge=0, le=100)
    arrival_days: int = Field(ge=0)
    arrival_date: date
    is_split: bool = False
    is_on_time: bool = True


class SourcingResult(BaseModel):
    """Complete Sourcing Agent output for one product (no permanent purchase decision)."""

    product_id: str
    product_name: str = ""
    net_need: int = Field(ge=0)
    delivery_deadline_days: int = Field(ge=0)
    deadline: date
    status: SourcingStatus
    quote_evaluations: list[QuoteEvaluation] = Field(default_factory=list)
    on_time_options: list[SupplierOption] = Field(default_factory=list)
    late_options: list[SupplierOption] = Field(default_factory=list)
    eligible_on_time_count: int = Field(default=0, ge=0)
    late_alternative_count: int = Field(default=0, ge=0)
    total_on_time_capacity: int = Field(default=0, ge=0)
    missing_quotes: bool = False
    calculation_trace: list[str] = Field(default_factory=list)
    summary_text: str = ""
    fallback_used: bool = False
