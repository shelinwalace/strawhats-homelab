# Security Command (control centre)

**Last verified:** 12 December 2026 evening (runner v10.3: Cloudflare + Tailscale panels, auto-patch **live** with snapshot pruning and backup guard, GitHub theme) · 12 December 2026 morning (v9; security patch round) · **Address:** `https://security.lab.devopscorp.co.uk` (Authelia) · Open items in Known Issues

## Purpose

One page that shows the security state of the whole lab and can **safely act on it**: pending security updates per guest, firewalls, listening ports, Tailscale devices, backups, logins, honeypot hits, config changes, secret ages, app health and a 0–100 score with trends. From the same page you can patch guests, take or roll back snapshots, run scans, silence alerts and more. Every action that changes something needs a **one-time code** from the authenticator app.

## Design: the page has no power

```text
Browser ──► security.lab (Traefik + Authelia 2FA) ──► VM 100 :8090  sec_server.py  (user seccmd, no privileges)
                                                         ▲  shows data, queues job requests
                                                         │  polls every few seconds (token + source IP .100)
Proxmox host (root) ── strawhats-runner.py ──────────────┘  checks the code, runs ONE allow-listed job, reports back
Proxmox host ── strawhats-security-export.sh (timer 5 min) ──► node_exporter textfile ──► Prometheus ──► page/Grafana
```

| Part | Where | Can do |
|---|---|---|
| `sec_server.py` + `security.html` | VM 100 `/opt/security-command/`, `security-command.service`, user `seccmd`, binds `192.168.0.101:8090` | **Nothing on its own.** Shows data, writes job requests to a queue, runs the honeypot listeners |
| `strawhats-runner.py` | Host `/usr/local/sbin/strawhats-runner.py`, `strawhats-runner.service` (root) | The only part that acts, and only from a fixed list of job types |
| `strawhats-security-export.sh` | Host `/usr/local/sbin/`, timer every 5 min | Writes `strawhats_sec_*` metrics (firewall active, pending updates, listening ports, firewall drops, running guests, Tailscale peers). New guests are picked up automatically |

The runner **pulls** jobs from the page; the page never connects to the host. A fully compromised VM 100 can therefore only queue requests that still need a valid one-time code checked on the host.

## Security model

| Control | How |
|---|---|
| One-time code (TOTP, RFC 6238) | Secret only on the host, `/etc/strawhats-runner/totp.secret` (600), in the authenticator as **"STRAWHATS control"**. Checked by the runner, never by the page. Each code works **once** |
| Lockout | 5 wrong codes → **every action locked for 30 minutes** + push |
| Runner ↔ page | Shared token (host `/etc/strawhats-runner/runner.token`, VM 100 `/etc/security-command/runner.token`), compared with `hmac.compare_digest`; the page also accepts the runner **only from `192.168.0.100`** |
| No shell from the browser | Fixed job types. Guest IDs must exist; package names must be pending in that guest and match `^[a-z0-9][a-z0-9.+:~-]*$`; snapshot actions only on `sc-…` snapshots; rollback only to the newest |
| Modules | Each area is `off` / `dry` / `live`, set **only on the host** in `/etc/strawhats-runner/config.json` (then `systemctl restart strawhats-runner`). The page can't change a mode |
| Safety rails | Snapshot before every update (PBS: ZFS snapshots of its zvols because of the passthrough disk). VM 100 and edge (106) can't be shut down from the page, only rebooted. PBS and the host use the guided procedure, not one-click |
| CSRF | Every POST must carry `X-Requested-With: seccmd` |
| Audit | Every request, refusal and result in `/var/lib/security-command/audit.log`; live actions, failures and bad codes push to the phone through Alertmanager → ntfy |
| Network | VM 100's firewall allows `:8090` only from edge (`.106`) and the admin IPs (KI-29) |

## Modules (as set on 12 Dec 2026)

