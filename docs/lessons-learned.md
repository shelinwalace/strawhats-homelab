# Lessons learned

Every real problem from building STRAWHATS, written the same way each time: **what I saw → how I found the cause → the cause → the fix → the lesson**. Each entry ends with a short **interview version** you can say out loud in about 30 seconds.

> Why this page exists: "Tell me about a time something broke and how you fixed it" comes up in almost every DevOps interview. These are true stories with real evidence, not textbook answers.

## Quick index

| # | Problem | Area | Date | Interview pick |
|---|---|---|---|---|
| 1 | No alerts for ~36 hours: Alertmanager had stopped | Monitoring | 27–28 Nov | ⭐ |
| 2 | Wiki "white page" behind the reverse proxy | Proxy | Nov | ⭐ |
| 3 | Servers couldn't resolve names that laptops could | DNS | Nov | ⭐ |
| 4 | OIDC login failed with a vague error | SSO | Nov | |
| 5 | Every save returned 401 after an Authelia restart | SSO | Nov | |
| 6 | Public Grafana hung after the Cloudflare one-time code | Access | 3 Dec | |
| 7 | Grafana lost Prometheus after locking Prometheus down | Monitoring | 28 Nov | |
| 8 | Exporter rejected Proxmox's certificate (Python 3.13) | Monitoring | 29 Nov | ⭐ |
| 9 | ZFS panels said "No data" | Monitoring | 27 Nov | |
| 10 | Off-site backup alert fired every morning | Alerting | Nov | |
| 11 | "Logs stopped arriving" false alarm | Alerting | 3 Dec | |
| 12 | Logs dashboard counted its own queries as errors | Logs | 3 Dec | |
| 13 | Docker ignored the host firewall | Security | 3 Dec | ⭐ |
| 14 | Firewall bridges broke Tailscale traffic | Network | 28 Nov | |
| 15 | DHCP pool overlapped the servers; PBS on a temporary IP | Network | 29 Nov | |
| 16 | Secrets shown on screen (PBS key, OIDC secret) | Security | 29 Nov / 3 Dec | ⭐ |
| 17 | PBS showed no updates: enterprise repo returned 401 | Updates | 3 Dec | |
| 18 | Morning report's free space didn't match the dashboard | Automation | 3 Dec | |
| 19 | GitHub Actions failed on the first pushes | CI | 3 Dec | |
| 20 | NVMe drives at 80 °C | Hardware | Nov | |
| 21 | BMC remote console showed no picture | Hardware | 29 Nov | |
| 22 | Server could stop at boot waiting for F1 | Hardware | 29 Nov | |
| 23 | Quadro P4000 not detected: one BIOS setting (VGA Priority) | Hardware | 29 Nov – 5 Dec | ⭐ |
| 24 | Authelia wouldn't start after a reboot: the package's own boot-time permissions | Single sign-on | 5 Dec | ⭐ |
| 25 | My own diagnostic commands fired the out-of-memory alert | Monitoring | 5 Dec | |

---

## Monitoring and alerting

### 1. No alerts for about 36 hours: Alertmanager had stopped

- **What I saw:** nothing. That was the problem. No pushes arrived, and silence looked like "all healthy".
- **How I found it:** while locking Prometheus and Alertmanager to `127.0.0.1` (KI-07), `docker ps` on VM 100 showed Alertmanager had been **stopped since 27 Nov 02:21**, during the Proxmox 8 → 9 upgrade window.
- **Cause:** the container stopped and nothing watched the thing that sends the alerts.
- **Fix:** restarted it and sent a test alert to the iPhone. Prometheus now scrapes Alertmanager, and a Grafana-managed rule `AlertmanagerDown` notifies through the ntfy bridge **without** using Alertmanager (KI-31). Later a **dead-man's switch** was added: an always-firing `Watchdog` alert pings healthchecks.io every minute; if the pings stop, I get an email. That covers the whole VM, power or internet going down.
- **Lesson:** monitoring has to monitor itself, and "no alerts" must never be taken as "no problems".
- **Interview version:** "After a platform upgrade I found my alerting container had been down for a day and a half, so I'd had no alerts at all. I fixed it, then built two layers so it can't happen silently again: an independent rule that alerts if Alertmanager is down, and an external dead-man's switch that emails me if the heartbeat stops. The lesson was that silence isn't health."

