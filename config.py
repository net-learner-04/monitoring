"""Local defaults. Telegram overrides are read from SQLite at check time."""
import configparser
import math
import re
import socket
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

BASE = Path(__file__).resolve().parent
DB_FILE = BASE / "monitor.db"
TOP_PROCESS_COUNT = 5
METRIC_DAYS = 7
INCIDENT_DAYS = 90
ALERT_DAYS = 30
OUTBOX_SECONDS = 24 * 60 * 60

LABELS = {
    "cpu": ("CPU", "%"), "memory": ("Memory", "%"), "disk": ("Disk /", "%"),
    "swap": ("Swap", "%"), "inode": ("Inodes", "%"), "temp": ("Temperature", "°C"),
    "load": ("Load per core", "x"), "tx": ("Upload", " MB/s"), "rx": ("Download", " MB/s"),
    "hdd_read": ("HDD read", " MB/s"), "hdd_write": ("HDD write", " MB/s"),
    "ssd_read": ("SSD read", " MB/s"), "ssd_write": ("SSD write", " MB/s"),
    "zombie": ("Zombie processes", ""), "file_descriptor": ("File descriptors", "%"),
}


@dataclass(frozen=True)
class Threshold:
    label: str
    warning: float
    critical: float
    unit: str


def threshold(key, pair):
    label, unit = LABELS[key]
    try:
        low, high = map(float, pair)
    except (ValueError, TypeError):
        raise ValueError(f"{label} requires two numbers.") from None
    if not (0 <= low < high and math.isfinite(high)):
        raise ValueError(f"{label} requires two increasing, non-negative limits.")
    if unit == "%" and high >= 100:
        raise ValueError("Percentage limits must be below 100.")
    if key == "zombie" and not (low.is_integer() and high.is_integer()):
        raise ValueError("Process limits must be whole numbers.")
    return Threshold(label, low, high, unit)


def read_settings():
    parser = configparser.ConfigParser(interpolation=None)
    with (BASE / "monitoring.conf.example").open(encoding="utf-8") as stream:
        parser.read_file(stream)
    expected = {section: set(parser[section]) for section in parser.sections()}
    path = BASE / "monitoring.conf"
    if path.exists():
        with path.open(encoding="utf-8") as stream:
            parser.read_file(stream)
    for section in parser.sections():
        if section not in expected or set(parser[section]) != expected[section]:
            raise ValueError(f"Unknown setting in [{section}]. Check monitoring.conf.example.")
    return parser


def positive(section, name):
    value = settings.getint(section, name)
    if value <= 0:
        raise ValueError(f"{name} must be positive.")
    return value


def items(name, convert=str):
    entries = settings["services"][name].split(",")
    return list(dict.fromkeys(convert(x.strip()) for x in entries if x.strip()))


settings = read_settings()
HOSTNAME = settings["general"]["hostname"] or socket.gethostname()
try:
    TIMEZONE = ZoneInfo(settings["general"]["timezone"])
except ZoneInfoNotFoundError:
    raise ValueError("Unknown timezone. Check monitoring.conf and install tzdata.") from None

INTERVALS = {key: positive("intervals", key) for key in settings["intervals"]}
THRESHOLDS = {}
for key in LABELS:
    option = "temperature" if key == "temp" else key
    THRESHOLDS[key] = threshold(key, settings["thresholds"][option].split(","))

SERVICES = items("watch")
if any(not re.fullmatch(r"[a-zA-Z0-9_][\w@.:-]*", name) for name in SERVICES):
    raise ValueError("Invalid service name.")
LISTENING_PORTS = items("ports", int)
if any(not 1 <= port <= 65535 for port in LISTENING_PORTS):
    raise ValueError("Invalid TCP port.")
SSL_DOMAINS = items("ssl_domains")
AUTO_RESTART = settings.getboolean("services", "auto_restart")
RESTART_COOLDOWN = positive("services", "restart_cooldown")
CONFIRM_SECONDS = positive("alerts", "confirm_seconds")
REMINDER_SECONDS = positive("alerts", "reminder_seconds")
RECOVERY = settings.getboolean("alerts", "recovery")
FORECAST_DAYS = positive("alerts", "forecast_days")
SSL_EXPIRY_WARNING_DAYS = positive("alerts", "certificate_days")
SECURITY_UPDATE_WARNING_COUNT = positive("alerts", "security_updates")
