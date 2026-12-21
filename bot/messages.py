"""English Telegram views. Escape all host and measurement data before sending."""
from dataclasses import dataclass
from datetime import datetime
from html import escape
from typing import Union

import config
import db
import incident
from bot.settings import limits

LEVELS = {"warning": "Warning", "critical": "Critical", "normal": "Normal",
          "recovery": "Recovered", "restored": "Restored", "reboot": "Restarted"}
STATUS = ("Status", "status")
SETTINGS = ("Settings", "settings")
THRESHOLDS = ("Thresholds", "thresholds")
PAGES = [list(config.LABELS)[i:i+5] for i in range(0, len(config.LABELS), 5)]


@dataclass
class View:
    title: str
    body: Union[str, list]
    rows: tuple = ()
    footer: str = ""
    host: bool = False

    def payload(self):
        # Only the renderer creates HTML. A pair is a label and an emphasized value.
        title = f"<b>{escape(self.title[:180])}</b>"
        if self.host:
            title += " · " + escape(config.HOSTNAME[:120])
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
        if self.footer:
            parts.append(f"<i>{escape(self.footer[:180])}</i>")
        keyboard = [[{"text": label, "callback_data": data} for label, data in row]
                    for row in self.rows]
        return dict(text="\n\n".join(filter(None, parts)), parse_mode="HTML",
                    reply_markup={"inline_keyboard": keyboard},
                    link_preview_options={"is_disabled": True})


def duration(seconds):
    for amount, unit in ((3600, "hour"), (60, "minute"), (1, "second")):
        if seconds % amount == 0:
            count = seconds // amount
            return f"{count} {unit}" + ("" if count == 1 else "s")


def clock(ts, full=False):
    fmt = "%b %d, %H:%M %Z" if full else "%H:%M:%S %Z"
    return datetime.fromtimestamp(ts, config.TIMEZONE).strftime(fmt)


def size(value):
    if value is None:
        return "—"
    if 0 < value < 2**30:
        return f"{value / 2**20:.1f} MiB"
    return f"{value / 2**30:.1f} GiB"


def uptime(seconds):
    minutes = max(0, seconds) // 60
    return f"{minutes // 1440}d {minutes // 60 % 24}h {minutes % 60}m"


def fresh(conn, group, now):
    ts = db.get(conn, group + "_at")
    if ts and 0 <= now - ts <= 3 * config.INTERVALS[group]:
        return db.get(conn, group), ts
    return None, None


