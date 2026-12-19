"""Audit logger: SQLite `audit` table is the canonical source of truth; `logs/audit.jsonl` is an optional append-only export."""

from __future__ import annotations

import hashlib
import json
import os
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import BaseModel

from cocytus.db import insert_audit, insert_audit_batch, resolve_db_path

DEFAULT_AUDIT_LOG_PATH = Path("logs") / "audit.jsonl"
MAX_AUDIT_LOG_BYTES = 5 * 1024 * 1024  # 5 MB
_RUN_ID: ContextVar[str | None] = ContextVar('run_id', default=None)
_RUN_DB: ContextVar[Path | None] = ContextVar('run_db', default=None)


@contextmanager
def run_audit_context(run_id: str, db_path: Path):
    run_token = _RUN_ID.set(run_id)
    db_token = _RUN_DB.set(db_path)
    try:
        yield
    finally:
        _RUN_ID.reset(run_token)
        _RUN_DB.reset(db_token)


def truncate_result(value: Any, max_chars: int = 400) -> str:
    """Serialize a tool result to a bounded string for optional payload inspection."""
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 3] + "..."


def _summarize_payload(serialized: dict[str, Any] | Any) -> dict[str, Any]:
    raw_json = json.dumps(serialized, sort_keys=True, default=str)
    digest = hashlib.sha256(raw_json.encode("utf-8")).hexdigest()[:16]
    if not isinstance(serialized, dict):
        return {"hash": digest}

    counts: dict[str, int] = {}
    for key in (
        "needs",
        "sourcing",
        "lines",
        "cards",
        "line_items",
        "unmet_needs",
        "negotiation_log",
        "flags",
        "ladder",
        "rejected",
    ):
        val = serialized.get(key)
        if isinstance(val, list):
            counts[key] = len(val)

    summary: dict[str, Any] = {"hash": digest, "counts": counts}
    if "status" in serialized:
        summary["status"] = serialized["status"]
    if "total_spent_inr" in serialized:
        summary["total_spent_inr"] = serialized["total_spent_inr"]
    if "fallback_used" in serialized:
        summary["fallback_used"] = serialized["fallback_used"]
    return summary


def _rotate_if_needed(path: Path, max_bytes: int = MAX_AUDIT_LOG_BYTES) -> None:
    if not path.is_file():
        return
    if path.stat().st_size < max_bytes:
        return
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    rotated = path.with_name(f"{path.stem}.{stamp}{path.suffix}")
    counter = 1
    while rotated.exists():
        rotated = path.with_name(f"{path.stem}.{stamp}.{counter}{path.suffix}")
        counter += 1
    path.rename(rotated)


def _resolve_audit_db(
    log_path: Path,
    db_path: str | Path | None = None,
) -> Path:
    if db_path is not None:
        return resolve_db_path(db_path)
    if _RUN_DB.get() is not None:
        return _RUN_DB.get()
    if (os.environ.get("COCYTUS_DB") or os.environ.get("CLINIC_DB") or "").strip():
        return resolve_db_path(None)
    if log_path == DEFAULT_AUDIT_LOG_PATH:
        return resolve_db_path(None)
    return log_path.parent / "cocytus.db"


