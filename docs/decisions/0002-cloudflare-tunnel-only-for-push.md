# 0002: Cloudflare Tunnel only for the push-notification endpoint

**Status:** accepted (Grafana's public hostname removed after SSO was introduced)

**Context:** Phone alerts must arrive even when Tailscale on the phone is off. Earlier, Grafana was also public behind Cloudflare Access.

**Decision:** Keep exactly one public hostname (ntfy) through an outbound-only Cloudflare Tunnel, protected by ntfy's own token auth. Everything else is Tailscale-only.

**Consequences:** Alerts are reliable; the internet-facing surface is one service with write-only tokens. Grafana is reached through Tailscale + Authelia.
