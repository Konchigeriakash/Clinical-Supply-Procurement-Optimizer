"""Regression specifications for the four known high-severity findings."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from types import SimpleNamespace

import pytest

from cocytus.budget import BudgetAgent, engine
from cocytus.db import (
    get_monthly_committed,
    get_monthly_policy,
    init_db,
    query_incoming_po_stock,
    query_orders,
)
from cocytus.llm import LLMResponse
from cocytus.need import NeedAgent
from cocytus.need.calculations import assess_product_need
from cocytus.need.schemas import NeedOverrideInput
from cocytus.services import (
    _load_dataset_with_runtime_records,
    approve_plan,
    build_and_save_plan,
    mark_delivery_received,
)
from cocytus.sourcing import SourcingAgent


def _paths(tmp_path):
    return {
        "plans_dir": tmp_path / "plans",
        "audit_log_path": tmp_path / "audit.jsonl",
        "db_path": tmp_path / "runtime.db",
    }


def test_concurrent_plans_cannot_overcommit(copied_data_dir, tmp_path):
    paths = _paths(tmp_path)
    init_db(paths["db_path"])
    first = build_and_save_plan(data_dir=copied_data_dir, **paths)
    second = build_and_save_plan(data_dir=copied_data_dir, **paths)
    cap = first.budget_plan.allocated_budget_inr
    assert first.budget_plan.total_spent_inr + second.budget_plan.total_spent_inr > cap
    def approve(plan):
        try:
            approve_plan(plan.plan_id, user="Reviewer", orders_dir=tmp_path / "orders", **paths)
        except ValueError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(approve, [first, second]))
    committed = get_monthly_committed(str(copied_data_dir), first.procurement_month, db_path=paths["db_path"])
    assert sum(results) == 1
    assert committed <= cap + 0.02


def test_received_delivery_enters_on_hand_stock(copied_data_dir, tmp_path):
    paths = _paths(tmp_path)
    init_db(paths["db_path"])
    plan = build_and_save_plan(data_dir=copied_data_dir, **paths)
    approve_plan(plan.plan_id, user="Reviewer", orders_dir=tmp_path / "orders", **paths)
    db_path = paths["db_path"]
    row = next(r for r in query_incoming_po_stock(dataset_dir=str(copied_data_dir), db_path=db_path) if int(r["qty"]) > 1)
    pid = str(row["product_id"])
    before, _ = _load_dataset_with_runtime_records(copied_data_dir, db_path=db_path)
    kwargs = dict(plan_id=plan.plan_id, product_id=pid, supplier_id=str(row["supplier_id"]),
        actual_arrival_date=before.config.planning_date, expiry_date=date(2028, 1, 1),
        user="Receiver", audit_log_path=paths["audit_log_path"], db_path=db_path)
    partial = mark_delivery_received(received_qty=1, **kwargs)
    assert partial["remaining_qty"] == int(row["qty"]) - 1
    with pytest.raises(ValueError, match="remaining"):
        mark_delivery_received(received_qty=int(row["qty"]), **kwargs)
    middle, _ = _load_dataset_with_runtime_records(copied_data_dir, db_path=db_path)
    assert sum(b.qty for b in middle.batches_for(pid)) == sum(b.qty for b in before.batches_for(pid)) + 1
    final = mark_delivery_received(received_qty=int(row["qty"]) - 1, **kwargs)
    assert final["remaining_qty"] == 0
    after, _ = _load_dataset_with_runtime_records(copied_data_dir, db_path=db_path)
    assert sum(b.qty for b in after.batches_for(pid)) == sum(b.qty for b in before.batches_for(pid)) + int(row["qty"])



def test_incomplete_solver_is_not_optimal(canonical_dataset, tmp_path, monkeypatch):
    audit = tmp_path / "audit.jsonl"
    needs = NeedAgent(canonical_dataset, audit_log_path=audit).run_all()
    sourcing = SourcingAgent(canonical_dataset, audit_log_path=audit).run_all(needs)
    original = engine.milp
    calls = 0

    def fail_first(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return SimpleNamespace(success=False, x=None, status=1, message="Time limit reached")
        return original(*args, **kwargs)

    monkeypatch.setattr(engine, "milp", fail_first)
    plan = BudgetAgent(canonical_dataset, audit_log_path=audit).run(needs, sourcing)
    assert "optimal" not in plan.optimization.solver_status_note.lower()
    assert plan.optimization.solver_status == "failed"
    assert len(plan.optimization.stage_results) == 1
    assert calls == 1


def test_llm_cannot_self_authorize_need_override(canonical_dataset, tmp_path):
    pid = canonical_dataset.product_ids()[0]
    baseline = assess_product_need(pid, canonical_dataset)
    forged = assess_product_need(
        pid, canonical_dataset,
        override=NeedOverrideInput(product_id=pid, net_need=baseline.net_need + 10, note="AI override"),
    )

    class FakeLLM:
        def complete(self, system, messages, tools):
            return LLMResponse(text=forged.model_dump_json())

    result = NeedAgent(canonical_dataset, llm_client=FakeLLM(), audit_log_path=tmp_path / "audit.jsonl").run_product(pid)
    assert result.net_need == baseline.net_need
    assert result.manual_override is False


def test_canonical_solver_golden_output(canonical_dataset, tmp_path):
    audit = tmp_path / "audit.jsonl"
    needs = NeedAgent(canonical_dataset, audit_log_path=audit).run_all()
    sourcing = SourcingAgent(canonical_dataset, audit_log_path=audit).run_all(needs)
    plan = BudgetAgent(canonical_dataset, audit_log_path=audit).run(needs, sourcing)
    assert plan.optimization.solver_status == "optimal"
    assert plan.optimization.stages_solved == 5
    assert plan.total_spent_inr == 179988.0
    assert plan.remaining_budget_inr == 12.0
    assert plan.optimization.critical_fulfilled_pct == 100.0
    assert round(plan.optimization.essential_fulfilled_pct, 1) == 54.1
    assert next(line for line in plan.line_items if line.product_id == "P06").funded_qty == 0


def test_scenario_budget_cannot_raise_stored_monthly_cap(copied_data_dir, tmp_path):
    paths = _paths(tmp_path)
    high = build_and_save_plan(data_dir=copied_data_dir, budget_inr=1000000, **paths)
    assert high.budget_plan.total_spent_inr > 180000
    assert get_monthly_policy(str(copied_data_dir), high.procurement_month, db_path=paths["db_path"]) == (180000.0, 0.0)
    with pytest.raises(ValueError, match="monthly budget policy"):
        approve_plan(high.plan_id, user="Reviewer", orders_dir=tmp_path / "orders", **paths)
    assert get_monthly_committed(str(copied_data_dir), high.procurement_month, db_path=paths["db_path"]) == 0


def test_artifact_failure_does_not_undo_approved_budget(copied_data_dir, tmp_path, monkeypatch):
    from cocytus import services

    paths = _paths(tmp_path)
    plan = build_and_save_plan(data_dir=copied_data_dir, **paths)

    def fail_render(batch):
        raise OSError("fixture disk unavailable")

    monkeypatch.setattr(services, "render_order_artifacts", fail_render)
    with pytest.warns(RuntimeWarning, match="artifacts can be regenerated"):
        approved = approve_plan(plan.plan_id, user="Reviewer", orders_dir=tmp_path / "orders", **paths)
    assert approved.status == "approved"
    assert query_orders(plan.plan_id, db_path=paths["db_path"])
    assert get_monthly_committed(str(copied_data_dir), plan.procurement_month, db_path=paths["db_path"]) == plan.budget_plan.total_spent_inr
