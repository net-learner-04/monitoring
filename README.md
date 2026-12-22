# Monitoring

A single Linux service for host checks, private Telegram alerts and interactive status queries. No web server, inbound bot port or public domain is required.

## Install or upgrade

Use a trusted checkout on a Linux host with systemd, Python 3.9+, venv, SQLite and the system time zone database. The service runs as root for system checks and local service restarts. Anyone who can change this checkout can change what root runs. Restrict write access to trusted administrators.

1. Create a dedicated bot with [@BotFather](https://t.me/BotFather) using /newbot. Open its private chat and press Start. Only one collector should poll this token.
2. Clone the repository and run the installer.

```sh
git clone https://github.com/net-learner-04/monitoring.git
cd monitoring
sudo ./setup.sh
```

3. Paste the token at the hidden prompt. Enter your numeric Telegram user ID, or leave it blank on first setup and send the one-time pairing command shown in the terminal to the bot in private. Keep the pairing code private. Existing credentials are retained on Enter.
4. Send `/status` to the bot. Use the inline buttons for details and settings.

## Update an existing installation

For a Python-only update, run the following from the project directory. The running service loads the new code when it restarts.

```sh
git pull --ff-only && sudo systemctl restart monitoring
```

For changes to dependencies, the installer or the systemd unit, run `git pull --ff-only && sudo ./setup.sh` instead. Press Enter to reuse the existing Telegram credentials.

Setup validates the credentials and private chat before replacing the service. A bot with an active webhook cannot be used for polling. Network access to api.telegram.org over HTTPS is required. For unattended setup, populate both fields in a private project-local `.env` before running setup.

The installer keeps the project database and existing `monitoring.conf`. It replaces previous webhook credentials in `.env` with the Telegram token and admin ID. It stops recognized legacy units before starting the replacement collector and removes them after a successful startup check. Existing Tailscale Serve routes and system accounts are left untouched. Review any old route forwarding to port 8080 separately. Previously installed web packages may remain unused in an existing virtual environment.

## Telegram commands

| Command | Result |
| --- | --- |
| /status | Overview, freshness, uptime and open incident count |
| /cpu, /memory, /disk | CPU load, memory and swap, root disk, inodes and I/O |
| /network | Transfer rates and interface counter totals |
| /services | Service and TCP listener status |
| /processes | Top processes by CPU or memory |
| /temperature, /uptime | Available sensor peaks and boot time |
| /incidents | Open and recent incidents |
| /thresholds | Browse all limits, edit one pair or restore local defaults |
| /settings | Alert preferences and timing summary |
| /mute, /unmute | Pause or resume warnings |
| /history | Recent settings changes and undo |
| /cancel, /help | Cancel pending input or list commands |

Only the configured administrator's private chat can query or change settings. Telegram cannot run shell commands, restart services or modify the list of watched units. Navigation edits an existing view. Opening an alert starts a separate view to keep the alert intact.

## Alert behavior

- `/status` shows overall health beside the title. Detailed views group readings and emphasize values. The italic footer shows the server name and sample time, event time or menu time. Missing readings show a dash or an unavailable notice.
- Alert titles describe the event, such as **High CPU Usage** or **CPU Recovered**. Resource alerts show the current value and the threshold crossed. Recovery messages include the peak and duration when available.
- CPU, memory and transfer rates refresh every 10 seconds. Disk, temperature, service and port checks run every minute. Refresh reads the latest sample. Missing or stale samples are excluded.
- Resource readings must stay strictly above a limit for 180 seconds by default. Service and port failures are immediate. Repeat alerts are limited to once per hour per unchanged incident, evaluated when the next sample arrives.
- Warnings can be muted for 15 minutes to 6 hours. A warning still active when the mute ends is eligible at the next check. Critical alerts stay enabled. Recovery messages can be switched off separately.
- The disk forecast needs at least a day of samples. The default warning horizon is seven days. Certificate and security checks run daily. Security updates are checked with dnf or yum.
- Alerts are queued locally for up to a day during delivery failures. An offline host cannot report its own outage. Detecting that requires an external check.

## Configuration

All runtime data stays in the checkout. Keep secrets, logs and the database out of version control.

| File | Purpose |
| --- | --- |
| `.env` | TELEGRAM_BOT_TOKEN and TELEGRAM_ADMIN_ID, mode 600 |
| `monitoring.conf` | Site defaults copied from monitoring.conf.example on first setup |
| `monitor.db` | Measurements, incidents, delivery queue, remote overrides and last 100 settings changes |
| `log/server.log` | Rotating collector log |

To edit a threshold, open **Thresholds**, select a metric, send two numbers such as `80 90` and check the preview before pressing **Apply**. You can check status or refresh a view during editing. Starting a new edit replaces the previous draft. Confirmations expire after three minutes. Percentage limits must satisfy 0 ≤ lower < upper < 100. Changes take effect at the next check and survive restarts. **Undo** previews the previous settings before restoring them. **Restore defaults** removes all threshold overrides while preserving alert preferences.

Local edits to `monitoring.conf` require a service restart. Telegram overrides take precedence over local defaults. Use the local file to configure sampling intervals, hostname, IANA timezone, watched services, ports, TLS domains and automatic restarts. By default the collector checks sshd, tailscaled, fail2ban and firewalld, and ports 22 and 443. Review these lists for your host. Removing a service, port or certificate target closes its open incident on restart without sending a recovery message. Set `auto_restart = false` to disable local restart attempts. The default cooldown is 900 seconds per service.

## Troubleshooting

```sh
sudo systemctl status monitoring.service --no-pager -l
sudo journalctl -b -u monitoring.service --no-pager -l -n 50
```

The systemd unit launches the system Python with isolated imports from the project's virtual environment. For 203/EXEC, inspect the complete executable path in the journal and verify permissions and host security policy. For Telegram errors, check the private chat, credentials, outbound HTTPS and other instances polling the same bot. Do not post tokens or pairing codes in issue reports.
