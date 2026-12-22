"""Run collection, queued alerts and private Telegram commands in one service."""
import logging
import signal
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from bot.client import Client
import config
import db
import incident
import logger
from checks import network, resource, service, system
from incident import Reading


def process_services(conn, rows, now):
    for row in rows:
        name = row["name"]
        key = "service:" + name
        healthy = row["status"] == "active"
        if row["action"] == "Automatic restart":
            active = conn.execute("SELECT 1 FROM incidents WHERE key=? AND resolved_at IS NULL",
                                  (key,)).fetchone()
            if not active:
                incident.event(conn, now, key, name, "restored", "Active after automatic restart")
                continue
        detail = row["action"] or row["status"].capitalize()
        incident.update(conn, Reading(key, name, "normal" if healthy else "critical",
                                      detail=detail), now)


def process_check(conn, name, data, now):
    if name in ("live", "system"):
        incident.resources(conn, data, now)
        if name == "system":
            previous = db.get(conn, "boot_epoch")
            if previous is not None and abs(previous - data["boot"]) > 2:
                incident.event(conn, now, "reboot", "System", "reboot", "Boot time changed")
            if previous != data["boot"]:
                db.put(conn, "boot_epoch", data["boot"])
    elif name == "services":
        process_services(conn, data, now)
    elif name == "ports":
        for row in data:
            port, ok = row["port"], row["listening"]
            incident.update(conn, Reading(f"port:{port}", f"TCP {port}",
                                          "normal" if ok else "critical",
                                          detail="Listening" if ok else "Not listening"), now)
    elif name == "certificates":
        for row in data:
            host = row["host"]
            incident.update(conn, Reading("ssl:" + host, host, row["severity"],
                                          detail=row["detail"]), now)
    elif name == "security" and data["count"] is not None:
        count = data["count"]
        level = "warning" if count >= config.SECURITY_UPDATE_WARNING_COUNT else "normal"
        incident.update(conn, Reading("security", "Security updates", level,
                                      detail=f"{count} pending"), now)
    elif name == "forecast" and data is not None:
        days = data["days"]
        soon = days is not None and days <= config.FORECAST_DAYS
        detail = f"Full in {days:.1f} days" if soon else "Capacity stable"
        disk = db.get(conn, "system", {})
        if soon and disk.get("disk_total") and disk.get("disk_free") is not None:
            growth = disk["disk_total"] * data["growth"] / 100
            detail += (f"\nFree {disk['disk_free'] / 2**30:.1f} GiB"
                       f" · Growth {growth / 2**30:.1f} GiB/day")
        incident.update(conn, Reading("forecast", "Disk forecast", "warning" if soon else "normal",
                                      detail=detail), now)


def save(name, data, now):
    with db.connect() as conn:
        db.put(conn, name, data)
        db.put(conn, name + "_at", now)
        process_check(conn, name, data, now)
        return db.has_alerts(conn)


def maintenance(name, now):
    with db.connect() as conn:
        if name == "history":
            db.record_metrics(conn, now)
        elif name == "maintenance":
            db.prune(conn, now)
        elif name == "forecast":
            data = system.forecast(conn, now)
            db.put(conn, name, data)
            db.put(conn, "forecast_at", now)
            process_check(conn, name, data, now)
            return db.has_alerts(conn)
    return False


def run(stop, bot):
    db.init_db()
    now = int(time.time())
    with db.connect() as conn:
        # A monitoring gap cannot count toward continuous over-threshold time.
        db.put(conn, "pending", {})
        incident.close_removed_targets(conn, now)
        db.prune(conn, now)
        alerts_due = db.has_alerts(conn)
    sampler = resource.Sampler()
    tasks = {"live": sampler.sample, "system": resource.system, "ports": network.ports,
             "services": service.services, "certificates": network.certificates,
             "security": system.security}
    due = dict.fromkeys(config.INTERVALS, 0)
    start = time.monotonic()
    due["live"] = start + 1
    due["history"] = due["forecast"] = start + 2
    due["maintenance"] = start + config.INTERVALS["maintenance"]
    due["delivery"] = 0
    threading.Thread(target=bot.poll, args=(stop,), name="telegram", daemon=True).start()
    pending = {}
    backoff = 5
    logging.info("Collector started")
    with ThreadPoolExecutor(max_workers=4) as pool:
        while not stop.is_set():
            tick, now = time.monotonic(), int(time.time())
            for name, future in list(pending.items()):
                if not future.done():
                    continue
                del pending[name]
                try:
                    result = future.result()
                    if name == "delivery":
                        due[name] = tick + (2 if result else backoff)
                        backoff = 5 if result else min(300, backoff * 2)
                    else:
                        alerts_due = save(name, result, now)
                except Exception:
                    logging.exception("Background task failed (%s)", name)
                    due[name] = tick + 60
            for name in due:
                if tick < due[name] or name in pending:
                    continue
                due[name] = tick + config.INTERVALS.get(name, 2)
                try:
                    if name == "delivery":
                        # The collector is the only producer. Skip empty worker jobs
                        # and SQLite connections until a check queues an alert.
                        if alerts_due:
                            pending[name] = pool.submit(bot.deliver)
                    elif name in ("system", "live"):
                        # psutil tracks CPU deltas per calling thread.
                        alerts_due = save(name, tasks[name](), now)
                    elif name in tasks:
                        pending[name] = pool.submit(tasks[name])
                    else:
                        alerts_due = maintenance(name, now) or alerts_due
                except Exception:
                    logging.exception("Scheduled task failed (%s)", name)
            stop.wait(0.5)
    logging.info("Collector stopped")


if __name__ == "__main__":
    if not sys.platform.startswith("linux"):
        raise SystemExit("The collector requires Linux.")
    logger.configure()
    try:
        client = Client.load()
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    shutdown = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: shutdown.set())
    run(shutdown, client)
