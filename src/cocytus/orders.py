"""Order Tool (plain function, zero network imports) generating SIMULATED, NOT SENT POs."""

from __future__ import annotations

import csv
import hashlib
import html
import io
import os
import re
import shutil
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from cocytus.audit import DEFAULT_AUDIT_LOG_PATH, write_service_audit_entry
from cocytus.coordinator.plan import SupplyPlan
from cocytus.db import insert_order_record, resolve_db_path

DEFAULT_ORDERS_DIR = Path("runtime") / "orders"
SIMULATION_STAMP = "SIMULATED, NOT SENT"


class OrderNotAllowedError(Exception):
    """Raised when order generation is attempted on a non-approved plan."""


_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(value: object) -> object:
    """Neutralize spreadsheet formula injection on string cells starting with =, +, -, @."""
    if isinstance(value, str) and value and (
        value.startswith(_FORMULA_PREFIXES) or value.lstrip().startswith(_FORMULA_PREFIXES)
    ):
        return f"'{value}"
    return value


def _sanitize_po_slug(supplier_id: str, used: set[str]) -> str:
    """Build a filesystem- and URL-safe supplier slug matching ^[A-Za-z0-9_-]+$."""
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "_", supplier_id).strip("_")
    base = (cleaned or "supplier")[:40]
    candidate = base
    if candidate != supplier_id or candidate in used:
        digest = hashlib.sha256(supplier_id.encode("utf-8")).hexdigest()[:6]
        candidate = f"{base[:32]}_{digest}"
    used.add(candidate)
    return candidate


class OrderLine(BaseModel):
    """Single product line on a simulated supplier Purchase Order."""

    product_id: str
    product_name: str
    qty: int = Field(ge=1)
    unit_price_inr: float = Field(gt=0)
    additional_cost_inr: float = Field(default=0.0, ge=0)
    cost_inr: float = Field(ge=0)
    arrival_date: date
    is_late_approved: bool = False


class SimulatedPO(BaseModel):
    """Simulated purchase order grouped by supplier (never transmitted)."""

    po_number: str
    plan_id: str
    supplier_id: str
    simulation_status: Literal["SIMULATED, NOT SENT"] = SIMULATION_STAMP
    order_date: date
    expected_arrival_date: date
    lines: list[OrderLine]
    total_inr: float = Field(ge=0)
    csv_path: str
    pdf_path: str


class GeneratedOrderBatch(BaseModel):
    """Complete output of generate_orders() for one approved SupplyPlan."""

    plan_id: str
    simulation_status: Literal["SIMULATED, NOT SENT"] = SIMULATION_STAMP
    output_dir: str
    combined_csv_path: str
    purchase_orders: list[SimulatedPO]
    grand_total_inr: float = Field(ge=0)


def _draw_simulated_banner(canv: canvas.Canvas, doc: SimpleDocTemplate) -> None:
    """Stamp SIMULATED, NOT SENT on every PDF page."""
    canv.saveState()
    canv.setFont("Helvetica-Bold", 11)
    canv.setFillColor(colors.red)
    width, height = letter
    canv.drawCentredString(width / 2.0, height - 0.45 * inch, f"*** {SIMULATION_STAMP} ***")
    canv.setFont("Helvetica", 8)
    canv.setFillColor(colors.grey)
    canv.drawCentredString(
        width / 2.0,
        0.4 * inch,
        f"{SIMULATION_STAMP} — Cocytus Decision-Support Output (Page {doc.page})",
    )
    canv.restoreState()


