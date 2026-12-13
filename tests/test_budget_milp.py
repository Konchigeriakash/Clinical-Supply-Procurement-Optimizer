"""Tests for Agent 3 (5-stage lexicographic MILP Budget Optimization Agent)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from cocytus.budget import BudgetAgent, verify_budget_plan
from cocytus.models import Batch, Dataset, Product, Quote, Supplier, Usage
from cocytus.need import NeedAgent
from cocytus.sourcing import SourcingAgent


def test_budget_milp_canonical_default_budget(canonical_dataset: Dataset, tmp_path: Path) -> None:
    audit = tmp_path / "audit.jsonl"
    needs = NeedAgent(canonical_dataset, audit_log_path=audit).run_all()
    sourcing = SourcingAgent(canonical_dataset, audit_log_path=audit).run_all(needs)
    plan = BudgetAgent(canonical_dataset, audit_log_path=audit).run(needs, sourcing)

    assert plan.monthly_budget_inr == 180000.0
    assert plan.total_spent_inr <= 180000.0 + 0.02
    assert plan.optimization.critical_fulfilled_pct == 100.0
    assert verify_budget_plan(plan, needs, sourcing, canonical_dataset) == []

    p06_line = next(ln for ln in plan.line_items if ln.product_id == "P06")
    assert p06_line.funded_qty == 0
    assert p06_line.status == "UNMET"


def test_budget_milp_lexicographic_tier_priority(
    tmp_path: Path,
    config_factory,
    dataset_factory,
) -> None:
    ds = dataset_factory(
        config=config_factory(planning_date=date(2026, 12, 1), monthly_budget_inr=1000.0),
        products=[
            Product(product_id="P_CRIT", name="Critical Med", priority="critical", unit="vial"),
            Product(product_id="P_ROUT", name="Routine Med", priority="routine", unit="box"),
        ],
        suppliers=[Supplier(supplier_id="S1", name="Main", eligible=True, reliability_pct=96.0)],
        batches=[
            Batch(product_id="P_CRIT", batch_id="B1", qty=30, expiry_date=date(2027, 6, 1)),
            Batch(product_id="P_ROUT", batch_id="B2", qty=30, expiry_date=date(2027, 6, 1)),
        ],
        usage=[
            Usage(product_id="P_CRIT", month="2026-11", units=60),
            Usage(product_id="P_ROUT", month="2026-11", units=60),
        ],
        quotes=[
            Quote(
                product_id="P_CRIT",
                supplier_id="S1",
                unit_price_inr=30.0,
                min_order_qty=1,
                pack_size=1,
                lead_days=2,
                max_available_qty=100,
            ),
            Quote(
                product_id="P_ROUT",
                supplier_id="S1",
                unit_price_inr=5.0,
                min_order_qty=1,
                pack_size=1,
                lead_days=2,
                max_available_qty=100,
            ),
        ],
    )
    audit = tmp_path / "audit.jsonl"
    needs = NeedAgent(ds, audit_log_path=audit).run_all()
    sourcing = SourcingAgent(ds, audit_log_path=audit).run_all(needs)
    plan = BudgetAgent(ds, audit_log_path=audit).run(needs, sourcing)

    assert plan.optimization.critical_fulfilled_pct == 100.0
    crit = next(ln for ln in plan.line_items if ln.product_id == "P_CRIT")
    rout = next(ln for ln in plan.line_items if ln.product_id == "P_ROUT")
    assert crit.funded_qty == 30
    assert rout.funded_qty == 20  # remaining Rs 100 buys 20 units at Rs 5
    assert verify_budget_plan(plan, needs, sourcing, ds) == []


def test_budget_milp_uncapped_isolates_late_until_approved(
    canonical_dataset: Dataset,
    tmp_path: Path,
) -> None:
    audit = tmp_path / "audit.jsonl"
    needs = NeedAgent(canonical_dataset, audit_log_path=audit).run_all()
    sourcing = SourcingAgent(canonical_dataset, audit_log_path=audit).run_all(needs)

    uncapped = BudgetAgent(canonical_dataset, audit_log_path=audit).run(
        needs, sourcing, budget_inr=1_000_000.0
    )
    p06_before = next(ln for ln in uncapped.line_items if ln.product_id == "P06")
    assert p06_before.funded_qty == 0

    p06_src = next(s for s in sourcing if s.product_id == "P06")
    late_sup = p06_src.late_options[0].allocations[0].supplier_id
    approved = {"P06": {late_sup}}
    with_late = BudgetAgent(canonical_dataset, audit_log_path=audit).run(
        needs, sourcing, budget_inr=1_000_000.0, approved_late_suppliers=approved
    )
    p06_after = next(ln for ln in with_late.line_items if ln.product_id == "P06")
    assert p06_after.funded_qty > 0
    assert p06_after.has_late_approved is True
    assert verify_budget_plan(
        with_late, needs, sourcing, canonical_dataset, budget_inr=1_000_000.0, approved_late_suppliers=approved
    ) == []


def test_budget_milp_zero_budget(canonical_dataset: Dataset, tmp_path: Path) -> None:
    audit = tmp_path / "audit.jsonl"
    needs = NeedAgent(canonical_dataset, audit_log_path=audit).run_all()
    sourcing = SourcingAgent(canonical_dataset, audit_log_path=audit).run_all(needs)
    plan = BudgetAgent(canonical_dataset, audit_log_path=audit).run(needs, sourcing, budget_inr=0.0)

    assert plan.total_spent_inr == 0.0
    assert plan.remaining_budget_inr == 0.0
    assert all(ln.funded_qty == 0 for ln in plan.line_items)
    assert verify_budget_plan(plan, needs, sourcing, canonical_dataset, budget_inr=0.0) == []


def test_budget_milp_pack_moq_and_anti_overbuy_invariants(
    tmp_path: Path,
    config_factory,
    dataset_factory,
) -> None:
    ds = dataset_factory(
        config=config_factory(planning_date=date(2026, 12, 1), monthly_budget_inr=10_000.0),
        products=[Product(product_id="P1", name="Packed Item", priority="critical", unit="box")],
        suppliers=[Supplier(supplier_id="S1", name="PackCo", eligible=True, reliability_pct=95.0)],
        batches=[Batch(product_id="P1", batch_id="B1", qty=35, expiry_date=date(2027, 6, 1))],
        usage=[Usage(product_id="P1", month="2026-11", units=60)],
        quotes=[
            Quote(
                product_id="P1",
                supplier_id="S1",
                unit_price_inr=10.0,
                min_order_qty=12,
                pack_size=10,
                lead_days=3,
                additional_cost_inr=50.0,
                max_available_qty=100,
            )
        ],
    )
    audit = tmp_path / "audit.jsonl"
    needs = NeedAgent(ds, audit_log_path=audit).run_all()
    sourcing = SourcingAgent(ds, audit_log_path=audit).run_all(needs)
    plan = BudgetAgent(ds, audit_log_path=audit).run(needs, sourcing)

    ln = plan.line_items[0]
    assert ln.net_need == 25
    # Pack size 10, demand 25 -> fulfills 25 via 30 ordered units (3 packs), overbuy = 5
    assert ln.funded_qty == 25
    assert ln.allocations[0].qty == 30
    assert ln.overbuy_qty == 5
    assert ln.cost_inr == 350.0
    assert verify_budget_plan(plan, needs, sourcing, ds) == []


def test_budget_already_committed_reduces_available_budget(
    canonical_dataset: Dataset,
    tmp_path: Path,
) -> None:
    audit = tmp_path / "audit.jsonl"
    needs = NeedAgent(canonical_dataset, audit_log_path=audit).run_all()
    sourcing = SourcingAgent(canonical_dataset, audit_log_path=audit).run_all(needs)
    plan = BudgetAgent(canonical_dataset, audit_log_path=audit).run(
        needs, sourcing, budget_inr=180_000.0, already_committed_inr=80_000.0
    )
    assert plan.allocated_budget_inr == 180_000.0
    assert plan.already_committed_inr == 80_000.0
    assert plan.monthly_budget_inr == 100_000.0
    assert plan.total_spent_inr <= 100_000.0 + 0.02
    assert verify_budget_plan(
        plan, needs, sourcing, canonical_dataset, budget_inr=180_000.0, already_committed_inr=80_000.0
    ) == []
