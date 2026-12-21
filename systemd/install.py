"""Install project-local services. Invoked by setup.sh with the virtualenv Python."""
import configparser
import getpass
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import warnings
from contextlib import closing
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
UNITS = Path("/etc/systemd/system")
COLLECTOR = "monitoring.service"
DASHBOARD = "monitoring-dashboard.service"
LEGACY = {COLLECTOR: "server-monitor.service", DASHBOARD: "server-dashboard.service"}
sys.path.insert(0, str(ROOT))


def ctl(*args, check=True):
    return subprocess.run(["systemctl", *args], check=check, text=True, stdout=subprocess.PIPE)


def installed(name):
    """Do not overwrite or retire a different application with the same unit name."""
    path = UNITS / name
    result = ctl("show", "-p", "FragmentPath", "--value", name, check=False)
    if result.returncode not in (0, 4):
        result.check_returncode()
    fragment = result.stdout.strip()
    if not path.exists() and not fragment and not path.is_symlink():
        return None
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    module = "gunicorn" if "dashboard" in name else "main"
    expected = any(
        line.startswith("ExecStart=") and (
            ("/.venv/bin/" in line and module in line)
            or f" systemd/launch.py {module}" in line
        )
        for line in text.splitlines()
    )
    if (path.is_symlink() or (fragment and Path(fragment) != path) or not expected
            or not re.search(r"^Description=(Server Monitor|Monitoring) (collector|read-only dashboard)$", text, re.M)):
        if name == COLLECTOR:
            raise RuntimeError(f"Unrelated unit found: {name}. No services changed.")
        return None
    return text


def write_file(path, text, mode):
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        draft = Path(folder) / path.name
        draft.write_text(text, encoding="utf-8")
        draft.chmod(mode)
        os.replace(draft, path)


def credentials(previous):
    from bot.client import Client

    path = ROOT / ".env"
    source = path if path.exists() else previous / ".env"
    values = dotenv_values(source, interpolate=False)
    token = values.get("TELEGRAM_BOT_TOKEN") or ""
    admin = values.get("TELEGRAM_ADMIN_ID") or ""
    if sys.stdin.isatty():
        warnings.simplefilter("error", getpass.GetPassWarning)
        print("Press Start in your bot's private chat before continuing.")
        token = getpass.getpass("Telegram bot token (Enter to keep): ").strip() or token
        prompt = "Enter to keep" if admin else "Enter to pair in Telegram"
        admin = input(f"Telegram admin user ID ({prompt}): ").strip() or admin
        if not admin:
            admin = Client.pair(token)
    client = Client(token, admin)
    client.validate()
    print("Telegram credentials and private chat verified.")
    return f"TELEGRAM_BOT_TOKEN={token}\nTELEGRAM_ADMIN_ID={admin}\n"


def prepare_database(previous):
    target = ROOT / "monitor.db"
    source = previous / "monitor.db"
    if not target.exists() and source.is_file():
        print(f"Importing a database snapshot from {previous}")
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            snapshot = Path(folder) / target.name
            with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as old:
                with closing(sqlite3.connect(snapshot)) as new:
                    old.backup(new)
            os.replace(snapshot, target)
    if target.exists():
        target.chmod(0o600)


def base_python():
    """Follow the venv symlink, or use its base interpreter for a copied venv."""
    venv = (ROOT / ".venv").resolve()
    for candidate in (sys.executable, getattr(sys, "_base_executable", None)):
        if not candidate:
            continue
        path = Path(candidate).resolve()
        if venv not in path.parents and path.is_file() and os.access(path, os.X_OK):
            return str(path).replace("%", "%%")
    raise RuntimeError("Cannot find the system Python used to create .venv.")


def startup_error(services, reason):
    details = []
    for name in services:
        state = ctl("show", "-p", "ActiveState,SubState,ExecMainStatus", name, check=False)
        values = dict(line.split("=", 1) for line in state.stdout.splitlines() if "=" in line)
        status = values.get("ExecMainStatus", "?")
        if status == "203":
            status = "203/EXEC"
        details.append(f"{name}: {values.get('SubState', 'unknown')}, exit={status}")
    logs = "journalctl -b --no-pager -l -n 50 -u " + " -u ".join(services)
    return RuntimeError(f"Startup check failed ({reason}). {'; '.join(details)}. See {logs}")


