# STRAWHATS Home Lab

A self-built, production-style private infrastructure: virtualisation, single sign-on with 2FA, encrypted off-site backups, and full monitoring and alerting. It's run and documented like a small company's platform.

![CI](https://github.com/shelinwalace/strawhats-homelab/actions/workflows/ci.yml/badge.svg)

> This repository holds **sanitised copies** of the real configuration (secrets, hashes and emails removed) plus the design notes behind it. The live operational wiki stays private.

---

## Architecture

```mermaid
flowchart LR
    subgraph Internet
        U["Me: laptop / phone"]
        CF["Cloudflare Tunnel<br/>1 public endpoint (ntfy)"]
        B2[("Backblaze B2<br/>encrypted off-site")]
        GH["GitHub<br/>docs mirror"]
        TSC["Tailscale<br/>control plane"]
    end

    subgraph Home["Home network (no inbound ports, no port forwarding)"]
        HUB["ISP router"]
        ER["EdgeRouter X<br/>out-of-band IPMI path"]

        subgraph PVE["Proxmox VE host: AMD EPYC 32-core, 64 GB RAM, ZFS on NVMe"]
            EDGE["LXC 106 edge<br/>Traefik + Authelia<br/>TLS, 2FA, SSO"]
            MON["VM 100 monitoring<br/>Prometheus, Loki, Grafana,<br/>Alertmanager, ntfy"]
            IMM["VM 102 Immich<br/>photos"]
            WIKI["LXC 103 Wiki.js<br/>documentation"]
            DOCS["LXC 104 docs automation<br/>inventory + publishing"]
            PBS["VM 105 Proxmox<br/>Backup Server"]
        end
        BMC["Server BMC / IPMI"]
    end

    U -- "WireGuard (Tailscale)" --> EDGE
    U -. "Tailscale" .-> ER
    ER --> BMC
    TSC -. coordinates .- U
    EDGE -- "forward auth + OIDC" --> MON
    EDGE --> IMM
    EDGE --> WIKI
    EDGE --> DOCS
    EDGE --> PBS
    CF -- "outbound tunnel" --> MON
    PBS -- "nightly encrypted sync" --> B2
    WIKI -- "hourly git push" --> GH
    MON -- "push alerts" --> CF
    MON -- "watchdog ping every minute" --> HC["healthchecks.io<br/>dead-man's switch"]
    EDGE -. "logs (Alloy)" .-> MON
```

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

## Security model

- **Nothing listens on the internet.** No port forwarding, no DMZ. Remote access is **Tailscale** only; the single public endpoint (push notifications) goes out through a **Cloudflare Tunnel** and needs a token.
- **One front door:** every web UI sits behind **Traefik** (valid TLS, LAN/VPN allow-list, security headers) and **Authelia** (password + TOTP).
- **Single sign-on (OpenID Connect)** into Grafana, Proxmox VE, Proxmox Backup Server, Wiki.js and Immich. Every app keeps a local **break-glass** login, reachable only from inside.
- **Secrets never in Git or the wiki:** files with `600` permissions, `*_FILE` environment variables, hashed OIDC client secrets. CI runs **gitleaks** on every push.
- **Out-of-band recovery:** a separate EdgeRouter with its own Tailscale reaches the server's BMC (power, console) even if the host is down.

Details: [docs/security.md](docs/security.md)

## Backups

```text
Guests + host config ──nightly──► Proxmox Backup Server (SSD) ──verify──► encrypted sync ──► Backblaze B2 (EU)
                                     retention 7 daily / 4 weekly / 6 monthly        restore tested
```

Backup age, verification state and off-site freshness are exported to Prometheus and alerted on.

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
- [ ] Firewalls inside each guest (only the SSO path reaches apps)
- [x] Central logs (Loki + Alloy) and a dead-man's switch (healthchecks.io)
- [ ] Configuration managed with Ansible from this repo
- [ ] Local DNS (AdGuard Home on a Raspberry Pi)
- [ ] k3s cluster with GitOps (Argo CD)

## Author

**Shelin Walace Varghese**: Cloud & System Engineer moving into DevOps · [LinkedIn](https://www.linkedin.com/in/shelinw)
