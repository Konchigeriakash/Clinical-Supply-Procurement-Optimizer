"""Presentation-only helper ratios and plain-English decision cards for the Clinical Supply UI."""

from __future__ import annotations

import math
from typing import Any, Sequence

from cocytus.coordinator.plan import SupplyPlan, SupplyPlanLine
from cocytus.models import Quote
from cocytus.need.schemas import NeedReport

PCT_MIN = 0.0
PCT_MAX = 100.0

_PLAIN_STATUS: dict[str, str] = {
    "FUNDED": "Ready to Order",
    "PARTIAL": "Partial Order",
    "UNMET": "Not Ordered",
    "NO_ORDER_NEEDED": "Stock is Full",
}

_PLAIN_RISK_LABELS: dict[str, str] = {
    "CRITICAL_UNMET": "Life-Saving Item Short",
    "UNMET_NON_CRITICAL": "Item Short",
    "DELIVERY_RISK": "Arrives Late",
    "MISSING_QUOTATIONS": "No Vendor Available",
    "APPROVED_LATE_DELIVERY": "Late Delivery Approved",
    "SINGLE_SUPPLIER_DEPENDENCY": "Only 1 Vendor",
    "EXPIRY_WASTE": "Expiring Stock",
    "QUOTE_JUMP": "Price Went Up",
    "LOW_BUFFER": "Tight Arrival (0-Day Cushion)",
    "MANUAL_OVERRIDE": "Custom Amount Set",
}

_SEV_ORDER: dict[str, int] = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}


def clamp_pct(value: float | None) -> float:
    """Clamp a ratio into the 0-100 display range, rounded to two decimals."""
    if value is None:
        return PCT_MIN
    number = float(value)
    if not math.isfinite(number):
        return PCT_MIN
    return round(min(PCT_MAX, max(PCT_MIN, number)), 2)


def cover_pct(days_of_cover: float | None, order_cycle_days: int) -> float:
    """Return days of cover as a percentage of the order cycle (0-100)."""
    if days_of_cover is None:
        return PCT_MAX
    if order_cycle_days <= 0:
        return PCT_MAX if days_of_cover > 0 else PCT_MIN
    return clamp_pct(days_of_cover / order_cycle_days * PCT_MAX)


def spend_pct(cost_inr: float, monthly_budget_inr: float) -> float:
    """Return a cost as a percentage of the available monthly budget (0-100)."""
    if monthly_budget_inr <= 0:
        return PCT_MIN
    return clamp_pct(cost_inr / monthly_budget_inr * PCT_MAX)


def budget_utilization_pct(spent_inr: float, budget_inr: float) -> float:
    """Return budget utilization percentage (0-100)."""
    if budget_inr <= 0:
        return PCT_MIN
    return clamp_pct(spent_inr / budget_inr * PCT_MAX)


def price_rank_pct(unit_price_inr: float, all_prices_inr: Sequence[float]) -> float:
    """Rank a quote's unit price within its product: cheapest 0, dearest 100."""
    prices = sorted({round(float(p), 2) for p in all_prices_inr})
    if len(prices) < 2:
        return PCT_MIN
    price = round(float(unit_price_inr), 2)
    if price not in prices:
        return PCT_MIN
    position = prices.index(price)
    return clamp_pct(position / (len(prices) - 1) * PCT_MAX)


