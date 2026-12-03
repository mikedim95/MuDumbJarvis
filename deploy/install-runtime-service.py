"""Install the Kali project filesystem service for this user's retained lab."""

from pathlib import Path
import subprocess

deploy = Path(__file__).resolve().parent
unit = Path.home() / ".config/systemd/user/jarvis-hermes-lab.service"
unit.parent.mkdir(parents=True, exist_ok=True)
unit.write_text(f'''[Unit]
Description=JARVIS project files and tools inside the Kali lab

[Service]
ExecStart="{deploy / "run_hermes_lab.sh"}"
Restart=always
RestartSec=4
# End the matching in-container process when the unit is stopped.
ExecStop=-/usr/bin/docker exec kali-cli-sandbox pkill -TERM -f "^/usr/bin/python3 -I -u /run/jarvis-hermes/hermes_lab[.]py$"

[Install]
WantedBy=default.target
''')
subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
subprocess.run(["systemctl", "--user", "enable", unit.name], check=True)
subprocess.run(["systemctl", "--user", "restart", unit.name], check=True)
