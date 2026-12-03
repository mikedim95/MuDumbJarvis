"""Run and report Systems' container OS maintenance independently of a Hermes turn."""

import fcntl
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

STATE = Path("/home/kali/.jarvis-hermes")
RECORDS = STATE / "projects"
ENV = {
    "HOME": "/root",
    "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
    "LANG": "C",
    "LC_ALL": "C",
    "DEBIAN_FRONTEND": "noninteractive",
}
APT = "/usr/bin/apt-get"
STEPS = (
    (
        "refresh",
        [
            APT,
            "-o",
            "Acquire::Retries=2",
            "-o",
            "APT::Update::Error-Mode=any",
            "update",
        ],
    ),
    (
        "upgrade",
        [
            APT,
            "-y",
            "-o",
            "DPkg::Lock::Timeout=120",
            "-o",
            "Dpkg::Options::=--force-confold",
            "upgrade",
        ],
    ),
    ("check", [APT, "check"]),
    ("audit", ["/usr/bin/dpkg", "--audit"]),
    ("remaining", [APT, "-s", "upgrade"]),
)
SUMMARY = re.compile(
    r"\d+ upgraded, \d+ newly installed, \d+ to remove and \d+ not upgraded\."
)
TERMINAL = {"completed", "failed"}


def directory(project):
    return RECORDS / (str(UUID(project)) + ".maintenance")


def read(path):
    return json.loads(path.read_text())


def save(path, job):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as out:
        try:
            json.dump(job, out)
            out.flush()
            os.fsync(out.fileno())
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)


def issue(project, conversation, employee):
    folder = directory(project)
    folder.mkdir(mode=0o700, exist_ok=True)
    key = str(uuid4())
    save(
        folder / (key + ".json"),
        {
            "project": project,
            "conversation": conversation,
            "employee": employee,
            "worker": None,
            "state": "assigned",
            "phase": None,
            "checks": {},
        },
    )
    return key


@contextmanager
def job_lock(path):
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def audit(job, command, output, code=None):
    journal = RECORDS / (job["project"] + ".jsonl")
    entry = {
        "time": time.time(),
        "action": "maintenance",
        "worker_session": job["worker"],
        "command": command,
        "path": "/",
        "exit_code": code,
        "result": output[-2200:],
    }
    with journal.open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.write(json.dumps(entry) + "\n")


def output_tail(path, start=0, limit=2300):
    if not path.exists():
        return ""
    with path.open("rb") as f:
        f.seek(max(start, os.fstat(f.fileno()).st_size - limit))
        return f.read(limit).decode(errors="replace").strip()


def live_output(project, events):
    """Attach the latest native output to the command currently visible in the project journal."""
    folder = directory(project)
    current = folder / "current"
    if current.exists():
        path = folder / (str(UUID(read(current))) + ".json")
        job = read(path)
        if job["state"] == "running" and job.get("command"):
            for event in reversed(events):
                if (
                    event.get("worker_session") == job["worker"]
                    and event.get("command") == job["command"]
                ):
                    if event.get("exit_code") is None:
                        tail = output_tail(
                            path.with_suffix(".log"), job["output_start"]
                        )
                        if tail:
                            event["result"] = tail
                    break
    return events


def public(job, path):
    return {
        k: job[k]
        for k in (
            "state",
            "phase",
            "uid",
            "started_at",
            "finished_at",
            "exit_code",
            "error",
            "checks",
        )
        if k in job
    } | {
        "output": output_tail(path.with_suffix(".log")),
    }


def fail(path, job, reason, code=1):
    job.update(state="failed", finished_at=time.time(), exit_code=code, error=reason)
    save(path, job)
    audit(job, "Container package maintenance", reason, code)


