# STRAWHATS USB screen (LUFFY // CORE)

An animated HUD for the Turing Smart Screen 3.5" (revision A, USB `VID_1A86&PID_5722`, "USB35INCHIPSV2", shows as **COM3**) on Luffy.
It shows Luffy's own stats (the Corsair pump LCD already shows temperatures):

| Area | What |
|---|---|
| Centre reactor | CPU % (outer arc) and GPU % (inner arc), GPU power, CPU clock. Rings spin faster as CPU load rises |
| Left | RAM and VRAM (segment bars), disk read/write graph, processes and threads |
| Right | Network down/up graph, ping (TCP connect time) to LAB `192.168.0.100:8006`, WEB `1.1.1.1:443`, B2 endpoint, uptime |
| Bottom | Per-thread load bars; ticker with STRAWHATS status read from the Reactor panel (`127.0.0.1:8765/api/lab`) |

## Files

| File | Job |
|---|---|
| `usb_screen.py` | Draws the HUD (Pillow) and pushes only the changed parts to COM3. Also runs the stats collector and the browser preview |
| `usb_server.py` | Stats collector (psutil, `nvidia-smi`, pings, Reactor status) and preview web server on `127.0.0.1:8766` (localhost only) |
| `usb.html` | Browser preview of the same HUD. Click it to change theme; the screen follows within 5 s |
| `config-usb.json` | Settings (below). Edits are picked up live within 5 s |
| `start-usb.ps1` | (Re)starts the sender hidden. `-Demo` for made-up stats |
| `install-usb-task.ps1` | Registers the logon task "STRAWHATS USB" |

## Settings (`config-usb.json`)

| Key | Default | Meaning |
|---|---|---|
| `com_port` | `COM3` | The screen's port |
| `theme` | `stark` | `stark`, `arc`, `toxic`, `crimson`, `violet`, `mono` |
| `rotate_themes_minutes` | `0` | Cycle themes every N minutes (0 = off) |
| `brightness` | `60` | 0–100 |
| `flip` | `false` | `true` if the picture is upside down |
| `motion` | `full` | `calm` stops the spinning parts and only updates numbers |
| `max_fps` | `8` | Upper limit; the USB link usually gives 2–4 fps with full motion |
| `ping_targets` | lab, web, B2 | Name → `[host, port]` |

## Install (Luffy, PowerShell)

```powershell
python -m pip install --user psutil pyserial pillow numpy
cd <repo>\side-panel\usb
powershell -ExecutionPolicy Bypass -File .\start-usb.ps1 -Demo     # look first
powershell -ExecutionPolicy Bypass -File .\start-usb.ps1           # live
powershell -ExecutionPolicy Bypass -File .\install-usb-task.ps1    # start at logon
```

The vendor app for the screen must be closed and removed from startup: only one program can use COM3.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Preview ticker says `ERROR: screen: … could not open port` / `Access is denied` | Another program holds COM3 (the vendor app). Close it, then `start-usb.ps1` |
| Picture upside down | `"flip": true` |
| Ticker says `STRAWHATS: NO DATA` | The Reactor side panel isn't running; start it (`start-panel.ps1`) |
| GPU shows `–` | `nvidia-smi` not found on PATH |
| Too jerky | `"motion": "calm"` |
