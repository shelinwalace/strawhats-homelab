# STRAWHATS Home Lab

A self-built, production-style private infrastructure: virtualisation, single sign-on with 2FA, encrypted off-site backups, and full monitoring and alerting. It's run and documented like a small company's platform.

![CI](https://github.com/shelinwalace/strawhats-homelab/actions/workflows/ci.yml/badge.svg)

> This repository holds **sanitised copies** of the real configuration (secrets, hashes and emails removed) plus the design notes behind it. The live operational wiki stays private.

---

## Architecture

![STRAWHATS homelab architecture](docs/architecture.svg)

More diagrams (request flow, backup flow, alert flow): [docs/architecture.md](docs/architecture.md)

## What runs here

| Guest | Role | Highlights |
|---|---|---|
| **Proxmox VE 9** host | Hypervisor, ZFS storage | Firmware (BIOS/BMC) managed via IPMI; host firewall; key-only SSH |
| **LXC 106 `edge`** | Traefik v3 + Authelia | Wildcard Let's Encrypt cert (Cloudflare DNS-01); every app behind 2FA; OIDC single sign-on |
| **VM 100 `monitoring`** | Prometheus, Loki, Grafana, Alertmanager, ntfy | 35+ alert rules (metrics + logs); 5 custom dashboards; push alerts to phone; dead-man's switch |
| **VM 102 `immich`** | Self-hosted photos | SSO via Authelia; nightly folder → album sync |
| **LXC 103 `wikijs`** | Documentation | Runbooks, known-issues register, changelog; mirrored hourly to GitHub |
| **LXC 104 `docs-automation`** | Inventory + docs publishing | Generates an infrastructure inventory from the Proxmox API; small web tool to publish docs |
| **VM 105 `pbs`** | Proxmox Backup Server | Nightly backups, verification, retention 7d/4w/6m; encrypted sync to Backblaze B2 |
| **VM 107 `ai`** | Local AI (on demand) | NVIDIA Quadro P4000 passed through (VFIO); Ollama + Open WebUI; behind Authelia with OIDC single sign-on; host firewall allows only the reverse proxy. Details: [ai/](ai/) |
| **VM 108 `kali`** | Security testing (on demand) | Kali Linux for testing the lab's own defences: scans must trip the honeypots, the decoy and Security Command. Image checked against Kali's signing key; off between tests, not backed up |
| **LXC 109 `music`** | Music streaming | Navidrome with an Apple Music-style iPhone app and offline downloads. Music mounted read-only from the share; own login (apps can't do SSO), reachable only from the LAN and Tailscale |
| **LXC 120 `backup-server-old`** | Decoy | Looks like a forgotten backup server; any touch is an alarm. Can't connect out |

## Security model

- **Nothing listens on the internet.** No port forwarding, no DMZ. Remote access is **Tailscale** only; the single public endpoint (push notifications) goes out through a **Cloudflare Tunnel** and needs a token.
- **One front door:** every web UI sits behind **Traefik** (valid TLS, LAN/VPN allow-list, security headers) and **Authelia** (password + passkey/Face ID, TOTP as fallback). One deliberate exception: the music server, because music apps log in to its API directly; it keeps the LAN/VPN allow-list, its own rate-limited login and a container firewall.
- **Single sign-on (OpenID Connect)** into Grafana, Proxmox VE, Proxmox Backup Server, Wiki.js and Immich. Every app keeps a local **break-glass** login, reachable only from inside.
- **Secrets never in Git or the wiki:** files with `600` permissions, `*_FILE` environment variables, hashed OIDC client secrets. CI runs **gitleaks** on every push.
- **[Security Command](https://github.com/shelinwalace/security-command)** (own repository): one console for the security state of every machine. It can patch, snapshot, block and quarantine, but only with a passkey or one-time code checked on the host. It also runs threat levels, honeypots, canary tokens, the decoy above and a TV wall. Version 13 adds an iPhone Home Screen app, hardware and fan control over in-band IPMI, safe host restart/shutdown, and "Welcome back" / "Going away" checklists for switching the server off and on.
- **Out-of-band recovery:** a separate EdgeRouter with its own Tailscale reaches the server's BMC (power, console) even if the host is down. Every host restart is a **cold power cycle through the BMC** (a systemd shutdown hook), because this board can freeze in POST after a warm restart.

Details: [docs/security.md](docs/security.md)

## Backups

```text
Guests + host config ──nightly──► Proxmox Backup Server (SSD) ──verify──► encrypted sync ──► Backblaze B2 (EU)
                                     retention 7 daily / 4 weekly / 6 monthly        restore tested
```

Backup age, verification state and off-site freshness are exported to Prometheus and alerted on. New backups are verified as soon as they land (`verify-new`), and the off-site sync only copies verified, encrypted snapshots.

## Monitoring

- **Prometheus** scrapes node, Proxmox, Traefik and Authelia metrics, plus **custom textfile exporters** for ZFS pool health, NVMe SMART (wear, spare, temperatures) and backup status.
- **Central logs:** **Grafana Alloy** on all 7 machines ships the systemd journal, Docker container logs and the Traefik access log to **Loki** (30 days). Log-based alerts: failed services, OOM kills, SSH brute force, a machine that stops sending logs.
- **Alertmanager → ntfy** pushes to the phone. An always-firing **Watchdog** alert pings **healthchecks.io** every minute: if the whole server, its internet or power dies, the pings stop and an email arrives (dead-man's switch).
- **Morning backup report:** at 08:30 a Python job (systemd timer, `DynamicUser`, ntfy login passed via `LoadCredential`) reads the backup metrics from Prometheus and sends one push: quiet if PBS, verify, datastore and the encrypted B2 copy are all fine, high priority naming the problem if not.
- **Grafana dashboards** (JSON in [`monitoring/grafana/dashboards`](monitoring/grafana/dashboards)): Command Deck, Fleet Control Center (incl. Traefik/Authelia), Backup Command, ZFS & NVMe Health, Logs.

### Screenshots

**Command Deck**: host health at a glance
![Command Deck](docs/screenshots/command-deck.png)

| Fleet Control Center | Backup Command |
|---|---|
| ![Fleet Control Center](docs/screenshots/fleet-control.png) | ![Backup Command](docs/screenshots/backup-command.png) |
| **ZFS & NVMe Health** | **Logs (Loki)** |
| ![ZFS & NVMe Health](docs/screenshots/zfs-nvme.png) | ![Logs](docs/screenshots/logs.png) |

## Repository layout

```text
.
├── docs/                  architecture, security model, decisions (ADRs), lessons learned
├── monitoring/
│   ├── grafana/dashboards/    dashboard JSON (importable)
│   ├── prometheus/            prometheus.yml + alert rules
│   ├── loki/                  Loki config + log alert rules
│   ├── alertmanager/          routing (ntfy + healthchecks.io)
│   └── docker-compose.yml     monitoring stack
├── alloy/                 log shipper config per machine (journal, Docker, Traefik access log)
├── traefik/               static + dynamic configuration
├── authelia/              configuration (secrets redacted)
├── systemd/               units and drop-ins (failure notifications, wait-for-PBS, …)
├── ai/                    local AI VM: GPU passthrough, Ollama, Open WebUI with SSO
├── music/                 Navidrome music server (config, access design)
├── security/              guest firewall scripts; Security Command moved to its own repository
├── scripts/
│   ├── exporters/         Prometheus textfile exporters (ZFS, NVMe, backups, IPMI)
│   └── collect.sh         pulls the live configs from the lab and redacts secrets
└── .github/workflows/     CI: yamllint, promtool, shellcheck, JSON check, gitleaks
```

## Lessons learned

Real problems and how they were found and fixed: [docs/lessons-learned.md](docs/lessons-learned.md). Examples: a reverse-proxy "white page" caused by a host-header mismatch two layers down, an ISP router silently dropping DNS answers (rebinding protection), and an OIDC client failing on its token-auth method.

## Roadmap

- [x] Traefik + wildcard TLS, Authelia 2FA, OIDC single sign-on
- [x] Encrypted off-site backups with monitoring
- [x] Authelia/Traefik metrics, dashboards and alerts
- [x] Firewalls inside each guest (only the SSO path reaches apps)
- [x] Security console with passkey unlock, deception and automated response ([Security Command](https://github.com/shelinwalace/security-command))
- [x] Central logs (Loki + Alloy) and a dead-man's switch (healthchecks.io)
- [x] Private local AI on a passed-through GPU (Ollama + Open WebUI, single sign-on)
- [x] AI answers grounded in the lab's own docs (RAG with Open WebUI Knowledge)
- [x] Self-hosted music with an offline iPhone app (Navidrome)
- [ ] Security testing of the lab from a Kali VM (VM built; first tests next)
- [ ] Configuration managed with Ansible from this repo
- [ ] Local DNS (AdGuard Home on a Raspberry Pi)
- [ ] k3s cluster with GitOps (Argo CD)

## Author

**Shelin Walace Varghese**: Cloud & System Engineer moving into DevOps · [LinkedIn](https://www.linkedin.com/in/shelinw)
