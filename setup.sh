#!/usr/bin/env bash
set -euo pipefail
umask 022

die() {
    printf 'Setup failed: %s\n' "$*" >&2
    exit 1
}

dashboard=1
discord=0
serve=0
for option in "$@"; do
    case "$option" in
        --collector-only) dashboard=0 ;;
        --discord) discord=1 ;;
        --tailscale) serve=1 ;;
        -h|--help)
            cat <<'HELP'
Usage: sudo ./setup.sh [--collector-only] [--discord] [--tailscale]

Run Server Monitor from the directory containing this script.
Setup asks for a Discord webhook. Press Enter to keep it or leave it empty.

  --collector-only  Skip dashboard installation. Leave an existing dashboard alone.
  --discord         Require an interactive terminal for the webhook prompt.
  --tailscale       Enable private HTTPS on an unconfigured Tailscale Serve host.
HELP
            exit 0 ;;
        *) die "Unknown option $option. Run ./setup.sh --help." ;;
    esac
done

(( dashboard || !serve )) || die "--tailscale requires the dashboard."
[[ $(uname -s) == Linux && -d /run/systemd/system ]] || die "Linux with systemd is required."
(( EUID == 0 )) || die "Run sudo ./setup.sh from a trusted checkout."
app=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
units=/etc/systemd/system
account=server-monitor
python=$app/.venv/bin/python
cd "$app"
# Paths are rendered into systemd directives. Spaces and Unicode are supported.
case "$app" in
    *[[:cntrl:]]*|*'"'*|*'\'*|*':'*|*'$'*) die "Unsupported characters in project path: $app" ;;
esac

for cmd in python3 systemctl stat getent groupadd useradd; do
    command -v "$cmd" >/dev/null || die "Missing command: $cmd"
done
python3 -I -c 'import sys, venv, sqlite3; sys.exit(sys.version_info < (3, 9))' ||
    die "Install Python 3.9+ with venv and SQLite support."
if (( discord )) && [[ ! -t 0 ]]; then
    die "--discord needs an interactive terminal."
fi
if (( serve )); then
    command -v tailscale >/dev/null || die "Install Tailscale and sign in first."
    tailscale status >/dev/null || die "Connect this host to Tailscale first."
fi

# The collector retains its service restart privileges. Use a trusted checkout.
owner=$(stat -c %u .)
[[ $owner == 0 || $owner == "${SUDO_UID:-0}" ]] ||
    die "Run setup as the project owner with sudo, or use a root-owned checkout."
for path in .venv .env monitor.db config.py log checks web systemd; do
    [[ ! -L $path ]] || die "Unexpected symbolic link: $app/$path"
