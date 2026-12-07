#!/bin/sh
# KI-29: VM 100 guest firewall. SSH and Grafana only from known machines.
# --undo removes everything this script adds.
ADMIN="192.168.0.100 192.168.0.38 192.168.0.31 100.77.23.53 100.108.104.82 100.118.201.28"   # host (Tailscale+qm), Luffy, Mac Wi-Fi, PC/iPhone/Mac Tailscale
GRAFANA="192.168.0.106 $ADMIN"                     # edge (Traefik) + admins

undo() {
  iptables  -D INPUT -j VM100-IN 2>/dev/null;       iptables  -F VM100-IN 2>/dev/null;  iptables  -X VM100-IN 2>/dev/null
  iptables  -D DOCKER-USER -j VM100-GRAFANA 2>/dev/null; iptables -F VM100-GRAFANA 2>/dev/null; iptables -X VM100-GRAFANA 2>/dev/null
  ip6tables -D INPUT -j VM100-IN6 2>/dev/null;      ip6tables -F VM100-IN6 2>/dev/null; ip6tables -X VM100-IN6 2>/dev/null
}
undo
[ "$1" = "--undo" ] && { echo "VM100 firewall removed"; exit 0; }

# IPv4 SSH
iptables -N VM100-IN
iptables -A VM100-IN -i lo -j RETURN
iptables -A VM100-IN -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
for ip in $ADMIN; do iptables -A VM100-IN -s $ip -p tcp --dport 22 -j RETURN; done
iptables -A VM100-IN -p tcp --dport 22 -j DROP
iptables -I INPUT 1 -j VM100-IN

# IPv4 Grafana (Docker port, so DOCKER-USER)
iptables -N VM100-GRAFANA
for ip in $GRAFANA; do iptables -A VM100-GRAFANA -s $ip -p tcp -m conntrack --ctorigdstport 3000 -j RETURN; done
iptables -A VM100-GRAFANA -i ens18 -p tcp -m conntrack --ctorigdstport 3000 -j DROP
iptables -I DOCKER-USER 1 -j VM100-GRAFANA

# IPv6: nobody uses it, so SSH and Grafana are closed over IPv6
ip6tables -N VM100-IN6
ip6tables -A VM100-IN6 -i lo -j RETURN
ip6tables -A VM100-IN6 -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
ip6tables -A VM100-IN6 -p tcp -m multiport --dports 22,3000 -j DROP
ip6tables -I INPUT 1 -j VM100-IN6
echo "VM100 firewall on"
