"""Single-process SQLite job queue; the database owns state transitions."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from cocytus.audit import run_audit_context, write_service_audit_entry
from cocytus.budget.engine import SOLVER_TIME_LIMIT_SECONDS
from cocytus.coordinator.plan import SupplyPlan
from cocytus.db import _connect, _read_only, _upsert_plan_conn
from cocytus.loader import compute_dataset_hash


@dataclass(frozen=True)
class SolveResult:
    plan: SupplyPlan
    cache_key: str | None = None
    cache_hit: bool = False
    explanation: str | None = None


class IdempotencyConflict(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def enqueue_job(db_path: Path, payload: dict, idempotency_key: str | None = None) -> dict:
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    with _connect(db_path) as conn:
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        if idempotency_key is not None:
            row = conn.execute("SELECT * FROM solve_jobs WHERE idempotency_key = ?", (idempotency_key,)).fetchone()
            if row is not None:
                if row["payload_json"] != serialized:
                    raise IdempotencyConflict("Idempotency key already used with different parameters")
                return dict(row)
        job_id = uuid4().hex
        now = _now()
        conn.execute(
            """INSERT INTO solve_jobs (job_id,idempotency_key,payload_json,status,created_at,updated_at)
               VALUES (?,?,?,'queued',?,?)""",
            (job_id, idempotency_key, serialized, now, now),
        )
        return dict(conn.execute("SELECT * FROM solve_jobs WHERE job_id = ?", (job_id,)).fetchone())


def get_job(db_path: Path, job_id: str) -> dict | None:
    with _read_only(db_path) as conn:
        row = conn.execute("SELECT * FROM solve_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return dict(row) if row is not None else None


def public_job(row: dict) -> dict:
    return {key: row[key] for key in ("job_id", "status", "plan_id", "error", "explanation", "created_at", "updated_at", "cache_hit")}


def recover_interrupted_jobs(db_path: Path) -> None:
    """A restarted single worker cannot resume a native solve; mark interrupted work failed."""
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE solve_jobs SET status='failed',error=?,updated_at=? WHERE status='running'",
            ("Worker restarted before completion. Submit a new job to retry.", _now()),
        )


def claim_job(db_path: Path) -> dict | None:
    with _connect(db_path) as conn:
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM solve_jobs WHERE status='queued' ORDER BY created_at,job_id LIMIT 1").fetchone()
        if row is None:
            return None
        conn.execute("UPDATE solve_jobs SET status='running',updated_at=? WHERE job_id=?", (_now(), row["job_id"]))
        return dict(row)


def finish_job(db_path: Path, job_id: str, status: str, *, plan: SupplyPlan | None = None,
               error: str | None = None, explanation: str | None = None,
               cache_key: str | None = None, cache_hit: bool = False) -> None:
    with _connect(db_path) as conn:
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT status FROM solve_jobs WHERE job_id=?", (job_id,)).fetchone()
        if row is None or row["status"] != "running":
            return
        if status == "done" and plan is not None:
            if cache_hit:
                current = conn.execute("SELECT status FROM plans WHERE plan_id=? ORDER BY version DESC LIMIT 1", (plan.plan_id,)).fetchone()
                if current is None or current["status"] != "pending_approval":
                    raise ValueError("Cached plan changed; submit a fresh job.")
            else:
                _upsert_plan_conn(conn, plan)
                if cache_key:
                    conn.execute("INSERT OR REPLACE INTO solve_cache VALUES (?,?)", (cache_key, plan.plan_id))
        conn.execute(
            "UPDATE solve_jobs SET status=?,plan_id=?,error=?,explanation=?,cache_hit=?,updated_at=? WHERE job_id=?",
            (status, plan.plan_id if status == "done" and plan else None, error, explanation, int(cache_hit), _now(), job_id),
        )


class JobWorker:
    def __init__(self, db_path: Path, audit_path: Path, execute: Callable[[dict], SupplyPlan | SolveResult],
                 timeout_seconds: float = SOLVER_TIME_LIMIT_SECONDS):
        self.db_path = db_path
        self.audit_path = audit_path
        self.execute = execute
        self.timeout_seconds = timeout_seconds
        self.stop_event = threading.Event()
        self.wake = threading.Event()
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        recover_interrupted_jobs(self.db_path)
        self.thread = threading.Thread(target=self._loop, name="cocytus-solve-worker", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        self.wake.set()
        if self.thread:
            self.thread.join(timeout=self.timeout_seconds + 2)

    def _loop(self) -> None:
        while not self.stop_event.is_set():
            self.wake.clear()
            if not self.process_one():
                self.wake.wait(0.25)

    def process_one(self) -> bool:
        job = claim_job(self.db_path)
        if job is None:
            return False
        job_id = job["job_id"]
        start = time.monotonic()
        with run_audit_context(job_id, self.db_path):
            try:
                payload = json.loads(job["payload_json"])
                if compute_dataset_hash(payload["dataset_dir"]) != payload["dataset_hash"]:
                    raise ValueError("Dataset changed after submission; submit a fresh job.")
                result = self.execute(payload)
                if isinstance(result, SupplyPlan):
                    result = SolveResult(result)
                plan = result.plan
                optimization = plan.budget_plan.optimization
                for stage in ([] if result.cache_hit else optimization.stage_results):
                    write_service_audit_entry(action="solver_stage", user="worker", plan_id=plan.plan_id,
                        details=stage.model_dump(mode="json"), log_path=self.audit_path, db_path=self.db_path)
                if time.monotonic() - start >= self.timeout_seconds or any(s.timed_out for s in optimization.stage_results):
                    finish_job(self.db_path, job_id, "timed_out", error="Solve exceeded the time limit.")
                elif optimization.solver_status not in {"optimal", "feasible-with-gap"}:
                    finish_job(self.db_path, job_id, "failed", error=optimization.solver_status_note)
                else:
                    if compute_dataset_hash(payload["dataset_dir"]) != payload["dataset_hash"]:
                        raise ValueError("Dataset changed during solve; submit a fresh job.")
                    finish_job(self.db_path, job_id, "done", plan=plan, cache_key=result.cache_key,
                               cache_hit=result.cache_hit, explanation=result.explanation)
            except Exception as exc:
                timed_out = time.monotonic() - start >= self.timeout_seconds
                finish_job(self.db_path, job_id, "timed_out" if timed_out else "failed",
                           error="Solve exceeded the time limit." if timed_out else str(exc)[:500] or "Solve failed.")
        return True
