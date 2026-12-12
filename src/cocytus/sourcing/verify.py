"""Independent deterministic verification and LLM number-checker for SourcingResult."""

from __future__ import annotations

import re
from typing import Any

from cocytus.models import Dataset
from cocytus.need.schemas import NeedReport
from cocytus.sourcing.engine import source_product
from cocytus.sourcing.schemas import SourcingResult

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


def check_sourcing_numbers(
    text: str,
    result: SourcingResult,
    dataset: Dataset,
) -> list[str]:
    """Reject any LLM text containing a number absent from structured SourcingResult."""
    if not text.strip():
        return []

    errors: list[str] = []
    words = text.split()
    if len(words) > 150:
        errors.append(f"{result.product_id}: summary_text exceeds 150 words ({len(words)})")
    for pat in _INJECTION_PATTERNS:
        if pat.search(text):
            errors.append(f"{result.product_id}: summary_text echoed untrusted prompt-injection text")
            break

    product = dataset.product_by_id(result.product_id)
    cleaned = text
    if product.name.strip():
        cleaned = re.sub(re.escape(product.name.strip()), "", cleaned, flags=re.IGNORECASE)
    for quote in dataset.quotes_for(result.product_id):
        cleaned = re.sub(re.escape(quote.supplier_id), "", cleaned, flags=re.IGNORECASE)

    payload = result.model_dump(mode="json", exclude={"summary_text"})
    allowed: set[float] = set()
    _collect_numbers(payload, allowed)

    scrubbed = _DATE_RE.sub("", cleaned)
    for token in _NUMBER_RE.findall(scrubbed):
        num = float(token.replace(",", ""))
        if not any(abs(num - ok) <= _TOL for ok in allowed):
            errors.append(
                f"{result.product_id}: invented number '{token}' in summary_text is not in SourcingResult"
            )
    return errors


def verify_sourcing_result(
    result: SourcingResult,
    need: NeedReport,
    dataset: Dataset,
    *,
    tol: float = _TOL,
) -> list[str]:
    """Independently recompute filters, options, and late separations for SourcingResult."""
    errors: list[str] = []
    if result.product_id != need.product_id:
        return [f"Mismatched product_id '{result.product_id}' != '{need.product_id}'"]

    expected = source_product(need, dataset)

    if result.net_need != expected.net_need:
        errors.append(f"{result.product_id}: net_need={result.net_need} != expected {expected.net_need}")
    if result.deadline != expected.deadline:
        errors.append(f"{result.product_id}: deadline={result.deadline} != expected {expected.deadline}")
    if result.status != expected.status:
        errors.append(f"{result.product_id}: status={result.status} != expected {expected.status}")
    if result.eligible_on_time_count != expected.eligible_on_time_count:
        errors.append(
            f"{result.product_id}: eligible_on_time_count={result.eligible_on_time_count} != {expected.eligible_on_time_count}"
        )
    if result.late_alternative_count != expected.late_alternative_count:
        errors.append(
            f"{result.product_id}: late_alternative_count={result.late_alternative_count} != {expected.late_alternative_count}"
        )

    actual_evals = {(e.supplier_id, e.eligibility_code) for e in result.quote_evaluations}
    exp_evals = {(e.supplier_id, e.eligibility_code) for e in expected.quote_evaluations}
    if actual_evals != exp_evals:
        errors.append(
            f"{result.product_id}: quote_evaluations mismatch {sorted(actual_evals)} != {sorted(exp_evals)}"
        )

    if len(result.on_time_options) != len(expected.on_time_options):
        errors.append(
            f"{result.product_id}: on_time_options length {len(result.on_time_options)} != {len(expected.on_time_options)}"
        )
    else:
        for idx, (actual_opt, exp_opt) in enumerate(zip(result.on_time_options, expected.on_time_options)):
            if not _close(actual_opt.total_cost_inr, exp_opt.total_cost_inr, tol):
                errors.append(
                    f"{result.product_id}: on_time_options[{idx}].total_cost_inr={actual_opt.total_cost_inr} != {exp_opt.total_cost_inr}"
                )

    errors.extend(check_sourcing_numbers(result.summary_text, expected, dataset))
    return errors
