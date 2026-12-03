# Lessons learned

Real incidents from building and running the lab: the symptom, how it was narrowed down, the root cause and the fix.

## 1. "White page" behind the reverse proxy

- **Symptom:** `wiki.lab…` returned a blank page through Traefik; the same wiki worked on its IP.
- **Narrowing down:** `curl` with different `Host:` headers straight at the backend: the full page for `Host: 192.168.0.103`, **0 bytes** for `Host: wiki.lab…` while the API still answered.
- **Root cause:** a **Caddy** instance in front of Wiki.js only had a site for the IP address and returned an empty `200` for any other hostname.
- **Fix:** added the hostname to the Caddy site; Traefik now passes the real `Host`. The first workaround (rewriting the host to the IP) had hidden the problem, and then broke OIDC callbacks.
- **Lesson:** test each hop separately and compare *byte counts*, not just status codes.

## 2. Servers can't resolve names that clients can

- **Symptom:** OIDC token exchange failed from some servers; `getent hosts auth.lab…` was empty on them but worked on laptops.
- **Narrowing down:** `dig` against each resolver: the ISP router returned nothing, `1.1.1.1` returned the private IP, other public names resolved fine through the router.
- **Root cause:** the ISP router's **DNS rebinding protection** drops public answers that point to private addresses (not configurable).
- **Fix:** pinned the name on the few servers that call Authelia (tracked as debt); proper fix is local DNS.
- **Lesson:** "works on my laptop" can mean a *different resolver path*, not a different config.

## 3. OIDC login fails with a vague error

- **Symptom:** the app showed only "server responded with an error in the response body".
- **Narrowing down:** temporarily raised Authelia's log level to `debug` for one attempt.
- **Root cause:** the client sent its secret with `client_secret_post`; the provider was registered for `client_secret_basic`.
- **Fix:** matched the method per client (two apps use `post`, three use `basic`).
- **Lesson:** when a client's error is vague, the identity provider's log usually names the exact mismatch.

## 4. Every save fails with 401 after a change

- **Symptom:** after restarting Authelia, single-page apps still displayed but every save returned `401`.
- **Root cause:** Authelia keeps sessions in memory; a restart signs everyone out, but the open page didn't notice.
- **Fix/runbook:** hard refresh and log in again; documented as an expected side effect of restarts.

## 5. NVMe at 80 °C

- **Symptom:** NVMe drives reading ~80 °C after a hardware change.
- **Root cause:** a fan that cooled the drives had been removed to fit a GPU.
- **Fix:** copper heat spreaders plus the fan restored; temperatures and wear counters now on a dashboard.
- **Lesson:** hardware changes need a monitoring check afterwards, not only a "does it boot" check.

## 6. Monitoring said "no data"

- **Symptom:** ZFS panels went empty.
- **Root cause:** two collectors wrote the same textfile with different metric names.
- **Fix:** removed the old collector, added a "metrics missing" alert so silence is itself an alert.
- **Lesson:** monitor the monitoring.

## 7. Secrets in the wrong place

- **What happened:** a secret was pasted into a shell prompt instead of a `read -s` prompt; later a `grep -B1` printed an OIDC client key on screen.
- **Fix:** cleared shell history; **rotated** the exposed client secret without displaying the new one; moved secret transfer to pipes; documented "never grep that file with context lines".
- **Lesson:** assume anything that was displayed is compromised, and make rotation cheap.
