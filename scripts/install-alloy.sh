#!/bin/bash
# Install Grafana Alloy 1.22.0 and ship the journal (+ optional log files) to Loki on VM 100.
# Usage: install-alloy.sh <host-label> [logfile ...]
set -euo pipefail
H=$1; shift
FP_OK=B53AE77BADB630A683046005963FA27710458545
export DEBIAN_FRONTEND=noninteractive
apt-get install -y -qq wget gpg acl >/dev/null
mkdir -p /etc/apt/keyrings
wget -q -O - https://apt.grafana.com/gpg.key | gpg --dearmor > /etc/apt/keyrings/grafana.gpg.new
FP=$(gpg --show-keys --with-colons /etc/apt/keyrings/grafana.gpg.new | awk -F: '/^fpr/{print $10; exit}')
[ "$FP" = "$FP_OK" ] || { echo "WRONG KEY FINGERPRINT: $FP"; rm -f /etc/apt/keyrings/grafana.gpg.new; exit 1; }
mv /etc/apt/keyrings/grafana.gpg.new /etc/apt/keyrings/grafana.gpg
echo "deb [signed-by=/etc/apt/keyrings/grafana.gpg] https://apt.grafana.com stable main" > /etc/apt/sources.list.d/grafana.list
apt-get update -qq
apt-get install -y -qq alloy=1.22.0-1 >/dev/null && apt-mark hold alloy >/dev/null

FILES=""
for f in "$@"; do
  FILES="$FILES    {__path__ = \"$f\", job = \"file\", host = \"$H\", file = \"$(basename "$f")\"},
"
  setfacl -m u:alloy:r "$f" 2>/dev/null || true
  setfacl -m u:alloy:rx "$(dirname "$f")" 2>/dev/null || true
  setfacl -d -m u:alloy:r "$(dirname "$f")" 2>/dev/null || true
done

cat > /etc/alloy/config.alloy <<EOF
// STRAWHATS: $H. Ships the systemd journal${*:+ and $*} to Loki on VM 100.
loki.write "loki" {
  endpoint {
    url = "http://192.168.0.101:3100/loki/api/v1/push"
  }
}

loki.relabel "journal" {
  forward_to = []
  rule {
    source_labels = ["__journal__systemd_unit"]
    target_label  = "unit"
  }
  rule {
    source_labels = ["__journal_priority_keyword"]
    target_label  = "level"
  }
}

loki.source.journal "journal" {
  max_age       = "12h"
  relabel_rules = loki.relabel.journal.rules
  labels        = { job = "journal", host = "$H" }
  forward_to    = [loki.write.loki.receiver]
}
EOF

if [ -n "$FILES" ]; then
cat >> /etc/alloy/config.alloy <<EOF

local.file_match "files" {
  path_targets = [
$FILES  ]
}

loki.source.file "files" {
  targets    = local.file_match.files.targets
  forward_to = [loki.write.loki.receiver]
}
EOF
fi

usermod -aG systemd-journal,adm alloy
systemctl enable --now alloy >/dev/null 2>&1; systemctl restart alloy
sleep 5
echo "$H: alloy $(systemctl is-active alloy)"
