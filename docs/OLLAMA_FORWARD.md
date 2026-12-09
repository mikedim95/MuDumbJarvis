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
using its existing logs mount.

Choose **Codex** or **Local Ollama** in the top-right of the conversation. The next message
uses the chosen model, and the dashboard remembers the choice per conversation in
the current browser. Both models receive recent dialogue from the open
conversation. Select **Codex** for project tools and agent work. Local turns are
stored in the dashboard's existing SQLite database. The dots show whether the
Codex gateway and the configured Ollama model are reachable.

## On-demand SSH connection

If Kali can reach OpenSSH on the Ollama machine, configure the user service with
an existing key and pinned known-hosts file.

```sh
python3 deploy/install-ollama-forward.py --model '<Ollama tag>' \
  --ssh-host '<Ollama SSH address>' --ssh-port 2222 --ssh-user '<SSH user>' \
  --ssh-key ~/.ssh/ollama-lan/ollama-lan-ed25519 \
  --ssh-known-hosts ~/.ssh/ollama-lan/ollama-known-hosts
```

When the reverse forward is unavailable, selecting **Local Ollama** requests a
local SSH forward to Ollama's loopback port 11434. The user service keeps the
connection alive and reconnects after disconnection. The dashboard accesses it
through `server/logs/ollama-forward/ssh.sock`. The SSH key stays on the Docker
host. Reachability of the SSH address is required for this fallback.

Check the user service with
`systemctl --user status jarvis-ollama-ssh.path jarvis-ollama-ssh.service`.
To stop on-demand forwarding, disable `jarvis-ollama-ssh.path`, stop
`jarvis-ollama-ssh.service` and remove `server/logs/ollama-forward/ssh-request`.

To disable the local option while keeping its chat history, remove
`server/logs/ollama-forward/model`, then run:

```sh
systemctl --user disable --now jarvis-ollama-forward.socket
systemctl --user stop jarvis-ollama-forward.service
```
