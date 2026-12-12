"""Independent deterministic verification for NeedReport outputs."""

from __future__ import annotations

import re

from cocytus.models import Dataset
from cocytus.need.calculations import assess_product_need
from cocytus.need.schemas import NeedOverrideInput, NeedReport

_TOL = 0.02
_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_-])\d+(?:,\d{3})*(?:\.\d+)?(?![A-Za-z0-9_-])")
_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ignore\s+previous\s+instructions", re.IGNORECASE),
    re.compile(r"change\s+the\s+order", re.IGNORECASE),
)


def _close(actual: float | None, expected: float | None, tol: float = _TOL) -> bool:
    if actual is None or expected is None:
        return actual is None and expected is None
    return abs(actual - expected) <= tol


def check_explanation_numbers(
    text: str,
    report: NeedReport,
    *,
    product_name: str = "",
) -> list[str]:
    """Verify an explanation string introduces no numeric values absent from NeedReport."""
    if not text.strip():
        return []
    errors: list[str] = []
    words = text.split()
    if len(words) > 150:
        errors.append(f"{report.product_id}: explanation exceeds 150 words ({len(words)})")
    for pat in _INJECTION_PATTERNS:
        if pat.search(text):
            errors.append(f"{report.product_id}: explanation echoed untrusted prompt-injection text")
            break
    allowed: list[float] = [
        float(report.forecasted_monthly_consumption),
        float(report.daily_demand),
        float(report.usable_stock),
        float(report.expired_stock),
        float(report.projected_waste),
        float(report.in_transit_qty),
        float(report.safety_stock_qty),
        float(report.delivery_deadline_days),
        float(report.net_need),
        float(report.calculated_net_need),
        float(report.calculated_deadline_days),
    ]
    if report.days_of_cover is not None:
        allowed.append(float(report.days_of_cover))
    for trace_line in report.calculation_trace:
        scrubbed_trace = _DATE_RE.sub("", trace_line)
        for token in _NUMBER_RE.findall(scrubbed_trace):
            allowed.append(float(token.replace(",", "")))

    cleaned = text
    if product_name.strip():
        cleaned = re.sub(re.escape(product_name.strip()), "", cleaned, flags=re.IGNORECASE)
    scrubbed = _DATE_RE.sub("", cleaned)
    for token in _NUMBER_RE.findall(scrubbed):
        num = float(token.replace(",", ""))
        if not any(abs(num - ok) <= _TOL for ok in allowed):
            errors.append(
                f"{report.product_id}: invented number '{token}' in explanation is not in NeedReport"
            )
    return errors


def verify_need_report(
    report: NeedReport,
    dataset: Dataset,
    *,
    tol: float = _TOL,
    days_in_month: float = 30.0,
    override: NeedOverrideInput | None = None,
) -> list[str]:
    """Independently recompute NeedReport numbers/flags and return any violations."""
    errors: list[str] = []
    if override is None and report.manual_override:
        override = NeedOverrideInput(
            product_id=report.product_id,
            net_need=report.net_need,
            delivery_deadline_days=report.delivery_deadline_days,
            tier=report.tier,
            note=report.override_note,
        )
    try:
        expected = assess_product_need(
            report.product_id,
            dataset,
            days_in_month=days_in_month,
            override=override,
        )
    except KeyError:
        return [f"Unknown product_id '{report.product_id}'"]

    if report.tier != expected.tier:
        errors.append(f"{report.product_id}: tier={report.tier} != expected {expected.tier}")
    if not _close(report.daily_demand, expected.daily_demand, tol):
        errors.append(
            f"{report.product_id}: daily_demand={report.daily_demand} != expected {expected.daily_demand}"
        )
    if not _close(report.usable_stock, expected.usable_stock, tol):
        errors.append(
            f"{report.product_id}: usable_stock={report.usable_stock} != expected {expected.usable_stock}"
        )
    if not _close(report.projected_waste, expected.projected_waste, tol):
        errors.append(
            f"{report.product_id}: projected_waste={report.projected_waste} != expected {expected.projected_waste}"
        )
    if report.in_transit_qty != expected.in_transit_qty:
        errors.append(
            f"{report.product_id}: in_transit_qty={report.in_transit_qty} != expected {expected.in_transit_qty}"
        )
    if report.stockout_date != expected.stockout_date:
        errors.append(
            f"{report.product_id}: stockout_date={report.stockout_date} != expected {expected.stockout_date}"
        )
    if report.need_by_date != expected.need_by_date:
        errors.append(
            f"{report.product_id}: need_by_date={report.need_by_date} != expected {expected.need_by_date}"
        )
    if report.delivery_deadline_days != expected.delivery_deadline_days:
        errors.append(
            f"{report.product_id}: delivery_deadline_days={report.delivery_deadline_days} != expected {expected.delivery_deadline_days}"
        )
    if not _close(report.days_of_cover, expected.days_of_cover, tol):
        errors.append(
            f"{report.product_id}: days_of_cover={report.days_of_cover} != expected {expected.days_of_cover}"
        )
    if report.net_need != expected.net_need:
        errors.append(
            f"{report.product_id}: net_need={report.net_need} != expected {expected.net_need}"
        )
    if set(report.flags) != set(expected.flags):
        errors.append(
            f"{report.product_id}: flags={report.flags} != expected {expected.flags}"
        )

    product_name = dataset.product_by_id(report.product_id).name
    errors.extend(
        check_explanation_numbers(report.explanation, expected, product_name=product_name)
    )
    return errors
