#!/bin/sh
# Only STRAWHATS machines may push logs to Loki (port 3100). Same pattern as ntfy-firewall.sh.
set -eu
IPTABLES=/usr/sbin/iptables
$IPTABLES -N DOCKER-USER 2>/dev/null || true
for SRC in 192.168.0.100 192.168.0.102 192.168.0.103 192.168.0.104 192.168.0.105 192.168.0.106; do
  $IPTABLES -C DOCKER-USER -i ens18 -s $SRC -p tcp -m conntrack --ctorigdstport 3100 -j ACCEPT 2>/dev/null ||
  $IPTABLES -I DOCKER-USER 1 -i ens18 -s $SRC -p tcp -m conntrack --ctorigdstport 3100 -j ACCEPT
done
$IPTABLES -C DOCKER-USER -i ens18 -p tcp -m conntrack --ctorigdstport 3100 -j DROP 2>/dev/null ||
$IPTABLES -A DOCKER-USER -i ens18 -p tcp -m conntrack --ctorigdstport 3100 -j DROP
