"""Verify that dashboard turns can switch providers without changing sessions."""

import json
from pathlib import Path
import socket
import sys
import time
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import hermes_workspace as workspace
import ollama_chat


MODEL = "local:test"


def socket_file(path):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as endpoint:
        endpoint.bind(str(path))


def test_switch_providers_and_keep_conversation_history(tmp_path, monkeypatch):
    sessions = {}
    native_turns = []
    local_turns = []
    forward = tmp_path / "ollama-forward"
    forward.mkdir()
    (forward / "model").write_text(MODEL + "\n")
    socket_file(forward / "api.sock")

    def hermes(request):
        path = request.url.path
        body = json.loads(request.content) if request.content else {}
        if path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if path == "/api/sessions" and request.method == "POST":
            sessions[body["id"]] = []
            return httpx.Response(201, json={})
        if path.startswith("/api/sessions/"):
            _, _, _, sid, *suffix = path.split("/")
            if sid not in sessions:
                return httpx.Response(404, json={})
            return httpx.Response(200, json={"data": sessions[sid]} if suffix else {})
        if path == "/v1/runs":
            native_turns.append(body)
            sessions[body["session_id"]].extend([
                {"role": "user", "content": body["input"], "timestamp": time.time()},
                {"role": "assistant", "content": "Codex reply", "timestamp": time.time()},
            ])
            return httpx.Response(202, json={"run_id": f"run_{len(native_turns)}"})
        if path.startswith("/v1/runs/"):
            return httpx.Response(200, json={"status": "completed", "output": "Codex reply"})
        raise AssertionError(path)

    def ollama(request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": MODEL}]})
        assert request.url.path == "/api/chat"
        body = json.loads(request.content)
        assert body["model"] == MODEL and "tools" not in body
        local_turns.append(body)
        return httpx.Response(200, json={"message": {"content": "Local reply"}})

    real_client = httpx.AsyncClient

    def client_for_gateway(**kwargs):
        kwargs.setdefault("transport", httpx.MockTransport(hermes))
        return real_client(**kwargs)

    def local_transport(*, uds):
        assert uds == str(forward / "api.sock")
        return httpx.MockTransport(ollama)

    monkeypatch.setattr(ollama_chat.httpx, "AsyncHTTPTransport", local_transport)
    monkeypatch.setattr(workspace.httpx, "AsyncClient", client_for_gateway)
    monkeypatch.setattr(workspace, "LOGS", tmp_path)
    config = type("Hermes", (), {"base": "http://hermes", "headers": staticmethod(dict)})
    app = FastAPI()
    app.include_router(workspace.routes(lambda: None, config))

    with TestClient(app) as client:
        def send(message, **kwargs):
            payload = {"input": message, "request_id": str(uuid4()), **kwargs}
            receipt = client.post("/api/admin/chat", json=payload)
            assert receipt.status_code == 202, receipt.text
            return receipt.json()["run_id"]

        assert client.get("/api/admin/models").json() == {
            "ollama": MODEL, "status": {"codex": "online", "ollama": "online"},
        }
        assert send("First message") == "run_1"
        request_id = str(uuid4())
        local = send("Second message", request_id=request_id, inference="ollama")
        assert local.startswith("ollama_")
        assert send("Second message", request_id=request_id, inference="ollama") == local
        assert client.post("/api/admin/chat", json={
            "input": "Second message", "request_id": request_id, "inference": "codex",
        }).status_code == 409
        for _ in range(50):
            run = client.get("/api/runs/" + local).json()
            if run["status"] != "running":
                break
            time.sleep(0.01)
        assert run["status"] == "completed" and run["output"] == "Local reply"
        assert run["runtime"] == {"provider": "ollama", "model": MODEL}
        assert len(local_turns) == 1
        assert local_turns[0]["messages"][1:] == [
            {"role": "user", "content": "First message"},
            {"role": "assistant", "content": "Codex reply"},
            {"role": "user", "content": "Second message"},
        ]
        assert send("Third message", inference="codex") == "run_2"
        assert native_turns[0]["session_id"] == native_turns[1]["session_id"]
        prefix = ollama_chat.LOCAL_CONTEXT_PREFIX
        assert native_turns[1]["input"].startswith(prefix)
        assert json.loads(native_turns[1]["input"][len(prefix):]) == {
            "history": [
                {"role": "user", "content": "Second message"},
                {"role": "assistant", "content": "Local reply"},
            ],
            "request": "Third message",
        }
        assert send("Fourth message") == "run_3"
        assert native_turns[2]["input"] == "Fourth message"

        history = client.get("/api/admin/history").json()["messages"]
        assert [msg["text"] for msg in history] == [
            "First message", "Codex reply", "Second message", "Local reply",
            "Third message", "Codex reply", "Fourth message", "Codex reply",
        ]
        assert history[3]["model"] == MODEL
        assert client.get("/api/admin/history", params={"conversation_id": "direct"}).json() == {
            "messages": [],
        }


def test_ollama_requires_authentication_and_configuration(tmp_path, monkeypatch):
    def auth(request: Request):
        if request.headers.get("authorization") != "test":
            raise HTTPException(401)

    monkeypatch.setattr(workspace, "LOGS", tmp_path)
    config = type("Hermes", (), {"base": "http://hermes", "headers": staticmethod(dict)})
    real_client = httpx.AsyncClient
    gateway = httpx.MockTransport(lambda request: httpx.Response(503))
    monkeypatch.setattr(workspace.httpx, "AsyncClient", lambda **kw: real_client(transport=gateway, **kw))
    app = FastAPI()
    app.include_router(workspace.routes(auth, config))
    with TestClient(app) as client:
        turn = {"input": "hello", "request_id": str(uuid4()), "inference": "ollama"}
        assert client.get("/api/admin/models").status_code == 401
        assert client.post("/api/admin/chat", json=turn).status_code == 401
        assert client.get("/api/admin/models", headers={"authorization": "test"}).json() == {
            "ollama": None, "status": {"codex": "offline", "ollama": "unconfigured"},
        }
        assert client.post("/api/admin/chat", headers={"authorization": "test"}, json=turn).status_code == 503


def test_model_selection_requests_ssh_and_inference_uses_it_once(tmp_path, monkeypatch):
    import asyncio

    forward = tmp_path / "ollama-forward"
    forward.mkdir()
    request_file = forward / "ssh-request"
    request_file.touch()
    socket_file(forward / "api.sock")
    chats = []

    def transport(*, uds):
        def backend(request):
            if uds.endswith("/api.sock"):
                raise httpx.ConnectError("Reverse forward disconnected")
            assert uds == str(forward / "ssh.sock")
            if request.url.path == "/api/tags":
                return httpx.Response(200, json={"models": [{"name": MODEL}]})
            assert request.url.path == "/api/chat"
            chats.append(json.loads(request.content))
            return httpx.Response(200, json={"message": {"content": "SSH reply"}})

        return httpx.MockTransport(backend)

    monkeypatch.setattr(ollama_chat.httpx, "AsyncHTTPTransport", transport)
    provider = ollama_chat.OllamaChat(tmp_path, None)

    async def turn():
        assert await provider.availability(MODEL) == "offline"
        assert request_file.read_bytes() == b""
        assert await provider.availability(MODEL, connect=True) == "offline"
        assert request_file.read_bytes() == b"\n"
        socket_file(forward / "ssh.sock")
        assert await provider.availability(MODEL) == "online"
        assert await provider.complete(MODEL, [], "hello") == "SSH reply"
        assert len(chats) == 1

    asyncio.run(turn())