| Module | Mode | What it covers |
|---|---|---|
| `updates` | **live** | Install security / all / selected updates per guest (one code for several guests) |
| `snapshots` | **live** | Create; roll back to or delete the newest `sc-` snapshot. After a successful update, older `sc-upd-*` snapshots of that guest are pruned (keeps the newest **2**, `keep_update_snapshots`; other snapshots are never touched; PBS skipped) |
| `power` | dry | Start / reboot / shut down guests (not 100/106 shutdown) |
| `backups` | dry | Run a backup now |
| `drill` | dry | Restore drill to a spare ID (990/999) and clean up |
| `autopatch` | **live** (since 12 Dec, first run 13 Dec 05:30) | Nightly 05:30: health before → snapshot → security updates → wait 90 s → health after → **roll back if anything got worse** → prune old update snapshots. Order 104, 103, 106, 102, 100 (PBS and host never). **Waits while a vzdump backup is running** (up to 60 min, `wait_for_backup_minutes`), otherwise skips that night with a push. Result: ☰ CONTROL → Auto-patch (not in Jobs) + push |
| `network`, `scans`, `maintenance`, `tripwires`, `integrity` | live | LAN scan (nmap every 15 min, mark known devices), Lynis, Trivy, silence alerts, deploy decoys, accept config changes |

## Features

