"""FastAPI backend connecting the 5-page Clinical Supply Procurement UI to the service layer."""

from __future__ import annotations

import argparse
import csv
import math
import mimetypes
import os
import re
import shutil
import threading
import webbrowser
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Any, Literal
from uuid import uuid4

import uvicorn
from fastapi import FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.types import ASGIApp, Receive, Scope, Send

from cocytus import __version__
from cocytus.audit import DEFAULT_AUDIT_LOG_PATH, run_audit_context, write_service_audit_entry
from cocytus.cache import cache_key, cached_plan
from cocytus.coordinator.plan import SupplyPlan
from cocytus.coordinator.store import DEFAULT_PLANS_DIR, list_plans, load_plan
from cocytus.copilot import ScenarioMock, explain, propose
from cocytus.db import (
    database_ready,
    get_monthly_committed,
    get_monthly_policy,
    init_db,
    query_all_orders,
    query_audit,
    query_incoming_po_stock,
    query_orders,
    query_received_deliveries,
    resolve_db_path,
)
from cocytus.jobs import IdempotencyConflict, JobWorker, SolveResult, enqueue_job, get_job, public_job
from cocytus.llm import AnthropicClient, LLMClient
from cocytus.loader import (
    CSV_FILES,
    DEFAULT_DATA_DIR,
    DataValidationError,
    compute_dataset_hash,
    load_dataset,
    validate_dataset,
)
from cocytus.need.schemas import NeedOverrideInput
from cocytus.orders import (
    DEFAULT_ORDERS_DIR,
    SIMULATION_STAMP,
    prepare_orders,
    render_order_bytes,
)
from cocytus.presentation import (
    build_plan_presentation,
    build_product_presentation,
)
from cocytus.services import (
    InvalidStatusTransitionError,
    PlanEdit,
    StaleDataError,
    apply_edits,
    approve_plan,
    build_and_save_plan,
    calculate_needs_preview,
    mark_delivery_received,
    reject_plan,
)

SIMULATION_NOTICE = "SIMULATED, nothing is sent to suppliers"
_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_PRODUCT_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_DEFAULT_RUNTIME_DATASETS_DIR = Path("runtime") / "datasets"
_DEFAULT_FRONTEND_DIR = Path(os.environ.get("COCYTUS_FRONTEND_DIR", str(Path(__file__).resolve().parents[2] / "frontend")))
MAX_DATASET_PAYLOAD_BYTES = 512 * 1024


class RequestSizeLimitMiddleware:
    def __init__(self, app: ASGIApp, limit: int) -> None:
        self.app = app
        self.limit = limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if scope["method"] not in {"POST", "PUT", "PATCH", "DELETE"}:
            await self.app(scope, receive, send)
            return
        size = 0
        parts: list[bytes] = []
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > self.limit:
                response = JSONResponse(status_code=413, content={"detail": f"Request payload exceeds {self.limit} byte limit"})
                await response(scope, receive, send)
                return
            if chunk:
                parts.append(chunk)
            if not message.get("more_body", False):
                break
        body = b"".join(parts)
        delivered = False

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


def _validate_id(value: str, label: str = "id") -> str:
    if not _ID_PATTERN.fullmatch(value):
        raise HTTPException(
            status_code=422,
            detail=f"Invalid {label}: must match ^[A-Za-z0-9_-]{{8,64}}$",
        )
    return value


def _validate_product_id(value: str) -> str:
    if not _PRODUCT_ID_PATTERN.fullmatch(value):
        raise HTTPException(
            status_code=422,
            detail="Invalid product_id: must match ^[A-Za-z0-9_-]{1,32}$",
        )
    return value


def _is_within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _resolve_allowed_dataset_dir(
    raw_dir: str,
    allowed_roots: tuple[Path, ...],
) -> Path:
    stripped = raw_dir.strip()
    if not stripped or "\x00" in stripped:
        raise HTTPException(status_code=422, detail="dataset_dir must be a valid non-empty path")
    candidate = Path(stripped)
    resolved = candidate.resolve() if candidate.is_absolute() else (Path.cwd() / candidate).resolve()
    if not any(_is_within(resolved, root.resolve()) for root in allowed_roots):
        raise HTTPException(
            status_code=422,
            detail="dataset_dir must resolve inside data/ or runtime/datasets/",
        )
    if not resolved.is_dir():
        raise HTTPException(status_code=422, detail=f"dataset_dir does not exist: {raw_dir}")
    return resolved


class NeedsPreviewRequest(BaseModel):
    """Payload accepted by POST /api/needs for Page 2 calculations & overrides."""

    model_config = ConfigDict(extra="forbid")

    dataset_dir: str = "data"
    procurement_month: str | None = Field(default=None, pattern=r"^(\d{4}-(0[1-9]|1[0-2]))?$")
    budget_inr: float | None = Field(default=None, ge=0)
    need_overrides: list[NeedOverrideInput] = Field(default_factory=list)


