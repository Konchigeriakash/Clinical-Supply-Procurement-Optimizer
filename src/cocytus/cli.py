"""Command-line interface (`cocytus`) for running, inspecting, approving, and exporting POs."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys

from cocytus import __version__
from cocytus.coordinator.plan import SupplyPlan
from cocytus.coordinator.store import load_plan
from cocytus.db import init_db
from cocytus.llm import AnthropicClient, LLMClient, MockClient
from cocytus.loader import DEFAULT_DATA_DIR, DataValidationError
from cocytus.orders import (
    DEFAULT_ORDERS_DIR,
    SIMULATION_STAMP,
    OrderNotAllowedError,
    generate_orders,
)
from cocytus.services import (
    InvalidStatusTransitionError,
    StaleDataError,
    approve_plan,
    build_and_save_plan,
    reject_plan,
)

SIMULATION_NOTICE = "SIMULATED, nothing is sent to suppliers"


def _fmt_inr(amount: float) -> str:
    return f"Rs {amount:,.2f}"


def _print_plan_overview(plan: SupplyPlan) -> None:
    print(f"Plan ID:   {plan.plan_id} (v{plan.version}, status={plan.status})")
    print(f"Dataset:   {plan.dataset_dir} (hash={plan.dataset_hash[:12]}...)")
    print(
        f"Budget:    Allocated {_fmt_inr(plan.budget_plan.allocated_budget_inr)} | "
        f"Committed: {_fmt_inr(plan.budget_plan.already_committed_inr)} | "
        f"Available: {_fmt_inr(plan.budget_plan.monthly_budget_inr)} | "
        f"Spent: {_fmt_inr(plan.budget_plan.total_spent_inr)} | "
        f"Remaining: {_fmt_inr(plan.budget_plan.remaining_budget_inr)}"
    )
    print(f"Summary:   {plan.executive_summary}")
    print("")
    header = f"{'ID':<5} {'Product':<26} {'Tier':<10} {'Need':>6} {'Funded':>6} {'Status':<16} {'Cost':>12} {'Suppliers'}"
    print(header)
    print("-" * len(header))
    for ln in plan.lines:
        sups = ", ".join(f"{a.supplier_id}({a.qty})" for a in ln.allocations) or "-"
        name = ln.product_name[:25]
        print(
            f"{ln.product_id:<5} {name:<26} {ln.tier:<10} "
            f"{ln.net_need:>6} {ln.funded_qty:>6} {ln.status:<16} "
            f"{_fmt_inr(ln.cost_inr):>12} {sups}"
        )
    print("")
    print(f"Notice:    {SIMULATION_NOTICE}")


def _print_product_detail(plan: SupplyPlan, product_id: str) -> int:
    card = next((c for c in plan.cards if c.product_id == product_id), None)
    line = next((ln for ln in plan.lines if ln.product_id == product_id), None)
    need = next((n for n in plan.needs if n.product_id == product_id), None)
    src = next((s for s in plan.sourcing if s.product_id == product_id), None)
    if card is None or line is None or need is None or src is None:
        print(f"Error: product '{product_id}' not found in plan '{plan.plan_id}'", file=sys.stderr)
        return 1

    print(f"Product:   {line.product_id} - {line.product_name} [{line.tier}]")
    print(f"Status:    {line.status} | Need: {line.net_need} | Funded: {line.funded_qty} | Cost: {_fmt_inr(line.cost_inr)}")
    print(f"Dates:     need_by={line.need_by_date} | arrival={line.arrival_date or 'N/A'} | deadline={src.deadline}")
    print("\nNeed Trace:")
    for step in need.calculation_trace:
        print(f"  - {step}")
    print("\nDecision Explanation:")
    print(f"  {card.explanation}")
    if card.supplier_decisions:
        print("\nSupplier Decisions:")
        for dec in card.supplier_decisions:
            print(f"  - {dec.supplier_id} [{dec.status}]: {dec.reason}")
    if card.risk_flags:
        print("\nRisk Flags:")
        for flag in card.risk_flags:
            print(f"  - [{flag.severity}] {flag.code}: {flag.message}")
    print(f"\nNotice:    {SIMULATION_NOTICE}")
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    init_db()
    llm: LLMClient = AnthropicClient() if args.live else MockClient()
    try:
        plan = build_and_save_plan(
            data_dir=args.data_dir,
            llm_client=llm,
            budget_inr=args.budget,
            procurement_month=args.month,
            user=args.user,
        )
    except (DataValidationError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps({"plan_id": plan.plan_id, "status": plan.status, "simulation_notice": SIMULATION_NOTICE}))
    else:
        _print_plan_overview(plan)
    return 0


def _cmd_show(args: argparse.Namespace) -> int:
    init_db()
    try:
        plan = load_plan(args.plan_id)
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.product:
        return _print_product_detail(plan, args.product)
    if args.json:
        print(plan.model_dump_json(indent=2))
        return 0
    _print_plan_overview(plan)
    return 0


def _cmd_approve(args: argparse.Namespace) -> int:
    init_db()
    try:
        approved = approve_plan(args.plan_id, args.user, args.note)
    except (FileNotFoundError, InvalidStatusTransitionError, StaleDataError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(
        f"Approved plan {approved.plan_id} (v{approved.version}) by {approved.approved_by}. "
        f"{SIMULATION_NOTICE}"
    )
    return 0


def _cmd_reject(args: argparse.Namespace) -> int:
    init_db()
    try:
        rejected = reject_plan(args.plan_id, args.user, args.reason)
    except (FileNotFoundError, InvalidStatusTransitionError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(
        f"Rejected plan {rejected.plan_id} (v{rejected.version}) by {rejected.rejected_by}: "
        f"{rejected.rejection_reason}"
    )
    return 0


def _cmd_orders(args: argparse.Namespace) -> int:
    init_db()
    try:
        plan = load_plan(args.plan_id)
        batch = generate_orders(plan, out_dir=args.out_dir, user=args.user)
    except (FileNotFoundError, OrderNotAllowedError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(
            json.dumps(
                {
                    "plan_id": batch.plan_id,
                    "simulation_status": SIMULATION_STAMP,
                    "simulation_notice": SIMULATION_NOTICE,
                    "grand_total_inr": batch.grand_total_inr,
                    "purchase_orders": [po.model_dump(mode="json") for po in batch.purchase_orders],
                },
                indent=2,
            )
        )
        return 0

    print(f"Generated simulated orders for plan {batch.plan_id}")
    print(f"Status:       {SIMULATION_STAMP} ({SIMULATION_NOTICE})")
    print(f"Combined CSV: {batch.combined_csv_path}")
    print(f"Grand Total:  {_fmt_inr(batch.grand_total_inr)}")
    for po in batch.purchase_orders:
        print(f"  - {po.po_number} ({po.supplier_id}): {_fmt_inr(po.total_inr)} -> {po.csv_path} | {po.pdf_path}")
    return 0


def _cmd_llm_check(_args: argparse.Namespace) -> int:
    has_anthropic = importlib.util.find_spec("anthropic") is not None
    has_key = bool(os.environ.get("ANTHROPIC_API_KEY", "").strip())
    print(f"cocytus version:       {__version__}")
    print("Offline MockClient:    ready")
    print(f"anthropic package:     {'installed' if has_anthropic else 'not installed'}")
    print(f"ANTHROPIC_API_KEY:     {'set' if has_key else 'not set'}")
    if has_anthropic and has_key:
        print("Live LLM status:       configured")
    else:
        print("Live LLM status:       unavailable (offline MockClient will be used)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser for `cocytus`."""
    parser = argparse.ArgumentParser(
        prog="cocytus",
        description=f"Cocytus Decision-Support CLI ({SIMULATION_NOTICE})",
    )
    parser.add_argument("--version", action="version", version=f"cocytus {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Run the 4-agent planner and save a plan to SQLite.")
    p_run.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR), help="Dataset CSV directory.")
    p_run.add_argument("--budget", type=float, default=None, help="Override monthly budget in INR.")
    p_run.add_argument("--month", default=None, help="Procurement month (YYYY-MM).")
    p_run.add_argument("--user", default="cli", help="Actor name for audit logging.")
    p_run.add_argument("--live", action="store_true", help="Use live Anthropic LLM instead of MockClient.")
    p_run.add_argument("--json", action="store_true", help="Print compact JSON output.")
    p_run.set_defaults(func=_cmd_run)

    p_show = sub.add_parser("show", help="Show a saved plan or one product's full breakdown.")
    p_show.add_argument("plan_id", help="Plan ID to inspect.")
    p_show.add_argument("--product", default=None, help="Optional product ID (e.g. P01).")
    p_show.add_argument("--json", action="store_true", help="Output full plan JSON.")
    p_show.set_defaults(func=_cmd_show)

    p_app = sub.add_parser("approve", help="Approve a pending or edited plan.")
    p_app.add_argument("plan_id", help="Plan ID to approve.")
    p_app.add_argument("--user", required=True, help="Approver name.")
    p_app.add_argument("--note", default="", help="Optional approval note.")
    p_app.set_defaults(func=_cmd_approve)

    p_rej = sub.add_parser("reject", help="Reject a pending or edited plan.")
    p_rej.add_argument("plan_id", help="Plan ID to reject.")
    p_rej.add_argument("--user", required=True, help="Reviewer name.")
    p_rej.add_argument("--reason", required=True, help="Mandatory rejection reason.")
    p_rej.set_defaults(func=_cmd_reject)

    p_ord = sub.add_parser("orders", help="Generate simulated CSV & PDF POs for an approved plan.")
    p_ord.add_argument("plan_id", help="Approved Plan ID.")
    p_ord.add_argument("--out-dir", default=str(DEFAULT_ORDERS_DIR), help="Output directory for POs.")
    p_ord.add_argument("--user", default="cli", help="Actor name for audit logging.")
    p_ord.add_argument("--json", action="store_true", help="Print JSON summary.")
    p_ord.set_defaults(func=_cmd_orders)

    p_llm = sub.add_parser("llm-check", help="Inspect offline MockClient and live LLM readiness.")
    p_llm.set_defaults(func=_cmd_llm_check)

    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for `cocytus` and `python -m cocytus`."""
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