def wait_for_start(started, services):
    database = (ROOT / "monitor.db").as_uri() + "?mode=ro"
    deadline = time.monotonic() + 30
    reason = "no fresh collector sample"
    while time.monotonic() < deadline:
        try:
            with closing(sqlite3.connect(database, uri=True, timeout=1)) as conn:
                row = conn.execute("SELECT value FROM state WHERE key='live_at'").fetchone()
            reason = "no fresh collector sample"
            if row and int(row[0]) > started:
                reason = "service is not active"
                if all(ctl("is-active", "--quiet", name, check=False).returncode == 0 for name in services):
                    return
        except (OSError, sqlite3.Error, ValueError) as exc:
            reason = str(exc)
        time.sleep(1)
    raise startup_error(services, reason)


def install():
    services = [COLLECTOR]
    existing = {COLLECTOR: installed(COLLECTOR)}
    legacy = {name: text for name in [DASHBOARD, *LEGACY.values()] if (text := installed(name))}
    previous = ROOT
    for name in (COLLECTOR, LEGACY[COLLECTOR]):
        if existing.get(name) or legacy.get(name):
            directory = ctl("show", "-p", "WorkingDirectory", "--value", name).stdout.strip()
            if Path(directory).is_absolute() and (Path(directory) / "main.py").is_file():
                previous = Path(directory)
                break

    conf = ROOT / "monitoring.conf"
    if not conf.exists():
        source = previous / conf.name
        if not source.is_file():
            source = ROOT / "monitoring.conf.example"
        write_file(conf, source.read_text(encoding="utf-8"), 0o600)
    env = ROOT / ".env"
    saved = env.read_text(encoding="utf-8") if env.exists() else None
    new_env = credentials(previous)
    unit = (ROOT / "systemd" / COLLECTOR).read_text(encoding="utf-8")
    unit = unit.replace("@PYTHON@", base_python()).replace("@PROJECT_DIR@", str(ROOT).replace("%", "%%"))
    managed = [name for name in services if existing[name]] + list(legacy)
    running = [name for name in managed if ctl("is-active", "--quiet", name, check=False).returncode == 0]
    enabled = [name for name in managed if ctl("is-enabled", "--quiet", name, check=False).returncode == 0]
    retiring = [name for name in legacy if name in enabled]
    changed_boot = False
    try:
        # is-active also returns false during an automatic restart.
        if managed:
            ctl("stop", *managed)
        prepare_database(previous)
        write_file(env, new_env, 0o600)
        write_file(UNITS / COLLECTOR, unit, 0o644)
        ctl("daemon-reload")
        started = int(time.time())
        try:
            ctl("start", *services)
        except subprocess.CalledProcessError as exc:
            raise startup_error(services, "systemctl start failed") from exc
        wait_for_start(started, services)
        changed_boot = True
        ctl("enable", *services)
        if retiring:
            ctl("disable", *retiring)
        for name in legacy:
            (UNITS / name).unlink()
        if legacy:
            ctl("daemon-reload")
    except (Exception, KeyboardInterrupt):
        print("Restoring the previous service definitions.", file=sys.stderr)
        ctl("stop", *services, check=False)
        if changed_boot:
            ctl("disable", *services, check=False)
        if saved is None:
            env.unlink(missing_ok=True)
        else:
            write_file(env, saved, 0o600)
        for name, text in {**existing, **legacy}.items():
            if text is None:
                (UNITS / name).unlink(missing_ok=True)
            else:
                write_file(UNITS / name, text, 0o644)
        ctl("daemon-reload", check=False)
        if changed_boot and enabled:
            ctl("enable", *enabled, check=False)
        if running:
            ctl("start", *running, check=False)
        raise

    print(f"Monitoring is running from {ROOT}")
    print("Setup completed. Send /status in the private Telegram chat.")


if __name__ == "__main__":
    try:
        install()
    except (EOFError, KeyboardInterrupt, getpass.GetPassWarning):
        sys.exit("Setup cancelled.")
    except (OSError, RuntimeError, ValueError, configparser.Error, sqlite3.Error, subprocess.CalledProcessError) as exc:
        sys.exit(f"Setup failed: {exc}")
