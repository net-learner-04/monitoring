"""Versioned local overrides. All writes use the caller's SQLite transaction."""
import json
import re
import secrets

import config
import db

LIFETIME = 180
MUTES = (15, 30, 60, 180, 360)


def limits(key, overrides):
    if key in overrides:
        return config.threshold(key, overrides[key])
    return config.THRESHOLDS[key]


def pair(rule):
    return f"{rule.warning:g} / {rule.critical:g}{rule.unit}"


def parse(key, text):
    parts = text.split()
    if len(parts) != 2 or not all(re.fullmatch(r"\d{1,7}(?:\.\d{1,3})?", p) for p in parts):
        raise ValueError("Send two numbers, lower first. Example: 80 90")
    rule = config.threshold(key, parts)
    return [rule.warning, rule.critical]


def revision(conn):
    return conn.execute("SELECT COALESCE(MAX(id),0) FROM changes").fetchone()[0]


def stage(conn, now, admin, description, after):
    nonce = secrets.token_hex(8)
    db.put(conn, "editing", None)
    db.put(conn, "proposal", {
        "nonce": nonce, "expires": now + LIFETIME, "admin": admin,
        "revision": revision(conn), "after": after, "description": description,
    })
    return nonce


def apply(conn, now, admin, nonce):
    request = db.get(conn, "proposal")
    if not request or request["admin"] != admin or request["nonce"] != nonce \
            or now >= request["expires"] or request["revision"] != revision(conn):
        raise ValueError("Confirmation expired. Open /settings again.")
    before = db.get(conn, "overrides", {})
    after = request["after"]
    changed = {key for key in config.THRESHOLDS if limits(key, before) != limits(key, after)}
    if changed:
        pending = db.get(conn, "pending", {})
        for key in changed:
            pending.pop(key, None)
        db.put(conn, "pending", pending)
        db.put(conn, "recheck", sorted(changed.union(db.get(conn, "recheck", []))))
    db.put(conn, "overrides", after)
    db.put(conn, "proposal", None)
    cursor = conn.execute("""INSERT INTO changes(changed_at,admin,description,previous,current)
                             VALUES (?,?,?,?,?)""", (now, admin, request["description"],
                                                     json.dumps(before), json.dumps(after)))
    conn.execute("DELETE FROM changes WHERE id <= ?", (cursor.lastrowid - 100,))
    return cursor.lastrowid, request["description"]
