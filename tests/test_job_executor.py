import importlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time
from uuid import uuid4

import pytest


PLUGIN_ROOT = Path(__file__).resolve().parents[1] / "hermes-plugin"


def receipt(output="OK", exit_code=0, timed_out=False):
    return {
        "execution_id": str(uuid4()),
        "uid": 0,
        "container": "kali-cli-sandbox",
        "cwd": "/home/kali/example",
        "started_at": 100.0,
        "finished_at": 101.0,
        "duration_ms": 1000.0,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "truncated": False,
        "output": output,
    }


@pytest.fixture
def jobs(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(PLUGIN_ROOT))
    lab = importlib.import_module("jarvis_lab")
    executor = importlib.import_module("jarvis_lab.executor")
    path = tmp_path / "jobs.sqlite3"
    audit = tmp_path / "audit.sqlite3"
    monkeypatch.setattr(lab, "JOB_DB", path)
    monkeypatch.setattr(lab, "AUDIT_DB", audit)
    project = str(uuid4())
    parent = "jarvis-project-" + project
    sibling = parent + "-chat-" + str(uuid4())
    executed = []

    def identity(caller, *, direct_worker=False):
        if caller == parent or caller == sibling:
            if direct_worker:
                raise ValueError("An assigned worker is required.")
            return caller, "api_server"
        return parent, "api_server"

    def exchange(request, *, on_progress=None):
        if request["worker_session"] != "systems":
            raise ValueError(lab.ADMIN_DENIAL)
        executed.append(request["command"])
        return receipt("0\n" if request["command"] == "id -u" else "OK")

    def call(action, caller="systems", **args):
        return json.loads(lab.workspace({"action": action, **args}, session_id=caller))

    monkeypatch.setattr(lab, "root_session", identity)
    monkeypatch.setattr(lab, "_lab_exchange", exchange)
    return lab, executor, path, audit, call, parent, sibling, executed


def test_submission_is_authorized_and_durable_before_dispatch(jobs):
    lab, _, path, _, call, parent, sibling, executed = jobs
    job_id = str(uuid4())
    response = call("job_submit", command="printf OK", timeout=5, job_id=job_id)
    assert response == {
        "job_id": job_id, "state": "accepted", "job_state": "queued", "container": "kali-cli-sandbox"
    }
    assert call("job_submit", command="printf OK", timeout=5, job_id=job_id) == response
    assert "error" in call("job_submit", command="printf DIFFERENT", timeout=5, job_id=job_id)
    assert executed == ["id -u"]
    with closing(lab.job_registry.connect(path)) as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert db.execute("SELECT command FROM jobs").fetchone()[0] == "printf OK"

    owner = call("job_status", caller=parent, job_id=job_id)
    assert owner["state"] == "queued" and owner["created_at"] > 0
    assert not {"command", "command_sha256", "owner_pid", "owner_token"}.intersection(owner)
    assert call("job_list", caller=parent)["jobs"] == [owner]
    assert "error" in call("job_status", caller=sibling, job_id=job_id)
    assert "error" in call("job_status", caller="ordinary", job_id=job_id)


