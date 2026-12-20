# Server Monitor

A lightweight Linux collector with optional Discord notifications and a private, read-only web dashboard. The collector and dashboard run independently. The browser uses a local copy of [uPlot 1.6.32](https://github.com/leeoniya/uPlot) under the [MIT license](web/static/vendor/LICENSE).

## Quick install

Use a trusted checkout on Linux with systemd, Bash and Python 3.9+ with venv and SQLite support. Stop any manually started `python3 main.py` process first. Review [config.py](config.py) before installation. The collector runs as root and can automatically restart inactive or failed `sshd`, `tailscaled`, `fail2ban` and `firewalld` services. Set `AUTO_RESTART = False` for monitoring only.

```sh
git clone https://github.com/net-learner-04/monitoring.git
cd monitoring
sudo ./setup.sh
```

During interactive setup, enter the **Discord webhook URL** (hidden) and **dashboard URL** (optional, including `https://` or `http://`). Press Enter to keep an existing value or leave a new one empty. Setup saves both settings in `/opt/server-monitor/.env` with mode `600` and prints the path. Rerun `sudo ./setup.sh` to change either value. No extra copy of the webhook is written to the checkout.

The installer copies the application into `/opt/server-monitor`, installs Python dependencies in a virtual environment, creates the service account and enables both systemd units at boot. It starts the services and checks for a new sample and a working dashboard API. The dashboard runs as the unprivileged `server-monitor` user on [127.0.0.1:8080](http://127.0.0.1:8080).

| Command | Behavior |
| --- | --- |
| `sudo ./setup.sh --collector-only` | Skip the web dependencies and dashboard unit. Leave an existing dashboard installed. |
| `sudo ./setup.sh --discord` | Prompt only for the webhook URL and keep the current dashboard link. |
| `sudo ./setup.sh --tailscale` | Enable private HTTPS on a signed-in Tailscale host. Existing Serve routes are left alone. |
| `sudo ./setup.sh --discord --tailscale` | Prompt for just the webhook, then configure Tailscale Serve. |

### Configuration and updates

On first installation the script copies `config.py` and any local `.env` from your checkout and imports an existing `monitor.db` using SQLite backup. Existing files in `/opt/server-monitor` take precedence. Without a terminal the default installer skips the prompts and uses existing values or the empty template. The `--discord` option requires a terminal. Discord is optional. Only the collector reads `/opt/server-monitor/.env`, which is restricted to root.

Edit `/opt/server-monitor/config.py` to change service names, thresholds, ports or TLS hosts. Edit `/opt/server-monitor/.env` for `DISCORD_WEBHOOK` and the optional `DASHBOARD_URL` link in Discord. Restart the collector after changes.

```sh
sudo systemctl restart server-monitor
sudo systemctl status server-monitor server-dashboard
```

To update, back up your installed configuration and database. Run `git pull --ff-only` in the checkout and rerun the installer with the same dashboard choice. It refreshes application files and the supplied systemd units. Keep unit customizations in systemd drop-ins. The installer assumes the default database path. If upgrading from a legacy release, merge your custom settings into the current config format first.

## Manual installation

Skip this section if you used `setup.sh`.

Use Python 3.9 or newer with systemd. The example units assume a root-owned checkout at `/opt/server-monitor`. Run the installation as an administrator. Keep the checkout and virtual environment writable only by administrators because the collector runs as root to restart services.

```sh
cd /opt/server-monitor
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
getent group server-monitor >/dev/null || groupadd --system server-monitor
id server-monitor >/dev/null 2>&1 || useradd --system --no-create-home --gid server-monitor --shell /sbin/nologin server-monitor
test -e .env || install -m 600 .env.example .env
chmod 600 .env
```

Review [config.py](config.py) **before starting the collector**. By default it attempts to restart inactive or failed `sshd`, `tailscaled`, `fail2ban` and `firewalld` services. Remove services you do not use or set `AUTO_RESTART = False` for monitoring only. Verify the expected TCP ports (22 and 443 by default) and set any TLS hostnames in `SSL_DOMAINS`.

Set `DISCORD_WEBHOOK` in `.env` for notifications. Leave it empty for local monitoring only. Set `DASHBOARD_URL` to an optional browser URL to link the hostname in Discord. Restart the collector after editing either setting.

```sh
install -m 644 systemd/server-monitor.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now server-monitor
systemctl status server-monitor
```

### Upgrade an existing installation

Stop the old collector and back up `monitor.db`, `.env` and your configuration first. Reapply your local thresholds, service list, ports and TLS hostnames to the new config. Replace the previous unit if necessary. On first start the collector imports recent disk samples, the previous boot time and active resource incidents. Imported incidents begin at migration time because the old database had no start timestamp. The original tables remain in place.

If reusing an existing database, give the dashboard group read access with `chgrp server-monitor monitor.db && chmod 640 monitor.db`. The supplied collector unit assigns the correct group to new databases. Set `MONITOR_DB` in both systemd units to override the default database location. Keep only one collector running.

### Optional dashboard

```sh
cd /opt/server-monitor
.venv/bin/python -m pip install -r requirements-web.txt
install -m 644 systemd/server-dashboard.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now server-dashboard
curl -fsS http://127.0.0.1:8080/api/overview
```

Open [http://127.0.0.1:8080](http://127.0.0.1:8080) on the server. For development run `python -m web.app` from the project root. The web app waits for the collector if the database is missing. It has no built-in login. Keep it on loopback and restrict access to authorized devices. Its API exposes hostnames, process names and service state.

## Private HTTPS address

On the Linux host, check existing routes and permissions before configuring [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve). The host must be signed in and HTTPS certificates must be enabled for the tailnet. Limit access in the tailnet policy. If port 443 is already in use, choose another available Serve port such as `--https=8443`.

```sh
tailscale serve status
sudo tailscale serve --bg 8080
tailscale serve status
```

Use the exact URL printed by Serve, typically `https://<machine>.<tailnet>.ts.net`. Copy it to `DASHBOARD_URL` and restart `server-monitor` if you want the Discord link. Anyone who can read that Discord channel will see the address. No public DNS record or public dashboard port is required.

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
