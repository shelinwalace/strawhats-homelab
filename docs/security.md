# Security model

## Exposure

| Service | Internet | Tailnet / LAN | Authentication |
|---|---|---|---|
| All web apps via `*.lab` (Traefik) | No | Yes | Authelia password + passkey (Face ID) or TOTP, then OIDC single sign-on |
| Security Command (`security.lab`) | No | Yes | Authelia, then its own unlock: passkey or one-time code **checked on the host**; nothing shown while locked |
| ntfy (push alerts) | Yes, via Cloudflare Tunnel | Yes | ntfy users, `deny-all` default, write-only tokens |
| Proxmox / guest SSH | No | Yes | Keys only; no root login on VMs; SSH off in LXCs |
| Prometheus, Alertmanager | No | No | Bound to `127.0.0.1` |
| Traefik / Authelia metrics | No | Monitoring VM only | `prom-only` allow-list |
| IPMI / BMC | No | Via EdgeRouter Tailscale only | BMC login |

The ISP router has **no port forwarding and no DMZ**; incoming connections are dropped.

## Authentication layers

1. **Network:** Traefik `lan-only` middleware allows only `192.168.0.0/24`, the Tailscale range and localhost.
2. **Identity:** Authelia `default_policy: deny`; `*.lab` requires `two_factor`. Second factor is a **passkey (WebAuthn, Face ID) by default** since 16 Dec 2026 (`default_2fa_method: webauthn`), with TOTP as the fallback. "Remember me" keeps a session for a month. Adding a new passkey needs a one-time code from Authelia's notifier. Brute force: 5 failures in 10 min → 30 min ban (wrong one-time codes count too), plus an alert after 10 failures in 15 min.
3. **Application:** OIDC clients for Grafana, Proxmox VE, PBS, Wiki.js, Immich and Open WebUI. Users are pre-created (no auto-registration), roles mapped from the `admins` group.
4. **Firewall inside every guest** (Dec 2026): nftables (`table inet guestfw`, `guest-firewall.service`), ufw on the AI VM. App ports answer only the edge proxy (so going straight to `IP:port` can't skip Authelia) and the monitoring VM; SSH only from the Proxmox host, so admin machines jump through it (`ProxyJump`). Security Command checks every guest's rules.

## Break-glass

Every app keeps a local login for an Authelia outage; with the guest firewalls it is reached through the Proxmox host (SSH tunnel), not from any LAN device. SSH is never behind Authelia. Losing the TOTP device or a passkey: reset from SSH with `authelia storage user totp delete <user>` or `authelia storage user webauthn …`. **The Authelia command line needs what the service has:** `--config.experimental.filters template` (the config uses `{{ secret … }}` templates) **and** the storage encryption key the systemd unit provides. Without them it stops with "encryption_key is required" (found 16 Dec 2026).

If the host itself won't come back: the BMC (via the EdgeRouter) → **Power Cycle Server**. Every restart is a cold power cycle through the BMC since 16 Dec 2026, because the board can freeze in POST after a warm restart.

## Secrets handling

- Stored in files with `600` permissions, owned by the service user; passed via `*_FILE` environment variables.
- OIDC client secrets are stored **hashed** (pbkdf2-sha512) in Authelia; the plain secret lives only in the app.
- Secrets are moved between machines with pipes (`ssh a 'cat f' | ssh b 'cat > f'`), never via chat or clipboard where avoidable, and checked with a `sha256sum` prefix on both ends.
- A secret that was ever displayed is **rotated** (done once, for an OIDC client).
- This repository: `scripts/collect.sh` redacts secrets; CI runs **gitleaks** on every push.

## Known gaps (tracked)

- ~~Direct `IP:port` paths bypass Authelia inside the network~~ → **closed:** firewalls inside each guest (Dec 2026).
- The Authelia break-glass commands haven't been rehearsed with the service's environment (encryption key) → write and test the exact command.
- No penetration test yet → a scanner or Kali VM against the lab is planned.
- Some servers pin `auth.lab…` in `/etc/hosts`, because the ISP router drops DNS answers that point to private IPs → local DNS planned.
