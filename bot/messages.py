"""English Telegram views. Escape all host and measurement data before sending."""
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from html import escape
from typing import Optional, Union

import config
import db
import incident
from bot.settings import limits

STATUS = ("Status", "status")
SETTINGS = ("Settings", "settings")
THRESHOLDS = ("Thresholds", "thresholds")
PAGES = [list(config.LABELS)[i:i+5] for i in range(0, len(config.LABELS), 5)]


@dataclass
class View:
    title: str
    body: Union[str, list]
    rows: Sequence[Sequence[tuple[str, str]]] = ()
    at: Optional[float] = field(default_factory=time.time)
    status: str = ""

    def payload(self):
        # Only the renderer creates HTML. A pair is a label and an emphasized value.
        title = f"<b>{escape(self.title[:180])}</b>"
        if self.status:
            title += " · " + escape(self.status)
        lines = self.body.splitlines() if isinstance(self.body, str) else self.body
        content = []
        remaining = 3000
        for line in lines:
            if isinstance(line, tuple):
                label, value = map(str, line)
                length = len(label) + len(value) + 2
                rendered = f"{escape(label)}  <b>{escape(value)}</b>"
            else:
                length = len(line)
                rendered = escape(line)
            remaining -= length + 1
            if remaining < 0:
                content.append("…")
                break
            content.append(rendered)
        parts = [title, "\n".join(content).strip()]
        footer = config.HOSTNAME[:120]
        if self.at is not None:
            footer += " · " + clock(self.at)
        parts.append(f"<i>{escape(footer)}</i>")
        keyboard = [[{"text": label, "callback_data": data} for label, data in row]
                    for row in self.rows]
        return {
            "text": "\n\n".join(filter(None, parts)), "parse_mode": "HTML",
            "reply_markup": {"inline_keyboard": keyboard},
            "link_preview_options": {"is_disabled": True},
        }


def duration(seconds):
    if not seconds:
        return "0 seconds"
    for amount, unit in ((3600, "hour"), (60, "minute"), (1, "second")):
        if seconds % amount == 0:
            count = seconds // amount
            return f"{count} {unit}" + ("" if count == 1 else "s")


def clock(ts, full=False):
    fmt = "%b %d, %H:%M %Z" if full else "%H:%M %Z"
    return datetime.fromtimestamp(ts, config.TIMEZONE).strftime(fmt)


def elapsed(seconds):
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    parts = [f"{n}{unit}" for n, unit in ((hours, "h"), (minutes, "m"), (secs, "s")) if n]
    return " ".join(parts) if len(parts) > 1 else duration(seconds)


def size(value):
    if value is None:
        return "—"
    if 0 < value < 2**30:
        return f"{value / 2**20:.1f} MiB"
    return f"{value / 2**30:.1f} GiB"


def uptime(seconds):
    minutes = max(0, seconds) // 60
    days, rest = divmod(minutes, 1440)
    hours, minutes = divmod(rest, 60)
    return " ".join(f"{n}{unit}" for n, unit in ((days, "d"), (hours, "h"), (minutes, "m")) if n) or "< 1m"


def boundaries(rule):
    return [("Warn above", f"{rule.warning:g}{rule.unit}"),
            ("Critical above", f"{rule.critical:g}{rule.unit}")]


def server_health(info, services, active, overrides):
    levels = set(active)
    for key in ("cpu", "memory", "disk"):
        if info.get(key) is not None:
            levels.add(incident.evaluate(key, info[key], overrides).severity)
    if "critical" in levels or any(row["status"] != "active" for row in services or []):
        return "Critical"
    if "warning" in levels:
        return "Warning"
    if services is None or any(info.get(k) is None for k in ("cpu", "memory", "disk")):
        return "Unavailable"
    return "Healthy"


