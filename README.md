# Monitoring

A lightweight Linux collector with optional Discord notifications and a private, read-only web dashboard. The collector and dashboard run independently. The browser uses a local copy of [uPlot 1.6.32](https://github.com/leeoniya/uPlot) under the [MIT license](web/static/vendor/LICENSE).

## Quick install

Use Linux with systemd, Bash and Python 3.9+ with venv and SQLite support. Choose a permanent checkout that only trusted administrators can change. The collector runs as root to restart services. Stop any manually started collector before installing.

```sh
git clone https://github.com/net-learner-04/monitoring.git
cd monitoring
```

Review [config.py](config.py) before running setup. By default the collector can automatically restart inactive or failed `sshd`, `tailscaled`, `fail2ban` and `firewalld` services. Set `AUTO_RESTART = False` to monitor without restarting them. Check the expected TCP ports and any TLS hostnames.

Run the installer once. Press Enter at the hidden Discord prompt to keep the current webhook or skip notifications.

```sh
sudo ./setup.sh
sudo systemctl status monitoring monitoring-dashboard
```

Open [http://127.0.0.1:8080](http://127.0.0.1:8080) on the host. For remote access see [Private HTTPS address](#private-https-address).

Setup installs the application in place. It creates a virtual environment, installs dependencies and calls [the systemd installer](systemd/install.py). The installer registers `monitoring.service` and `monitoring-dashboard.service` under `/etc/systemd/system`, verifies a fresh collector sample and a matching dashboard response, then enables startup at boot. Keep the checkout in place while the services run.

| Project path | Contents |
| --- | --- |
| `.env` | Optional Discord webhook, mode `600` |
| `.venv/` | Python and packages |
| `monitor.db` | SQLite metrics, incidents, notification queue and state |
| `log/server.log` | Collector logs |
| `config.py` | Service list, thresholds, ports, schedules and TLS hosts |

### Discord

Unattended setup skips the prompt. The installer rewrites the project’s dedicated `.env` with a single setting. Move any unrelated settings elsewhere before running it.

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

Back up the database and settings. Run the following from your checkout. Use the full installer to migrate both services.

```sh
git pull --ff-only
sudo ./setup.sh
```

The installer recognizes the previous `server-monitor.service` and `server-dashboard.service` units by their descriptions and commands. It stops the old processes before starting the replacements and disables the old units after the startup check succeeds. It leaves the old files in place and reuses the existing service account on upgrades. New installations use the `monitoring-dashboard` account. A conflicting unit owned by another application blocks installation under that name.

When moving to another directory, setup imports the previous webhook and a SQLite snapshot only for files missing from the new checkout. Existing project files take priority, even an empty webhook. Reapply any custom `config.py` settings and systemd drop-ins yourself. If startup fails, setup attempts to restore the previous unit definitions and running services. It does not roll back code, dependencies or data.

```sh
sudo systemctl restart monitoring monitoring-dashboard
sudo journalctl -u monitoring -u monitoring-dashboard -f
```

### Running manually

For development without installing systemd units, run the following in the project directory. Use a single collector per database.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt -r requirements-web.txt
test -e .env || install -m 600 .env.example .env
.venv/bin/python main.py
```

Run `.venv/bin/python -m web.app` from a second terminal in the same checkout. Service checks run without interactive password prompts. Automatic restart requires sufficient privileges.

### Service startup errors

If the journal reports `203/EXEC` for a path ending in `.venv/bin/python`, update the checkout and rerun `sudo ./setup.sh` to regenerate both service definitions. The units now run the resolved base Python executable in isolated mode. The launcher loads dependencies from the project virtual environment. The dashboard sees the same checkout through a private read-only mount at `/run/monitoring-dashboard`. This keeps the project in place without opening the parent home directory.

To see untruncated errors for the current boot, run this command.

```sh
sudo journalctl -b -u monitoring -u monitoring-dashboard --no-pager -l -n 50
```

## Dashboard access

The dashboard listens on [127.0.0.1:8080](http://127.0.0.1:8080). It has no built-in login. Keep it on loopback and restrict access to authorized devices. Its API exposes hostnames, process names and service state. The dashboard account needs read access to the project code, virtual environment and database. The service uses a [read-only bind mount](https://man7.org/linux/man-pages/man5/systemd.exec.5.html) for the project, keeping the webhook, logs and Git metadata inaccessible to it.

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

Discord delivery runs separately from collection. Failures retry with increasing delays up to five minutes. Expired queue entries are removed after one day. Delivery can repeat if a successful request is interrupted before the database commit. History retention is seven days for metrics, 30 days for sent alerts and 90 days for resolved incidents. Daily logs in `log/server.log` rotate with seven backups.

The dashboard refreshes every ten seconds while visible. Browser times are local. Chart history uses one-minute snapshots and averages longer ranges. The read-only endpoints are `/api/overview`, `/api/metrics?range=1h` (also 6h, 24h and 7d), `/api/services`, `/api/incidents?status=all&page=1` (also active and resolved) and `/api/system`.
