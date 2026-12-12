"""Pydantic v2 flag-only schemas for Agent 4 (Risk Agent)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

RiskSeverity = Literal["HIGH", "MEDIUM", "LOW"]

RiskCode = Literal[
    "CRITICAL_UNMET",
    "UNMET_NON_CRITICAL",
    "DELIVERY_RISK",
    "MISSING_QUOTATIONS",
    "APPROVED_LATE_DELIVERY",
    "SINGLE_SUPPLIER_DEPENDENCY",
    "EXPIRY_WASTE",
    "QUOTE_JUMP",
    "LOW_BUFFER",
    "MANUAL_OVERRIDE",
]

RISK_CODES: tuple[RiskCode, ...] = (
    "CRITICAL_UNMET",
    "UNMET_NON_CRITICAL",
    "DELIVERY_RISK",
    "MISSING_QUOTATIONS",
    "APPROVED_LATE_DELIVERY",
    "SINGLE_SUPPLIER_DEPENDENCY",
    "EXPIRY_WASTE",
    "QUOTE_JUMP",
    "LOW_BUFFER",
    "MANUAL_OVERRIDE",
)


class RiskFlag(BaseModel):
    """Single deterministic risk finding with evidence and recommended human action."""

    model_config = ConfigDict(extra="forbid")

    code: RiskCode
    severity: RiskSeverity
    product_id: str
    product_name: str = ""
    title: str = ""
    message: str = ""
    recommended_action: str = ""
    evidence: dict[str, float | int | str | list[str]] = Field(default_factory=dict)


class RiskReport(BaseModel):
    """Read-only risk assessment output of Agent 4."""

    model_config = ConfigDict(extra="forbid")

    flags: list[RiskFlag] = Field(default_factory=list)
    summary: str
    fallback_used: bool = False
    calculation_trace: list[str] = Field(default_factory=list)
