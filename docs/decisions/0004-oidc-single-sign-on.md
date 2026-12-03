# 0004: OIDC single sign-on instead of header trust where apps support it

**Status:** accepted

**Context:** After forward auth, users still met a second login in every app.

**Decision:** Use Authelia as an OpenID Connect provider for apps that support it (Grafana, Proxmox VE, PBS, Wiki.js, Immich). Trust the `Remote-User` header only for my own tool, and only when the TCP peer is the edge container itself.

**Consequences:** One login per day across all apps. Client secrets are stored hashed in Authelia. Each client needs its exact redirect URI and token-auth method, both documented per app.
