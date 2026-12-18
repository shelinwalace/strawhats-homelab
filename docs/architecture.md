# Architecture

## Hosts and addresses

| Name | Type | Address | Purpose |
|---|---|---|---|
| strawhats | Proxmox VE host | 192.168.0.100 | Hypervisor, ZFS, Tailscale subnet router, cloudflared |
| monitoring | VM 100 | 192.168.0.101 | Prometheus, Grafana, Alertmanager, ntfy |
| immich | VM 102 | 192.168.0.102 | Photos |
| wikijs | LXC 103 | 192.168.0.103 | Wiki.js behind Caddy |
| docs-automation | LXC 104 | 192.168.0.104 | Inventory + docs publishing |
| pbs | VM 105 | 192.168.0.105 | Proxmox Backup Server |
| edge | LXC 106 | 192.168.0.106 | Traefik + Authelia |
| ai | VM 107 | 192.168.0.107 | Ollama + Open WebUI on a passed-through Quadro P4000 (started on demand) |
| kali | VM 108 | 192.168.0.108 | Kali Linux for security tests of the lab (started for tests, not backed up) |
| music | LXC 109 | 192.168.0.109 | Navidrome music server; music read-only from the share; own login |
| backup-server-old | LXC 120 | 192.168.0.120 | Decoy: any connection is an alarm; can't connect out |

Private addresses only; none of them is reachable from the internet.

## Request flow: opening an app

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser (LAN or Tailscale)
    participant T as Traefik (edge)
    participant A as Authelia (edge)
    participant G as App (e.g. Grafana)

    B->>T: https://grafana.lab…
    T->>T: lan-only allow-list
    T->>A: forward-auth: is this person logged in?
    alt no session
        A-->>T: 302 to auth.lab…
        T-->>B: login page (password + passkey or TOTP)
        B->>A: credentials + 6-digit code
        A-->>B: session cookie for *.lab
    end
    A-->>T: 200 + Remote-User
    T->>G: request
    G->>A: OIDC: "Sign in with Authelia"
    A-->>G: ID token (already logged in, no prompt)
    G-->>B: app, logged in
```

## Backup flow

```mermaid
flowchart LR
    G["Guests 100–104, 106"] -- "01:30 vzdump<br/>(dirty bitmaps)" --> P[("PBS ssd-store")]
    H["Host config<br/>/etc, /usr/local"] -- "01:00<br/>proxmox-backup-client" --> P
    P -- "05:00 verify" --> P
    P -- "06:30 sync job<br/>encrypted only" --> B[("Backblaze B2")]
    P -- "prune 7d/4w/6m" --> P
    X["backup exporter"] -- "reads PBS API" --> P
    X --> M["Prometheus → alerts"]
```

## Alert flow

```mermaid
flowchart LR
    E["Exporters<br/>node, pve, ZFS, NVMe,<br/>backup, Traefik, Authelia"] --> PR["Prometheus<br/>rules"]
    PR --> AM["Alertmanager"]
    AM --> BR["ntfy bridge"]
    BR --> N["ntfy (VM 100)"]
    N -- "Cloudflare Tunnel" --> PH["Phone app"]
    S["systemd OnFailure="] --> N
    W["Watchdog alert<br/>(always firing)"] --> AM
    AM -- "every minute" --> HC["healthchecks.io<br/>emails if pings stop"]
    L["Loki log rules"] --> AM
```

## Log flow

```mermaid
flowchart LR
    subgraph Machines["7 machines"]
        J["systemd journal"]
        D["Docker containers<br/>(VM 100, Immich)"]
        T["Traefik access log<br/>(edge)"]
    end
    J --> A["Grafana Alloy<br/>(one per machine)"]
    D --> A
    T --> A
    A -- "push :3100<br/>(firewalled to lab IPs)" --> L[("Loki<br/>30 days")]
    L --> G["Grafana: Logs dashboard,<br/>Explore"]
    L --> R["Log alert rules"] --> AM["Alertmanager → ntfy"]
```

## Remote access paths

| Path | Reaches | Depends on |
|---|---|---|
| Tailscale on the Proxmox host (subnet route `192.168.0.0/24`) | Everything on the LAN | Host running |
| Tailscale on the EdgeRouter X | BMC / IPMI only (power, console) | EdgeRouter powered |
| Cloudflare Tunnel | ntfy push endpoint only | Host + VM 100 |
