#!/usr/bin/env python3
"""Connect the JARVIS dashboard to an existing Ollama reverse SSH forward."""

import argparse
from pathlib import Path
import re
import subprocess
from tempfile import NamedTemporaryFile


ROOT = Path(__file__).resolve().parents[1]
UNIT = "jarvis-ollama-forward"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, help="Ollama tag from the forwarded server")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9._:/-]{1,200}", args.model):
        parser.error("Use a single Ollama model tag.")

    forward = ROOT / "server" / "logs" / "ollama-forward"
    socket = forward / "api.sock"
    if len(bytes(socket)) >= 108 or "\n" in str(socket):
        parser.error("The repository path cannot be used for a Unix socket.")
    forward.mkdir(mode=0o700, parents=True, exist_ok=True)
    forward.chmod(0o700)

    units = Path.home() / ".config" / "systemd" / "user"
    units.mkdir(parents=True, exist_ok=True)
    socket_file = units / (UNIT + ".socket")
    socket_config = f"""[Unit]
Description=Private Ollama socket for JARVIS

[Socket]
ListenStream={str(socket).replace('%', '%%')}
SocketMode=0600
DirectoryMode=0700
RemoveOnStop=true

[Install]
WantedBy=sockets.target
"""
    restart_socket = socket_file.exists() and socket_file.read_text() != socket_config
    socket_file.write_text(socket_config)
    (units / (UNIT + ".service")).write_text("""[Unit]
Description=Proxy JARVIS Ollama requests to the reverse SSH forward
Requires=jarvis-ollama-forward.socket
After=jarvis-ollama-forward.socket

[Service]
ExecStart=/usr/lib/systemd/systemd-socket-proxyd --exit-idle-time=60s 127.0.0.1:11435
NoNewPrivileges=true
""")
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    if restart_socket:
        subprocess.run(["systemctl", "--user", "stop", UNIT + ".service", UNIT + ".socket"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "--now", UNIT + ".socket"], check=True)

    with NamedTemporaryFile(mode="w", dir=forward, delete=False) as config:
        config.write(args.model + "\n")
    Path(config.name).replace(forward / "model")


if __name__ == "__main__":
    main()
