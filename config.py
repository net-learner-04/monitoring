"""Settings for a single Linux host. Intervals and durations are in seconds."""
import os
from dataclasses import dataclass
from pathlib import Path

BASE = Path(__file__).resolve().parent
DB_FILE = Path(os.getenv("MONITOR_DB", BASE / "monitor.db")).resolve()
SERVICES = ["sshd", "tailscaled", "fail2ban", "firewalld"]
AUTO_RESTART = True
RESTART_COOLDOWN = 900
LISTENING_PORTS = [22, 443]
SSL_DOMAINS = []
SSL_EXPIRY_WARNING_DAYS = 14
SECURITY_UPDATE_WARNING_COUNT = 10
TOP_PROCESS_COUNT = 5
CONFIRM_SECONDS = 180
FORECAST_DAYS = 7
METRIC_DAYS = 7
INCIDENT_DAYS = 90
ALERT_DAYS = 30

INTERVALS = {
    "live": 10, "system": 60, "services": 60, "ports": 60,
    "history": 60, "forecast": 3600, "maintenance": 3600,
    "certificates": 86400, "security": 86400,
}


@dataclass(frozen=True)
class Threshold:
    label: str
    warning: float
    critical: float
    unit: str = "%"


THRESHOLDS = {
    "cpu": Threshold("CPU usage", 85, 95),
    "memory": Threshold("Memory usage", 80, 90),
    "disk": Threshold("Disk usage", 75, 90),
    "inode": Threshold("Inode usage", 80, 90),
    "swap": Threshold("Swap usage", 50, 80),
    "load": Threshold("Load per core", 1, 2, "x"),
    "tx": Threshold("Upload", 30, 60, " MB/s"),
    "rx": Threshold("Download", 50, 100, " MB/s"),
    "hdd_read": Threshold("HDD read", 60, 100, " MB/s"),
    "hdd_write": Threshold("HDD write", 40, 80, " MB/s"),
    "ssd_read": Threshold("SSD read", 200, 400, " MB/s"),
    "ssd_write": Threshold("SSD write", 150, 300, " MB/s"),
    "zombie": Threshold("Zombie processes", 10, 30, ""),
    "file_descriptor": Threshold("File descriptors", 80, 90),
    "temp": Threshold("Temperature", 80, 90, "°C"),
}
