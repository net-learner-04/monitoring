import logging
import shutil
import subprocess
import time

import config
import db


def systemctl(action, name):
    binary = shutil.which("systemctl") or "/usr/bin/systemctl"
    result = subprocess.run([binary, "--no-ask-password", action, name], capture_output=True, text=True, timeout=15)
    return result.returncode, result.stdout.strip()


def restart_due(name, now):
    key = f"attempt:{name}"
    with db.connect() as conn:
        if now - db.get(conn, key, 0) < config.RESTART_COOLDOWN:
            return False
        db.put(conn, key, now)
        return True


def services():
    results = []
    for name in config.SERVICES:
        now = int(time.time())
        row = dict(name=name, auto_restart=config.AUTO_RESTART, status="unknown",
                   action="", checked_at=now)
        try:
            _, status = systemctl("is-active", name)
            row["status"] = status or "unknown"
            if config.AUTO_RESTART and status in ("failed", "inactive"):
                if restart_due(name, now):
                    row["action"] = "Restart failed"
                    systemctl("restart", name)
                    _, status = systemctl("is-active", name)
                    row["status"] = status or "unknown"
                    if status == "active":
                        row["action"] = "Automatic restart"
                else:
                    row["action"] = "Restart on cooldown"
        except (OSError, subprocess.TimeoutExpired) as error:
            logging.warning("Service check failed for %s (%s)", name, type(error).__name__)
            row.update(status="unknown", action="Service check failed")
        results.append(row)
    return results
