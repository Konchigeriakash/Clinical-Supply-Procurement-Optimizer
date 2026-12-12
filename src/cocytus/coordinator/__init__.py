"""Coordinator package: thin 4-agent orchestration, plan assembly, persistence, and verification."""

from cocytus.coordinator.agent import Coordinator
from cocytus.coordinator.build import (
    assemble_supply_plan,
    build_executive_summary,
    build_lines_and_cards,
)
from cocytus.coordinator.plan import (
    EditHistoryEntry,
    PlanStatus,
    ProductCard,
    SupplyPlan,
    SupplyPlanLine,
)
from cocytus.coordinator.store import (
    DEFAULT_PLANS_DIR,
    list_plans,
    load_plan,
    save_plan,
)
from cocytus.coordinator.verify import check_executive_summary_numbers, verify_plan

__all__ = [
    "Coordinator",
    "DEFAULT_PLANS_DIR",
    "EditHistoryEntry",
    "PlanStatus",
    "ProductCard",
    "SupplyPlan",
    "SupplyPlanLine",
    "assemble_supply_plan",
    "build_executive_summary",
    "build_lines_and_cards",
    "check_executive_summary_numbers",
    "list_plans",
    "load_plan",
    "save_plan",
    "verify_plan",
]
