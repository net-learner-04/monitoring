# Server Monitor

A lightweight Linux collector with optional Discord notifications and a private, read-only web dashboard. The collector and dashboard run independently. The browser uses a local copy of [uPlot 1.6.32](https://github.com/leeoniya/uPlot) under the [MIT license](web/static/vendor/LICENSE).

## Quick install

Choose a permanent project directory on a Linux host with systemd, Bash and Python 3.9+ with venv and SQLite support. Stop any manually started collector first. Use a checkout that only trusted administrators can change. The collector runs its Python code as root, including the virtual environment in this directory.

```sh
git clone https://github.com/net-learner-04/monitoring.git
cd monitoring
sudo ./setup.sh
```

Review [config.py](config.py) before the first start. By default the collector can automatically restart inactive or failed `sshd`, `tailscaled`, `fail2ban` and `firewalld` services. Set `AUTO_RESTART = False` to monitor without restarting them. Check the expected TCP ports and any TLS hostnames.

Setup runs the application **directly from the directory containing setup.sh**. It creates a local Python environment, installs dependencies and sets up the dashboard account. It renders the two service templates with the absolute project path, installs those units under `/etc/systemd/system`, enables startup at boot and verifies fresh data. Keep the checkout in place while the services are running.

| Project path | Contents |
| --- | --- |
| `.env` | Optional Discord webhook, mode `600` |
| `.venv/` | Python and packages |
| `monitor.db` | SQLite metrics, incidents, notification queue and state |
| `log/server.log` | Collector logs |
| `config.py` | Service list, thresholds, ports, schedules and TLS hosts |

### Discord

Setup asks for just the webhook URL, with input hidden. Press Enter to keep the existing webhook or leave it empty for local monitoring. Unattended setup skips the prompt. The installer rewrites the project’s dedicated `.env` with a single setting. Move any unrelated settings elsewhere before running it.

```dotenv
DISCORD_WEBHOOK=
```

The hostname in an alert is plain text. The dashboard operates independently of Discord. To disable notifications, clear the value in `.env` and restart the collector.

### Installation options

| Command | Behavior |
| --- | --- |
| `sudo ./setup.sh` | Install or update the collector and dashboard in this checkout. |
| `sudo ./setup.sh --collector-only` | Install only the collector. Leave any previous dashboard unit unchanged. |
| `sudo ./setup.sh --discord` | Require a terminal for the webhook prompt. |
| `sudo ./setup.sh --tailscale` | Also configure private HTTPS on a signed-in Tailscale host without replacing existing Serve routes. |

### Updating or moving an installation

Back up the database and settings first. In the checkout run `git pull --ff-only`, then `sudo ./setup.sh`. Use the full installer when moving both services. It detects the previous collector directory from the installed systemd unit. If the project lacks `.env` or `monitor.db`, it imports the previous webhook or a SQLite snapshot respectively. Existing project files take precedence, even when the local webhook is empty. Check for an older local database before switching.

The previous directory stays intact. Reapply any changes from the previous `config.py` to the checkout before starting. Historical log files remain in the previous directory. Recreate the virtual environment if you move a checkout with an existing `.venv`. The files under `systemd/` are templates, so rerun setup after moving the project. Use systemd drop-ins for persistent unit customizations.

```sh
sudo systemctl status server-monitor server-dashboard
sudo systemctl restart server-monitor
sudo systemctl restart server-dashboard
```

### Running manually

For development without installing systemd units, run the following in the project directory. Use a single collector per database.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt -r requirements-web.txt
test -e .env || install -m 600 .env.example .env
.venv/bin/python main.py
```

Run `.venv/bin/python -m web.app` from a second terminal in the same checkout. System-wide collection and service restarts require appropriate permissions.

## Dashboard access

The dashboard listens on [127.0.0.1:8080](http://127.0.0.1:8080). It has no built-in login. Keep it on loopback and restrict access to authorized devices. Its API exposes hostnames, process names and service state. The systemd dashboard runs as `server-monitor` and needs read access to the project code, virtual environment and database. The service uses a [read-only bind mount](https://man7.org/linux/man-pages/man5/systemd.exec.5.html) for the project, keeping the webhook, logs and Git metadata inaccessible to it.

## Private HTTPS address

On the Linux host, check existing routes and permissions before configuring [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve). The host must be signed in and HTTPS certificates must be enabled for the tailnet. Limit access in the tailnet policy. If port 443 is already in use, choose another available Serve port such as `--https=8443`.

```sh
tailscale serve status
sudo tailscale serve --bg 8080
tailscale serve status
```

Use the exact URL printed by Serve, typically `https://<machine>.<tailnet>.ts.net`. No public DNS record or public dashboard port is required.

An SSH tunnel also works. Run `ssh -N -L 8080:127.0.0.1:8080 user@server` on your workstation and open `http://127.0.0.1:8080` there.

## Operation

| Interval | Work |
| --- | --- |
| 10 seconds | CPU, memory, network throughput and HDD/SSD throughput |
| 60 seconds | Root disk, load per logical CPU, swap, inodes, open files, zombies, temperature, processes, services, listening TCP ports and boot time |
| 1 minute | Write a history sample |
| 1 hour | Forecast disk capacity and trim old records |
| 24 hours | Verify configured TLS certificates and count pending security updates via dnf or yum |

Resource alerts require 180 seconds above the threshold. Severity changes and recoveries trigger a new notification. Port and service events are immediate. A restart must pass a follow-up status check and has a 15-minute cooldown. A listening socket only confirms local binding. Forecasts require a day of samples and warn when the projected time to full is at most seven days. Unavailable measurements are skipped. The first CPU sample per process may be zero.

Discord delivery runs separately from collection. Failures retry with increasing delays up to five minutes. Expired queue entries are removed after one day. Delivery can repeat if a successful request is interrupted before the database commit. History retention is seven days for metrics, 30 days for sent alerts and 90 days for resolved incidents. Daily logs in `log/server.log` rotate with seven backups. Use `journalctl -u server-monitor -u server-dashboard -f` for both services.

The dashboard refreshes every ten seconds while visible. Browser times are local. Chart history uses one-minute snapshots and averages longer ranges. The read-only endpoints are `/api/overview`, `/api/metrics?range=1h` (also 6h, 24h and 7d), `/api/services`, `/api/incidents?status=all&page=1` (also active and resolved) and `/api/system`.
