"""Tests for Agent 1 (Need Agent): SMA forecast, FEFO stock, safety stock, and overrides."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from cocytus.llm import LLMResponse
from cocytus.models import Batch, Dataset, Product, Usage
from cocytus.need import NeedAgent, NeedOverrideInput, verify_need_report
from cocytus.need.calculations import (
    compute_forecast_demand,
    compute_safety_stock,
    simulate_fefo,
)


class _HallucinatingLLM:
    is_mock = False

    def complete(self, system, messages, tools) -> LLMResponse:
        return LLMResponse(text='{"explanation": "Order 999999 units immediately."}')


def test_compute_forecast_demand_sma_window_and_empty(config_factory, dataset_factory) -> None:
    ds = dataset_factory(
        config=config_factory(forecast_window_months=2),
        products=[
            Product(product_id="P1", name="Item A", priority="critical", unit="box"),
            Product(product_id="P2", name="Item B", priority="routine", unit="box"),
        ],
        usage=[
            Usage(product_id="P1", month="2026-09", units=60),
            Usage(product_id="P1", month="2026-10", units=90),
            Usage(product_id="P1", month="2026-11", units=150),
        ],
    )
    monthly, daily, _ = compute_forecast_demand("P1", ds, days_in_month=30.0)
    assert monthly == 120.0
    assert daily == 4.0

    monthly_empty, daily_empty, _ = compute_forecast_demand("P2", ds, days_in_month=30.0)
    assert monthly_empty == 0.0
    assert daily_empty == 0.0


def test_compute_safety_stock_policies(config_factory) -> None:
    prod = Product(
        product_id="P1",
        name="Item A",
        priority="critical",
        unit="vial",
        safety_stock_qty=50,
        safety_stock_days=5,
    )
    assert compute_safety_stock(prod, config_factory(safety_stock_policy="fixed_qty"), 4.0)[0] == 50
    assert compute_safety_stock(prod, config_factory(safety_stock_policy="days_of_cover"), 4.0)[0] == 20
    assert compute_safety_stock(prod, config_factory(safety_stock_policy="max"), 15.0)[0] == 75


def test_simulate_fefo_excludes_expired_and_caps_waste(config_factory, dataset_factory) -> None:
    ds = dataset_factory(
        config=config_factory(planning_date=date(2026, 12, 1), expiry_warning_days=14),
        products=[Product(product_id="P1", name="Item A", priority="critical", unit="vial")],
        batches=[
            Batch(product_id="P1", batch_id="B_EXP", qty=20, expiry_date=date(2026, 11, 30)),
            Batch(product_id="P1", batch_id="B_SOON", qty=50, expiry_date=date(2026, 12, 6)),
        ],
    )
    usable, expired, waste, stockout_dt, expiring_soon, _ = simulate_fefo(
        "P1", ds, daily_demand=5.0, horizon_days=30
    )
    # 5 days left * 5/day = 25 usable from B_SOON; 25 wasted from B_SOON + 20 expired
    assert expired == 20.0
    assert usable == 25.0
    assert waste == 45.0
    assert expiring_soon is True
    assert stockout_dt == date(2026, 12, 6)


def test_need_agent_canonical_dataset_verifies(canonical_dataset: Dataset, tmp_path: Path) -> None:
    agent = NeedAgent(canonical_dataset, audit_log_path=tmp_path / "audit.jsonl")
    reports = agent.run_all()
    assert len(reports) == 20
    for report in reports:
        assert verify_need_report(report, canonical_dataset) == []


def test_need_override_changes_need_deadline_and_tier(canonical_dataset: Dataset, tmp_path: Path) -> None:
    agent = NeedAgent(canonical_dataset, audit_log_path=tmp_path / "audit.jsonl")
    override = NeedOverrideInput(
        product_id="P06",
        net_need=123,
        delivery_deadline_days=12,
        tier="critical",
        note="Outbreak override",
    )
    report = agent.run_product("P06", override=override)
    assert report.manual_override is True
    assert report.net_need == 123
    assert report.delivery_deadline_days == 12
    assert report.tier == "critical"
    assert "manual_override" in report.flags
    assert verify_need_report(report, canonical_dataset, override=override) == []


def test_need_agent_llm_hallucinated_number_falls_back(tmp_path: Path, dataset_factory) -> None:
    ds = dataset_factory(
        products=[Product(product_id="P1", name="Item A", priority="critical", unit="vial")],
        usage=[Usage(product_id="P1", month="2026-11", units=300)],
    )
    agent = NeedAgent(ds, llm_client=_HallucinatingLLM(), audit_log_path=tmp_path / "audit.jsonl")
    report = agent.run_product("P1")
    assert report.fallback_used is True
    assert "999999" not in report.explanation
    assert verify_need_report(report, ds) == []
