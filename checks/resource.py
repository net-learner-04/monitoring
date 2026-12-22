"""Non-blocking CPU, process and throughput sampling."""
import math
import os
import time
from heapq import nlargest
from pathlib import Path

import psutil

import config


def disk_types():
    types = {}
    for path in Path("/sys/block").glob("*/queue/rotational"):
        device = path.parents[1]
        if (device / "device").exists():
            try:
                types[device.name] = "hdd" if path.read_text().strip() == "1" else "ssd"
            except OSError:
                continue
    return types


def counters(types):
    try:
        net = psutil.net_io_counters()
    except OSError:
        net = None
    totals = {"tx": net.bytes_sent, "rx": net.bytes_recv} if net else {}
    if not types:
        return totals
    try:
        devices = psutil.disk_io_counters(perdisk=True) or {}
    except OSError:
        return totals
    for name, io in devices.items():
        if name in types:
            for field in ("read", "write"):
                key = f"{types[name]}_{field}"
                totals[key] = totals.get(key, 0) + getattr(io, field + "_bytes")
    return totals


def rates(before, after, elapsed):
    if elapsed <= 0:
        return {}
    return {key: round((value - before[key]) / elapsed / 1048576, 2)
            for key, value in after.items() if key in before and value >= before[key]}


class Sampler:
    def __init__(self):
        self.types = disk_types()
        self.last = counters(self.types)
        self.at = time.monotonic()
        psutil.cpu_percent()

    def sample(self):
        now = time.monotonic()
        current = counters(self.types)
        speed = rates(self.last, current, now - self.at)
        self.last, self.at = current, now
        memory = psutil.virtual_memory()
        for key in ("tx", "rx", "hdd_read", "hdd_write", "ssd_read", "ssd_write"):
            speed.setdefault(key, None)
        return dict(cpu=psutil.cpu_percent(), memory=memory.percent, memory_total=memory.total,
                    memory_used=memory.total - memory.available,
                    tx_total=current.get('tx'), rx_total=current.get('rx'), **speed)


def processes():
    rows = []
    zombies = 0
    for process in psutil.process_iter(["name", "status", "memory_percent", "cpu_percent"]):
        info = process.info
        zombies += info["status"] == psutil.STATUS_ZOMBIE
        rows.append(dict(name=info["name"] or "Unknown",
                         cpu=info["cpu_percent"], memory=round(info["memory_percent"] or 0, 2)))
    top = {}
    for key in ("cpu", "memory"):
        top[key] = nlargest(config.TOP_PROCESS_COUNT, rows, key=lambda row, field=key: row[field] or 0)
    return zombies, top


def temperatures():
    try:
        sensors = psutil.sensors_temperatures()
    except (AttributeError, OSError):
        return {}
    result = {}
    for name, group in sensors.items():
        readings = [entry.current for entry in group
                    if entry.current is not None and math.isfinite(entry.current)]
        if readings:
            result[name] = max(readings)
    return result


def system():
    disk = psutil.disk_usage("/")
    zombies, top = processes()
    count = psutil.cpu_count() or 1
    load = psutil.getloadavg()[0]
    sensors = temperatures()
    result = dict(boot=int(psutil.boot_time()), cores=count, load=round(load / count, 3),
                  load_average=round(load, 2), disk=disk.percent, disk_total=disk.total,
                  disk_used=disk.used, disk_free=disk.free, swap=psutil.swap_memory().percent,
                  zombie=zombies, processes=top, inode=None, file_descriptor=None,
                  temperatures=sensors, temp=max(sensors.values(), default=None))
    try:
        stats = os.statvfs("/")
        if stats.f_files:
            result["inode"] = round(100 * (1 - stats.f_ffree / stats.f_files), 2)
    except (AttributeError, OSError):
        pass
    try:
        used, _, maximum = Path("/proc/sys/fs/file-nr").read_text().split()
        result["file_descriptor"] = round(int(used) / int(maximum) * 100, 2)
    except (OSError, ValueError, ZeroDivisionError):
        pass
    return result
