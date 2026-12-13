"""Tests for Agent 2 (Sourcing Agent): eligibility filtering, pack rounding, split & late options."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from cocytus.models import Batch, Dataset, Product, Quote, Supplier, Usage
from cocytus.need import NeedAgent
from cocytus.sourcing import SourcingAgent, verify_sourcing_result
from cocytus.sourcing.engine import ceil_to_pack, evaluate_quote, floor_to_pack


def test_pack_rounding_helpers() -> None:
    assert ceil_to_pack(0, 10) == 0
    assert ceil_to_pack(21, 10) == 30
    assert ceil_to_pack(20, 10) == 20
    assert floor_to_pack(29, 10) == 20
    assert floor_to_pack(5, 10) == 0


def test_evaluate_quote_eligibility_codes(config_factory, dataset_factory) -> None:
    cfg = config_factory(planning_date=date(2026, 12, 1), min_reliability_critical=90.0)
    prod = Product(product_id="P1", name="Item A", priority="critical", unit="vial")
    ds = dataset_factory(
        config=cfg,
        products=[prod],
        suppliers=[
            Supplier(supplier_id="S_OK", name="Good", eligible=True, reliability_pct=95.0),
            Supplier(supplier_id="S_INELIG", name="Bad", eligible=False, reliability_pct=99.0),
            Supplier(supplier_id="S_LOWREL", name="Shaky", eligible=True, reliability_pct=80.0),
        ],
        usage=[Usage(product_id="P1", month="2026-11", units=300)],
    )
    need = NeedAgent(ds).run_product("P1")
    need = need.model_copy(update={"net_need": 100, "delivery_deadline_days": 5})

    s_ok = ds.supplier_by_id("S_OK")
    s_inelig = ds.supplier_by_id("S_INELIG")
    s_lowrel = ds.supplier_by_id("S_LOWREL")

    base_q = dict(
        product_id="P1",
        supplier_id="S_OK",
        unit_price_inr=10.0,
        min_order_qty=10,
        pack_size=10,
        lead_days=3,
        delay_days=0,
        valid_until=date(2026, 12, 31),
        in_stock=True,
        max_available_qty=500,
    )

    assert evaluate_quote(Quote(**base_q), s_ok, need, ds).eligibility_code == "ELIGIBLE_ON_TIME"
    assert evaluate_quote(Quote(**{**base_q, "lead_days": 6}), s_ok, need, ds).eligibility_code == "LATE_ALTERNATIVE"
    assert evaluate_quote(Quote(**{**base_q, "supplier_id": "S_INELIG"}), s_inelig, need, ds).eligibility_code == "SUPPLIER_INELIGIBLE"
    assert evaluate_quote(Quote(**{**base_q, "supplier_id": "S_LOWREL"}), s_lowrel, need, ds).eligibility_code == "LOW_RELIABILITY"
    assert evaluate_quote(Quote(**{**base_q, "valid_until": date(2026, 11, 30)}), s_ok, need, ds).eligibility_code == "EXPIRED_QUOTE"
    assert evaluate_quote(Quote(**{**base_q, "in_stock": False}), s_ok, need, ds).eligibility_code == "OUT_OF_STOCK"
    assert evaluate_quote(Quote(**{**base_q, "min_order_qty": 50, "max_available_qty": 30}), s_ok, need, ds).eligibility_code == "INSUFFICIENT_STOCK"


def test_sourcing_agent_canonical_p06_is_late_only(canonical_dataset: Dataset, tmp_path: Path) -> None:
    audit = tmp_path / "audit.jsonl"
    needs = NeedAgent(canonical_dataset, audit_log_path=audit).run_all()
    sourcing = SourcingAgent(canonical_dataset, audit_log_path=audit).run_all(needs)
    p06 = next(s for s in sourcing if s.product_id == "P06")
    assert p06.status == "LATE_ONLY"
    assert p06.eligible_on_time_count == 0
    assert len(p06.on_time_options) == 0
    assert len(p06.late_options) > 0


def test_sourcing_split_options_when_cheapest_capped(
    tmp_path: Path,
    config_factory,
    dataset_factory,
) -> None:
    ds = dataset_factory(
        config=config_factory(planning_date=date(2026, 12, 1)),
        products=[Product(product_id="P1", name="Item A", priority="essential", unit="box")],
        suppliers=[
            Supplier(supplier_id="S1", name="CheapCap", eligible=True, reliability_pct=92.0),
            Supplier(supplier_id="S2", name="Backup", eligible=True, reliability_pct=90.0),
        ],
        batches=[Batch(product_id="P1", batch_id="B1", qty=50, expiry_date=date(2027, 6, 1))],
        usage=[Usage(product_id="P1", month="2026-11", units=150)],
        quotes=[
            Quote(
                product_id="P1",
                supplier_id="S1",
                unit_price_inr=10.0,
                min_order_qty=10,
                pack_size=10,
                lead_days=2,
                max_available_qty=60,
            ),
            Quote(
                product_id="P1",
                supplier_id="S2",
                unit_price_inr=20.0,
                min_order_qty=10,
                pack_size=10,
                lead_days=3,
                max_available_qty=200,
            ),
        ],
    )
    audit = tmp_path / "audit.jsonl"
    need = NeedAgent(ds, audit_log_path=audit).run_product("P1")
    res = SourcingAgent(ds, audit_log_path=audit).run_product(need)
    assert res.status == "ON_TIME_OPTIONS_FOUND"
    split_opts = [opt for opt in res.on_time_options if opt.is_split]
    assert len(split_opts) == 1
    assert [a.supplier_id for a in split_opts[0].allocations] == ["S1", "S2"]
    assert verify_sourcing_result(res, need, ds) == []


def test_sourcing_verification_passes(canonical_dataset: Dataset, tmp_path: Path) -> None:
    audit = tmp_path / "audit.jsonl"
    needs = NeedAgent(canonical_dataset, audit_log_path=audit).run_all()
    sourcing = SourcingAgent(canonical_dataset, audit_log_path=audit).run_all(needs)
    need_map = {n.product_id: n for n in needs}
    for res in sourcing:
        assert verify_sourcing_result(res, need_map[res.product_id], canonical_dataset) == []