def overview(conn, page, now):
    if page == "more":
        return View("More Checks", "Choose a view.", (
            (("Processes", "processes"), ("Temperature", "temperature")),
            (("Uptime", "uptime"), ("Checks", "checks")),
            (("Help", "help"), STATUS)))

    # Do not load service or process snapshots for unrelated views.
    info = {}
    stamp = None
    if page not in ("network", "services"):
        system, stamp = db.fresh(conn, "system", now)
        info.update(system or {})
    if page in ("status", "cpu", "memory", "network", "disk"):
        live, live_at = db.fresh(conn, "live", now)
        info.update(live or {})
        if page != "disk":
            stamp = live_at

    def value(key):
        v = info.get(key)
        return incident.display(v, config.LABELS[key][1]) if v is not None else "—"

    def totals(key):
        return f"{size(info.get(key+'_used'))} / {size(info.get(key+'_total'))}"

    boot = info.get("boot")
    since = uptime(now-boot) if boot else "—"
    rows = [(("Refresh", page), STATUS)]
    status = ""
    if page == "status":
        services, _ = db.fresh(conn, "services", now)
        up = sum(row["status"] == "active" for row in services or [])
        overrides = db.get(conn, "overrides", {})
        active = [r[0] for r in conn.execute("SELECT severity FROM incidents WHERE resolved_at IS NULL")]
        status = server_health(info, services, active, overrides)

        lines = [("CPU", value("cpu")), ("Memory", value("memory")), ("Disk", value("disk")),
                 "", ("Services", f"{up}/{len(services)} running" if services else "—"), ("Uptime", since)]
        if active:
            lines.append(("Open incidents", len(active)))
        until = overrides.get("mute_until", 0)
        if until > now:
            lines.extend(["", ("Warnings muted until", clock(until))])
        rows = [(("CPU", "cpu"), ("Memory", "memory"), ("Disk", "disk")),
                (("Network", "network"), ("Services", "services")),
                (("Incidents", "incidents"), THRESHOLDS),
                (("More", "more"), SETTINGS, ("Refresh", "status"))]
    elif page in ("cpu", "memory", "disk", "temperature"):
        key = "temp" if page == "temperature" else page
        lines = [("Current", value(key))]
        if key == "cpu":
            lines += [("Cores", info.get("cores", "—")), ("Load average (1m)", info.get("load_average", "—")),
                      ("Load per core", value("load"))]
        elif key == "memory":
            lines += [("Used", totals("memory")), ("Swap", value("swap"))]
        elif key == "disk":
            lines += [("Used", totals("disk")), ("Free", size(info.get("disk_free"))), ("Inodes", value("inode"))]
            for kind in ("ssd", "hdd"):
                if any(info.get(kind + k) is not None for k in ("_read", "_write")):
                    lines += ["", (kind.upper()+" read", value(kind+"_read")),
                              (kind.upper()+" write", value(kind+"_write"))]
            forecast, _ = db.fresh(conn, "forecast", now)
            if forecast and forecast["days"] is not None:
                lines.extend(["", ("Estimated time to full", f"{forecast['days']:.1f} days")])
        else:
            lines += [(name, f"{temp:g}°C") for name, temp in info.get("temperatures", {}).items()]
            if info.get("temp") is None:
                lines.append("No sensor data")
        rule = limits(key, db.get(conn, "overrides", {}))
        lines.extend(["", *boundaries(rule)])
        rows.insert(0, (("Edit thresholds", "edit:"+key), ("Processes", "processes")))
    elif page == "network":
        lines = [("Download", value("rx")), ("Upload", value("tx")),
                 "", ("Received", size(info.get("rx_total"))), ("Sent", size(info.get("tx_total")))]
        rows.insert(0, (("Download limits", "edit:rx"), ("Upload limits", "edit:tx")))
    elif page == "services":
        services, stamp = db.fresh(conn, "services", now)
        lines = [(r["name"], r["status"]) for r in services or []] or ["No service data"]
        ports, _ = db.fresh(conn, "ports", now)
        if ports:
            lines.append("")
        for row in ports or []:
            lines.append(("TCP "+str(row["port"]), "listening" if row["listening"] else "closed"))
    elif page in ("processes", "ramtop"):
        sort = "cpu" if page == "processes" else "memory"
        lines = []
        for row in info.get("processes", {}).get(sort, []):
            if lines:
                lines.append("")
            lines.extend([row["name"], ("CPU", f"{row['cpu'] or 0:.1f}%"), ("Memory", f"{row['memory']:.1f}%")])
        if not lines:
            lines.append("No recent process data")
        rows.insert(0, (("By CPU", "processes"), ("By memory", "ramtop")))
    elif page == "uptime":
        lines = [("Running for", since), ("Last boot", clock(boot, True) if boot else "—")]
    else:
        security, _ = db.fresh(conn, "security", now)
        certs, _ = db.fresh(conn, "certificates", now)
        lines = [("Swap", value("swap")), ("Open FDs", value("file_descriptor")),
                 ("Zombies", value("zombie")), ("Temperature", value("temp"))]
        if security:
            lines.extend(["", ("Security updates", security["count"] if security.get("count") is not None
                               else security["status"])])
        if certs:
            lines.append("")
            lines.extend((row["host"], row["detail"]) for row in certs)
    titles = {"status": "Server Status", "cpu": "CPU Usage", "memory": "Memory Usage",
              "disk": "Disk Usage", "ramtop": "Processes by Memory", "processes": "Processes by CPU",
              "checks": "System Checks"}
    if stamp is None and page not in ("processes", "ramtop", "services"):
        lines = ["No recent sample.", "", *lines]
    return View(titles.get(page, page.capitalize()), lines, rows, at=stamp, status=status)


