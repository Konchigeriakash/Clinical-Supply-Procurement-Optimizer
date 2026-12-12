"""Independent deterministic verification and LLM summary validator for RiskReport."""

from __future__ import annotations

import re
from typing import Any

from cocytus.budget.schemas import BudgetPlan
from cocytus.models import Dataset
from cocytus.need.schemas import NeedReport
from cocytus.risk.engine import review_risks
from cocytus.risk.schemas import RiskFlag, RiskReport
from cocytus.sourcing.schemas import SourcingResult

_TOL = 0.02
_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_-])\d+(?:,\d{3})*(?:\.\d+)?(?![A-Za-z0-9_-])")
_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ignore\s+previous\s+instructions", re.IGNORECASE),
    re.compile(r"change\s+the\s+order", re.IGNORECASE),
)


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


def check_risk_summary(
    summary: str,
    flags: list[RiskFlag],
    plan: BudgetPlan,
    dataset: Dataset,
) -> list[str]:
    """Validate risk summary word count (<=150), injection safety, and number allowlist."""
    errors: list[str] = []
    if not summary.strip():
        return ["RiskReport summary must not be empty"]

    words = summary.split()
    if len(words) > 150:
        errors.append(f"RiskReport summary exceeds 150 words ({len(words)})")

    for pat in _INJECTION_PATTERNS:
        if pat.search(summary):
            errors.append("RiskReport summary echoed untrusted prompt-injection instruction")
            break

    cleaned = summary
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

    allowed: set[float] = {
        float(len(flags)),
        float(sum(1 for f in flags if f.severity == "HIGH")),
        float(sum(1 for f in flags if f.severity == "MEDIUM")),
        float(sum(1 for f in flags if f.severity == "LOW")),
    }
    for flag in flags:
        _collect_numbers(flag.model_dump(mode="json"), allowed)
    _collect_numbers(plan.model_dump(mode="json", exclude={"explanation"}), allowed)

    scrubbed = _DATE_RE.sub("", cleaned)
    for token in _NUMBER_RE.findall(scrubbed):
        num = float(token.replace(",", ""))
        if not any(abs(num - ok) <= _TOL for ok in allowed):
            errors.append(
                f"Invented number '{token}' in RiskReport summary is not in flags or plan"
            )
    return errors


def verify_risk_report(
    report: RiskReport,
    plan: BudgetPlan,
    needs: list[NeedReport],
    sourcing_results: list[SourcingResult],
    dataset: Dataset,
    *,
    tol: float = _TOL,
) -> list[str]:
    """Independently recompute risk flags and verify codes, severities, and summary."""
    errors: list[str] = []
    expected = review_risks(plan, needs, sourcing_results, dataset)

    exp_keys = [(f.code, f.severity, f.product_id) for f in expected.flags]
    act_keys = [(f.code, f.severity, f.product_id) for f in report.flags]

    if set(act_keys) != set(exp_keys):
        missing = sorted(set(exp_keys) - set(act_keys))
        extra = sorted(set(act_keys) - set(exp_keys))
        if missing:
            errors.append(f"Missing risk flags: {missing}")
        if extra:
            errors.append(f"Unexpected risk flags: {extra}")
    elif act_keys != exp_keys:
        errors.append("Risk flags are not sorted by (severity, product_id, code)")

    errors.extend(check_risk_summary(report.summary, expected.flags, plan, dataset))
    return errors
