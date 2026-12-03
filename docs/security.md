# Security model

## Exposure

| Service | Internet | Tailnet / LAN | Authentication |
|---|---|---|---|
| All web apps via `*.lab` (Traefik) | No | Yes | Authelia password + TOTP, then OIDC single sign-on |
| ntfy (push alerts) | Yes, via Cloudflare Tunnel | Yes | ntfy users, `deny-all` default, write-only tokens |
| Proxmox / guest SSH | No | Yes | Keys only; no root login on VMs; SSH off in LXCs |
| Prometheus, Alertmanager | No | No | Bound to `127.0.0.1` |
| Traefik / Authelia metrics | No | Monitoring VM only | `prom-only` allow-list |
| IPMI / BMC | No | Via EdgeRouter Tailscale only | BMC login |

The ISP router has **no port forwarding and no DMZ**; incoming connections are dropped.

## Authentication layers

1. **Network:** Traefik `lan-only` middleware allows only `192.168.0.0/24`, the Tailscale range and localhost.
2. **Identity:** Authelia `default_policy: deny`; `*.lab` requires `two_factor` (password + TOTP). Brute force: 5 failures in 10 min → 30 min ban, plus an alert after 10 failures in 15 min.
3. **Application:** OIDC clients for Grafana, Proxmox VE, PBS, Wiki.js and Immich. Users are pre-created (no auto-registration), roles mapped from the `admins` group.

## Break-glass

Every app keeps a local login reachable on its direct `IP:port` (inside the network only), so an Authelia outage never locks the owner out. SSH is never behind Authelia. Losing the TOTP device: reset from SSH with `authelia storage user totp delete <user>`.

## Secrets handling

- Stored in files with `600` permissions, owned by the service user; passed via `*_FILE` environment variables.
- OIDC client secrets are stored **hashed** (pbkdf2-sha512) in Authelia; the plain secret lives only in the app.
- Secrets are moved between machines with pipes (`ssh a 'cat f' | ssh b 'cat > f'`), never via chat or clipboard where avoidable, and checked with a `sha256sum` prefix on both ends.
- A secret that was ever displayed is **rotated** (done once, for an OIDC client).
- This repository: `scripts/collect.sh` redacts secrets; CI runs **gitleaks** on every push.

## Known gaps (tracked)

- Direct `IP:port` paths still bypass Authelia inside the network → firewalls inside each guest are next.
- Some servers pin `auth.lab…` in `/etc/hosts`, because the ISP router drops DNS answers that point to private IPs → local DNS planned.
