# 0001: No inbound ports; remote access through Tailscale

**Status:** accepted

**Context:** The lab must be reachable from anywhere, but exposing SSH, the hypervisor UI or app logins to the internet invites scanning and brute force.

**Decision:** No port forwarding or DMZ on the router. Remote access is Tailscale (WireGuard): the Proxmox host advertises the LAN as a subnet route; only my own devices are on the tailnet.

**Consequences:** No public attack surface for admin interfaces. Access depends on the host being up, so a second, independent Tailscale node (EdgeRouter X) gives out-of-band access to the BMC.
