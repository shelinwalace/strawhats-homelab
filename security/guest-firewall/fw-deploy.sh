#!/bin/bash
# KI-29 guest firewalls. Usage: fw-deploy.sh test | check | keep | undo
ADMIN="192.168.0.100, 192.168.0.38, 192.168.0.31, 100.77.23.53, 100.108.104.82, 100.118.201.28"
LXC="103 104 106"; VMS="102 105"
rules() { case $1 in
 103) echo "tcp dport { 80, 443 } ip saddr { 192.168.0.106, 192.168.0.104, 192.168.0.101, $ADMIN } accept
    tcp dport { 80, 443 } drop";;
 104) echo "tcp dport 8443 ip saddr { 192.168.0.106, $ADMIN } accept
    tcp dport 8443 drop";;
 106) echo "tcp dport 8082 ip saddr 192.168.0.101 accept
    tcp dport 8082 drop";;
 102) echo "tcp dport 22 ip saddr { $ADMIN } accept
    tcp dport 22 drop
    tcp dport 2283 ip saddr { 192.168.0.106, $ADMIN } accept
    tcp dport 2283 drop
    meta l4proto { tcp, udp } th dport 111 ip saddr 192.168.0.100 accept
    meta l4proto { tcp, udp } th dport 111 drop";;
 105) echo "tcp dport 22 ip saddr { $ADMIN } accept
    tcp dport 22 drop
    tcp dport 8007 ip saddr { 192.168.0.106, $ADMIN } accept
    tcp dport 8007 drop
    meta l4proto { tcp, udp } th dport 111 ip saddr 192.168.0.100 accept
    meta l4proto { tcp, udp } th dport 111 drop";;
esac; }
nftfile() { cat <<EOF
table inet guestfw {}
delete table inet guestfw
table inet guestfw {
  chain pre {
    type filter hook prerouting priority -150; policy accept;
    iifname "lo" accept
    ct state established,related accept
    $(rules $1)
  }
}
EOF
}
UNIT='[Unit]
Description=Guest firewall (KI-29)
After=network.target docker.service
[Service]
Type=oneshot
ExecStart=/usr/sbin/nft -f /etc/guest-firewall.nft
ExecStop=/usr/sbin/nft delete table inet guestfw
RemainAfterExit=yes
[Install]
WantedBy=multi-user.target'
isl() { case " $LXC " in *" $1 "*) return 0;; esac; return 1; }
put() { if isl $1; then pct exec $1 -- sh -c "cat > $2"; else qm guest exec $1 --pass-stdin 1 -- sh -c "cat > $2" >/dev/null; fi; }
run() { if isl $1; then pct exec $1 -- sh -c "$2"; else qm guest exec $1 --timeout 60 -- sh -c "$2" | python3 -c 'import json,sys;d=json.load(sys.stdin);print((d.get("out-data","")+d.get("err-data","")).strip())'; fi; }
for id in $LXC $VMS; do
  case "$1" in
  test) nftfile $id | put $id /etc/guest-firewall.nft
        echo "$UNIT" | put $id /etc/systemd/system/guest-firewall.service
        echo "== $id: $(run $id 'nft -c -f /etc/guest-firewall.nft && nft -f /etc/guest-firewall.nft && systemctl stop guestfw-revert.timer 2>/dev/null; systemd-run --collect --on-active=300 --unit=guestfw-revert /usr/sbin/nft delete table inet guestfw >/dev/null 2>&1; nft list table inet guestfw >/dev/null && echo ON')";;
  keep) echo "== $id: $(run $id 'systemctl stop guestfw-revert.timer 2>/dev/null; systemctl daemon-reload; systemctl enable --now guest-firewall.service >/dev/null 2>&1; nft list table inet guestfw >/dev/null && systemctl is-enabled guest-firewall.service')";;
  undo) echo "== $id: $(run $id 'systemctl disable --now guest-firewall.service 2>/dev/null; nft delete table inet guestfw 2>/dev/null; echo removed')";;
  esac
done
if [ "$1" = check ]; then
  echo "== PBS storage:";        pvesm status | awk 'NR==1 || /pbs/'
  echo "== docs -> wiki (want 200/302):"; pct exec 104 -- curl -sk -m 5 -o /dev/null -w "%{http_code}\n" https://192.168.0.103
  echo "== docs -> PBS (want 000 = blocked):"; pct exec 104 -- curl -sk -m 5 -o /dev/null -w "%{http_code}\n" https://192.168.0.105:8007
  echo "== Prometheus targets up:"; qm guest exec 100 -- sh -c "curl -s 'http://127.0.0.1:9090/api/v1/query?query=count(up==1)/count(up)'" | grep -o '"value":\[[^]]*\]'
fi