### 7. Grafana lost Prometheus after locking Prometheus down

- **What I saw:** Grafana panels failed straight after Prometheus was bound to `127.0.0.1` (KI-07).
- **Cause:** Grafana runs in its own container. Inside a container, `127.0.0.1` means *that* container, not the VM. The data source was pointing at the VM's address, which was no longer listening for others.
- **Fix:** data source changed to `http://prometheus:9090`, the container name on the shared Docker network. Prometheus's UI is now reached through an SSH tunnel; `:9090` from the PC fails, as intended.
- **Lesson:** when you close a port, list everything that used it first. Containers talk to each other by name on their network, not through the host.
- **Interview version:** "I closed Prometheus to localhost for security, which broke Grafana, because in Docker localhost is per container. I switched Grafana to the Docker service name, so the port stays private and the dashboards work."

### 8. The exporter rejected Proxmox's certificate

- **What I saw:** after switching the PVE exporter to `verify_ssl: true` (KI-12), it could no longer read Proxmox.
- **How I found it:** the exporter's error was a certificate verification failure even though the Proxmox CA was trusted.
- **Cause:** Python 3.13 turned on **strict X.509 checking** by default. Proxmox's self-made CA has no `keyUsage` extension, which strict mode rejects.
- **Fix:** a small `sitecustomize.py` mounted into the exporter that clears **only** the `VERIFY_X509_STRICT` flag for `ssl` and `urllib3`. The CA, expiry and hostname are all still checked. Result: 12 `pve_up` series.
- **Lesson:** don't "fix" TLS by turning verification off. Find the one specific rule that fails and relax only that.
- **Interview version:** "Turning on certificate checking broke my Proxmox exporter. The cause was Python 3.13's new strict mode rejecting Proxmox's CA for a missing extension. Instead of disabling verification, I cleared just that one strict flag, so the chain, expiry and hostname are still verified."

### 9. ZFS panels said "No data"

- **What I saw:** ZFS panels intermittently empty.
- **Cause:** two collectors wrote the same textfile with different metric names, overwriting each other.
- **Fix:** removed the old collector (cron `zfs-prometheus.sh` remains) and added a "metrics missing" alert.
- **Lesson:** one source of truth per metric file, and alert on missing data.
- **Interview version:** "My ZFS graphs kept going blank because two scripts overwrote the same metrics file. I removed the duplicate and added an alert for missing metrics, so silence itself is now an alert."

### 10. The off-site backup alert fired every morning

- **What I saw:** a "B2 copy too old" alert every morning although the sync was running.
- **Cause:** the age is measured from when the backup was **made** (01:30), but the copy only reaches B2 at the **06:30** sync. So just before each sync the newest off-site copy is already ~29 h old (yesterday 01:30 → today 06:30), and a 26 h limit was crossed every morning from about 03:30 until the sync finished.
- **Fix:** threshold raised to **32 h** (29 h normal maximum + 3 h margin): still catches a missed day, no longer fires on normal timing.
- **Lesson:** set thresholds from the real schedule plus margin. An alert that always fires trains you to ignore alerts.
- **Interview version:** "My off-site backup alert fired every morning. The age was measured from when the backup was made, but it only reaches the cloud five hours later, so the normal worst case was 29 hours, not 24. I set the limit to 32 hours: it still catches a missed day, and the false alarms stopped."

### 11. "Logs stopped arriving" false alarm

