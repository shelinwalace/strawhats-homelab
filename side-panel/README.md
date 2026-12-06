# STRAWHATS Reactor side panel

A 1920×480 live panel of the STRAWHATS homelab for a small screen inside my desktop's case (replaces an AIDA64 sensor panel). Python standard library + one HTML/SVG page, no frameworks.

![Reactor panel](screenshots/panel-live.jpg)

| Alert state | Boot sequence |
|---|---|
| ![Alert](screenshots/panel-alert.jpg) | ![Boot](screenshots/panel-boot.jpg) |

*Screenshots use the built-in demo data.*

```
Prometheus + Loki on VM 100  ──ssh -L (host "grafana")──►  panel_server.py on Luffy (127.0.0.1:8765)  ──►  panel.html in Edge, full-screen
```

| File | What it is |
|---|---|
| `panel_server.py` | Python, standard library only. Keeps the SSH tunnel open, polls Prometheus/Loki in the background, serves the page and `/api/lab` on 127.0.0.1 only |
| `queries.json` | Every PromQL query the panel uses (tested against the lab on 6 Dec 2026: all OK) |
| `config.json` | Port, tunnel, refresh times, nightly backup time, subtitle |
| `panel.html` | The Reactor. Redraws every 5 s; clock and backup countdown every second |
| `start-panel.ps1` | Starts everything and opens the panel on the 1920×480 screen (found automatically) |
| `panel-test.sh` | Runs every query against the real Prometheus (on the Proxmox host, via `qm guest exec` into the monitoring VM) and prints OK / EMPTY / ERR |

## Run

```powershell
powershell -ExecutionPolicy Bypass -File .\start-panel.ps1 -Demo   # made-up data
powershell -ExecutionPolicy Bypass -File .\start-panel.ps1         # live
```

## Start with Windows

A scheduled task runs `start-panel.ps1` hidden, 30 s after logon:

```powershell
$script = "$HOME\Desktop\devops\strawhats-reactor\start-panel.ps1"
$action  = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$script`"" -WorkingDirectory (Split-Path $script)
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$trigger.Delay = "PT30S"
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit 0
Register-ScheduledTask -TaskName "STRAWHATS Panel" -Action $action -Trigger $trigger -Settings $settings -Force
```

## What turns it red

The core switches from **OK** to **ALERT** when any of these is true: an alert is firing (other than Watchdog), a guest is down, the ZFS pool is unhealthy, a Prometheus target is down, or the nightly backup failed. Grey lights mean "no data" (never a fake green): Tunnel and Tailscale have no check yet.

## What moves, and why

| Effect | Driven by |
|---|---|
| Boot-up sequence | Plays once when the panel opens (`"boot_sequence": false` in config.json turns it off) |
| Reactor speed | Host CPU: 1× when idle, up to ~5× at 100% |
| Core colour (blue → gold → red) | The higher of CPU load and CPU temperature |
| Data-stream packets | Each guest's real network traffic |
| Radar blips + mission log | Changes between refreshes: backup finished, PBS job ran, alert fired or resolved, guest restarted, Authelia login OK/failed. On start, the log is filled from real timestamps in the metrics |
| Streak · alert-free days | `backup_60d` and `alerts_30d` history (limited by how long Prometheus keeps data, hence "≥") |
| Achievements | Snapshots stored, backup streak, alert-free days, uptime. Shown once each, remembered in the panel's browser; the first run records the ones already earned without showing them |
| Hologram tilt | Always; `"tilt": false` in config.json turns it off |

## Security

Nothing is opened on the lab: the panel reaches Prometheus and Loki only through SSH with the existing `grafana` key, and the panel server listens on 127.0.0.1 only. No passwords or tokens are involved.
