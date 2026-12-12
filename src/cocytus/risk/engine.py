"""Deterministic Risk Agent rules examining actual inputs, sourcing, and MILP results."""

from __future__ import annotations

from cocytus.budget.schemas import BudgetPlan
from cocytus.models import Dataset
from cocytus.need.schemas import NeedReport
from cocytus.risk.schemas import RiskFlag, RiskReport, RiskSeverity
from cocytus.sourcing.schemas import SourcingResult

_SEV_RANK: dict[RiskSeverity, int] = {
    "HIGH": 0,
    "MEDIUM": 1,
    "LOW": 2,
}


def build_risk_summary(flags: list[RiskFlag]) -> str:
    """Deterministically build a concise (<=150 words) summary strictly from RiskFlags."""
    if not flags:
        return "No procurement risks detected across the optimized plan."

    high = [f for f in flags if f.severity == "HIGH"]
    med = [f for f in flags if f.severity == "MEDIUM"]
    low = [f for f in flags if f.severity == "LOW"]

    parts: list[str] = [
        f"Risk assessment identified {len(flags)} issue(s): "
        f"{len(high)} HIGH, {len(med)} MEDIUM, {len(low)} LOW."
    ]
    for flag in flags[:8]:
        parts.append(f"{flag.product_id} [{flag.severity} {flag.code}].")
    if len(flags) > 8:
        parts.append(f"Showing top 8 of {len(flags)} total findings.")

    summary = " ".join(parts)
    words = summary.split()
    if len(words) > 150:
        summary = " ".join(words[:150])
    return summary


