"""Pure deterministic Need Agent calculations (SMA demand, FEFO stock, safety stock, deadline)."""

from __future__ import annotations

import math
from datetime import date, timedelta

from cocytus.models import Config, Dataset, Product
from cocytus.need.schemas import NeedFlag, NeedOverrideInput, NeedReport

_DEFAULT_DAYS_IN_MONTH = 30.0


def compute_forecast_demand(
    product_id: str,
    dataset: Dataset,
    *,
    days_in_month: float = _DEFAULT_DAYS_IN_MONTH,
) -> tuple[float, float, list[str]]:
    """Compute Simple Moving Average (SMA) monthly consumption and daily demand.

    Uses the most recent `config.forecast_window_months` consumption records.
    """
    if days_in_month <= 0:
        raise ValueError(f"days_in_month must be positive, got {days_in_month}")

    records = dataset.usage_for(product_id)
    if not records:
        return (
            0.0,
            0.0,
            [f"SMA forecast = 0.00/month, daily_demand = 0.0000/day (no usage records for {product_id})"],
        )

    window = max(1, dataset.config.forecast_window_months)
    recent = records[-window:]
    monthly_avg = sum(rec.units for rec in recent) / len(recent)
    daily_demand = monthly_avg / days_in_month

    months_str = ", ".join(f"{r.month}:{r.units}" for r in recent)
    traces = [
        f"SMA({len(recent)}m) = ({months_str}) / {len(recent)} = {monthly_avg:.2f}/month",
        f"daily_demand = {monthly_avg:.2f} / {days_in_month:g} = {daily_demand:.4f}/day",
    ]
    return monthly_avg, daily_demand, traces


def compute_safety_stock(
    product: Product,
    config: Config,
    daily_demand: float,
) -> tuple[int, str]:
    """Compute required safety stock units according to configurable safety_stock_policy."""
    days_total = product.safety_stock_days + config.safety_stock_days
    days_based = math.ceil(daily_demand * days_total) if (daily_demand > 0 and days_total > 0) else 0
    qty_based = product.safety_stock_qty

    if config.safety_stock_policy == "fixed_qty":
        safety = qty_based
    elif config.safety_stock_policy == "days_of_cover":
        safety = days_based
    else:  # "max"
        safety = max(qty_based, days_based)

    trace = (
        f"safety_stock ({config.safety_stock_policy}) = {safety} {product.unit}(s) "
        f"[fixed={qty_based}, {days_total}d_cover={days_based}]"
    )
    return safety, trace


def simulate_fefo(
    product_id: str,
    dataset: Dataset,
    daily_demand: float,
    horizon_days: int,
) -> tuple[float, float, float, date | None, bool, list[str]]:
    """Evaluate stock batches in FEFO order, excluding expired and expiring-before-use stock."""
    today = dataset.config.planning_date
    warning_cutoff = today + timedelta(days=dataset.config.expiry_warning_days)
    batches = sorted(dataset.batches_for(product_id), key=lambda b: (b.expiry_date, b.batch_id))

    usable_stock = 0.0
    expired_stock = 0.0
    projected_waste = 0.0
    used = 0.0
    expiring_soon = False
    traces: list[str] = []

    if not batches:
        traces.append("FEFO: no stock batches on hand -> usable=0.00, expired=0.00, waste=0.00")

    for batch in batches:
        if batch.qty > 0 and batch.expiry_date <= warning_cutoff:
            expiring_soon = True

        days_left = (batch.expiry_date - today).days
        if days_left <= 0:
            expired_stock += float(batch.qty)
            projected_waste += float(batch.qty)
            traces.append(
                f"FEFO batch {batch.batch_id} (qty={batch.qty}, exp={batch.expiry_date}): "
                f"EXPIRED ({days_left}d) -> excluded from usable stock"
            )
            continue

        if daily_demand <= 0:
            usable_stock += float(batch.qty)
            traces.append(
                f"FEFO batch {batch.batch_id} (qty={batch.qty}, exp={batch.expiry_date}): "
                f"daily_demand=0 -> usable={float(batch.qty):.2f}"
            )
            continue

        capacity = max(0.0, days_left * daily_demand - used)
        take = min(float(batch.qty), capacity)
        waste = float(batch.qty) - take
        usable_stock += take
        projected_waste += waste
        used += take
        traces.append(
            f"FEFO batch {batch.batch_id} (qty={batch.qty}, exp={batch.expiry_date}, {days_left}d left): "
            f"usable={take:.2f}, projected_waste={waste:.2f}"
        )

    if daily_demand <= 0:
        stockout_dt: date | None = None
        traces.append("stockout_date = None (daily_demand = 0)")
    else:
        on_hand_cover = usable_stock / daily_demand
        if on_hand_cover >= horizon_days:
            stockout_dt = None
            traces.append(
                f"stockout_date = None (on-hand cover {on_hand_cover:.2f}d >= cycle {horizon_days}d)"
            )
        else:
            stockout_dt = today + timedelta(days=int(on_hand_cover))
            traces.append(
                f"stockout_date = {today} + floor({usable_stock:.2f} / {daily_demand:.4f} = {on_hand_cover:.2f}d) = {stockout_dt}"
            )

    return usable_stock, expired_stock, projected_waste, stockout_dt, expiring_soon, traces


