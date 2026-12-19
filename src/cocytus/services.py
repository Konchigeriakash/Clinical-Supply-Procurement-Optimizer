"""Service layer: need assessment, MILP plan creation, edits/recalculation, atomic approval."""

from __future__ import annotations

import shutil
import threading
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Literal, Sequence
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from cocytus.audit import DEFAULT_AUDIT_LOG_PATH, write_service_audit_entry
from cocytus.budget import BudgetAgent
from cocytus.coordinator.agent import Coordinator
from cocytus.coordinator.build import assemble_supply_plan
from cocytus.coordinator.plan import EditHistoryEntry, PlanStatus, SupplyPlan
from cocytus.coordinator.store import DEFAULT_PLANS_DIR, load_plan, save_plan
from cocytus.coordinator.verify import verify_plan
from cocytus.db import (
    claim_plan_for_approval,
    delete_orders_for_plan,
    get_monthly_committed,
    mark_incoming_delivery_received,
    query_incoming_po_stock,
    query_received_deliveries,
    record_plan_commitment,
    resolve_db_path,
    rollback_plan_commitment,
    supersede_and_save_plan,
)
from cocytus.llm import LLMClient
from cocytus.loader import DEFAULT_DATA_DIR, compute_dataset_hash, load_dataset
from cocytus.models import Batch, Dataset, InTransit, Priority
from cocytus.need import NeedAgent, NeedOverrideInput, NeedReport
from cocytus.orders import DEFAULT_ORDERS_DIR, generate_orders
from cocytus.risk import RiskReviewerAgent
from cocytus.sourcing import SourcingAgent

_APPROVAL_LOCKS: dict[str, threading.Lock] = {}
_APPROVAL_LOCKS_GUARD = threading.Lock()


def _approval_lock_for(plan_id: str) -> threading.Lock:
    with _APPROVAL_LOCKS_GUARD:
        lock = _APPROVAL_LOCKS.get(plan_id)
        if lock is None:
            lock = threading.Lock()
            _APPROVAL_LOCKS[plan_id] = lock
        return lock


_ALLOWED_TRANSITIONS: dict[PlanStatus, set[PlanStatus]] = {
    "pending_approval": {"approved", "rejected", "edited", "superseded"},
    "edited": {"approved", "rejected", "edited", "superseded"},
    "approved": set(),
    "rejected": set(),
    "superseded": set(),
}


class InvalidStatusTransitionError(ValueError):
    """Raised when an approval, rejection, or edit violates the plan status state machine."""


class StaleDataError(ValueError):
    """Raised when approving or editing a plan whose dataset hash no longer matches CSV files."""


class NeedOverrideEdit(BaseModel):
    """Modify a product's required quantity, delivery deadline, or clinical priority."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["need_override"] = "need_override"
    product_id: str
    net_need: int | None = Field(default=None, ge=0)
    delivery_deadline_days: int | None = Field(default=None, ge=0)
    tier: Priority | None = None
    note: str = ""


class ApproveLateDeliveryEdit(BaseModel):
    """Explicitly approve or revoke a late delivery supplier alternative for a product."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["approve_late_delivery"] = "approve_late_delivery"
    product_id: str
    supplier_id: str
    approve: bool = True
    reason: str = ""


