"""Install the collector from this checkout and migrate known older units."""
import configparser
import getpass
import os
import shlex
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


def recognized(name, text):
    """Match our launchers, including releases that ran directly from .venv."""
    dashboard = "dashboard" in name
    role = "read-only dashboard" if dashboard else "collector"
    lines = text.splitlines()
    if not any(f"Description={app} {role}" in lines for app in ("Server Monitor", "Monitoring")):
        return False
    commands = [line.partition("=")[2] for line in lines if line.startswith("ExecStart=")]
    if len(commands) != 1:
        return False
    try:
        executable, *args = shlex.split(commands[0])
    except ValueError:
        return False
    while args and args[0] in ("-I", "-S", "-u"):
        args.pop(0)
    module = "gunicorn" if dashboard else "main"
    if args[:2] == ["systemd/launch.py", module]:
        return len(args) == 2 or (dashboard and "web.app:app" in args)
    if "/.venv/bin/" not in executable:
        return False
    if not dashboard:
        return args == ["main.py"]
    if executable.endswith("/gunicorn"):
        return "web.app:app" in args
    return args[:2] == ["-m", "gunicorn"] and (len(args) == 2 or "web.app:app" in args)


def installed(name):
    """Do not overwrite or retire a different application with the same unit name."""
    path = UNITS / name
    result = ctl("show", "-p", "FragmentPath", "--value", name, check=False)
    if result.returncode not in (0, 4):
        result.check_returncode()
    fragment = result.stdout.strip()
    if not path.exists() and not fragment and not path.is_symlink():
        return None
    if not path.is_symlink() and path.is_file() and (not fragment or Path(fragment) == path):
        text = path.read_text(encoding="utf-8")
        if recognized(name, text):
            return text
    if name == COLLECTOR:
        raise RuntimeError(f"Unrelated unit found: {name}. No services changed.")
    return None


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
            snapshot.chmod(0o600)
            os.replace(snapshot, target)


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


def startup_error(reason):
    state = ctl("show", "-p", "SubState,ExecMainStatus", COLLECTOR, check=False)
    values = dict(line.split("=", 1) for line in state.stdout.splitlines() if "=" in line)
    status = values.get("ExecMainStatus", "?")
    if status == "203":
        status = "203/EXEC"
    return RuntimeError(f"Startup check failed ({reason}). {COLLECTOR}: "
                        f"{values.get('SubState', 'unknown')}, exit={status}. "
                        f"See journalctl -b --no-pager -l -n 50 -u {COLLECTOR}")


def wait_for_start(started):
    database = (ROOT / "monitor.db").as_uri() + "?mode=ro"
    deadline = time.monotonic() + 30
    reason = "no fresh collector sample"
    while time.monotonic() < deadline:
        try:
            with closing(sqlite3.connect(database, uri=True, timeout=1)) as conn:
                row = conn.execute("SELECT value FROM state WHERE key='live_at'").fetchone()
            reason = "no fresh collector sample"
            if row and started < int(row[0]) <= time.time():
                reason = "service is not active"
                if ctl("is-active", "--quiet", COLLECTOR, check=False).returncode == 0:
                    return
        except (OSError, sqlite3.Error, ValueError) as exc:
            reason = str(exc)
        time.sleep(1)
    raise startup_error(reason)


def install():
    existing = {name: text for name in (*LEGACY, *LEGACY.values()) if (text := installed(name))}
    legacy = [name for name in existing if name != COLLECTOR]
    previous = ROOT
    for name in (COLLECTOR, LEGACY[COLLECTOR]):
        if name in existing:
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
    running = [name for name in existing if ctl("is-active", "--quiet", name, check=False).returncode == 0]
    enabled = [name for name in existing if ctl("is-enabled", "--quiet", name, check=False).returncode == 0]
    retiring = [name for name in legacy if name in enabled]
    changed_boot = False
    try:
        # is-active also returns false during an automatic restart.
        if existing:
            ctl("stop", *existing)
        prepare_database(previous)
        write_file(env, new_env, 0o600)
        write_file(UNITS / COLLECTOR, unit, 0o644)
        ctl("daemon-reload")
        started = int(time.time())
        try:
            ctl("start", COLLECTOR)
        except subprocess.CalledProcessError as exc:
            raise startup_error("systemctl start failed") from exc
        wait_for_start(started)
        changed_boot = True
        ctl("enable", COLLECTOR)
        if retiring:
            ctl("disable", *retiring)
        for name in legacy:
            (UNITS / name).unlink()
        if legacy:
            ctl("daemon-reload")
        # Until this point rollback may need the old dashboard's group access.
        database = ROOT / "monitor.db"
        if database.exists():
            database.chmod(0o600)
    except (Exception, KeyboardInterrupt):
        print("Restoring the previous service definitions.", file=sys.stderr)
        ctl("stop", COLLECTOR, check=False)
        if changed_boot:
            ctl("disable", COLLECTOR, check=False)
        if saved is None:
            env.unlink(missing_ok=True)
        else:
            write_file(env, saved, 0o600)
        if COLLECTOR not in existing:
            (UNITS / COLLECTOR).unlink(missing_ok=True)
        for name, text in existing.items():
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
