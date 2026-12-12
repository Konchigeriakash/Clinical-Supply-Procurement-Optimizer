"""Deterministic Sourcing Agent engine: supplier filtering, option discovery, late separation."""

from __future__ import annotations

import math
from datetime import timedelta

from cocytus.models import Dataset, Quote, Supplier
from cocytus.need.schemas import NeedReport
from cocytus.sourcing.schemas import (
    Allocation,
    EligibilityCode,
    QuoteEvaluation,
    SourcingResult,
    SourcingStatus,
    SupplierOption,
)


def ceil_to_pack(qty: int, pack_size: int) -> int:
    """Round qty up to the nearest multiple of pack_size."""
    if qty <= 0:
        return 0
    if pack_size <= 1:
        return qty
    return math.ceil(qty / pack_size) * pack_size


def floor_to_pack(qty: int, pack_size: int) -> int:
    """Round qty down to the nearest multiple of pack_size."""
    if qty <= 0:
        return 0
    if pack_size <= 1:
        return qty
    return (qty // pack_size) * pack_size


def evaluate_quote(
    quote: Quote,
    supplier: Supplier,
    need: NeedReport,
    dataset: Dataset,
) -> QuoteEvaluation:
    """Evaluate a single supplier quotation against all eligibility and deadline rules."""
    today = dataset.config.planning_date
    min_rel = dataset.config.min_reliability(need.tier)
    arr_date = today + timedelta(days=quote.total_days)
    eff_moq = ceil_to_pack(quote.min_order_qty, quote.pack_size)
    eff_max = floor_to_pack(quote.max_available_qty, quote.pack_size)

    days_late = max(0, quote.total_days - need.delivery_deadline_days)
    is_on_time = quote.total_days <= need.delivery_deadline_days

    code: EligibilityCode
    reason: str
    if not supplier.eligible:
        code = "SUPPLIER_INELIGIBLE"
        reason = f"Supplier {supplier.name} is marked ineligible for procurement."
    elif supplier.reliability_pct < min_rel:
        code = "LOW_RELIABILITY"
        reason = (
            f"Reliability {supplier.reliability_pct:.1f}% is below {need.tier} minimum "
            f"{min_rel:.1f}%."
        )
    elif quote.valid_until is not None and quote.valid_until < today:
        code = "EXPIRED_QUOTE"
        reason = f"Quotation expired on {quote.valid_until} (before planning date {today})."
    elif not quote.in_stock or quote.max_available_qty <= 0:
        code = "OUT_OF_STOCK"
        reason = "Supplier reports item out of stock (available qty = 0)."
    elif eff_max < eff_moq:
        code = "INSUFFICIENT_STOCK"
        reason = (
            f"Usable capacity {eff_max} (pack {quote.pack_size}) is below "
            f"effective MOQ {eff_moq}."
        )
    elif not is_on_time:
        code = "LATE_ALTERNATIVE"
        reason = (
            f"Delivery {quote.total_days}d (arrives {arr_date}) exceeds {need.delivery_deadline_days}d "
            f"deadline by {days_late}d; separated as late alternative requiring approval."
        )
    else:
        code = "ELIGIBLE_ON_TIME"
        reason = (
            f"Eligible and on time ({quote.total_days}d <= {need.delivery_deadline_days}d deadline, "
            f"capacity {eff_max}, reliability {supplier.reliability_pct:.1f}%)."
        )

    est_qty = 0
    est_cost = 0.0
    if need.net_need > 0 and code in {"ELIGIBLE_ON_TIME", "LATE_ALTERNATIVE"}:
        target = ceil_to_pack(max(need.net_need, eff_moq), quote.pack_size)
        est_qty = min(target, eff_max)
        if est_qty >= eff_moq:
            est_cost = round(est_qty * quote.unit_price_inr + quote.additional_cost_inr, 2)
        else:
            est_qty = 0

    return QuoteEvaluation(
        supplier_id=quote.supplier_id,
        supplier_name=supplier.name,
        eligible_supplier=supplier.eligible,
        reliability_pct=supplier.reliability_pct,
        unit_price_inr=quote.unit_price_inr,
        min_order_qty=quote.min_order_qty,
        pack_size=quote.pack_size,
        effective_moq=eff_moq,
        max_available_qty=quote.max_available_qty,
        effective_max_qty=eff_max,
        lead_days=quote.lead_days,
        delay_days=quote.delay_days,
        total_days=quote.total_days,
        arrival_date=arr_date,
        additional_cost_inr=quote.additional_cost_inr,
        valid_until=quote.valid_until,
        in_stock=quote.in_stock,
        eligibility_code=code,
        is_on_time=(code == "ELIGIBLE_ON_TIME"),
        is_late_alternative=(code == "LATE_ALTERNATIVE"),
        days_late=days_late,
        estimated_qty_for_need=est_qty,
        estimated_total_cost_inr=est_cost,
        reason=reason,
    )


def _build_single_option(
    ev: QuoteEvaluation,
    net_need: int,
    *,
    is_on_time: bool,
) -> SupplierOption | None:
    target = ceil_to_pack(max(net_need, ev.effective_moq), ev.pack_size)
    if ev.effective_max_qty >= target:
        qty = target
    elif ev.effective_max_qty >= ev.effective_moq:
        qty = ev.effective_max_qty
    else:
        return None

    covered = min(qty, net_need)
    shortfall = max(0, net_need - qty)
    overbuy = max(0, qty - net_need)
    cost = round(qty * ev.unit_price_inr + ev.additional_cost_inr, 2)
    overbuy_cost = round(overbuy * ev.unit_price_inr, 2)

    return SupplierOption(
        option_label=ev.supplier_id,
        allocations=[
            Allocation(
                supplier_id=ev.supplier_id,
                qty=qty,
                unit_price_inr=ev.unit_price_inr,
                additional_cost_inr=ev.additional_cost_inr,
                cost_inr=cost,
                arrival_date=ev.arrival_date,
                arrival_days=ev.total_days,
                reliability_pct=ev.reliability_pct,
                is_late=not is_on_time,
            )
        ],
        total_qty=qty,
        covered_qty=covered,
        shortfall_qty=shortfall,
        partial_supply=shortfall > 0,
        total_cost_inr=cost,
        overbuy_qty=overbuy,
        overbuy_cost_inr=overbuy_cost,
        reliability_pct=ev.reliability_pct,
        arrival_days=ev.total_days,
        arrival_date=ev.arrival_date,
        is_split=False,
        is_on_time=is_on_time,
    )


def _build_split_options(
    pool: list[QuoteEvaluation],
    net_need: int,
    max_split_suppliers: int,
    *,
    is_on_time: bool,
) -> list[SupplierOption]:
    """Identify beneficial multi-supplier split options when a cheaper supplier is capacity-capped."""
    if len(pool) < 2 or max_split_suppliers < 2 or net_need <= 0:
        return []

    cheapest_first = sorted(
        pool,
        key=lambda e: (e.unit_price_inr, e.additional_cost_inr, -e.reliability_pct, e.total_days, e.supplier_id),
    )
    if not any(e.effective_max_qty < net_need for e in cheapest_first):
        return []

    allocations: list[Allocation] = []
    remaining = net_need
    for ev in cheapest_first:
        if len(allocations) >= max_split_suppliers or remaining <= 0:
            break
        if ev.effective_max_qty < ev.effective_moq:
            continue
        desired = ceil_to_pack(remaining, ev.pack_size)
        if desired < ev.effective_moq:
            # Skip forcing an MOQ larger than remaining unless no full alternative exists
            if len(allocations) > 0:
                continue
            desired = ev.effective_moq
        alloc_qty = min(desired, ev.effective_max_qty)
        if alloc_qty < ev.effective_moq:
            continue
        cost = round(alloc_qty * ev.unit_price_inr + ev.additional_cost_inr, 2)
        allocations.append(
            Allocation(
                supplier_id=ev.supplier_id,
                qty=alloc_qty,
                unit_price_inr=ev.unit_price_inr,
                additional_cost_inr=ev.additional_cost_inr,
                cost_inr=cost,
                arrival_date=ev.arrival_date,
                arrival_days=ev.total_days,
                reliability_pct=ev.reliability_pct,
                is_late=not is_on_time,
            )
        )
        remaining = max(0, remaining - alloc_qty)

    if len(allocations) < 2:
        return []

    total_qty = sum(a.qty for a in allocations)
    covered = min(total_qty, net_need)
    shortfall = max(0, net_need - total_qty)
    overbuy = max(0, total_qty - net_need)
    total_cost = round(sum(a.cost_inr for a in allocations), 2)
    overbuy_cost = round(overbuy * allocations[-1].unit_price_inr, 2) if overbuy > 0 else 0.0
    label = " + ".join(a.supplier_id for a in allocations)

    return [
        SupplierOption(
            option_label=label,
            allocations=allocations,
            total_qty=total_qty,
            covered_qty=covered,
            shortfall_qty=shortfall,
            partial_supply=shortfall > 0,
            total_cost_inr=total_cost,
            overbuy_qty=overbuy,
            overbuy_cost_inr=overbuy_cost,
            reliability_pct=min(a.reliability_pct for a in allocations),
            arrival_days=max(a.arrival_days for a in allocations),
            arrival_date=max(a.arrival_date for a in allocations),
            is_split=True,
            is_on_time=is_on_time,
        )
    ]


def _option_sort_key(opt: SupplierOption) -> tuple[int, float, float, int, str]:
    return (
        1 if opt.partial_supply else 0,
        opt.total_cost_inr,
        -opt.reliability_pct,
        opt.arrival_days,
        opt.option_label,
    )


def _late_sort_key(opt: SupplierOption) -> tuple[int, int, float, float, str]:
    return (
        opt.arrival_days,
        1 if opt.partial_supply else 0,
        opt.total_cost_inr,
        -opt.reliability_pct,
        opt.option_label,
    )


def source_product(need: NeedReport, dataset: Dataset) -> SourcingResult:
    """Evaluate all quotations for a product and produce on-time options + separate late alternatives."""
    product = dataset.product_by_id(need.product_id)
    quotes = sorted(dataset.quotes_for(need.product_id), key=lambda q: q.supplier_id)

    evaluations: list[QuoteEvaluation] = []
    for quote in quotes:
        supplier = dataset.supplier_by_id(quote.supplier_id)
        evaluations.append(evaluate_quote(quote, supplier, need, dataset))

    if need.net_need == 0:
        return SourcingResult(
            product_id=need.product_id,
            product_name=product.name,
            net_need=0,
            delivery_deadline_days=need.delivery_deadline_days,
            deadline=need.need_by_date,
            status="NO_ORDER_NEEDED",
            quote_evaluations=evaluations,
            on_time_options=[],
            late_options=[],
            eligible_on_time_count=sum(1 for e in evaluations if e.is_on_time),
            late_alternative_count=sum(1 for e in evaluations if e.is_late_alternative),
            total_on_time_capacity=sum(e.effective_max_qty for e in evaluations if e.is_on_time),
            missing_quotes=(len(quotes) == 0),
            calculation_trace=["net_need = 0 -> no order needed"],
            summary_text=f"{product.name}: stock and incoming supply cover requirement; no purchase needed.",
            fallback_used=False,
        )

    on_time_evals = [e for e in evaluations if e.is_on_time]
    late_evals = [e for e in evaluations if e.is_late_alternative]
    total_on_time_cap = sum(e.effective_max_qty for e in on_time_evals)

    on_time_options: list[SupplierOption] = []
    for ev in on_time_evals:
        opt = _build_single_option(ev, need.net_need, is_on_time=True)
        if opt is not None:
            on_time_options.append(opt)
    on_time_options.extend(
        _build_split_options(
            on_time_evals,
            need.net_need,
            dataset.config.max_split_suppliers,
            is_on_time=True,
        )
    )
    on_time_options.sort(key=_option_sort_key)

    late_options: list[SupplierOption] = []
    for ev in late_evals:
        opt = _build_single_option(ev, need.net_need, is_on_time=False)
        if opt is not None:
            late_options.append(opt)
    late_options.sort(key=_late_sort_key)

    if any(not o.partial_supply for o in on_time_options):
        status: SourcingStatus = "ON_TIME_OPTIONS_FOUND"
    elif on_time_options:
        status = "PARTIAL_ON_TIME_ONLY"
    elif late_options:
        status = "LATE_ONLY"
    else:
        status = "NO_VIABLE_SUPPLIER"

    traces = [
        f"{ev.supplier_id}: {ev.eligibility_code} — {ev.reason}"
        for ev in evaluations
    ]
    if not quotes:
        traces.append(f"No supplier quotations found for {product.product_id}.")

    if status == "ON_TIME_OPTIONS_FOUND":
        best = on_time_options[0]
        summary_text = (
            f"{product.name}: {len(on_time_evals)} on-time supplier(s) eligible; "
            f"lowest-cost feasible option is {best.option_label} "
            f"({best.total_qty} {product.unit}(s) for Rs {best.total_cost_inr:,.2f}, arrives {best.arrival_date})."
        )
    elif status == "PARTIAL_ON_TIME_ONLY":
        best = on_time_options[0]
        summary_text = (
            f"{product.name}: on-time capacity ({total_on_time_cap}) is below requirement ({need.net_need}); "
            f"best on-time partial option covers {best.covered_qty} units via {best.option_label} "
            f"(Rs {best.total_cost_inr:,.2f})."
        )
    elif status == "LATE_ONLY":
        earliest = late_options[0]
        summary_text = (
            f"{product.name}: no eligible supplier meets the {need.delivery_deadline_days}d deadline ({need.need_by_date}); "
            f"{len(late_evals)} late alternative(s) available (earliest: {earliest.option_label}, "
            f"{earliest.arrival_days}d / {earliest.arrival_date}, Rs {earliest.total_cost_inr:,.2f}) requiring explicit approval."
        )
    else:
        summary_text = (
            f"{product.name}: no viable supplier found for {need.net_need} {product.unit}(s)."
        )

    return SourcingResult(
        product_id=need.product_id,
        product_name=product.name,
        net_need=need.net_need,
        delivery_deadline_days=need.delivery_deadline_days,
        deadline=need.need_by_date,
        status=status,
        quote_evaluations=evaluations,
        on_time_options=on_time_options,
        late_options=late_options,
        eligible_on_time_count=len(on_time_evals),
        late_alternative_count=len(late_evals),
        total_on_time_capacity=total_on_time_cap,
        missing_quotes=(len(quotes) == 0),
        calculation_trace=traces,
        summary_text=summary_text,
        fallback_used=False,
    )


def source_all_products(needs: list[NeedReport], dataset: Dataset) -> list[SourcingResult]:
    """Evaluate supplier options for every product in needs."""
    return [source_product(need, dataset) for need in needs]
