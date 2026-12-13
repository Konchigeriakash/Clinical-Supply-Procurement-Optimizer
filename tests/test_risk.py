"""Tests for Agent 4 (read-only 10-rule RiskReviewerAgent and verifier)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from cocytus.budget import BudgetAgent
from cocytus.models import Batch, Dataset, Product, Quote, QuoteHistory, Supplier, Usage
from cocytus.need import NeedAgent, NeedOverrideInput
from cocytus.risk import RiskReviewerAgent, verify_risk_report
from cocytus.sourcing import SourcingAgent


def test_risk_canonical_dataset_zero_high_at_default_budget(
    canonical_dataset: Dataset,
    tmp_path: Path,
) -> None:
    audit = tmp_path / "audit.jsonl"
    needs = NeedAgent(canonical_dataset, audit_log_path=audit).run_all()
    sourcing = SourcingAgent(canonical_dataset, audit_log_path=audit).run_all(needs)
    budget_plan = BudgetAgent(canonical_dataset, audit_log_path=audit).run(needs, sourcing)
    report = RiskReviewerAgent(canonical_dataset, audit_log_path=audit).run(
        budget_plan, needs, sourcing
    )

    assert verify_risk_report(report, budget_plan, needs, sourcing, canonical_dataset) == []
    assert [f for f in report.flags if f.severity == "HIGH"] == []


def test_risk_critical_unmet_is_high(canonical_dataset: Dataset, tmp_path: Path) -> None:
    audit = tmp_path / "audit.jsonl"
    needs = NeedAgent(canonical_dataset, audit_log_path=audit).run_all()
    sourcing = SourcingAgent(canonical_dataset, audit_log_path=audit).run_all(needs)
    budget_plan = BudgetAgent(canonical_dataset, audit_log_path=audit).run(
        needs, sourcing, budget_inr=1_000.0
    )
    report = RiskReviewerAgent(canonical_dataset, audit_log_path=audit).run(
        budget_plan, needs, sourcing
    )

    assert any(f.code == "CRITICAL_UNMET" and f.severity == "HIGH" for f in report.flags)
    assert verify_risk_report(report, budget_plan, needs, sourcing, canonical_dataset) == []


def test_risk_delivery_and_missing_quotations(
    tmp_path: Path,
    config_factory,
    dataset_factory,
) -> None:
    ds = dataset_factory(
        config=config_factory(planning_date=date(2026, 12, 1), monthly_budget_inr=50_000.0),
        products=[
            Product(product_id="P_LATE", name="Late Crit", priority="critical", unit="vial"),
            Product(product_id="P_NONE", name="No Quote", priority="essential", unit="box"),
        ],
        suppliers=[Supplier(supplier_id="S1", name="SlowCo", eligible=True, reliability_pct=96.0)],
        usage=[
            Usage(product_id="P_LATE", month="2026-11", units=60),
            Usage(product_id="P_NONE", month="2026-11", units=30),
        ],
        quotes=[
            Quote(
                product_id="P_LATE",
                supplier_id="S1",
                unit_price_inr=10.0,
                min_order_qty=1,
                pack_size=1,
                lead_days=10,  # net_need=60, usable=0 -> deadline 0d -> LATE_ONLY
                max_available_qty=100,
            )
        ],
    )
    audit = tmp_path / "audit.jsonl"
    needs = NeedAgent(ds, audit_log_path=audit).run_all()
    sourcing = SourcingAgent(ds, audit_log_path=audit).run_all(needs)
    budget_plan = BudgetAgent(ds, audit_log_path=audit).run(needs, sourcing)
    report = RiskReviewerAgent(ds, audit_log_path=audit).run(budget_plan, needs, sourcing)

    codes = {(f.product_id, f.code, f.severity) for f in report.flags}
    assert ("P_LATE", "DELIVERY_RISK", "HIGH") in codes
    assert ("P_NONE", "MISSING_QUOTATIONS", "MEDIUM") in codes
    assert verify_risk_report(report, budget_plan, needs, sourcing, ds) == []


def test_risk_approved_late_and_single_supplier(
    tmp_path: Path,
    config_factory,
    dataset_factory,
) -> None:
    ds = dataset_factory(
        config=config_factory(planning_date=date(2026, 12, 1), monthly_budget_inr=50_000.0),
        products=[
            Product(product_id="P_LATE", name="Late Item", priority="essential", unit="box"),
            Product(product_id="P_SINGLE", name="Single Sup", priority="essential", unit="box"),
        ],
        suppliers=[Supplier(supplier_id="S1", name="SoleCo", eligible=True, reliability_pct=95.0)],
        usage=[
            Usage(product_id="P_LATE", month="2026-11", units=30),
            Usage(product_id="P_SINGLE", month="2026-11", units=30),
        ],
        quotes=[
            Quote(
                product_id="P_LATE",
                supplier_id="S1",
                unit_price_inr=10.0,
                min_order_qty=1,
                pack_size=1,
                lead_days=10,
                max_available_qty=100,
            ),
            Quote(
                product_id="P_SINGLE",
                supplier_id="S1",
                unit_price_inr=10.0,
                min_order_qty=1,
                pack_size=1,
                lead_days=0,
                max_available_qty=100,
            ),
        ],
    )
    audit = tmp_path / "audit.jsonl"
    needs = NeedAgent(ds, audit_log_path=audit).run_all(
        overrides={"P_SINGLE": NeedOverrideInput(product_id="P_SINGLE", delivery_deadline_days=5)}
    )
    sourcing = SourcingAgent(ds, audit_log_path=audit).run_all(needs)
    budget_plan = BudgetAgent(ds, audit_log_path=audit).run(
        needs, sourcing, approved_late_suppliers={"P_LATE": {"S1"}}
    )
    report = RiskReviewerAgent(ds, audit_log_path=audit).run(budget_plan, needs, sourcing)

    codes = {(f.product_id, f.code) for f in report.flags}
    assert ("P_LATE", "APPROVED_LATE_DELIVERY") in codes
    assert ("P_SINGLE", "SINGLE_SUPPLIER_DEPENDENCY") in codes
    assert verify_risk_report(report, budget_plan, needs, sourcing, ds) == []


def test_risk_quote_jump_expiry_and_manual_override(
    tmp_path: Path,
    config_factory,
    dataset_factory,
) -> None:
    ds = dataset_factory(
        config=config_factory(
            planning_date=date(2026, 12, 1),
            monthly_budget_inr=50_000.0,
            quote_jump_threshold_pct=15.0,
            low_buffer_days=2,
        ),
        products=[Product(product_id="P1", name="Test Drug", priority="essential", unit="vial")],
        suppliers=[Supplier(supplier_id="S1", name="MedCo", eligible=True, reliability_pct=95.0)],
        batches=[Batch(product_id="P1", batch_id="B1", qty=10, expiry_date=date(2026, 11, 20))],
        usage=[Usage(product_id="P1", month="2026-11", units=30)],
        quotes=[
            Quote(
                product_id="P1",
                supplier_id="S1",
                unit_price_inr=150.0,
                min_order_qty=1,
                pack_size=1,
                lead_days=4,
                max_available_qty=100,
            )
        ],
        quote_history=[
            QuoteHistory(
                product_id="P1",
                supplier_id="S1",
                previous_unit_price_inr=100.0,
                previous_date=date(2026, 10, 1),
            )
        ],
    )
    audit = tmp_path / "audit.jsonl"
    needs = NeedAgent(ds, audit_log_path=audit).run_all(
        overrides={"P1": NeedOverrideInput(product_id="P1", delivery_deadline_days=5, note="Manual test")}
    )
    sourcing = SourcingAgent(ds, audit_log_path=audit).run_all(needs)
    budget_plan = BudgetAgent(ds, audit_log_path=audit).run(needs, sourcing)
    report = RiskReviewerAgent(ds, audit_log_path=audit).run(budget_plan, needs, sourcing)

    codes = {f.code for f in report.flags}
    assert "QUOTE_JUMP" in codes
    assert "EXPIRY_WASTE" in codes
    assert "LOW_BUFFER" in codes
    assert "MANUAL_OVERRIDE" in codes
    assert verify_risk_report(report, budget_plan, needs, sourcing, ds) == []
