import os
import shutil
import subprocess

import config


def security():
    binary = shutil.which("dnf") or shutil.which("yum")
    if not binary:
        return {"count": None, "status": "Unsupported"}
    result = subprocess.run([binary, "check-update", "--security", "--quiet"],
                            env={**os.environ, "LC_ALL": "C"}, capture_output=True,
                            timeout=60, text=True)
    if result.returncode not in (0, 100):
        return {"count": None, "status": "Check failed"}
    packages = {line.split()[0] for line in result.stdout.splitlines()
                if len(line.split()) >= 3 and "." in line.split()[0]}
    if result.returncode == 100 and not packages:
        return {"count": None, "status": "Unknown result"}
    return {"count": len(packages), "status": "Checked"}


def forecast(conn, now):
    """Require at least a day of data to avoid extrapolating short spikes."""
    window = (now - config.METRIC_DAYS * 86400, now)
    query = """SELECT timestamp, disk FROM metrics
               WHERE disk IS NOT NULL AND timestamp BETWEEN ? AND ?
               ORDER BY timestamp """
    first = conn.execute(query + "ASC LIMIT 1", window).fetchone()
    if not first:
        return None
    last = conn.execute(query + "DESC LIMIT 1", window).fetchone()
    elapsed = last[0] - first[0]
    if elapsed < 86400 or now - last[0] > 3 * config.INTERVALS["history"]:
        return None
    growth = (last[1] - first[1]) * 86400 / elapsed
    days = (100 - last[1]) / growth if growth > 0 else None
    return {"growth": growth, "days": days}