def write_audit_entry(
    *,
    agent_name: str,
    tool_calls: list[dict[str, Any]],
    final_report: BaseModel | dict[str, Any],
    retries_used: int,
    fallback_used: bool,
    turns_used: int = 0,
    user: str = "system",
    action: str = "agent_run",
    plan_id: str | None = None,
    details: dict[str, Any] | None = None,
    log_path: str | Path = DEFAULT_AUDIT_LOG_PATH,
    db_path: str | Path | None = None,
) -> Path:
    """Append a compact summary line to audit.jsonl and persist to the SQLite audit table."""
    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    _rotate_if_needed(path)

    run_id = _RUN_ID.get() or str(uuid4())
    serialized_report = (
        final_report.model_dump(mode="json")
        if isinstance(final_report, BaseModel)
        else final_report
    )
    resolved_plan_id = plan_id
    if resolved_plan_id is None and isinstance(serialized_report, dict):
        raw_id = serialized_report.get("plan_id")
        if isinstance(raw_id, str):
            resolved_plan_id = raw_id

    compact_tools = [
        {"name": tc["name"], "args": tc.get("args", {})} for tc in tool_calls
    ]

    entry_details = dict(details or {})
    if (os.environ.get("COCYTUS_AUDIT_FULL") or os.environ.get("CLINIC_AUDIT_FULL")) == "1":
        payloads_dir = path.parent / "payloads"
        payloads_dir.mkdir(parents=True, exist_ok=True)
        payload_file = payloads_dir / f"{uuid4()}.json"
        payload_file.write_text(
            json.dumps(
                {"tool_calls": tool_calls, "final_report": serialized_report},
                indent=2,
                default=str,
            ),
            encoding="utf-8",
        )
        entry_details["payload_file"] = str(payload_file)

    entry = {
        "run_id": run_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "user": user,
        "action": action,
        "plan_id": resolved_plan_id,
        "agent_name": agent_name,
        "turns_used": turns_used,
        "tool_calls": compact_tools,
        "final_report": _summarize_payload(serialized_report),
        "retries_used": retries_used,
        "fallback_used": fallback_used,
        "details": entry_details,
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, default=str) + "\n")

    insert_audit(
        ts=entry["timestamp"],
        event=action,
        plan_id=resolved_plan_id,
        actor=user,
        payload=entry,
        db_path=_resolve_audit_db(path, db_path),
    )
    return path


def write_audit_entries_batch(
    *,
    agent_name: str,
    reports: list[BaseModel | dict[str, Any]],
    retries_used: int = 0,
    fallback_used: bool = False,
    turns_used: int = 0,
    user: str = "system",
    action: str = "agent_run",
    details_list: list[dict[str, Any]] | None = None,
    log_path: str | Path = DEFAULT_AUDIT_LOG_PATH,
    db_path: str | Path | None = None,
) -> Path:
    """Append multiple audit entries in a single file write and single SQLite transaction."""
    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    _rotate_if_needed(path)
    if not reports:
        return path

    now_iso = datetime.now(timezone.utc).isoformat()
    lines: list[str] = []
    db_rows: list[tuple[str, str, str | None, str, dict[str, Any]]] = []
    for idx, report in enumerate(reports):
        serialized = report.model_dump(mode="json") if isinstance(report, BaseModel) else report
        raw_id = serialized.get("plan_id") if isinstance(serialized, dict) else None
        resolved_plan_id = raw_id if isinstance(raw_id, str) else None
        det = dict(details_list[idx]) if details_list and idx < len(details_list) else {}
        entry = {
            "run_id": _RUN_ID.get() or str(uuid4()),
            "timestamp": now_iso,
            "user": user,
            "action": action,
            "plan_id": resolved_plan_id,
            "agent_name": agent_name,
            "turns_used": turns_used,
            "tool_calls": [],
            "final_report": _summarize_payload(serialized),
            "retries_used": retries_used,
            "fallback_used": fallback_used,
            "details": det,
        }
        lines.append(json.dumps(entry, default=str) + "\n")
        db_rows.append((now_iso, action, resolved_plan_id, user, entry))

    with path.open("a", encoding="utf-8") as handle:
        handle.writelines(lines)

    insert_audit_batch(db_rows, db_path=_resolve_audit_db(path, db_path))
    return path


def write_service_audit_entry(
    *,
    action: str,
    user: str,
    plan_id: str | None,
    details: dict[str, Any] | None = None,
    log_path: str | Path = DEFAULT_AUDIT_LOG_PATH,
    db_path: str | Path | None = None,
) -> Path:
    """Append a user/workflow service action entry to logs/audit.jsonl and SQLite audit."""
    return write_audit_entry(
        agent_name="service",
        tool_calls=[],
        final_report={},
        retries_used=0,
        fallback_used=False,
        turns_used=0,
        user=user,
        action=action,
        plan_id=plan_id,
        details=details or {},
        log_path=log_path,
        db_path=db_path,
    )


def read_audit_entries(
    log_path: str | Path = DEFAULT_AUDIT_LOG_PATH,
    *,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Read and parse JSONL audit entries (optionally only the last `limit` lines)."""
    path = Path(log_path)
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8") as handle:
        if limit is not None and limit > 0:
            raw_lines = list(deque((ln for ln in handle if ln.strip()), maxlen=limit))
        else:
            raw_lines = [ln for ln in handle if ln.strip()]
    return [json.loads(line.strip()) for line in raw_lines]