- **What I saw:** `LogsStoppedArriving` fired on a quiet evening.
- **How I found it:** Alloy active with no errors; Loki healthy (215 MiB of 1 GiB); VM 100 wrote **14** journal lines in 15 minutes and Loki stored exactly **14**. Docker and Traefik streams still flowing.
- **Cause:** a 15-minute window was too short. Quiet machines sometimes write nothing in 15 minutes.
- **Fix:** window raised to **1 h** (`count(sum by (host) (count_over_time({job="journal"}[1h]))) < 7`), matching the dashboard's "Machines sending · 1 h". That wasn't enough: PBS, edge, immich and docs-automation write only ~3 lines an hour, so it still fired on 4 Dec. The real fix was a **heartbeat**: a timer on all 7 machines writes one line every 15 minutes, so silence now means something is genuinely broken. Widening the window again would only have hidden real failures for longer.
- **Lesson:** prove whether data is actually missing (compare source count vs stored count) before changing anything, and when "no data" is normal, create a known signal (a heartbeat) instead of loosening the alert.
- **Interview version:** "A log-pipeline alert fired, so I compared the number of lines the machine wrote with what Loki stored: 14 and 14, nothing lost. The window was just too short for quiet machines, so I widened it to an hour."

---

## Logs

### 12. The Logs dashboard counted its own queries as errors

- **What I saw:** "162 container errors", which looked alarming.
- **How I found it:** opened the raw lines behind the number: most were **Grafana's own log lines** describing queries that contained the word "error", plus info lines like quota 501s and `managedFields`.
- **Cause:** a plain text match on "error" counts any line that mentions the word, including the dashboard asking about errors.
- **Fix:** match real error levels and exclude known harmless lines (`level=info/warn/debug`, `context canceled`, `quotas.grafana.app`, `failed to update managedFields`, Alloy backfill messages such as `entry too far behind`).
- **Lesson:** always read the raw lines behind a scary number before believing it.
- **Interview version:** "My log dashboard showed 162 errors. When I read the actual lines, most were Grafana logging its own queries that contained the word 'error'. I tightened the filter to real error levels, and the count dropped to genuine errors."

---

## Network, proxy and single sign-on

### 2. Wiki "white page" behind the reverse proxy

- **What I saw:** the wiki was a blank page through Traefik but worked on its IP.
- **How I found it:** `curl` straight at the backend with different `Host:` headers: full page for the IP, **0 bytes** for the hostname.
- **Cause:** a Caddy instance in front of Wiki.js only had a site for the IP and returned an empty `200` for other names.
- **Fix:** added the hostname to Caddy; Traefik passes the real `Host`. The first workaround (rewriting Host to the IP) had hidden the problem and later broke OIDC callbacks.
- **Lesson:** test each hop on its own and compare **byte counts**, not just status codes.
- **Interview version:** "A site returned 200 but a blank page through my proxy. I tested each hop with curl and different Host headers and saw zero bytes for the hostname. A second proxy only knew the IP. I fixed its config rather than keeping a workaround that had broken login callbacks."

### 3. Servers couldn't resolve names that laptops could

- **What I saw:** OIDC token exchange failed from some servers; `getent hosts auth.lab…` empty there, fine on laptops.
- **How I found it:** `dig` against each resolver: the Sky hub returned nothing; `1.1.1.1` returned the private IP.
- **Cause:** the router's **DNS rebinding protection** drops public answers that point to private addresses, and it can't be turned off (KI-33).
- **Fix:** pinned the name on the few servers that call Authelia (tracked as debt); the proper fix is local DNS.
- **Lesson:** "works on my laptop" can mean a different resolver path, not a different config.
- **Interview version:** "Login worked from laptops but failed server-to-server. Using dig against each resolver showed my router dropped public DNS answers that point to private IPs, a rebinding protection. I pinned the name as a documented workaround and planned local DNS as the real fix."

### 4. OIDC login failed with a vague error

- **What I saw:** "server responded with an error in the response body".
- **How I found it:** raised Authelia's log level to `debug` for one attempt.
- **Cause:** the app sent its secret with `client_secret_post`; Authelia expected `client_secret_basic`.
- **Fix:** matched the method per client.
- **Lesson:** when the client's error is vague, the identity provider's log names the exact mismatch.
- **Interview version:** "An app's SSO failed with a vague error. Debug logs on the identity provider showed the app sent its secret in the body while the provider expected a header. One setting fixed it."

### 5. Every save returned 401 after an Authelia restart

