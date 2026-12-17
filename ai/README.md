# Local AI (VM 107)

A private chat assistant that runs entirely in the lab: no prompt or answer leaves the network.

```text
Browser ──► ai.lab… ──► Traefik (LAN allow-list + Authelia 2FA) ──► VM 107 :8080 Open WebUI ──► Ollama 127.0.0.1:11434 ──► Quadro P4000 (8 GB)
```

## Design

| Part | Choice | Why |
|---|---|---|
| GPU | NVIDIA Quadro P4000 passed through with VFIO (`hostpci0: 0000:21:00,pcie=1`, q35 + OVMF, ballooning off) | The whole card belongs to the VM; the host never loads an NVIDIA driver |
| Driver | `nvidia-driver-580-server`; persistence mode enabled with a systemd drop-in | 580 is the last branch for Pascal cards. Persistence mode lets the idle card drop to ~6 W |
| Models | Ollama with `qwen2.5-coder:7b` (default) and `llama3.1:8b` | One ~5 GB model fits in 8 GB VRAM at a time; ~30 tokens/s |
| Front end | Open WebUI (pinned version) in Docker, host network, data in a named volume | Ollama stays on `127.0.0.1` |
| Login | Authelia in front (forward auth, 2FA) **and** OpenID Connect into Open WebUI (PKCE S256, sign-up disabled, accounts merged by email) | One login for the whole lab; Open WebUI's local admin is the break-glass account |
| Firewall | ufw: deny in; SSH only from the hypervisor, `:8080` only from the reverse proxy | The chat page can't be reached around Authelia |
| Power | VM is started only when needed (`onboot: 0`) | The "guest stopped" and "guest memory" alerts exclude it; no log shipper, so the "logs stopped arriving" alert isn't affected |

## Open WebUI container (secret kept out of the command)

```bash
docker run -d --name open-webui --network=host \
  -v open-webui:/app/backend/data \
  -e OAUTH_CLIENT_ID=open-webui \
  -e OPENID_PROVIDER_URL=https://auth.lab.example.com/.well-known/openid-configuration \
  -e OAUTH_PROVIDER_NAME=Authelia \
  -e OAUTH_SCOPES="openid email profile groups" \
  -e OAUTH_CODE_CHALLENGE_METHOD=S256 \
  -e ENABLE_OAUTH_SIGNUP=false \
  -e OAUTH_MERGE_ACCOUNTS_BY_EMAIL=true \
  --env-file /opt/open-webui/oidc.env \
  ghcr.io/open-webui/open-webui:v0.14.0
# /opt/open-webui/oidc.env (600 root) holds OAUTH_CLIENT_SECRET only
```

The Authelia client and the Traefik route are in [`authelia/configuration.yml`](../authelia/configuration.yml) (client `open-webui`, secret hash redacted) and [`traefik/dynamic/routes.yml`](../traefik/dynamic/routes.yml) (router `ai`).

## What testing showed

Small local models are good at common code (Python, bash) and spot made-up functions there, but **invent confident answers for made-up commands in niche tools** (a fake `qm turbo-mode` was "explained" by both models, even with a system prompt telling them not to guess). **Fixed with retrieval (RAG), 14 Dec 2026:** two Open WebUI knowledge bases (the lab wiki's pages and the Proxmox man pages) and a model preset that must answer from them or say "Not in the docs". The key setting was **function calling: Legacy**: in *Native* mode the 7B model never called the knowledge tool, so the documents were ignored. After the change it answered lab questions with sources and replied "Not in the docs" to the fake command.