def review_risks(
    plan: BudgetPlan,
    needs: list[NeedReport],
    sourcing_results: list[SourcingResult],
    dataset: Dataset,
) -> RiskReport:
    """Detect shortages, delivery risks, supplier dependency, expiry waste, and quote jumps."""
    plan_ro = plan.model_copy(deep=True)
    need_map = {n.product_id: n for n in needs}
    src_map = {s.product_id: s for s in sourcing_results}
    line_map = {ln.product_id: ln for ln in plan_ro.line_items}

    flags: list[RiskFlag] = []
    traces: list[str] = []

    # 1. Unfulfilled / partially fulfilled requirements
    for line in plan_ro.line_items:
        if line.status not in {"UNMET", "PARTIAL"} or line.shortfall <= 0:
            continue
        src = src_map[line.product_id]
        if src.status in {"LATE_ONLY", "NO_VIABLE_SUPPLIER"}:
            # Handled explicitly by DELIVERY_RISK / MISSING_QUOTATIONS below as root cause,
            # plus keep unmet flag if critical so critical shortages are always HIGH.
            if line.tier != "critical":
                continue

        if line.tier == "critical":
            flags.append(
                RiskFlag(
                    code="CRITICAL_UNMET",
                    severity="HIGH",
                    product_id=line.product_id,
                    product_name=line.product_name,
                    title=f"{line.product_name} — Unfulfilled critical requirement",
                    message=(
                        f"{line.shortfall} of {line.net_need} required {line.unit or 'unit'}(s) "
                        f"could not be procured."
                    ),
                    recommended_action="Review additional monthly funding, delivery deadline, or supplier availability.",
                    evidence={
                        "shortfall": line.shortfall,
                        "net_need": line.net_need,
                        "funded_qty": line.funded_qty,
                    },
                )
            )
            traces.append(
                f"CRITICAL_UNMET {line.product_id} [HIGH]: shortfall={line.shortfall}/{line.net_need}"
            )
        else:
            sev: RiskSeverity = "MEDIUM" if line.tier == "essential" else "LOW"
            flags.append(
                RiskFlag(
                    code="UNMET_NON_CRITICAL",
                    severity=sev,
                    product_id=line.product_id,
                    product_name=line.product_name,
                    title=f"{line.product_name} — Unfulfilled {line.tier} requirement",
                    message=(
                        f"{line.shortfall} of {line.net_need} required {line.unit or 'unit'}(s) "
                        f"could not be procured within the available budget."
                    ),
                    recommended_action="Increase monthly budget or review requirement quantities.",
                    evidence={
                        "shortfall": line.shortfall,
                        "net_need": line.net_need,
                        "funded_qty": line.funded_qty,
                    },
                )
            )
            traces.append(
                f"UNMET_NON_CRITICAL {line.product_id} [{sev}]: shortfall={line.shortfall}/{line.net_need}"
            )

    # 2. Delivery risks (no eligible on-time supplier meets deadline, late alternatives exist)
    for src in sourcing_results:
        if src.net_need <= 0:
            continue
        need = need_map[src.product_id]
        line = line_map.get(src.product_id)
        if src.status == "LATE_ONLY" and (line is None or not line.has_late_approved):
            earliest = src.late_options[0] if src.late_options else None
            sev = "HIGH" if need.tier == "critical" else "MEDIUM"
            earliest_txt = (
                f"Earliest late option: {earliest.option_label} ({earliest.arrival_days}d / {earliest.arrival_date}, Rs {earliest.total_cost_inr:,.2f})."
                if earliest
                else "No late options available."
            )
            flags.append(
                RiskFlag(
                    code="DELIVERY_RISK",
                    severity=sev,
                    product_id=src.product_id,
                    product_name=need.product_name,
                    title=f"{need.product_name} — Delivery risk",
                    message=(
                        f"No eligible supplier can arrive within the {need.delivery_deadline_days}-day "
                        f"deadline ({need.need_by_date}). {earliest_txt}"
                    ),
                    recommended_action="Review and explicitly approve a late delivery alternative or adjust deadline.",
                    evidence={
                        "deadline_days": need.delivery_deadline_days,
                        "late_alternatives": src.late_alternative_count,
                        "earliest_arrival_days": earliest.arrival_days if earliest else 0,
                    },
                )
            )
            traces.append(
                f"DELIVERY_RISK {src.product_id} [{sev}]: 0 on-time, {src.late_alternative_count} late alternative(s)"
            )
        elif src.status == "NO_VIABLE_SUPPLIER":
            sev = "HIGH" if need.tier == "critical" else "MEDIUM"
            flags.append(
                RiskFlag(
                    code="MISSING_QUOTATIONS",
                    severity=sev,
                    product_id=src.product_id,
                    product_name=need.product_name,
                    title=f"{need.product_name} — No viable supplier",
                    message=(
                        f"All supplier quotations are missing, expired, ineligible, below reliability minimum, "
                        f"or out of stock for {need.net_need} required {need.unit or 'unit'}(s)."
                    ),
                    recommended_action="Obtain new valid supplier quotations or update supplier availability.",
                    evidence={
                        "quote_count": len(src.quote_evaluations),
                        "net_need": need.net_need,
                    },
                )
            )
            traces.append(
                f"MISSING_QUOTATIONS {src.product_id} [{sev}]: 0 viable quotes among {len(src.quote_evaluations)}"
            )

    # 3. Approved late deliveries
    for line in plan_ro.line_items:
        if line.has_late_approved:
            need = need_map[line.product_id]
            sev = "HIGH" if line.tier == "critical" else "MEDIUM"
            flags.append(
                RiskFlag(
                    code="APPROVED_LATE_DELIVERY",
                    severity=sev,
                    product_id=line.product_id,
                    product_name=line.product_name,
                    title=f"{line.product_name} — User-approved late delivery",
                    message=(
                        f"Order arrives {line.arrival_date}, past the standard deadline {need.need_by_date}."
                    ),
                    recommended_action="Monitor interim clinic stock until late shipment arrives.",
                    evidence={
                        "arrival_date": str(line.arrival_date),
                        "need_by_date": str(need.need_by_date),
                    },
                )
            )
            traces.append(f"APPROVED_LATE_DELIVERY {line.product_id} [{sev}]")

    # 4. Single-supplier dependency
    for src in sourcing_results:
        if src.net_need > 0 and src.eligible_on_time_count == 1:
            need = need_map[src.product_id]
            flags.append(
                RiskFlag(
                    code="SINGLE_SUPPLIER_DEPENDENCY",
                    severity="MEDIUM",
                    product_id=src.product_id,
                    product_name=need.product_name,
                    title=f"{need.product_name} — Single-supplier dependency",
                    message=f"Only 1 eligible on-time supplier out of {len(src.quote_evaluations)} quotation(s).",
                    recommended_action="Qualify backup suppliers to reduce supply concentration risk.",
                    evidence={
                        "eligible_on_time_count": 1,
                        "total_quotes": len(src.quote_evaluations),
                    },
                )
            )
            traces.append(f"SINGLE_SUPPLIER_DEPENDENCY {src.product_id} [MEDIUM]")

    # 5. Expiring inventory / projected waste / overbuy
    for need in needs:
        line = line_map.get(need.product_id)
        overbuy_qty = line.overbuy_qty if line else 0
        overbuy_days = (
            overbuy_qty / need.daily_demand
            if (need.daily_demand > 0 and overbuy_qty > 0)
            else 0.0
        )
        if (
            need.expired_stock > 0
            or need.projected_waste > 0
            or "expiring_soon" in need.flags
            or overbuy_days > dataset.config.overbuy_warning_days
        ):
            quotes = dataset.quotes_for(need.product_id)
            min_price = min((q.unit_price_inr for q in quotes), default=0.0)
            waste_value = round(need.projected_waste * min_price, 2)
            sev = (
                "MEDIUM"
                if (
                    plan_ro.monthly_budget_inr > 0
                    and waste_value > 0.05 * plan_ro.monthly_budget_inr
                )
                else "LOW"
            )
            flags.append(
                RiskFlag(
                    code="EXPIRY_WASTE",
                    severity=sev,
                    product_id=need.product_id,
                    product_name=need.product_name,
                    title=f"{need.product_name} — Inventory expiry / waste",
                    message=(
                        f"Excluded {need.expired_stock:.0f} expired unit(s); "
                        f"projected FEFO waste {need.projected_waste:.2f} unit(s) (est. Rs {waste_value:,.2f})."
                    ),
                    recommended_action="Quarantine expired stock and prioritize dispensing near-expiry batches.",
                    evidence={
                        "expired_stock": round(need.expired_stock, 2),
                        "projected_waste": round(need.projected_waste, 2),
                        "waste_value_inr": waste_value,
                        "overbuy_qty": overbuy_qty,
                    },
                )
            )
            traces.append(
                f"EXPIRY_WASTE {need.product_id} [{sev}]: expired={need.expired_stock}, waste={need.projected_waste:.2f}"
            )

    # 6. Quote price jumps vs quote_history.csv
    threshold = dataset.config.quote_jump_threshold_pct
    for line in plan_ro.line_items:
        if line.funded_qty <= 0:
            continue
        best_jump: tuple[float, float, float, str] | None = None
        for alloc in line.allocations:
            hist = dataset.quote_history_for(line.product_id, supplier_id=alloc.supplier_id)
            if not hist:
                continue
            latest = max(hist, key=lambda h: h.previous_date)
            prev_price = latest.previous_unit_price_inr
            jump_pct = ((alloc.unit_price_inr - prev_price) / prev_price) * 100.0
            if jump_pct > threshold:
                if best_jump is None or jump_pct > best_jump[0]:
                    best_jump = (jump_pct, prev_price, alloc.unit_price_inr, alloc.supplier_id)
        if best_jump is not None:
            jump_pct, prev_price, cur_price, sup_id = best_jump
            sev = "HIGH" if jump_pct > 2.0 * threshold else "MEDIUM"
            flags.append(
                RiskFlag(
                    code="QUOTE_JUMP",
                    severity=sev,
                    product_id=line.product_id,
                    product_name=line.product_name,
                    title=f"{line.product_name} — Supplier price jump",
                    message=(
                        f"{sup_id} unit price rose +{jump_pct:.1f}% (Rs {prev_price:,.2f} -> Rs {cur_price:,.2f}), "
                        f"above {threshold:.1f}% threshold."
                    ),
                    recommended_action="Verify market pricing or negotiate contract rate with supplier.",
                    evidence={
                        "supplier_id": sup_id,
                        "previous_unit_price_inr": round(prev_price, 2),
                        "current_unit_price_inr": round(cur_price, 2),
                        "jump_pct": round(jump_pct, 2),
                        "threshold_pct": threshold,
                    },
                )
            )
            traces.append(f"QUOTE_JUMP {line.product_id} [{sev}]: +{jump_pct:.1f}%")

    # 7. Low delivery buffer on funded on-time orders
    for line in plan_ro.line_items:
        if line.funded_qty <= 0 or line.has_late_approved or line.arrival_date is None:
            continue
        need = need_map[line.product_id]
        buf_days = (need.need_by_date - line.arrival_date).days
        if 0 <= buf_days < dataset.config.low_buffer_days:
            flags.append(
                RiskFlag(
                    code="LOW_BUFFER",
                    severity="MEDIUM",
                    product_id=line.product_id,
                    product_name=line.product_name,
                    title=f"{line.product_name} — Tight delivery buffer",
                    message=(
                        f"Order arrives on {line.arrival_date} with {buf_days} day(s) margin before "
                        f"deadline {need.need_by_date}."
                    ),
                    recommended_action="Confirm dispatch schedule promptly after PO approval.",
                    evidence={
                        "buffer_days": buf_days,
                        "low_buffer_days": dataset.config.low_buffer_days,
                    },
                )
            )
            traces.append(f"LOW_BUFFER {line.product_id} [MEDIUM]: buffer_days={buf_days}")

    # 8. Manual need overrides
    for need in needs:
        if need.manual_override:
            flags.append(
                RiskFlag(
                    code="MANUAL_OVERRIDE",
                    severity="LOW",
                    product_id=need.product_id,
                    product_name=need.product_name,
                    title=f"{need.product_name} — Requirement manually modified",
                    message=(
                        f"Planner adjusted requirement ({need.calculated_net_need} -> {need.net_need}) "
                        f"or deadline ({need.calculated_deadline_days}d -> {need.delivery_deadline_days}d). "
                        f"Note: {need.override_note}"
                    ),
                    recommended_action="Confirm manual adjustment before final approval.",
                    evidence={
                        "calculated_net_need": need.calculated_net_need,
                        "net_need": need.net_need,
                        "calculated_deadline_days": need.calculated_deadline_days,
                        "delivery_deadline_days": need.delivery_deadline_days,
                    },
                )
            )
            traces.append(f"MANUAL_OVERRIDE {need.product_id} [LOW]")

    flags.sort(key=lambda f: (_SEV_RANK[f.severity], f.product_id, f.code))
    summary = build_risk_summary(flags)
    return RiskReport(
        flags=flags,
        summary=summary,
        fallback_used=False,
        calculation_trace=traces,
    )
