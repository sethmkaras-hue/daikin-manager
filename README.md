# Daikin Remote Freeze Protection

Daikin Monitor is a Raspberry Pi application for maintaining a vacant house within a configurable temperature band. It records thermostat and equipment readings and shows faults and history in an authenticated dashboard.

**A power, internet, thermostat or Daikin cloud outage can prevent heating commands. One thermostat sensor cannot establish that every room or pipe remains above freezing. Use independent freeze protection and an independent low-temperature monitor before relying on unattended operation.**

## Services and control

| Service | Responsibility |
| --- | --- |
| `daikin-controller` | Read the thermostat, apply control policy, verify commands, persist samples and report progress to systemd. |
| `daikin-web` | Serve the dashboard and local Chart.js assets, authenticate users, and validate and persist settings. |
| `daikin-health` | Monitor communication and controller freshness, deliver and retry email, ping an external monitor and maintain the database. |

The controller begins in monitoring-only mode on installation. When armed it requests heat at or below 49°F and off at or above 53°F. The thresholds are inclusive. Between thresholds it keeps the current heat or off mode. An unexpected mode inside the band is reconciled to heat after the minimum interval. Separate heat-on and heat-off intervals default to five minutes and restart conservatively when the controller first observes a mode. A critically low reading can override the application’s minimum off interval. The thermostat retains responsibility for its own equipment protection.

The controller compares unrounded Fahrenheit readings and sends the source script’s 16.1°C and 22.2°C setpoints. Heat mode means that heating is enabled. Equipment activity is reported separately and is unknown when the API provides no recognized status. Dashboard runtimes are estimates based on sampled intervals.

Disarming requires confirmation and preserves the current thermostat mode. Configuration writes and thermostat commands use the same cross-process lock. A conflicting settings request receives HTTP 409 and can be retried once the in-progress command completes. An ambiguous command response triggers readback without immediately resending the write. A later control cycle can reconsider the command with fresh state.

An invalid indoor reading or repeated unverified commands can activate fail-safe when armed. Fail-safe requests heat and suppresses automatic off commands until consecutive healthy cycles have passed. During database write failures the controller attempts fail-safe heat if it can still read and validate authorization under the control lock. Database outages that prevent validating authorization stop command issuance. The controller logs these outages and reevaluates fail-safe after regaining database access. Recoverable errors retry with backoff. Unexpected crashes exit for systemd to restart. The 120-second watchdog is updated from control-loop progress, including around bounded HTTP attempts and scheduled waits.

Fault levels are Information for lifecycle and configuration events, Warning for degraded operation, Critical for serious monitoring or control issues, and Emergency for immediate low-temperature risk. By default, low alarms begin at 47°F, 45°F and 40°F and the high alarm begins at 58°F. Temperature alarms remain active when disarmed.

## Raspberry Pi installation

Use a current Raspberry Pi OS with systemd, Python 3.11 or newer, working time synchronization and a persistent filesystem. From the project checkout:

```sh
sudo apt-get update
sudo apt-get install -y python3 python3-venv rsync
sudo ./scripts/install.sh
sudoedit /etc/daikin/monitor.env
```

Log in at the dashboard URL with `jkaras` / `jkaras` for household access or `admin` / `admin` for the Administration link. Both accounts use the same form. Remember Me stays checked by default and keeps the login for up to 30 days. Clear it for a browser-session cookie with an eight-hour server-side limit.

These fixed credentials are publicly known. Keep the dashboard accessible only to trusted devices on your LAN or tailnet. Keep the service environment file owned by root with mode 0600 and keep HTTPS enabled.

Set these values for initial commissioning:

| Variable | Value or purpose |
| --- | --- |
| `DAIKIN_MODE` | `simulation` for commissioning. |
| `WEB_HOST` | `127.0.0.1` for a local HTTPS reverse proxy. |
| `WEB_PORT` | `8080`. |
| `WEB_SECURE_COOKIE` | Leave blank to follow the request scheme, or set `true` to require HTTPS logins. HTTPS always uses Secure cookies. |
| `SMTP_ENABLED`, `EXTERNAL_HEARTBEAT_ENABLED` | Start with `false`. |
| `LOG_LEVEL` | `INFO` by default. |

Tailscale Serve provides HTTPS within the tailnet:

```sh
sudo tailscale serve --bg http://127.0.0.1:8080
tailscale serve status
```

Open the HTTPS address reported by Tailscale. Control access using tailnet policy. For LAN-only HTTPS, use a reverse proxy listening on a specific LAN address and restrict inbound access to your trusted subnet with the host firewall. Keep Uvicorn on loopback and avoid router port forwarding and Tailscale Funnel. Set `DASHBOARD_URL` to the trusted HTTPS address for notification links. A TLS-terminating reverse proxy must preserve the public Host and send `X-Forwarded-Proto: https`. Uvicorn trusts the loopback proxy by default. If the proxy runs on a separate trusted address, set `FORWARDED_ALLOW_IPS` to that proxy's address in `monitor.env`. For a deliberately HTTP-only trusted LAN deployment, leave `WEB_SECURE_COOKIE` blank or set it to `false`. Prefer HTTPS because HTTP transmits credentials and cookies without encryption.