def compute_in_transit(
    product_id: str,
    dataset: Dataset,
    horizon_days: int,
    stockout_date: date | None,
) -> tuple[int, bool, str]:
    """Sum confirmed incoming orders arriving within the order cycle."""
    today = dataset.config.planning_date
    horizon_cutoff = today + timedelta(days=horizon_days)
    counted = [
        t for t in dataset.in_transit_for(product_id) if today <= t.arrival_date <= horizon_cutoff
    ]
    in_transit_qty = sum(t.qty for t in counted)
    late_in_transit = stockout_date is not None and any(
        t.arrival_date > stockout_date for t in counted
    )
    trace = (
        f"in_transit_qty = {in_transit_qty} (arriving <= {horizon_cutoff}, "
        f"late_in_transit={late_in_transit})"
    )
    return in_transit_qty, late_in_transit, trace


def compute_deadline_and_stockout(
    product_id: str,
    dataset: Dataset,
    daily_demand: float,
    usable_stock: float,
    safety_stock_qty: int,
    net_need: int,
) -> tuple[int, date, date | None, str]:
    """Compute delivery deadline (days) and projected shortage date after pre-stockout in-transit.

    If effective stock exceeds safety stock, the order must arrive before stock drops below safety stock:
        deadline_days = floor((effective_stock - safety_stock) / daily_demand) - delivery_buffer_days
    If effective stock is already at or below safety stock, the order must arrive before stockout:
        deadline_days = floor(effective_stock / daily_demand) - delivery_buffer_days
    """
    today = dataset.config.planning_date
    cycle_days = dataset.config.order_cycle_days
    cycle_end = today + timedelta(days=cycle_days)

    if daily_demand <= 0:
        return (
            cycle_days,
            cycle_end,
            None,
            f"delivery_deadline = {cycle_days}d ({cycle_end}, daily_demand = 0)",
        )

    stock = usable_stock
    cover = stock / daily_demand
    counted = sorted(
        (t for t in dataset.in_transit_for(product_id) if today <= t.arrival_date <= cycle_end),
        key=lambda t: (t.arrival_date, t.supplier_id),
    )
    landed_qty = 0
    for shipment in counted:
        stockout_dt_cur = today + timedelta(days=int(cover))
        if shipment.arrival_date <= stockout_dt_cur:
            stock += shipment.qty
            landed_qty += shipment.qty
            cover = stock / daily_demand
        else:
            break

    effective_stockout: date | None = (
        None if cover >= cycle_days else today + timedelta(days=int(cover))
    )

    if net_need == 0:
        return (
            cycle_days,
            cycle_end,
            effective_stockout,
            f"delivery_deadline = {cycle_days}d ({cycle_end}, net_need = 0)",
        )

    if stock > safety_stock_qty:
        raw_days = int((stock - safety_stock_qty) / daily_demand) - dataset.config.delivery_buffer_days
        deadline_days = max(1, min(cycle_days, raw_days))
        basis = f"({stock:.1f} - safety {safety_stock_qty}) / {daily_demand:.4f}"
    else:
        raw_days = int(stock / daily_demand) - dataset.config.delivery_buffer_days
        deadline_days = max(0, min(cycle_days, raw_days))
        basis = f"{stock:.1f} / {daily_demand:.4f} (at/below safety {safety_stock_qty})"

    need_by = today + timedelta(days=deadline_days)
    trace = (
        f"delivery_deadline = {deadline_days}d ({need_by}) from {basis}; "
        f"pre-stockout transit={landed_qty}"
    )
    return deadline_days, need_by, effective_stockout, trace


