"""English Telegram views. Escape all host and measurement data before sending."""
from dataclasses import dataclass
from datetime import datetime
from html import escape

import config
import db
import incident
from bot.settings import limits

DOT = {"warning": "🟡", "critical": "🔴", "normal": "🟢", "recovery": "🟢", "restored": "🟢"}
STATUS = ("Status", "status")
SETTINGS = ("Settings", "settings")
THRESHOLDS = ("Thresholds", "thresholds")
PAGES = [list(config.LABELS)[i:i+5] for i in range(0, len(config.LABELS), 5)]


@dataclass
class View:
    title: str
    body: str
    rows: tuple = ()
    fixed: bool = False

    def payload(self):
        text = escape(self.body[:2600])
        if self.fixed:
            text = f"<pre>{text}</pre>"
        keyboard = [[{"text": label, "callback_data": data} for label, data in row]
                    for row in self.rows]
        return dict(text=f"<b>{escape(self.title[:180])}</b>\n{text}", parse_mode="HTML",
                    reply_markup={"inline_keyboard": keyboard},
                    link_preview_options={"is_disabled": True})


def clock(ts, full=False):
    fmt = "%b %d, %H:%M %Z" if full else "%H:%M:%S %Z"
    return datetime.fromtimestamp(ts, config.TIMEZONE).strftime(fmt)


def size(value):
    return "—" if value is None else f"{value / 2**30:.1f} GiB"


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

    def dot(keys):
        levels = [incident.evaluate(k, info[k], overrides).severity
                  for k in keys if info.get(k) is not None]
        if not levels:
            return "⚪"
        return "🔴" if "critical" in levels else "🟡" if "warning" in levels else "🟢"

    def line(label, text):
        return f"{label:<12}{text}"

    def bar(key):
        rule = limits(key, overrides)
        return f"🟡 >{rule.warning:g}{rule.unit}   🔴 >{rule.critical:g}{rule.unit}"

    def totals(key):
        return f"{size(info.get(key+'_used'))} / {size(info.get(key+'_total'))}"

    svc = services or []
    up = sum(row["status"] == "active" for row in svc)
    service_dot = "⚪" if not services else ("🟢" if up == len(svc) else "🔴")
    boot = info.get("boot")
    since = uptime(now-boot) if boot else "—"
    stamp = system_at
    rows = [(("Refresh", page), STATUS)]
    mark = "🟢" if stamp else "⚪"
    if page == "status":
        mark = dot(["cpu", "memory", "disk"])
        active = [r[0] for r in conn.execute("SELECT severity FROM incidents WHERE resolved_at IS NULL")]
        if "critical" in active or service_dot == "🔴":
            mark = "🔴"
        elif "warning" in active and mark != "🔴":
            mark = "🟡"
        elif mark == "🟢" and not (live_at and system_at and service_at):
            mark = "⚪"

        def usage(key):
            total = info.get(key + "_total")
            return value(key) + (f"  of {total / 2**30:.1f} GiB" if total else "")

        lines = [line("CPU", value("cpu")), line("Memory", usage("memory")),
                 line("Disk /", usage("disk")), line("Services", f"{up}/{len(svc)} up" if svc else "—"),
                 line("Uptime", since), line("Open", str(len(active)))]
        until = overrides.get("mute_until", 0)
        if until > now:
            lines.append("🟡 Muted until " + clock(until))
        stamp = live_at
        rows = [(("CPU", "cpu"), ("Memory", "memory"), ("Disk", "disk")),
                (("Network", "network"), ("Services", "services")),
                (("Incidents", "incidents"), THRESHOLDS),
                (("More", "more"), SETTINGS, ("Refresh", "status"))]
    elif page in ("cpu", "memory", "disk", "temperature"):
        key = "temp" if page == "temperature" else page
        if page in ("cpu", "memory"):
            stamp = live_at
        mark = dot([key])
        lines = [line("Current", value(key))]
        if key == "cpu":
            lines += [line("Cores", info.get("cores", "—")), line("Load (1m)", info.get("load_average", "—")),
                      line("Per core", value("load"))]
        elif key == "memory":
            lines += [totals("memory"), line("Swap", value("swap"))]
        elif key == "disk":
            lines += [totals("disk"), line("Free", size(info.get("disk_free"))), line("Inodes", value("inode"))]
            for kind in ("ssd", "hdd"):
                if any(info.get(kind + k) is not None for k in ("_read", "_write")):
                    lines += [line(kind.upper()+" read", value(kind+"_read")),
                              line(kind.upper()+" write", value(kind+"_write"))]
            forecast, _ = fresh(conn, "forecast", now)
            if forecast and forecast["days"] is not None:
                lines.append(f"Full in {forecast['days']:.1f} days")
        else:
            lines += [line(name, f"{temp:g}°C") for name, temp in info.get("temperatures", {}).items()]
            if info.get("temp") is None:
                lines.append("No sensor data")
        lines.extend(["", bar(key)])
        rows.insert(0, (("Edit thresholds", "edit:"+key), ("Processes", "processes")))
    elif page == "network":
        stamp = live_at
        mark = dot(["rx", "tx"])
        lines = [line("Download", value("rx")), line("Upload", value("tx")),
                 line("Received", size(info.get("rx_total"))), line("Sent", size(info.get("tx_total")))]
        rows.insert(0, (("Download limits", "edit:rx"), ("Upload limits", "edit:tx")))
    elif page == "services":
        stamp = service_at
        mark = service_dot
        lines = [line(r["name"], r["status"]) for r in svc] or ["No service data"]
        ports, _ = fresh(conn, "ports", now)
        for row in ports or []:
            lines.append(line("TCP "+str(row["port"]), "listening" if row["listening"] else "closed"))
            if not row["listening"]:
                mark = "🔴"
    elif page in ("processes", "ramtop"):
        sort = "cpu" if page == "processes" else "memory"
        lines = ["Process         CPU%    RAM%"]
        for row in info.get("processes", {}).get(sort, []):
            lines.append(f"{row['name'][:13]:14}{row['cpu'] or 0:6.1f}  {row['memory']:6.1f}")
        rows.insert(0, (("By CPU", "processes"), ("By memory", "ramtop")))
    elif page == "uptime":
        lines = [since, "Booted " + clock(boot, True) if boot else "Boot time unavailable"]
    elif page == "more":
        return View(config.HOSTNAME, "More checks", (
            (("Processes", "processes"), ("Temperature", "temperature")),
            (("Uptime", "uptime"), ("Checks", "checks")),
            (("Help", "help"), STATUS)))
    else:
        security, _ = fresh(conn, "security", now)
        certs, _ = fresh(conn, "certificates", now)
        mark = dot(["swap", "file_descriptor", "zombie", "temp"])
        if any(row["severity"] == "critical" for row in certs or []):
            mark = "🔴"
        elif mark != "🔴" and (any(row["severity"] == "warning" for row in certs or [])
                              or ((security or {}).get("count") or 0) >= config.SECURITY_UPDATE_WARNING_COUNT):
            mark = "🟡"
        lines = [line("Swap", value("swap")), line("Open FDs", value("file_descriptor")),
                 line("Zombies", value("zombie")), line("Temperature", value("temp"))]
        if security:
            lines.append("Security updates: " + str(security.get("count") if security.get("count") is not None
                                                    else security["status"]))
        lines += [f"{row['host']} · {row['detail']}" for row in certs or []]
    lines += ["", "Checked " + clock(stamp) if stamp else "No recent sample"]
    title = "CPU" if page == "cpu" else "Processes" if page == "ramtop" else page.capitalize()
    suffix = "" if page == "status" else " · " + title
    return View(f"{mark} {config.HOSTNAME}{suffix}", "\n".join(lines), rows, True)


