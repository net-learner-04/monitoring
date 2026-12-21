"""Persist lifecycle changes and their delivery queue in the same transaction."""
import json
import os
from dataclasses import dataclass
from typing import Optional

import config
import db


@dataclass(frozen=True)
class Reading:
    key: str
    name: str
    severity: str = "normal"
    value: Optional[float] = None
    threshold: Optional[float] = None
    unit: str = ""
    detail: str = ""


def evaluate(key, value):
    rule = config.THRESHOLDS[key]
    if value > rule.critical:
        level, limit = "critical", rule.critical
    elif value > rule.warning:
        level, limit = "warning", rule.warning
    else:
        level, limit = "normal", None
    return Reading(key, rule.label, level, value, limit, rule.unit)


def display(value, unit):
    return f"{value:g}{unit}" if value is not None else ""


def enqueue(conn, now, key, name, severity, text):
    if not os.getenv("DISCORD_WEBHOOK"):
        return
    event = dict(key=key, name=name, severity=severity, text=text, time=now)
    conn.execute("INSERT INTO outbox(payload,created_at) VALUES (?,?)", (json.dumps(event), now))


def event(conn, now, key, name, severity, detail):
    """Record an instantaneous event such as a reboot or successful automatic restart."""
    conn.execute("""INSERT INTO incidents(key,name,severity,detail,started_at,resolved_at)
                    VALUES (?,?,?,?,?,?)""", (key, name, severity, detail, now, now))
    enqueue(conn, now, key, name, severity, detail)


def update(conn, reading, now, pending=None):
    key = reading.key
    active = conn.execute("SELECT * FROM incidents WHERE key=? AND resolved_at IS NULL",
                          (key,)).fetchone()
    if reading.severity == "normal":
        if pending is not None:
            pending.pop(key, None)
        if active:
            resolve(conn, active, reading, now)
        return

    start = now
    initial = peak = reading.value
    if not active and pending is not None:
        sample = pending.setdefault(key, dict(start=now, initial=initial, peak=peak))
        sample["peak"] = max(sample["peak"], reading.value)
        if now - sample["start"] < config.CONFIRM_SECONDS:
            return
        start, initial, peak = sample["start"], sample["initial"], sample["peak"]
        del pending[key]

    if active:
        if active["peak_value"] is not None and peak is not None:
            peak = max(active["peak_value"], peak)
        fields = (reading.severity, peak, reading.threshold, reading.detail)
        if fields != (active["severity"], active["peak_value"], active["threshold"], active["detail"]):
            conn.execute("""UPDATE incidents SET severity=?,peak_value=?,threshold=?,detail=?
                            WHERE id=?""", (*fields, active["id"]))
        if reading.severity == active["severity"]:
            return
    else:
        conn.execute("""INSERT INTO incidents
            (key,name,severity,initial_value,peak_value,threshold,unit,detail,started_at)
            VALUES (?,?,?,?,?,?,?,?,?)""", (key, reading.name, reading.severity, initial,
                                            peak, reading.threshold, reading.unit, reading.detail, start))
    text = reading.detail or (display(reading.value, reading.unit) + " / " +
                              display(reading.threshold, reading.unit))
    enqueue(conn, now, key, reading.name, reading.severity, text)


def resolve(conn, active, reading, now):
    conn.execute("UPDATE incidents SET resolved_at=?,resolved_value=? WHERE id=?",
                 (now, reading.value, active["id"]))
    elapsed = max(0, now - active["started_at"])
    minutes, seconds = divmod(elapsed, 60)
    hours, minutes = divmod(minutes, 60)
    duration = (f"{hours}h " if hours else "") + f"{minutes}m {seconds}s"
    current = reading.detail or display(reading.value, reading.unit) or "Normal"
    if active["initial_value"] is not None:
        current = display(active["initial_value"], active["unit"]) + " to " + current
    enqueue(conn, now, reading.key, reading.name, "recovery", f"{current} · {duration}")


def resources(conn, values, now):
    """Share one pending state across each batch of resource measurements."""
    pending = db.get(conn, "pending", {})
    before = {key: sample.copy() for key, sample in pending.items()}
    for key in config.THRESHOLDS:
        if key not in values:
            continue
        value = values[key]
        if value is None:
            # Missing samples cannot prove either an outage or a recovery.
            pending.pop(key, None)
            continue
        update(conn, evaluate(key, value), now, pending)
    if pending != before:
        db.put(conn, "pending", pending)
