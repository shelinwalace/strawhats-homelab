#!/usr/bin/env bash
# Pull the live configs and scripts from the STRAWHATS lab into this repo, with secrets redacted.
#
# Run on the Mac, from the repo root:   ./scripts/collect.sh
# Needs the SSH aliases from ~/.ssh/config:  strawhats (root@Proxmox host), grafana (VM 100).
# Nothing is changed on the servers; files are only read.
#
# After it runs: read `git diff`, then commit. CI (gitleaks) checks again on push.

set -uo pipefail
cd "$(dirname "$0")/.." || exit 1

ok=0; failed=0

redact() {
  perl -pe '
    s/[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+/you\@example.com/g;                 # email addresses
    s/(client_secret:\s*)["\x27][^"\x27]*["\x27]/$1\x27REDACTED\x27/g;                     # OIDC client hashes
    s#(https?://)[^/\s:@]+:[^/\s@]+@#$1REDACTED\@#g;                                         # credentials in URLs
    s/(Authorization:\s*Bearer\s+)(?!\$)[^\s"\x27]+/$1REDACTED/gi;                           # literal bearer tokens (not $(cat file))
    s/(\b[A-Z0-9_]*(PASSWORD|SECRET|TOKEN|API_?KEY)\s*[=:]\s*)(["\x27]?)(?![\/\$])[^\s"\x27#]+\3/$1$3REDACTED$3/g;   # KEY=value, name ends in PASSWORD/SECRET/TOKEN/API_KEY
    s/(^\s*[a-z_]*(password|secret|token|api_key):\s*)(["\x27]?)(?![\/\$])[^\s"\x27#]+\3\s*$/$1$3REDACTED$3\n/i;     # yaml key ending in password/secret/token
    s/(-P\s+)(?!\$)\S+/$1REDACTED/g;                                                             # ipmitool -P <password>
  '
}

# fetch <ssh-host> <remote command> <destination file>
fetch() {
  local host=$1 cmd=$2 dest=$3 tmp
  tmp=$(mktemp)
  if ssh -o BatchMode=yes -o ConnectTimeout=8 "$host" "$cmd" >"$tmp" 2>/dev/null && [ -s "$tmp" ]; then
    mkdir -p "$(dirname "$dest")"
    redact <"$tmp" >"$dest"
    echo "  ok      $dest"
    ok=$((ok + 1))
  else
    echo "  MISSING $dest   ($host: $cmd)"
    failed=$((failed + 1))
  fi
  rm -f "$tmp"
}

edge() { fetch strawhats "pct exec 106 -- cat $1" "$2"; }
wiki() { fetch strawhats "pct exec 103 -- cat $1" "$2"; }
docs() { fetch strawhats "pct exec 104 -- cat $1" "$2"; }
host() { fetch strawhats "cat $1" "$2"; }
mon()  { fetch grafana   "cat $1" "$2"; }

echo "Edge (LXC 106): Traefik + Authelia"
edge /etc/traefik/traefik.yml                          traefik/traefik.yml
edge /etc/traefik/dynamic/routes.yml                   traefik/dynamic/routes.yml
edge /etc/traefik/dynamic/authelia-metrics.yml         traefik/dynamic/authelia-metrics.yml
edge /etc/systemd/system/traefik.service               systemd/traefik.service
edge /etc/authelia/configuration.yml                   authelia/configuration.yml
edge /etc/systemd/system/authelia.service.d/secrets.conf  systemd/authelia.service.d/secrets.conf
edge /etc/tmpfiles.d/authelia.conf                    authelia/tmpfiles.d/authelia.conf
edge /etc/alloy/config.alloy                           alloy/edge.alloy

echo "Proxmox host: exporters and backup unit"
host /usr/local/sbin/zfs-prometheus.sh                 scripts/exporters/zfs-prometheus.sh
host /usr/local/sbin/strawhats-nvme-export.py          scripts/exporters/strawhats-nvme-export.py
host /usr/local/sbin/strawhats-backup-export.py        scripts/exporters/strawhats-backup-export.py
host /usr/local/bin/export_ipmi_metrics.sh             scripts/exporters/export_ipmi_metrics.sh
host /etc/systemd/system/strawhats-host-backup.service.d/wait-for-pbs.conf  systemd/strawhats-host-backup.service.d/wait-for-pbs.conf
host /root/archive/scripts/install-alloy.sh                           scripts/install-alloy.sh
host /etc/alloy/config.alloy                          alloy/strawhats.alloy
host /usr/local/sbin/strawhats-sata-export.py          scripts/exporters/strawhats-sata-export.py
host /etc/systemd/system/strawhats-sata-export.service systemd/strawhats-sata-export.service
host /etc/systemd/system/strawhats-sata-export.timer   systemd/strawhats-sata-export.timer
host /etc/systemd/system/strawhats-heartbeat.service   systemd/strawhats-heartbeat.service
host /etc/systemd/system/strawhats-heartbeat.timer     systemd/strawhats-heartbeat.timer

echo "Wiki (LXC 103) and docs automation (LXC 104)"
wiki /etc/caddy/Caddyfile                              wikijs/Caddyfile
wiki /usr/local/sbin/wiki-git-sync                     scripts/wiki-git-sync
docs /usr/local/bin/notify-failure                     scripts/notify-failure
docs /etc/systemd/system/notify-failure@.service       systemd/notify-failure@.service

echo "Monitoring (VM 100)"
mon /opt/monitoring/docker-compose.yml                 monitoring/docker-compose.yml
mon /opt/monitoring/prometheus/prometheus.yml          monitoring/prometheus/prometheus.yml
mon /opt/monitoring/alertmanager/alertmanager.yml      monitoring/alertmanager/alertmanager.yml
mon /opt/monitoring/docker-compose.override.yml        monitoring/docker-compose.override.yml
mon /opt/monitoring/loki/loki.yml                      monitoring/loki/loki.yml
mon /opt/monitoring/loki/rules/fake/strawhats-logs.yml monitoring/loki/rules/strawhats-logs.yml
mon /usr/local/sbin/loki-firewall.sh                   scripts/loki-firewall.sh
mon /etc/systemd/system/loki-firewall.service          systemd/loki-firewall.service
mon /etc/alloy/config.alloy                            alloy/monitoring.alloy
mon /usr/local/bin/strawhats-backup-report.py          scripts/strawhats-backup-report.py
mon /etc/systemd/system/strawhats-backup-report.service systemd/strawhats-backup-report.service
mon /etc/systemd/system/strawhats-backup-report.timer  systemd/strawhats-backup-report.timer
fetch immich "cat /etc/alloy/config.alloy"             alloy/immich.alloy
for r in $(ssh -o BatchMode=yes grafana 'ls /opt/monitoring/prometheus/rules/*.yml' 2>/dev/null); do
  mon "$r" "monitoring/prometheus/rules/$(basename "$r")"
done

echo
echo "Copied: $ok   Missing: $failed  (missing = not readable without sudo, or the path changed; fine to skip)"

echo
echo "Leak scan (anything listed here must be checked before committing):"
# Known PUBLIC values that look like secrets. Add a line only after checking it is public.
ALLOW=(
  'B53AE77BADB630A683046005963FA27710458545'   # Grafana apt signing key fingerprint (published by Grafana)
)
hits=$(grep -rInE \
  'BEGIN [A-Z ]*PRIVATE KEY|tskey-|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|eyJ[A-Za-z0-9_-]{20,}\.|[A-Za-z0-9+=]{40,}' \
  --exclude-dir=.git --exclude-dir=dashboards --exclude='*.md' --exclude=collect.sh . \
  | grep -vF -f <(printf '%s\n' "${ALLOW[@]}") || true)
if [ -n "$hits" ]; then
  echo "$hits" | cut -c1-160
  echo
  echo "STOP: review the lines above. Replace any real secret with REDACTED before 'git add'."
  exit 1
fi
echo "  nothing suspicious found"
