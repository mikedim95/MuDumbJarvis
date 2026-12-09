"""The independent supervisor for the existing Systems job registry."""

import argparse
from contextlib import closing, contextmanager
import fcntl
import json
import logging
import math
import os
from pathlib import Path
import re
import signal
import socket
import sqlite3
import stat
import threading
import time
from uuid import UUID, uuid4

from . import ADMIN_DENIAL, AUDIT_DB, lab
from . import job_registry as registry


LOG = logging.getLogger(__name__)
WORK_SOCKET = Path("/run/jarvis-lab/lab.sock")
HEARTBEAT_PERIOD = 2
QUEUE_POLL_PERIOD = 0.5


@contextmanager
def supervisor_lock(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_path = path.with_suffix(".executor.lock")
    with os.fdopen(os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def receipt_fields(response):
    if (
        not isinstance(response, dict)
        or type(response.get("exit_code")) is not int
        or not isinstance(response.get("execution_id"), str)
        or not response["execution_id"]
        or any(
            type(response.get(key)) not in (int, float) or not math.isfinite(response[key])
            for key in ("started_at", "finished_at", "duration_ms")
        )
        or response.get("uid") != 0
        or response.get("container") != "kali-cli-sandbox"
        or not isinstance(response.get("output"), str)
    ):
        raise ValueError("Invalid execution receipt.")
    receipt = {
        key: response.get(key)
        for key in (
            "execution_id", "uid", "container", "cwd", "exit_code",
            "started_at", "finished_at", "duration_ms", "timed_out",
        )
    }
    output = response["output"].encode()
    receipt["output"] = output[-registry.MAX_OUTPUT_BYTES:].decode(errors="ignore")
    receipt["truncated"] = bool(response.get("truncated")) or len(output) > registry.MAX_OUTPUT_BYTES
    if response.get("cancelled") is True:
        if (
            response["exit_code"] not in (-9, 130)
            or response.get("timed_out")
        ):
            raise ValueError("Invalid cancellation receipt")

        receipt["cancelled"] = True

    return receipt


def execute_job(db, job, instance_id):
    job_id = job["job_id"]
    if not registry.begin_dispatch(db, job_id, instance_id):
        return
    def on_progress(snapshot):
        try:
            registry.save_live_output(
                db, job_id, instance_id, snapshot
            )
        except (
            sqlite3.Error, ValueError, TypeError,
            KeyError, RuntimeError, OverflowError
        ) as exc:
            LOG.warning(
                "Job %s output snapshot rejected (%s).",
                job_id, type(exc).__name__
            )

        try:
            return registry.cancellation_requested(
                db, job_id, instance_id
            )
        except sqlite3.Error:
            LOG.warning(
                "Cancellation state unavailable for %s",
                job_id
            )
            return False

    try:
        receipt = receipt_fields(lab({
            "action": "admin",
            "project": job["project_id"],
            "conversation": job["conversation"],
            "worker_session": job["worker_session"],
            "command": job["command"],
            "timeout": job["timeout"],
        }, request_id=job["audit_request_id"],
           on_progress=on_progress))
    except Exception as exc:
        # A denial is an explicit negative receipt. Other errors may follow dispatch.
        if isinstance(exc, ValueError) and str(exc) == ADMIN_DENIAL:
            registry.finish(db, job_id, instance_id, "failed", error=ADMIN_DENIAL)
            LOG.info("Job %s was denied by Kali.", job_id)
        else:
            registry.finish(db, job_id, instance_id, "unknown", error=registry.UNCERTAIN)
            LOG.warning("Job %s has an uncertain outcome (%s).", job_id, type(exc).__name__)
        return
    state = (
        "cancelled" if receipt.get("cancelled")
        else "timed_out" if receipt["timed_out"]
        else "completed" if receipt["exit_code"] == 0
        else "failed"
    )
    registry.finish(db, job_id, instance_id, state, receipt=receipt)
    LOG.info("Job %s reached %s.", job_id, state)


def maintain_heartbeat(path, instance_id, done, stop):
    while not done.wait(HEARTBEAT_PERIOD):
        try:
            with closing(registry.connect(path)) as db:
                if not registry.heartbeat(db, instance_id):
                    LOG.error("Executor identity is no longer current.")
                    stop.set()
                    return
        except (OSError, sqlite3.Error) as exc:
            LOG.warning("Could not update executor heartbeat (%s).", type(exc).__name__)


def work_available():
    try:
        return (
            stat.S_ISSOCK(WORK_SOCKET.stat().st_mode)
            and os.access(WORK_SOCKET, os.W_OK)
            and os.access(AUDIT_DB.parent, os.W_OK)
        )
    except OSError:
        return False


def serve(path=registry.JOB_DB):
    stop = threading.Event()
    done = threading.Event()
    instance_id = str(uuid4())
    with supervisor_lock(path), closing(registry.connect(path)) as db:
        registry.start_supervisor(db, instance_id, socket.gethostname())
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
        signal.signal(signal.SIGINT, lambda *_: stop.set())
        pulse = threading.Thread(
            target=maintain_heartbeat, args=(path, instance_id, done, stop), name="executor-heartbeat"
        )
        pulse.start()
        try:
            LOG.info("Executor %s started.", instance_id)
            while not stop.is_set():
                job = registry.claim(db, instance_id) if work_available() else None
                if job is None:
                    stop.wait(QUEUE_POLL_PERIOD)
                else:
                    execute_job(db, job, instance_id)
        finally:
            done.set()
            pulse.join()


def read_registry(path):
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    return db


def healthy(path=registry.JOB_DB):
    with closing(read_registry(path)) as db:
        heartbeat = db.execute("""
            SELECT heartbeat_at FROM executor_heartbeat WHERE container_name=?
        """, (socket.gethostname(),)).fetchone()
    return (
        heartbeat is not None
        and time.time() - heartbeat["heartbeat_at"] <= registry.HEARTBEAT_MAX_AGE
        and work_available()
    )


def status(path=registry.JOB_DB):
    with closing(read_registry(path)) as db:
        supervisor = db.execute("SELECT * FROM executor_heartbeat").fetchone()
        counts = db.execute("SELECT state, COUNT(*) FROM jobs GROUP BY state").fetchall()
        blocked = db.execute("""
            SELECT job_id, audit_request_id, claimed_at, dispatch_started_at
            FROM jobs WHERE state='unknown' AND reconciled_at IS NULL
            ORDER BY created_at
        """).fetchall()
    return {
        "supervisor": dict(supervisor) if supervisor else None,
        "counts": dict(counts),
        "unresolved": [dict(row) for row in blocked],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("serve")
    commands.add_parser("health")
    commands.add_parser("status")
    reconcile = commands.add_parser("reconcile")
    reconcile.add_argument("job_id", type=UUID)
    reconcile.add_argument("--confirm-stopped", required=True, action="store_true")
    reconcile.add_argument("--reference", required=True, help="Audit or incident reference")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        if args.action == "health":
            return 0 if healthy() else 1
        if args.action == "status":
            print(json.dumps(status()))
        elif args.action == "serve":
            serve()
        else:
            if not re.fullmatch(r"[a-zA-Z0-9._:-]{1,80}", args.reference):
                parser.error("Use a short audit or incident reference.")
            with closing(registry.connect()) as db:
                if not registry.reconcile(db, str(args.job_id), args.reference):
                    parser.error("No unresolved job with that ID.")
            print("Reconciliation recorded for " + str(args.job_id) + ".")
        return 0
    except (OSError, sqlite3.Error, RuntimeError) as exc:
        LOG.error("Executor %s failed (%s).", args.action, type(exc).__name__)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
