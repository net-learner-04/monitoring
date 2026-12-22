#!/usr/bin/env bash
set -euo pipefail
umask 022

die() {
    printf 'Setup failed: %s\n' "$*" >&2
    exit 1
}

case "${1:-}" in
    --help|-h) printf 'Usage: sudo ./setup.sh\nInstall Monitoring and configure a private Telegram bot.\n'; exit 0 ;;
    "") ;;
    *) die "Usage: sudo ./setup.sh" ;;
esac

[[ $(uname -s) == Linux && -d /run/systemd/system ]] || die "Linux with systemd is required."
(( EUID == 0 )) || die "Run sudo ./setup.sh from a trusted checkout."
app=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
python=$app/.venv/bin/python
cd "$app"
# Paths are rendered into systemd directives. Spaces and Unicode are supported.
case "$app" in
    *[[:cntrl:]]*|*'"'*|*'\'*|*':'*|*'$'*) die "Unsupported characters in project path: $app" ;;
esac

for cmd in python3 systemctl stat; do
    command -v "$cmd" >/dev/null || die "Missing command: $cmd"
done
# The collector retains its service restart privileges. Use a trusted checkout.
owner=$(stat -c %u .)
[[ $owner == 0 || $owner == "${SUDO_UID:-0}" ]] ||
    die "Run setup as the project owner with sudo, or use a root-owned checkout."
for path in .venv .env monitor.db config.py monitoring.conf monitoring.conf.example log checks bot systemd; do
    [[ ! -L $path ]] || die "Unexpected symbolic link: $app/$path"
done

printf 'Installing Monitoring in %s\n' "$app"
# Existing virtual environments may use a different interpreter after an OS upgrade.
runtime=$python
[[ -x $runtime ]] || runtime=python3
"$runtime" -I -c 'import sys, venv, sqlite3; sys.exit(sys.version_info < (3, 9))' ||
    die "$runtime needs Python 3.9+ with venv and SQLite support."
if [[ ! -x $python ]]; then
    python3 -I -m venv .venv || die "Cannot create the environment. Check the Python venv package."
fi
"$python" -I -m pip install --disable-pip-version-check -r requirements.txt
"$python" -I systemd/install.py
