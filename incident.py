"""Persist lifecycle changes and their delivery queue in the same transaction."""
import json
from dataclasses import dataclass
from typing import Optional

import config
import db
from bot.settings import limits


@dataclass(frozen=True)
class Reading:
    key: str
    name: str
    severity: str = "normal"
    value: Optional[float] = None
    threshold: Optional[float] = None
    unit: str = ""
    detail: str = ""


def evaluate(key, value, overrides=None):
    rule = limits(key, overrides or {})
    if value > rule.critical:
        level, limit = "critical", rule.critical
    elif value > rule.warning:
        level, limit = "warning", rule.warning
    else:
        level, limit = "normal", None
    return Reading(key, rule.label, level, value, limit, rule.unit)


def display(value, unit):
    return f"{value:g}{unit}" if value is not None else ""


def target_enabled(key):
    """Only explicitly configured targets can be removed from monitoring."""
    kind, _, target = key.partition(":")
    if kind == "service":
        return target in config.SERVICES
    if kind == "port":
        return any(target == str(port) for port in config.LISTENING_PORTS)
    if kind == "ssl":
        return target in config.SSL_DOMAINS
    return True


def close_removed_targets(conn, now):
    """Retire checks removed from the local file without sending recovery notices."""
    open_rows = conn.execute("SELECT id,key FROM incidents WHERE resolved_at IS NULL").fetchall()
    for row in open_rows:
        if not target_enabled(row["key"]):
            conn.execute("UPDATE incidents SET resolved_at=?,detail=? WHERE id=?",
                         (now, "Closed after target removal", row["id"]))


def enqueue(conn, now, key, name, severity, text, **fields):
    if severity == "warning" and now < db.get(conn, "overrides", {}).get("mute_until", 0):
        return False
    if severity == "recovery" and not db.get(conn, "overrides", {}).get("recovery", config.RECOVERY):
        return False
    event = dict(key=key, name=name, severity=severity, text=text, time=now, **fields)
    conn.execute("INSERT INTO outbox(payload,created_at) VALUES (?,?)", (json.dumps(event), now))
    return True


def event(conn, now, key, name, severity, detail):
    """Record an instantaneous event such as a reboot or successful automatic restart."""
    conn.execute("""INSERT INTO incidents(key,name,severity,detail,started_at,resolved_at)
                    VALUES (?,?,?,?,?,?)""", (key, name, severity, detail, now, now))
    enqueue(conn, now, key, name, severity, detail)


def update(conn, reading, now, pending=None, recheck=False):
    key = reading.key
    active = conn.execute("SELECT * FROM incidents WHERE key=? AND resolved_at IS NULL",
                          (key,)).fetchone()
    if reading.severity == "normal":
        if pending is not None:
            pending.pop(key, None)
        if active and recheck:
            conn.execute("UPDATE incidents SET resolved_at=?,detail=? WHERE id=?",
                         (now, "Closed after threshold change", active["id"]))
        elif active:
            resolve(conn, active, reading, now)
        return

    start = now
    initial = peak = reading.value
    if not active and pending is not None:
        sample = pending.setdefault(key, dict(start=now, initial=initial, peak=peak))
        sample["peak"] = max(sample["peak"], reading.value)
        if reading.severity == "warning":
            sample["warning"] = reading.threshold
        if reading.severity == "critical":
            sample.setdefault("critical_start", now)
        else:
            sample.pop("critical_start", None)
        if now - sample["start"] < config.CONFIRM_SECONDS:
            return
        start, initial, peak = sample["start"], sample["initial"], sample["peak"]
        del pending[key]
        if "critical_start" in sample and now - sample["critical_start"] < config.CONFIRM_SECONDS:
            # The lower limit is confirmed, but the higher limit was just crossed.
            pending[key] = dict(start=sample["critical_start"], peak=peak, initial=reading.value)
            reading = Reading(key, reading.name, "warning", reading.value, sample["warning"], reading.unit)

    if active:
        if pending is not None:
            if reading.severity == "critical" and active["severity"] == "warning":
                sample = pending.setdefault(key, dict(start=now, peak=peak, initial=initial))
                sample["peak"] = max(sample["peak"], peak)
                if now - sample["start"] < config.CONFIRM_SECONDS:
                    conn.execute("UPDATE incidents SET peak_value=MAX(COALESCE(peak_value,0),?) WHERE id=?",
                                 (peak, active["id"]))
                    return
            pending.pop(key, None)
        if active["peak_value"] is not None and peak is not None:
            peak = max(active["peak_value"], peak)
        fields = (reading.severity, peak, reading.threshold, reading.detail)
        if fields != (active["severity"], active["peak_value"], active["threshold"], active["detail"]):
            conn.execute("""UPDATE incidents SET severity=?,peak_value=?,threshold=?,detail=?
                            WHERE id=?""", (*fields, active["id"]))
        if reading.severity == active["severity"]:
            last = db.get(conn, "notified:" + key, active["started_at"])
            if last is not None and now - last < config.REMINDER_SECONDS:
                return
    else:
        conn.execute("""INSERT INTO incidents
            (key,name,severity,initial_value,peak_value,threshold,unit,detail,started_at)
            VALUES (?,?,?,?,?,?,?,?,?)""", (key, reading.name, reading.severity, initial,
                                            peak, reading.threshold, reading.unit, reading.detail, start))
    elapsed = max(0, now - (active["started_at"] if active else start))
    text = reading.detail or (f"Now {display(reading.value, reading.unit)} · "
                              f"Limit {display(reading.threshold, reading.unit)}")
    if elapsed:
        text += f" · {elapsed // 60}m {elapsed % 60}s"
    queued = enqueue(conn, now, key, reading.name, reading.severity, text,
                     current=display(reading.value, reading.unit), limit=display(reading.threshold, reading.unit),
                     detail=reading.detail, elapsed=elapsed)
    # A muted alert is still due if the condition persists when warnings resume.
    db.put(conn, "notified:" + key, now if queued else None)


def resolve(conn, active, reading, now):
    conn.execute("UPDATE incidents SET resolved_at=?,resolved_value=? WHERE id=?",
                 (now, reading.value, active["id"]))
    elapsed = max(0, now - active["started_at"])
    minutes, seconds = divmod(elapsed, 60)
    hours, minutes = divmod(minutes, 60)
    duration = (f"{hours}h " if hours else "") + f"{minutes}m {seconds}s"
    current = reading.detail or display(reading.value, reading.unit) or "Normal"
    if active["peak_value"] is not None:
        current = "Now " + current + " · Peak " + display(active["peak_value"], active["unit"])
    enqueue(conn, now, reading.key, reading.name, "recovery", f"{current} · {duration}",
            current=display(reading.value, reading.unit), peak=display(active["peak_value"], active["unit"]),
            detail=reading.detail, elapsed=elapsed)


def resources(conn, values, now):
    """Share one pending state across each batch of resource measurements."""
    pending = db.get(conn, "pending", {})
    overrides = db.get(conn, "overrides", {})
    modified = set(db.get(conn, "recheck", []))
    before = {key: sample.copy() for key, sample in pending.items()}
    rechecks = len(modified)
    for key in config.THRESHOLDS:
        if key not in values:
            continue
        value = values[key]
        if value is None:
            # Missing samples cannot prove either an outage or a recovery.
            pending.pop(key, None)
            continue
        update(conn, evaluate(key, value, overrides), now, pending, key in modified)
        modified.discard(key)
    if len(modified) != rechecks:
        db.put(conn, "recheck", sorted(modified))
    if pending != before:
        db.put(conn, "pending", pending)
