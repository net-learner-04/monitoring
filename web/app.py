"""Read-only API. This process never imports the collector or reads its .env."""
import json
import sqlite3
import time
from functools import wraps

from flask import Flask, g, jsonify, render_template, request

import config
import db

app = Flask(__name__)
RANGES = {"1h": 3600, "6h": 21600, "24h": 86400, "7d": 604800}


def api(path):
    """Give each API response one consistent, read-only SQLite snapshot."""
    def register(view):
        @app.get("/api/" + path)
        @wraps(view)
        def handler():
            with db.connect(readonly=True) as conn:
                conn.execute("BEGIN")
                g.conn = conn
                return view()
        return handler
    return register


@app.errorhandler(sqlite3.Error)
def unavailable(error):
    return jsonify(error="Collector data unavailable"), 503


@app.after_request
def headers(response):
    response.headers["Cache-Control"] = "no-store" if request.path.startswith("/api/") else "no-cache"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; "
        "object-src 'none'; base-uri 'none'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.get("/")
def index():
    return render_template("index.html")


def snapshot(*names):
    keys = [key for name in names for key in (name, name + "_at")]
    fields = ", ".join("?" for _ in keys)
    rows = g.conn.execute(f"SELECT key, value FROM state WHERE key IN ({fields})", keys)
    result = dict.fromkeys(keys)
    result.update((key, json.loads(value)) for key, value in rows)
    return result


def recent(limit, status="all", offset=0):
    where = {"active": "WHERE resolved_at IS NULL", "resolved": "WHERE resolved_at IS NOT NULL",
             "all": ""}[status]
    rows = g.conn.execute(f"""SELECT * FROM incidents {where}
        ORDER BY resolved_at IS NULL DESC, started_at DESC, id DESC LIMIT ? OFFSET ?""",
                          (limit, offset))
    return [dict(row, status="active" if row["resolved_at"] is None else "resolved") for row in rows]


@api("overview")
def overview():
    data = snapshot("live", "system", "services", "ports")
    now = int(time.time())
    active, critical = g.conn.execute("""
        SELECT COUNT(*), MAX(severity = 'critical') FROM incidents WHERE resolved_at IS NULL
    """).fetchone()
    stale = [name for name in ("live", "system", "services", "ports")
             if now - (data[name + "_at"] or 0) > 3 * config.INTERVALS[name]]
    status = "healthy"
    if active:
        status = "critical" if critical else "warning"
    if stale:
        status = "stale"
    if not data["live"] or not data["system"]:
        status = "waiting"
    if data["system"]:
        data["system"].pop("processes", None)
    return jsonify(**data, now=now, status=status, stale=stale, incidents=recent(4),
                   active_incidents=active)


@api("metrics")
def metrics():
    seconds = RANGES.get(request.args.get("range", "1h"))
    if not seconds:
        return jsonify(error="Invalid range"), 400
    end = int(time.time())
    start = end - seconds
    # Bound chart payloads to about 720 buckets, preserving gaps between samples.
    bucket = max(60, seconds // 720)
    columns = ", ".join(f"ROUND(AVG({key}),2) AS {key}" for key in db.METRICS)
    rows = g.conn.execute(f"""SELECT MIN(timestamp) AS timestamp, {columns}
        FROM metrics WHERE timestamp BETWEEN ? AND ? GROUP BY timestamp / ? ORDER BY 1""",
                          (start, end, bucket))
    return jsonify(start=start, end=end, bucket=bucket, samples=[dict(row) for row in rows])


@api("services")
def services():
    return jsonify(snapshot("services", "ports"))


@api("incidents")
def incidents():
    status = request.args.get("status", "all")
    page = request.args.get("page", 1, type=int)
    if status not in ("all", "active", "resolved") or not 1 <= page <= 1000000:
        return jsonify(error="Invalid filter"), 400
    rows = recent(26, status, (page - 1) * 25)
    return jsonify(items=rows[:25], more=len(rows) > 25)


@api("system")
def system():
    return jsonify(snapshot("system", "live", "security", "certificates", "forecast"))


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8080, load_dotenv=False)