def thresholds(overrides, index):
    keys = PAGES[index]
    lines = ["Warning / Critical"]
    buttons = []
    for key in keys:
        rule = limits(key, overrides)
        lines.append("")
        lines.append((rule.label, f"{rule.warning:g}{rule.unit} / {rule.critical:g}{rule.unit}"))
        buttons.append((rule.label, "edit:"+key))
    rows = [buttons[i:i+2] for i in range(0, len(buttons), 2)]
    rows += [[(str(n+1), f"limits:{n}") for n in range(len(PAGES))],
             [("Restore defaults", "reset"), STATUS]]
    return View(f"Thresholds · {index+1}/{len(PAGES)}", lines, rows)


def incidents(conn):
    rows = conn.execute("""SELECT * FROM incidents ORDER BY resolved_at IS NULL DESC,
                           COALESCE(resolved_at,started_at) DESC, id DESC LIMIT 10""")
    lines = []
    for row in rows:
        closed = row["resolved_at"]
        state = row["detail"] or ""
        if closed and row["severity"] not in ("reboot", "restored") and not state.startswith("Closed"):
            state = "Recovered"
        if not closed and row["peak_value"] is not None:
            state = "Peak " + incident.display(row["peak_value"], row["unit"])
        if not closed:
            state = " · ".join(filter(None, [row["severity"].capitalize(), state]))
        if lines:
            lines.append("")
        lines.extend([(row["name"], state), clock(closed or row["started_at"], True)])
    return View("Incidents", lines or "No incidents.",
                ((("Refresh", "incidents"), STATUS),))


def alert_title(item):
    key, name, level = item["key"], item["name"], item["severity"]
    if level == "reboot":
        return "Server Restarted"
    if level == "restored":
        return f"{name} Restarted"
    if key.startswith("port:"):
        return "TCP Listener Restored" if level == "recovery" else "TCP Listener Down"
    if level == "recovery":
        return {"disk": "Disk Usage Recovered", "forecast": "Disk Forecast Improved",
                "security": "Update Count Below Limit"}.get(key, f"{name} Recovered")
    if key.startswith("service:"):
        return f"{name} Unavailable"
    if key.startswith("ssl:"):
        return f"Certificate Issue · {name}"
    titles = {
        "cpu": "High CPU Usage", "memory": "High Memory Usage", "disk": "High Disk Usage",
        "swap": "High Swap Usage", "inode": "High Inode Usage", "temp": "High Temperature",
        "load": "High System Load", "tx": "High Upload Rate", "rx": "High Download Rate",
        "zombie": "Excess Zombie Processes", "file_descriptor": "High File Descriptor Usage",
        "forecast": "Disk Space Running Low", "security": "Pending Security Updates",
    }
    if key.startswith(("ssd_", "hdd_")):
        drive, action = key.split("_", 1)
        return f"High {drive.upper()} {action.title()} Rate"
    return titles.get(key, name)


def alert_body(item):
    # Older outbox entries carry just the original plain-text summary.
    if "elapsed" not in item:
        return item["text"].replace(" · ", "\n")
    lines = []
    if item.get("current"):
        lines.append(("Current", item["current"]))
    if item.get("limit"):
        label = "Critical threshold" if item["severity"] == "critical" else "Warning threshold"
        lines.append((label, item["limit"]))
    if item.get("peak"):
        lines.append(("Peak", item["peak"]))
    key = item["key"]
    detail = item.get("detail")
    if key.startswith("port:"):
        lines.append(("Port", key.partition(":")[2]))
    elif detail and key == "forecast":
        for line in detail.replace(" · ", "\n").splitlines():
            if line.startswith(("Free ", "Growth ")):
                lines.append(tuple(line.split(" ", 1)))
            else:
                lines.append(line)
    elif detail:
        lines.append(("Details", detail))
    if item["elapsed"]:
        lines.extend(["", ("Duration", elapsed(item["elapsed"]))])
    return lines or item["text"]


def notification(item):
    key = item["key"]
    dest = {"tx": "network", "rx": "network", "temp": "temperature", "forecast": "disk",
            "load": "cpu", "inode": "disk", "swap": "memory"}.get(key, "checks")
    if key in ("cpu", "memory", "disk"):
        dest = key
    if key.startswith(("port:", "service:")):
        dest = "services"
    if key.startswith(("ssd_", "hdd_")):
        dest = "disk"
    actions = [("Details", dest), ("Incidents", "incidents")]
    if key in ("cpu", "memory"):
        actions.append(("Processes", "processes"))
    rows = [actions]
    if key in config.LABELS:
        rows.append([("Edit thresholds", "edit:"+key)])
    rows = [[(label, "open:" + action) for label, action in row] for row in rows]
    return View(alert_title(item), alert_body(item), rows, at=item["time"])
