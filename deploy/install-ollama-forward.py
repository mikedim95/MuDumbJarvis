#!/usr/bin/env python3
"""Install the private Ollama socket and optional on-demand SSH forward."""

import argparse
import json
from pathlib import Path
import re
import subprocess
from tempfile import NamedTemporaryFile


ROOT = Path(__file__).resolve().parents[1]
UNIT = "jarvis-ollama-forward"
SSH_UNIT = "jarvis-ollama-ssh"


def systemd_arg(value):
    return json.dumps(str(value).replace("%", "%%").replace("$", "$$"), ensure_ascii=False)


def configure_ssh(args, forward, units):
    request = forward / "ssh-request"
    socket = forward / "ssh.sock"
    command = [
        "/usr/bin/ssh", "-F", "/dev/null", "-N", "-T",
        "-l", args.ssh_user, "-p", args.ssh_port, "-i", args.ssh_key,
        "-L", f"{socket}:127.0.0.1:11434",
        "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
        "-o", "ExitOnForwardFailure=yes", "-o", "ConnectTimeout=5",
        "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=3",
        "-o", "StreamLocalBindMask=0177", "-o", "StreamLocalBindUnlink=yes",
        "-o", "StrictHostKeyChecking=yes",
        "-o", "UserKnownHostsFile=" + json.dumps(str(args.ssh_known_hosts), ensure_ascii=False),
        "--", args.ssh_host,
    ]
    service_config = f"""[Unit]
Description=Reconnect the JARVIS Ollama SSH forward
StartLimitIntervalSec=0

[Service]
ExecStart={' '.join(map(systemd_arg, command))}
ExecStopPost=/usr/bin/rm -f -- {systemd_arg(socket)}
Restart=always
RestartSec=20s
TimeoutStopSec=5s
NoNewPrivileges=true
"""
    service_file = units / (SSH_UNIT + ".service")
    changed = service_file.exists() and service_file.read_text() != service_config
    service_file.write_text(service_config)
    if not request.exists():
        request.touch(mode=0o600)
    (units / (SSH_UNIT + ".path")).write_text(f"""[Unit]
Description=Start the Ollama SSH forward when requested by JARVIS

[Path]
PathChanged={str(request).replace('%', '%%')}

[Install]
WantedBy=default.target
""")
    return changed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, help="Ollama tag from the forwarded server")
    parser.add_argument("--ssh-host", help="Host running Ollama and OpenSSH")
    parser.add_argument("--ssh-port", type=int, default=22)
    parser.add_argument("--ssh-user")
    parser.add_argument("--ssh-key", type=Path)
    parser.add_argument("--ssh-known-hosts", type=Path)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9._:/-]{1,200}", args.model):
        parser.error("Use a single Ollama model tag.")
    if args.ssh_host:
        if (
            not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.:-]*", args.ssh_host)
            or not 1 <= args.ssh_port <= 65535
            or not args.ssh_user
            or not re.fullmatch(r"[a-zA-Z0-9_.-]+", args.ssh_user)
            or not args.ssh_key
            or not args.ssh_known_hosts
        ):
            parser.error("Supply a valid SSH host, port, user, key and known-hosts file.")
        args.ssh_key = args.ssh_key.expanduser().resolve()
        args.ssh_known_hosts = args.ssh_known_hosts.expanduser().resolve()
        if not args.ssh_key.is_file() or not args.ssh_known_hosts.is_file():
            parser.error("The SSH key and known-hosts file must exist.")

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
    restart_ssh = configure_ssh(args, forward, units) if args.ssh_host else False
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    if restart_socket:
        subprocess.run(["systemctl", "--user", "stop", UNIT + ".service", UNIT + ".socket"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "--now", UNIT + ".socket"], check=True)
    if args.ssh_host:
        if restart_ssh:
            subprocess.run(["systemctl", "--user", "try-restart", SSH_UNIT + ".service"], check=True)
        subprocess.run(["systemctl", "--user", "enable", "--now", SSH_UNIT + ".path"], check=True)

    with NamedTemporaryFile(mode="w", dir=forward, delete=False) as config:
        config.write(args.model + "\n")
    Path(config.name).replace(forward / "model")


if __name__ == "__main__":
    main()