class RunPlanRequest(BaseModel):
    """Payload accepted by POST /api/run."""

    model_config = ConfigDict(extra="forbid")

    dataset_dir: str = "data"
    procurement_month: str | None = Field(default=None, pattern=r"^(\d{4}-(0[1-9]|1[0-2]))?$")
    budget_inr: float | None = Field(default=None, ge=0)
    need_overrides: list[NeedOverrideInput] = Field(default_factory=list)
    approved_late_suppliers: dict[str, list[str]] = Field(default_factory=dict)
    user: str = Field(default="Coordinator", min_length=1)


class ScenarioComparisonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset_dir: str
    procurement_month: str | None = Field(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    budgets: list[float] = Field(min_length=2, max_length=8)
    user: str = "Coordinator"


class CopilotRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=2000)
    dataset_dir: str
    user: str = Field(default="Coordinator", min_length=1)


class OverridePlanRequest(BaseModel):
    """Payload accepted by POST /api/plan/{plan_id}/override."""

    model_config = ConfigDict(extra="forbid")

    user: str = Field(min_length=1)
    edits: list[PlanEdit] = Field(min_length=1)


class ApprovePlanRequest(BaseModel):
    """Payload accepted by POST /api/plan/{plan_id}/approve."""

    model_config = ConfigDict(extra="forbid")

    user: str = Field(min_length=1)
    note: str = ""


class RejectPlanRequest(BaseModel):
    """Payload accepted by POST /api/plan/{plan_id}/reject."""

    model_config = ConfigDict(extra="forbid")

    user: str = Field(min_length=1)
    reason: str = Field(min_length=1)


class ReceiveDeliveryRequest(BaseModel):
    """Payload accepted by POST /api/deliveries/receive."""

    model_config = ConfigDict(extra="forbid")

    plan_id: str = Field(min_length=8, max_length=64)
    product_id: str = Field(min_length=1, max_length=32)
    supplier_id: str = Field(min_length=1, max_length=64)
    received_qty: int = Field(gt=0)
    actual_arrival_date: date
    expiry_date: date
    user: str = Field(min_length=1)


class CreateDatasetRequest(BaseModel):
    """Payload accepted by POST /api/datasets to save an edited copy under runtime/datasets/."""

    model_config = ConfigDict(extra="forbid")

    base_dataset_dir: str = "data"
    products: list[dict[str, Any]] | None = Field(default=None, max_length=500)
    supplier_quotes: list[dict[str, Any]] | None = Field(default=None, max_length=2000)
    stock_batches: list[dict[str, Any]] | None = Field(default=None, max_length=2000)


def _write_edited_csv(
    csv_path: Path,
    rows: list[dict[str, Any]],
    *,
    filename: str,
) -> None:
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = list(reader.fieldnames or [])
    if not fieldnames:
        raise DataValidationError(f"{filename}: missing header row")

    expected_set = set(fieldnames)
    for idx, row in enumerate(rows, start=1):
        keys = set(row.keys())
        missing = sorted(expected_set - keys)
        extra = sorted(keys - expected_set)
        if missing:
            raise DataValidationError(
                f"{filename} row {idx}: missing required column(s): {', '.join(missing)}"
            )
        if extra:
            raise DataValidationError(
                f"{filename} row {idx}: unexpected column(s): {', '.join(extra)}"
            )

    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({col: row[col] for col in fieldnames})


def _plan_summary(plan: SupplyPlan) -> dict[str, Any]:
    return {
        "plan_id": plan.plan_id,
        "version": plan.version,
        "parent_plan_id": plan.parent_plan_id,
        "procurement_month": plan.procurement_month,
        "status": plan.status,
        "dataset_dir": plan.dataset_dir,
        "dataset_hash": plan.dataset_hash,
        "allocated_budget_inr": plan.budget_plan.allocated_budget_inr,
        "already_committed_inr": plan.budget_plan.already_committed_inr,
        "budget_inr": plan.budget_plan.monthly_budget_inr,
        "total_spent_inr": plan.budget_plan.total_spent_inr,
        "remaining_budget_inr": plan.budget_plan.remaining_budget_inr,
        "created_at": plan.created_at.isoformat(),
        "fallback_used": plan.fallback_used,
    }


def _is_valid_dataset_dir(directory: Path) -> bool:
    required = (
        "products.csv",
        "suppliers.csv",
        "stock_batches.csv",
        "usage_history.csv",
        "supplier_quotes.csv",
        "in_transit.csv",
        "config.csv",
        "quote_history.csv",
    )
    return directory.is_dir() and all((directory / name).is_file() for name in required)


def _sanitize_for_json(value: Any) -> Any:
    if isinstance(value, float):
        return str(value) if (math.isnan(value) or math.isinf(value)) else value
    if isinstance(value, dict):
        return {k: _sanitize_for_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize_for_json(v) for v in value]
    if isinstance(value, tuple):
        return [_sanitize_for_json(v) for v in value]
    return value