def _build_decision_cards(plan: SupplyPlan) -> list[dict[str, Any]]:
    """Build plain-English decision cards for items needing user attention."""
    src_by_pid = {s.product_id: s for s in plan.sourcing}
    need_by_pid = {n.product_id: n for n in plan.needs}
    flags_by_pid: dict[str, list[Any]] = {}
    for flag in plan.risk_report.flags:
        flags_by_pid.setdefault(flag.product_id, []).append(flag)

    cards: list[dict[str, Any]] = []
    for ln in plan.lines:
        pid_flags = flags_by_pid.get(ln.product_id, [])
        if ln.shortfall <= 0 and not pid_flags:
            continue

        src = src_by_pid.get(ln.product_id)
        need = need_by_pid.get(ln.product_id)
        approved_set = set(plan.approved_late_suppliers.get(ln.product_id, []))

        top_sev = "LOW"
        if pid_flags:
            top_sev = min((f.severity for f in pid_flags), key=lambda s: _SEV_ORDER.get(s, 9))
        elif ln.shortfall > 0:
            top_sev = "HIGH" if ln.tier == "critical" else "MEDIUM"

        badges = [
            {
                "code": f.code,
                "label": _PLAIN_RISK_LABELS.get(f.code, f.code.replace("_", " ").title()),
                "severity": f.severity,
            }
            for f in pid_flags
        ]
        if not badges and ln.shortfall > 0:
            badges.append(
                {
                    "code": "SHORTFALL",
                    "label": "Item Short",
                    "severity": top_sev,
                }
            )

        late_options: list[dict[str, Any]] = []
        if src is not None:
            for opt in src.late_options:
                if not opt.allocations:
                    continue
                alloc0 = opt.allocations[0]
                sup_eval = next(
                    (e for e in src.quote_evaluations if e.supplier_id == alloc0.supplier_id),
                    None,
                )
                late_options.append(
                    {
                        "supplier_id": alloc0.supplier_id,
                        "supplier_name": sup_eval.supplier_name if sup_eval else alloc0.supplier_id,
                        "arrival_days": opt.arrival_days,
                        "days_late": sup_eval.days_late if sup_eval else 0,
                        "arrival_date": opt.arrival_date.isoformat(),
                        "total_cost_inr": opt.total_cost_inr,
                        "total_qty": opt.total_qty,
                        "is_approved": alloc0.supplier_id in approved_set,
                    }
                )

        unit_label = ln.unit or "unit"
        if ln.shortfall > 0:
            headline = (
                f"{ln.product_name} ({ln.tier}) — {ln.shortfall} {unit_label}(s) "
                f"{'partially funded' if ln.funded_qty > 0 else 'not ordered'}"
            )
        elif pid_flags:
            headline = f"{ln.product_name} ({ln.tier}) — {badges[0]['label']}"
        else:
            headline = f"{ln.product_name} ({ln.tier})"

        reasons: list[str] = []
        if ln.shortfall > 0:
            if src is not None and src.status == "LATE_ONLY":
                if late_options:
                    opt0 = late_options[0]
                    reasons.append(
                        f"Shelf runs low by {ln.need_by_date.isoformat()}, and the fastest trusted vendor "
                        f"({opt0['supplier_name']}) arrives {opt0['days_late']} day(s) late on "
                        f"{opt0['arrival_date']} for Rs {opt0['total_cost_inr']:,.2f}."
                    )
                else:
                    reasons.append(f"No vendor can deliver before {ln.need_by_date.isoformat()}.")
            elif src is not None and src.status == "NO_VIABLE_SUPPLIER":
                reasons.append("No trusted supplier currently has stock or a valid price quote.")
            else:
                reasons.append(
                    f"Only Rs {plan.budget_plan.remaining_budget_inr:,.2f} left in this month's budget "
                    f"after covering higher-priority medicines."
                )

        for f in pid_flags:
            if f.code in {"CRITICAL_UNMET", "UNMET_NON_CRITICAL", "DELIVERY_RISK", "MISSING_QUOTATIONS"}:
                continue
            reasons.append(f.message)

        if not reasons:
            reasons.append(ln.explanation)

        action_tip = pid_flags[0].recommended_action if pid_flags else "Review quantity or monthly budget."

        cards.append(
            {
                "product_id": ln.product_id,
                "product_name": ln.product_name,
                "unit": unit_label,
                "tier": ln.tier,
                "status": ln.status,
                "plain_status": _PLAIN_STATUS.get(ln.status, ln.status),
                "severity": top_sev,
                "headline": headline,
                "why": " ".join(reasons),
                "action_tip": action_tip,
                "net_need": ln.net_need,
                "calculated_net_need": need.calculated_net_need if need else ln.net_need,
                "funded_qty": ln.funded_qty,
                "shortfall": ln.shortfall,
                "cost_inr": ln.cost_inr,
                "arrival_date": ln.arrival_date.isoformat() if ln.arrival_date else None,
                "need_by_date": ln.need_by_date.isoformat(),
                "has_late_approved": ln.has_late_approved,
                "late_options": late_options,
                "badges": badges,
            }
        )

    cards.sort(
        key=lambda c: (
            0 if c["shortfall"] > 0 else 1,
            _SEV_ORDER.get(c["severity"], 9),
            c["product_id"],
        )
    )
    return cards


