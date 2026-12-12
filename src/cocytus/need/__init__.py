"""Agent 1 — Need Agent package exports."""

from cocytus.need.agent import NeedAgent
from cocytus.need.calculations import (
    assess_all_needs,
    assess_product_need,
    compute_deadline_and_stockout,
    compute_forecast_demand,
    compute_in_transit,
    compute_safety_stock,
    simulate_fefo,
)
from cocytus.need.schemas import NEED_FLAGS, NeedFlag, NeedOverrideInput, NeedReport
from cocytus.need.verify import check_explanation_numbers, verify_need_report

__all__ = [
    "NEED_FLAGS",
    "NeedAgent",
    "NeedFlag",
    "NeedOverrideInput",
    "NeedReport",
    "assess_all_needs",
    "assess_product_need",
    "check_explanation_numbers",
    "compute_deadline_and_stockout",
    "compute_forecast_demand",
    "compute_in_transit",
    "compute_safety_stock",
    "simulate_fefo",
    "verify_need_report",
]
