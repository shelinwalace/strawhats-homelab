#!/usr/bin/env python3
import json
import os
import subprocess
import tempfile
import time

DIRECTORY = "/var/lib/node_exporter/textfile_collector"
OUTPUT = f"{DIRECTORY}/nvme.prom"

FIELDS = {
    "temperature": "temperature_celsius",
    "available_spare": "available_spare_percent",
    "percentage_used": "percentage_used",
    "critical_warning": "critical_warning",
    "media_errors": "media_errors_total",
    "num_err_log_entries": "error_log_entries_total",
    "warning_temp_time": "warning_temperature_minutes_total",
    "critical_comp_time": "critical_temperature_minutes_total",
}

lines = []
success = True

for device in ("nvme0n1", "nvme1n1"):
    try:
        result = subprocess.run(
            ["smartctl", "-Aj", f"/dev/{device}"],
            capture_output=True,
            text=True,
            timeout=30,
        )

        # smartctl can return nonzero for reported SMART problems.
        # Parse the JSON instead of treating every nonzero exit as failure.
        data = json.loads(result.stdout)
        info = data["nvme_smart_health_information_log"]

        for source, metric in FIELDS.items():
            value = info[source]
            lines.append(
                f'strawhats_nvme_{metric}{{device="{device}"}} {value}'
            )

        for index, temperature in enumerate(
            info.get("temperature_sensors", []), start=1
        ):
            lines.append(
                f'strawhats_nvme_sensor_temperature_celsius'
                f'{{device="{device}",sensor="{index}"}} {temperature}'
            )

        lines.append(
            f'strawhats_nvme_scrape_success{{device="{device}"}} 1'
        )

    except (OSError, ValueError, KeyError, TypeError,
            subprocess.TimeoutExpired):
        success = False
        lines.append(
            f'strawhats_nvme_scrape_success{{device="{device}"}} 0'
        )

lines.append(f"strawhats_nvme_export_timestamp_seconds {int(time.time())}")

os.makedirs(DIRECTORY, exist_ok=True)
fd, temporary = tempfile.mkstemp(prefix=".nvme-", dir=DIRECTORY)

try:
    with os.fdopen(fd, "w") as file:
        file.write("\n".join(lines) + "\n")
    os.chmod(temporary, 0o644)
    os.replace(temporary, OUTPUT)
finally:
    if os.path.exists(temporary):
        os.unlink(temporary)

if not success:
    raise SystemExit(1)
