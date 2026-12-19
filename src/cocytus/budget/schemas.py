"""Pydantic v2 schemas for Agent 3 (MILP Budget Optimization Agent)."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from cocytus.models import Priority

LineStatus = Literal["FUNDED", "PARTIAL", "UNMET", "NO_ORDER_NEEDED"]
SupplierDecisionStatus = Literal["SELECTED", "NOT_SELECTED", "REJECTED", "LATE_ALTERNATIVE"]


class PlanAllocation(BaseModel):
    """Single supplier allocation inside a BudgetLineItem."""

    supplier_id: str
    supplier_name: str = ""
    qty: int = Field(ge=1)
    unit_price_inr: float = Field(gt=0)
    additional_cost_inr: float = Field(default=0.0, ge=0)
    cost_inr: float = Field(ge=0)
    arrival_date: date
    arrival_days: int = Field(default=0, ge=0)
    reliability_pct: float = Field(ge=0, le=100)
    is_late_approved: bool = False


class SupplierDecision(BaseModel):
    """Factual selection, non-selection, or rejection explanation for one supplier on a product."""

    supplier_id: str
    supplier_name: str = ""
    status: SupplierDecisionStatus
    allocated_qty: int = Field(default=0, ge=0)
    cost_inr: float = Field(default=0.0, ge=0)
    unit_price_inr: float = Field(gt=0)
    additional_cost_inr: float = Field(default=0.0, ge=0)
    arrival_days: int = Field(ge=0)
    arrival_date: date
    reliability_pct: float = Field(ge=0, le=100)
    reason: str


class BudgetLineItem(BaseModel):
    """Global optimization outcome for one product (no hidden shortages)."""

    product_id: str
    product_name: str
    unit: str = ""
    tier: Priority
    status: LineStatus
    net_need: int = Field(ge=0)
    allocations: list[PlanAllocation] = Field(default_factory=list)
    supplier_decisions: list[SupplierDecision] = Field(default_factory=list)
    funded_qty: int = Field(default=0, ge=0)
    shortfall: int = Field(default=0, ge=0)
    overbuy_qty: int = Field(default=0, ge=0)
    cost_inr: float = Field(default=0.0, ge=0)
    arrival_date: date | None = None
    has_late_approved: bool = False
    has_late_alternatives: bool = False
    covered_days: float | None = Field(default=None, ge=0)
    stockout_date: date | None = None
    explanation: str = ""


class UnmetNeedEntry(BaseModel):
    """Explicit unmet or partially met requirement surfaced in BudgetPlan."""

    product_id: str
    product_name: str = ""
    tier: Priority
    net_need: int = Field(ge=0)
    funded_qty: int = Field(default=0, ge=0)
    shortfall: int = Field(ge=0)
    stockout_date: date | None = None
    reason: str


SolverStatus = Literal["optimal", "feasible-with-gap", "infeasible", "failed"]


class SolverStageResult(BaseModel):
    stage: str
    status: SolverStatus
    message: str = ""
    objective: float | None = None
    mip_gap: float | None = None
    timed_out: bool = False
    elapsed_ms: float = Field(default=0.0, ge=0)


class OptimizationSummary(BaseModel):
    """Metadata describing the lexicographic MILP solver execution."""

    solver: str = "scipy.optimize.milp (HiGHS)"
    stages_solved: int = 0
    solver_status: SolverStatus = "failed"
    stage_results: list[SolverStageResult] = Field(default_factory=list)
    critical_fulfilled_pct: float = 100.0
    essential_fulfilled_pct: float = 100.0
    routine_fulfilled_pct: float = 100.0
    total_required_units: int = 0
    total_funded_units: int = 0
    total_unmet_units: int = 0
    solver_status_note: str = ""


class BudgetPlan(BaseModel):
    """Complete MILP-optimized procurement budget plan."""

    procurement_month: str = ""
    allocated_budget_inr: float = Field(default=0.0, ge=0)
    already_committed_inr: float = Field(default=0.0, ge=0)
    monthly_budget_inr: float = Field(ge=0)  # available remaining budget for this run
    total_spent_inr: float = Field(ge=0)
    remaining_budget_inr: float = Field(ge=0)
    line_items: list[BudgetLineItem]
    unmet_needs: list[UnmetNeedEntry] = Field(default_factory=list)
    optimization: OptimizationSummary = Field(default_factory=OptimizationSummary)
    explanation: str = ""
    fallback_used: bool = False
