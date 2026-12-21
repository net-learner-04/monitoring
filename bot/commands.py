"""Allowlisted private bot commands and single-use confirmations."""
import json

import config
import db
from bot import messages, settings
from bot.messages import View, SETTINGS, STATUS, THRESHOLDS, clock

COMMANDS = {
    "status": "Server overview", "cpu": "CPU and load", "memory": "Memory and swap",
    "disk": "Disk space and I/O", "network": "Traffic and totals", "services": "Services and ports",
    "processes": "Top processes", "temperature": "Temperature sensors", "uptime": "Last boot",
    "incidents": "Open and recent incidents", "thresholds": "View and edit limits",
    "settings": "Alert settings", "mute": "Pause warnings", "unmute": "Resume warnings",
    "history": "Recent setting changes", "help": "All commands", "cancel": "Cancel a pending change",
}
VIEWS = {"status", "cpu", "memory", "disk", "network", "services", "processes", "temperature",
         "uptime", "more", "checks", "ramtop"}


def change_lines(description):
    """Render both current and legacy history without changing saved descriptions."""
    description = description.replace("\U0001f7e1 ", "Warning  ").replace("\U0001f534 ", "Critical  ")
    lines = []
    for line in description.splitlines():
        if line.startswith(("Warning  ", "Critical  ")):
            lines.append(tuple(line.split("  ", 1)))
        elif " · " in line:
            lines.append(tuple(line.split(" · ", 1)))
        else:
            lines.append(line)
    return lines


def handle(conn, admin, now, text, callback=False):
    # Serialize confirmation checks with writes from the collector.
    conn.execute("BEGIN IMMEDIATE")
    action = text if callback else ""
    if not callback and text.startswith("/"):
        command = text.split()[0][1:].lower()
        action = "status" if command == "start" else command if command in COMMANDS else "help"
    if action.startswith("apply:"):
        version, description = settings.apply(conn, now, admin, action[6:])
        return View("Settings Saved", [*change_lines(description), "", "Effective from the next check."],
                    ((("Undo", f"undo:{version}"), SETTINGS, STATUS),))
    if action:
        db.put(conn, "editing", None)
        db.put(conn, "proposal", None)
    if action in VIEWS:
        return messages.overview(conn, action, now)
    if action == "incidents":
        return messages.incidents(conn)
    if action == "help":
        lines = []
        for cmd, description in COMMANDS.items():
            if cmd in ("processes", "thresholds", "help"):
                lines.append("")
            lines.append(f"/{cmd} · {description}")
        return View("Monitoring Commands", lines, ((STATUS,),))
    if action == "cancel":
        return View("Cancelled", "No changes applied.", ((THRESHOLDS, STATUS),))

    current = db.get(conn, "overrides", {})
    after = current.copy()
    until = current.get("mute_until", 0)
    muted = until > now
    recovery = current.get("recovery", config.RECOVERY)
    if action == "settings":
        body = [("Alert after", messages.duration(config.CONFIRM_SECONDS)),
                ("Repeat every", messages.duration(config.REMINDER_SECONDS)), "",
                ("Warnings", "Muted until " + clock(until) if muted else "On"),
                ("Critical alerts", "Always on"),
                ("Recovery notices", "On" if recovery else "Off")]
        return View("Settings", body,
                    ((THRESHOLDS, ("History", "history")),
                     (("Toggle recovery", "recovery"), ("Unmute", "unmute") if muted else ("Mute", "mute")),
                     (STATUS,)))
    if action == "thresholds" or action in {f"limits:{i}" for i in range(len(messages.PAGES))}:
        return messages.thresholds(current, 0 if action == "thresholds" else int(action[7:]))
    if action == "history":
        rows = conn.execute("SELECT * FROM changes ORDER BY id DESC LIMIT 8").fetchall()
        body = []
        for row in rows:
            if body:
                body.append("")
            body.extend([clock(row["changed_at"], True), *change_lines(row["description"])])
        buttons = [SETTINGS, STATUS]
        if rows:
            buttons.insert(0, ("Undo last", f"undo:{rows[0]['id']}"))
        return View("Recent Changes", body or "No changes.", (buttons,))
    if action == "mute":
        buttons = [(f"{n} min" if n < 60 else f"{n//60} h", f"mute:{n}") for n in settings.MUTES]
        return View("Mute Warnings", "Critical alerts stay on.", (buttons[:3], buttons[3:]+[("Cancel", "cancel")]))
    if action == "unmute" or action in {f"mute:{n}" for n in settings.MUTES}:
        target = 0 if action == "unmute" else now + int(action[5:]) * 60
        after["mute_until"] = target
        description = "Warnings muted until " + clock(target, True) if target else "Warnings enabled"
    elif action == "recovery":
        after["recovery"] = not recovery
        description = "Recovery messages " + ("off" if recovery else "on")
    elif action == "reset":
        after = {k: v for k, v in current.items() if k not in config.LABELS}
        description = "Restore thresholds from monitoring.conf"
        for key, default in config.THRESHOLDS.items():
            if key in current:
                description += (f"\n{default.label} · {settings.pair(settings.limits(key, current))}"
                                f" → {settings.pair(default)}")
    elif action.startswith("undo:"):
        last = conn.execute("SELECT * FROM changes ORDER BY id DESC LIMIT 1").fetchone()
        if not last or action != f"undo:{last['id']}":
            raise ValueError("Settings have changed. Open /history again.")
        after = json.loads(last["previous"])
        description = f"Undo change #{last['id']}"
        for key in config.LABELS:
            if current.get(key) != after.get(key):
                description += "\n" + config.LABELS[key][0] + " · " + settings.pair(settings.limits(key, after))
        if current.get("mute_until") != after.get("mute_until"):
            end = after.get("mute_until", 0)
            description += "\nWarnings muted until " + clock(end, True) if end > now else "\nWarnings enabled"
        if current.get("recovery") != after.get("recovery"):
            description += "\nRecovery messages " + ("on" if after.get("recovery", config.RECOVERY) else "off")
    elif action.startswith("edit:") and action[5:] in config.LABELS:
        key = action[5:]
        rule = settings.limits(key, current)
        db.put(conn, "editing", dict(key=key, admin=admin, expires=now + settings.LIFETIME))
        body = [*messages.boundaries(rule), "", "Send two numbers, lower first.",
                ("Example", f"{rule.warning:g} {rule.critical:g}")]
        return View(f"{rule.label} Thresholds", body, ((("Cancel", "cancel"),),))
    elif not action and not callback:
        edit = db.get(conn, "editing")
        if not edit or edit["admin"] != admin or now >= edit["expires"]:
            raise ValueError("Use /thresholds to edit a limit.")
        key = edit["key"]
        before = settings.limits(key, current)
        after[key] = settings.parse(key, text)
        rule = settings.limits(key, after)
        if before == rule:
            raise ValueError("These limits are already active. Try again or /cancel.")
        description = (f"{rule.label}\n\nWarning  {before.warning:g}{rule.unit} → {rule.warning:g}{rule.unit}"
                       f"\nCritical  {before.critical:g}{rule.unit} → {rule.critical:g}{rule.unit}")
        db.put(conn, "editing", None)
    else:
        raise ValueError("Unknown command. Open /help.")
    if after == current:
        return View("Settings", "No changes needed.", ((SETTINGS, STATUS),))
    nonce = settings.stage(conn, now, admin, description, after)
    return View("Confirm Changes", [*change_lines(description), "", "Apply within 3 minutes?"],
                ((("Apply", "apply:"+nonce), ("Cancel", "cancel")),))