- **Cause:** Authelia keeps sessions in memory, so a restart signs everyone out; open pages didn't notice.
- **Fix:** hard refresh and log in again; documented as expected.
- **Lesson:** know where your sessions live, and write down the side effects of restarts.

### 6. Public Grafana hung after the Cloudflare one-time code

- **What I saw:** the public Grafana hostname hung after the Access OTP once Grafana logged in through Authelia.
- **Cause (most likely):** Authelia is private (Tailscale only), so after the public login step the browser was sent to a login server it couldn't reach from the internet.
- **Fix:** removed the public route and Access app; Grafana is Tailscale-only. Tested from the phone on mobile data: public name → `000` (KI-32).
- **Lesson:** fewer public doors beats a cleverer lock. If you don't need it public, don't publish it.

### 13. Docker ignored the host firewall

- **What I saw:** Loki's port 3100 had to accept logs from the lab machines only, but it's a port published by Docker.
- **Cause:** Docker writes its own iptables rules for published ports, and those are evaluated **before** normal input rules.
- **Fix:** rules in the **`DOCKER-USER`** chain, the one place Docker lets you filter its traffic: allow `.100` and `.102`–`.106`, drop the rest.
- **Lesson:** with Docker, "the firewall is on" doesn't mean the container port is protected. Test from a machine that should be blocked.
- **Interview version:** "I learned that Docker's published ports bypass ordinary host firewall rules. For Loki I put the allow-list in the DOCKER-USER chain and tested from a machine that should be blocked."

### 14. Firewall bridges broke Tailscale traffic

- **What I saw:** after turning on the Proxmox firewall (KI-05), traffic forwarded through Tailscale to VMs 100/102 failed.
- **Cause:** the per-VM firewall bridges filtered forwarded traffic in a way that broke the subnet-router path.
- **Fix:** removed the firewall bridges from VMs 100/102; the host firewall stays default **DROP** with allow-lists. Every path re-tested. Guest firewalls continue as KI-29.
- **Lesson:** after a firewall change, re-test every access path (LAN, Tailscale, Cloudflare), not just the one you were thinking about. Keep a second way in.

### 15. DHCP pool overlapped the servers

- **What I saw:** the Apple TV held `.105`, so PBS ran on a temporary `.245`.
- **Cause:** the Sky hub's DHCP pool covered the addresses used by static servers.
- **Fix:** checked every server is static; shrank the pool to `.2`–`.99`; Apple TV moved to `.77`; PBS moved to `.105` with a **5-minute auto-undo** in case it lost contact (KI-21).
- **Lesson:** keep static and DHCP ranges apart, and give every remote network change an automatic undo.

### 24. Authelia wouldn't start after a reboot: the package's own boot-time permissions

- **What I saw:** after restarting the server, Grafana "wasn't working": every `*.lab` name returned 500. Authelia's log said the config had no rules and no session or storage keys.
- **How I found it:** the config file was intact (same size as the backup). The secrets folder showed `drw-r-----`, and a test as the `authelia` user could **list** the folder but every **open** failed with `permission denied`. `chmod 750` fixed it, and I first blamed a careless recursive `chmod`. Shell history showed none. Then the **next reboot broke it again**, which proved something was changing it at boot. `grep -r authelia /usr/lib/tmpfiles.d` found it.
- **Cause:** the Authelia package ships a `systemd-tmpfiles` rule, `Z /etc/authelia/* 0640`, that resets everything under `/etc/authelia` to `0640` at every boot, folders included. On a folder, `r` lets you list names but `x` lets you open what's inside. My secrets folder (created 2 Dec) had never been through a reboot until 5 Dec.
- **Fix:** an override with the same name in `/etc/tmpfiles.d/` (folder `0750`, files `0600`), applied with `systemd-tmpfiles --create`, then proved with a container reboot (KI-43).
- **Lesson:** if a fix doesn't survive a reboot, something is undoing it at boot: look at tmpfiles, unit files and packages before blaming people. And always prove a fix with the event that broke it, here a reboot.
- **Interview version:** "After a reboot my SSO service wouldn't start; the error looked like a broken config, but the secrets folder had lost its execute bit, so the service could list its secrets but not open them. I fixed the permission and it broke again at the next reboot. That told me something at boot was resetting it: the package's own systemd-tmpfiles rule applied 0640 recursively, including folders. I overrode it in /etc/tmpfiles.d and proved it with a reboot. The lesson: a fix isn't done until it survives the event that broke it."