def overview(conn, page, now):
    live, live_at = fresh(conn, "live", now)
    system, system_at = fresh(conn, "system", now)
    services, service_at = fresh(conn, "services", now)
    info = {**(system or {}), **(live or {})}
    overrides = db.get(conn, "overrides", {})

    def value(key):
        v = info.get(key)
        return incident.display(v, config.LABELS[key][1]) if v is not None else "—"

    def health(keys):
        levels = [incident.evaluate(k, info[k], overrides).severity
                  for k in keys if info.get(k) is not None]
        if not levels:
            return "Unavailable"
        return "Critical" if "critical" in levels else "Warning" if "warning" in levels else "Normal"

    def boundaries(key):
        rule = limits(key, overrides)
        return [("Warn above", f"{rule.warning:g}{rule.unit}"),
                ("Critical above", f"{rule.critical:g}{rule.unit}")]

    def totals(key):
        return f"{size(info.get(key+'_used'))} / {size(info.get(key+'_total'))}"

    svc = services or []
    up = sum(row["status"] == "active" for row in svc)
    service_health = "Unavailable" if not services else ("Normal" if up == len(svc) else "Critical")
    boot = info.get("boot")
    since = uptime(now-boot) if boot else "—"
    stamp = system_at
    rows = [(("Refresh", page), STATUS)]
    mark = "Normal" if stamp else "Unavailable"
    if page == "status":
        mark = health(["cpu", "memory", "disk"])
        active = [r[0] for r in conn.execute("SELECT severity FROM incidents WHERE resolved_at IS NULL")]
        if "critical" in active or service_health == "Critical":
            mark = "Critical"
        elif "warning" in active and mark != "Critical":
            mark = "Warning"
        elif mark == "Normal" and not (live_at and system_at and service_at):
            mark = "Unavailable"

        def usage(key):
            total = info.get(key + "_total")
            return value(key) + (f"  of {total / 2**30:.1f} GiB" if total else "")

        lines = [("CPU", value("cpu")), ("Memory", usage("memory")),
                 ("Disk /", usage("disk")), "", ("Services", f"{up}/{len(svc)} up" if svc else "—"),
                 ("Uptime", since), ("Open incidents", str(len(active)))]
        until = overrides.get("mute_until", 0)
        if until > now:
            lines.extend(["", ("Warnings muted until", clock(until))])
        stamp = live_at
        rows = [(("CPU", "cpu"), ("Memory", "memory"), ("Disk", "disk")),
                (("Network", "network"), ("Services", "services")),
                (("Incidents", "incidents"), THRESHOLDS),
                (("More", "more"), SETTINGS, ("Refresh", "status"))]
    elif page in ("cpu", "memory", "disk", "temperature"):
        key = "temp" if page == "temperature" else page
        if page in ("cpu", "memory"):
            stamp = live_at
        mark = health([key])
        lines = [("Current", value(key))]
        if key == "cpu":
            lines += [("Cores", info.get("cores", "—")), ("Load (1m)", info.get("load_average", "—")),
                      ("Per core", value("load"))]
        elif key == "memory":
            lines += [("Used", totals("memory")), ("Swap", value("swap"))]
        elif key == "disk":
            lines += [("Used", totals("disk")), ("Free", size(info.get("disk_free"))), ("Inodes", value("inode"))]
            for kind in ("ssd", "hdd"):
                if any(info.get(kind + k) is not None for k in ("_read", "_write")):
                    lines += ["", (kind.upper()+" read", value(kind+"_read")),
                              (kind.upper()+" write", value(kind+"_write"))]
            forecast, _ = fresh(conn, "forecast", now)
            if forecast and forecast["days"] is not None:
                lines.append(f"Full in {forecast['days']:.1f} days")
        else:
            lines += [(name, f"{temp:g}°C") for name, temp in info.get("temperatures", {}).items()]
            if info.get("temp") is None:
                lines.append("No sensor data")
        lines.extend(["", *boundaries(key)])
        rows.insert(0, (("Edit thresholds", "edit:"+key), ("Processes", "processes")))
    elif page == "network":
        stamp = live_at
        mark = health(["rx", "tx"])
        lines = [("Download", value("rx")), ("Upload", value("tx")),
                 "", ("Received", size(info.get("rx_total"))), ("Sent", size(info.get("tx_total")))]
        rows.insert(0, (("Download limits", "edit:rx"), ("Upload limits", "edit:tx")))
    elif page == "services":
        stamp = service_at
        mark = service_health
        lines = [(r["name"], r["status"]) for r in svc] or ["No service data"]
        ports, _ = fresh(conn, "ports", now)
        if ports:
            lines.append("")
        for row in ports or []:
            lines.append(("TCP "+str(row["port"]), "listening" if row["listening"] else "closed"))
            if not row["listening"]:
                mark = "Critical"
    elif page in ("processes", "ramtop"):
        sort = "cpu" if page == "processes" else "memory"
        lines = []
        for row in info.get("processes", {}).get(sort, []):
            if lines:
                lines.append("")
            lines.extend([row["name"], f"CPU {row['cpu'] or 0:.1f}% · RAM {row['memory']:.1f}%"])
        if not lines:
            lines.append("No recent process data")
        rows.insert(0, (("By CPU", "processes"), ("By memory", "ramtop")))
    elif page == "uptime":
        lines = [since, "Booted " + clock(boot, True) if boot else "Boot time unavailable"]
    elif page == "more":
        return View("More checks", config.HOSTNAME, (
            (("Processes", "processes"), ("Temperature", "temperature")),
            (("Uptime", "uptime"), ("Checks", "checks")),
            (("Help", "help"), STATUS)))
    else:
        security, _ = fresh(conn, "security", now)
        certs, _ = fresh(conn, "certificates", now)
        mark = health(["swap", "file_descriptor", "zombie", "temp"])
        if any(row["severity"] == "critical" for row in certs or []):
            mark = "Critical"
        elif mark != "Critical" and (any(row["severity"] == "warning" for row in certs or [])
                              or ((security or {}).get("count") or 0) >= config.SECURITY_UPDATE_WARNING_COUNT):
            mark = "Warning"
        lines = [("Swap", value("swap")), ("Open FDs", value("file_descriptor")),
                 ("Zombies", value("zombie")), ("Temperature", value("temp"))]
        if security:
            lines.extend(["", ("Security updates", security["count"] if security.get("count") is not None
                               else security["status"])])
        if certs:
            lines.append("")
            lines.extend((row["host"], row["detail"]) for row in certs)
    title = {"cpu": "CPU", "ramtop": "Processes by memory",
             "processes": "Processes by CPU"}.get(page, page.capitalize())
    if mark in ("Warning", "Critical"):
        title += " · " + mark
    footer = "Checked " + clock(stamp) if stamp else "No recent sample"
    if page == "status" and stamp and mark == "Normal":
        footer = f"Normal · {clock(stamp)}"
    elif mark == "Unavailable" and stamp:
        footer = "Data unavailable · " + clock(stamp)
    return View(title, lines, rows, footer, host=True)


def thresholds(overrides, index):
    keys = PAGES[index]
    lines = []
    buttons = []
    for key in keys:
        rule = limits(key, overrides)
        if lines:
            lines.append("")
        lines.append((rule.label, f"{rule.warning:g}{rule.unit} / {rule.critical:g}{rule.unit}"))
        buttons.append((rule.label, "edit:"+key))
    rows = [buttons[i:i+2] for i in range(0, len(buttons), 2)]
    rows += [[(str(n+1), f"limits:{n}") for n in range(len(PAGES))],
             [("Restore defaults", "reset"), STATUS]]
    return View(f"Thresholds · {index+1}/{len(PAGES)}", lines, rows, "Warning / Critical")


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
            state = " · ".join(filter(None, [LEVELS.get(row["severity"]), state]))
        if lines:
            lines.append("")
        lines.extend([(row["name"], state), clock(closed or row["started_at"], True)])
    return View("Incidents", lines or "No incidents.",
                ((("Refresh", "incidents"), STATUS),), host=True)


def notification(item):
    level, key = item["severity"], item["key"]
    title = f"{item['name']} · {LEVELS.get(level, 'Notice')}"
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
    return View(title, item["text"].replace(" · ", "\n"), rows, clock(item["time"], True), host=True)
