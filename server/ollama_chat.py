"""Conversation turns sent over the operator's private Ollama forwards."""

import asyncio
from contextlib import closing
import json
import time
from uuid import uuid4

import httpx


LOCAL_CONTEXT_PREFIX = "JARVIS_LOCAL_CHAT_CONTEXT:\n"
MAX_CONTEXT_CHARS = 24000
MAX_REPLY_CHARS = 16000
INFERENCE_TIMEOUT = 180
PROBE_TIMEOUT = 2
SSH_START_TIMEOUT = 7


def initialize(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS ollama_turns (
            request_id TEXT PRIMARY KEY, run_id TEXT UNIQUE NOT NULL, scope TEXT NOT NULL,
            sid TEXT NOT NULL, model TEXT NOT NULL, input_hash TEXT NOT NULL, input TEXT NOT NULL,
            status TEXT NOT NULL, created_at REAL NOT NULL, finished_at REAL,
            output TEXT, error TEXT
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS ollama_turns_session ON ollama_turns(sid, created_at)")
    db.execute("""
        CREATE TABLE IF NOT EXISTS codex_local_context (
            request_id TEXT PRIMARY KEY, scope TEXT NOT NULL, input_hash TEXT NOT NULL,
            context_json TEXT NOT NULL
        )
    """)


def recent_messages(messages):
    """Keep the most recent visible dialogue within the inference input budget."""
    remaining = MAX_CONTEXT_CHARS
    kept = []
    for row in reversed(messages):
        if not remaining:
            break
        text = row["text"][-remaining:]
        kept.append({"role": row["role"], "content": text})
        remaining -= len(text)
    return list(reversed(kept))


def original_input(text):
    if text.startswith(LOCAL_CONTEXT_PREFIX):
        try:
            payload = json.loads(text[len(LOCAL_CONTEXT_PREFIX):])
        except ValueError:
            return text
        if isinstance(payload, dict) and isinstance(payload.get("request"), str):
            return payload["request"]
    return text


class OllamaChat:
    def __init__(self, logs, connect):
        self.directory = logs / "ollama-forward"
        self.connect = connect
        self.tasks = {}

    def model(self):
        try:
            name = (self.directory / "model").read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            return None
        return name if name and len(name) <= 200 and not any(char.isspace() for char in name) else None

    def client(self, socket, timeout):
        return httpx.AsyncClient(
            base_url="http://ollama",
            transport=httpx.AsyncHTTPTransport(uds=str(socket)),
            timeout=httpx.Timeout(timeout, connect=min(timeout, 5)),
            trust_env=False,
        )

    async def connected_socket(self, model):
        for name in ("api.sock", "ssh.sock"):
            socket = self.directory / name
            if not socket.is_socket():
                continue
            try:
                async with asyncio.timeout(PROBE_TIMEOUT), self.client(socket, PROBE_TIMEOUT) as client:
                    response = await client.get("/api/tags")
                    response.raise_for_status()
                    models = response.json().get("models", [])
                    if any(row.get("name") == model for row in models):
                        return socket
            except (httpx.HTTPError, TimeoutError, ValueError, AttributeError, TypeError):
                continue
        return None

    def request_tunnel(self):
        try:
            # Closing the writable file signals the dedicated systemd user path.
            with (self.directory / "ssh-request").open("r+b") as request:
                request.write(b"\n")
        except OSError:
            return False
        return True

    async def availability(self, model, *, connect=False):
        if not model:
            return "unconfigured"
        if await self.connected_socket(model):
            return "online"
        if connect:
            self.request_tunnel()
        return "offline"

    async def inference_socket(self, model):
        socket = await self.connected_socket(model)
        if socket:
            return socket
        if not self.request_tunnel():
            raise TimeoutError("Ollama forward unavailable")
        async with asyncio.timeout(SSH_START_TIMEOUT):
            while True:
                await asyncio.sleep(.5)
                socket = await self.connected_socket(model)
                if socket:
                    return socket

    def active(self, sid=None, scope=None):
        where, parameters = "", ()
        if sid is not None:
            where, parameters = "AND sid=?", (sid,)
        elif scope:
            where, parameters = "AND scope=?", (scope,)
        with closing(self.connect()) as db:
            running = db.execute(
                "SELECT run_id, sid FROM ollama_turns WHERE status='running' " + where,
                parameters,
            ).fetchall()
        active = {}
        for row in running:
            if row["run_id"] in self.tasks:
                active[row["sid"]] = "running"
            else:
                self.finish(row["run_id"], "interrupted", error="The dashboard restarted during local inference.")
        return active

    def dialogue(self, sid, after=None):
        params = (sid,) if after is None else (sid, after)
        status_filter = "status<>'running'" if after is None else "status='completed' AND finished_at>?"
        with closing(self.connect()) as db:
            rows = db.execute("""
                SELECT input, output, created_at, finished_at, model FROM ollama_turns
                WHERE sid=? AND
            """ + status_filter + " ORDER BY created_at DESC LIMIT 100", params).fetchall()
        messages = []
        for row in reversed(rows):
            messages.append({"role": "user", "text": row["input"], "timestamp": row["created_at"]})
            if row["output"]:
                messages.append({
                    "role": "assistant", "text": row["output"], "timestamp": row["finished_at"],
                    "model": row["model"],
                })
        return messages

    def launch(self, *, key, scope, sid, digest, text, model, history):
        run_id = "ollama_" + uuid4().hex
        with closing(self.connect()) as db, db:
            db.execute("""
                INSERT INTO ollama_turns (request_id, run_id, scope, sid, model,
                                         input_hash, input, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'running', ?)
            """, (key, run_id, scope, sid, model, digest, text, time.time()))
        task = asyncio.create_task(self.infer(run_id, model, history, text))
        self.tasks[run_id] = task
        task.add_done_callback(lambda _: self.tasks.pop(run_id, None))
        return run_id

    async def infer(self, run_id, model, history, text):
        try:
            answer = await self.complete(model, history, text)
        except asyncio.CancelledError:
            self.finish(run_id, "interrupted", error="Local inference was interrupted.")
            raise
        except (httpx.RequestError, TimeoutError):
            self.finish(run_id, "failed", error="The local Ollama tunnel did not respond.")
        except (httpx.HTTPStatusError, ValueError, TypeError, AttributeError):
            self.finish(run_id, "failed", error="Local Ollama did not return a reply for the selected model.")
        else:
            self.finish(run_id, "completed", output=answer)

    async def complete(self, model, history, text):
        system = (
            "You are JARVIS's local chat model. Answer using the available conversation. "
            "This mode provides text replies. Do not claim to have called tools or taken actions."
        )
        messages = [
            {"role": "system", "content": system},
            *recent_messages(history),
            {"role": "user", "content": text},
        ]
        socket = await self.inference_socket(model)
        async with asyncio.timeout(INFERENCE_TIMEOUT), self.client(socket, INFERENCE_TIMEOUT) as client:
            response = await client.post("/api/chat", json={
                "model": model, "messages": messages, "stream": False, "think": False,
                "options": {"num_ctx": 16384, "num_predict": 1024},
            })
            response.raise_for_status()
            answer = response.json().get("message", {}).get("content")
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError("Empty Ollama reply.")
        return answer.strip()[:MAX_REPLY_CHARS]

    def finish(self, run_id, status, *, output=None, error=None):
        with closing(self.connect()) as db, db:
            db.execute("""
                UPDATE ollama_turns SET status=?, finished_at=?, output=?, error=?
                WHERE run_id=? AND status='running'
            """, (status, time.time(), output, error, run_id))

    def status(self, run_id):
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT status, output, error, model FROM ollama_turns WHERE run_id=?", (run_id,)
            ).fetchone()
        if row is None:
            return None
        if row["status"] == "running" and run_id not in self.tasks:
            self.finish(run_id, "interrupted", error="The dashboard restarted during local inference.")
            return self.status(run_id)
        return {
            "run_id": run_id, "status": row["status"], "output": row["output"], "error": row["error"],
            "runtime": {"provider": "ollama", "model": row["model"]},
        }

    def stop(self, run_id):
        task = self.tasks.get(run_id)
        if task is not None:
            self.finish(run_id, "cancelled")
            task.cancel()
        return self.status(run_id)
