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

Install or update Server Monitor in /opt/server-monitor.
Interactive setup asks for a Discord webhook and dashboard URL by default.
Press Enter to keep a setting or leave it empty. Without a terminal, setup uses existing files.

  --collector-only  Skip dashboard installation. Leave an existing dashboard alone.
  --discord         Prompt only for the Discord webhook and keep the dashboard URL.
  --tailscale       Enable private HTTPS on an unconfigured Tailscale Serve host.
HELP
            exit 0 ;;
        *) die "Unknown option $option. Run ./setup.sh --help." ;;
    esac
done

(( dashboard || !serve )) || die "--tailscale requires the dashboard."
[[ $(uname -s) == Linux && -d /run/systemd/system ]] || die "Linux with systemd is required."
(( EUID == 0 )) || die "Run sudo ./setup.sh from a trusted checkout."
source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
app=/opt/server-monitor
units=/etc/systemd/system
account=server-monitor
python=$app/.venv/bin/python
cd "$source_dir"

for cmd in python3 systemctl install getent groupadd useradd; do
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

# Never run a pre-existing, user-writable virtual environment as root.
[[ ! -L $app ]] || die "$app must be a real directory."
if [[ -d $app ]]; then
    unsafe=$(find "$app" -xdev \( ! -user root -o \( ! -type l -perm /022 \) \) -print -quit)
    [[ -z $unsafe ]] || die "Review ownership and write permissions of $unsafe before installing."
fi
for path in .venv .env monitor.db monitor.db.import config.py log checks web web/static web/static/vendor web/templates; do
    [[ ! -L $app/$path ]] || die "Unexpected symbolic link: $app/$path"
done

printf 'Preparing the Python environment in %s\n' "$app"
install -d -m 0755 "$app"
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

copy_app_file() {
    local file=$1
    if [[ $source_dir != "$app" ]]; then
        install -D -m 0644 "$file" "$app/$file"
    fi
}

for file in main.py db.py incident.py alert.py logger.py checks/{__init__,network,resource,service,system}.py; do
    copy_app_file "$file"
done
if (( dashboard )); then
    for file in web/{__init__,app}.py web/templates/*.html web/static/*.js web/static/*.css web/static/vendor/LICENSE web/static/vendor/uPlot.*; do
        copy_app_file "$file"
    done
fi

# Installed settings take precedence over files in a new checkout.
if [[ ! -f $app/config.py ]]; then
    copy_app_file config.py
fi
# Keep stdin available for the prompts. Never pass a webhook in command arguments.
"$python" -I -c '
import getpass
import os
import re
import sys
import tempfile
import warnings
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import set_key


def prompt(label, secret=False):
    while True:
        message = f"{label} (Enter to keep or skip): "
        value = (getpass.getpass(message) if secret else input(message)).strip()
        if not value:
            return ""
        try:
            url = urlsplit(value)
            valid = (url.scheme in ("http", "https") and url.hostname
                     and url.username is None and (url.port is None or url.port > 0)
                     and not any(c.isspace() for c in value))
        except ValueError:
            valid = False
        if valid and (not secret or re.fullmatch(
                r"https://(?:(?:canary|ptb)\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d+/[\w.-]+",
                value)):
            return value
        print(f"Invalid {label}. Try again.")


target = Path(sys.argv[1])
source = target if target.exists() else Path(".env")
if not source.is_file():
    source = Path(".env.example")

updates = {}
if sys.stdin.isatty():
    warnings.simplefilter("error", getpass.GetPassWarning)
    try:
        updates["DISCORD_WEBHOOK"] = prompt("Discord webhook URL", secret=True)
        if sys.argv[2] != "1":
            updates["DASHBOARD_URL"] = prompt("Dashboard URL")
    except (KeyboardInterrupt, EOFError, getpass.GetPassWarning):
        sys.exit("Input cancelled. No settings were changed.")

# Publish only the finished file, keeping unrelated settings and comments.
if not target.exists() or any(updates.values()):
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        draft = Path(folder) / ".env"
        draft.write_bytes(source.read_bytes())
        for key, value in updates.items():
            if value:
                set_key(str(draft), key, value)
        draft.chmod(0o600)
        os.replace(draft, target)
else:
    target.chmod(0o600)
print(f"Settings saved to {target} (mode 600).")
' "$app/.env" "$discord"

if [[ -f monitor.db && ! -e $app/monitor.db ]]; then
    printf 'Importing the existing database from the checkout.\n'
    "$python" -I - "$app/monitor.db" <<'PY'
import os
import sqlite3
import sys
from contextlib import closing

os.umask(0o077)
with closing(sqlite3.connect("file:monitor.db?mode=ro", uri=True)) as old:
    with closing(sqlite3.connect(sys.argv[1] + ".import")) as new:
        old.backup(new)
os.replace(sys.argv[1] + ".import", sys.argv[1])
PY
fi
if [[ -f $app/monitor.db ]]; then
    chgrp "$account" "$app/monitor.db"
    chmod 0640 "$app/monitor.db"
fi

services=(server-monitor)
if (( dashboard )); then services+=(server-dashboard); fi
for name in "${services[@]}"; do
    install -m 0644 "systemd/$name.service" "$units/$name.service"
done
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