def assess_product_need(
    product_id: str,
    dataset: Dataset,
    *,
    days_in_month: float = _DEFAULT_DAYS_IN_MONTH,
    override: NeedOverrideInput | None = None,
) -> NeedReport:
    """Compute the complete deterministic NeedReport for a single product."""
    product = dataset.product_by_id(product_id)
    cycle_days = dataset.config.order_cycle_days

    monthly_avg, daily_demand, demand_traces = compute_forecast_demand(
        product_id, dataset, days_in_month=days_in_month
    )
    safety_stock_qty, safety_trace = compute_safety_stock(
        product, dataset.config, daily_demand
    )
    usable_stock, expired_stock, projected_waste, onhand_stockout, expiring_soon, fefo_traces = (
        simulate_fefo(product_id, dataset, daily_demand, cycle_days)
    )
    in_transit_qty, late_in_transit, transit_trace = compute_in_transit(
        product_id, dataset, cycle_days, onhand_stockout
    )

    cycle_demand = daily_demand * cycle_days
    raw_need = max(0.0, cycle_demand + safety_stock_qty - usable_stock - in_transit_qty)
    calc_net_need = math.ceil(raw_need)
    need_trace = (
        f"net_need = ceil(max(0, {cycle_demand:.2f} forecast + {safety_stock_qty} safety "
        f"- {usable_stock:.2f} usable - {in_transit_qty} in_transit)) = {calc_net_need}"
    )

    calc_deadline_days, need_by_date, effective_stockout, deadline_trace = (
        compute_deadline_and_stockout(
            product_id,
            dataset,
            daily_demand,
            usable_stock,
            safety_stock_qty,
            calc_net_need,
        )
    )

    total_available = usable_stock + in_transit_qty
    days_of_cover = round(total_available / daily_demand, 2) if daily_demand > 0 else None

    effective_tier = product.priority
    effective_net_need = calc_net_need
    effective_deadline_days = calc_deadline_days
    manual_override = False
    override_note = ""
    override_traces: list[str] = []

    if override is not None:
        if override.net_need is not None and override.net_need != calc_net_need:
            effective_net_need = override.net_need
            manual_override = True
            override_traces.append(
                f"Manual override net_need: {calc_net_need} -> {effective_net_need}"
            )
        if (
            override.delivery_deadline_days is not None
            and override.delivery_deadline_days != calc_deadline_days
        ):
            effective_deadline_days = override.delivery_deadline_days
            need_by_date = dataset.config.planning_date + timedelta(
                days=effective_deadline_days
            )
            manual_override = True
            override_traces.append(
                f"Manual override delivery_deadline_days: {calc_deadline_days}d -> {effective_deadline_days}d ({need_by_date})"
            )
        if override.tier is not None and override.tier != product.priority:
            effective_tier = override.tier
            manual_override = True
            override_traces.append(
                f"Manual override priority: {product.priority} -> {effective_tier}"
            )
        if manual_override:
            override_note = override.note.strip() or "Modified by planner prior to sourcing"

    flags: list[NeedFlag] = []
    if expiring_soon:
        flags.append("expiring_soon")
    if expired_stock > 0:
        flags.append("expired_stock_excluded")
    if effective_net_need == 0 and in_transit_qty == 0:
        flags.append("healthy")
    if in_transit_qty > 0 and effective_net_need == 0:
        flags.append("covered_by_in_transit")
    elif in_transit_qty > 0 and effective_net_need > 0:
        flags.append("partial_in_transit")
    if late_in_transit:
        flags.append("late_in_transit")
    if manual_override:
        flags.append("manual_override")

    if effective_net_need == 0:
        explanation = (
            f"{product.name} ({effective_tier}): no purchase required "
            f"(usable {usable_stock:.0f}, in-transit {in_transit_qty}, "
            f"forecast {monthly_avg:.0f}/mo + safety {safety_stock_qty})."
        )
    else:
        explanation = (
            f"{product.name} ({effective_tier}): require {effective_net_need} {product.unit}(s) "
            f"within {effective_deadline_days} day(s) (by {need_by_date}); "
            f"forecast {monthly_avg:.0f}, safety {safety_stock_qty}, usable {usable_stock:.0f}, "
            f"in-transit {in_transit_qty}."
        )
    if manual_override:
        explanation += f" [Manual override: {override_note}]"

    all_traces = [
        *demand_traces,
        safety_trace,
        *fefo_traces,
        transit_trace,
        need_trace,
        deadline_trace,
        *override_traces,
    ]

    return NeedReport(
        product_id=product_id,
        product_name=product.name,
        unit=product.unit,
        tier=effective_tier,
        forecasted_monthly_consumption=round(monthly_avg, 2),
        daily_demand=round(daily_demand, 4),
        usable_stock=round(usable_stock, 4),
        expired_stock=round(expired_stock, 4),
        projected_waste=round(projected_waste, 4),
        in_transit_qty=in_transit_qty,
        safety_stock_qty=safety_stock_qty,
        stockout_date=effective_stockout,
        delivery_deadline_days=effective_deadline_days,
        need_by_date=need_by_date,
        days_of_cover=days_of_cover,
        net_need=effective_net_need,
        calculated_net_need=calc_net_need,
        calculated_deadline_days=calc_deadline_days,
        manual_override=manual_override,
        override_note=override_note,
        flags=flags,
        calculation_trace=all_traces,
        explanation=explanation,
        fallback_used=False,
    )


def assess_all_needs(
    dataset: Dataset,
    *,
    days_in_month: float = _DEFAULT_DAYS_IN_MONTH,
    overrides: dict[str, NeedOverrideInput] | None = None,
) -> list[NeedReport]:
    """Compute NeedReports for every product in the dataset."""
    ovr_map = overrides or {}
    return [
        assess_product_need(
            pid,
            dataset,
            days_in_month=days_in_month,
            override=ovr_map.get(pid),
        )
        for pid in dataset.product_ids()
    ]
