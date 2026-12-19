"""SQLite persistence layer (stdlib sqlite3) for plans, audit log, and simulated orders."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator

if TYPE_CHECKING:
    from cocytus.coordinator.plan import SupplyPlan
    from cocytus.orders import GeneratedOrderBatch

DEFAULT_DB_PATH = Path("runtime") / "cocytus.db"

_SCHEMA_SQL = (
    """
    CREATE TABLE IF NOT EXISTS solve_jobs (
        job_id TEXT PRIMARY KEY,
        idempotency_key TEXT UNIQUE,
        payload_json TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('queued','running','done','failed','timed_out')),
        plan_id TEXT,
        error TEXT,
        explanation TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS solve_cache (
        cache_key TEXT PRIMARY KEY,
        plan_id TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS plans (
        plan_id TEXT NOT NULL,
        version INTEGER NOT NULL,
        parent_plan_id TEXT,
        status TEXT NOT NULL,
        dataset_dir TEXT NOT NULL,
        dataset_hash TEXT NOT NULL,
        budget_inr REAL NOT NULL,
        created_at TEXT NOT NULL,
        plan_json TEXT NOT NULL,
        PRIMARY KEY (plan_id, version)
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_plans_created ON plans(created_at DESC, version DESC);
    """,
    """
    CREATE TABLE IF NOT EXISTS audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL,
        event TEXT NOT NULL,
        plan_id TEXT,
        actor TEXT NOT NULL,
        payload_json TEXT NOT NULL
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_audit_plan ON audit(plan_id, id DESC);
    """,
    """
    CREATE TABLE IF NOT EXISTS orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        plan_id TEXT NOT NULL,
        po_number TEXT NOT NULL,
        supplier_id TEXT NOT NULL,
        total_inr REAL NOT NULL,
        csv_path TEXT NOT NULL,
        pdf_path TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE (plan_id, po_number)
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_orders_plan ON orders(plan_id, po_number);
    """,
    """
    CREATE TABLE IF NOT EXISTS monthly_budget_policy (
        dataset_dir TEXT NOT NULL, month TEXT NOT NULL,
        cap_cents INTEGER NOT NULL CHECK (cap_cents >= 0),
        external_committed_cents INTEGER NOT NULL CHECK (external_committed_cents >= 0),
        PRIMARY KEY (dataset_dir, month)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS monthly_ledger (
        dataset_dir TEXT NOT NULL,
        month TEXT NOT NULL,
        allocated_budget_inr REAL NOT NULL,
        committed_budget_inr REAL NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (dataset_dir, month)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS committed_plans (
        plan_id TEXT PRIMARY KEY,
        dataset_dir TEXT NOT NULL,
        month TEXT NOT NULL,
        spent_inr REAL NOT NULL,
        committed_at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS incoming_po_stock (
        plan_id TEXT NOT NULL,
        po_number TEXT NOT NULL,
        dataset_dir TEXT NOT NULL DEFAULT '',
        product_id TEXT NOT NULL,
        supplier_id TEXT NOT NULL,
        qty INTEGER NOT NULL,
        arrival_date TEXT NOT NULL,
        PRIMARY KEY (plan_id, product_id, supplier_id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS received_deliveries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        plan_id TEXT NOT NULL,
        po_number TEXT NOT NULL,
        dataset_dir TEXT NOT NULL DEFAULT '',
        product_id TEXT NOT NULL,
        supplier_id TEXT NOT NULL,
        ordered_qty INTEGER NOT NULL,
        received_qty INTEGER NOT NULL,
        expected_arrival_date TEXT NOT NULL,
        actual_arrival_date TEXT NOT NULL,
        on_time INTEGER NOT NULL,
        received_by TEXT NOT NULL,
        received_at TEXT NOT NULL,
        UNIQUE (plan_id, product_id, supplier_id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS receipt_batches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        plan_id TEXT NOT NULL, po_number TEXT NOT NULL, dataset_dir TEXT NOT NULL,
        product_id TEXT NOT NULL, supplier_id TEXT NOT NULL,
        ordered_qty INTEGER NOT NULL, received_qty INTEGER NOT NULL CHECK (received_qty > 0),
        remaining_qty INTEGER NOT NULL CHECK (remaining_qty >= 0),
        expected_arrival_date TEXT NOT NULL, actual_arrival_date TEXT NOT NULL,
        expiry_date TEXT NOT NULL, on_time INTEGER NOT NULL, received_by TEXT NOT NULL,
        received_at TEXT NOT NULL
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_receipt_dataset ON receipt_batches(dataset_dir, actual_arrival_date)",
)


def resolve_db_path(db_path: str | Path | None = None) -> Path:
    """Resolve the active SQLite database path (explicit > COCYTUS_DB / CLINIC_DB env > runtime/cocytus.db)."""
    if db_path is not None:
        return Path(db_path)
    env_path = (os.environ.get("COCYTUS_DB") or os.environ.get("CLINIC_DB") or "").strip()
    if env_path:
        return Path(env_path)
    return DEFAULT_DB_PATH


def _ensure_schema(conn: sqlite3.Connection) -> None:
    for stmt in _SCHEMA_SQL:
        conn.execute(stmt)
    if "cache_hit" not in {row["name"] for row in conn.execute("PRAGMA table_info(solve_jobs)")}:
        conn.execute("ALTER TABLE solve_jobs ADD COLUMN cache_hit INTEGER NOT NULL DEFAULT 0")
    cols = {
        str(row["name"])
        for row in conn.execute("PRAGMA table_info(incoming_po_stock)").fetchall()
    }
    if "dataset_dir" not in cols:
        conn.execute(
            "ALTER TABLE incoming_po_stock ADD COLUMN dataset_dir TEXT NOT NULL DEFAULT ''"
        )
        conn.execute(
            """
            UPDATE incoming_po_stock
            SET dataset_dir = COALESCE(
                (SELECT cp.dataset_dir FROM committed_plans cp WHERE cp.plan_id = incoming_po_stock.plan_id),
                ''
            )
            WHERE dataset_dir = ''
            """
        )

    conn.execute("CREATE INDEX IF NOT EXISTS idx_incoming_dataset_arrival ON incoming_po_stock(dataset_dir, arrival_date, po_number)")


@contextmanager
def _connect(db_path: str | Path | None = None) -> Iterator[sqlite3.Connection]:
    path = resolve_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        _ensure_schema(conn)
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def _read_only(db_path: str | Path | None = None) -> Iterator[sqlite3.Connection]:
    path = resolve_db_path(db_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Database not initialized: {path}")
    conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def database_ready(db_path: str | Path | None = None) -> bool:
    try:
        with _read_only(db_path) as conn:
            conn.execute("SELECT 1 FROM plans LIMIT 1").fetchone()
        return True
    except (OSError, sqlite3.Error):
        return False


def init_db(db_path: str | Path | None = None) -> Path:
    """Create database file and all required tables if they do not exist."""
    resolved = resolve_db_path(db_path)
    with _connect(resolved):
        pass
    return resolved


def _upsert_plan_conn(conn: sqlite3.Connection, plan: SupplyPlan) -> None:
    conn.execute(
        """
        INSERT INTO plans (
            plan_id, version, parent_plan_id, status, dataset_dir,
            dataset_hash, budget_inr, created_at, plan_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(plan_id, version) DO UPDATE SET
            parent_plan_id = excluded.parent_plan_id,
            status = excluded.status,
            dataset_dir = excluded.dataset_dir,
            dataset_hash = excluded.dataset_hash,
            budget_inr = excluded.budget_inr,
            created_at = excluded.created_at,
            plan_json = excluded.plan_json
        """,
        (
            plan.plan_id,
            int(plan.version),
            plan.parent_plan_id,
            plan.status,
            plan.dataset_dir,
            plan.dataset_hash,
            float(plan.config.monthly_budget_inr),
            plan.created_at.isoformat(),
            plan.model_dump_json(),
        ),
    )


def upsert_plan(plan: SupplyPlan, db_path: str | Path | None = None) -> Path:
    """Insert or update a SupplyPlan record in the plans table."""
    resolved = resolve_db_path(db_path)
    with _connect(resolved) as conn:
        _upsert_plan_conn(conn, plan)
    return resolved


def fetch_plan(
    plan_id: str,
    *,
    version: int | None = None,
    db_path: str | Path | None = None,
) -> SupplyPlan:
    """Load a SupplyPlan by plan_id (latest version unless version is specified)."""
    from cocytus.coordinator.plan import SupplyPlan

    with _read_only(db_path) as conn:
        if version is not None:
            row = conn.execute(
                "SELECT plan_json FROM plans WHERE plan_id = ? AND version = ?",
                (plan_id, int(version)),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT plan_json FROM plans WHERE plan_id = ? ORDER BY version DESC LIMIT 1",
                (plan_id,),
            ).fetchone()
    if row is None:
        raise FileNotFoundError(f"Plan not found: {plan_id}")
    return SupplyPlan.model_validate_json(row["plan_json"])


def fetch_all_plans(db_path: str | Path | None = None) -> list[SupplyPlan]:
    """Return all saved SupplyPlans compatible with current schema, sorted newest-first."""
    from pydantic import ValidationError

    from cocytus.coordinator.plan import SupplyPlan

    with _read_only(db_path) as conn:
        rows = conn.execute(
            "SELECT plan_json FROM plans ORDER BY created_at DESC, version DESC, plan_id DESC"
        ).fetchall()
    plans: list[SupplyPlan] = []
    for row in rows:
        try:
            plans.append(SupplyPlan.model_validate_json(row["plan_json"]))
        except ValidationError:
            # Skip incompatible legacy-schema rows from older versions
            continue
    return plans


def insert_audit(
    *,
    ts: str,
    event: str,
    plan_id: str | None,
    actor: str,
    payload: dict[str, Any] | str,
    db_path: str | Path | None = None,
) -> int:
    """Insert an audit row using parameterized SQL and return its row id."""
    payload_json = payload if isinstance(payload, str) else json.dumps(payload, default=str)
    with _connect(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO audit (ts, event, plan_id, actor, payload_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            (ts, event, plan_id, actor, payload_json),
        )
        return int(cur.lastrowid or 0)


def insert_audit_batch(
    rows: list[tuple[str, str, str | None, str, dict[str, Any] | str]],
    db_path: str | Path | None = None,
) -> None:
    """Insert multiple audit rows inside a single SQLite transaction."""
    if not rows:
        return
    params = [
        (
            ts,
            event,
            plan_id,
            actor,
            payload if isinstance(payload, str) else json.dumps(payload, default=str),
        )
        for ts, event, plan_id, actor, payload in rows
    ]
    with _connect(db_path) as conn:
        conn.executemany(
            """
            INSERT INTO audit (ts, event, plan_id, actor, payload_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            params,
        )


def claim_plan_for_approval(
    plan_id: str,
    version: int,
    db_path: str | Path | None = None,
) -> tuple[bool, str | None]:
    """Atomically claim a pending/edited plan for approval using BEGIN IMMEDIATE.

    Returns (True, prior_status) if claimed, or (False, current_status) if already
    claimed or in another state.
    """
    resolved = resolve_db_path(db_path)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(resolved), timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        _ensure_schema(conn)
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT status FROM plans WHERE plan_id = ? AND version = ?",
            (plan_id, int(version)),
        ).fetchone()
        if row is None:
            conn.execute("ROLLBACK")
            return (False, None)
        cur_status = str(row["status"])
        if cur_status not in ("pending_approval", "edited"):
            conn.execute("ROLLBACK")
            return (False, cur_status)
        conn.execute(
            "UPDATE plans SET status = 'approving' WHERE plan_id = ? AND version = ? AND status = ?",
            (plan_id, int(version), cur_status),
        )
        conn.execute("COMMIT")
        return (True, cur_status)
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()


def supersede_and_save_plan(
    parent_plan_id: str,
    parent_version: int,
    edited_plan: SupplyPlan,
    db_path: str | Path | None = None,
) -> tuple[bool, str | None]:
    """Atomically mark parent plan as superseded and insert the new edited SupplyPlan.

    Returns (True, prior_status) on success, or (False, current_status) if the parent
    plan is not in an editable state ('pending_approval' or 'edited').
    """
    from cocytus.coordinator.plan import SupplyPlan as _SupplyPlan

    resolved = resolve_db_path(db_path)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(resolved), timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        _ensure_schema(conn)
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT status, plan_json FROM plans WHERE plan_id = ? AND version = ?",
            (parent_plan_id, int(parent_version)),
        ).fetchone()
        if row is None:
            conn.execute("ROLLBACK")
            return (False, None)
        cur_status = str(row["status"])
        if cur_status not in ("pending_approval", "edited"):
            conn.execute("ROLLBACK")
            return (False, cur_status)
        parent_obj = _SupplyPlan.model_validate_json(row["plan_json"]).model_copy(
            update={"status": "superseded"}
        )
        conn.execute(
            "UPDATE plans SET status = 'superseded', plan_json = ? WHERE plan_id = ? AND version = ?",
            (parent_obj.model_dump_json(), parent_plan_id, int(parent_version)),
        )
        conn.execute(
            """
            INSERT INTO plans (
                plan_id, version, parent_plan_id, status, dataset_dir,
                dataset_hash, budget_inr, created_at, plan_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(plan_id, version) DO UPDATE SET
                parent_plan_id = excluded.parent_plan_id,
                status = excluded.status,
                dataset_dir = excluded.dataset_dir,
                dataset_hash = excluded.dataset_hash,
                budget_inr = excluded.budget_inr,
                created_at = excluded.created_at,
                plan_json = excluded.plan_json
            """,
            (
                edited_plan.plan_id,
                int(edited_plan.version),
                edited_plan.parent_plan_id,
                edited_plan.status,
                edited_plan.dataset_dir,
                edited_plan.dataset_hash,
                float(edited_plan.config.monthly_budget_inr),
                edited_plan.created_at.isoformat(),
                edited_plan.model_dump_json(),
            ),
        )
        conn.execute("COMMIT")
        return (True, cur_status)
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()


def query_audit(
    *,
    plan_id: str | None = None,
    limit: int | None = None,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Query audit rows ordered oldest-to-newest (or newest `limit` rows if limit is set)."""
    with _read_only(db_path) as conn:
        if plan_id is not None and limit is not None and limit > 0:
            rows = conn.execute(
                """
                SELECT id, ts, event, plan_id, actor, payload_json
                FROM (
                    SELECT id, ts, event, plan_id, actor, payload_json
                    FROM audit
                    WHERE plan_id = ?
                    ORDER BY id DESC
                    LIMIT ?
                )
                ORDER BY id ASC
                """,
                (plan_id, int(limit)),
            ).fetchall()
        elif plan_id is not None:
            rows = conn.execute(
                """
                SELECT id, ts, event, plan_id, actor, payload_json
                FROM audit
                WHERE plan_id = ?
                ORDER BY id ASC
                """,
                (plan_id,),
            ).fetchall()
        elif limit is not None and limit > 0:
            rows = conn.execute(
                """
                SELECT id, ts, event, plan_id, actor, payload_json
                FROM (
                    SELECT id, ts, event, plan_id, actor, payload_json
                    FROM audit
                    ORDER BY id DESC
                    LIMIT ?
                )
                ORDER BY id ASC
                """,
                (int(limit),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, ts, event, plan_id, actor, payload_json FROM audit ORDER BY id ASC"
            ).fetchall()

    results: list[dict[str, Any]] = []
    for row in rows:
        results.append(
            {
                "id": int(row["id"]),
                "ts": row["ts"],
                "event": row["event"],
                "plan_id": row["plan_id"],
                "actor": row["actor"],
                "payload": json.loads(row["payload_json"]),
            }
        )
    return results


def insert_order_record(
    *,
    plan_id: str,
    po_number: str,
    supplier_id: str,
    total_inr: float,
    csv_path: str,
    pdf_path: str,
    created_at: str,
    db_path: str | Path | None = None,
) -> int:
    """Insert or update a simulated PO row in the orders table."""
    with _connect(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO orders (
                plan_id, po_number, supplier_id, total_inr, csv_path, pdf_path, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(plan_id, po_number) DO UPDATE SET
                supplier_id = excluded.supplier_id,
                total_inr = excluded.total_inr,
                csv_path = excluded.csv_path,
                pdf_path = excluded.pdf_path,
                created_at = excluded.created_at
            """,
            (
                plan_id,
                po_number,
                supplier_id,
                float(total_inr),
                csv_path,
                pdf_path,
                created_at,
            ),
        )
        return int(cur.lastrowid or 0)


def query_orders(
    plan_id: str,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Return all simulated PO records for a plan_id sorted by po_number."""
    with _read_only(db_path) as conn:
        rows = conn.execute(
            """
            SELECT id, plan_id, po_number, supplier_id, total_inr, csv_path, pdf_path, created_at
            FROM orders
            WHERE plan_id = ?
            ORDER BY po_number ASC
            """,
            (plan_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def fetch_order_by_po(
    plan_id: str,
    po_number: str,
    db_path: str | Path | None = None,
) -> dict[str, Any] | None:
    """Return a single simulated PO record for (plan_id, po_number) or None."""
    with _read_only(db_path) as conn:
        row = conn.execute(
            """
            SELECT id, plan_id, po_number, supplier_id, total_inr, csv_path, pdf_path, created_at
            FROM orders
            WHERE plan_id = ? AND po_number = ?
            """,
            (plan_id, po_number),
        ).fetchone()
    return dict(row) if row is not None else None


def delete_orders_for_plan(
    plan_id: str,
    db_path: str | Path | None = None,
) -> None:
    """Remove all order records for a plan_id (used on approval rollback)."""
    with _connect(db_path) as conn:
        conn.execute("DELETE FROM orders WHERE plan_id = ?", (plan_id,))


def query_all_orders(
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Return all simulated PO records across all plans sorted newest-first."""
    with _read_only(db_path) as conn:
        rows = conn.execute(
            """
            SELECT id, plan_id, po_number, supplier_id, total_inr, csv_path, pdf_path, created_at
            FROM orders
            ORDER BY created_at DESC, po_number ASC
            """
        ).fetchall()
    return [dict(row) for row in rows]


def get_monthly_committed(
    dataset_dir: str,
    month: str,
    db_path: str | Path | None = None,
) -> float:
    """Return total committed spend recorded in SQLite for (dataset_dir, month)."""
    norm_dir = str(Path(dataset_dir).resolve())
    with _read_only(db_path) as conn:
        row = conn.execute(
            """
            SELECT COALESCE(SUM(spent_inr), 0.0) AS total_committed
            FROM committed_plans
            WHERE dataset_dir = ? AND month = ?
            """,
            (norm_dir, month),
        ).fetchone()
    return round(float(row["total_committed"] or 0.0), 2) if row else 0.0


def get_monthly_policy(dataset_dir: str, month: str, db_path: str | Path | None = None) -> tuple[float, float] | None:
    with _read_only(db_path) as conn:
        policy = conn.execute("SELECT cap_cents, external_committed_cents FROM monthly_budget_policy WHERE dataset_dir = ? AND month = ?", (str(Path(dataset_dir).resolve()), month)).fetchone()
    return (policy["cap_cents"] / 100, policy["external_committed_cents"] / 100) if policy else None


def ensure_monthly_policy(dataset_dir: str, month: str, cap_inr: float, external_inr: float,
                          db_path: str | Path | None = None) -> tuple[float, float]:
    """Initialize a dataset's policy once, independently of scenario settings."""
    norm_dir = str(Path(dataset_dir).resolve())
    with _connect(db_path) as conn:
        conn.execute(
            """INSERT OR IGNORE INTO monthly_budget_policy
               (dataset_dir, month, cap_cents, external_committed_cents) VALUES (?, ?, ?, ?)""",
            (norm_dir, month, round(cap_inr * 100), round(external_inr * 100)),
        )
        row = conn.execute(
            "SELECT cap_cents, external_committed_cents FROM monthly_budget_policy WHERE dataset_dir = ? AND month = ?",
            (norm_dir, month),
        ).fetchone()
        return row["cap_cents"] / 100, row["external_committed_cents"] / 100


def reserve_approved_plan(
    plan: SupplyPlan,
    batch: GeneratedOrderBatch,
    *,
    policy_cap_inr: float,
    external_committed_inr: float,
    db_path: str | Path | None = None,
) -> None:
    """Commit status, budget, order index and outstanding stock under one SQLite write lock."""
    norm_dir = str(Path(plan.dataset_dir).resolve())
    month = plan.procurement_month
    now = plan.approved_at.isoformat()
    spend_cents = round(plan.budget_plan.total_spent_inr * 100)
    with _connect(db_path) as conn:
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        current = conn.execute(
            "SELECT version, status FROM plans WHERE plan_id = ? ORDER BY version DESC LIMIT 1",
            (plan.plan_id,),
        ).fetchone()
        if current is None or current["version"] != plan.version or current["status"] not in ("pending_approval", "edited"):
            raise ValueError("Plan is no longer eligible for approval")
        conn.execute(
            """INSERT OR IGNORE INTO monthly_budget_policy
               (dataset_dir, month, cap_cents, external_committed_cents) VALUES (?, ?, ?, ?)""",
            (norm_dir, month, round(policy_cap_inr * 100), round(external_committed_inr * 100)),
        )
        policy = conn.execute(
            "SELECT * FROM monthly_budget_policy WHERE dataset_dir = ? AND month = ?", (norm_dir, month)
        ).fetchone()
        committed_cents = int(conn.execute(
            """SELECT COALESCE(SUM(ROUND(spent_inr * 100)), 0)
               FROM committed_plans WHERE dataset_dir = ? AND month = ?""",
            (norm_dir, month),
        ).fetchone()[0])
        if committed_cents + int(policy["external_committed_cents"]) + spend_cents > int(policy["cap_cents"]):
            raise ValueError("Plan spend exceeds remaining monthly budget policy")
        conn.execute(
            "INSERT INTO committed_plans (plan_id, dataset_dir, month, spent_inr, committed_at) VALUES (?, ?, ?, ?, ?)",
            (plan.plan_id, norm_dir, month, spend_cents / 100, now),
        )
        conn.execute(
            """INSERT INTO monthly_ledger VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(dataset_dir, month) DO UPDATE SET allocated_budget_inr=excluded.allocated_budget_inr,
               committed_budget_inr=excluded.committed_budget_inr, updated_at=excluded.updated_at""",
            (norm_dir, month, int(policy["cap_cents"]) / 100, (committed_cents + spend_cents) / 100, now),
        )
        for po in batch.purchase_orders:
            conn.execute(
                """INSERT INTO orders (plan_id, po_number, supplier_id, total_inr, csv_path, pdf_path, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (po.plan_id, po.po_number, po.supplier_id, po.total_inr, po.csv_path, po.pdf_path, now),
            )
            conn.executemany(
                """INSERT INTO incoming_po_stock
                   (plan_id, po_number, dataset_dir, product_id, supplier_id, qty, arrival_date)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                [(po.plan_id, po.po_number, norm_dir, line.product_id, po.supplier_id, line.qty,
                  line.arrival_date.isoformat()) for line in po.lines],
            )
        conn.execute(
            "UPDATE plans SET status = 'approved', plan_json = ? WHERE plan_id = ? AND version = ?",
            (plan.model_dump_json(), plan.plan_id, plan.version),
        )
        conn.execute(
            "INSERT INTO audit (ts, event, plan_id, actor, payload_json) VALUES (?, ?, ?, ?, ?)",
            (now, "approve", plan.plan_id, plan.approved_by or "system",
             json.dumps({"run_id": plan.plan_id, "action": "approve", "plan_id": plan.plan_id, "user": plan.approved_by,
                         "details": {"version": plan.version, "total_spent_inr": spend_cents / 100,
                                     "procurement_month": month}})),
        )


def query_incoming_po_stock(
    dataset_dir: str | None = None,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Return recorded incoming PO stock items (scoped to dataset_dir when provided)."""
    with _read_only(db_path) as conn:
        if dataset_dir is not None:
            norm_dir = str(Path(dataset_dir).resolve())
            rows = conn.execute(
                """
                SELECT plan_id, po_number, dataset_dir, product_id, supplier_id, qty, arrival_date
                FROM incoming_po_stock
                WHERE dataset_dir = ?
                ORDER BY arrival_date ASC, po_number ASC
                """,
                (norm_dir,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT plan_id, po_number, dataset_dir, product_id, supplier_id, qty, arrival_date
                FROM incoming_po_stock
                ORDER BY arrival_date ASC, po_number ASC
                """
            ).fetchall()
    return [dict(row) for row in rows]


def mark_incoming_delivery_received(
    *, plan_id: str, product_id: str, supplier_id: str, received_qty: int,
    actual_arrival_date: str, expiry_date: str, received_by: str, received_at: str,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Append one receipt batch and reduce the outstanding quantity atomically."""
    with _connect(db_path) as conn:
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """SELECT * FROM incoming_po_stock
               WHERE plan_id = ? AND product_id = ? AND supplier_id = ?""",
            (plan_id, product_id, supplier_id),
        ).fetchone()
        if row is None:
            raise FileNotFoundError("Incoming delivery not found or already fully received")
        remaining = int(row["qty"])
        if received_qty <= 0 or received_qty > remaining:
            raise ValueError(f"Received quantity must be between 1 and remaining quantity {remaining}")
        previous = conn.execute(
            """SELECT COALESCE(SUM(received_qty), 0) FROM receipt_batches
               WHERE plan_id = ? AND product_id = ? AND supplier_id = ?""",
            (plan_id, product_id, supplier_id),
        ).fetchone()[0]
        result = {
            "plan_id": plan_id, "po_number": row["po_number"], "dataset_dir": row["dataset_dir"],
            "product_id": product_id, "supplier_id": supplier_id,
            "ordered_qty": remaining + int(previous), "received_qty": received_qty,
            "remaining_qty": remaining - received_qty, "expected_arrival_date": row["arrival_date"],
            "actual_arrival_date": actual_arrival_date, "expiry_date": expiry_date,
            "on_time": actual_arrival_date <= row["arrival_date"], "received_by": received_by,
            "received_at": received_at,
        }
        fields = tuple(result)
        inserted = conn.execute(
            "INSERT INTO receipt_batches (" + ", ".join(fields) + ") VALUES (" +
            ", ".join("?" for _ in fields) + ")",
            tuple(result.values()),
        )
        result["receipt_id"] = inserted.lastrowid
        if result["remaining_qty"]:
            conn.execute(
                "UPDATE incoming_po_stock SET qty = ? WHERE plan_id = ? AND product_id = ? AND supplier_id = ?",
                (result["remaining_qty"], plan_id, product_id, supplier_id),
            )
        else:
            conn.execute(
                "DELETE FROM incoming_po_stock WHERE plan_id = ? AND product_id = ? AND supplier_id = ?",
                (plan_id, product_id, supplier_id),
            )
        return result


def query_received_deliveries(
    dataset_dir: str | None = None,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Return receipt events, including historical entries whose expiry was unknown."""
    fields = """plan_id, po_number, dataset_dir, product_id, supplier_id,
        ordered_qty, received_qty, expected_arrival_date, actual_arrival_date,
        on_time, received_by, received_at"""
    query = (
        f"SELECT {fields}, id AS receipt_id, expiry_date, remaining_qty FROM receipt_batches "
        f"UNION ALL SELECT {fields}, NULL AS receipt_id, NULL AS expiry_date, "
        "NULL AS remaining_qty FROM received_deliveries"
    )
    params = ()
    if dataset_dir is not None:
        query = f"SELECT * FROM ({query}) WHERE dataset_dir = ?"
        params = (str(Path(dataset_dir).resolve()),)
    with _read_only(db_path) as conn:
        rows = conn.execute(query + " ORDER BY received_at DESC, po_number ASC", params).fetchall()
    results = [dict(row) for row in rows]
    for item in results:
        item["on_time"] = bool(item["on_time"])
    return results


def migrate_json_plans(
    plans_dir: str | Path = Path("runtime") / "plans",
    db_path: str | Path | None = None,
) -> int:
    """One-time migration helper importing legacy runtime/plans/*.json into SQLite."""
    from cocytus.coordinator.plan import SupplyPlan

    directory = Path(plans_dir)
    if not directory.is_dir():
        return 0
    migrated = 0
    with _connect(db_path) as conn:
        for json_path in sorted(directory.glob("*.json")):
            plan = SupplyPlan.model_validate_json(json_path.read_text(encoding="utf-8"))
            existing = conn.execute(
                "SELECT 1 FROM plans WHERE plan_id = ? AND version = ?",
                (plan.plan_id, int(plan.version)),
            ).fetchone()
            if existing is not None:
                continue
            conn.execute(
                """
                INSERT INTO plans (
                    plan_id, version, parent_plan_id, status, dataset_dir,
                    dataset_hash, budget_inr, created_at, plan_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    plan.plan_id,
                    int(plan.version),
                    plan.parent_plan_id,
                    plan.status,
                    plan.dataset_dir,
                    plan.dataset_hash,
                    float(plan.config.monthly_budget_inr),
                    plan.created_at.isoformat(),
                    plan.model_dump_json(),
                ),
            )
            migrated += 1
    return migrated
