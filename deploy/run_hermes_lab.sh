#!/bin/sh
set -eu
cd "$(dirname "$0")"
container=kali-cli-sandbox
docker exec --user 0 "$container" install -d -o 0 -g 0 -m 755 /run/jarvis-hermes
for script in kali_project_home.py lab_network.py lab_maintenance.py hermes_lab.py; do
    docker exec -i --user 0 "$container" sh -ec '
        file=$(mktemp /run/jarvis-hermes/.install.XXXXXX)
        trap '\''rm -f -- "$file"'\'' EXIT
        cat > "$file"
        chmod 0644 "$file"
        mv -fT -- "$file" "/run/jarvis-hermes/$1"
    ' sh "$script" < "$script"
done
exec docker exec -i --user 0 --env JARVIS_PROJECT_CONTAINER="$container" "$container" \
    /usr/bin/python3 -I -u /run/jarvis-hermes/hermes_lab.py
