"""Contract tests for the Hermes workspace routes and the retained Kali lab."""

import json
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "deploy"))
import hermes_lab
import hermes_workspace as workspace
import init as deployment


def test_chat_uses_native_sessions_and_reuses_retried_runs(monkeypatch, tmp_path):
    project = str(uuid4())
    runs = []
    sessions = set()

    def gateway(request):
        p = request.url.path
        if p == "/api/sessions" and request.method == "POST":
            sessions.add(json.loads(request.content)["id"])
            return httpx.Response(201, json={"ok": True})
        if p.startswith("/api/sessions/"):
            return httpx.Response(
                200 if p.rsplit("/", 1)[1] in sessions else 404, json={}
            )
        if p == "/v1/runs" and request.method == "POST":
            runs.append(
                (request.headers["Idempotency-Key"], json.loads(request.content))
            )
            return httpx.Response(202, json={"run_id": f"run_{len(runs)}"})
        if p.startswith("/v1/runs/") and request.method == "GET":
            return httpx.Response(200, json={"status": "completed", "output": "hello"})
        raise AssertionError(p)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        workspace.httpx,
        "AsyncClient",
        lambda **kw: real_client(**kw, transport=httpx.MockTransport(gateway)),
    )
    monkeypatch.setattr(workspace, "LOGS", tmp_path)
    monkeypatch.setattr(
        workspace, "project_io", lambda *args, **kwargs: {"id": project}
    )
    config = type(
        "Hermes", (), {"base": "http://hermes", "headers": staticmethod(dict)}
    )
    app = FastAPI()
    app.include_router(workspace.routes(lambda: None, config))
    with TestClient(app) as client:
        chats = client.get("/api/admin/conversations").json()
        assert chats["conversations"][:2] == [
            {"id": "default", "title": "Main chat"},
            {"id": "direct", "title": "Direct chat"},
        ]
        data = {"input": "hello", "request_id": str(uuid4()), "mission_id": project}
        one = client.post("/api/admin/chat", json=data)
        two = client.post("/api/admin/chat", json=data)
        assert one.status_code == two.status_code == 202
        assert one.json() == two.json()
        assert len(runs) == 1 and runs[0][1]["input"] == "hello"
        assert runs[0][1]["session_id"] == "jarvis-project-" + project
        assert runs[0][1]["instructions"] == workspace.PROMPT + workspace.PROJECT_PROMPT
        assert (
            client.post(
                "/api/admin/chat", json={**data, "input": "different"}
            ).status_code
            == 409
        )
        other = client.post(
            "/api/admin/conversations",
            json={"id": str(uuid4()), "mission_id": str(uuid4())},
        ).json()
        assert (
            client.get(
                "/api/admin/history",
                params={"mission_id": project, "conversation_id": other["id"]},
            ).status_code
            == 404
        )
        general = client.post("/api/admin/chat", json={"input": "hello", "request_id": str(uuid4())})
        direct = client.post("/api/chat", json={"input": "hello"})
        assert general.status_code == 202 and direct.status_code == 200
        assert [run["instructions"] for _, run in runs[1:]] == [workspace.PROMPT] * 2
        assert workspace.PROMPT.startswith("You are JARVIS, the operator’s master orchestrator.")


def test_changed_profile_refreshes_continuing_sessions_once(monkeypatch, tmp_path):
    profile = tmp_path / "hermes"
    profile.mkdir()
    monkeypatch.setattr(deployment, "RUNTIME", tmp_path)
    monkeypatch.setattr(deployment, "PROFILE", profile)
    source = (deployment.HERE / "hermes.SOUL.md").read_text()
    calls = []

    def refresh(argv, *, cwd, check):
        assert check and cwd == deployment.HERE
        assert "hermes" in argv and argv[-3:] == ["sessions", "refresh-prompts", "--json"]
        calls.append(argv)
        if len(calls) == 1:
            raise subprocess.CalledProcessError(1, argv)

    monkeypatch.setattr(deployment.subprocess, "run", refresh)
    with pytest.raises(subprocess.CalledProcessError):
        deployment.install_prompt(refresh_sessions=True)
    assert (profile / "SOUL.md").read_text() == source
    deployment.install_prompt(refresh_sessions=True)
    deployment.install_prompt(refresh_sessions=True)
    assert len(calls) == 2
    (profile / "SOUL.md").write_text("Earlier profile instructions")
    deployment.install_prompt(refresh_sessions=True)
    assert len(calls) == 3 and (profile / "SOUL.md").read_text() == source


