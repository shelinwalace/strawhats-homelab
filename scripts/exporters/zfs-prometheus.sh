#!/bin/bash
set -euo pipefail

DIR="/var/lib/node_exporter/textfile_collector"
mkdir -p "$DIR"

TMP=$(mktemp "$DIR/zfs.prom.XXXXXX")
trap 'rm -f "$TMP"' EXIT

/usr/sbin/zpool list -Hp -o name,size,allocated,free,health |
while IFS=$'\t' read -r pool size allocated free health; do
    [[ "$pool" =~ ^[a-zA-Z0-9_.:-]+$ ]] || continue

    if [[ "$health" == "ONLINE" ]]; then
        healthy=1
    else
        healthy=0
    fi

    echo "strawhats_zpool_size_bytes{pool=\"$pool\"} $size"
    echo "strawhats_zpool_allocated_bytes{pool=\"$pool\"} $allocated"
    echo "strawhats_zpool_free_bytes{pool=\"$pool\"} $free"
    echo "strawhats_zpool_healthy{pool=\"$pool\"} $healthy"
done > "$TMP"

chmod 644 "$TMP"
mv -f "$TMP" "$DIR/zfs.prom"
