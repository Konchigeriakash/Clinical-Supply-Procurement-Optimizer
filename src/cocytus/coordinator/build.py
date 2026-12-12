"""Deterministic SupplyPlan assembly from the 4 specialist agent outputs."""

from __future__ import annotations

from pathlib import Path

from cocytus.budget.schemas import BudgetPlan
from cocytus.coordinator.plan import (
    EditHistoryEntry,
    ProductCard,
    SupplyPlan,
    SupplyPlanLine,
)
from cocytus.models import Dataset
from cocytus.need.schemas import NeedOverrideInput, NeedReport
from cocytus.risk.schemas import RiskReport
from cocytus.sourcing.schemas import SourcingResult


def build_executive_summary(budget_plan: BudgetPlan, risk_report: RiskReport) -> str:
    """Build deterministic executive summary strictly from computed plan and risk numbers."""
    funded = sum(1 for ln in budget_plan.line_items if ln.status == "FUNDED")
    partial = sum(1 for ln in budget_plan.line_items if ln.status == "PARTIAL")
    unmet = sum(1 for ln in budget_plan.line_items if ln.status == "UNMET")
    healthy = sum(1 for ln in budget_plan.line_items if ln.status == "NO_ORDER_NEEDED")

    high_risks = [f for f in risk_report.flags if f.severity == "HIGH"]
    med_risks = [f for f in risk_report.flags if f.severity == "MEDIUM"]
    low_risks = [f for f in risk_report.flags if f.severity == "LOW"]

    return (
        f"Month {budget_plan.procurement_month}: spent Rs {budget_plan.total_spent_inr:,.2f} of "
        f"Rs {budget_plan.monthly_budget_inr:,.2f} available budget "
        f"(remaining Rs {budget_plan.remaining_budget_inr:,.2f}). "
        f"Fulfillment: Critical {budget_plan.optimization.critical_fulfilled_pct:.1f}%, "
        f"Essential {budget_plan.optimization.essential_fulfilled_pct:.1f}%, "
        f"Routine {budget_plan.optimization.routine_fulfilled_pct:.1f}%. "
        f"Lines: {funded} funded, {partial} partial, {unmet} unmet, {healthy} no-order. "
        f"Risks: {len(high_risks)} HIGH, {len(med_risks)} MEDIUM, {len(low_risks)} LOW."
    )


def build_lines_and_cards(
    *,
    dataset: Dataset,
    needs: list[NeedReport],
    sourcing: list[SourcingResult],
    budget_plan: BudgetPlan,
    risk_report: RiskReport,
) -> tuple[list[SupplyPlanLine], list[ProductCard]]:
    """Assemble synchronized SupplyPlanLine and ProductCard lists across all products."""
    need_map = {n.product_id: n for n in needs}
    flags_by_pid: dict[str, list] = {}
    for flag in risk_report.flags:
        flags_by_pid.setdefault(flag.product_id, []).append(flag)

    lines: list[SupplyPlanLine] = []
    cards: list[ProductCard] = []

    for b_line in budget_plan.line_items:
        pid = b_line.product_id
        need = need_map[pid]
        product = dataset.product_by_id(pid)

        line = SupplyPlanLine(
            product_id=pid,
            product_name=product.name,
            unit=product.unit,
            tier=need.tier,
            net_need=need.net_need,
            delivery_deadline_days=need.delivery_deadline_days,
            need_by_date=need.need_by_date,
            stockout_date=need.stockout_date,
            allocations=list(b_line.allocations),
            supplier_decisions=list(b_line.supplier_decisions),
            funded_qty=b_line.funded_qty,
            shortfall=b_line.shortfall,
            overbuy_qty=b_line.overbuy_qty,
            cost_inr=b_line.cost_inr,
            arrival_date=b_line.arrival_date,
            status=b_line.status,
            has_late_approved=b_line.has_late_approved,
            has_late_alternatives=b_line.has_late_alternatives,
            explanation=b_line.explanation,
        )
        lines.append(line)

        cards.append(
            ProductCard(
                product_id=pid,
                product_name=product.name,
                unit=product.unit,
                tier=need.tier,
                chosen_suppliers=[a.supplier_id for a in line.allocations],
                funded_qty=line.funded_qty,
                net_need=line.net_need,
                shortfall=line.shortfall,
                cost_inr=line.cost_inr,
                arrival_date=line.arrival_date,
                need_by_date=need.need_by_date,
                explanation=b_line.explanation,
                supplier_decisions=list(b_line.supplier_decisions),
                need_calculation_trace=list(need.calculation_trace),
                risk_flags=list(flags_by_pid.get(pid, [])),
            )
        )

    return lines, cards


def assemble_supply_plan(
    *,
    dataset: Dataset,
    dataset_dir: str | Path,
    needs: list[NeedReport],
    sourcing: list[SourcingResult],
    budget_plan: BudgetPlan,
    risk_report: RiskReport,
    need_overrides: list[NeedOverrideInput] | None = None,
    approved_late_suppliers: dict[str, list[str]] | None = None,
    version: int = 1,
    parent_plan_id: str | None = None,
    status: str = "pending_approval",
    edit_history: list[EditHistoryEntry] | None = None,
    fallback_used: bool = False,
) -> SupplyPlan:
    """Assemble a complete SupplyPlan from typed agent outputs."""
    lines, cards = build_lines_and_cards(
        dataset=dataset,
        needs=needs,
        sourcing=sourcing,
        budget_plan=budget_plan,
        risk_report=risk_report,
    )
    summary = build_executive_summary(budget_plan, risk_report)
    return SupplyPlan(
        procurement_month=budget_plan.procurement_month or dataset.config.procurement_month,
        dataset_dir=str(Path(dataset_dir).resolve()),
        dataset_hash=dataset.dataset_hash,
        status=status,  # type: ignore[arg-type]
        version=version,
        parent_plan_id=parent_plan_id,
        config=dataset.config.model_copy(deep=True),
        need_overrides=list(need_overrides or []),
        approved_late_suppliers={k: list(v) for k, v in (approved_late_suppliers or {}).items()},
        needs=needs,
        sourcing=sourcing,
        budget_plan=budget_plan,
        risk_report=risk_report,
        lines=lines,
        cards=cards,
        executive_summary=summary,
        fallback_used=fallback_used,
        edit_history=list(edit_history or []),
    )