def create_app(
    *,
    data_dir: str | Path = DEFAULT_DATA_DIR,
    runtime_datasets_dir: str | Path = _DEFAULT_RUNTIME_DATASETS_DIR,
    plans_dir: str | Path = DEFAULT_PLANS_DIR,
    orders_dir: str | Path = DEFAULT_ORDERS_DIR,
    audit_log_path: str | Path = DEFAULT_AUDIT_LOG_PATH,
    db_path: str | Path | None = None,
    frontend_dir: str | Path = _DEFAULT_FRONTEND_DIR,
    llm_client: LLMClient | None = None,
) -> FastAPI:
    """Create the FastAPI application serving /api/* and ./frontend/."""
    base_data_dir = Path(data_dir)
    base_runtime_datasets = Path(runtime_datasets_dir)
    allowed_roots = (base_data_dir.resolve(), base_runtime_datasets.resolve())
    plans_root = Path(plans_dir)
    orders_root = Path(orders_dir)
    audit_path = Path(audit_log_path)
    frontend_root = Path(frontend_dir)

    def _active_db() -> Path:
        if db_path is not None:
            return resolve_db_path(db_path)
        return resolve_db_path(None)

    copilot_enabled = os.environ.get("COCYTUS_COPILOT_ENABLED") == "1"

    def copilot_client() -> LLMClient:
        if os.environ.get("ANTHROPIC_API_KEY"):
            return AnthropicClient(max_tokens=512, timeout=10.0)
        return ScenarioMock()

    def execute_job(payload: dict) -> SolveResult:
        req = RunPlanRequest.model_validate({key: value for key, value in payload.items() if key not in {"dataset_hash", "copilot_text"}})
        copilot_text = payload.get("copilot_text")
        engine_llm = None if copilot_text is not None else llm_client
        key = cache_key(payload, _active_db()) if engine_llm is None else None
        existing = cached_plan(key, _active_db()) if key else None
        if existing is not None:
            explanation = explain(existing, copilot_client(), audit_path, _active_db(), copilot_text) if copilot_text is not None else None
            return SolveResult(existing, key, True, explanation)
        plan = build_and_save_plan(
            data_dir=req.dataset_dir, plans_dir=plans_root, audit_log_path=audit_path,
            llm_client=engine_llm, budget_inr=req.budget_inr, procurement_month=req.procurement_month,
            need_overrides=req.need_overrides, approved_late_suppliers=req.approved_late_suppliers,
            user=req.user.strip(), db_path=_active_db(), persist=False,
        )
        if key and key != cache_key(payload, _active_db()):
            raise ValueError("Planning inputs changed during solve; submit a fresh job.")
        explanation = explain(plan, copilot_client(), audit_path, _active_db(), copilot_text) if copilot_text is not None and plan.budget_plan.optimization.solver_status in {"optimal", "feasible-with-gap"} else None
        return SolveResult(plan, key, explanation=explanation)

    worker = JobWorker(_active_db(), audit_path, execute_job)

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        init_db(_active_db())
        worker.start()
        try:
            yield
        finally:
            worker.stop()

    app = FastAPI(title="Cocytus API", version=__version__, lifespan=_lifespan)
    init_db(_active_db())

    @app.exception_handler(RequestValidationError)
    async def _validation_exception_handler(
        _request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        safe_errors = _sanitize_for_json(
            jsonable_encoder(exc.errors(), custom_encoder={float: _sanitize_for_json})
        )
        return JSONResponse(status_code=422, content={"detail": safe_errors})

    app.add_middleware(RequestSizeLimitMiddleware, limit=MAX_DATASET_PAYLOAD_BYTES)

    @app.middleware("http")
    async def _security_headers(request: Request, call_next) -> Response:
        resp = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; object-src 'none'; base-uri 'self'"
        )
        return resp

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/ready")
    def ready() -> dict[str, str]:
        if not database_ready(_active_db()) or worker.thread is None or not worker.thread.is_alive():
            raise HTTPException(status_code=503, detail="Worker or database not ready")
        return {"status": "ready"}

    @app.get("/api/health")
    def api_health() -> dict[str, Any]:
        if not database_ready(_active_db()):
            raise HTTPException(status_code=503, detail="Database not ready")
        return {
            "status": "ok",
            "version": __version__,
            "db_path": str(_active_db()),
            "simulation_notice": SIMULATION_NOTICE,
        }

    @app.get("/api/config")
    def api_config(
        dataset_dir: str = Query(default=str(base_data_dir)),
        month: str | None = Query(default=None),
    ) -> dict[str, Any]:
        resolved = _resolve_allowed_dataset_dir(dataset_dir, allowed_roots)
        try:
            ds = load_dataset(resolved)
        except DataValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        active_month = month.strip() if (month and month.strip()) else ds.config.procurement_month
        mb = ds.budget_for_month(active_month)
        csv_committed = mb.committed_budget_inr if mb else 0.0
        db_committed = get_monthly_committed(str(resolved), active_month, db_path=_active_db())
        allocated = mb.allocated_budget_inr if mb else ds.config.monthly_budget_inr
        policy = get_monthly_policy(str(resolved), active_month, db_path=_active_db())
        if policy:
            allocated, csv_committed = policy
        committed = round(csv_committed + db_committed, 2)
        return {
            "dataset_dir": str(resolved),
            "dataset_hash": ds.dataset_hash,
            "procurement_month": active_month,
            "allocated_budget_inr": allocated,
            "committed_budget_inr": committed,
            "available_budget_inr": round(max(0.0, allocated - committed), 2),
            "config": ds.config.model_dump(mode="json"),
            "simulation_notice": SIMULATION_NOTICE,
            "copilot_enabled": copilot_enabled,
        }

    @app.get("/api/dataset/validate")
    def api_validate_dataset(
        dataset_dir: str = Query(default=str(base_data_dir)),
        month: str | None = Query(default=None),
    ) -> dict[str, Any]:
        resolved = _resolve_allowed_dataset_dir(dataset_dir, allowed_roots)
        try:
            summary = validate_dataset(resolved)
            ds = load_dataset(resolved)
        except DataValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        active_month = month.strip() if (month and month.strip()) else str(summary["procurement_month"])
        mb = ds.budget_for_month(active_month)
        allocated = mb.allocated_budget_inr if mb else ds.config.monthly_budget_inr
        csv_committed = mb.committed_budget_inr if mb else 0.0
        db_committed = get_monthly_committed(str(resolved), active_month, db_path=_active_db())
        policy = get_monthly_policy(str(resolved), active_month, db_path=_active_db())
        if policy:
            allocated, csv_committed = policy
        committed = round(csv_committed + db_committed, 2)
        summary["procurement_month"] = active_month
        summary["allocated_budget_inr"] = allocated
        summary["committed_budget_inr"] = committed
        summary["available_budget_inr"] = round(max(0.0, allocated - committed), 2)
        summary["simulation_notice"] = SIMULATION_NOTICE
        return summary

    @app.get("/api/datasets")
    def api_datasets() -> dict[str, Any]:
        candidates: list[Path] = []
        for root in (base_data_dir, base_runtime_datasets):
            if not root.is_dir():
                continue
            if _is_valid_dataset_dir(root):
                candidates.append(root)
            for child in sorted(root.iterdir()):
                if _is_valid_dataset_dir(child):
                    candidates.append(child)

        datasets: list[dict[str, Any]] = []
        seen: set[Path] = set()
        for d in candidates:
            res = d.resolve()
            if res in seen:
                continue
            seen.add(res)
            try:
                ds_hash = compute_dataset_hash(d)
                ds = load_dataset(d)
                datasets.append(
                    {
                        "id": d.name,
                        "name": d.name,
                        "path": str(d),
                        "dataset_hash": ds_hash,
                        "planning_date": ds.config.planning_date.isoformat(),
                        "procurement_month": ds.config.procurement_month,
                        "monthly_budget_inr": ds.config.monthly_budget_inr,
                        "product_count": len(ds.products),
                        "supplier_count": len(ds.suppliers),
                        "quote_count": len(ds.quotes),
                    }
                )
            except DataValidationError:
                continue

        return {"datasets": datasets, "simulation_notice": SIMULATION_NOTICE}

    @app.get("/api/dataset")
    def api_dataset_detail(dataset_dir: str = Query(default=str(base_data_dir))) -> dict[str, Any]:
        resolved = _resolve_allowed_dataset_dir(dataset_dir, allowed_roots)
        try:
            ds = load_dataset(resolved)
        except DataValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {
            "dataset_dir": str(resolved),
            "dataset_hash": ds.dataset_hash,
            "config": ds.config.model_dump(mode="json"),
            "products": [p.model_dump(mode="json") for p in ds.products],
            "suppliers": [s.model_dump(mode="json") for s in ds.suppliers],
            "supplier_quotes": [q.model_dump(mode="json") for q in ds.quotes],
            "stock_batches": [b.model_dump(mode="json") for b in ds.batches],
            "in_transit": [t.model_dump(mode="json") for t in ds.in_transit],
            "simulation_notice": SIMULATION_NOTICE,
        }

    @app.post("/api/datasets")
    async def api_create_dataset(request: Request) -> dict[str, Any]:
        raw_body = await request.body()
        if len(raw_body) > MAX_DATASET_PAYLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"Request payload exceeds {MAX_DATASET_PAYLOAD_BYTES} byte limit",
            )
        try:
            req = CreateDatasetRequest.model_validate_json(raw_body)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=exc.errors()) from exc

        base_dir = _resolve_allowed_dataset_dir(req.base_dataset_dir, allowed_roots)
        base_runtime_datasets.mkdir(parents=True, exist_ok=True)
        new_id = f"ds_{uuid4().hex[:12]}"
        target_dir = (base_runtime_datasets / new_id).resolve()
        if not _is_within(target_dir, base_runtime_datasets.resolve()):
            raise HTTPException(status_code=422, detail="Invalid generated dataset path")

        target_dir.mkdir(parents=True, exist_ok=False)
        try:
            for csv_name in CSV_FILES:
                src_file = base_dir / csv_name
                if src_file.is_file():
                    shutil.copy2(src_file, target_dir / csv_name)

            table_edits = (
                ("products.csv", req.products),
                ("supplier_quotes.csv", req.supplier_quotes),
                ("stock_batches.csv", req.stock_batches),
            )
            for filename, rows in table_edits:
                if rows is not None:
                    _write_edited_csv(target_dir / filename, rows, filename=filename)

            ds = load_dataset(target_dir)
        except DataValidationError as exc:
            shutil.rmtree(target_dir, ignore_errors=True)
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception:
            shutil.rmtree(target_dir, ignore_errors=True)
            raise

        return {
            "dataset_id": new_id,
            "dataset_dir": str(target_dir),
            "dataset_hash": ds.dataset_hash,
            "simulation_notice": SIMULATION_NOTICE,
        }

    @app.post("/api/needs")
    def api_needs_preview(req: NeedsPreviewRequest) -> dict[str, Any]:
        resolved = _resolve_allowed_dataset_dir(req.dataset_dir, allowed_roots)
        try:
            ds, committed, needs = calculate_needs_preview(
                data_dir=resolved,
                procurement_month=req.procurement_month,
                budget_inr=req.budget_inr,
                need_overrides=req.need_overrides,
                audit_log_path=audit_path,
                db_path=_active_db(),
            )
        except (DataValidationError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        mb = ds.budget_for_month(ds.config.procurement_month)
        allocated = float(
            req.budget_inr
            if req.budget_inr is not None
            else (mb.allocated_budget_inr if mb else ds.config.monthly_budget_inr)
        )
        available = round(max(0.0, allocated - committed), 2)
        return {
            "dataset_dir": str(resolved),
            "dataset_hash": ds.dataset_hash,
            "procurement_month": ds.config.procurement_month,
            "planning_date": ds.config.planning_date.isoformat(),
            "allocated_budget_inr": allocated,
            "committed_budget_inr": committed,
            "available_budget_inr": available,
            "needs": [n.model_dump(mode="json") for n in needs],
            "simulation_notice": SIMULATION_NOTICE,
        }

    @app.post("/api/run", status_code=202)
    def api_run(req: RunPlanRequest, idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", min_length=1, max_length=128)) -> dict[str, Any]:
        resolved = _resolve_allowed_dataset_dir(req.dataset_dir, allowed_roots)
        payload = req.model_dump(mode="json")
        payload["dataset_dir"] = str(resolved.resolve())
        try:
            payload["dataset_hash"] = compute_dataset_hash(resolved)
            job = enqueue_job(_active_db(), payload, idempotency_key)
        except IdempotencyConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (DataValidationError, ValueError, OSError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        worker.wake.set()
        return public_job(job)

    @app.post("/api/copilot", status_code=202)
    def api_copilot(req: CopilotRequest) -> dict[str, Any]:
        if not copilot_enabled:
            raise HTTPException(404, "Copilot is disabled")
        resolved = _resolve_allowed_dataset_dir(req.dataset_dir, allowed_roots)
        proposal_id = uuid4().hex
        try:
            with run_audit_context(proposal_id, _active_db()):
                proposal = propose(req.text, copilot_client(), audit_path, _active_db())
            payload = RunPlanRequest(dataset_dir=str(resolved.resolve()), user=req.user,
                                     **proposal.model_dump()).model_dump(mode="json")
            payload["dataset_hash"] = compute_dataset_hash(resolved)
            payload["copilot_text"] = req.text
            job = enqueue_job(_active_db(), payload)
            with run_audit_context(job["job_id"], _active_db()):
                write_service_audit_entry(action="copilot_job_queued", user=req.user, plan_id=None,
                                          details={"proposal_run_id": proposal_id}, log_path=audit_path, db_path=_active_db())
        except (ValueError, OSError, DataValidationError) as exc:
            raise HTTPException(422, str(exc)) from exc
        worker.wake.set()
        return {**public_job(job), "proposal": proposal.model_dump(), "proposal_run_id": proposal_id}

    @app.post("/api/scenarios", status_code=202)
    def api_scenarios(req: ScenarioComparisonRequest) -> dict[str, Any]:
        if any(not math.isfinite(budget) or budget < 0 for budget in req.budgets):
            raise HTTPException(422, "Budgets must be finite and nonnegative")
        jobs = [api_run(RunPlanRequest(dataset_dir=req.dataset_dir, procurement_month=req.procurement_month,
                                      budget_inr=budget, user=req.user), None) for budget in req.budgets]
        return {"jobs": jobs}

    @app.get("/api/jobs/{job_id}")
    def api_job(job_id: str) -> dict[str, Any]:
        job = get_job(_active_db(), _validate_id(job_id, "job_id"))
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        return public_job(job)

    @app.get("/api/plans")
    def api_plans() -> dict[str, Any]:
        plans = list_plans(plans_dir=plans_root, db_path=_active_db())
        return {
            "plans": [_plan_summary(p) for p in plans],
            "simulation_notice": SIMULATION_NOTICE,
        }

    @app.get("/api/plan/{plan_id}")
    def api_get_plan(plan_id: str) -> dict[str, Any]:
        clean_id = _validate_id(plan_id, "plan_id")
        try:
            plan = load_plan(clean_id, plans_dir=plans_root, db_path=_active_db())
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=f"Plan not found: {clean_id}") from exc
        return {
            "plan": plan.model_dump(mode="json"),
            "presentation": build_plan_presentation(plan),
            "simulation_notice": SIMULATION_NOTICE,
        }

    @app.get("/api/plan/{plan_id}/product/{product_id}")
    def api_get_plan_product(plan_id: str, product_id: str) -> dict[str, Any]:
        clean_id = _validate_id(plan_id, "plan_id")
        clean_pid = _validate_product_id(product_id)
        try:
            plan = load_plan(clean_id, plans_dir=plans_root, db_path=_active_db())
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=f"Plan not found: {clean_id}") from exc

        card = next((c for c in plan.cards if c.product_id == clean_pid), None)
        line = next((ln for ln in plan.lines if ln.product_id == clean_pid), None)
        need = next((n for n in plan.needs if n.product_id == clean_pid), None)
        sourcing = next((s for s in plan.sourcing if s.product_id == clean_pid), None)
        if card is None or line is None or need is None or sourcing is None:
            raise HTTPException(
                status_code=404,
                detail=f"Product '{clean_pid}' not found in plan '{clean_id}'",
            )

        try:
            dataset = load_dataset(Path(plan.dataset_dir))
            quotes = dataset.quotes_for(clean_pid)
        except (DataValidationError, OSError, KeyError, ValueError):
            quotes = []

        return {
            "plan_id": clean_id,
            "product_id": clean_pid,
            "card": card.model_dump(mode="json"),
            "line": line.model_dump(mode="json"),
            "need": need.model_dump(mode="json"),
            "sourcing": sourcing.model_dump(mode="json"),
            "calculation_trace": list(need.calculation_trace),
            "presentation": build_product_presentation(
                need=need,
                line=line,
                order_cycle_days=plan.config.order_cycle_days,
                budget_inr=plan.budget_plan.monthly_budget_inr,
                quotes=quotes,
            ),
            "simulation_notice": SIMULATION_NOTICE,
        }

    @app.get("/api/audit")
    def api_audit(
        plan_id: str | None = Query(default=None),
        limit: int | None = Query(default=None, ge=1, le=500),
    ) -> dict[str, Any]:
        clean_id = _validate_id(plan_id, "plan_id") if plan_id is not None else None
        entries = query_audit(plan_id=clean_id, limit=limit, db_path=_active_db())
        return {
            "entries": entries,
            "simulation_notice": SIMULATION_NOTICE,
        }

    @app.get("/api/orders")
    def api_all_orders() -> dict[str, Any]:
        active_db = _active_db()
        rows = query_all_orders(db_path=active_db)
        return {
            "orders": [
                {
                    "plan_id": row["plan_id"],
                    "po_number": row["po_number"],
                    "supplier_id": row["supplier_id"],
                    "total_inr": row["total_inr"],
                    "created_at": row["created_at"],
                    "csv_url": f"/api/plan/{row['plan_id']}/orders/{row['po_number']}/csv",
                    "pdf_url": f"/api/plan/{row['plan_id']}/orders/{row['po_number']}/pdf",
                }
                for row in rows
            ],
            "simulation_status": SIMULATION_STAMP,
            "simulation_notice": SIMULATION_NOTICE,
        }

    @app.get("/api/deliveries")
    def api_deliveries(dataset_dir: str | None = Query(default=None)) -> dict[str, Any]:
        resolved_dir: str | None = None
        product_names: dict[str, str] = {}
        if dataset_dir is not None and dataset_dir.strip():
            resolved_path = _resolve_allowed_dataset_dir(dataset_dir, allowed_roots)
            resolved_dir = str(resolved_path)
            try:
                ds = load_dataset(resolved_path)
                product_names = {p.product_id: p.name for p in ds.products}
            except DataValidationError:
                product_names = {}
        active_db = _active_db()
        incoming = query_incoming_po_stock(dataset_dir=resolved_dir, db_path=active_db)
        received = query_received_deliveries(dataset_dir=resolved_dir, db_path=active_db)
        for row in incoming:
            row["product_name"] = product_names.get(str(row["product_id"]), str(row["product_id"]))
        for row in received:
            row["product_name"] = product_names.get(str(row["product_id"]), str(row["product_id"]))
        return {
            "incoming": incoming,
            "received": received,
            "simulation_notice": SIMULATION_NOTICE,
        }

    @app.post("/api/deliveries/receive")
    def api_receive_delivery(req: ReceiveDeliveryRequest) -> dict[str, Any]:
        clean_id = _validate_id(req.plan_id, "plan_id")
        clean_pid = _validate_product_id(req.product_id)
        try:
            record = mark_delivery_received(
                plan_id=clean_id,
                product_id=clean_pid,
                supplier_id=req.supplier_id.strip(),
                received_qty=req.received_qty,
                actual_arrival_date=req.actual_arrival_date,
                expiry_date=req.expiry_date,
                user=req.user,
                audit_log_path=audit_path,
                db_path=_active_db(),
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {
            "delivery": record,
            "simulation_notice": SIMULATION_NOTICE,
        }

    @app.post("/api/plan/{plan_id}/override")
    def api_override_plan(plan_id: str, req: OverridePlanRequest) -> dict[str, Any]:
        clean_id = _validate_id(plan_id, "plan_id")
        try:
            edited = apply_edits(
                clean_id,
                req.edits,
                req.user,
                plans_dir=plans_root,
                audit_log_path=audit_path,
                db_path=_active_db(),
                llm_client=llm_client,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=f"Plan not found: {clean_id}") from exc
        except (InvalidStatusTransitionError, StaleDataError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        return {
            "plan": edited.model_dump(mode="json"),
            "presentation": build_plan_presentation(edited),
            "simulation_notice": SIMULATION_NOTICE,
        }

    @app.post("/api/plan/{plan_id}/approve")
    def api_approve_plan(plan_id: str, req: ApprovePlanRequest) -> dict[str, Any]:
        clean_id = _validate_id(plan_id, "plan_id")
        try:
            approved = approve_plan(
                clean_id,
                req.user,
                req.note,
                plans_dir=plans_root,
                orders_dir=orders_root,
                audit_log_path=audit_path,
                db_path=_active_db(),
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=f"Plan not found: {clean_id}") from exc
        except (InvalidStatusTransitionError, StaleDataError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        return {
            "plan": approved.model_dump(mode="json"),
            "presentation": build_plan_presentation(approved),
            "simulation_notice": SIMULATION_NOTICE,
        }

    @app.post("/api/plan/{plan_id}/reject")
    def api_reject_plan(plan_id: str, req: RejectPlanRequest) -> dict[str, Any]:
        clean_id = _validate_id(plan_id, "plan_id")
        try:
            rejected = reject_plan(
                clean_id,
                req.user,
                req.reason,
                plans_dir=plans_root,
                audit_log_path=audit_path,
                db_path=_active_db(),
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=f"Plan not found: {clean_id}") from exc
        except InvalidStatusTransitionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        return {
            "plan": rejected.model_dump(mode="json"),
            "presentation": build_plan_presentation(rejected),
            "simulation_notice": SIMULATION_NOTICE,
        }

    @app.get("/api/plan/{plan_id}/orders")
    def api_plan_orders(plan_id: str) -> dict[str, Any]:
        clean_id = _validate_id(plan_id, "plan_id")
        active_db = _active_db()
        try:
            plan = load_plan(clean_id, plans_dir=plans_root, db_path=active_db)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=f"Plan not found: {clean_id}") from exc

        if plan.status != "approved":
            raise HTTPException(
                status_code=409,
                detail=f"Orders require an 'approved' plan (current status='{plan.status}'). {SIMULATION_NOTICE}.",
            )

        existing = query_orders(clean_id, db_path=active_db)
        if not existing:
            batch = prepare_orders(plan, orders_root)
            existing = [{"po_number": po.po_number, "supplier_id": po.supplier_id,
                         "total_inr": po.total_inr, "created_at": plan.approved_at.isoformat() if plan.approved_at else plan.created_at.isoformat()}
                        for po in batch.purchase_orders]
        grand_total = round(sum(float(row["total_inr"]) for row in existing), 2)

        return {
            "plan_id": clean_id,
            "simulation_status": SIMULATION_STAMP,
            "simulation_notice": SIMULATION_NOTICE,
            "orders": [
                {
                    "po_number": row["po_number"],
                    "supplier_id": row["supplier_id"],
                    "total_inr": row["total_inr"],
                    "created_at": row["created_at"],
                    "csv_url": f"/api/plan/{clean_id}/orders/{row['po_number']}/csv",
                    "pdf_url": f"/api/plan/{clean_id}/orders/{row['po_number']}/pdf",
                }
                for row in existing
            ],
            "grand_total_inr": grand_total,
        }

    @app.get("/api/plan/{plan_id}/orders/{po_number}/{fmt}")
    def api_download_order(
        plan_id: str,
        po_number: str,
        fmt: Literal["csv", "pdf"],
    ) -> Response:
        clean_id = _validate_id(plan_id, "plan_id")
        clean_po = _validate_id(po_number, "po_number")
        active_db = _active_db()

        try:
            plan = load_plan(clean_id, plans_dir=plans_root, db_path=active_db)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=f"Plan not found: {clean_id}") from exc

        if plan.status != "approved":
            raise HTTPException(
                status_code=409,
                detail=f"Orders require an 'approved' plan (current status='{plan.status}')",
            )

        batch = prepare_orders(plan, orders_root)
        po = next((item for item in batch.purchase_orders if item.po_number == clean_po), None)
        if po is None:
            raise HTTPException(status_code=404, detail="Order not found")
        return Response(
            content=render_order_bytes(po, fmt),
            media_type="text/csv" if fmt == "csv" else "application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{clean_po}.{fmt}"'},
        )

    _MIME_OVERRIDES = {
        ".html": "text/html; charset=utf-8",
        ".js": "application/javascript; charset=utf-8",
        ".mjs": "application/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".svg": "image/svg+xml",
        ".json": "application/json; charset=utf-8",
    }

    def _serve_frontend_asset(request: Request, asset_path: str) -> FileResponse:
        req_path = request.url.path
        if req_path == "/api" or req_path.startswith("/api/"):
            allowed: set[str] = set()
            for route in app.routes:
                r_path = getattr(route, "path", "")
                if r_path.startswith("/api/") and getattr(route, "path_regex", None):
                    if route.path_regex.match(req_path):
                        allowed.update(getattr(route, "methods", set()) or set())
            if allowed:
                raise HTTPException(
                    status_code=405,
                    detail="Method Not Allowed",
                    headers={"Allow": ", ".join(sorted(allowed))},
                )
            raise HTTPException(status_code=404, detail="Not Found")

        raw_path = request.scope.get("raw_path", b"").decode("latin-1", errors="ignore")
        lowered_raw = raw_path.lower()
        if any(
            bad in lowered_raw
            for bad in ("..", "%2e%2e", "\\", "%5c", "\x00", "%00")
        ):
            raise HTTPException(status_code=403, detail="Invalid asset path")

        if (
            "\x00" in asset_path
            or "\\" in asset_path
            or asset_path.startswith("/")
            or ".." in PurePosixPath(asset_path).parts
        ):
            raise HTTPException(status_code=403, detail="Invalid asset path")

        if not frontend_root.is_dir():
            raise HTTPException(status_code=404, detail="Frontend directory not found")

        frontend_base = frontend_root.resolve()
        rel = "index.html" if asset_path in ("", "/") else asset_path
        target = (frontend_base / rel).resolve()
        if not _is_within(target, frontend_base):
            raise HTTPException(status_code=403, detail="Invalid asset path")

        if target.is_dir():
            idx = (target / "index.html").resolve()
            if _is_within(idx, frontend_base) and idx.is_file():
                target = idx
            else:
                raise HTTPException(status_code=404, detail="Asset not found")

        if not target.is_file():
            raise HTTPException(status_code=404, detail=f"Asset '{rel}' not found")

        media_type = (
            _MIME_OVERRIDES.get(target.suffix.lower())
            or mimetypes.guess_type(str(target))[0]
            or "application/octet-stream"
        )
        return FileResponse(path=str(target), media_type=media_type)

    @app.api_route("/", methods=["GET", "HEAD"])
    def serve_frontend_root(request: Request) -> FileResponse:
        return _serve_frontend_asset(request, "index.html")

    @app.get("/favicon.ico")
    def serve_favicon() -> Response:
        return Response(status_code=204)

    @app.api_route("/{asset_path:path}", methods=["GET", "HEAD"])
    def serve_frontend_any(request: Request, asset_path: str) -> FileResponse:
        return _serve_frontend_asset(request, asset_path)

    return app


app = create_app()


def main(argv: list[str] | None = None) -> int:
    """Launch the Cocytus FastAPI server serving /api/* and ./frontend/."""
    parser = argparse.ArgumentParser(description="Run Cocytus FastAPI backend and UI server.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--open", action="store_true", help="Open browser after startup.")
    args = parser.parse_args(argv)

    if args.host not in {"127.0.0.1", "localhost", "::1"}:
        parser.error("Cocytus is local-only; use a loopback host")
    url = f"http://{args.host}:{args.port}/"
    print(f"Serving Cocytus at {url} ({SIMULATION_NOTICE})")
    if args.open:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
