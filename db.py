"""Short SQLite transactions for collection, delivery and bot settings."""
import json
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import datetime, timedelta

import config

METRICS = ("cpu", "memory", "disk", "swap", "tx", "rx", "hdd_read", "hdd_write",
           "ssd_read", "ssd_write", "temp", "load")


@contextmanager
def connect(readonly=False):
    path = config.DB_FILE
    source = path.as_uri() + "?mode=ro" if readonly else str(path)
    with closing(sqlite3.connect(source, uri=readonly, timeout=3)) as conn:
        conn.row_factory = sqlite3.Row
        with conn:
            if readonly:
                conn.execute("PRAGMA query_only = ON")
            yield conn


def init_db():
    with connect() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS alert_history (
                id INTEGER PRIMARY KEY, item TEXT NOT NULL, severity TEXT NOT NULL,
                message TEXT NOT NULL, sent_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS metrics (
                timestamp INTEGER PRIMARY KEY, cpu REAL, memory REAL, disk REAL, swap REAL,
                tx REAL, rx REAL, hdd_read REAL, hdd_write REAL, ssd_read REAL,
                ssd_write REAL, temp REAL, load REAL
            );
            CREATE TABLE IF NOT EXISTS incidents (
                id INTEGER PRIMARY KEY, key TEXT NOT NULL, name TEXT NOT NULL,
                severity TEXT NOT NULL, initial_value REAL, peak_value REAL,
                resolved_value REAL, threshold REAL, unit TEXT, detail TEXT,
                started_at INTEGER NOT NULL, resolved_at INTEGER
            );
            CREATE UNIQUE INDEX IF NOT EXISTS one_open_incident
                ON incidents(key) WHERE resolved_at IS NULL;
            CREATE INDEX IF NOT EXISTS incident_date ON incidents(started_at);
            CREATE TABLE IF NOT EXISTS changes (
                id INTEGER PRIMARY KEY AUTOINCREMENT, changed_at INTEGER NOT NULL,
                admin INTEGER NOT NULL, description TEXT NOT NULL,
                previous TEXT NOT NULL, current TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS outbox (
                id INTEGER PRIMARY KEY, payload TEXT NOT NULL, created_at INTEGER NOT NULL
            );
        """)
        if not get(conn, "schema_version"):
            migrate_legacy(conn)
            put(conn, "schema_version", 2)


def get(conn, key, default=None):
    row = conn.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def put(conn, key, value):
    conn.execute("""INSERT INTO state VALUES (?, ?) ON CONFLICT(key)
                    DO UPDATE SET value=excluded.value
                    WHERE state.value != excluded.value""", (key, json.dumps(value)))


def migrate_legacy(conn):
    """Keep old tables intact. Original boot times and disk samples were local ISO dates."""
    boot = conn.execute("SELECT value FROM state WHERE key='last_boot'").fetchone()
    if boot:
        put(conn, "boot_epoch", int(datetime.fromisoformat(boot[0]).timestamp()))
    legacy = conn.execute("SELECT 1 FROM sqlite_master WHERE name='metric_history'").fetchone()
    if legacy:
        cutoff = (datetime.now() - timedelta(days=config.METRIC_DAYS)).isoformat()
        rows = conn.execute("""SELECT recorded_at, value FROM metric_history
                               WHERE name='disk_usage' AND recorded_at>=?""", (cutoff,))
        conn.executemany("INSERT OR IGNORE INTO metrics(timestamp,disk) VALUES (?,?)",
                         ((int(datetime.fromisoformat(t).timestamp()), v) for t, v in rows))

    aliases = {"cpu_usage": "cpu", "memory_usage": "memory", "disk_usage": "disk",
               "tx_mbytes": "tx", "rx_mbytes": "rx", "zombie_process": "zombie"}
    for old, item in get(conn, "active_issues", {}).items():
        key = "temp" if old.startswith("TEMPERATURE_") else aliases.get(old.lower(), old.lower())
        rule = config.THRESHOLDS.get(key)
        if rule:
            conn.execute("""INSERT OR IGNORE INTO incidents
                            (key,name,severity,unit,started_at,detail) VALUES (?,?,?,?,?,?)""",
                         (key, rule.label, item["severity"], rule.unit, int(time.time()),
                          "Imported from previous monitor"))


def has_alerts(conn):
    return conn.execute("SELECT 1 FROM outbox LIMIT 1").fetchone() is not None


def fresh(conn, group, now):
    """Exclude stale and future samples from both history and Telegram views."""
    checked = get(conn, group + "_at")
    if checked and 0 <= now - checked <= 3 * config.INTERVALS[group]:
        return get(conn, group), checked
    return None, None


def record_metrics(conn, now):
    values = {}
    for group in ("system", "live"):
        data, _ = fresh(conn, group, now)
        if data:
            values.update(data)
    if not values:
        return
    fields = ", ".join(METRICS)
    params = ", ".join("?" for _ in METRICS)
    conn.execute(f"INSERT OR REPLACE INTO metrics(timestamp, {fields}) VALUES (?, {params})",
                 [now] + [values.get(name) for name in METRICS])


def prune(conn, now):
    conn.execute("DELETE FROM metrics WHERE timestamp<?", (now - config.METRIC_DAYS * 86400,))
    conn.execute("DELETE FROM incidents WHERE resolved_at<?", (now - config.INCIDENT_DAYS * 86400,))
    cutoff = datetime.fromtimestamp(max(0, now - config.ALERT_DAYS * 86400)).isoformat()
    conn.execute("DELETE FROM alert_history WHERE sent_at<?", (cutoff,))
    conn.execute("DELETE FROM outbox WHERE created_at<?", (now - config.OUTBOX_SECONDS,))