### 25. My own diagnostic commands fired the out-of-memory alert

- **What I saw:** three `OutOfMemoryKill` alerts at the same second, on PBS, Monitoring and Immich, while hunting a real OOM kill in the Wiki.js container.
- **How I found it:** Alertmanager showed the exact start time; the journal in those VMs at that time had `qemu-ga … guest-exec called` lines: the guest agent logs every command it runs, including my `grep "out of memory|oom-kill|killed process"`.
- **Cause:** the Loki rule matched those words in **any** journal line. Also, Loki loads **every file in its rules folder**, so two `.bak` copies were still running the old rule alongside the new one.
- **Fix:** match only the kernel's message, `out of memory:.killed process`, and drop `guest-exec` lines; backups moved to `/opt/monitoring/loki/rules-backup/`. (A first attempt used `memory: killed`; the `: ` broke the YAML and stopped all four log rules until corrected: check rules load after every edit.)
- **Lesson:** alert on the precise message the source emits, not on loose keywords; keep backups out of folders a service loads wholesale; after editing rules, confirm every rule shows `ok`.

---

## Security and secrets

### 16. Secrets shown on screen

- **What happened:** the PBS encryption key appeared in chat (rotated 29 Nov). Later a `grep -B1` on a config file printed an OIDC client secret (rotated 3 Dec). Earlier a secret was pasted into a shell prompt instead of a `read -s` prompt.
- **Fix:** treated each as compromised and **rotated** it without displaying the new value; moved secret transfer to `read -rsp` and pipes; files mode 600/400; a secrets register records *where* each secret lives, never the value; "never grep that file with context lines" written down.
- **Lesson:** anything that was displayed is compromised. Make rotation cheap so you actually do it.
- **Interview version:** "I accidentally exposed a secret on screen. I treated it as compromised, rotated it without ever displaying the new value, and changed how I handle secrets: silent prompts, strict file permissions, and a register of where each secret lives rather than what it is."

### 17. PBS showed no updates

- **What I saw:** PBS reported no pending updates.
- **Cause:** the enterprise repository returned **401** without a subscription, so `apt update` failed for that repo and nothing new was seen.
- **Fix:** disabled the enterprise repo, added `pbs-no-subscription`; 159 updates became visible. They were installed on 5 Dec 2026 after a ZFS snapshot, outside the backup window (KI-36 closed); later security updates the same way.
- **Lesson:** "no updates" can be a broken update check. Read `apt update`'s errors, not just its last line.

---

## Backups and automation

### 18. The morning report's free space didn't match the dashboard

- **What I saw:** the report said ~425 GiB free; the dashboard said ~402 GiB.
- **Cause:** the script calculated *total − used*; the dashboard used the datastore's **available** bytes, which leaves out reserved space.
- **Fix:** the script now uses `strawhats_backup_datastore_avail_bytes`: 401.7 GiB, matching. (A first `sed` patch broke a Python f-string, so the fix was re-applied cleanly with a heredoc and checked with `--dry-run`.)
- **Lesson:** two screens showing different numbers for the same thing is a bug. Use the same metric everywhere, and test with a dry run before trusting it.

### 19. GitHub Actions failed on the first pushes

