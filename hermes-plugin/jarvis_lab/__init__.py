"""Hermes tool bound to the calling native session's Kali project."""

import json
from contextlib import closing
from pathlib import Path
import re
import socket
import sqlite3
from uuid import UUID

PROJECT = re.compile(r"jarvis-project-([0-9a-f-]{36})(?:-chat-[0-9a-f-]{36})?$")


def root_session(session_id, *, direct_worker=False):
    from hermes_constants import get_hermes_home

    visited = set()
    with closing(
        sqlite3.connect(
            (Path(get_hermes_home()) / "state.db").as_uri() + "?mode=ro", uri=True
        )
    ) as db:
        while session_id and session_id not in visited:
            visited.add(session_id)
            row = db.execute(
                "SELECT parent_session_id, source FROM sessions WHERE id=?",
                (session_id,),
            ).fetchone()
            if not row:
                break
            if direct_worker and (
                (len(visited) == 1 and (row[1] != "subagent" or not row[0]))
                or (len(visited) > 1 and row[0])
            ):
                raise ValueError(
                    "Container maintenance requires a worker delegated directly by JARVIS."
                )
            if not row[0]:
                return session_id, row[1]
            session_id = row[0]
    raise ValueError("The calling Hermes session could not be identified.")


AUDIT_DB = Path("/opt/data/jarvis-audit/executions.sqlite3")

AUDITED_ACTIONS = {
    "admin",
    "maintenance_start",
    "maintenance_status",
    "maintenance_ticket",
    "bind_systems",
}


def _audit_connection():
    import os

    AUDIT_DB.parent.mkdir(
        mode=0o700, parents=True, exist_ok=True
    )

    try:
        fd = os.open(
            AUDIT_DB,
            os.O_CREAT | os.O_EXCL | os.O_WRONLY,
            0o600,
        )
        os.close(fd)
    except FileExistsError:
        pass

    db = sqlite3.connect(AUDIT_DB, timeout=10)

    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("""
            CREATE TABLE IF NOT EXISTS executions (
                request_id TEXT PRIMARY KEY,
                project TEXT,
                conversation TEXT,
                worker_session TEXT,
                action TEXT NOT NULL,
                command_sha256 TEXT,
                state TEXT NOT NULL,
                started_at REAL NOT NULL,
                finished_at REAL,
                duration_ms REAL,
                execution_id TEXT,
                uid INTEGER,
                exit_code INTEGER,
                execution_duration_ms REAL,
                response_sha256 TEXT,
                error_type TEXT
            )
        """)
        db.commit()
        return db
    except Exception:
        db.close()
        raise


def _audit_hash(value):
    import hashlib

    encoded = json.dumps(
        value, sort_keys=True, ensure_ascii=False
    ).encode()

    return hashlib.sha256(encoded).hexdigest()


