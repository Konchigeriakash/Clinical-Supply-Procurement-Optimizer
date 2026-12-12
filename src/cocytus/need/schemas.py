"""Pydantic v2 schema for Agent 1 (Need Agent) output."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from cocytus.models import Priority

NeedFlag = Literal[
    "expiring_soon",
    "expired_stock_excluded",
    "healthy",
    "covered_by_in_transit",
    "partial_in_transit",
    "late_in_transit",
    "manual_override",
]

NEED_FLAGS: tuple[NeedFlag, ...] = (
    "expiring_soon",
    "expired_stock_excluded",
    "healthy",
    "covered_by_in_transit",
    "partial_in_transit",
    "late_in_transit",
    "manual_override",
)


class NeedOverrideInput(BaseModel):
    """User-supplied modification to a product's calculated requirement before sourcing."""

    product_id: str
    net_need: int | None = Field(default=None, ge=0)
    delivery_deadline_days: int | None = Field(default=None, ge=0)
    tier: Priority | None = None
    note: str = ""


class NeedReport(BaseModel):
    """Structured need assessment for a single clinical product."""

    product_id: str
    product_name: str = ""
    unit: str = ""
    tier: Priority
    forecasted_monthly_consumption: float = Field(default=0.0, ge=0)
    daily_demand: float = Field(ge=0)
    usable_stock: float = Field(ge=0)
    expired_stock: float = Field(default=0.0, ge=0)
    projected_waste: float = Field(ge=0)
    in_transit_qty: int = Field(ge=0)
    safety_stock_qty: int = Field(default=0, ge=0)
    stockout_date: date | None = None
    delivery_deadline_days: int = Field(default=30, ge=0)
    need_by_date: date
    days_of_cover: float | None = Field(default=None, ge=0)
    net_need: int = Field(ge=0)
    calculated_net_need: int = Field(default=0, ge=0)
    calculated_deadline_days: int = Field(default=30, ge=0)
    manual_override: bool = False
    override_note: str = ""
    flags: list[NeedFlag] = Field(default_factory=list)
    calculation_trace: list[str] = Field(default_factory=list)
    explanation: str = ""
    fallback_used: bool = False
