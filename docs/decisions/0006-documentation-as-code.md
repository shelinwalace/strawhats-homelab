# 0006: Documentation as code

**Status:** accepted

**Context:** Infrastructure that only lives in someone's head can't be repaired at 3 am.

**Decision:** A Wiki.js knowledge base (runbooks, known-issues register with IDs, changelog, "last verified" dates), updated in reviewable batches and mirrored hourly to a private GitHub repo; an inventory page is generated from the Proxmox API every night.

**Consequences:** Every change has a changelog line and a verification step. This public repo is the sanitised, reviewable counterpart.