| Area | What it shows / does |
|---|---|
| Updates centre | Pending packages per guest (security flagged), refreshed every 10 min and right after a job; install with a code. The job refreshes apt lists **first** (v9), then snapshot → install → re-check → result "X of Y upgraded", reboot flag |
| Guests | Running state, firewall active, pending updates, listening ports vs expected (unexpected port → event) |
| Honeypots | Fake services on VM 100 ports 2222, 3389, 5900, 6379, 9200, 27017. Any connection = event + push |
| Tripwires | Decoy file `/root/old-passwords.txt` on the host and all 6 guests, and the decoy account `svc-backup-admin`. Any login attempt with that name (found in Loki every 2 min) = alarm |
| Change detection | SHA-256 baseline of key files (firewall, SSH, sudoers, passwd/shadow, crontab, Traefik and Authelia config, the runner itself). A change shows as an event until you **accept** it with a code |
| Logins | Authelia and SSH logins from Loki |
| SSH keys / secrets age | Authorised key fingerprints (computed on the host); secret files older than 180 days flagged |
| App health | 10 checks every few minutes (Wiki.js, wiki-push, Immich, Traefik gate, Authelia, Grafana, Loki, ntfy, PBS, Proxmox UI) |
| Weekly report | Monday 08:30 push; printable `/report` |
| Cloudflare edge (v10) | Requests per hour, threats, firewall events and countries for `devopscorp.co.uk` over 24 h, every 10 min. Read-only API token (Zone Analytics Read + Firewall Services Read, this zone only, 1 year). ≥ 10 new events in a poll → push |
| Tailscale devices (v10) | Every tailnet device: online / last seen, IP, OS, key expiry, client version, update available. **Read-only** OAuth client (Devices Core Read; OAuth clients don't expire). New device → push. Key expiry is **off** on purpose for the lab machines, so that column shows "never" |
| Device labels (v10.1) | Documented IPs (Sky hub, Luffy, Mac, EdgeRouter, Apple TV, host, guests) are named automatically **and pinned to their MAC** on first sight: if a documented IP later answers from a different MAC it shows as UNKNOWN "MAC changed" |
| Theme | GitHub dark palette and font (since 12 Dec). Colour only for status: green OK, amber attention, red problem. Old look kept on VM 100 as `security.html.bak-mono` |

## Everyday use

1. Open `security.lab`, log in through Authelia.
2. ☰ **CONTROL** → pick a page (Updates, Guests, Backups, Network, Scans, Jobs, Modes, Health…). Panels close only with **✕**.
3. Choose the action, type the 6-digit code from **"STRAWHATS control"**, confirm.
4. Watch it in **Jobs**: each job has a log (`[1]`…`[5]`) and a result per guest.

**After updates that touch libc, openssl, dbus or the kernel, reboot the guest** (power module is dry, so from the host: `qm reboot <id>` / `pct reboot <id>`). Reboot VM 100 last: the page lives there.

## Operations

```bash
# Proxmox host: runner state and last lines
systemctl is-active strawhats-runner; journalctl -u strawhats-runner -n 20 --no-pager
# Change a module mode (host only): edit "modes" in /etc/strawhats-runner/config.json, then
systemctl restart strawhats-runner
# Page on VM 100 (it binds the LAN address, not 127.0.0.1)
curl -s -o /dev/null -w "%{http_code}\n" http://192.168.0.101:8090/api/health   # from the host → 200
```

| Item | Value |
|---|---|
| Runner unit | `strawhats-runner.service` + drop-in `override.conf` with `ProtectHome=no` (jobs write under `/root`) |
| Runner state | `/etc/strawhats-runner/state.json` (600: last used code step, failures, lock, known devices, file baseline) |
| Page state | `/var/lib/security-command/state.json` (events, acks, score history, inventory) + `audit.log` |
| Page config | `/opt/security-command/config.json` (`listen 192.168.0.101`, expected ports, IP map, honeypot ports) |
| Rollback of a runner upgrade | `/root/strawhats-runner.py.bak-v8` → `install -m 700 … /usr/local/sbin/strawhats-runner.py`, restart |

## If the TOTP secret is lost or leaked

On the host, delete `/etc/strawhats-runner/totp.secret`, then run `strawhats-runner.py --setup` to create a new secret (printed **once**, add it to the authenticator, never paste it anywhere), restart the runner. Old codes stop working at once.

## Gotchas

- **Stale package lists (fixed in v9):** the job used to build its list before `apt-get update`, so newer security fixes (libc6, openssl, dbus on 12 Dec) appeared only afterwards and looked "still pending". It now refreshes first.
- `apt-get install --only-upgrade` keeps back packages that need a new dependency (25 on LXC 104); the job uses a plain `install` of the pending names.
- `ProtectHome=yes` made `/root` read-only for the runner; the drop-in sets `ProtectHome=no`.
- Loki's `/ready` returns 503 while healthy here; the health check uses `/loki/api/v1/labels`.
- The page is on **`192.168.0.101`** (VM 100); `192.168.0.100` is the host. A curl to `.100:8090` hangs (host firewall).
- An `import urllib.parse` inside a function shadowed the module and broke both v10 feeds ("cannot access local variable 'urllib'"); fixed in v10.1.
- Auto-patch doesn't write a Jobs row; look in ☰ CONTROL → Auto-patch (or `autopatch_last` in `/etc/strawhats-runner/state.json`).
- Trivy needed root on VM 102, which has no `sudo`: installed from the host with `qm guest exec 102 --timeout 300 -- bash -c '…'`. Test with the command above or the browser.

## Files in this folder

| File | Goes to |
|---|---|
| `strawhats-runner.py` | Host `/usr/local/sbin/strawhats-runner.py` (700) |
| `strawhats-runner.service` | Host `/etc/systemd/system/` (plus drop-in `ProtectHome=no` on older installs) |
| `strawhats-security-export.sh` | Host `/usr/local/sbin/` + a 5-minute timer |
| `sec_server.py`, `security.html` | VM 100 `/opt/security-command/` (owner `seccmd`) |
| `security-command.service` | VM 100 `/etc/systemd/system/` |
| `config.example.json` | VM 100 `/opt/security-command/config.json` (no secrets in it) |

## Install outline

1. **Host:** copy the runner and unit, `strawhats-runner.py --setup` (creates `/etc/strawhats-runner/` with the TOTP secret, token and config; the secret is printed once: add it to an authenticator, never paste it anywhere), `systemctl enable --now strawhats-runner`.
2. **VM 100:** user `seccmd`, copy the page files and config, put the same token in `/etc/security-command/runner.token` (copy it with a pipe, not the clipboard), `systemctl enable --now security-command`. Allow `:8090` only from edge and admin IPs.
3. **Edge:** router `security.lab…` → `http://192.168.0.101:8090` with `[lan-only, authelia, secure-headers]`.
4. Keep every module `dry` until a dry run looks right, then switch one at a time on the host.

Secrets never live in this repo: only their locations are documented.
