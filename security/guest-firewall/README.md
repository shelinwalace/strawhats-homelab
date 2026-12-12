# Guest firewalls (KI-29)

Proxmox's per-VM NIC firewall breaks traffic the host forwards for Tailscale, so each guest filters its own traffic.

| Guest | Tool | Allowed |
|---|---|---|
| VM 100 monitoring | `vm100-firewall.sh` (iptables, `DOCKER-USER` for Grafana) | SSH: admin IPs. Grafana :3000 and Security Command :8090: edge + admins. Honeypot ports open on purpose (see `../security-command`). IPv6 22/3000 closed. Loki/ntfy rules are separate scripts |
| LXC 103 Wiki.js | nftables `inet guestfw` | 80/443: edge, docs, VM 100, admins |
| LXC 104 docs | nftables | 8443 (wiki-push UI): edge, admins |
| LXC 106 edge | nftables | 8082 (metrics): VM 100 only. 80/443 open (front door) |
| VM 102 Immich | nftables (prerouting, before Docker DNAT) | SSH: admins. 2283: edge, admins. 111: host |
| VM 105 PBS | nftables | SSH: admins. 8007: edge, admins (host included, so backups run). 111: host |

Admin IPs: the Proxmox host (Tailscale subnet-router traffic arrives SNATed as the host), the PC, the Mac on Wi-Fi, and the PC/iPhone/Mac Tailscale addresses.

`fw-deploy.sh` runs on the Proxmox host and writes `/etc/guest-firewall.nft` + `guest-firewall.service` into each guest through `pct exec` / the QEMU guest agent (so a bad rule can never cut the host off from a guest).

```bash
/root/fw-deploy.sh test    # apply everywhere with a 5-minute auto-undo
/root/fw-deploy.sh check   # PBS storages, docs->wiki 200, docs->PBS blocked
/root/fw-deploy.sh keep    # cancel the undo, enable at boot
/root/fw-deploy.sh undo    # remove everything
```