done
previous=$(systemctl show -p WorkingDirectory --value server-monitor.service 2>/dev/null || true)
if [[ $previous != /* || $previous == "$app" || ! -f $previous/main.py ]]; then
    previous=""
fi

printf 'Installing in %s\n' "$app"
[[ -x $python ]] || python3 -I -m venv "$app/.venv" ||
    die "Cannot create the environment. Check that the Python venv package is installed."
requirements=(-r requirements.txt)
if (( dashboard )); then
    requirements+=(-r requirements-web.txt)
fi
"$python" -I -m pip install --disable-pip-version-check "${requirements[@]}"

getent group "$account" >/dev/null || groupadd --system "$account"
if ! id -u "$account" >/dev/null 2>&1; then
    useradd --system --no-create-home --gid "$account" --shell /sbin/nologin "$account"
fi

# Only the webhook is stored in .env. No secrets are passed on the command line.
"$python" -I -c '
import getpass
import os
import re
import sys
import tempfile
import warnings
from pathlib import Path
from dotenv import dotenv_values

target = Path.cwd() / ".env"
source = target
if not target.exists() and sys.argv[1]:
    source = Path(sys.argv[1]) / ".env"
url = dotenv_values(source, interpolate=False).get("DISCORD_WEBHOOK") or ""
if sys.stdin.isatty():
    warnings.simplefilter("error", getpass.GetPassWarning)
    try:
        while True:
            value = getpass.getpass("Discord webhook URL (Enter to keep or skip): ").strip()
            if not value:
                break
            if re.fullmatch(r"https://(?:(?:canary|ptb)\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d+/[\w.-]+", value):
                url = value
                break
            print("Invalid Discord webhook URL. Try again.")
    except (KeyboardInterrupt, EOFError, getpass.GetPassWarning):
        sys.exit("Input cancelled. No settings were changed.")

if any(c in url for c in "\r\n"):
    sys.exit("The stored webhook must be a single line.")
with tempfile.TemporaryDirectory(dir=target.parent) as folder:
    draft = Path(folder) / ".env"
    draft.write_text(f"DISCORD_WEBHOOK={url}\n", encoding="utf-8")
    draft.chmod(0o600)
    os.replace(draft, target)
print(f"Webhook settings saved to {target} (mode 600).")
' "$previous"

# An existing project database always wins. Leave the previous installation intact.
if [[ -n $previous && -f $previous/monitor.db && ! -e monitor.db ]]; then
    printf 'Importing a database snapshot from %s\n' "$previous"
    "$python" -I - "$previous" <<'PY'
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

source = Path(sys.argv[1]) / "monitor.db"
with tempfile.TemporaryDirectory(dir=".") as folder:
    snapshot = Path(folder) / "monitor.db"
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as old:
        with closing(sqlite3.connect(snapshot)) as new:
            old.backup(new)
    os.replace(snapshot, "monitor.db")
PY
fi
if [[ -f monitor.db ]]; then
    chgrp "$account" monitor.db
    chmod 0640 monitor.db
fi

services=(server-monitor)
if (( dashboard )); then services+=(server-dashboard); fi
# Keep templates portable. Only generated units go into the systemd directory.
python3 -I - "$units" "${services[@]}" <<'PY'
import os
import sys
import tempfile
from pathlib import Path

project = str(Path.cwd()).replace("%", "%%")
units = Path(sys.argv[1])
with tempfile.TemporaryDirectory(dir=units) as work:
    for service in sys.argv[2:]:
        filename = service + ".service"
        template = (Path("systemd") / filename).read_text(encoding="utf-8")
        rendered = Path(work) / filename
        rendered.write_text(template.replace("@PROJECT_DIR@", project), encoding="utf-8")
        rendered.chmod(0o644)
        os.replace(rendered, units / filename)
PY
systemctl daemon-reload
systemctl enable "${services[@]}"
started=$(date +%s)
systemctl restart "${services[@]}"

# Wait for a fresh collector sample and a readable API, not just a running process.
"$python" -I - "$app" "$dashboard" "$started" <<'PY'
import json
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

DB_FILE = Path(sys.argv[1]) / "monitor.db"

opener = build_opener(ProxyHandler({}))
for _ in range(25):
    try:
        with closing(sqlite3.connect(DB_FILE.as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute("SELECT value FROM state WHERE key='live_at'").fetchone()
        if row and int(row[0]) >= int(sys.argv[3]):
            if sys.argv[2] == "0":
                break
            with opener.open("http://127.0.0.1:8080/api/overview", timeout=2) as response:
                if json.load(response).get("live_at") == int(row[0]):
                    break
    except (OSError, sqlite3.Error, ValueError):
        pass
    time.sleep(1)
else:
    sys.exit("Startup check failed. Run journalctl -u server-monitor -u server-dashboard -n 50")
PY
systemctl is-active --quiet server-monitor || die "Collector is not running."
printf 'Collector running. Settings: %s/config.py and %s/.env\n' "$app" "$app"
if (( dashboard )); then
    systemctl is-active --quiet server-dashboard || die "Dashboard is not running."
    printf 'Dashboard: http://127.0.0.1:8080\n'
fi

if (( serve )); then
    routes=$(tailscale serve status --json)
    if [[ $routes == null || $routes =~ ^[[:space:]]*\{[[:space:]]*\}[[:space:]]*$ ]]; then
        tailscale serve --bg 8080
    else
        printf 'Existing Tailscale Serve configuration left unchanged.\n'
    fi
    tailscale serve status
fi
