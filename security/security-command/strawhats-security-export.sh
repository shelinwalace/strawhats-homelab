#!/bin/bash
# STRAWHATS security exporter v2 -> node_exporter textfile collector (read-only checks)
# Discovers every VM and LXC on the host by itself (qm list / pct list).
OUT=/var/lib/node_exporter/textfile_collector/strawhats_security.prom
TMP=$(mktemp)
SN='fw=$(systemctl is-active guest-firewall vm100-firewall 2>/dev/null | grep -c "^active")
s=$(apt-get -s -o Debug::NoLocking=1 upgrade 2>/dev/null | grep "^Inst")
echo "fw $fw"; echo "upd $(printf "%s" "$s" | grep -c .)"; echo "sec $(printf "%s" "$s" | grep -ci security)"
ss -Htln | awk "{print \$4}" | grep -v -e "^127\." -e "^\[::1\]" | sed "s/.*://" | sort -un | sed "s/^/port /"
printf "%s\n" "$s" | grep -i security | awk "{print \"pkg\", \$2}" | head -15
d=$(nft list table inet guestfw 2>/dev/null | grep -o "counter packets [0-9]*" | awk "{s+=\$3} END{print s+0}")
i=$( (for c in VM100-IN VM100-GRAFANA; do iptables -L $c -vxn 2>/dev/null; done; ip6tables -L VM100-IN6 -vxn 2>/dev/null) | awk "/DROP/{s+=\$1} END{print s+0}")
echo "drops $((d+i))"'
emit() { # $1=id $2=name $3=type $4=output
  local id=$1 n=$2 t=$3 ok=0 L
  L="guest=\"$id\",name=\"$n\",type=\"$t\""
  while read -r k v; do
    case $k in
      fw)   [ "$id" = host ] || echo "strawhats_sec_firewall_active{$L} $([ "${v:-0}" -ge 1 ] && echo 1 || echo 0)"; ok=1;;
      upd)  echo "strawhats_sec_updates_pending{$L} ${v:-0}";;
      sec)  echo "strawhats_sec_security_updates{$L} ${v:-0}";;
      port) echo "strawhats_sec_listen_port{$L,port=\"$v\"} 1";;
      pkg)  echo "strawhats_sec_pending_pkg{$L,pkg=\"$v\"} 1";;
      drops) [ "$id" = host ] || echo "strawhats_sec_fw_drops_total{$L} ${v:-0}";;
    esac
  done <<< "$4"
  echo "strawhats_sec_guest_check_ok{$L} $ok"
}
agent() { timeout 60 qm guest exec "$1" --timeout 50 -- sh -c "$SN" 2>/dev/null | python3 -c 'import json,sys
try: print(json.load(sys.stdin).get("out-data",""))
except Exception: pass'; }
{
  echo "# HELP strawhats_sec_firewall_active Guest firewall service active (1/0)"
  echo "# TYPE strawhats_sec_firewall_active gauge"
  emit host strawhats host "$(bash -c "$SN")"
  echo "strawhats_sec_firewall_active{guest=\"host\",name=\"strawhats\",type=\"host\"} $(pve-firewall status 2>/dev/null | grep -q 'enabled/running' && echo 1 || echo 0)"
  pct list 2>/dev/null | awk 'NR>1{print $1, $2, $NF}' | while read -r id st name; do
    echo "strawhats_sec_guest_running{guest=\"$id\",name=\"$name\",type=\"lxc\"} $([ "$st" = running ] && echo 1 || echo 0)"
    [ "$st" = running ] && emit "$id" "$name" lxc "$(timeout 40 pct exec "$id" -- sh -c "$SN" 2>/dev/null)"
  done
  qm list 2>/dev/null | awk 'NR>1{print $1, $2, $3}' | while read -r id name st; do
    echo "strawhats_sec_guest_running{guest=\"$id\",name=\"$name\",type=\"qemu\"} $([ "$st" = running ] && echo 1 || echo 0)"
    [ "$st" = running ] && emit "$id" "$name" qemu "$(agent "$id")"
  done
  tailscale status --json 2>/dev/null | python3 -c '
import json,sys
d=json.load(sys.stdin); peers=list(d.get("Peer",{}).values())+[d.get("Self",{})]
for p in peers:
    n=((p.get("DNSName") or "").split(".")[0] or p.get("HostName","?")).lower().replace("\"",""); os=p.get("OS","?"); on=1 if p.get("Online") else 0
    print(f"strawhats_sec_tailscale_peer{{name=\"{n}\",os=\"{os}\"}} {on}")
print(f"strawhats_sec_tailscale_peers_total {len(peers)}")'
  echo "strawhats_sec_exporter_timestamp_seconds $(date +%s)"
  echo "strawhats_sec_exporter_success 1"
} > "$TMP" 2>/dev/null
chmod 644 "$TMP" && mv "$TMP" "$OUT"