Start and verify the services:

```sh
sudo systemctl start daikin-{controller,health,web}.service
sudo systemctl status daikin-{controller,health,web}.service
sudo journalctl -f -u daikin-controller -u daikin-health -u daikin-web
```

Sign in, check the Simulation banner and a fresh sample, open the history chart, then test settings. To stop services, run `sudo systemctl stop daikin-{controller,health,web}.service`. The thermostat retains its last configuration if the controller stops. `sudo ./scripts/diagnostics.sh` prints service and journal status.

### Live credentials

After simulation commissioning, stop all units and set `DAIKIN_MODE=live` and `DAIKIN_LIVE_AUTHORIZED=yes`. Fill in `DAIKIN_EMAIL`, `DAIKIN_INTEGRATOR_TOKEN`, and `DAIKIN_API_KEY`. Set `DAIKIN_DEVICE_ID` for accounts with multiple devices. A single discovered ID can be persisted. Start the units, verify the selected thermostat and reading, then explicitly enable automatic control in the dashboard. Separate simulation and live database directories keep simulation settings from arming live control.

### Gmail and external monitoring

Enable Google 2-Step Verification and generate an app password if account policy permits it. Set `SMTP_ENABLED=true`, `SMTP_USERNAME` to the Gmail address, `SMTP_PASSWORD` to the app password, and `EMAIL_TO` to a comma-separated recipient list. `EMAIL_FROM` defaults to the Gmail address. The health service uses Gmail port 587 with verified STARTTLS. Restart the units after editing the environment file and queue a test email in Administration → Notifications. Verify delivery and the corresponding event. The queue is persistent and retries delivery with backoff. SMTP cannot guarantee exactly-once delivery after a crash or partial recipient failure.

For Healthchecks.io, create a check with a grace period covering retry and notification delays. Put its private HTTPS ping URL in `EXTERNAL_HEARTBEAT_URL` and set `EXTERNAL_HEARTBEAT_ENABLED=true`. The health service uses the configured interval and appends `/fail` for degraded operation. Configure the external provider to notify on failure and missed check-ins. Local email and local journald cannot report a total outage while the Pi is offline.

### Hardware watchdog

Where supported, verify `/dev/watchdog0` and consult the Raspberry Pi OS documentation for enabling the watchdog device. Set `RuntimeWatchdogSec=30s` in an appropriate `/etc/systemd/system.conf.d/` drop-in after confirming hardware support. Apply by rebooting during a maintenance window and verify PID 1 reports the watchdog in the journal. The hardware watchdog and the controller’s systemd service watchdog serve separate purposes.

## Simulation and development

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

In each terminal set `DAIKIN_MODE=simulation`, `DAIKIN_DATA_DIR=/tmp/daikin-dev`, and `WEB_SECURE_COOKIE=false` for loopback HTTP only. Run one service per terminal:

```sh
.venv/bin/python -m daikin.controller
.venv/bin/python -m daikin.health
.venv/bin/python -m daikin.web
```

The simulator cools while idle and warms while actively heating. For deterministic scenarios write a JSON object to `$DAIKIN_DATA_DIR/simulation/simulation.json` using atomic replacement. On the Pi the path defaults to `/var/lib/daikin/simulation/simulation.json`. Supported keys are `indoor` (°F or null), `heating_rate`, `cooling_rate` (°F/minute), `mode` (numeric override), `command_delay` (seconds), and `failure` (`authentication`, `communication`, `response`, `thermostat`, or `command`). Remove the overrides to recover. Leave SMTP and the external heartbeat disabled for isolated simulation.

## Storage, backup, upgrades and recovery

SQLite uses WAL, busy timeouts and transactions. Data lives in `/var/lib/daikin/{simulation,live}/monitor.sqlite`. History defaults to 365 days. The health process creates daily online SQLite backups and keeps seven daily copies. Copy those backups to separate storage. The local backups share the Pi’s storage failure domain.

For a manual backup substitute the selected mode directory and a new destination name:

```sh
cd /opt/daikin/current
sudo systemd-run --quiet --wait --collect --pipe -p User=daikin \
  -p EnvironmentFile=/etc/daikin/monitor.env -p WorkingDirectory=/opt/daikin/current \
  /opt/daikin/current/.venv/bin/python -m daikin.maintenance backup /var/lib/daikin/manual.sqlite
```

