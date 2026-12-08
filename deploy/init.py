"""Set up the operator's native Hermes gateway without replacing its sessions or login."""

import argparse
import fcntl
import hashlib
import os
from pathlib import Path
import secrets
import subprocess
import tempfile

import yaml

HERE = Path(__file__).resolve().parent
RUNTIME = HERE.parent / ".runtime"
PROFILE = RUNTIME / "hermes"


def replace(path, content):
    if path.exists() and path.read_text() == content:
        return
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    with os.fdopen(fd, "w") as stream:
        stream.write(content)
    os.replace(temporary, path)


def install_prompt(*, refresh_sessions=False):
    receipt = RUNTIME / "jarvis-prompt.sha256"
    target = PROFILE / "SOUL.md"
    with (RUNTIME / "jarvis-prompt.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        policy = (HERE / "hermes.SOUL.md").read_text()
        if not target.exists() or target.read_text() != policy:
            # Keep activation pending if startup or the gateway refresh is interrupted.
            replace(receipt, "")
            replace(target, policy)
        if not refresh_sessions:
            return
        digest = hashlib.sha256(policy.encode()).hexdigest() + "\n"
        if receipt.exists() and receipt.read_text() == digest:
            return
        subprocess.run(
            ["docker", "compose", "exec", "-T", "--user", "1000:1000", "hermes",
             "/opt/hermes/.venv/bin/hermes", "sessions", "refresh-prompts", "--json"],
            cwd=HERE, check=True,
        )
        replace(receipt, digest)


def main():
    logs = HERE.parent / "server/logs"
    logs.mkdir(mode=0o700, exist_ok=True)
    server_config = HERE.parent / "server/config/server.yaml"
    if not server_config.exists():
        replace(
            server_config,
            server_config.with_name("server.local.example.yaml").read_text(),
        )
    PROFILE.mkdir(mode=0o700, parents=True, exist_ok=True)
    for folder in ("jarvis-jobs", "jarvis-audit"):
        (PROFILE / folder).mkdir(mode=0o700, exist_ok=True)
    (RUNTIME / "codex-shared").mkdir(mode=0o700, exist_ok=True)
    env_file = HERE / ".env"
    env = (
        dict(
            line.split("=", 1)
            for line in env_file.read_text().splitlines()
            if "=" in line and not line.startswith("#")
        )
        if env_file.exists()
        else {}
    )
    replace(
        env_file,
        "".join(
            f"{k}={env.get(k) or secrets.token_urlsafe(42)}\n"
            for k in ("JARVIS_HUD_TOKEN", "API_SERVER_KEY")
        ),
    )
    template = yaml.safe_load((HERE / "hermes.config.example.yaml").read_text())
    path = PROFILE / "config.yaml"
    config = yaml.safe_load(path.read_text()) if path.exists() else template
    for key in ("plugins", "platform_toolsets", "delegation"):
        config[key] = template[key]
    agent = config.setdefault("agent", {})
    agent["disabled_toolsets"] = [
        k for k in agent.get("disabled_toolsets", []) if k != "delegation"
    ]
    config.setdefault("gateway", {}).setdefault("api_server", {})[
        "max_concurrent_runs"
    ] = 4
    replace(path, yaml.safe_dump(config, sort_keys=False, allow_unicode=True))
    install_prompt()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh-prompt", action="store_true",
                        help="Apply the JARVIS policy to new and continuing Hermes sessions.")
    if parser.parse_args().refresh_prompt:
        install_prompt(refresh_sessions=True)
    else:
        main()
