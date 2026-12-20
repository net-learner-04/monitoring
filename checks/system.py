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
    rows = conn.execute("""SELECT timestamp,disk FROM metrics WHERE disk IS NOT NULL
                           AND timestamp>=? ORDER BY timestamp""",
                        (now - config.METRIC_DAYS * 86400,)).fetchall()
    if not rows or rows[-1][0] - rows[0][0] < 86400 or now - rows[-1][0] > 180:
        return None
    growth = (rows[-1][1] - rows[0][1]) * 86400 / (rows[-1][0] - rows[0][0])
    days = (100 - rows[-1][1]) / growth if growth > 0 else None
    return {"growth": growth, "days": days}
