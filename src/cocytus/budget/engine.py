"""Lexicographic MILP Global Budget Optimization Engine (scipy.optimize.milp / HiGHS)."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Iterable

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import csc_matrix

from cocytus.budget.schemas import (
    BudgetLineItem,
    BudgetPlan,
    LineStatus,
    OptimizationSummary,
    PlanAllocation,
    SolverStageResult,
    SolverStatus,
    SupplierDecision,
    UnmetNeedEntry,
)
from cocytus.models import Dataset, Priority
from cocytus.need.schemas import NeedReport
from cocytus.sourcing.schemas import QuoteEvaluation, SourcingResult

SOLVER_TIME_LIMIT_SECONDS = 30.0

_TIER_RANK: dict[Priority, int] = {
    "critical": 0,
    "essential": 1,
    "routine": 2,
}


@dataclass(frozen=True)
class _QuoteVar:
    product_id: str
    need: NeedReport
    eval_row: QuoteEvaluation
    y_idx: int
    k_idx: int
    pack_size: int
    min_packs: int
    max_packs: int
    is_late_approved: bool


def _collect_candidate_quotes(
    need: NeedReport,
    src: SourcingResult,
    approved_late: set[str],
) -> list[tuple[QuoteEvaluation, bool]]:
    """Return sorted (QuoteEvaluation, is_late_approved) eligible for MILP optimization."""
    candidates: list[tuple[QuoteEvaluation, bool]] = []
    for ev in sorted(src.quote_evaluations, key=lambda e: e.supplier_id):
        if ev.eligibility_code == "ELIGIBLE_ON_TIME":
            candidates.append((ev, False))
        elif ev.eligibility_code == "LATE_ALTERNATIVE" and ev.supplier_id in approved_late:
            candidates.append((ev, True))
    return candidates


def _solve_milp_stages(
    *,
    needs_by_pid: dict[str, NeedReport],
    candidates_by_pid: dict[str, list[tuple[QuoteEvaluation, bool]]],
    available_budget: float,
) -> tuple[dict[tuple[str, str], int], dict[str, int], int, str, SolverStatus, list[SolverStageResult]]:
    """Solve the 5-stage lexicographic MILP and return (ordered_qty_map, fulfilled_map, stages, note)."""
    active_pids = sorted(
        pid for pid, cands in candidates_by_pid.items() if needs_by_pid[pid].net_need > 0 and cands
    )
    if not active_pids or available_budget <= 1e-9:
        return {}, {pid: 0 for pid in needs_by_pid}, 0, (
            "Zero available budget" if available_budget <= 1e-9 else "No eligible quotations"
        ), "optimal", []

    # Index variables deterministically:
    # For each active product p: f_p (fulfilled integer units)
    # For each candidate (p, q): y_{p,q} (binary), k_{p,q} (integer packs)
    f_idx: dict[str, int] = {}
    quote_vars: list[_QuoteVar] = []
    qvars_by_pid: dict[str, list[_QuoteVar]] = {}

    var_count = 0
    for pid in active_pids:
        f_idx[pid] = var_count
        var_count += 1
        qvars_by_pid[pid] = []
        need = needs_by_pid[pid]
        for ev, is_late_app in candidates_by_pid[pid]:
            pack = ev.pack_size
            min_packs = math.ceil(ev.effective_moq / pack)
            max_avail_packs = ev.effective_max_qty // pack
            demand_packs = math.ceil(need.net_need / pack)
            upper_packs = min(max_avail_packs, max(min_packs, demand_packs))
            if upper_packs < min_packs:
                continue
            y_i = var_count
            k_i = var_count + 1
            var_count += 2
            qv = _QuoteVar(
                product_id=pid,
                need=need,
                eval_row=ev,
                y_idx=y_i,
                k_idx=k_i,
                pack_size=pack,
                min_packs=min_packs,
                max_packs=upper_packs,
                is_late_approved=is_late_app,
            )
            quote_vars.append(qv)
            qvars_by_pid[pid].append(qv)

    if not quote_vars:
        return {}, {pid: 0 for pid in needs_by_pid}, 0, "No available MOQ/capacity combinations", "optimal", []

    lb = np.zeros(var_count, dtype=float)
    ub = np.zeros(var_count, dtype=float)
    integrality = np.ones(var_count, dtype=int)

    for pid in active_pids:
        ub[f_idx[pid]] = float(needs_by_pid[pid].net_need)
    for qv in quote_vars:
        ub[qv.y_idx] = 1.0
        ub[qv.k_idx] = float(qv.max_packs)

    bounds = Bounds(lb, ub)

    coo_rows: list[int] = []
    coo_cols: list[int] = []
    coo_vals: list[float] = []
    row_lb: list[float] = []
    row_ub: list[float] = []

    def add_row(coeffs: dict[int, float], low: float, high: float) -> None:
        r_idx = len(row_lb)
        for col_idx, val in coeffs.items():
            if val != 0.0:
                coo_rows.append(r_idx)
                coo_cols.append(col_idx)
                coo_vals.append(val)
        row_lb.append(low)
        row_ub.append(high)

    # 1. Linking MOQ and capacity constraints per quote
    for qv in quote_vars:
        # k - min_packs * y >= 0
        add_row({qv.k_idx: 1.0, qv.y_idx: -float(qv.min_packs)}, 0.0, np.inf)
        # k - max_packs * y <= 0
        add_row({qv.k_idx: 1.0, qv.y_idx: -float(qv.max_packs)}, -np.inf, 0.0)

    # 2. Fulfillment & anti-overbuy constraints per product
    for pid in active_pids:
        qvs = qvars_by_pid[pid]
        if not qvs:
            continue
        need_qty = float(needs_by_pid[pid].net_need)
        # f_p - sum(pack * k) <= 0
        c_ful: dict[int, float] = {f_idx[pid]: 1.0}
        for qv in qvs:
            c_ful[qv.k_idx] = -float(qv.pack_size)
        add_row(c_ful, -np.inf, 0.0)

        # sum(pack * k) - sum(overbuy_allow_q * y_q) <= need_qty
        # where overbuy_allow_q allows forced MOQ/pack rounding only if that supplier is active
        c_cap: dict[int, float] = {}
        for qv in qvs:
            c_cap[qv.k_idx] = float(qv.pack_size)
            moq_units = qv.min_packs * qv.pack_size
            # Allow at most max(pack_size - 1, moq_units - need_qty) extra units when supplier active
            allow = max(qv.pack_size - 1, moq_units - int(need_qty))
            if allow > 0:
                c_cap[qv.y_idx] = -float(allow)
        add_row(c_cap, -np.inf, need_qty)

    # 3. Global budget constraint
    budget_coeffs: dict[int, float] = {}
    for qv in quote_vars:
        budget_coeffs[qv.k_idx] = qv.eval_row.unit_price_inr * qv.pack_size
        if qv.eval_row.additional_cost_inr > 0:
            budget_coeffs[qv.y_idx] = qv.eval_row.additional_cost_inr
    add_row(budget_coeffs, -np.inf, float(available_budget))

    stage_results: list[SolverStageResult] = []
    deadline = time.monotonic() + SOLVER_TIME_LIMIT_SECONDS

    def run_stage(name: str, c_obj: np.ndarray) -> tuple[np.ndarray | None, SolverStatus]:
        A = csc_matrix(
            (coo_vals, (coo_rows, coo_cols)),
            shape=(len(row_lb), var_count),
            dtype=float,
        )
        constraints = LinearConstraint(A, np.array(row_lb), np.array(row_ub))
        start = time.monotonic()
        remaining = deadline - start
        if remaining <= 0:
            stage_results.append(SolverStageResult(stage=name, status="failed", message="Time limit reached", timed_out=True))
            return None, "failed"
        try:
            res = milp(
                c=c_obj, integrality=integrality, bounds=bounds, constraints=constraints,
                options={"mip_rel_gap": 0.0, "presolve": True, "time_limit": remaining},
            )
        except Exception as exc:
            stage_results.append(SolverStageResult(stage=name, status="failed", message=str(exc), elapsed_ms=(time.monotonic() - start) * 1000))
            return None, "failed"
        candidate = getattr(res, "x", None)
        feasible = False
        if candidate is not None and len(candidate) == var_count and np.all(np.isfinite(candidate)):
            rounded = np.rint(candidate)
            values = A @ rounded
            feasible = bool(
                np.max(np.abs(candidate - rounded)) <= 1e-5
                and np.all(rounded >= lb - 1e-6) and np.all(rounded <= ub + 1e-6)
                and np.all(values >= np.array(row_lb) - 1e-5)
                and np.all(values <= np.array(row_ub) + 1e-5)
            )
            if feasible:
                candidate = rounded
        code = getattr(res, "status", None)
        status: SolverStatus = (
            "optimal" if code == 0 and feasible else
            "feasible-with-gap" if feasible else
            "infeasible" if code == 2 else "failed"
        )
        gap = getattr(res, "mip_gap", None)
        timed_out = (code == 1 and 'time limit' in str(getattr(res, 'message', '')).lower()) or time.monotonic() >= deadline
        if timed_out:
            status = 'feasible-with-gap' if feasible else 'failed'
        stage_results.append(SolverStageResult(
            stage=name, status=status, message=str(getattr(res, "message", "")),
            objective=float(np.dot(c_obj, candidate)) if feasible else None,
            mip_gap=float(gap) if gap is not None and np.isfinite(gap) else None,
            timed_out=timed_out, elapsed_ms=(time.monotonic() - start) * 1000,
        ))
        return candidate if feasible else None, status

    last_x: np.ndarray | None = None
    stages_solved = 0
    solver_status: SolverStatus = "optimal"

    for tier in ("critical", "essential", "routine"):
        tier_pids = [pid for pid in active_pids if needs_by_pid[pid].tier == tier and qvars_by_pid[pid]]
        if not tier_pids:
            continue
        c_tier = np.zeros(var_count, dtype=float)
        for pid in tier_pids:
            c_tier[f_idx[pid]] = -1.0 / float(needs_by_pid[pid].net_need)
        sol, status = run_stage(tier, c_tier)
        if sol is not None:
            last_x = sol
        if status != "optimal":
            solver_status = "feasible-with-gap" if last_x is not None else status
            break
        stages_solved += 1
        achieved = sum(round(sol[f_idx[pid]]) / float(needs_by_pid[pid].net_need) for pid in tier_pids)
        lock_coeffs = {f_idx[pid]: 1.0 / float(needs_by_pid[pid].net_need) for pid in tier_pids}
        add_row(lock_coeffs, max(0.0, achieved - 1e-6), np.inf)

    if solver_status == "optimal":
        c_cost = np.zeros(var_count, dtype=float)
        for qv in quote_vars:
            c_cost[qv.k_idx] = qv.eval_row.unit_price_inr * qv.pack_size
            c_cost[qv.y_idx] = qv.eval_row.additional_cost_inr
        sol_cost, status = run_stage("cost", c_cost)
        if sol_cost is not None:
            last_x = sol_cost
        if status != "optimal":
            solver_status = "feasible-with-gap" if last_x is not None else status
        else:
            stages_solved += 1
            min_cost = float(np.dot(c_cost, sol_cost))
            add_row(budget_coeffs, -np.inf, min_cost + 1e-4)
            c_tie = np.zeros(var_count, dtype=float)
            for rank_i, qv in enumerate(quote_vars):
                need_qty = float(qv.need.net_need)
                rel_pen = (100.0 - qv.eval_row.reliability_pct) * 10.0
                day_pen = float(qv.eval_row.total_days) * 0.1
                id_pen = (rank_i + 1) * 1e-4
                c_tie[qv.k_idx] = (rel_pen + day_pen + id_pen) * (qv.pack_size / need_qty)
                c_tie[qv.y_idx] = (rel_pen + day_pen + id_pen) * 1e-2
            sol_tie, status = run_stage("tie_break", c_tie)
            if sol_tie is not None:
                last_x = sol_tie
            if status == "optimal":
                stages_solved += 1
            else:
                solver_status = "feasible-with-gap" if last_x is not None else status

    note = "Optimal MILP solution found" if solver_status == "optimal" else (
        f"Solve {solver_status}: stopped at {stage_results[-1].stage}"
    )
    if last_x is None:
        return {}, {pid: 0 for pid in needs_by_pid}, stages_solved, note, solver_status, stage_results

    ordered_qty: dict[tuple[str, str], int] = {}
    fulfilled_map: dict[str, int] = {pid: 0 for pid in needs_by_pid}
    for pid in active_pids:
        fulfilled_map[pid] = int(round(last_x[f_idx[pid]]))
    for qv in quote_vars:
        packs = int(round(last_x[qv.k_idx]))
        y_val = int(round(last_x[qv.y_idx]))
        if y_val >= 1 and packs > 0:
            ordered_qty[(qv.product_id, qv.eval_row.supplier_id)] = packs * qv.pack_size

    return ordered_qty, fulfilled_map, stages_solved, note, solver_status, stage_results


def _build_supplier_decisions(
    *,
    need: NeedReport,
    src: SourcingResult,
    alloc_by_sup: dict[str, PlanAllocation],
    line_status: LineStatus,
    remaining_budget: float,
) -> list[SupplierDecision]:
    """Build factual selection/rejection/non-selection reason for every quoted supplier."""
    decisions: list[SupplierDecision] = []
    for ev in sorted(src.quote_evaluations, key=lambda e: e.supplier_id):
        alloc = alloc_by_sup.get(ev.supplier_id)
        if alloc is not None:
            late_tag = " (approved late delivery)" if alloc.is_late_approved else ""
            decisions.append(
                SupplierDecision(
                    supplier_id=ev.supplier_id,
                    supplier_name=ev.supplier_name,
                    status="SELECTED",
                    allocated_qty=alloc.qty,
                    cost_inr=alloc.cost_inr,
                    unit_price_inr=ev.unit_price_inr,
                    additional_cost_inr=ev.additional_cost_inr,
                    arrival_days=ev.total_days,
                    arrival_date=ev.arrival_date,
                    reliability_pct=ev.reliability_pct,
                    reason=(
                        f"Selected for {alloc.qty} {need.unit or 'unit'}(s) at Rs {ev.unit_price_inr:,.2f}/unit"
                        f"{f' + Rs {ev.additional_cost_inr:,.2f} fee' if ev.additional_cost_inr > 0 else ''} "
                        f"(total Rs {alloc.cost_inr:,.2f}, arrives {ev.arrival_date}){late_tag} "
                        f"under global cost and priority optimization."
                    ),
                )
            )
            continue

        if ev.eligibility_code == "LATE_ALTERNATIVE":
            decisions.append(
                SupplierDecision(
                    supplier_id=ev.supplier_id,
                    supplier_name=ev.supplier_name,
                    status="LATE_ALTERNATIVE",
                    allocated_qty=0,
                    cost_inr=0.0,
                    unit_price_inr=ev.unit_price_inr,
                    additional_cost_inr=ev.additional_cost_inr,
                    arrival_days=ev.total_days,
                    arrival_date=ev.arrival_date,
                    reliability_pct=ev.reliability_pct,
                    reason=(
                        f"Excluded from standard on-time plan: {ev.total_days}-day delivery "
                        f"(arrives {ev.arrival_date}) exceeds {need.delivery_deadline_days}-day deadline "
                        f"by {ev.days_late} day(s). Available as separate late alternative requiring approval."
                    ),
                )
            )
            continue

        if ev.eligibility_code != "ELIGIBLE_ON_TIME":
            decisions.append(
                SupplierDecision(
                    supplier_id=ev.supplier_id,
                    supplier_name=ev.supplier_name,
                    status="REJECTED",
                    allocated_qty=0,
                    cost_inr=0.0,
                    unit_price_inr=ev.unit_price_inr,
                    additional_cost_inr=ev.additional_cost_inr,
                    arrival_days=ev.total_days,
                    arrival_date=ev.arrival_date,
                    reliability_pct=ev.reliability_pct,
                    reason=f"Rejected: {ev.reason}",
                )
            )
            continue

        # Eligible on-time supplier not selected by MILP
        if need.net_need == 0:
            reason = "Not selected: existing usable and in-transit stock covers requirement."
        elif line_status == "FUNDED":
            reason = (
                "Not selected: requirement fulfilled at lower total expenditure or better "
                "reliability/delivery by selected supplier(s)."
            )
        else:
            min_moq_cost = round(ev.effective_moq * ev.unit_price_inr + ev.additional_cost_inr, 2)
            if min_moq_cost > remaining_budget + 1e-6:
                reason = (
                    f"Not selected: minimum order cost Rs {min_moq_cost:,.2f} (MOQ {ev.effective_moq}) "
                    f"exceeds remaining available budget Rs {remaining_budget:,.2f}, or budget prioritized higher-need items."
                )
            else:
                reason = (
                    "Not selected: available monthly budget prioritized higher clinical priority "
                    "requirements or lower-cost allocations."
                )

        decisions.append(
            SupplierDecision(
                supplier_id=ev.supplier_id,
                supplier_name=ev.supplier_name,
                status="NOT_SELECTED",
                allocated_qty=0,
                cost_inr=0.0,
                unit_price_inr=ev.unit_price_inr,
                additional_cost_inr=ev.additional_cost_inr,
                arrival_days=ev.total_days,
                arrival_date=ev.arrival_date,
                reliability_pct=ev.reliability_pct,
                reason=reason,
            )
        )
    return decisions


def _tier_fulfilment_pct(items: Iterable[BudgetLineItem], tier: Priority) -> float:
    tier_items = [ln for ln in items if ln.tier == tier and ln.net_need > 0]
    if not tier_items:
        return 100.0
    avg_ratio = sum(min(ln.funded_qty, ln.net_need) / ln.net_need for ln in tier_items) / len(tier_items)
    return round(avg_ratio * 100.0, 2)


def allocate_budget(
    needs: list[NeedReport],
    sourcing_results: list[SourcingResult],
    dataset: Dataset,
    *,
    budget_inr: float | None = None,
    already_committed_inr: float = 0.0,
    approved_late_suppliers: dict[str, set[str]] | None = None,
) -> BudgetPlan:
    """Globally optimize procurement across all products using 5-stage lexicographic MILP."""
    active_month = dataset.config.procurement_month
    mb_rec = dataset.budget_for_month(active_month)

    allocated_budget = float(
        budget_inr
        if budget_inr is not None
        else (mb_rec.allocated_budget_inr if mb_rec else dataset.config.monthly_budget_inr)
    )
    if allocated_budget < 0:
        raise ValueError(f"budget_inr must be non-negative, got {allocated_budget}")

    committed = float(already_committed_inr)
    if committed <= 0.0 and mb_rec is not None:
        committed = float(mb_rec.committed_budget_inr)

    available_budget = round(max(0.0, allocated_budget - committed), 2)

    need_map = {n.product_id: n for n in needs}
    src_map = {s.product_id: s for s in sourcing_results}
    if set(need_map) != set(src_map):
        raise ValueError("needs and sourcing_results must cover the exact same product_ids")

    approved_map = approved_late_suppliers or {}
    candidates_by_pid: dict[str, list[tuple[QuoteEvaluation, bool]]] = {}
    for pid in sorted(need_map):
        candidates_by_pid[pid] = _collect_candidate_quotes(
            need_map[pid],
            src_map[pid],
            approved_map.get(pid, set()),
        )

    ordered_qty, fulfilled_map, stages_solved, solver_note, solver_status, stage_results = _solve_milp_stages(
        needs_by_pid=need_map,
        candidates_by_pid=candidates_by_pid,
        available_budget=available_budget,
    )

    # First pass compute total spend to get accurate remaining budget
    allocs_by_pid: dict[str, list[PlanAllocation]] = {pid: [] for pid in need_map}
    for (pid, sup_id), qty in sorted(ordered_qty.items()):
        src = src_map[pid]
        ev = next(e for e in src.quote_evaluations if e.supplier_id == sup_id)
        is_late_app = sup_id in approved_map.get(pid, set()) and ev.is_late_alternative
        cost = round(qty * ev.unit_price_inr + ev.additional_cost_inr, 2)
        allocs_by_pid[pid].append(
            PlanAllocation(
                supplier_id=sup_id,
                supplier_name=ev.supplier_name,
                qty=qty,
                unit_price_inr=ev.unit_price_inr,
                additional_cost_inr=ev.additional_cost_inr,
                cost_inr=cost,
                arrival_date=ev.arrival_date,
                arrival_days=ev.total_days,
                reliability_pct=ev.reliability_pct,
                is_late_approved=is_late_app,
            )
        )

    total_spent = round(
        sum(a.cost_inr for allocs in allocs_by_pid.values() for a in allocs),
        2,
    )
    remaining_budget = round(max(0.0, available_budget - total_spent), 2)

    # Display lines in clinical priority order then product_id
    display_pids = sorted(
        need_map.keys(),
        key=lambda pid: (_TIER_RANK[need_map[pid].tier], pid),
    )

    line_items: list[BudgetLineItem] = []
    unmet_needs: list[UnmetNeedEntry] = []

    for pid in display_pids:
        need = need_map[pid]
        src = src_map[pid]
        product = dataset.product_by_id(pid)
        allocs = allocs_by_pid[pid]
        ordered_total = sum(a.qty for a in allocs)
        funded_qty = min(need.net_need, ordered_total) if need.net_need > 0 else 0
        overbuy_qty = max(0, ordered_total - need.net_need)
        shortfall = max(0, need.net_need - funded_qty)
        line_cost = round(sum(a.cost_inr for a in allocs), 2)
        arr_date = max((a.arrival_date for a in allocs), default=None)
        has_late_app = any(a.is_late_approved for a in allocs)
        has_late_alts = src.late_alternative_count > 0

        if need.net_need == 0:
            status: LineStatus = "NO_ORDER_NEEDED"
        elif shortfall == 0:
            status = "FUNDED"
        elif funded_qty > 0:
            status = "PARTIAL"
        else:
            status = "UNMET"

        covered_days = (
            round(funded_qty / need.daily_demand, 2) if need.daily_demand > 0 else None
        )
        alloc_map = {a.supplier_id: a for a in allocs}
        decisions = _build_supplier_decisions(
            need=need,
            src=src,
            alloc_by_sup=alloc_map,
            line_status=status,
            remaining_budget=remaining_budget,
        )

        if status == "NO_ORDER_NEEDED":
            explanation = f"{product.name}: current usable and incoming stock satisfies monthly need; no order required."
        elif status == "FUNDED":
            sup_str = " + ".join(f"{a.supplier_id} ({a.qty})" for a in allocs)
            overbuy_note = f", includes {overbuy_qty} MOQ/pack rounding unit(s)" if overbuy_qty > 0 else ""
            late_note = " [Includes user-approved late delivery]" if has_late_app else ""
            explanation = (
                f"{product.name}: fully funded {need.net_need} {product.unit}(s) via {sup_str} "
                f"for Rs {line_cost:,.2f} (arrives {arr_date}{overbuy_note}){late_note}."
            )
        elif status == "PARTIAL":
            sup_str = " + ".join(f"{a.supplier_id} ({a.qty})" for a in allocs)
            explanation = (
                f"{product.name}: partially funded {funded_qty}/{need.net_need} {product.unit}(s) "
                f"via {sup_str} for Rs {line_cost:,.2f}; {shortfall} unit(s) unfulfilled."
            )
        else:
            if src.status == "LATE_ONLY":
                explanation = (
                    f"{product.name}: {need.net_need} {product.unit}(s) unfulfilled — no eligible "
                    f"supplier meets the {need.delivery_deadline_days}-day deadline ({need.need_by_date}). "
                    f"{src.late_alternative_count} late alternative(s) available for separate approval."
                )
            elif src.status == "NO_VIABLE_SUPPLIER":
                explanation = (
                    f"{product.name}: {need.net_need} {product.unit}(s) unfulfilled — no eligible "
                    f"in-stock supplier quotation available."
                )
            elif available_budget <= 0:
                explanation = (
                    f"{product.name}: {need.net_need} {product.unit}(s) unfulfilled — available budget is Rs 0.00."
                )
            else:
                explanation = (
                    f"{product.name}: {need.net_need} {product.unit}(s) unfulfilled within remaining "
                    f"budget Rs {remaining_budget:,.2f} after prioritizing higher clinical priorities."
                )

        if status in {"PARTIAL", "UNMET"} and shortfall > 0:
            unmet_needs.append(
                UnmetNeedEntry(
                    product_id=pid,
                    product_name=product.name,
                    tier=need.tier,
                    net_need=need.net_need,
                    funded_qty=funded_qty,
                    shortfall=shortfall,
                    stockout_date=need.stockout_date,
                    reason=explanation,
                )
            )

        line_items.append(
            BudgetLineItem(
                product_id=pid,
                product_name=product.name,
                unit=product.unit,
                tier=need.tier,
                status=status,
                net_need=need.net_need,
                allocations=allocs,
                supplier_decisions=decisions,
                funded_qty=funded_qty,
                shortfall=shortfall,
                overbuy_qty=overbuy_qty,
                cost_inr=line_cost,
                arrival_date=arr_date,
                has_late_approved=has_late_app,
                has_late_alternatives=has_late_alts,
                covered_days=covered_days,
                stockout_date=need.stockout_date,
                explanation=explanation,
            )
        )

    total_req = sum(ln.net_need for ln in line_items)
    total_fund = sum(ln.funded_qty for ln in line_items)
    opt_summary = OptimizationSummary(
        solver="scipy.optimize.milp (HiGHS)",
        stages_solved=stages_solved,
        solver_status=solver_status,
        stage_results=stage_results,
        critical_fulfilled_pct=_tier_fulfilment_pct(line_items, "critical"),
        essential_fulfilled_pct=_tier_fulfilment_pct(line_items, "essential"),
        routine_fulfilled_pct=_tier_fulfilment_pct(line_items, "routine"),
        total_required_units=total_req,
        total_funded_units=total_fund,
        total_unmet_units=max(0, total_req - total_fund),
        solver_status_note=solver_note,
    )

    plan_explanation = (
        f"MILP optimization allocated Rs {total_spent:,.2f} of Rs {available_budget:,.2f} "
        f"available budget (remaining Rs {remaining_budget:,.2f}). "
        f"Fulfillment: Critical {opt_summary.critical_fulfilled_pct:.1f}%, "
        f"Essential {opt_summary.essential_fulfilled_pct:.1f}%, "
        f"Routine {opt_summary.routine_fulfilled_pct:.1f}%."
    )

    return BudgetPlan(
        procurement_month=active_month,
        allocated_budget_inr=round(allocated_budget, 2),
        already_committed_inr=round(committed, 2),
        monthly_budget_inr=available_budget,
        total_spent_inr=total_spent,
        remaining_budget_inr=remaining_budget,
        line_items=line_items,
        unmet_needs=unmet_needs,
        optimization=opt_summary,
        explanation=plan_explanation,
        fallback_used=False,
    )