def _write_po_pdf(po: SimulatedPO, pdf_path: Path | io.BytesIO) -> None:
    styles = getSampleStyleSheet()
    doc = SimpleDocTemplate(
        str(pdf_path) if isinstance(pdf_path, Path) else pdf_path,
        pagesize=letter,
        topMargin=0.75 * inch,
        bottomMargin=0.75 * inch,
        pageCompression=0,
    )
    elements = [
        Paragraph(
            f"<b>Purchase Order: {html.escape(po.po_number)}</b> ({html.escape(SIMULATION_STAMP)})",
            styles["Title"],
        ),
        Spacer(1, 8),
        Paragraph(
            f"<b>Plan ID:</b> {html.escape(po.plan_id)}<br/>"
            f"<b>Supplier:</b> {html.escape(po.supplier_id)}<br/>"
            f"<b>Order Date:</b> {po.order_date.isoformat()}<br/>"
            f"<b>Expected Arrival:</b> {po.expected_arrival_date.isoformat()}<br/>"
            f"<b>Status:</b> {html.escape(SIMULATION_STAMP)}",
            styles["Normal"],
        ),
        Spacer(1, 14),
    ]

    table_data: list[list[str]] = [
        ["Product ID", "Product", "Qty", "Unit Price", "Addl Cost", "Total (INR)", "Arrival Date"]
    ]
    for line in po.lines:
        late_tag = " (Late Approved)" if line.is_late_approved else ""
        table_data.append(
            [
                line.product_id,
                line.product_name,
                str(line.qty),
                f"{line.unit_price_inr:,.2f}",
                f"{line.additional_cost_inr:,.2f}",
                f"{line.cost_inr:,.2f}",
                f"{line.arrival_date.isoformat()}{late_tag}",
            ]
        )
    table_data.append(["", "", "", "", "PO TOTAL (INR)", f"{po.total_inr:,.2f}", ""])

    table = Table(table_data, repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F766E")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ("ALIGN", (2, 1), (5, -1), "RIGHT"),
                ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
                ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#F1F5F9")),
            ]
        )
    )
    elements.append(table)
    doc.build(
        elements,
        onFirstPage=_draw_simulated_banner,
        onLaterPages=_draw_simulated_banner,
    )


def _write_po_csv(po: SimulatedPO, csv_path: Path) -> None:
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        _write_po_csv_rows(po, handle)


def _write_po_csv_rows(po: SimulatedPO, handle) -> None:
    writer = csv.writer(handle)
    writer.writerow(
        [
            SIMULATION_STAMP,
            _csv_safe(po.po_number),
            _csv_safe(po.supplier_id),
            _csv_safe(po.plan_id),
        ]
    )
    writer.writerow(
        [
            "po_number",
            "simulation_status",
            "plan_id",
            "supplier_id",
            "product_id",
            "product_name",
            "qty",
            "unit_price_inr",
            "additional_cost_inr",
            "cost_inr",
            "arrival_date",
            "is_late_approved",
        ]
    )
    for line in po.lines:
        writer.writerow(
            [
                _csv_safe(po.po_number),
                SIMULATION_STAMP,
                _csv_safe(po.plan_id),
                _csv_safe(po.supplier_id),
                _csv_safe(line.product_id),
                _csv_safe(line.product_name),
                line.qty,
                f"{line.unit_price_inr:.2f}",
                f"{line.additional_cost_inr:.2f}",
                f"{line.cost_inr:.2f}",
                line.arrival_date.isoformat(),
                str(line.is_late_approved).upper(),
            ]
        )


def render_order_bytes(po: SimulatedPO, fmt: Literal["csv", "pdf"]) -> bytes:
    """Regenerate an order in memory, without filesystem or database changes."""
    if fmt == "csv":
        output = io.StringIO(newline="")
        _write_po_csv_rows(po, output)
        return output.getvalue().encode("utf-8")
    output_pdf = io.BytesIO()
    _write_po_pdf(po, output_pdf)
    return output_pdf.getvalue()


def _resolve_orders_db(
    out_dir: str | Path,
    db_path: str | Path | None = None,
) -> Path:
    if db_path is not None:
        return resolve_db_path(db_path)
    if (os.environ.get("COCYTUS_DB") or os.environ.get("CLINIC_DB") or "").strip():
        return resolve_db_path(None)
    if Path(out_dir) == DEFAULT_ORDERS_DIR:
        return resolve_db_path(None)
    return Path(out_dir) / "cocytus.db"


