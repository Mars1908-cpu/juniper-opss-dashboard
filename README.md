# Juniper Ops Dashboard

A self-hosted web app that logs into one or more Juniper (Junos) switches
over SSH, runs a fixed set of six `show` commands, and displays the results
on a dashboard with history graphs. A background scheduler re-checks every
registered switch once a day at **9:00 AM**, and can send email alerts and a
daily summary — all configured from the browser, no config files to edit.

## What it checks

Exactly six commands per switch, nothing else:

- `show system uptime`
- `show chassis alarms`
- `show ntp status`
- `show ntp associations`
- `show chassis hardware`
- `show bgp summary`

## Features

- **Dashboard per switch** — stat tiles, graphs (NTP stratum, NTP offset,
  BGP established/down, alarm count over time), an active-alarms panel, and
  NTP/BGP/hardware tables
- **Execute Now** button for an on-demand check, independent of the daily
  schedule
- **Email notifications**, set up entirely from the UI (`Email Settings` in
  the top nav): SMTP host/port/security/credentials, a Send Test Email
  button, and two independent toggles —
  - an **alert email** the moment a check finds an active chassis alarm, an
    unsynchronized NTP state, or a down BGP peer
  - a **daily summary email** after the 9:00 AM run, covering every switch
    in one table
- **Load Sample Data** button on the switches page — seeds a demo switch
  with 14 days of simulated history (including a couple of simulated
  "incident days") so the dashboard and graphs are fully populated without
  needing a real device. Demo switches are badged `DEMO`, never make a real
  network connection, and can be removed like any other switch.

## Prerequisites

- Python 3.10+
- `git`
- Network access from this machine to the Junos device(s) on SSH (port 22)
- Linux or macOS (Windows users: use WSL)

## 1. Clone the repo

```bash
git clone https://github.com/Mars1908-cpu/juniper-opss-dashboard.git
cd juniper-opss-dashboard
```

## 2. Create a virtual environment and install dependencies

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

## 3. Run it (quick test / foreground)

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8001
```

Open `http://<this-machine-ip>:8001/switches`. Either:

- fill in a real switch's name/IP/port/username/password and submit — it
  connects immediately and runs the first check, or
- click **Load Sample Data** to see the dashboard populated right away with
  a simulated switch.

App data (SQLite database + the encryption key used for stored passwords)
is written to `~/.juniper_ops_dashboard` by default. Set `JOPS_HOME` before
starting the app to use a different location:

```bash
export JOPS_HOME=/opt/juniper-opss-dashboard/data
```

Press `Ctrl+C` to stop. This foreground mode is fine for trying it out, but
won't survive a reboot or a closed terminal — use the systemd setup below
for a real deployment.

## 4. Run it persistently (Linux, systemd)

```bash
sudo mkdir -p /opt/juniper-opss-dashboard
sudo cp -r app requirements.txt venv /opt/juniper-opss-dashboard/
sudo chown -R $(whoami):$(whoami) /opt/juniper-opss-dashboard
```

Edit `juniper-opss-dashboard.service` and set:
- `User=` to the Linux user that should run the app
- `WorkingDirectory=` / `ExecStart=` / `Environment="JOPS_HOME=..."` to
  match wherever you copied the app (defaults assume
  `/opt/juniper-opss-dashboard`)
- the `--port` if `8001` is already in use on this host

Then install and start it:

```bash
sudo cp juniper-opss-dashboard.service /etc/systemd/system/juniper-opss-dashboard.service
sudo systemctl daemon-reload
sudo systemctl enable --now juniper-opss-dashboard
sudo systemctl status juniper-opss-dashboard
```

Check logs any time with:

```bash
journalctl -u juniper-opss-dashboard -f
```

## 5. Firewall

```bash
sudo ufw allow 8001/tcp
```

## Setting up email notifications

Open **Email Settings** in the top nav and fill in your SMTP provider's
host, port, security mode (STARTTLS/SSL/None), username/password, a from
address, and one or more comma-separated recipient addresses. Click **Send
Test Email** to confirm it works, then tick whichever of "send alert email"
/ "send daily summary email" you want. Settings are stored immediately —
there's nothing to restart.

## Updating to a newer version

```bash
cd juniper-opss-dashboard
git pull
source venv/bin/activate
pip install -r requirements.txt
sudo systemctl restart juniper-opss-dashboard   # if running under systemd
```

## Security notes

- The web UI itself has **no login** — anything that can reach the HTTP
  port can add/remove switches, change email settings, and read collected
  data. Only run this on a trusted LAN/VPN, or put it behind a reverse proxy
  with authentication and TLS if it needs to be reachable more broadly.
- Switch passwords and the SMTP password are encrypted at rest (Fernet/AES)
  using a key generated on first run and stored in `$JOPS_HOME/secret.key`
  with `0600` permissions. Protect `$JOPS_HOME` like any other credential
  store, and back it up (losing `secret.key` makes stored passwords
  unrecoverable; losing the whole directory loses history too).
- Nothing in this repo sends switch or SMTP credentials anywhere except the
  switch itself and the SMTP server you configured.

## Setup and run

### 1. Clone and install
```bash
git clone https://github.com/Mars1908-cpu/juniper-opss-dashboard.git
cd juniper-opss-dashboard
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### 2. Quick test (foreground)
```bash
export JOPS_HOME=$(pwd)/data
mkdir -p "$JOPS_HOME"
uvicorn app.main:app --host 0.0.0.0 --port 8001
```
Open `http://<server-ip>:8001/` in a browser. Press `Ctrl+C` to stop.

### 3. Run as a service (Linux, systemd)
```bash
sudo mkdir -p /opt/juniper-opss-dashboard/data
sudo cp -r app requirements.txt venv /opt/juniper-opss-dashboard/
sudo cp juniper-opss-dashboard.service /etc/systemd/system/
```
Edit `/etc/systemd/system/juniper-opss-dashboard.service` and make sure:
- `User=` is a Linux user that exists on the server (check with `id <user>`)
- `WorkingDirectory`, `ExecStart` and `JOPS_HOME` point to `/opt/juniper-opss-dashboard`

If you use a dedicated user, give it ownership of the folder:
```bash
sudo chown -R <user>:<user> /opt/juniper-opss-dashboard
```
Then start it:
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now juniper-opss-dashboard
sudo systemctl status juniper-opss-dashboard
```
View logs with `journalctl -u juniper-opss-dashboard -f`.

### 4. Firewall
Allow the port if a firewall is active:
```bash
sudo ufw allow 8001/tcp
```

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `status=217/USER` in `systemctl status` | The `User=` in the service file does not exist on this machine. Set it to a real user. |
| `502 Bad Gateway` through a proxy | The proxy points at the wrong port. The app listens on 8001. |
| `cp: cannot stat '...service'` | Check the exact file name with `ls *.service`. |
| `Author identity unknown` on `git commit` | Run `git config --global user.name` and `user.email`. |
| `403` on `git push` | Log in with `gh auth login`, then `gh auth setup-git`. |

## Updating
```bash
git pull
source venv/bin/activate
pip install -r requirements.txt
sudo systemctl restart juniper-opss-dashboard
```
