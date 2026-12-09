"""Project storage and tools, served inside the retained Kali container."""

import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import socket
import socketserver
import stat
import subprocess
import sys
import time
import unicodedata
from uuid import UUID, uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lab_maintenance
from kali_project_home import manage
from lab_network import CHECKS, connectivity, hostname, named_hosts

HOME_DIR = Path("/home/kali")
STATE = HOME_DIR / ".jarvis-hermes"
RECORDS = STATE / "projects"
NAMESPACE = "c79152c1-2874-4926-a560-e6fe28afd610"
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
MAX_FILE = 256 * 1024
FILE_COMMANDS = ("wc", "sha256sum", "head", "tail", "sort")


def valid_name(raw):
    if not isinstance(raw, str) or any(
        c in "/\\" or unicodedata.category(c).startswith("C") for c in raw
    ):
        raise ValueError("Enter a folder name without slashes or control characters.")
    name = " ".join(unicodedata.normalize("NFC", raw).split())
    if (
        not name
        or name.startswith(".")
        or name.endswith(".")
        or len(name.encode()) > 180
    ):
        raise ValueError(
            "Use a name up to 180 bytes without a leading or trailing dot."
        )
    return name


def store(path, record):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w") as stream:
        os.fchmod(stream.fileno(), 0o600)
        json.dump(record, stream, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    tmp.replace(path)


def create(project, raw):
    name = valid_name(raw)
    path = RECORDS / (project + ".json")
    if (RECORDS / (project + ".deleted")).exists():
        raise FileExistsError("This project has been deleted. Start a new project.")
    if path.exists():
        record = json.loads(path.read_text())
        if record["name"] != name:
            raise ValueError("This request was already used for another project.")
        return record
    reservation = HOME_DIR / ".jarvis-projects" / (NAMESPACE + "." + project)
    if os.path.lexists(HOME_DIR / name) and not reservation.is_symlink():
        raise FileExistsError(
            "That folder name is already in use. Choose a different project name."
        )
    folder = manage(HOME_DIR, "create", NAMESPACE, project, name, project[:8])
    record = {"id": project, "name": name, "folder": folder, "created_at": time.time()}
    store(path, record)
    return record


def employees():
    ledger = STATE / "employees.json"
    return json.loads(ledger.read_text()) if ledger.exists() else []


def hire_employee(req):
    name = req.get("name")
    role = req.get("role")
    if not isinstance(name, str) or not re.fullmatch(
        r"[^\W_][\w '’\-]{0,23}", name, re.UNICODE
    ):
        raise ValueError("Use a short employee name of up to 24 characters.")
    name = name.strip()
    if not isinstance(role, str) or not role.strip() or len(role) > 600:
        raise ValueError("Describe the employee’s role in 1 to 600 characters.")
    role = " ".join(role.split())
    roster = employees()
    for employee in roster:
        if employee["name"].casefold() == name.casefold():
            return {"employee": employee, "created": False}
    employee = {
        "id": str(uuid4()),
        "name": name,
        "role": role,
        "hired_at": time.time(),
        "hired_by_session": req["conversation"],
    }
    roster.append(employee)
    store(STATE / "employees.json", roster)
    return {"employee": employee, "created": True}


def systems_assignments(project):
    path = RECORDS / (project + ".systems")
    data = (
        json.loads(path.read_text())
        if path.exists()
        else {"prepared": {}, "workers": {}}
    )
    return path, data


def assignment_digest(conversation, goal):
    return hashlib.sha256((conversation + "\0" + goal).encode()).hexdigest()


def bind_systems(project, req):
    """Bind the goal JARVIS prepared when Hermes reports the actual new child."""
    path, assignments = systems_assignments(project)
    worker = req["worker_session"]
    parent = req["conversation"]
    if not worker or worker == parent:
        return False
    if worker in assignments["workers"]:
        return assignments["workers"][worker] == parent
    digest = assignment_digest(parent, req["goal"])
    count = assignments["prepared"].get(digest, 0)
    if not count:
        return False
    if count == 1:
        del assignments["prepared"][digest]
    else:
        assignments["prepared"][digest] = count - 1
    assignments["workers"][worker] = parent
    store(path, assignments)
    return True


def lab_uid(project, req):
    worker = req.get("worker_session")
    parent = req.get("conversation")
    if worker and parent and worker != parent:
        _, assignments = systems_assignments(project)
        if assignments["workers"].get(worker) == parent:
            return 0
    return 1000


def share_with_project_group(fd, mode):
    # The process runs as root. Project coworkers use the shared lab group.
    os.fchown(fd, -1, 1000)
    os.fchmod(fd, mode)


@contextlib.contextmanager
def directory(base, relative):
    parts = str(relative).split("/")
    if (
        any(p == ".." for p in parts)
        or str(relative).startswith("/")
        or "\0" in str(relative)
    ):
        raise ValueError("Choose a path inside this project.")
    fd = os.open(base, DIR_FLAGS)
    try:
        for part in parts:
            if part in ("", "."):
                continue
            child = os.open(part, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


@contextlib.contextmanager
def regular_project_file(directory_fd, name):
    # Pin the inode and check it before opening it for I/O as the worker.
    reference = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=directory_fd)
    try:
        info = os.fstat(reference)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE:
            raise ValueError("Choose a regular project file up to 256 KiB.")
        if os.geteuid() == 0 and info.st_nlink != 1:
            raise ValueError(
                "Root file reads require a project file with a single link."
            )
        with open(f"/proc/self/fd/{reference}", "rb") as stream:
            yield stream
    finally:
        os.close(reference)


def project_tool(record, req):
    base = HOME_DIR / record["folder"]
    os.chdir(base)
    action, path = req["action"], req.get("path") or "."
    if action == "info":
        # Docker supplies the container name. The kernel hostname can differ.
        return {
            "container": os.environ["JARVIS_PROJECT_CONTAINER"],
            "hostname": socket.gethostname(),
            "shared_container": True,
            "workspace": str(base),
        }
    if (
        not isinstance(path, str)
        or len(path) > 1024
        or path.startswith("/")
        or ".." in path.split("/")
    ):
        raise ValueError("Choose a path inside this project.")
    if action == "list":
        with directory(base, path) as fd:
            entries = sorted(os.listdir(fd))
            return {"entries": entries[:300], "total": len(entries)}
    if action == "command":
        cmd = req.get("command")
        if cmd in CHECKS:
            return connectivity(cmd, req.get("target"))
        if cmd in ("pwd", "id", "whoami", "uname", "date"):
            args = {
                "pwd": ["/usr/bin/pwd"],
                "id": ["/usr/bin/id"],
                "whoami": ["/usr/bin/whoami"],
                "uname": ["/usr/bin/uname", "-a"],
                "date": ["/usr/bin/date", "-u"],
            }[cmd]
            result = subprocess.run(args, capture_output=True, timeout=8)
            return {
                "output": result.stdout.decode(errors="replace"),
                "exit_code": result.returncode,
            }
        if cmd == "ls":
            with directory(base, path) as fd:
                result = subprocess.run(
                    ["/usr/bin/ls", "-la", "--", "/proc/self/fd/" + str(fd) + "/"],
                    pass_fds=(fd,),
                    capture_output=True,
                    timeout=8,
                )
                return {
                    "output": result.stdout[:16000].decode(errors="replace"),
                    "exit_code": result.returncode,
                }
        diagnostics = {
            "df -h": ["/usr/bin/df", "-h"],
            "curl --version": ["/usr/bin/curl", "--version"],
            "python3 --version": ["/usr/bin/python3", "--version"],
            "free -h": ["/usr/bin/free", "-h"],
            "hostname": ["/usr/bin/hostname"],
            "dpkg-query -W curl": [
                "/usr/bin/dpkg-query", "-W", "curl"
            ],
        }
        if cmd in diagnostics:
            result = subprocess.run(
                diagnostics[cmd],
                capture_output=True,
                timeout=15,
            )
            return {
                "output": result.stdout[:16000].decode(errors="replace"),
                "stderr": result.stderr[:16000].decode(errors="replace"),
                "exit_code": result.returncode,
            }
        if cmd not in FILE_COMMANDS:
            raise ValueError(
                "Unsupported project command. Use the info action for container identity."
            )
    name = os.path.basename(path)
    if name in ("", ".", ".."):
        raise ValueError("Choose a project file or directory name.")
    with directory(base, os.path.dirname(path)) as fd:
        if action == "mkdir":
            os.mkdir(name, 0o700, dir_fd=fd)
            if os.geteuid() == 0:
                child = os.open(name, DIR_FLAGS, dir_fd=fd)
                try:
                    share_with_project_group(child, 0o770)
                finally:
                    os.close(child)
            return {"created": path}
        if action == "write":
            content = req.get("text")
            if not isinstance(content, str) or len(content.encode()) > MAX_FILE:
                raise ValueError("Text files can contain up to 256 KiB.")
            tmp = ".jarvis-write-" + uuid4().hex
            writer = os.open(
                tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=fd
            )
            try:
                with os.fdopen(writer, "wb") as stream:
                    if os.geteuid() == 0:
                        share_with_project_group(stream.fileno(), 0o660)
                    stream.write(content.encode())
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
            finally:
                try:
                    os.unlink(tmp, dir_fd=fd)
                except FileNotFoundError:
                    pass
            return {"path": path, "bytes": len(content.encode())}
        with regular_project_file(fd, name) as stream:
            if action == "read":
                return {"path": path, "text": stream.read(MAX_FILE).decode("utf-8")}
            if action == "command":
                result = subprocess.run(
                    ["/usr/bin/" + cmd],
                    stdin=stream,
                    capture_output=True,
                    timeout=8,
                )
                return {
                    "exit_code": result.returncode,
                    "output": result.stdout[:16000].decode(errors="replace"),
                }
    raise ValueError("Unknown workspace action.")


ADMIN_OUTPUT_LIMIT = 32000


def collect_admin_output(
    command, cwd, timeout, snapshot, on_progress=None
):
    import signal

    tail = bytearray()
    total = 0
    timed_out = False
    cancelled = False
    started = time.monotonic()
    deadline = started + timeout
    next_update = started
    drain_until = None

    snapshot.parent.mkdir(mode=0o700, exist_ok=True)

    def publish():
        live = {
            "result": tail.decode(errors="replace"),
            "output_bytes": total,
            "elapsed_ms": round(
                (time.monotonic() - started) * 1000, 3
            ),
            "truncated": total > ADMIN_OUTPUT_LIMIT,
            "updated_at": time.time(),
        }

        store(snapshot, live)

        if on_progress is not None:
            return on_progress(live) is True

        return False

    if publish():
        return "", 0, 130, False, True

    proc = subprocess.Popen(
        ["/bin/bash", "--noprofile", "--norc", "-c", command],
        cwd=cwd,
        env=lab_maintenance.ENV,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        bufsize=0,
    )

    try:
        with proc.stdout, selectors.DefaultSelector() as selector:
            fd = proc.stdout.fileno()
            os.set_blocking(fd, False)
            selector.register(fd, selectors.EVENT_READ)

            while True:
                now = time.monotonic()
                exited = proc.poll() is not None

                if not exited and now >= deadline:
                    timed_out = True
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait()
                    exited = True

                if exited and drain_until is None:
                    drain_until = now + 0.25

                if exited and now >= drain_until:
                    break

                ready = selector.select(0.1)

                for key, _ in ready:
                    try:
                        chunk = os.read(key.fd, 65536)
                    except BlockingIOError:
                        continue

                    if not chunk:
                        selector.unregister(key.fd)
                        continue

                    total += len(chunk)
                    tail.extend(chunk)

                    if len(tail) > ADMIN_OUTPUT_LIMIT:
                        del tail[:-ADMIN_OUTPUT_LIMIT]

                if now >= next_update:
                    cancellation = publish()
                    next_update = now + 0.25

                    if cancellation and proc.poll() is None:
                        delivered = False

                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                            delivered = True
                        except ProcessLookupError:
                            pass

                        proc.wait()

                        cancelled = (
                            delivered
                            and proc.returncode == -signal.SIGKILL
                        )

                if exited and not selector.get_map():
                    break

                if exited and not ready:
                    break

        proc.wait()
        publish()

        return (
            tail.decode(errors="replace"),
            total,
            124 if timed_out else proc.returncode,
            timed_out,
            cancelled,
        )

    except BaseException:
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
        raise


def attach_admin_live_output(journal, events):
    for event in events:
        if (
            event.get("mode") != "systems_admin"
            or event.get("exit_code") is not None
            or not event.get("execution_id")
        ):
            continue

        try:
            execution_id = str(UUID(event["execution_id"]))

            path = journal.with_suffix(".live") / (
                execution_id + ".json"
            )

            live = json.loads(path.read_text())

            if time.time() - live["updated_at"] > 5:
                event["live_stale"] = True
                continue

            event.update(
                result=live["result"],
                elapsed_ms=live["elapsed_ms"],
                output_bytes=live["output_bytes"],
                truncated=live["truncated"],
                live=True,
            )

        except (OSError, ValueError, KeyError, TypeError):
            event["live_stale"] = (
                time.time() - event["time"] > 5
            )

    return events


def systems_admin(record, req, journal, on_progress=None):
    if os.geteuid() != 0:
        raise PermissionError("Root runtime required.")

    if os.environ.get("JARVIS_PROJECT_CONTAINER") != "kali-cli-sandbox":
        raise PermissionError("Incorrect administrative target.")

    command = req.get("command")
    timeout = req.get("timeout", 120)

    if not isinstance(command, str) or not command.strip():
        raise ValueError("A command is required.")

    if len(command) > 32768 or "\0" in command:
        raise ValueError("Invalid command.")

    if type(timeout) is not int or not 1 <= timeout <= 600:
        raise ValueError("Timeout must be between 1 and 600 seconds.")

    cwd = HOME_DIR / record["folder"]

    execution_id = str(uuid4())
    started_at = time.time()
    started_monotonic = time.monotonic()

    entry = {
        "execution_id": execution_id,
        "time": started_at,
        "started_at": started_at,
        "uid": 0,
        "gid": os.getegid(),
        "action": "command",
        "mode": "systems_admin",
        "worker_session": req["worker_session"],
        "command": command,
        "path": str(cwd),
        "exit_code": None,
        "result": "Started as container root."
    }

    def audit():
        with journal.open("a") as trace:
            fcntl.flock(trace, fcntl.LOCK_EX)
            trace.write(json.dumps(entry) + "\n")
            trace.flush()

    audit()

    snapshot = journal.with_suffix(".live") / (
        execution_id + ".json"
    )

    try:
        text, size, exit_code, timed_out, cancelled = collect_admin_output(
            command, cwd, timeout, snapshot,
            on_progress=(
                lambda live: on_progress({
                    **live,
                    "execution_id": execution_id
                })
            ) if on_progress is not None else None
        )
    except BaseException:
        snapshot.unlink(missing_ok=True)
        raise

    finished_at = time.time()
    duration_ms = round(
        (time.monotonic() - started_monotonic) * 1000, 3
    )

    result = {
        "execution_id": execution_id,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_ms": duration_ms,
        "container": "kali-cli-sandbox",
        "uid": 0,
        "cwd": str(cwd),
        "command": command,
        "exit_code": exit_code,
        "output_bytes": size,
        "timed_out": timed_out,
        "truncated": size > 32000,
        "output": text,
    }

    if cancelled:
        result["cancelled"] = True
        entry["cancelled"] = True

    entry.update(
        exit_code=result["exit_code"],
        result=text[-2200:],
        output_bytes=size,
        finished_at=finished_at,
        duration_ms=duration_ms,
        timed_out=result["timed_out"],
        truncated=result["truncated"],
    )
    try:
        audit()
    finally:
        snapshot.unlink(missing_ok=True)

    return result


def dispatch(surface, req, *, on_progress=None):
    action = req["action"]
    with (STATE / "lock").open("r+") as lock:
        fcntl.flock(
            lock,
            fcntl.LOCK_EX
            if (
                surface == "control"
                and action in ("create", "delete")
            )
            or (
                surface == "work"
                and action in ("team_hire", "maintenance_ticket", "bind_systems")
            )
            else fcntl.LOCK_SH,
        )
        if action == "team_list":
            return employees()
        if surface == "work" and action == "team_hire":
            return hire_employee(req)
        if surface == "control" and action == "projects":
            return sorted(
                (json.loads(p.read_text()) for p in RECORDS.glob("*.json")),
                key=lambda r: r["created_at"],
                reverse=True,
            )
        project = str(UUID(req["project"]))
        path = RECORDS / (project + ".json")
        journal = RECORDS / (project + ".jsonl")
        destinations = RECORDS / (project + ".hosts")
        if surface == "control" and action == "create":
            return create(project, req.get("name"))
        if surface == "control" and action == "delete":
            lab_maintenance.remove(project)
            (RECORDS / (project + ".deleted")).touch(mode=0o600)
            manage(HOME_DIR, "remove", NAMESPACE, project)
            path.unlink(missing_ok=True)
            journal.unlink(missing_ok=True)
            destinations.unlink(missing_ok=True)
            (RECORDS / (project + ".systems")).unlink(missing_ok=True)
            return {"deleted": project}
        record = json.loads(path.read_text())
        if surface == "control":
            if action == "check_removable":
                lab_maintenance.check_removable(project)
                return {}
            if action == "project":
                return record
            if action == "remember_hosts":
                hosts = named_hosts(req["text"])
                if not hosts:
                    return {}
                host_lock = RECORDS / (project + ".hosts.lock")

                with host_lock.open("a") as guard:
                    fcntl.flock(guard, fcntl.LOCK_EX)

                    known = (
                        json.loads(destinations.read_text())
                        if destinations.exists()
                        else {}
                    )

                    sid = req["conversation"]
                    known[sid] = list(
                        dict.fromkeys(hosts + known.get(sid, []))
                    )[:32]

                    store(destinations, known)

                return {}
            if action == "activity":
                if not journal.exists():
                    return []
                with journal.open("rb") as f:
                    f.seek(max(0, journal.stat().st_size - 256 * 1024))
                    if f.tell():
                        f.readline()
                    events = lab_maintenance.live_output(
                        project, [json.loads(line) for line in f.readlines()[-60:]]
                    )
                    return attach_admin_live_output(
                        journal, events
                    )
            raise ValueError("Unknown project operation.")
        if action == "maintenance_ticket":
            eligible = any(
                person["id"] == req["employee"]
                and person["name"].casefold() == "systems"
                for person in employees()
            )
            if not eligible:
                raise ValueError(
                    "Container package maintenance is assigned to Systems."
                )
            ticket = lab_maintenance.issue(
                project, req["conversation"], req["employee"]
            )
            # A gateway rolling forward can still present its older, APT-only request.
            goal = req.get("goal")
            if goal:
                if not goal.startswith(f"[{UUID(req['employee']).hex[:16]}] "):
                    raise ValueError(
                        "The assignment must identify the standing Systems employee."
                    )
                ledger, assignments = systems_assignments(project)
                digest = assignment_digest(req["conversation"], goal)
                assignments["prepared"][digest] = (
                    assignments["prepared"].get(digest, 0) + 1
                )
                store(ledger, assignments)
            return {"assignment": ticket}
        if action == "bind_systems":
            return {"bound": bind_systems(project, req)}
        if action in ("maintenance_start", "maintenance_status"):
            return lab_maintenance.request(
                project,
                req["conversation"],
                req.get("worker_session"),
                req["assignment"],
                start=action == "maintenance_start",
            )
        if action == "admin":
            if surface != "work" or lab_uid(project, req) != 0:
                message = (
                    "Administrative execution requires an assigned Systems worker."
                )

                denied = {
                    "time": time.time(),
                    "request_id": str(uuid4()),
                    "action": "admin_denied",
                    "mode": "authorization",
                    "worker_session": req.get("worker_session"),
                    "command": str(req.get("command", ""))[:1000],
                    "policy_denied": True,
                    "executed": False,
                    "uid": None,
                    "exit_code": None,
                    "result": message,
                }

                with journal.open("a") as trace:
                    fcntl.flock(trace, fcntl.LOCK_EX)
                    trace.write(json.dumps(denied) + "\n")
                    trace.flush()

                raise PermissionError(message)

            if on_progress is not None:
                return systems_admin(
                    record, req, journal,
                    on_progress=on_progress
                )

            return systems_admin(record, req, journal)

        if action not in ("info", "read", "write", "list", "mkdir", "command"):
            raise ValueError("Unknown workspace tool.")
        network_check = action == "command" and req.get("command") in CHECKS
        if network_check:
            target = hostname(req.get("target"))
            known = (
                json.loads(destinations.read_text()) if destinations.exists() else {}
            )
            if target not in known.get(req.get("conversation"), []):
                raise ValueError(
                    "Use a host named by the owner in this project conversation."
                )
        with journal.open("a") as trace:
            uid = lab_uid(project, req)
            os.setgroups([])
            os.setgid(uid)
            os.setuid(uid)
            try:
                result = project_tool(record, req)
            except Exception as exc:
                result = {"error": str(exc)}
            entry = {
                "time": time.time(),
                "uid": os.geteuid(),
                "gid": os.getegid(),
                "action": action,
                "path": req.get("path") or ".",
                "command": req.get("command") if action == "command" else None,
            }
            if network_check:
                entry["target"] = target
                if "argv" in result:
                    entry["argv"] = result["argv"]
            if action == "command":
                entry["exit_code"] = result.get("exit_code")
            if req.get("worker_session"):
                entry["worker_session"] = req["worker_session"]
            entry["result"] = str(
                result.get("output")
                or result.get("error")
                or {k: v for k, v in result.items() if k != "text"}
            )[:1600]
            fcntl.flock(trace, fcntl.LOCK_EX)
            trace.write(json.dumps(entry) + "\n")
            trace.flush()
            return result


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            self.request.settimeout(15)
            raw = self.rfile.readline(1024 * 1024)
            if not raw.endswith(b"\n"):
                raise ValueError("Invalid request size.")
            request = json.loads(raw)

            streaming = (
                self.server.surface == "work"
                and request.get("action") == "admin"
                and request.get("stream_output") is True
            )

            disconnected = False

            def progress(snapshot):
                nonlocal disconnected

                if disconnected:
                    return

                try:
                    frame = {
                        "event": "progress",
                        "data": snapshot,
                    }

                    self.wfile.write(
                        json.dumps(frame).encode() + b"\n"
                    )
                    self.wfile.flush()

                    import select

                    readable, _, _ = select.select(
                        [self.request], [], [], 0
                    )

                    if readable:
                        control = self.request.recv(1)

                        if not control:
                            disconnected = True
                        elif control == b"C":
                            return True

                except OSError:
                    disconnected = True

                return False

            if streaming:
                data = dispatch(
                    self.server.surface,
                    request,
                    on_progress=progress
                )
            else:
                data = dispatch(
                    self.server.surface,
                    request
                )

            result = {"ok": True, "data": data}
        except FileExistsError as exc:
            result = {"ok": False, "status": 409, "error": str(exc)}
        except FileNotFoundError:
            result = {"ok": False, "status": 404, "error": "Project or path not found."}
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            subprocess.SubprocessError,
        ) as exc:
            result = {"ok": False, "status": 400, "error": str(exc)}
        self.wfile.write(json.dumps(result).encode() + b"\n")


class Server(socketserver.ForkingMixIn, socketserver.UnixStreamServer):
    max_children = 16


def main():
    STATE.mkdir(mode=0o711, exist_ok=True)
    service_lock = (STATE / "service.lock").open("a")
    fcntl.flock(service_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    RECORDS.mkdir(mode=0o700, exist_ok=True)
    (STATE / "lock").touch(mode=0o600, exist_ok=True)
    with selectors.DefaultSelector() as selector, contextlib.ExitStack() as stack:
        for surface in ("control", "work"):
            parent = STATE / surface
            parent.mkdir(mode=0o755, exist_ok=True)
            endpoint = parent / "lab.sock"
            endpoint.unlink(missing_ok=True)
            server = stack.enter_context(Server(str(endpoint), Handler))
            server.surface = surface
            os.chown(endpoint, 0, 1000)
            os.chmod(endpoint, 0o660)
            selector.register(server, selectors.EVENT_READ)
        while True:
            for key, _ in selector.select(2):
                key.fileobj._handle_request_noblock()
            for key in selector.get_map().values():
                key.fileobj.service_actions()


if __name__ == "__main__":
    main()