def build_plan_presentation(plan: SupplyPlan) -> dict[str, Any]:
    """Return pre-computed display metrics, plain-English labels, and decision cards for a SupplyPlan."""
    cycle = plan.config.order_cycle_days
    budget = plan.budget_plan.monthly_budget_inr

    cover = {n.product_id: cover_pct(n.days_of_cover, cycle) for n in plan.needs}
    spend = {ln.product_id: spend_pct(ln.cost_inr, budget) for ln in plan.lines}

    funded_count = sum(1 for ln in plan.lines if ln.status == "FUNDED")
    partial_count = sum(1 for ln in plan.lines if ln.status == "PARTIAL")
    unmet_count = sum(1 for ln in plan.lines if ln.status == "UNMET")
    no_order_count = sum(1 for ln in plan.lines if ln.status == "NO_ORDER_NEEDED")

    decision_cards = _build_decision_cards(plan)
    card_pids = {c["product_id"] for c in decision_cards}
    clean_funded = [ln for ln in plan.lines if ln.status == "FUNDED" and ln.product_id not in card_pids]
    clean_no_order = [
        ln for ln in plan.lines if ln.status == "NO_ORDER_NEEDED" and ln.product_id not in card_pids
    ]

    return {
        "cover_pct": cover,
        "spend_pct": spend,
        "utilization_pct": budget_utilization_pct(plan.budget_plan.total_spent_inr, budget),
        "total_need_qty": sum(n.net_need for n in plan.needs),
        "total_funded_qty": sum(ln.funded_qty for ln in plan.lines),
        "total_shortfall_qty": sum(ln.shortfall for ln in plan.lines),
        "status_counts": {
            "FUNDED": funded_count,
            "PARTIAL": partial_count,
            "UNMET": unmet_count,
            "NO_ORDER_NEEDED": no_order_count,
        },
        "plain_status_map": dict(_PLAIN_STATUS),
        "risk_counts": {
            "HIGH": sum(1 for f in plan.risk_report.flags if f.severity == "HIGH"),
            "MEDIUM": sum(1 for f in plan.risk_report.flags if f.severity == "MEDIUM"),
            "LOW": sum(1 for f in plan.risk_report.flags if f.severity == "LOW"),
        },
        "auto_handled": {
            "ready_to_order_count": len(clean_funded),
            "ready_to_order_spend_inr": round(sum(ln.cost_inr for ln in clean_funded), 2),
            "stock_full_count": len(clean_no_order),
            "auto_handled_count": len(clean_funded) + len(clean_no_order),
            "decision_needed_count": len(decision_cards),
        },
        "decision_cards": decision_cards,
    }


def build_product_presentation(
    *,
    need: NeedReport,
    line: SupplyPlanLine,
    order_cycle_days: int,
    budget_inr: float,
    quotes: Sequence[Quote] = (),
) -> dict[str, Any]:
    """Return display ratios for one product's supplier analysis view."""
    prices = [quote.unit_price_inr for quote in quotes]
    ranked = [
        {
            "product_id": quote.product_id,
            "supplier_id": quote.supplier_id,
            "unit_price_inr": quote.unit_price_inr,
            "price_rank_pct": price_rank_pct(quote.unit_price_inr, prices),
        }
        for quote in quotes
    ]
    return {
        "cover_pct": cover_pct(need.days_of_cover, order_cycle_days),
        "spend_pct": spend_pct(line.cost_inr, budget_inr),
        "quotes": ranked,
    }
