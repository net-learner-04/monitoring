#!/usr/bin/env bash
set -euo pipefail
umask 022

die() {
    printf 'Setup failed: %s\n' "$*" >&2
    exit 1
}

dashboard=1
serve=0
for option in "$@"; do
    case "$option" in
        --collector-only) dashboard=0 ;;
        --discord) [[ -t 0 ]] || die "--discord needs an interactive terminal." ;;
        --tailscale) serve=1 ;;
        -h|--help)
            cat <<'HELP'
Usage: sudo ./setup.sh [--collector-only] [--discord] [--tailscale]

Install Monitoring in this checkout and enable its systemd services.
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
python=$app/.venv/bin/python
cd "$app"
# Paths are rendered into systemd directives. Spaces and Unicode are supported.
case "$app" in
    *[[:cntrl:]]*|*'"'*|*'\'*|*':'*|*'$'*) die "Unsupported characters in project path: $app" ;;
esac

for cmd in python3 systemctl stat groupadd useradd; do
    command -v "$cmd" >/dev/null || die "Missing command: $cmd"
done
python3 -I -c 'import sys, venv, sqlite3; sys.exit(sys.version_info < (3, 9))' ||
    die "Install Python 3.9+ with venv and SQLite support."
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

printf 'Installing Monitoring in %s\n' "$app"
if [[ ! -x $python ]]; then
    python3 -I -m venv .venv || die "Cannot create the environment. Check the Python venv package."
fi
requirements=(-r requirements.txt)
if (( dashboard )); then
    requirements+=(-r requirements-web.txt)
fi
"$python" -I -m pip install --disable-pip-version-check "${requirements[@]}"
"$python" -I systemd/install.py "$dashboard"

if (( serve )); then
    routes=$(tailscale serve status --json)
    if [[ $routes == null || $routes =~ ^[[:space:]]*\{[[:space:]]*\}[[:space:]]*$ ]]; then
        tailscale serve --bg 8080
    else
        printf 'Existing Tailscale Serve configuration left unchanged.\n'
    fi
    tailscale serve status
fi
