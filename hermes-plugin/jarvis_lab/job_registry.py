"""Persistent admission, claims, and receipts for Systems jobs."""

import json
import os
from pathlib import Path
import sqlite3
import time
from uuid import NAMESPACE_URL, uuid5


JOB_DB = Path("/opt/data/jarvis-jobs/jobs.sqlite3")
SCHEMA_VERSION = 3
MAX_QUEUED = 32
MAX_RECORDS = 2048
MAX_OUTPUT_BYTES = 32000
HEARTBEAT_MAX_AGE = 15
UNCERTAIN = "Executor interrupted. Outcome uncertain; operator reconciliation required."


def connect(path=JOB_DB):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA secure_delete=ON")
        if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            migrate(db)
        return db
    except Exception:
        db.close()
        raise


def migrate(db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError("The job registry schema is newer than this service.")
        if version == SCHEMA_VERSION:
            return

        db.execute("""
            CREATE TABLE IF NOT EXISTS jobs (
                job_id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                worker_session TEXT NOT NULL,
                execution_id TEXT,
                state TEXT NOT NULL,
                created_at REAL NOT NULL,
                started_at REAL,
                finished_at REAL,
                duration_ms REAL,
                exit_code INTEGER,
                output_bytes INTEGER DEFAULT 0,
                error TEXT
            )
        """)
        columns = {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}
        for name, kind in (
            ("conversation", "TEXT"),
            ("owner_pid", "INTEGER"),
            ("owner_token", "TEXT"),
            ("receipt_json", "TEXT"),
            ("command", "TEXT"),
            ("command_sha256", "TEXT"),
            ("timeout", "INTEGER"),
            ("claimed_at", "REAL"),
            ("dispatch_started_at", "REAL"),
            ("supervisor_id", "TEXT"),
            ("audit_request_id", "TEXT"),
            ("reconciled_at", "REAL"),
            ("cancel_requested_at", "REAL"),
            ("cancel_requested_by", "TEXT"),
            ("reconciliation_reference", "TEXT"),
        ):
            if name not in columns:
                db.execute(f"ALTER TABLE jobs ADD COLUMN {name} {kind}")

        db.execute("""
            CREATE TABLE IF NOT EXISTS executor_heartbeat (
                singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                instance_id TEXT NOT NULL,
                container_name TEXT NOT NULL,
                heartbeat_at REAL NOT NULL
            )
        """)
        db.execute("CREATE INDEX IF NOT EXISTS jobs_by_state ON jobs (state, created_at)")
        db.execute("""
            CREATE TABLE IF NOT EXISTS job_output (
                job_id TEXT PRIMARY KEY,
                sequence INTEGER NOT NULL,
                execution_id TEXT NOT NULL,
                output_bytes INTEGER NOT NULL,
                elapsed_ms REAL NOT NULL,
                tail TEXT NOT NULL,
                truncated INTEGER NOT NULL,
                updated_at REAL NOT NULL
            )
        """)

        db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")


def existing_submission(db, job_id, scope, command_hash, timeout):
    row = db.execute("""
        SELECT project_id, conversation, worker_session, command_sha256, timeout, state
        FROM jobs WHERE job_id=?
    """, (job_id,)).fetchone()
    if row is None:
        return None
    if tuple(row)[:5] != (*scope, command_hash, timeout):
        raise PermissionError("This job ID is already in use.")
    return row["state"]


def enqueue(db, job_id, scope, command, command_hash, timeout):
    with db:
        db.execute("BEGIN IMMEDIATE")
        state = existing_submission(db, job_id, scope, command_hash, timeout)
        if state is not None:
            return state
        total, queued = db.execute("""
            SELECT COUNT(*), COUNT(CASE WHEN state='queued' THEN 1 END) FROM jobs
        """).fetchone()
        if total >= MAX_RECORDS or queued >= MAX_QUEUED:
            return None
        db.execute("""
            INSERT INTO jobs (job_id, project_id, conversation, worker_session, state,
                              created_at, command, command_sha256, timeout)
            VALUES (?, ?, ?, ?, 'queued', ?, ?, ?, ?)
        """, (job_id, *scope, time.time(), command, command_hash, timeout))
        return "queued"


def public_job(row, include_result=False):
    result = {
        key: row[key]
        for key in (
            "job_id", "project_id", "conversation", "worker_session", "state",
            "created_at", "claimed_at", "dispatch_started_at", "started_at",
            "finished_at", "execution_id", "exit_code", "duration_ms", "output_bytes",
            "error", "audit_request_id", "reconciled_at",
        )
    }
    if row["cancel_requested_at"] is not None:
        result["cancel_requested_at"] = row["cancel_requested_at"]
        result["cancel_requested_by"] = row["cancel_requested_by"]

    if include_result and row["receipt_json"]:
        result["result"] = json.loads(row["receipt_json"])
    return result


def start_supervisor(db, instance_id, container_name):
    """Call after taking the executor's exclusive lock on the registry volume."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        now = time.time()
        db.execute("""
            UPDATE jobs SET state='unknown', finished_at=?, error=?, command=NULL
            WHERE state='running'
        """, (now, UNCERTAIN))
        db.execute("""
            INSERT INTO executor_heartbeat VALUES (1, ?, ?, ?)
            ON CONFLICT(singleton) DO UPDATE SET
                instance_id=excluded.instance_id, container_name=excluded.container_name,
                heartbeat_at=excluded.heartbeat_at
        """, (instance_id, container_name, now))


def heartbeat(db, instance_id):
    with db:
        changed = db.execute("""
            UPDATE executor_heartbeat SET heartbeat_at=? WHERE instance_id=?
        """, (time.time(), instance_id)).rowcount
    return changed == 1


def claim(db, instance_id):
    with db:
        db.execute("BEGIN IMMEDIATE")
        now = time.time()
        if not db.execute("""
            SELECT 1 FROM executor_heartbeat
            WHERE instance_id=? AND heartbeat_at >= ?
        """, (instance_id, now - HEARTBEAT_MAX_AGE)).fetchone():
            return None
        if db.execute("""
            SELECT 1 FROM jobs WHERE state='running'
                OR (state='unknown' AND reconciled_at IS NULL) LIMIT 1
        """).fetchone():
            return None
        job = db.execute("""
            SELECT job_id, project_id, conversation, worker_session, command, timeout
            FROM jobs WHERE state='queued' ORDER BY created_at, rowid LIMIT 1
        """).fetchone()
        if job is None:
            return None
        job = dict(job)
        job["audit_request_id"] = str(uuid5(NAMESPACE_URL, "urn:jarvis:systems-job:" + job["job_id"]))
        db.execute("""
            UPDATE jobs SET state='running', claimed_at=?, supervisor_id=?,
                audit_request_id=?, command=NULL
            WHERE job_id=? AND state='queued'
        """, (now, instance_id, job["audit_request_id"], job["job_id"]))
        return job


def begin_dispatch(db, job_id, instance_id):
    with db:
        changed = db.execute("""
            UPDATE jobs SET dispatch_started_at=?
            WHERE job_id=? AND supervisor_id=? AND state='running'
                AND dispatch_started_at IS NULL
        """, (time.time(), job_id, instance_id)).rowcount
    return changed == 1


def finish(db, job_id, instance_id, state, receipt=None, error=None):
    receipt = receipt or {}
    with db:
        changed = db.execute("""
            UPDATE jobs SET state=?, started_at=?, finished_at=?, execution_id=?,
                duration_ms=?, exit_code=?, output_bytes=?, error=?, receipt_json=?
            WHERE job_id=? AND supervisor_id=? AND state='running'
        """, (
            state, receipt.get("started_at"), receipt.get("finished_at") or time.time(),
            receipt.get("execution_id"), receipt.get("duration_ms"), receipt.get("exit_code"),
            len(receipt.get("output", "").encode()), error,
            json.dumps(receipt, ensure_ascii=False) if receipt else None, job_id, instance_id,
        )).rowcount
        if changed != 1:
            raise RuntimeError("The job claim is no longer current.")


def reconcile(db, job_id, reference):
    """A local operator confirms that opening the queue will not overlap prior work."""
    with db:
        changed = db.execute("""
            UPDATE jobs SET reconciled_at=?, reconciliation_reference=?
            WHERE job_id=? AND state='unknown' AND reconciled_at IS NULL
        """, (time.time(), reference, job_id)).rowcount
    return changed == 1



def save_live_output(db, job_id, instance_id, data):
    import math
    from uuid import UUID

    if not isinstance(data, dict):
        raise ValueError("Invalid output snapshot")

    execution_id = str(UUID(data["execution_id"]))
    count = data["output_bytes"]
    elapsed = data["elapsed_ms"]
    tail = data["result"]

    if (
        type(count) is not int
        or not 0 <= count < 2**63
        or type(elapsed) not in (int, float)
        or not math.isfinite(elapsed)
        or elapsed < 0
        or not isinstance(tail, str)
    ):
        raise ValueError("Invalid output metadata")

    encoded = tail.encode(errors="replace")
    truncated = (
        bool(data.get("truncated"))
        or len(encoded) > MAX_OUTPUT_BYTES
    )

    tail = encoded[-MAX_OUTPUT_BYTES:].decode(
        errors="ignore"
    )

    with db:
        db.execute("BEGIN IMMEDIATE")

        owner = db.execute("""
            SELECT 1 FROM jobs
            WHERE job_id=?
              AND supervisor_id=?
              AND state='running'
        """, (job_id, instance_id)).fetchone()

        if not owner:
            return False

        previous = db.execute("""
            SELECT sequence, execution_id, output_bytes
            FROM job_output WHERE job_id=?
        """, (job_id,)).fetchone()

        if previous and (
            previous["execution_id"] != execution_id
            or count < previous["output_bytes"]
        ):
            raise ValueError("Inconsistent output snapshot")

        sequence = previous["sequence"] + 1 if previous else 1

        db.execute("""
            INSERT INTO job_output (
                job_id, sequence, execution_id,
                output_bytes, elapsed_ms, tail,
                truncated, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                sequence=excluded.sequence,
                execution_id=excluded.execution_id,
                output_bytes=excluded.output_bytes,
                elapsed_ms=excluded.elapsed_ms,
                tail=excluded.tail,
                truncated=excluded.truncated,
                updated_at=excluded.updated_at
        """, (
            job_id, sequence, execution_id,
            count, elapsed, tail,
            int(truncated), time.time(),
        ))

    return True


def read_live_output(db, job_id):
    row = db.execute("""
        SELECT sequence, execution_id, output_bytes,
               elapsed_ms, tail, truncated, updated_at
        FROM job_output WHERE job_id=?
    """, (job_id,)).fetchone()

    if row is None:
        return None

    result = dict(row)
    result["truncated"] = bool(result["truncated"])

    return result



def cancel_job(db, job_id, scope, supervisor=False):
    with db:
        db.execute("BEGIN IMMEDIATE")

        row = db.execute("""
            SELECT * FROM jobs
            WHERE job_id=?
              AND project_id=?
              AND conversation=?
              AND (? OR worker_session=?)
        """, (
            job_id, scope[0], scope[1],
            int(supervisor), scope[2]
        )).fetchone()

        if row is None:
            raise PermissionError(
                "Job not found in this assignment"
            )

        if row["state"] not in ("queued", "running"):
            return {
                "job_id": job_id,
                "state": row["state"],
                "changed": False
            }

        now = time.time()
        actor = scope[1] if supervisor else scope[2]

        if (
            row["state"] == "queued"
            or row["dispatch_started_at"] is None
        ):
            db.execute("""
                UPDATE jobs SET
                    state='cancelled',
                    finished_at=?,
                    command=NULL,
                    cancel_requested_at=?,
                    cancel_requested_by=?
                WHERE job_id=?
            """, (now, now, actor, job_id))

            return {
                "job_id": job_id,
                "state": "cancelled",
                "executed": False
            }

        db.execute("""
            UPDATE jobs SET
                cancel_requested_at=COALESCE(
                    cancel_requested_at, ?
                ),
                cancel_requested_by=COALESCE(
                    cancel_requested_by, ?
                )
            WHERE job_id=?
        """, (now, actor, job_id))

        return {
            "job_id": job_id,
            "state": "cancellation_requested"
        }


def cancellation_requested(db, job_id, instance_id):
    return db.execute("""
        SELECT 1 FROM jobs
        WHERE job_id=?
          AND supervisor_id=?
          AND state='running'
          AND cancel_requested_at IS NOT NULL
    """, (job_id, instance_id)).fetchone() is not None