To restore, stop all three services. Copy a known-good backup to `/var/lib/daikin/restore.sqlite` with owner `daikin:daikin` and mode 0600. Run the command above with `restore /var/lib/daikin/restore.sqlite` in place of the backup arguments. Restore validates integrity, saves a pre-restore copy and disarms automatic control. Start all units, verify the state and re-arm explicitly if needed. For a damaged disk, rebuild on fresh media, restore the protected environment file from secure storage, then restore the database from an off-device backup.

### Upgrade or repair the login page

From a checkout containing the updated source, take an online backup and install the release:

```sh
sudo systemd-run --quiet --wait --collect --pipe -p User=daikin \
  -p EnvironmentFile=/etc/daikin/monitor.env -p WorkingDirectory=/opt/daikin/current \
  /opt/daikin/current/.venv/bin/python -m daikin.maintenance backup "/var/lib/daikin/pre-ui-upgrade-$(date +%Y%m%d-%H%M%S).sqlite"
sudo ./scripts/install.sh
sudo systemctl is-active daikin-controller daikin-health daikin-web
sudo readlink -f /opt/daikin/current
sudo systemctl show daikin-web.service -p WorkingDirectory -p ExecStart
```

The upgrade automatically enables both built-in accounts and creates a private session signing key in the active data directory (`/var/lib/daikin/{simulation,live}/web-session.key` by default). Keep that file private. Subsequent installations reuse it. Existing sessions require a new login. The installer checks the HTML and assets before activating the release and verifies that the running service actually returns the new login page after restarting. The installer leaves the environment file intact for rollback. The new version ignores the legacy `WEB_PASSWORD_HASH`, `WEB_ADMIN_PASSWORD_HASH`, and `WEB_SECRET_KEY` values, so no authentication edits are needed. Device credentials, SMTP settings, and the external heartbeat URL still come from the environment file.

The installer preserves the existing database and retains the previous release link. Retry defaults and email delivery match the previous release. New preferences are stored separately from the existing settings so the previous release can still read its configuration.

To roll back, stop the units, verify compatibility of the database with the previous release, restore the pre-upgrade backup if needed, then move the `current` link back to the previous release and reinstall its unit files:

```sh
sudo systemctl stop daikin-{controller,health,web}.service
sudo ln -sfn "$(readlink -f /opt/daikin/previous)" /opt/daikin/current
sudo install -m 0644 /opt/daikin/current/systemd/*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl start daikin-{controller,health,web}.service
```

## Skyport assumptions and troubleshooting

The uploaded source used `POST /v1/token` with `email`, `integratorToken` and `x-api-key`. It read an `accessToken` and supplied it as a Bearer token alongside the API key. Device discovery used groups containing `devices[].id`. Details came from `GET /v1/devices/{id}`, and `PUT /v1/devices/{id}/msp` supplied `mode`, `heatSetpoint` and `coolSetpoint`. The source defined modes 0 through 4 and equipment codes 1 through 5. It did not demonstrate the equipment JSON field’s exact shape, a thermostat measurement timestamp, or a documented maximum cloud propagation delay. The application treats unrecognized equipment values as unknown and uses successful retrieval time for freshness. It cannot independently detect a cached reading returned as fresh by the API.

If the login page still shows only a password field, run the upgrade from the corrected checkout. Pulling source alone does not update the systemd release under `/opt/daikin/current`. Check that the dashboard URL or reverse proxy points to this Pi and the configured `WEB_PORT`. Both form fields are rendered by the web service, and login works with JavaScript disabled.

If readings fail, check journal entries for authentication, rate-limit, communication or unexpected response faults. Check system time, DNS and connectivity. If mode verification fails, inspect the physical thermostat before retrying. For mail failures check Google app-password policy and outbound TCP 587. If the dashboard is blank or unreachable, check web service status, Tailscale Serve and the cookie/proxy configuration. If the database is unavailable, check disk space and recover a backup before arming.

## Commissioning checklist

- [ ] Verify independent freeze protection and the separate low-temperature sensor.
- [ ] Exercise simulation below 49°F and above 53°F and check verified commands and history.
- [ ] Simulate invalid readings and outages. Confirm stale banners, fault recovery and fail-safe.
- [ ] Disable automatic control and confirm the thermostat mode remains unchanged.
- [ ] Confirm that stopping the web and health services leaves the controller running.
- [ ] Confirm systemd restarts a killed controller. In simulation on the Pi, stop controller progress and verify watchdog recovery.
- [ ] Reboot the Pi and confirm service startup, date/time, and settings persistence.
- [ ] Verify HTTPS access restrictions, Gmail delivery, and external missed-heartbeat alerting.
- [ ] Verify an off-device backup and rehearse restoration.
- [ ] Supervise the first live run. Confirm the target thermostat, modes, independent equipment activity and actual temperatures in vulnerable areas.
