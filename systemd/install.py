"""Install project-local services. Invoked by setup.sh with the virtualenv Python."""
import getpass
import json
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
from urllib.request import ProxyHandler, build_opener

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
UNITS = Path("/etc/systemd/system")
COLLECTOR = "monitoring.service"
DASHBOARD = "monitoring-dashboard.service"
LEGACY = {COLLECTOR: "server-monitor.service", DASHBOARD: "server-dashboard.service"}
ADDRESS = "http://127.0.0.1:8080"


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
        if name in LEGACY:
            raise RuntimeError(f"Unrelated unit found: {name}. No services changed.")
        return None
    return text


def ensure_account(account, dashboard):
    import grp
    import pwd

    try:
        grp.getgrnam(account)
    except KeyError:
        subprocess.run(["groupadd", "--system", account], check=True)
    if dashboard:
        try:
            user = pwd.getpwnam(account)
        except KeyError:
            subprocess.run(["useradd", "--system", "--no-create-home", "--gid", account,
                            "--shell", "/sbin/nologin", account], check=True)
        else:
            if user.pw_uid == 0 or Path(user.pw_shell).name not in ("nologin", "false"):
                raise RuntimeError(f"Expected a dedicated service account for {account}")


def write_file(path, text, mode):
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        draft = Path(folder) / path.name
        draft.write_text(text, encoding="utf-8")
        draft.chmod(mode)
        os.replace(draft, path)


def configure_webhook(previous):
    target = ROOT / ".env"
    source = target if target.exists() else previous / ".env"
    url = dotenv_values(source, interpolate=False).get("DISCORD_WEBHOOK") or ""
    if sys.stdin.isatty():
        warnings.simplefilter("error", getpass.GetPassWarning)
        while True:
            value = getpass.getpass("Discord webhook URL (Enter to keep or skip): ").strip()
            if not value:
                break
            if re.fullmatch(r"https://(?:(?:canary|ptb)\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d+/[\w.-]+", value):
                url = value
                break
            print("Invalid Discord webhook URL. Try again.")
    if "\r" in url or "\n" in url:
        raise ValueError("The stored webhook must be a single line.")
    write_file(target, f"DISCORD_WEBHOOK={url}\n", 0o600)
    print(f"Settings saved to {target} (mode 600).")


def prepare_database(previous, account):
    import grp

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
        os.chown(target, -1, grp.getgrnam(account).gr_gid)
        target.chmod(0o640)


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
    opener = build_opener(ProxyHandler({}))
    deadline = time.monotonic() + 30
    reason = "no fresh collector sample"
    while time.monotonic() < deadline:
        try:
            with closing(sqlite3.connect(database, uri=True, timeout=1)) as conn:
                row = conn.execute("SELECT value FROM state WHERE key='live_at'").fetchone()
            reason = "no fresh collector sample"
            if row and int(row[0]) >= started:
                reason = "service is not active"
                if DASHBOARD in services:
                    with opener.open(ADDRESS + "/api/overview", timeout=2) as response:
                        if json.load(response).get("live_at") != int(row[0]):
                            raise ValueError("Dashboard sample mismatch")
                if all(ctl("is-active", "--quiet", name, check=False).returncode == 0 for name in services):
                    return
        except (OSError, sqlite3.Error, ValueError) as exc:
            reason = str(exc)
        time.sleep(1)
    raise startup_error(services, reason)


def install(dashboard):
    services = [COLLECTOR, DASHBOARD] if dashboard else [COLLECTOR]
    existing = {name: installed(name) for name in services}
    legacy = {LEGACY[name]: text for name in services if (text := installed(LEGACY[name]))}
    previous = ROOT
    for name in (COLLECTOR, LEGACY[COLLECTOR]):
        if existing.get(name) or legacy.get(name):
            directory = ctl("show", "-p", "WorkingDirectory", "--value", name).stdout.strip()
            if Path(directory).is_absolute() and (Path(directory) / "main.py").is_file():
                previous = Path(directory)
                break

    # Reuse the old group on upgrades so existing databases remain readable.
    current = existing[COLLECTOR] or legacy.get(LEGACY[COLLECTOR], "")
    account = "server-monitor" if "Group=server-monitor\n" in current else "monitoring-dashboard"
    ensure_account(account, dashboard)
    configure_webhook(previous)
    python = base_python()
    rendered = {}
    for name in services:
        text = (ROOT / "systemd" / name).read_text(encoding="utf-8")
        text = text.replace("@ACCOUNT@", account).replace("@PYTHON@", python)
        rendered[name] = text.replace("@PROJECT_DIR@", str(ROOT).replace("%", "%%"))

    managed = [name for name in services if existing[name]] + list(legacy)
    running = [name for name in managed if ctl("is-active", "--quiet", name, check=False).returncode == 0]
    enabled = [name for name in managed if ctl("is-enabled", "--quiet", name, check=False).returncode == 0]
    retiring = [name for name in legacy if name in enabled]
    changed_boot = False
    try:
        if running:
            ctl("stop", *running)
        prepare_database(previous, account)
        for name, text in rendered.items():
            write_file(UNITS / name, text, 0o644)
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
    except (Exception, KeyboardInterrupt):
        print("Restoring the previous service definitions.", file=sys.stderr)
        ctl("stop", *services, check=False)
        if changed_boot:
            ctl("disable", *services, check=False)
        for name, text in existing.items():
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
    if dashboard:
        print(f"Dashboard: {ADDRESS}")


if __name__ == "__main__":
    try:
        install(sys.argv[1] == "1")
    except (EOFError, KeyboardInterrupt, getpass.GetPassWarning):
        sys.exit("Setup cancelled.")
    except (OSError, RuntimeError, ValueError, sqlite3.Error, subprocess.CalledProcessError) as exc:
        sys.exit(f"Setup failed: {exc}")
