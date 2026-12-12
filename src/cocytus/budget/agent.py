"""BudgetAgent wrapper around deterministic MILP optimization with verification."""

from __future__ import annotations

from pathlib import Path

from cocytus.audit import DEFAULT_AUDIT_LOG_PATH, write_audit_entry
from cocytus.budget.engine import allocate_budget
from cocytus.budget.schemas import BudgetPlan
from cocytus.budget.verify import verify_budget_plan
from cocytus.models import Dataset
from cocytus.need.schemas import NeedReport
from cocytus.sourcing.schemas import SourcingResult


class BudgetAgent:
    """Agent 3 — Budget Agent: globally optimize procurement within monthly budget using MILP."""

    name: str = "budget_agent"

    def __init__(
        self,
        dataset: Dataset,
        *,
        audit_log_path: str | Path = DEFAULT_AUDIT_LOG_PATH,
    ) -> None:
        self.dataset = dataset
        self.audit_log_path = Path(audit_log_path)

    def run(
        self,
        needs: list[NeedReport],
        sourcing_results: list[SourcingResult],
        *,
        budget_inr: float | None = None,
        already_committed_inr: float = 0.0,
        approved_late_suppliers: dict[str, set[str]] | None = None,
    ) -> BudgetPlan:
        """Run lexicographic MILP optimization, verify invariants, and log audit entry."""
        plan = allocate_budget(
            needs,
            sourcing_results,
            self.dataset,
            budget_inr=budget_inr,
            already_committed_inr=already_committed_inr,
            approved_late_suppliers=approved_late_suppliers,
        )
        errors = verify_budget_plan(
            plan,
            needs,
            sourcing_results,
            self.dataset,
            budget_inr=budget_inr,
            already_committed_inr=already_committed_inr,
            approved_late_suppliers=approved_late_suppliers,
        )
        if errors:
            raise RuntimeError(f"BudgetPlan failed invariant verification: {errors}")

        write_audit_entry(
            agent_name=self.name,
            action="milp_budget_plan",
            tool_calls=[],
            final_report=plan,
            retries_used=0,
            fallback_used=False,
            turns_used=0,
            details={
                "monthly_budget_inr": plan.monthly_budget_inr,
                "allocated_budget_inr": plan.allocated_budget_inr,
                "already_committed_inr": plan.already_committed_inr,
                "total_spent_inr": plan.total_spent_inr,
                "remaining_budget_inr": plan.remaining_budget_inr,
                "stages_solved": plan.optimization.stages_solved,
                "critical_fulfilled_pct": plan.optimization.critical_fulfilled_pct,
                "essential_fulfilled_pct": plan.optimization.essential_fulfilled_pct,
                "routine_fulfilled_pct": plan.optimization.routine_fulfilled_pct,
            },
            log_path=self.audit_log_path,
        )
        return plan
