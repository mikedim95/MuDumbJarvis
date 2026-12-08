#!/bin/sh
set -eu
cd "$(dirname "$0")"
python3 init.py
python3 install-runtime-service.py
# A newly initialized external volume needs its socket directories before Compose can mount them.
attempt=0
until docker exec kali-cli-sandbox test -S /home/kali/.jarvis-hermes/control/lab.sock; do
  attempt=$((attempt+1))
  if [ "$attempt" -ge 30 ]; then
    echo "Kali project service did not start. Check journalctl --user -u jarvis-hermes-lab." >&2
    exit 1
  fi
  sleep 1
done
docker compose build jarvis jarvis-executor
docker compose up -d --wait --wait-timeout 150
exec python3 init.py --refresh-prompt
