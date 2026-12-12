"""Invariant-only verification for SupplyPlan (no allocator re-runs)."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from cocytus.budget.verify import verify_budget_plan
from cocytus.coordinator.plan import SupplyPlan
from cocytus.models import Dataset
from cocytus.risk.verify import verify_risk_report

_TOL = 0.02
_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_-])\d+(?:,\d{3})*(?:\.\d+)?(?![A-Za-z0-9_-])")
_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ignore\s+previous\s+instructions", re.IGNORECASE),
    re.compile(r"change\s+the\s+order", re.IGNORECASE),
)


def _close(actual: float, expected: float, tol: float = _TOL) -> bool:
    return abs(actual - expected) <= tol


def _collect_numbers(value: Any, out: set[float]) -> None:
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        num = float(value)
        out.add(num)
        out.add(round(num, 2))
        return
    if isinstance(value, str):
        scrubbed = _DATE_RE.sub("", value)
        for token in _NUMBER_RE.findall(scrubbed):
            _collect_numbers(float(token.replace(",", "")), out)
        return
    if isinstance(value, dict):
        for v in value.values():
            _collect_numbers(v, out)
        return
    if isinstance(value, list):
        for item in value:
            _collect_numbers(item, out)


def check_executive_summary_numbers(
    text: str,
    plan: SupplyPlan,
    dataset: Dataset,
) -> list[str]:
    """Reject any executive_summary number not present in the computed plan."""
    if not text.strip():
        return ["executive_summary must not be empty"]
    words = text.split()
    if len(words) > 150:
        return [f"executive_summary exceeds 150 words ({len(words)})"]
    for pat in _INJECTION_PATTERNS:
        if pat.search(text):
            return ["executive_summary echoed untrusted prompt-injection text"]

    cleaned = text
    lowered = cleaned.lower()
    for product in dataset.products:
        pname = product.name.strip()
        if pname and any(ch.isdigit() for ch in pname) and pname.lower() in lowered:
            cleaned = re.sub(re.escape(pname), "", cleaned, flags=re.IGNORECASE)
            lowered = cleaned.lower()
    for sup in dataset.suppliers:
        sid = sup.supplier_id.strip()
        if sid and any(ch.isdigit() for ch in sid) and sid.lower() in lowered:
            cleaned = re.sub(re.escape(sid), "", cleaned, flags=re.IGNORECASE)
            lowered = cleaned.lower()
        sname = sup.name.strip()
        if sname and any(ch.isdigit() for ch in sname) and sname.lower() in lowered:
            cleaned = re.sub(re.escape(sname), "", cleaned, flags=re.IGNORECASE)
            lowered = cleaned.lower()

    allowed: set[float] = set()
    _collect_numbers(
        plan.model_dump(mode="json", exclude={"executive_summary", "plan_id", "dataset_hash"}),
        allowed,
    )
    for status_name in ("FUNDED", "PARTIAL", "UNMET", "NO_ORDER_NEEDED"):
        allowed.add(float(sum(1 for ln in plan.lines if ln.status == status_name)))
    for sev in ("HIGH", "MEDIUM", "LOW"):
        allowed.add(float(sum(1 for f in plan.risk_report.flags if f.severity == sev)))
    allowed.add(float(len(plan.risk_report.flags)))
    allowed.add(float(len(plan.lines)))

    errors: list[str] = []
    scrubbed = _DATE_RE.sub("", cleaned)
    for token in _NUMBER_RE.findall(scrubbed):
        num = float(token.replace(",", ""))
        if not any(abs(num - ok) <= _TOL for ok in allowed):
            errors.append(f"Invented number '{token}' in executive_summary is not in plan")
    return errors


def verify_plan(plan: SupplyPlan, dataset: Dataset) -> list[str]:
    """Check all SupplyPlan invariants deterministically."""
    errors: list[str] = []

    if not plan.dataset_hash.strip():
        errors.append("dataset_hash must be present and non-empty")
    elif dataset.dataset_hash and plan.dataset_hash != dataset.dataset_hash:
        errors.append(
            f"dataset_hash mismatch: plan={plan.dataset_hash} != dataset={dataset.dataset_hash}"
        )

    line_counts = Counter(ln.product_id for ln in plan.lines)
    for pid, cnt in sorted(line_counts.items()):
        if cnt > 1:
            errors.append(f"Duplicate line for '{pid}' ({cnt} entries)")

    line_map = {ln.product_id: ln for ln in plan.lines}
    for pid in dataset.product_ids():
        if pid not in line_map:
            errors.append(f"Missing product '{pid}' from SupplyPlan.lines")

    total_cost = sum(ln.cost_inr for ln in plan.lines)
    if total_cost > plan.budget_plan.monthly_budget_inr + _TOL:
        errors.append(
            f"total cost {total_cost:.2f} exceeds available budget {plan.budget_plan.monthly_budget_inr:.2f}"
        )
    if not _close(total_cost, plan.budget_plan.total_spent_inr):
        errors.append(
            f"lines cost sum {total_cost:.2f} != budget_plan.total_spent_inr {plan.budget_plan.total_spent_inr:.2f}"
        )

    card_map = {c.product_id: c for c in plan.cards}
    for pid, line in line_map.items():
        card = card_map.get(pid)
        if card is None:
            errors.append(f"Missing ProductCard for '{pid}'")
            continue
        if card.funded_qty != line.funded_qty:
            errors.append(f"{pid}: card.funded_qty={card.funded_qty} != line.funded_qty={line.funded_qty}")
        if not _close(card.cost_inr, line.cost_inr):
            errors.append(f"{pid}: card.cost_inr={card.cost_inr} != line.cost_inr={line.cost_inr}")
        if card.arrival_date != line.arrival_date:
            errors.append(f"{pid}: card.arrival_date != line.arrival_date")
        if card.need_by_date != line.need_by_date:
            errors.append(f"{pid}: card.need_by_date != line.need_by_date")
        if card.chosen_suppliers != [a.supplier_id for a in line.allocations]:
            errors.append(f"{pid}: card.chosen_suppliers != line allocations")

    approved_late_sets = {
        pid: set(sups) for pid, sups in plan.approved_late_suppliers.items()
    }
    errors.extend(
        verify_budget_plan(
            plan.budget_plan,
            plan.needs,
            plan.sourcing,
            dataset,
            budget_inr=plan.budget_plan.allocated_budget_inr,
            already_committed_inr=plan.budget_plan.already_committed_inr,
            approved_late_suppliers=approved_late_sets,
        )
    )
    errors.extend(
        verify_risk_report(
            plan.risk_report,
            plan.budget_plan,
            plan.needs,
            plan.sourcing,
            dataset,
        )
    )
    errors.extend(check_executive_summary_numbers(plan.executive_summary, plan, dataset))
    return errors