def test_workspace_info_reports_shared_container_for_existing_projects(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(hermes_lab, "HOME_DIR", tmp_path)
    monkeypatch.setenv("JARVIS_PROJECT_CONTAINER", "kali-cli-sandbox")
    monkeypatch.setattr(hermes_lab.socket, "gethostname", lambda: "test-hostname")

    for folder in ("First project", "Second project"):
        (tmp_path / folder).mkdir()
        assert hermes_lab.project_tool({"folder": folder}, {"action": "info"}) == {
            "container": "kali-cli-sandbox",
            "hostname": "test-hostname",
            "shared_container": True,
            "workspace": str(tmp_path / folder),
        }

    with pytest.raises(FileNotFoundError):
        hermes_lab.project_tool({"folder": "Missing project"}, {"action": "info"})
    with pytest.raises(ValueError, match="Use the info action"):
        hermes_lab.project_tool(
            {"folder": "First project"}, {"action": "command", "command": "hostname -f"}
        )
    run = hermes_lab.project_tool(
        {"folder": "First project"}, {"action": "command", "command": "hostname"}
    )
    assert run["exit_code"] == 0
    assert run["output"].strip() == hermes_lab.os.uname().nodename


def test_files_reject_links_and_parent_traversal(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(hermes_lab, "HOME_DIR", tmp_path)
    folder = tmp_path / "My Lab"
    folder.mkdir()
    elsewhere = tmp_path / "Other"
    elsewhere.mkdir()
    (elsewhere / "secret").write_text("different project")
    (folder / "link").symlink_to(elsewhere, target_is_directory=True)
    (folder / "escape").symlink_to(elsewhere / "secret")
    record = {"folder": folder.name}
    for path in ("../Other/secret", "/etc/hostname", "link/secret", "escape"):
        with pytest.raises((ValueError, OSError)):
            hermes_lab.project_tool(record, {"action": "read", "path": path})
    from os import link, mkfifo

    link(elsewhere / "secret", folder / "hardlink")
    mkfifo(folder / "pipe")
    with monkeypatch.context() as patch:
        patch.setattr(hermes_lab.os, "geteuid", lambda: 0)
        for unsafe in ("pipe", "hardlink"):
            with pytest.raises(ValueError):
                hermes_lab.project_tool(record, {"action": "read", "path": unsafe})
    hermes_lab.project_tool(
        record, {"action": "write", "path": "note", "text": "one two"}
    )
    result = hermes_lab.project_tool(
        record, {"action": "command", "command": "wc", "path": "note"}
    )
    assert result["exit_code"] == 0 and result["output"].split()[1] == "2"


def test_project_creation_retry_and_collision(tmp_path, monkeypatch):
    monkeypatch.setattr(hermes_lab, "HOME_DIR", tmp_path)
    monkeypatch.setattr(hermes_lab, "RECORDS", tmp_path / ".records")
    hermes_lab.RECORDS.mkdir()
    calls = []

    def manage(home, action, namespace, project, name, short):
        (home / name).mkdir()
        calls.append(project)
        return name

    monkeypatch.setattr(hermes_lab, "manage", manage)
    project = str(uuid4())
    one = hermes_lab.create(project, "My Lab")
    assert one == hermes_lab.create(project, "My Lab")
    assert calls == [project] and one["folder"] == one["name"] == "My Lab"
    with pytest.raises(FileExistsError):
        hermes_lab.create(str(uuid4()), "My Lab")
    with pytest.raises(ValueError):
        hermes_lab.create(str(uuid4()), "../escape")
    assert len(calls) == 1


def test_network_commands_are_single_host_and_preserve_the_real_output(monkeypatch):
    import lab_network
    from types import SimpleNamespace

    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        output = (
            b"192.0.2.4 STREAM example.com\n"
            if argv[0].endswith("getent")
            else b"3 packets transmitted, 0 received\n"
        )
        return SimpleNamespace(
            returncode=0 if argv[0].endswith("getent") else 1, stdout=output
        )

    monkeypatch.setattr(lab_network.subprocess, "run", run)
    assert lab_network.named_hosts(
        "Ping EXAMPLE.com. Look up https://example.com:443/."
    ) == ["example.com"]
    result = lab_network.connectivity("ping", "example.com")
    assert result["exit_code"] == 1 and "0 received" in result["output"]
    assert calls[-1] == [
        "/usr/bin/ping",
        "-n",
        "-c",
        "3",
        "-W",
        "2",
        "-w",
        "8",
        "192.0.2.4",
    ]
    with pytest.raises(ValueError):
        lab_network.connectivity("ping", "one.example two.example")
    with pytest.raises(ValueError):
        lab_network.connectivity("ping", "--help")
    with pytest.raises(ValueError):
        lab_network.connectivity("ping", "224.0.0.1")


def test_hires_survive_reads_and_duplicate_requests(tmp_path, monkeypatch):
    monkeypatch.setattr(hermes_lab, "STATE", tmp_path)
    (tmp_path / "lock").touch()
    request = {
        "action": "team_hire",
        "name": "Systems",
        "role": "Lab administration",
        "conversation": "owner-chat",
    }
    hire = hermes_lab.dispatch("work", request)
    again = hermes_lab.dispatch("work", {**request, "name": "systems"})
    assert hire["created"] and not again["created"]
    assert again["employee"] == hire["employee"]
    assert hermes_lab.dispatch("control", {"action": "team_list"}) == [hire["employee"]]


def test_team_view_uses_the_real_project_lineage(monkeypatch, tmp_path):
    scope = str(uuid4())
    root = "jarvis-project-" + scope
    emp = {"name": "Systems", "role": "Connectivity", "id": str(uuid4()), "hired_at": 1}
    marker = emp["id"].replace("-", "")[:16]
    children = [
        {
            "id": "child",
            "parent_session_id": root,
            "source": "subagent",
            "title": f"Subagent: [{marker}] Test",
            "started_at": 1,
            "ended_at": 2,
        },
        {
            "id": "nested",
            "parent_session_id": "child",
            "source": "subagent",
            "title": "Subagent: Verdict",
            "started_at": 2,
            "ended_at": 3,
        },
        {
            "id": "unrelated",
            "parent_session_id": "other",
            "source": "subagent",
            "title": "Other project",
        },
    ]
    real = httpx.AsyncClient

    running = {}

    def response(req):
        if req.url.path == "/health/detailed":
            return httpx.Response(
                200, json={"api_server": {"active_runs": len(running)}}
            )
        if req.url.path.startswith("/v1/runs/"):
            return httpx.Response(
                200, json={"status": running[req.url.path.split("/")[-1]]}
            )
        assert (
            req.url.path == "/api/sessions"
            and req.url.params["include_children"] == "true"
        )
        second = req.url.params["offset"] != "0"
        return httpx.Response(
            200,
            json={
                "data": children[1:] if second else children[:1],
                "has_more": not second,
            },
        )

    monkeypatch.setattr(
        workspace.httpx,
        "AsyncClient",
        lambda **kw: real(**kw, transport=httpx.MockTransport(response)),
    )
    monkeypatch.setattr(workspace, "LOGS", tmp_path)
    activity_available = True

    def project_io(action, **kwargs):
        if action == "activity" and not activity_available:
            raise HTTPException(400, "Invalid command activity log.")
        return {
            "team_list": [emp],
            "project": {"id": scope},
            "activity": [
                {
                    "worker_session": "child",
                    "command": "ping",
                    "target": "example.com",
                    "exit_code": 0,
                }
            ],
        }[action]

    monkeypatch.setattr(
        workspace,
        "project_io",
        project_io,
    )
    cfg = type("Hermes", (), {"base": "http://hermes", "headers": staticmethod(dict)})
    app = FastAPI()
    app.include_router(workspace.routes(lambda: None, cfg))
    with TestClient(app) as client:
        assert client.get("/api/team").json() == {
            "employees": [emp],
            "workers": [],
            "jarvis_activity": "idle",
        }
        data = client.get("/api/team", params={"mission_id": scope}).json()
        assert [(w["id"], w["employee"], w["task"]) for w in data["workers"]] == [
            ("nested", None, "Verdict"),
            ("child", "Systems", "Test"),
        ]
        assert data["jarvis_activity"] == "idle" and not any(
            w["active"] for w in data["workers"]
        )
        with workspace.db() as db:
            db.execute(
                "INSERT INTO hermes_turns VALUES (?,?,?,?,?,?)",
                ("id", "default", scope, "hash", "run_1", root),
            )
        children[0]["ended_at"] = None
        running["run_1"] = "running"
        data = client.get("/api/team", params={"mission_id": scope}).json()
        assert data["jarvis_activity"] == "active"
        assert [(w["id"], w["active"]) for w in data["workers"]] == [
            ("nested", False),
            ("child", True),
        ]
        running["run_1"] = "waiting_for_approval"
        activity_available = False
        data = client.get("/api/team", params={"mission_id": scope}).json()
        assert data["jarvis_activity"] == "waiting"
        assert data["activity_notice"] == "Project command history is unavailable."
        assert [(w["id"], w["last_command"]) for w in data["workers"]] == [
            ("nested", None),
            ("child", None),
        ]


def test_network_request_remains_bound_to_the_owners_conversation(
    monkeypatch, tmp_path
):
    project = str(uuid4())
    monkeypatch.setattr(hermes_lab, "STATE", tmp_path)
    monkeypatch.setattr(hermes_lab, "RECORDS", tmp_path / "records")
    hermes_lab.RECORDS.mkdir()
    (tmp_path / "lock").touch()
    hermes_lab.store(
        hermes_lab.RECORDS / (project + ".json"),
        {"id": project, "name": "Lab", "folder": "Lab"},
    )
    common = {"project": project, "conversation": "owner-session"}
    hermes_lab.dispatch(
        "control",
        {**common, "action": "remember_hosts", "text": "Please ping example.com."},
    )
    for extra in ({"conversation": "second-session"}, {"target": "different.example"}):
        with pytest.raises(ValueError, match="named by the owner"):
            hermes_lab.dispatch(
                "work",
                {
                    **common,
                    "action": "command",
                    "command": "ping",
                    "target": "example.com",
                    **extra,
                },
            )
    assert json.loads((hermes_lab.RECORDS / (project + ".hosts")).read_text()) == {
        "owner-session": ["example.com"]
    }


def test_systems_maintenance_delegation_and_receipts(tmp_path, monkeypatch):
    import lab_maintenance as maintenance
    import importlib.util
    from types import SimpleNamespace

    monkeypatch.setattr(maintenance, "STATE", tmp_path)
    monkeypatch.setattr(maintenance, "RECORDS", tmp_path)
    monkeypatch.setattr(hermes_lab, "STATE", tmp_path)
    monkeypatch.setattr(hermes_lab, "RECORDS", tmp_path)
    monkeypatch.setattr(maintenance.os, "geteuid", lambda: 0)
    (tmp_path / "lock").touch()
    scope = str(uuid4())
    hermes_lab.store(
        tmp_path / (scope + ".json"), {"id": scope, "folder": "My project"}
    )
    root = "jarvis-project-" + scope
    employee = hermes_lab.dispatch(
        "work",
        {
            "action": "team_hire",
            "name": "Systems",
            "role": "OS maintenance",
            "conversation": root,
        },
    )["employee"]
    spec = importlib.util.spec_from_file_location(
        "jarvis_lab_workspace_fixture", ROOT / "hermes-plugin/jarvis_lab/__init__.py"
    )
    plugin = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, plugin)
    spec.loader.exec_module(plugin)

    def identity(caller, direct_worker=False):
        if direct_worker and caller == root:
            raise ValueError("Container maintenance requires a worker")
        return root, "api_server"

    monkeypatch.setattr(plugin, "root_session", identity)
    monkeypatch.setattr(
        plugin, "lab", lambda request: hermes_lab.dispatch("work", request)
    )
    assignment = json.loads(
        plugin.team(
            {"action": "prepare_assignment", "name": "Systems", "task": "Upgrade"},
            session_id=root,
        )
    )["arguments"]["tasks"][0]
    assert assignment["goal"].startswith(
        "[" + employee["id"].replace("-", "")[:16] + "]"
    )
    runtime = dict(
        parent_session_id=root, child_session_id="child", child_goal=assignment["goal"]
    )
    worker = {"conversation": root, "worker_session": "child"}
    assert hermes_lab.lab_uid(scope, worker) == 1000
    plugin.bind_delegated_worker(**(runtime | {"parent_subagent_id": "another-worker"}))
    plugin.bind_delegated_worker(
        **(runtime | {"child_goal": assignment["goal"] + " from someone else"})
    )
    assert hermes_lab.lab_uid(scope, worker) == 1000
    plugin.bind_delegated_worker(**runtime)
    plugin.bind_delegated_worker(**runtime)
    assert hermes_lab.lab_uid(scope, worker) == 0
    for forged in (
        worker | {"conversation": root + "-other"},
        worker | {"worker_session": root},
        {"conversation": root, "uid": 0, "name": "Systems"},
    ):
        assert hermes_lab.lab_uid(scope, forged) == 1000
    assert hermes_lab.lab_uid(str(uuid4()), worker) == 1000
    plugin.bind_delegated_worker(**(runtime | {"child_session_id": "another-worker"}))
    assert (
        hermes_lab.lab_uid(scope, worker | {"worker_session": "another-worker"}) == 1000
    )
    import re

    ticket = re.search(r"assignment=([0-9a-f-]{36})", assignment["context"])[1]
    args = {"action": "start", "assignment": ticket}
    assert "error" in json.loads(plugin.maintenance(args, session_id=root))
    with pytest.raises(ValueError, match="belongs"):
        maintenance.request(scope, root + "-elsewhere", "child", ticket, True)
    calls = []

    def apt(argv, **kw):
        assert kw["env"] == maintenance.ENV and kw["cwd"] == "/"
        calls.append(argv)
        if argv[0] != "/usr/bin/dpkg":
            kw["stdout"].write(b"Reading package lists...\n")
        events = hermes_lab.dispatch(
            "control", {"action": "activity", "project": scope}
        )
        assert events[-1]["exit_code"] is None
        if argv[0] != "/usr/bin/dpkg":
            assert "Reading package lists" in events[-1]["result"]
        if "upgrade" in argv:
            kw["stdout"].write(
                b"0 upgraded, 0 newly installed, 0 to remove and 0 not upgraded.\n"
            )
        return SimpleNamespace(returncode=0)

    def launch(argv, **kw):
        assert kw["pass_fds"] and kw["env"] == maintenance.ENV
        maintenance.run(*argv[-2:])

    monkeypatch.setattr(maintenance.subprocess, "run", apt)
    monkeypatch.setattr(maintenance.subprocess, "Popen", launch)
    result = json.loads(plugin.maintenance(args, session_id="child"))
    again = json.loads(plugin.maintenance(args, session_id="child"))
    assert result == again and result["state"] == "completed" and result["uid"] == 0
    assert [argv for _, argv in maintenance.STEPS] == calls
    assert result["checks"]["remaining"]["summary"].startswith("0 upgraded")
    assert result["checks"]["audit"]["exit_code"] == 0
    assert "error" in json.loads(plugin.maintenance(args, session_id="other-child"))
    audit = hermes_lab.dispatch("control", {"action": "activity", "project": scope})
    assert {ev["worker_session"] for ev in audit} == {"child"}
    assert any(ev["command"] == "dpkg --audit" and ev["exit_code"] == 0 for ev in audit)
    maintenance.remove(scope)
    assert not maintenance.directory(scope).exists()


def test_failed_package_refresh_does_not_upgrade(tmp_path, monkeypatch):
    import lab_maintenance as m
    from types import SimpleNamespace

    monkeypatch.setattr(m, "STATE", tmp_path)
    monkeypatch.setattr(m, "RECORDS", tmp_path)
    monkeypatch.setattr(m.os, "geteuid", lambda: 0)
    scope = str(uuid4())
    key = m.issue(scope, "root", "employee")
    path = m.directory(scope) / (key + ".json")
    m.save(path, m.read(path) | {"state": "running", "worker": "child"})
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        kw["stdout"].write(b"Index verification failed.\n")
        return SimpleNamespace(returncode=100)

    monkeypatch.setattr(m.subprocess, "run", run)
    m.run(scope, key)
    assert calls == [m.STEPS[0][1]]
    result = m.request(scope, "root", "child", key, False)
    assert (
        result["state"] == "failed"
        and result["exit_code"] == 100
        and "verification failed" in result["error"]
    )


def test_activity_stream_sends_changed_snapshots(monkeypatch):
    import asyncio

    snapshots = iter([
        [{"result": "FIRST"}],
        [{"result": "FIRST"}],
        [{"result": "FIRST\nSECOND"}],
    ])

    def project_io(action, **kwargs):
        assert action == "activity"
        assert kwargs["project"] == "test-project"
        return next(snapshots)

    monkeypatch.setattr(
        workspace, "project_io", project_io
    )

    async def check():
        async def disconnected():
            return False

        stream = workspace.activity_event_stream(
            "test-project",
            disconnected,
            interval=0,
            heartbeat=0
        )

        try:
            first = await anext(stream)
            heartbeat = await anext(stream)
            second = await anext(stream)

            assert "event: activity" in first
            assert "FIRST" in first

            assert heartbeat == ": heartbeat\n\n"

            assert "event: activity" in second
            assert "SECOND" in second

        finally:
            await stream.aclose()

    asyncio.run(check())


def test_activity_stream_stops_after_disconnect(monkeypatch):
    import asyncio

    def unexpected(*args, **kwargs):
        pytest.fail("Disconnected stream accessed runtime")

    monkeypatch.setattr(
        workspace, "project_io", unexpected
    )

    async def check():
        async def disconnected():
            return True

        stream = workspace.activity_event_stream(
            "test-project", disconnected
        )

        with pytest.raises(StopAsyncIteration):
            await anext(stream)

    asyncio.run(check())


def test_activity_stream_requires_authentication():
    def deny():
        raise HTTPException(401, "Authentication required")

    config = type(
        "Hermes", (),
        {
            "base": "http://hermes",
            "headers": staticmethod(dict)
        }
    )

    app = FastAPI()
    app.include_router(workspace.routes(deny, config))

    with TestClient(app) as client:
        response = client.get(
            "/api/projects/" +
            str(uuid4()) +
            "/activity/stream"
        )

        assert response.status_code == 401


def test_activity_stream_handles_runtime_failure(monkeypatch):
    import asyncio

    def unavailable(*args, **kwargs):
        raise HTTPException(503, "Runtime unavailable")

    monkeypatch.setattr(
        workspace, "project_io", unavailable
    )

    async def check():
        async def disconnected():
            return False

        stream = workspace.activity_event_stream(
            "test-project", disconnected
        )

        event = await anext(stream)

        assert "event: activity-error" in event

        with pytest.raises(StopAsyncIteration):
            await anext(stream)

    asyncio.run(check())