def apt_lock():
    lock = (STATE / "apt.lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        return None
    return lock


def request(project, conversation, worker, key, start):
    if not worker or worker == conversation:
        raise ValueError("Package maintenance needs the delegated Systems session.")
    path = directory(project) / (str(UUID(key)) + ".json")
    with job_lock(path):
        job = read(path)
        if (job["project"], job["conversation"]) != (project, conversation) or job[
            "worker"
        ] not in (None, worker):
            raise ValueError("This maintenance assignment belongs to another session.")
        if start and job["state"] == "assigned":
            lock = apt_lock()
            if lock is None:
                return {
                    "state": "busy",
                    "message": "A container upgrade is running. Retry start after it finishes.",
                }
            with lock:
                job.update(worker=worker, state="running", started_at=time.time())
                save(path, job)
                try:
                    save(path.parent / "current", path.stem)
                    subprocess.Popen(
                        [
                            "/usr/bin/python3",
                            "-I",
                            "-u",
                            str(Path(__file__).resolve()),
                            project,
                            path.stem,
                        ],
                        cwd="/",
                        env=ENV,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                        pass_fds=(lock.fileno(),),
                    )
                except OSError as exc:
                    fail(path, job, str(exc))
        elif job["state"] == "running":
            lock = apt_lock()
            if lock is not None:
                with lock:
                    # The runner writes the terminal state before releasing its lock.
                    job = read(path)
                    if job["state"] == "running":
                        fail(
                            path,
                            job,
                            "The package maintenance process stopped before recording its result.",
                        )
    # A short wait also lets quick jobs return their terminal receipt on the first call.
    deadline = time.monotonic() + 9
    while job["state"] == "running" and time.monotonic() < deadline:
        time.sleep(0.3)
        job = read(path)
    return public(job, path)


def check_removable(project):
    folder = directory(project)
    if folder.exists():
        for path in folder.glob("*.json"):
            with job_lock(path):
                job = read(path)
                if job["state"] == "running":
                    lock = apt_lock()
                    if lock is None:
                        raise FileExistsError(
                            "Wait for the running container upgrade before deleting its project."
                        )
                    lock.close()


def remove(project):
    check_removable(project)
    folder = directory(project)
    if folder.exists():
        shutil.rmtree(folder)


def run(project, key):
    path = directory(project) / (str(UUID(key)) + ".json")
    job = read(path)
    if job["state"] != "running":
        return
    job["uid"] = os.geteuid()
    try:
        if job["uid"] != 0:
            raise RuntimeError("The container maintenance service requires UID 0.")
        log = path.with_suffix(".log")
        with log.open("ab", buffering=0) as dest:
            for step, argv in STEPS:
                display = shlex.join([Path(argv[0]).name, *argv[1:]])
                dest.write(("$ " + display + "\n").encode())
                start = dest.tell()
                job.update(phase=step, command=display, output_start=start)
                save(path, job)
                audit(job, display, "Started in Kali as UID 0.")
                result = subprocess.run(
                    argv,
                    cwd="/",
                    env=ENV,
                    stdin=subprocess.DEVNULL,
                    stdout=dest,
                    stderr=subprocess.STDOUT,
                    timeout=3600,
                )
                last = output_tail(log, start)
                matches = (
                    []
                    if step not in ("upgrade", "remaining")
                    else summaries(log, start)
                )
                job["checks"][step] = {"exit_code": result.returncode}
                if matches:
                    job["checks"][step]["summary"] = matches[-1]
                audit(
                    job, display, last or "Completed with no output.", result.returncode
                )
                if result.returncode or (step == "audit" and last):
                    fail(path, job, last or (step + " failed"), result.returncode or 1)
                    return
        job.update(state="completed", finished_at=time.time(), exit_code=0)
        save(path, job)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        fail(path, job, str(exc))


def summaries(log, offset):
    with log.open("rb") as stream:
        stream.seek(offset)
        return [
            m.group()
            for line in stream
            if (m := SUMMARY.search(line.decode(errors="replace")))
        ]


if __name__ == "__main__":
    run(*sys.argv[1:])
