"""Canonical Pydantic v2 SupplyPlan schema for Agent 5 (Coordinator Agent)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from cocytus.budget.schemas import (
    BudgetPlan,
    LineStatus,
    PlanAllocation,
    SupplierDecision,
)
from cocytus.models import Config, Priority
from cocytus.need.schemas import NeedOverrideInput, NeedReport
from cocytus.risk.schemas import RiskFlag, RiskReport
from cocytus.sourcing.schemas import SourcingResult

PlanStatus = Literal["pending_approval", "approved", "rejected", "edited", "superseded"]


class SupplyPlanLine(BaseModel):
    """Single product line inside a SupplyPlan."""

    product_id: str
    product_name: str
    unit: str = ""
    tier: Priority
    net_need: int = Field(ge=0)
    delivery_deadline_days: int = Field(default=30, ge=0)
    need_by_date: date
    stockout_date: date | None = None
    allocations: list[PlanAllocation] = Field(default_factory=list)
    supplier_decisions: list[SupplierDecision] = Field(default_factory=list)
    funded_qty: int = Field(default=0, ge=0)
    shortfall: int = Field(default=0, ge=0)
    overbuy_qty: int = Field(default=0, ge=0)
    cost_inr: float = Field(default=0.0, ge=0)
    arrival_date: date | None = None
    status: LineStatus
    has_late_approved: bool = False
    has_late_alternatives: bool = False
    explanation: str = ""


class ProductCard(BaseModel):
    """Complete per-product explanation card combining all 4 specialist agents."""

    product_id: str
    product_name: str
    unit: str = ""
    tier: Priority
    chosen_suppliers: list[str] = Field(default_factory=list)
    funded_qty: int = Field(default=0, ge=0)
    net_need: int = Field(default=0, ge=0)
    shortfall: int = Field(default=0, ge=0)
    cost_inr: float = Field(default=0.0, ge=0)
    arrival_date: date | None = None
    need_by_date: date
    explanation: str
    supplier_decisions: list[SupplierDecision] = Field(default_factory=list)
    need_calculation_trace: list[str] = Field(default_factory=list)
    risk_flags: list[RiskFlag] = Field(default_factory=list)


class EditHistoryEntry(BaseModel):
    """Audit record of a human modification applied to create a new SupplyPlan version."""

    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    user: str
    edits: list[dict[str, Any]] = Field(default_factory=list)
    reason: str = ""


class SupplyPlan(BaseModel):
    """Unified, verified clinical supply procurement plan."""

    plan_id: str = Field(default_factory=lambda: str(uuid4()))
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    procurement_month: str = ""
    dataset_dir: str
    dataset_hash: str
    status: PlanStatus = "pending_approval"
    version: int = Field(default=1, ge=1)
    parent_plan_id: str | None = None
    config: Config
    need_overrides: list[NeedOverrideInput] = Field(default_factory=list)
    approved_late_suppliers: dict[str, list[str]] = Field(default_factory=dict)
    needs: list[NeedReport]
    sourcing: list[SourcingResult]
    budget_plan: BudgetPlan
    risk_report: RiskReport
    lines: list[SupplyPlanLine]
    cards: list[ProductCard]
    executive_summary: str
    fallback_used: bool = False
    edit_history: list[EditHistoryEntry] = Field(default_factory=list)
    approved_by: str | None = None
    approved_at: datetime | None = None
    approval_note: str | None = None
    rejected_by: str | None = None
    rejected_at: datetime | None = None
    rejection_reason: str | None = None
