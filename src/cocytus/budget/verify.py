"""Independent invariant verification for MILP-optimized BudgetPlan outputs."""

from __future__ import annotations

from collections import Counter
from datetime import timedelta

from cocytus.budget.schemas import BudgetPlan
from cocytus.models import Dataset
from cocytus.need.schemas import NeedReport
from cocytus.sourcing.schemas import SourcingResult

_TOL = 0.02


def _close(actual: float, expected: float, tol: float = _TOL) -> bool:
    return abs(actual - expected) <= tol


def verify_budget_plan(
    plan: BudgetPlan,
    needs: list[NeedReport],
    sourcing_results: list[SourcingResult],
    dataset: Dataset,
    *,
    budget_inr: float | None = None,
    already_committed_inr: float = 0.0,
    approved_late_suppliers: dict[str, set[str]] | None = None,
    tol: float = _TOL,
) -> list[str]:
    """Verify all mandatory constraints on BudgetPlan independently."""
    errors: list[str] = []
    active_month = dataset.config.procurement_month
    mb_rec = dataset.budget_for_month(active_month)
    allocated = float(
        budget_inr
        if budget_inr is not None
        else (mb_rec.allocated_budget_inr if mb_rec else dataset.config.monthly_budget_inr)
    )
    committed = float(already_committed_inr)
    if committed <= 0.0 and mb_rec is not None:
        committed = float(mb_rec.committed_budget_inr)
    expected_avail = round(max(0.0, allocated - committed), 2)

    if plan.total_spent_inr > plan.monthly_budget_inr + tol:
        errors.append(
            f"Budget exceeded: total_spent_inr={plan.total_spent_inr:.2f} > available={plan.monthly_budget_inr:.2f}"
        )
    if not _close(plan.monthly_budget_inr, expected_avail, tol):
        errors.append(
            f"monthly_budget_inr={plan.monthly_budget_inr:.2f} != expected available {expected_avail:.2f}"
        )

    sum_cost = sum(ln.cost_inr for ln in plan.line_items)
    if not _close(plan.total_spent_inr, sum_cost, tol):
        errors.append(
            f"total_spent_inr={plan.total_spent_inr:.2f} != sum(line.cost_inr)={sum_cost:.2f}"
        )
    expected_rem = max(0.0, plan.monthly_budget_inr - plan.total_spent_inr)
    if not _close(plan.remaining_budget_inr, expected_rem, tol):
        errors.append(
            f"remaining_budget_inr={plan.remaining_budget_inr:.2f} != expected {expected_rem:.2f}"
        )

    need_map = {n.product_id: n for n in needs}
    src_map = {s.product_id: s for s in sourcing_results}
    approved_late = approved_late_suppliers or {}

    line_counts = Counter(ln.product_id for ln in plan.line_items)
    for pid, cnt in sorted(line_counts.items()):
        if cnt > 1:
            errors.append(f"Duplicate line_item for '{pid}' ({cnt} entries)")

    line_ids = set(line_counts)
    for pid, need in need_map.items():
        if pid not in line_ids:
            errors.append(f"Product '{pid}' missing from line_items")

    today = dataset.config.planning_date
    unmet_map = {u.product_id: u for u in plan.unmet_needs}

    for line in plan.line_items:
        need = need_map.get(line.product_id)
        src = src_map.get(line.product_id)
        if need is None or src is None:
            errors.append(f"Unknown product_id '{line.product_id}' in BudgetPlan.line_items")
            continue

        if need.net_need == 0 and line.allocations:
            errors.append(f"{line.product_id}: unnecessary order generated when net_need == 0")

        alloc_cost_sum = sum(a.cost_inr for a in line.allocations)
        if not _close(line.cost_inr, alloc_cost_sum, tol):
            errors.append(
                f"{line.product_id}: cost_inr={line.cost_inr} != sum(alloc.cost_inr)={alloc_cost_sum}"
            )

        ordered_total = sum(a.qty for a in line.allocations)
        expected_funded = min(need.net_need, ordered_total) if need.net_need > 0 else 0
        if line.funded_qty != expected_funded:
            errors.append(
                f"{line.product_id}: funded_qty={line.funded_qty} != expected {expected_funded}"
            )
        expected_shortfall = max(0, need.net_need - line.funded_qty)
        if line.shortfall != expected_shortfall:
            errors.append(
                f"{line.product_id}: shortfall={line.shortfall} != expected {expected_shortfall}"
            )

        quotes = {q.supplier_id: q for q in dataset.quotes_for(line.product_id)}
        min_rel = dataset.config.min_reliability(need.tier)

        for alloc in line.allocations:
            q = quotes.get(alloc.supplier_id)
            if q is None:
                errors.append(f"{line.product_id}: unknown supplier '{alloc.supplier_id}'")
                continue
            sup = dataset.supplier_by_id(alloc.supplier_id)
            if not sup.eligible:
                errors.append(f"{line.product_id}: ineligible supplier '{alloc.supplier_id}' allocated")
            if sup.reliability_pct < min_rel:
                errors.append(
                    f"{line.product_id}: supplier '{alloc.supplier_id}' reliability {sup.reliability_pct}% < {min_rel}%"
                )
            if q.valid_until is not None and q.valid_until < today:
                errors.append(f"{line.product_id}: expired quotation from '{alloc.supplier_id}'")
            if not q.in_stock or q.max_available_qty <= 0:
                errors.append(f"{line.product_id}: out-of-stock supplier '{alloc.supplier_id}'")
            if alloc.qty < q.min_order_qty:
                errors.append(
                    f"{line.product_id}: allocation {alloc.supplier_id} qty={alloc.qty} < MOQ={q.min_order_qty}"
                )
            if alloc.qty % q.pack_size != 0:
                errors.append(
                    f"{line.product_id}: allocation {alloc.supplier_id} qty={alloc.qty} not multiple of pack_size={q.pack_size}"
                )
            if alloc.qty > q.max_available_qty:
                errors.append(
                    f"{line.product_id}: allocation {alloc.supplier_id} qty={alloc.qty} > max_available_qty={q.max_available_qty}"
                )
            expected_cost = round(alloc.qty * q.unit_price_inr + q.additional_cost_inr, 2)
            if not _close(alloc.cost_inr, expected_cost, tol):
                errors.append(
                    f"{line.product_id}: allocation {alloc.supplier_id} cost_inr={alloc.cost_inr} != expected {expected_cost}"
                )
            arr_date = today + timedelta(days=q.total_days)
            if arr_date > need.need_by_date:
                allowed_late = alloc.is_late_approved and (
                    alloc.supplier_id in approved_late.get(line.product_id, set())
                )
                if not allowed_late:
                    errors.append(
                        f"{line.product_id}: unapproved late delivery from '{alloc.supplier_id}' "
                        f"({arr_date} > {need.need_by_date})"
                    )

        if line.status in {"UNMET", "PARTIAL"} and line.shortfall > 0:
            if line.product_id not in unmet_map:
                errors.append(f"{line.product_id}: missing from unmet_needs despite shortfall={line.shortfall}")

    return errors