def test_parent_and_ordinary_worker_cannot_submit(jobs):
    lab, _, path, _, call, parent, _, executed = jobs
    for caller in (parent, "ordinary"):
        assert "error" in call("job_submit", caller=caller, command="printf OK")
    with closing(lab.job_registry.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
    with closing(lab._audit_connection()) as db:
        assert db.execute("SELECT state FROM executions").fetchone()[0] == "denied"
    assert not executed


def test_concurrent_claims_only_lease_the_first_job(jobs):
    lab, _, path, _, call, _, _, _ = jobs
    first = call("job_submit", command="printf FIRST")["job_id"]
    second = call("job_submit", command="printf SECOND")["job_id"]
    registry = lab.job_registry
    with closing(registry.connect(path)) as db:
        registry.start_supervisor(db, "current", "container")
    ready = threading.Barrier(2)

    def claim():
        with closing(registry.connect(path)) as db:
            ready.wait(timeout=5)
            job = registry.claim(db, "current")
            return job["job_id"] if job else None

    with ThreadPoolExecutor(max_workers=2) as pool:
        claimed = list(pool.map(lambda _: claim(), range(2)))
    assert claimed.count(first) == claimed.count(None) == 1
    assert call("job_status", job_id=first)["claimed_at"] is not None
    assert call("job_status", job_id=second)["state"] == "queued"


@pytest.mark.parametrize(("exit_code", "timed_out", "state"), [
    (0, False, "completed"), (7, False, "failed"), (124, True, "timed_out"),
])
def test_receipt_and_external_audit_persist_without_duplicate_dispatch(jobs, monkeypatch, exit_code, timed_out, state):
    lab, executor, path, _, call, parent, _, executed = jobs
    job_id = call("job_submit", command="printf OK")["job_id"]
    proof = receipt(exit_code=exit_code, timed_out=timed_out)

    def exchange(request, *, on_progress=None):
        executed.append(request["command"])
        return proof

    monkeypatch.setattr(lab, "_lab_exchange", exchange)
    registry = lab.job_registry
    with closing(registry.connect(path)) as db:
        registry.start_supervisor(db, "current", "container")
        job = registry.claim(db, "current")
        executor.execute_job(db, job, "current")
        executor.execute_job(db, job, "current")
        assert registry.claim(db, "current") is None
        assert db.execute("SELECT command FROM jobs").fetchone()[0] is None
    assert executed == ["id -u", "printf OK"]

    job = call("job_status", caller=parent, job_id=job_id)
    assert job["state"] == state and job["result"] == proof
    assert job["exit_code"] == exit_code
    assert job["execution_id"] == proof["execution_id"]
    assert job["started_at"] == proof["started_at"]
    assert job["finished_at"] == proof["finished_at"]
    assert job["created_at"] <= job["claimed_at"] <= job["dispatch_started_at"]
    assert job["audit_request_id"] != job_id
    with closing(lab._audit_connection()) as db:
        assert db.execute("""
            SELECT state, project, conversation, worker_session, action, command_sha256,
                   execution_id, uid, exit_code, response_sha256
            FROM executions WHERE request_id=?
        """, (job["audit_request_id"],)).fetchall() == [
            ("response_received", parent.removeprefix("jarvis-project-"), parent, "systems",
             "admin", lab._audit_hash("printf OK"), proof["execution_id"], 0, exit_code, lab._audit_hash(proof))
        ]


def test_synchronous_admin_does_not_enqueue(jobs):
    lab, _, path, _, call, parent, _, executed = jobs
    assert call("admin", command="printf OK")["output"] == "OK"
    assert "error" in call("admin", caller=parent, command="printf OK")
    assert executed == ["printf OK"]
    with closing(lab.job_registry.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0


def test_connection_error_blocks_queued_jobs_until_reconciled(jobs, monkeypatch):
    lab, executor, path, _, call, _, _, _ = jobs
    first = call("job_submit", command="printf FIRST")["job_id"]
    second = call("job_submit", command="printf SECOND")["job_id"]

    def disconnect(_, *, on_progress=None):
        raise TimeoutError("private connection detail")

    monkeypatch.setattr(lab, "_lab_exchange", disconnect)
    registry = lab.job_registry
    with closing(registry.connect(path)) as db:
        registry.start_supervisor(db, "current", "container")
        executor.execute_job(db, registry.claim(db, "current"), "current")
        unknown = call("job_status", job_id=first)
        assert unknown["state"] == "unknown" and "private connection detail" not in unknown["error"]
        assert registry.claim(db, "current") is None
        assert registry.reconcile(db, first, "incident-1")
        assert not registry.reconcile(db, first, "incident-2")
        assert registry.claim(db, "current")["job_id"] == second
    assert call("job_status", job_id=first)["state"] == "unknown"


def test_migration_preserves_legacy_rows_and_never_reclaims_a_legacy_run(jobs):
    lab, _, path, _, _, parent, _, _ = jobs
    registry = lab.job_registry
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""
            CREATE TABLE jobs (
                job_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, worker_session TEXT NOT NULL,
                execution_id TEXT, state TEXT NOT NULL, created_at REAL NOT NULL, started_at REAL,
                finished_at REAL, duration_ms REAL, exit_code INTEGER, output_bytes INTEGER DEFAULT 0,
                error TEXT, conversation TEXT, owner_pid INTEGER, owner_token TEXT, receipt_json TEXT
            )
        """)
        db.execute("""
            INSERT INTO jobs (job_id, project_id, worker_session, state, created_at, conversation, receipt_json)
            VALUES ('old-result', 'project', 'systems', 'completed', 10, ?, '{"output":"old result"}')
        """, (parent,))
        db.execute("""
            INSERT INTO jobs (job_id, project_id, worker_session, state, created_at, owner_pid, owner_token)
            VALUES ('old-run', 'project', 'systems', 'running', 11, 1, 'legacy-pid-token')
        """)
    with closing(registry.connect(path)) as db:
        registry.start_supervisor(db, "current", "container")
        assert registry.claim(db, "current") is None
        saved = db.execute("SELECT * FROM jobs WHERE job_id='old-result'").fetchone()
        assert registry.public_job(saved, include_result=True)["result"] == {"output": "old result"}
        interrupted = db.execute("SELECT * FROM jobs WHERE job_id='old-run'").fetchone()
        assert interrupted["state"] == "unknown" and interrupted["owner_token"] == "legacy-pid-token"


def test_job_capacity_preserves_the_existing_job_record(jobs, monkeypatch):
    lab, _, path, _, call, _, _, _ = jobs
    registry = lab.job_registry
    monkeypatch.setattr(registry, "MAX_RECORDS", 1)
    first = call("job_submit", command="printf OK")["job_id"]
    assert call("job_submit", command="printf OTHER")["state"] == "busy"
    with closing(registry.connect(path)) as db:
        assert db.execute("SELECT job_id FROM jobs").fetchall()[0][0] == first


def test_interrupted_supervisor_leaves_pending_audit_and_never_replays(jobs, tmp_path):
    lab, executor, path, audit, call, _, _, _ = jobs
    first = call("job_submit", command="printf FIRST")["job_id"]
    second = call("job_submit", command="printf SECOND")["job_id"]
    marker = tmp_path / "dispatch-started"
    child_script = """
import sys
import time
from pathlib import Path
import jarvis_lab
from jarvis_lab import executor

jarvis_lab.AUDIT_DB = Path(sys.argv[2])
executor.work_available = lambda: True

def exchange(request, *, on_progress=None):
    Path(sys.argv[3]).write_text(request["command"])
    time.sleep(60)

jarvis_lab._lab_exchange = exchange
executor.serve(Path(sys.argv[1]))
"""
    proc = subprocess.Popen(
        [sys.executable, "-c", child_script, str(path), str(audit), str(marker)],
        env=dict(os.environ, PYTHONPATH=str(PLUGIN_ROOT)),
    )
    try:
        end = time.monotonic() + 10
        while not marker.exists() and proc.poll() is None and time.monotonic() < end:
            time.sleep(0.025)
        assert marker.read_text() == "printf FIRST"
        with pytest.raises(BlockingIOError), executor.supervisor_lock(path):
            pytest.fail("A second supervisor acquired the live lock.")
        assert call("job_status", job_id=first)["state"] == "running"
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=10)

    registry = lab.job_registry
    with executor.supervisor_lock(path), closing(registry.connect(path)) as db:
        registry.start_supervisor(db, "replacement", "new-container")
        assert registry.claim(db, "replacement") is None
        assert call("job_status", job_id=first)["state"] == "unknown"
        assert call("job_status", job_id=second)["state"] == "queued"
    with closing(lab._audit_connection()) as db:
        audit_id = call("job_status", job_id=first)["audit_request_id"]
        audit_state = db.execute("SELECT state FROM executions WHERE request_id=?", (audit_id,)).fetchone()
        assert audit_state == ("pending",)


def test_persistent_live_output(jobs, monkeypatch):
    lab, executor, path, _, call, parent, sibling, _ = jobs

    job_id = call(
        "job_submit",
        command="printf TEST"
    )["job_id"]

    final = receipt("FIRSTSECOND")
    execution_id = final["execution_id"]

    def exchange(request, *, on_progress=None):
        assert on_progress is not None

        on_progress({
            "execution_id": execution_id,
            "result": "FIRST",
            "output_bytes": 5,
            "elapsed_ms": 100,
            "truncated": False
        })

        status = call(
            "job_status",
            caller=parent,
            job_id=job_id
        )

        assert status["state"] == "running"
        assert status["live_output"]["tail"] == "FIRST"
        assert status["live_output"]["sequence"] == 1

        assert "error" in call(
            "job_status",
            caller=sibling,
            job_id=job_id
        )

        assert "error" in call(
            "job_status",
            caller="ordinary",
            job_id=job_id
        )

        on_progress({
            "execution_id": execution_id,
            "result": "FIRSTSECOND",
            "output_bytes": 11,
            "elapsed_ms": 500,
            "truncated": False
        })

        return final

    monkeypatch.setattr(lab, "_lab_exchange", exchange)

    registry = lab.job_registry

    with closing(registry.connect(path)) as db:
        registry.start_supervisor(db, "current", "container")

        job = registry.claim(db, "current")
        executor.execute_job(db, job, "current")

    status = call(
        "job_status",
        caller=parent,
        job_id=job_id
    )

    assert status["state"] == "completed"
    assert status["result"]["output"] == "FIRSTSECOND"
    assert status["live_output"]["tail"] == "FIRSTSECOND"
    assert status["live_output"]["sequence"] == 2


def test_live_output_bounds_and_supervisor(jobs):
    lab, _, path, _, call, _, _, _ = jobs

    job_id = call(
        "job_submit",
        command="printf TEST"
    )["job_id"]

    registry = lab.job_registry
    execution_id = str(uuid4())

    frame = {
        "execution_id": execution_id,
        "result": "x" * 100000,
        "output_bytes": 100000,
        "elapsed_ms": 100,
        "truncated": True
    }

    with closing(registry.connect(path)) as db:
        registry.start_supervisor(db, "current", "container")
        registry.claim(db, "current")

        assert not registry.save_live_output(
            db, job_id, "wrong-supervisor", frame
        )

        assert registry.save_live_output(
            db, job_id, "current", frame
        )

        live = registry.read_live_output(db, job_id)

        assert len(live["tail"].encode()) <= 32000
        assert live["output_bytes"] == 100000
        assert live["truncated"] is True

        with pytest.raises(ValueError):
            registry.save_live_output(
                db, job_id, "current",
                {**frame, "output_bytes": 1}
            )

        assert registry.read_live_output(
            db, job_id
        )["sequence"] == 1


def test_queued_cancellation(jobs):
    lab, _, path, _, call, parent, sibling, executed = jobs

    job_id = call(
        "job_submit",
        command="printf CANCEL_TEST"
    )["job_id"]

    assert "error" in call(
        "job_cancel",
        caller="ordinary",
        job_id=job_id
    )

    assert "error" in call(
        "job_cancel",
        caller=sibling,
        job_id=job_id
    )

    result = call(
        "job_cancel",
        caller=parent,
        job_id=job_id
    )

    assert result["state"] == "cancelled"
    assert result["executed"] is False

    registry = lab.job_registry

    with closing(registry.connect(path)) as db:
        registry.start_supervisor(db, "current", "container")
        assert registry.claim(db, "current") is None

    assert executed == ["id -u"]


def test_running_cancellation_receipt(jobs, monkeypatch):
    lab, executor, path, _, call, parent, _, _ = jobs

    job_id = call(
        "job_submit",
        command="sleep 30"
    )["job_id"]

    final = receipt(
        output="PARTIAL OUTPUT",
        exit_code=-9
    )

    final["cancelled"] = True

    def exchange(request, *, on_progress=None):
        response = call(
            "job_cancel",
            caller=parent,
            job_id=job_id
        )

        assert response["state"] == "cancellation_requested"

        assert on_progress({
            "execution_id": final["execution_id"],
            "result": "PARTIAL OUTPUT",
            "output_bytes": 14,
            "elapsed_ms": 1000,
            "truncated": False
        }) is True

        return final

    monkeypatch.setattr(lab, "_lab_exchange", exchange)

    registry = lab.job_registry

    with closing(registry.connect(path)) as db:
        registry.start_supervisor(db, "current", "container")
        executor.execute_job(
            db, registry.claim(db, "current"), "current"
        )

    result = call(
        "job_status",
        caller=parent,
        job_id=job_id
    )

    assert result["state"] == "cancelled"
    assert result["result"]["cancelled"] is True
    assert result["result"]["output"] == "PARTIAL OUTPUT"

    repeated = call(
        "job_cancel",
        caller=parent,
        job_id=job_id
    )

    assert repeated["changed"] is False


def test_cancel_before_dispatch(jobs):
    lab, _, path, _, call, parent, _, _ = jobs

    job_id = call(
        "job_submit",
        command="printf SHOULD_NOT_EXECUTE"
    )["job_id"]

    registry = lab.job_registry

    with closing(registry.connect(path)) as db:
        registry.start_supervisor(db, "current", "container")

        job = registry.claim(db, "current")

        assert job["job_id"] == job_id

        result = call(
            "job_cancel",
            caller=parent,
            job_id=job_id
        )

        assert result["state"] == "cancelled"

        assert not registry.begin_dispatch(
            db, job_id, "current"
        )
