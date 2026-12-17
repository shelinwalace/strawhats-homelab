# Security Command

Security Command now has its own repository: **[shelinwalace/security-command](https://github.com/shelinwalace/security-command)**.

It is the security console of this lab. The web page runs on VM 100 with no privileges and only queues requests. A runner on the Proxmox host checks a passkey or one-time code itself and runs allow-listed jobs. It also covers threat levels, quarantine, self-healing, honeypots, canary tokens, a decoy container (LXC 120) and a TV wall. Version 13 adds an iPhone Home Screen app, hardware and fan control, safe host restart/shutdown and "Welcome back" / "Going away" checklists.

The files that used to be here (v10) are replaced by the releases in that repository.