def thresholds(overrides, index):
    keys = PAGES[index]
    lines = []
    buttons = []
    for key in keys:
        rule = limits(key, overrides)
        lines.append(f"{rule.label}\n🟡 {rule.warning:g}{rule.unit}    🔴 {rule.critical:g}{rule.unit}")
        buttons.append((rule.label, "edit:"+key))
    rows = [buttons[i:i+2] for i in range(0, len(buttons), 2)]
    rows += [[(str(n+1), f"limits:{n}") for n in range(len(PAGES))],
             [("Restore defaults", "reset"), STATUS]]
    return View(f"Thresholds · {index+1}/{len(PAGES)}", "\n\n".join(lines), rows)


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
        mark = ("⚪" if state.startswith("Closed") else "🟢") if closed else DOT.get(row["severity"], "⚪")
        lines.append(f"{mark} {row['name']} · {state}\n{clock(closed or row['started_at'], True)}")
    return View(config.HOSTNAME + " · Incidents", "\n\n".join(lines) or "No incidents.",
                ((("Refresh", "incidents"), STATUS),))


def notification(item):
    level, key = item["severity"], item["key"]
    title = f"{DOT.get(level, '⚪')} {config.HOSTNAME} · {item['name']}"
    if level == "recovery":
        title += " recovered"
    elif level == "reboot":
        title += " restarted"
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
    return View(title, item["text"] + "\n\n" + clock(item["time"], True), rows)