def prepare_orders(plan: SupplyPlan, out_dir: str | Path = DEFAULT_ORDERS_DIR) -> GeneratedOrderBatch:
    """Build regenerable purchase order descriptors without writing files or database state."""
    if plan.status != "approved":
        raise OrderNotAllowedError(f"Orders require an approved plan (got {plan.status}).")
    by_supplier: dict[str, list[OrderLine]] = {}
    for line in plan.lines:
        for alloc in line.allocations:
            if alloc.qty <= 0:
                continue
            by_supplier.setdefault(alloc.supplier_id, []).append(
                OrderLine(
                    product_id=line.product_id,
                    product_name=line.product_name,
                    qty=alloc.qty,
                    unit_price_inr=alloc.unit_price_inr,
                    additional_cost_inr=alloc.additional_cost_inr,
                    cost_inr=alloc.cost_inr,
                    arrival_date=alloc.arrival_date,
                    is_late_approved=alloc.is_late_approved,
                )
            )

    plan_out_dir = Path(out_dir) / plan.plan_id
    orders: list[SimulatedPO] = []
    used_slugs: set[str] = set()
    for supplier_id in sorted(by_supplier):
        sup_lines = by_supplier[supplier_id]
        safe_sup = _sanitize_po_slug(supplier_id, used_slugs)
        po_number = f"PO-{plan.plan_id[:8]}-{safe_sup}"
        csv_path = plan_out_dir / f"{po_number}.csv"
        pdf_path = plan_out_dir / f"{po_number}.pdf"
        total_inr = round(sum(ln.cost_inr for ln in sup_lines), 2)

        po = SimulatedPO(
            po_number=po_number,
            plan_id=plan.plan_id,
            supplier_id=supplier_id,
            simulation_status=SIMULATION_STAMP,
            order_date=plan.config.planning_date,
            expected_arrival_date=max(ln.arrival_date for ln in sup_lines),
            lines=sup_lines,
            total_inr=total_inr,
            csv_path=str(csv_path),
            pdf_path=str(pdf_path),
        )
        orders.append(po)

    return GeneratedOrderBatch(
        plan_id=plan.plan_id, simulation_status=SIMULATION_STAMP, output_dir=str(plan_out_dir),
        combined_csv_path=str(plan_out_dir / "purchase_orders.csv"),
        purchase_orders=orders, grand_total_inr=round(sum(po.total_inr for po in orders), 2),
    )


def render_order_artifacts(batch: GeneratedOrderBatch) -> None:
    """Materialize files from descriptors. SQLite remains authoritative."""
    plan_out_dir = Path(batch.output_dir)
    plan_out_dir.mkdir(parents=True, exist_ok=True)
    try:
        for po in batch.purchase_orders:
            _write_po_csv(po, Path(po.csv_path))
            _write_po_pdf(po, Path(po.pdf_path))
        combined_csv_path = Path(batch.combined_csv_path)
        with combined_csv_path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow([SIMULATION_STAMP, f"PLAN-{batch.plan_id[:8]}", f"PO_COUNT={len(batch.purchase_orders)}"])
            writer.writerow(
                [
                    "po_number",
                    "simulation_status",
                    "plan_id",
                    "supplier_id",
                    "product_id",
                    "product_name",
                    "qty",
                    "unit_price_inr",
                    "cost_inr",
                    "arrival_date",
                ]
            )
            for po in batch.purchase_orders:
                for line in po.lines:
                    writer.writerow(
                        [
                            _csv_safe(po.po_number),
                            SIMULATION_STAMP,
                            _csv_safe(po.plan_id),
                            _csv_safe(po.supplier_id),
                            _csv_safe(line.product_id),
                            _csv_safe(line.product_name),
                            line.qty,
                            f"{line.unit_price_inr:.2f}",
                            f"{line.cost_inr:.2f}",
                            line.arrival_date.isoformat(),
                        ]
                    )

    except Exception:
        shutil.rmtree(plan_out_dir, ignore_errors=True)
        raise


def generate_orders(
    plan: SupplyPlan,
    out_dir: str | Path = DEFAULT_ORDERS_DIR,
    *,
    user: str = "system",
    audit_log_path: str | Path = DEFAULT_AUDIT_LOG_PATH,
    db_path: str | Path | None = None,
) -> GeneratedOrderBatch:
    """Generate simulated order files and metadata for an already approved plan."""
    batch = prepare_orders(plan, out_dir)
    render_order_artifacts(batch)
    target_db = _resolve_orders_db(out_dir, db_path)
    now_iso = datetime.now(timezone.utc).isoformat()
    for po in batch.purchase_orders:
        insert_order_record(plan_id=po.plan_id, po_number=po.po_number, supplier_id=po.supplier_id,
            total_inr=po.total_inr, csv_path=po.csv_path, pdf_path=po.pdf_path, created_at=now_iso, db_path=target_db)
    write_service_audit_entry(action="po_generated", user=user, plan_id=plan.plan_id,
        details={"po_count": len(batch.purchase_orders), "grand_total_inr": batch.grand_total_inr,
                 "output_dir": batch.output_dir, "simulation_status": SIMULATION_STAMP},
        log_path=audit_log_path, db_path=target_db)
    return batch