- **What I saw:** red CI runs.
- **Cause:** lint checks caught real hygiene problems: a macOS `.DS_Store` file, trailing spaces, YAML formatting. The leak scan also needed tuning for false positives in `collect.sh` output.
- **Fix:** cleaned the files, added ignores, tuned redaction, pushed again: green (run #5, `b5b242e`).
- **Lesson:** red CI is the pipeline doing its job. Fix the cause, don't switch the check off.

---

## Hardware

### 20. NVMe drives at 80 °C

- **Cause:** a fan that cooled the drives had been removed to fit a GPU.
- **Fix:** copper heat spreaders plus the fan restored; temperatures and wear on a dashboard.
- **Lesson:** after a hardware change, check monitoring, not only "does it boot".

### 21. BMC remote console showed no picture

- **Fix:** full power drain: clean shutdown, power cable out 60 s, let the BMC boot, power on. iKVM now shows the BIOS and console (KI-23).
- **Lesson:** a BMC is a separate computer. When it misbehaves, it needs its own reset.

### 22. Server could stop at boot waiting for F1

- **Fix:** BIOS → *Wait For "F1" If Error* → **Disabled**; Quiet Boot off; tested with a reboot without a keyboard (KI-22).
- **Lesson:** a remote server must be able to boot with nobody in front of it. Test that on purpose.

### 23. Quadro P4000 not detected: one BIOS setting (VGA Priority)

- **What I saw:** the GPU never appeared in `lspci`, in any slot. Its fan spun, and the card worked fine in a PC.
- **How I found it:** a long rule-out over three visits. Two GPUs (P4000, RTX 3070 Ti), three slots, BIOS 3.1 → 3.7, a CMOS clear, different PCIe cables and PSU ports: always nothing. The turning point was putting a **different kind of card** in the same slot: an LSI HBA in SLOT6 came up at Gen3 x8, and the 10GbE NIC already worked in SLOT3 on the same lanes where the GPU had failed. So the slots, lanes and CPU were fine; only *video* cards failed. Reading the PCIe root ports showed the GPU's port never appeared at all: no link was ever trained.
- **Cause:** BIOS **VGA Priority** was *Onboard*. On this board that keeps every add-in GPU from coming up at all.
- **Fix:** first, jumper JPG1 → 2–3 switched the onboard video off completely and the GPU appeared, which confirmed the theory but cost the local and remote console. Then the clean fix: **VGA Priority → Offboard** and **SLOT6 OPROM → EFI**, jumper back at default. The GPU is detected at x16 (KI-18), the BIOS shows on the GPU, and the Linux console stays on the onboard VGA.
- **Trade-off:** the BMC remote console can't show the BIOS any more (KI-42).
- **Lesson:** when one class of device fails everywhere, test a *different* class in the same place. It splits "the slot is broken" from "this kind of card can't work here". And when a crude fix works (the jumper), keep going until you understand *why*: the real cause was a setting, and the crude fix had side effects.
- **Interview version:** "A GPU wasn't detected in my server in any slot, though it worked in a PC. Swapping GPUs, cables and BIOS versions didn't move it, so I changed the question: I put a storage controller in the same slot and it worked at full speed. That proved the slot and CPU were fine and that only video cards failed, which pointed at the onboard video. Disabling it with a jumper proved it; then one BIOS setting, VGA Priority Offboard, fixed it properly without losing the console. The lesson was to isolate with a different kind of card rather than keep swapping the same kind."

---

## Patterns: what keeps coming up

1. **Silence isn't health.** Alert on missing data and on the monitoring itself (1, 9, 11).
2. **Test hop by hop.** Proxy, DNS, firewall: check each layer separately (2, 3, 13, 14).
3. **Read the raw evidence before acting:** the log line, the byte count, the source vs stored count (2, 11, 12).
4. **Tune alerts to reality.** Noisy alerts get ignored (10, 11).
5. **Secure narrowly.** Relax one TLS flag, not all of verification; allow-list a port, don't open it (8, 13).
6. **Anything shown is compromised.** Rotate and fix the habit (16).
7. **Every remote change gets a way back:** an auto-undo or a second path in (14, 15).
8. **Write it down.** Each fix is in the changelog and known issues, which is why this page could be written.
9. **Isolate with a different kind of part.** Swapping like for like hides the real pattern (23).
10. **Some changes only bite at the next restart.** Prove a fix with the event that broke it: restart or reboot, on purpose (24, 1).
11. **Match precisely.** Loose keyword alerts catch your own commands (25).

