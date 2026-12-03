#!/bin/bash
set -euo pipefail

DIR="/var/lib/node_exporter/textfile_collector"
TMP="$(mktemp "$DIR/.ipmi_XXXXXX")"
trap 'rm -f "$TMP"' EXIT

# Read sensors only; do not modify fan-control settings.
SENSORS="$(timeout 20s ipmitool sensor list)"

{
  echo '# HELP strawhats_ipmi_sensor_value Supermicro IPMI sensor reading'
  echo '# TYPE strawhats_ipmi_sensor_value gauge'

  printf '%s\n' "$SENSORS" | awk -F'|' '
    {
      name=$1
      value=$2
      unit=$3
      gsub(/^[ \t]+|[ \t]+$/, "", name)
      gsub(/^[ \t]+|[ \t]+$/, "", value)
      gsub(/^[ \t]+|[ \t]+$/, "", unit)

      if (value ~ /^-?[0-9]+(\.[0-9]+)?$/ &&
          (unit == "degrees C" || unit == "RPM")) {
        gsub(/\\/, "\\\\", name)
        gsub(/"/, "\\\"", name)
        printf "strawhats_ipmi_sensor_value{sensor=\"%s\",unit=\"%s\"} %s\n", name, unit, value
      }
    }
  '

  echo '# HELP strawhats_ipmi_collection_timestamp_seconds Last successful IPMI collection time'
  echo '# TYPE strawhats_ipmi_collection_timestamp_seconds gauge'
  printf 'strawhats_ipmi_collection_timestamp_seconds %s\n' "$(date +%s)"
} > "$TMP"

chmod 644 "$TMP"
mv -f "$TMP" "$DIR/ipmi.prom"
