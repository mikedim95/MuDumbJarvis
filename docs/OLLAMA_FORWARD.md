# Local Ollama in JARVIS

The dashboard can use a model served through an existing SSH reverse forward at
`127.0.0.1:11435` on the Docker host. Run the setup as the user who owns the
JARVIS checkout and runs the Docker deployment (UID 1000 in the Compose setup).

```sh
curl -fsS http://127.0.0.1:11435/api/tags
python3 deploy/install-ollama-forward.py --model '<tag from api/tags>'
docker compose -f deploy/compose.yaml --env-file deploy/.env up -d --build --no-deps jarvis
```

The installer enables a systemd user socket that proxies requests to the loopback
forward. The dashboard reaches it through `server/logs/ollama-forward/api.sock`,
using its existing logs mount. Keep the existing SSH reverse forward running.

Choose **Codex** or **Local Ollama (chat)** above the message box. The next message
uses the chosen model, and the dashboard remembers the choice per conversation in
the current browser. Both models receive recent dialogue from the open
conversation. Select **Codex** for project tools and agent work. Local turns are
stored in the dashboard's existing SQLite database.

To disable the local option while keeping its chat history, remove
`server/logs/ollama-forward/model`, then run:

```sh
systemctl --user disable --now jarvis-ollama-forward.socket
systemctl --user stop jarvis-ollama-forward.service
```
