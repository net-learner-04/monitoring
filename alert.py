"""Small English embeds. No webhook URLs or response bodies in logs."""
import json
import logging
import os
import socket
from datetime import datetime, timezone
from urllib.parse import urlsplit

import requests

import db

STYLES = {
    "critical": ("Critical alert", 0xE5484D),
    "warning": ("Warning", 0xF5A524),
    "recovery": ("Resolved", 0x30A46C),
    "restored": ("Service restored", 0x30A46C),
    "reboot": ("Server restarted", 0x64748B),
}


def discord_format(items):
    level = items[0]["severity"]
    title, color = STYLES[level]
    embed = {
        "author": {"name": socket.gethostname()},
        "title": title,
        "color": color,
        "description": "\n".join(f"**{i['name']}**   {i['text']}" for i in items),
        "timestamp": datetime.fromtimestamp(items[-1]["time"], timezone.utc).isoformat(),
    }
    url = os.getenv("DASHBOARD_URL", "").strip()
    if url.startswith(("https://", "http://")) and urlsplit(url).hostname:
        embed["author"]["url"] = url
    return {"embeds": [embed], "allowed_mentions": {"parse": []}}


def deliver():
    """Send one same-severity batch. The scheduler backs off on delivery errors."""
    webhook = os.getenv("DISCORD_WEBHOOK")
    if not webhook:
        return True
    with db.connect(readonly=True) as conn:
        rows = conn.execute("SELECT id,payload FROM outbox ORDER BY id LIMIT 10").fetchall()
    if not rows:
        return True

    items = []
    for row in rows:
        item = json.loads(row["payload"])
        if items and item["severity"] != items[0]["severity"]:
            break
        items.append(item)
    try:
        response = requests.post(webhook, json=discord_format(items), timeout=10)
        if response.status_code not in (200, 204):
            logging.warning("Discord returned HTTP %s", response.status_code)
            return False
    except requests.RequestException as exc:
        logging.warning("Discord unavailable (%s)", type(exc).__name__)
        return False

    with db.connect() as conn:
        for row, item in zip(rows, items):
            conn.execute("DELETE FROM outbox WHERE id=?", (row["id"],))
            conn.execute("""INSERT INTO alert_history(item,severity,message,sent_at)
                            VALUES (?,?,?,?)""", (item["key"], item["severity"], item["text"],
                                                   datetime.now().isoformat()))
    return True