class BudgetChangeEdit(BaseModel):
    """Update allocated monthly budget and re-optimize the procurement plan."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["budget_change"] = "budget_change"
    budget_inr: float = Field(ge=0)


PlanEdit = Annotated[
    NeedOverrideEdit | ApproveLateDeliveryEdit | BudgetChangeEdit,
    Field(discriminator="kind"),
]
_EDIT_ADAPTER = TypeAdapter(PlanEdit)


def _check_transition(current: PlanStatus, target: PlanStatus) -> None:
    if target not in _ALLOWED_TRANSITIONS[current]:
        raise InvalidStatusTransitionError(
            f"Illegal status transition from '{current}' to '{target}'"
        )


def _resolve_effective_db(plans_dir: str | Path, db_path: str | Path | None) -> Path:
    if db_path is not None:
        return resolve_db_path(db_path)
    if Path(plans_dir) == DEFAULT_PLANS_DIR:
        return resolve_db_path(None)
    return Path(plans_dir) / "cocytus.db"


def _load_dataset_with_runtime_records(
    data_dir: str | Path,
    *,
    procurement_month: str | None = None,
    budget_inr: float | None = None,
    db_path: str | Path | None = None,
) -> tuple[Dataset, float]:
    """Load CSV dataset, apply month/budget settings, and merge incoming approved PO stock."""
    ds = load_dataset(data_dir)
    updates: dict[str, Any] = {}
    if procurement_month is not None and procurement_month.strip():
        updates["procurement_month"] = procurement_month.strip()
    if budget_inr is not None:
        updates["monthly_budget_inr"] = float(budget_inr)
    if updates:
        ds = ds.model_copy(update={"config": ds.config.model_copy(update=updates)})

    active_month = ds.config.procurement_month
    db_committed = get_monthly_committed(str(data_dir), active_month, db_path=db_path)
    mb = ds.budget_for_month(active_month)
    csv_committed = mb.committed_budget_inr if mb else 0.0
    total_committed = round(csv_committed + db_committed, 2)

    incoming = query_incoming_po_stock(dataset_dir=str(data_dir), db_path=db_path)
    receipts = query_received_deliveries(dataset_dir=str(data_dir), db_path=db_path)
    runtime_keys = {(str(row["po_number"]), str(row["product_id"]), str(row["supplier_id"])) for row in incoming + receipts}
    transit = [t for t in ds.in_transit if (t.po_number, t.product_id, t.supplier_id) not in runtime_keys]
    batches = list(ds.batches)
    product_ids = {p.product_id for p in ds.products}
    supplier_ids = {s.supplier_id for s in ds.suppliers}

    for row in incoming:
        if row["product_id"] not in product_ids or row["supplier_id"] not in supplier_ids:
            continue
        arrival = date.fromisoformat(str(row["arrival_date"]))
        if arrival >= ds.config.planning_date:
            transit.append(InTransit(product_id=str(row["product_id"]), supplier_id=str(row["supplier_id"]),
                qty=int(row["qty"]), arrival_date=arrival, po_number=str(row["po_number"])))
    for row in receipts:
        if not row.get("expiry_date") or row["product_id"] not in product_ids:
            continue
        arrival = date.fromisoformat(str(row["actual_arrival_date"]))
        expiry = date.fromisoformat(str(row["expiry_date"]))
        if arrival <= ds.config.planning_date:
            batches.append(Batch(product_id=str(row["product_id"]), batch_id=f"receipt-{row['receipt_id']}",
                qty=int(row["received_qty"]), expiry_date=expiry))
        elif row["supplier_id"] in supplier_ids:
            transit.append(InTransit(product_id=str(row["product_id"]), supplier_id=str(row["supplier_id"]),
                qty=int(row["received_qty"]), arrival_date=arrival, po_number=str(row["po_number"])))
    ds = ds.model_copy(update={"batches": batches, "in_transit": transit})

    return ds, total_committed


def _ensure_fresh_dataset_hash(
    plan: SupplyPlan,
    *,
    user: str,
    action: str,
    audit_log_path: str | Path,
    db_path: str | Path | None = None,
) -> None:
    current_hash = compute_dataset_hash(plan.dataset_dir)
    if not plan.dataset_hash or current_hash != plan.dataset_hash:
        write_service_audit_entry(
            action="stale_data_rejected",
            user=user,
            plan_id=plan.plan_id,
            details={
                "attempted_action": action,
                "plan_dataset_hash": plan.dataset_hash,
                "current_dataset_hash": current_hash,
                "dataset_dir": plan.dataset_dir,
            },
            log_path=audit_log_path,
            db_path=db_path,
        )
        raise StaleDataError(
            "Dataset CSV files changed since this plan was created; rebuild the plan first."
        )


def calculate_needs_preview(
    *,
    data_dir: str | Path = DEFAULT_DATA_DIR,
    procurement_month: str | None = None,
    budget_inr: float | None = None,
    need_overrides: Sequence[NeedOverrideInput] | None = None,
    audit_log_path: str | Path = DEFAULT_AUDIT_LOG_PATH,
    db_path: str | Path | None = None,
) -> tuple[Dataset, float, list[NeedReport]]:
    """Run Agent 1 (Need Agent) for Page 2 preview & manual modifications prior to sourcing."""
    ds, committed = _load_dataset_with_runtime_records(
        data_dir,
        procurement_month=procurement_month,
        budget_inr=budget_inr,
        db_path=db_path,
    )
    ovr_map = {o.product_id: o for o in (need_overrides or ())}
    needs = NeedAgent(ds, audit_log_path=audit_log_path).run_all(overrides=ovr_map)
    return ds, committed, needs


def build_and_save_plan(
    *,
    data_dir: str | Path = DEFAULT_DATA_DIR,
    plans_dir: str | Path = DEFAULT_PLANS_DIR,
    audit_log_path: str | Path = DEFAULT_AUDIT_LOG_PATH,
    llm_client: LLMClient | None = None,
    budget_inr: float | None = None,
    procurement_month: str | None = None,
    need_overrides: Sequence[NeedOverrideInput] | None = None,
    approved_late_suppliers: dict[str, list[str]] | None = None,
    user: str = "Coordinator",
    db_path: str | Path | None = None,
) -> SupplyPlan:
    """Run all agents, verify invariants, persist plan to SQLite, and log audit."""
    effective_db = _resolve_effective_db(plans_dir, db_path)
    ds, committed = _load_dataset_with_runtime_records(
        data_dir,
        procurement_month=procurement_month,
        budget_inr=budget_inr,
        db_path=effective_db,
    )
    ovr_list = list(need_overrides or [])
    ovr_map = {o.product_id: o for o in ovr_list}
    late_map_lists = {k: list(v) for k, v in (approved_late_suppliers or {}).items() if v}
    late_map_sets = {k: set(v) for k, v in late_map_lists.items()}

    needs = NeedAgent(
        ds,
        llm_client=llm_client,
        audit_log_path=audit_log_path,
    ).run_all(overrides=ovr_map)
    sourcing = SourcingAgent(
        ds,
        llm_client=llm_client,
        audit_log_path=audit_log_path,
    ).run_all(needs)
    budget_plan = BudgetAgent(
        ds,
        audit_log_path=audit_log_path,
    ).run(
        needs,
        sourcing,
        budget_inr=budget_inr,
        already_committed_inr=committed,
        approved_late_suppliers=late_map_sets,
    )
    risk_report = RiskReviewerAgent(
        ds,
        llm_client=llm_client,
        audit_log_path=audit_log_path,
    ).run(budget_plan, needs, sourcing)

    any_fallback = (
        any(n.fallback_used for n in needs)
        or any(s.fallback_used for s in sourcing)
        or budget_plan.fallback_used
        or risk_report.fallback_used
    )
    plan = assemble_supply_plan(
        dataset=ds,
        dataset_dir=data_dir,
        needs=needs,
        sourcing=sourcing,
        budget_plan=budget_plan,
        risk_report=risk_report,
        need_overrides=ovr_list,
        approved_late_suppliers=late_map_lists,
        fallback_used=any_fallback,
    )

    if llm_client is not None and not getattr(llm_client, "is_mock", False):
        coord = Coordinator(data_dir=data_dir, llm_client=llm_client, audit_log_path=audit_log_path)
        plan = coord._maybe_paraphrase_summary(plan, ds)

    errors = verify_plan(plan, ds)
    if errors:
        raise RuntimeError(f"SupplyPlan failed verification: {errors}")

    save_plan(plan, plans_dir=plans_dir, db_path=effective_db)
    write_service_audit_entry(
        action="build",
        user=user,
        plan_id=plan.plan_id,
        details={
            "procurement_month": plan.procurement_month,
            "dataset_dir": plan.dataset_dir,
            "dataset_hash": plan.dataset_hash,
            "total_spent_inr": plan.budget_plan.total_spent_inr,
        },
        log_path=audit_log_path,
        db_path=effective_db,
    )
    return plan


def approve_plan(
    plan_id: str,
    user: str,
    note: str = "",
    *,
    plans_dir: str | Path = DEFAULT_PLANS_DIR,
    orders_dir: str | Path | None = None,
    audit_log_path: str | Path = DEFAULT_AUDIT_LOG_PATH,
    db_path: str | Path | None = None,
) -> SupplyPlan:
    """Approve a pending or edited plan atomically (prevents duplicate POs, updates ledger)."""
    if not user.strip():
        raise ValueError("Approver user name is required.")

    effective_db = _resolve_effective_db(plans_dir, db_path)
    resolved_orders_dir = (
        Path(orders_dir)
        if orders_dir is not None
        else (
            DEFAULT_ORDERS_DIR
            if Path(plans_dir) == DEFAULT_PLANS_DIR
            else Path(plans_dir).parent / "orders"
        )
    )

    with _approval_lock_for(plan_id):
        plan = load_plan(plan_id, plans_dir=plans_dir, db_path=effective_db)
        _check_transition(plan.status, "approved")
        _ensure_fresh_dataset_hash(
            plan,
            user=user.strip(),
            action="approve",
            audit_log_path=audit_log_path,
            db_path=effective_db,
        )

        # Ensure committed budget + new spend still fits allocated monthly budget
        current_db_committed = get_monthly_committed(
            plan.dataset_dir, plan.procurement_month, db_path=effective_db
        )
        ds_now = load_dataset(plan.dataset_dir)
        mb = ds_now.budget_for_month(plan.procurement_month)
        csv_committed = mb.committed_budget_inr if mb else 0.0
        total_committed_now = round(csv_committed + current_db_committed, 2)
        available_now = round(max(0.0, plan.budget_plan.allocated_budget_inr - total_committed_now), 2)
        if plan.budget_plan.total_spent_inr > available_now + 0.02:
            raise ValueError(
                f"Plan spend Rs {plan.budget_plan.total_spent_inr:,.2f} exceeds remaining "
                f"uncommitted budget Rs {available_now:,.2f} for {plan.procurement_month}."
            )

        claimed, current_status = claim_plan_for_approval(
            plan.plan_id, plan.version, db_path=effective_db
        )
        if not claimed:
            raise InvalidStatusTransitionError(
                f"Illegal status transition from '{current_status}' to 'approved'"
            )

        now = datetime.now(timezone.utc)
        approved = plan.model_copy(
            update={
                "status": "approved",
                "approved_by": user.strip(),
                "approved_at": now,
                "approval_note": note.strip(),
            }
        )
        try:
            batch = generate_orders(
                approved,
                out_dir=resolved_orders_dir,
                user=approved.approved_by or user.strip(),
                audit_log_path=audit_log_path,
                db_path=effective_db,
            )
            incoming_items: list[tuple[str, str, str, str, int, str]] = []
            for po in batch.purchase_orders:
                for line in po.lines:
                    incoming_items.append(
                        (
                            approved.plan_id,
                            po.po_number,
                            line.product_id,
                            po.supplier_id,
                            line.qty,
                            line.arrival_date.isoformat(),
                        )
                    )
            record_plan_commitment(
                plan_id=approved.plan_id,
                dataset_dir=approved.dataset_dir,
                month=approved.procurement_month,
                allocated_inr=approved.budget_plan.allocated_budget_inr,
                spent_inr=approved.budget_plan.total_spent_inr,
                incoming_items=incoming_items,
                committed_at=now.isoformat(),
                db_path=effective_db,
            )
            save_plan(approved, plans_dir=plans_dir, db_path=effective_db)
            write_service_audit_entry(
                action="approve",
                user=user.strip(),
                plan_id=approved.plan_id,
                details={
                    "version": approved.version,
                    "procurement_month": approved.procurement_month,
                    "note": note.strip(),
                    "approved_at": now.isoformat(),
                    "dataset_hash": approved.dataset_hash,
                    "total_spent_inr": approved.budget_plan.total_spent_inr,
                },
                log_path=audit_log_path,
                db_path=effective_db,
            )
        except Exception as exc:
            save_plan(plan, plans_dir=plans_dir, db_path=effective_db)
            rollback_plan_commitment(plan.plan_id, db_path=effective_db)
            delete_orders_for_plan(plan.plan_id, db_path=effective_db)
            shutil.rmtree(resolved_orders_dir / plan.plan_id, ignore_errors=True)
            write_service_audit_entry(
                action="approve_failed",
                user=user.strip(),
                plan_id=plan.plan_id,
                details={
                    "prior_status": plan.status,
                    "error": str(exc),
                },
                log_path=audit_log_path,
                db_path=effective_db,
            )
            raise
        return approved


def reject_plan(
    plan_id: str,
    user: str,
    reason: str,
    *,
    plans_dir: str | Path = DEFAULT_PLANS_DIR,
    audit_log_path: str | Path = DEFAULT_AUDIT_LOG_PATH,
    db_path: str | Path | None = None,
) -> SupplyPlan:
    """Reject a pending or edited plan with a required reason; terminal state."""
    if not user.strip():
        raise ValueError("User name is required to reject a plan.")
    if not reason.strip():
        raise ValueError("A rejection reason is required.")

    effective_db = _resolve_effective_db(plans_dir, db_path)
    with _approval_lock_for(plan_id):
        plan = load_plan(plan_id, plans_dir=plans_dir, db_path=effective_db)
        _check_transition(plan.status, "rejected")

        now = datetime.now(timezone.utc)
        rejected = plan.model_copy(
            update={
                "status": "rejected",
                "rejected_by": user.strip(),
                "rejected_at": now,
                "rejection_reason": reason.strip(),
            }
        )
        save_plan(rejected, plans_dir=plans_dir, db_path=effective_db)
        write_service_audit_entry(
            action="reject",
            user=user.strip(),
            plan_id=rejected.plan_id,
            details={
                "version": rejected.version,
                "reason": reason.strip(),
                "rejected_at": now.isoformat(),
            },
            log_path=audit_log_path,
            db_path=effective_db,
        )
        return rejected


def apply_edits(
    plan_id: str,
    edits: Sequence[PlanEdit | dict[str, Any]],
    user: str,
    *,
    plans_dir: str | Path = DEFAULT_PLANS_DIR,
    audit_log_path: str | Path = DEFAULT_AUDIT_LOG_PATH,
    db_path: str | Path | None = None,
    llm_client: LLMClient | None = None,
) -> SupplyPlan:
    """Apply user modifications (need override, late-delivery approval, or budget change) and re-optimize."""
    if not user.strip():
        raise ValueError("User name is required to apply edits.")
    if not edits:
        raise ValueError("At least one edit is required.")

    effective_db = _resolve_effective_db(plans_dir, db_path)
    with _approval_lock_for(plan_id):
        plan = load_plan(plan_id, plans_dir=plans_dir, db_path=effective_db)
        _check_transition(plan.status, "edited")
        _ensure_fresh_dataset_hash(
            plan,
            user=user.strip(),
            action="edit",
            audit_log_path=audit_log_path,
            db_path=effective_db,
        )

        parsed_edits: list[PlanEdit] = [
            e
            if isinstance(e, (NeedOverrideEdit, ApproveLateDeliveryEdit, BudgetChangeEdit))
            else _EDIT_ADAPTER.validate_python(e)
            for e in edits
        ]

        ds, committed = _load_dataset_with_runtime_records(
            plan.dataset_dir,
            procurement_month=plan.procurement_month,
            budget_inr=plan.budget_plan.allocated_budget_inr,
            db_path=effective_db,
        )
        product_ids = set(ds.product_ids())

        ovr_map: dict[str, NeedOverrideInput] = {
            o.product_id: o for o in plan.need_overrides
        }
        late_map: dict[str, set[str]] = {
            pid: set(sups) for pid, sups in plan.approved_late_suppliers.items()
        }
        new_budget = plan.budget_plan.allocated_budget_inr

        reasons: list[str] = []
        for edit in parsed_edits:
            if isinstance(edit, BudgetChangeEdit):
                new_budget = float(edit.budget_inr)
                ds = ds.model_copy(
                    update={"config": ds.config.model_copy(update={"monthly_budget_inr": new_budget})}
                )
                reasons.append(f"Budget updated to Rs {new_budget:,.2f}")
            elif isinstance(edit, NeedOverrideEdit):
                if edit.product_id not in product_ids:
                    raise ValueError(f"Unknown product_id '{edit.product_id}' in need_override")
                existing = ovr_map.get(edit.product_id)
                ovr_map[edit.product_id] = NeedOverrideInput(
                    product_id=edit.product_id,
                    net_need=(
                        edit.net_need
                        if edit.net_need is not None
                        else (existing.net_need if existing else None)
                    ),
                    delivery_deadline_days=(
                        edit.delivery_deadline_days
                        if edit.delivery_deadline_days is not None
                        else (existing.delivery_deadline_days if existing else None)
                    ),
                    tier=(
                        edit.tier
                        if edit.tier is not None
                        else (existing.tier if existing else None)
                    ),
                    note=edit.note or (existing.note if existing else "Modified by user"),
                )
                reasons.append(f"Requirement override for {edit.product_id}")
            elif isinstance(edit, ApproveLateDeliveryEdit):
                if edit.product_id not in product_ids:
                    raise ValueError(f"Unknown product_id '{edit.product_id}' in approve_late_delivery")
                valid_sups = {q.supplier_id for q in ds.quotes_for(edit.product_id)}
                if edit.supplier_id not in valid_sups:
                    raise ValueError(
                        f"Unknown supplier '{edit.supplier_id}' for product '{edit.product_id}'"
                    )
                cur = late_map.setdefault(edit.product_id, set())
                if edit.approve:
                    cur.add(edit.supplier_id)
                    reasons.append(f"Approved late alternative {edit.supplier_id} for {edit.product_id}")
                else:
                    cur.discard(edit.supplier_id)
                    reasons.append(f"Revoked late alternative {edit.supplier_id} for {edit.product_id}")

        late_map_lists = {pid: sorted(sups) for pid, sups in late_map.items() if sups}
        ovr_list = [ovr_map[pid] for pid in sorted(ovr_map)]

        needs = NeedAgent(
            ds,
            llm_client=llm_client,
            audit_log_path=audit_log_path,
        ).run_all(overrides=ovr_map)
        sourcing = SourcingAgent(
            ds,
            llm_client=llm_client,
            audit_log_path=audit_log_path,
        ).run_all(needs)
        budget_plan = BudgetAgent(ds, audit_log_path=audit_log_path).run(
            needs,
            sourcing,
            budget_inr=new_budget,
            already_committed_inr=committed,
            approved_late_suppliers={k: set(v) for k, v in late_map_lists.items()},
        )
        risk_report = RiskReviewerAgent(
            ds,
            llm_client=llm_client,
            audit_log_path=audit_log_path,
        ).run(budget_plan, needs, sourcing)

        any_fallback = (
            plan.fallback_used
            or any(n.fallback_used for n in needs)
            or any(s.fallback_used for s in sourcing)
            or budget_plan.fallback_used
            or risk_report.fallback_used
        )
        edit_entry = EditHistoryEntry(
            user=user.strip(),
            edits=[e.model_dump(mode="json") for e in parsed_edits],
            reason="; ".join(reasons),
        )

        edited_plan = assemble_supply_plan(
            dataset=ds,
            dataset_dir=plan.dataset_dir,
            needs=needs,
            sourcing=sourcing,
            budget_plan=budget_plan,
            risk_report=risk_report,
            need_overrides=ovr_list,
            approved_late_suppliers=late_map_lists,
            version=plan.version + 1,
            parent_plan_id=plan.plan_id,
            status="edited",
            edit_history=list(plan.edit_history) + [edit_entry],
            fallback_used=any_fallback,
        ).model_copy(update={"plan_id": str(uuid4())})

        if llm_client is not None and not getattr(llm_client, "is_mock", False):
            coord = Coordinator(
                data_dir=plan.dataset_dir,
                llm_client=llm_client,
                audit_log_path=audit_log_path,
            )
            edited_plan = coord._maybe_paraphrase_summary(edited_plan, ds)

        verify_errors = verify_plan(edited_plan, ds)
        if verify_errors:
            raise ValueError(f"Edited plan failed verification: {verify_errors}")

        ok, cur_status = supersede_and_save_plan(
            plan.plan_id,
            plan.version,
            edited_plan,
            db_path=effective_db,
        )
        if not ok:
            raise InvalidStatusTransitionError(
                f"Illegal status transition from '{cur_status}' to 'edited'"
            )

        write_service_audit_entry(
            action="edit",
            user=user.strip(),
            plan_id=edited_plan.plan_id,
            details={
                "parent_plan_id": plan.plan_id,
                "version": edited_plan.version,
                "edits": [e.model_dump(mode="json") for e in parsed_edits],
                "total_spent_inr": budget_plan.total_spent_inr,
            },
            log_path=audit_log_path,
            db_path=effective_db,
        )
        return edited_plan


def mark_delivery_received(
    *,
    plan_id: str,
    product_id: str,
    supplier_id: str,
    received_qty: int,
    actual_arrival_date: date,
    expiry_date: date,
    user: str,
    audit_log_path: str | Path = DEFAULT_AUDIT_LOG_PATH,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Record an incoming PO shipment as received and log an audit entry."""
    if not user.strip():
        raise ValueError("User name is required to record delivery receipt.")
    if received_qty <= 0:
        raise ValueError("received_qty must be positive.")
    if expiry_date < actual_arrival_date:
        raise ValueError("Batch expiry cannot precede arrival.")

    now = datetime.now(timezone.utc)
    record = mark_incoming_delivery_received(
        plan_id=plan_id,
        product_id=product_id,
        supplier_id=supplier_id,
        received_qty=int(received_qty),
        actual_arrival_date=actual_arrival_date.isoformat(),
        expiry_date=expiry_date.isoformat(),
        received_by=user.strip(),
        received_at=now.isoformat(),
        db_path=db_path,
    )
    write_service_audit_entry(
        action="delivery_received",
        user=user.strip(),
        plan_id=plan_id,
        details=record,
        log_path=audit_log_path,
        db_path=db_path,
    )
    return record
