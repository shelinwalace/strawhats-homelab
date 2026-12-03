# 0003: Traefik and Authelia together in one small "edge" container

**Status:** accepted

**Context:** Each app had its own login and a self-signed certificate on `IP:port`.

**Decision:** One unprivileged LXC runs Traefik (wildcard Let's Encrypt via Cloudflare DNS-01) and Authelia. Authelia listens on localhost only and is reached through Traefik's forward-auth middleware.

**Consequences:** One certificate, one login with 2FA, one place to add a service. The edge is a single point of failure, so each app keeps a local break-glass login on its direct address, and an `AutheliaDown` alert fires within 3 minutes.
