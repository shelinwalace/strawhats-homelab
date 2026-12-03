# 0005: Proxmox Backup Server with an encrypted copy in Backblaze B2

**Status:** accepted

**Context:** Backups on the same machine don't survive theft, fire or a failed pool.

**Decision:** Nightly backups to PBS on a separate SSD with verification and 7d/4w/6m retention; a sync job copies **encrypted** snapshots only to Backblaze B2 (EU). The encryption key is kept offline (password manager + paper).

**Consequences:** 3-2-1 style protection. B2 holds no readable data. Backup age, verify state and off-site freshness are exported to Prometheus and alerted on.