def _audit_begin(request):
    import time
    from uuid import uuid4

    request_id = str(uuid4())

    command = request.get("command")

    with closing(_audit_connection()) as db, db:
        db.execute("""
            INSERT INTO executions (
                request_id, project, conversation,
                worker_session, action, command_sha256,
                state, started_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            request_id,
            request.get("project"),
            request.get("conversation"),
            request.get("worker_session"),
            request["action"],
            _audit_hash(command) if command is not None else None,
            "pending",
            time.time(),
        ))

    return request_id


def _audit_finish(request_id, state, elapsed,
                  result=None, error_type=None):
    import time

    receipt = result if isinstance(result, dict) else {}

    with closing(_audit_connection()) as db, db:
        db.execute("""
            UPDATE executions SET
                state = ?,
                finished_at = ?,
                duration_ms = ?,
                execution_id = ?,
                uid = ?,
                exit_code = ?,
                execution_duration_ms = ?,
                response_sha256 = ?,
                error_type = ?
            WHERE request_id = ?
        """, (
            state,
            time.time(),
            round(elapsed * 1000, 3),
            receipt.get("execution_id"),
            receipt.get("uid"),
            receipt.get("exit_code"),
            receipt.get("duration_ms"),
            _audit_hash(result) if result is not None else None,
            error_type,
            request_id,
        ))


def lab(request):
    import time

    if request.get("action") not in AUDITED_ACTIONS:
        return _lab_exchange(request)

    # Fail closed if the request cannot first be recorded.
    request_id = _audit_begin(request)
    started = time.monotonic()

    try:
        result = _lab_exchange(request)

    except Exception as exc:
        denied = (
            isinstance(exc, ValueError)
            and str(exc) ==
            "Administrative execution requires an assigned Systems worker."
        )

        state = "denied" if denied else "error_or_unknown"

        try:
            _audit_finish(
                request_id,
                state,
                time.monotonic() - started,
                error_type=type(exc).__name__,
            )
        except Exception as audit_error:
            raise OSError(
                "Audit completion failed; execution outcome uncertain. "
                "Do not automatically retry. Request: " + request_id
            ) from audit_error

        raise

    try:
        _audit_finish(
            request_id,
            "response_received",
            time.monotonic() - started,
            result=result,
        )
    except Exception as exc:
        raise OSError(
            "Audit completion failed; execution may have completed. "
            "Do not automatically retry. Request: " + request_id
        ) from exc

    return result


def _lab_exchange(request):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(630 if request.get("action") == "admin" else 20)
        sock.connect("/run/jarvis-lab/lab.sock")
        sock.sendall(json.dumps(request).encode() + b"\n")
        with sock.makefile("rb") as stream:
            result = json.loads(stream.readline(2 * 1024 * 1024))
    if not result["ok"]:
        raise ValueError(result["error"])
    return result["data"]



JOB_DB = Path("/opt/data/jarvis-jobs/jobs.sqlite3")

JOB_ACTIONS = {
    "job_submit",
    "job_status",
    "job_list",
}


def _jobs_db():
    import os

    JOB_DB.parent.mkdir(
        mode=0o700, parents=True, exist_ok=True
    )

    fd = os.open(JOB_DB, os.O_CREAT | os.O_WRONLY, 0o600)
    os.close(fd)

    db = sqlite3.connect(JOB_DB, timeout=10)
    db.row_factory = sqlite3.Row

    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")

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

        columns = {
            r["name"]
            for r in db.execute("PRAGMA table_info(jobs)")
        }

        for name, kind in (
            ("conversation", "TEXT"),
            ("owner_pid", "INTEGER"),
            ("owner_token", "TEXT"),
            ("receipt_json", "TEXT"),
        ):
            if name not in columns:
                db.execute(
                    "ALTER TABLE jobs ADD COLUMN "
                    + name + " " + kind
                )

        db.commit()
        return db

    except Exception:
        db.close()
        raise


def _process_token(pid):
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
        start = raw.rsplit(") ", 1)[1].split()[19]
        boot = Path(
            "/proc/sys/kernel/random/boot_id"
        ).read_text().strip()

        return boot + ":" + start
    except (OSError, IndexError):
        return None


def _reconcile_jobs(db):
    import time

    rows = db.execute("""
        SELECT job_id, owner_pid, owner_token
        FROM jobs WHERE state = 'running'
    """).fetchall()

    for row in rows:
        token = _process_token(row["owner_pid"])

        if not token or token != row["owner_token"]:
            db.execute("""
                UPDATE jobs SET
                    state = 'unknown',
                    finished_at = ?,
                    error = ?
                WHERE job_id = ?
                  AND state = 'running'
            """, (
                time.time(),
                "Executor interrupted. Outcome uncertain; "
                "do not automatically retry.",
                row["job_id"],
            ))


def _run_admin_job(job_id, request):
    import time

    receipt = {}
    error = None

    try:
        receipt = lab(request)

        if not isinstance(receipt, dict):
            raise ValueError("Invalid execution receipt")

        code = receipt.get("exit_code")

        if type(code) is not int:
            raise ValueError("Missing execution exit code")

        state = (
            "timed_out" if receipt.get("timed_out")
            else "completed" if code == 0
            else "failed"
        )

    except Exception as exc:
        state = "unknown"
        error = type(exc).__name__ + (
            ": execution outcome uncertain"
        )
        receipt = {}

    retained = {
        key: receipt.get(key)
        for key in (
            "execution_id", "uid", "container", "cwd",
            "exit_code", "started_at", "finished_at",
            "duration_ms", "timed_out", "truncated",
            "output",
        )
    }

    output = retained.get("output") or ""

    with closing(_jobs_db()) as db, db:
        db.execute("""
            UPDATE jobs SET
                state = ?,
                finished_at = ?,
                execution_id = ?,
                duration_ms = ?,
                exit_code = ?,
                output_bytes = ?,
                error = ?,
                receipt_json = ?
            WHERE job_id = ?
        """, (
            state,
            time.time(),
            retained.get("execution_id"),
            retained.get("duration_ms"),
            retained.get("exit_code"),
            len(output.encode()),
            error,
            json.dumps(retained),
            job_id,
        ))


def _public_job(row, include_result=False):
    result = dict(row)

    for key in ("owner_pid", "owner_token"):
        result.pop(key, None)

    receipt = result.pop("receipt_json", None)

    if include_result and receipt:
        result["result"] = json.loads(receipt)

    return result


def job_request(request, *, supervisor=False):
    import os
    import time
    import threading
    from uuid import uuid4

    action = request["action"]

    if supervisor and action not in ("job_status", "job_list"):
        raise PermissionError("Supervisor access is read-only.")

    scope = (
        request["project"],
        request["conversation"],
        request.get("worker_session"),
    )

    if not supervisor and not scope[2]:
        raise PermissionError("Worker identity required.")

    if action == "job_submit":
        command = request.get("command")
        timeout = request.get("timeout", 120)

        if (
            not isinstance(command, str)
            or not command.strip()
            or len(command) > 32768
            or "\0" in command
        ):
            raise ValueError("Invalid command")

        if type(timeout) is not int or not 1 <= timeout <= 600:
            raise ValueError("Invalid timeout")

        admin = {
            "action": "admin",
            "project": scope[0],
            "conversation": scope[1],
            "worker_session": scope[2],
        }

        # Verify admission through the existing root interface.
        proof = lab({
            **admin,
            "command": "id -u",
            "timeout": 5,
        })

        if (
            proof.get("exit_code") != 0
            or proof.get("uid") != 0
            or proof.get("output", "").strip() != "0"
        ):
            raise PermissionError("Systems authorization failed")

        job_id = str(uuid4())
        pid = os.getpid()
        token = _process_token(pid)

        if not token:
            raise RuntimeError("Cannot identify executor process")

        now = time.time()

        with closing(_jobs_db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            _reconcile_jobs(db)

            active = db.execute("""
                SELECT COUNT(*) FROM jobs
                WHERE state = 'running'
            """).fetchone()[0]

            if active >= 1:
                return {
                    "state": "busy",
                    "message": "An asynchronous job is running."
                }

            db.execute("""
                INSERT INTO jobs (
                    job_id, project_id, conversation,
                    worker_session, state, created_at,
                    started_at, owner_pid, owner_token
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                job_id, *scope, "running",
                now, now, pid, token,
            ))

        try:
            threading.Thread(
                target=_run_admin_job,
                args=(
                    job_id,
                    {
                        **admin,
                        "command": command,
                        "timeout": timeout,
                    },
                ),
                daemon=True,
                name="jarvis-job-" + job_id[:8],
            ).start()

        except Exception:
            with closing(_jobs_db()) as db, db:
                db.execute("""
                    UPDATE jobs
                    SET state='failed', finished_at=?, error=?
                    WHERE job_id=?
                """, (
                    time.time(),
                    "Worker startup failed before dispatch",
                    job_id,
                ))
            raise

        return {
            "job_id": job_id,
            "state": "accepted",
            "container": "kali-cli-sandbox",
        }

    with closing(_jobs_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        _reconcile_jobs(db)

        if action == "job_status":
            job_id = str(UUID(request["job_id"]))

            row = db.execute("""
                SELECT * FROM jobs
                WHERE project_id = ?
                  AND conversation = ?
                  AND (? OR worker_session = ?)
                  AND job_id = ?
            """, (
                scope[0], scope[1],
                int(supervisor), scope[2], job_id
            )).fetchone()

            if not row:
                raise PermissionError(
                    "Job not found in this assignment"
                )

            return _public_job(row, include_result=True)

        if action == "job_list":
            rows = db.execute("""
                SELECT * FROM jobs
                WHERE project_id = ?
                  AND conversation = ?
                  AND (? OR worker_session = ?)
                ORDER BY created_at DESC LIMIT 30
            """, (
                scope[0], scope[1],
                int(supervisor), scope[2]
            )).fetchall()

            return {"jobs": [_public_job(r) for r in rows]}

    raise ValueError("Unknown job action")


def workspace(args, session_id=None, task_id=None, **kwargs):
    try:
        caller = session_id or task_id
        requested_action = args.get("action")

        privileged = requested_action in ("admin", "job_submit")
        monitoring = requested_action in ("job_status", "job_list")

        root, source = root_session(
            caller, direct_worker=privileged
        )

        if monitoring and caller != root:
            root, source = root_session(
                caller, direct_worker=True
            )

        if privileged and (
            caller == root or source != "api_server"
        ):
            raise PermissionError("Systems delegation required.")

        if monitoring and source != "api_server":
            raise PermissionError("Project session required.")

        supervisor = (
            monitoring
            and caller == root
            and source == "api_server"
        )
        match = PROJECT.fullmatch(root)
        if not match:
            raise ValueError("Open a project to use its Kali workspace.")
        action = args.get("action")
        if action not in ("info", "list", "read", "write", "mkdir", "command", "admin") and action not in JOB_ACTIONS:
            raise ValueError("Unknown workspace action.")
        request = {"action": action}
        if action != "info":
            request.update(
                (key, args[key])
                for key in ("path", "text", "command", "target", "timeout", "job_id")
                if key in args
            )
        request.update(project=str(UUID(match[1])), conversation=root)
        if caller != root:
            request["worker_session"] = caller
        if action in JOB_ACTIONS:
            return json.dumps(
                job_request(request, supervisor=supervisor),
                ensure_ascii=False
            )
        return json.dumps(lab(request), ensure_ascii=False)
    except (OSError, ValueError, sqlite3.Error, KeyError) as exc:
        return json.dumps({"error": str(exc)})


def team(args, session_id=None, task_id=None, **kwargs):
    try:
        caller = session_id or task_id
        root, source = root_session(caller)
        action = args.get("action")
        if action == "list":
            return json.dumps(
                {"employees": lab({"action": "team_list"})}, ensure_ascii=False
            )
        if root != caller or source != "api_server":
            raise ValueError(
                "Only JARVIS can manage staffing in the operator’s conversation."
            )
        if action == "hire":
            result = lab(
                {
                    "action": "team_hire",
                    "name": args.get("name"),
                    "role": args.get("role"),
                    "conversation": root,
                }
            )
        elif action == "prepare_assignment":
            roster = lab({"action": "team_list"})
            name = str(args.get("name") or "").strip().casefold()
            employee = next(
                (person for person in roster if person["name"].casefold() == name), None
            )
            if employee is None:
                raise ValueError("That name is absent from the employee roster.")
            task = str(args.get("task") or "").strip()
            if not task:
                raise ValueError("Describe the assignment.")
            goal = f"[{UUID(employee['id']).hex[:16]}] {task}"
            context = f"You are {employee['name']}, a standing JARVIS employee. Your role is {employee['role']}. Use kali_project for the current project lab. Report actual results."
            project = PROJECT.fullmatch(root)
            if project and name == "systems":
                ticket = lab(
                    {
                        "action": "maintenance_ticket",
                        "project": str(UUID(project[1])),
                        "conversation": root,
                        "employee": employee["id"],
                        "goal": goal,
                    }
                )
                context += (
                    " You have administrative shell access inside kali-cli-sandbox. "
                    "Use kali_project with action=admin, command=<shell command>, and timeout=<seconds>. "
                    "Commands execute as UID 0. No sudo prefix is required. "
                    "For longer tasks, use kali_project action=job_submit with command and timeout. "
                    "Use job_status with job_id to retrieve results, or job_list to list your jobs. "
                    "Never automatically retry a job with unknown outcome. "
                    "Use this capability for authorized system administration and package provisioning. "
                    "For assigned OS package maintenance, call kali_maintenance with action=start "
                    f"and assignment={ticket['assignment']}. That action runs APT as container root. "
                    "If running, call status with the same assignment until it completes. "
                    "Report the actual package counts and checks. Keep the assignment key internal."
                )
            result = {
                "status": "prepared",
                "tool": "delegate_task",
                "arguments": {
                    "tasks": [
                        {
                            "goal": goal,
                            "context": context,
                        }
                    ]
                },
            }
        else:
            raise ValueError("Unknown team action.")
        return json.dumps(result, ensure_ascii=False)
    except (OSError, ValueError, sqlite3.Error, KeyError) as exc:
        return json.dumps({"error": str(exc)})


def maintenance(args, session_id=None, task_id=None, **kwargs):
    try:
        caller = session_id or task_id
        root, source = root_session(caller, direct_worker=True)
        match = PROJECT.fullmatch(root)
        if caller == root or not match or source != "api_server":
            raise ValueError(
                "Have JARVIS assign Systems the package upgrade through jarvis_team."
            )
        action = args.get("action")
        if action not in ("start", "status"):
            raise ValueError("Choose start or status.")
        ticket = str(UUID(str(args.get("assignment") or "")))
        result = lab(
            {
                "action": "maintenance_" + action,
                "project": str(UUID(match[1])),
                "conversation": root,
                "worker_session": caller,
                "assignment": ticket,
            }
        )
        return json.dumps(result, ensure_ascii=False)
    except (OSError, ValueError, sqlite3.Error, KeyError) as exc:
        return json.dumps({"error": str(exc)})


def bind_delegated_worker(
    parent_session_id=None,
    child_session_id=None,
    child_goal=None,
    parent_subagent_id=None,
    **kwargs,
):
    if parent_subagent_id or not child_session_id or not isinstance(child_goal, str):
        return
    project = PROJECT.fullmatch(parent_session_id or "")
    if not project or not re.match(r"^\[[0-9a-f]{16}\] ", child_goal):
        return
    root, source = root_session(parent_session_id)
    if root == parent_session_id and source == "api_server":
        lab(
            {
                "action": "bind_systems",
                "project": str(UUID(project[1])),
                "conversation": root,
                "worker_session": child_session_id,
                "goal": child_goal,
            }
        )


def register(ctx):
    ctx.register_hook("subagent_start", bind_delegated_worker)
    description = (
        "Work with files in this conversation’s directory inside the Kali lab. "
        "Use info to verify the Docker container name, hostname, shared-container status, and project folder. "
        "Read, write or list files, make a directory, or run a local command. "
        "For ping, traceroute or getent supply a single owner-named hostname or IP in target. Ping sends three packets. Paths are relative to the current project. For wc, head, tail, sort and sha256sum, supply the input file in path."
    )
    schema = {
        "name": "kali_project",
        "description": description,
        "parameters": {
            "type": "object",
            "required": ["action"],
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["info", "list", "read", "write", "mkdir", "command", "admin", "job_submit", "job_status", "job_list"],
                },
                "job_id": {
                    "type": "string",
                    "description": "Asynchronous job identifier"
                },
                "path": {"type": "string"},
                "target": {
                    "type": "string",
                    "description": "Hostname or IP for a connectivity check",
                },
                "text": {"type": "string", "description": "Text to write"},
                "timeout": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 600,
                    "description": "Administrative command timeout in seconds"
                },
                "command": {
                    "type": "string",
                    "description": "Project command, or shell command for authenticated Systems using action=admin.",
                },
            },
        },
    }
    ctx.register_tool(
        name="kali_project", toolset="jarvis_lab", schema=schema, handler=workspace
    )

    staff_schema = {
        "name": "jarvis_team",
        "description": "List standing employees. JARVIS can hire a named employee for a recurring responsibility. To assign a standing employee, call prepare_assignment and pass its returned tasks unchanged to native delegate_task.",
        "parameters": {
            "type": "object",
            "required": ["action"],
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "hire", "prepare_assignment"],
                },
                "name": {"type": "string", "description": "Employee name"},
                "role": {
                    "type": "string",
                    "description": "Responsibilities of a new employee",
                },
                "task": {
                    "type": "string",
                    "description": "Self-contained work for a named employee",
                },
            },
        },
    }
    ctx.register_tool(
        name="jarvis_team", toolset="jarvis_lab", schema=staff_schema, handler=team
    )

    ctx.register_tool(
        name="kali_maintenance",
        toolset="jarvis_lab",
        handler=maintenance,
        schema={
            "name": "kali_maintenance",
            "description": "Systems' elevated container OS maintenance. Start refreshes the configured signed APT indexes, upgrades installed packages and verifies APT, dpkg and pending upgrades. Status returns the same job and recent native output. Use the assignment delegated by JARVIS.",
            "parameters": {
                "type": "object",
                "required": ["action", "assignment"],
                "properties": {
                    "action": {"type": "string", "enum": ["start", "status"]},
                    "assignment": {
                        "type": "string",
                        "description": "Systems maintenance assignment from delegation context",
                    },
                },
            },
        },
    )
