#!/usr/bin/env python3
"""STRAWHATS SATA SSD SMART exporter -> node_exporter textfile collector.

Reads every SATA disk (the BX500 boot SSD and the MX500 PBS disk) with
`smartctl --json` and writes sata.prom atomically. Runs every 5 minutes from
strawhats-sata-export.timer. Read-only: it never changes a disk setting.

  --dry-run   print the metrics instead of writing the file
"""
import json, os, subprocess, sys, tempfile, time

OUT_DIR = "/var/lib/node_exporter/textfile_collector"
OUT = os.path.join(OUT_DIR, "sata.prom")
ROLES = {"CT500BX500SSD1": "boot", "CT500MX500SSD1": "pbs-backup"}

# SMART attribute id -> (metric name, use normalised VALUE instead of raw)
ATTRS = {
    5:   ("reallocated_sectors_total", False),
    183: ("runtime_bad_blocks_total", False),
    187: ("reported_uncorrectable_total", False),
    197: ("pending_sectors", False),
    198: ("offline_uncorrectable_sectors", False),
    199: ("crc_errors_total", False),
    202: ("lifetime_remaining_percent", True),   # Crucial: normalised value = % life left
}
HELP = {
    "scrape_success": "1 if smartctl could read the disk",
    "smart_passed": "1 if the drive's own SMART overall health test passed",
    "temperature_celsius": "Current drive temperature",
    "power_on_hours": "Hours the drive has been powered on",
    "host_written_bytes_total": "Bytes written by the host (attribute 246 x 512)",
    "reallocated_sectors_total": "Reallocated sectors (attribute 5)",
    "runtime_bad_blocks_total": "Bad blocks found at runtime and replaced (attribute 183)",
    "reported_uncorrectable_total": "Uncorrectable errors reported to the host (attribute 187)",
    "pending_sectors": "Sectors waiting to be remapped (attribute 197)",
    "offline_uncorrectable_sectors": "Sectors unreadable in offline scan (attribute 198)",
    "crc_errors_total": "SATA link CRC errors, usually a cable (attribute 199)",
    "lifetime_remaining_percent": "Rated life left, percent (attribute 202 normalised value)",
}


def sata_disks():
    out = subprocess.run(["lsblk", "-d", "-J", "-o", "NAME,TRAN,MODEL,SERIAL"],
                         capture_output=True, text=True, check=True).stdout
    for d in json.loads(out)["blockdevices"]:
        if (d.get("tran") or "").lower() == "sata":
            yield d["name"], (d.get("model") or "").strip(), (d.get("serial") or "").strip()


def read_disk(dev):
    r = subprocess.run(["smartctl", "--json", "-H", "-A", "-i", f"/dev/{dev}"],
                       capture_output=True, text=True, timeout=60)
    data = json.loads(r.stdout)
    # smartctl's exit code is a bit mask; bits 0-1 mean it could not read the disk at all
    if r.returncode & 0b11:
        raise RuntimeError(f"smartctl exit {r.returncode}")
    return data


def esc(v):
    return str(v).replace("\\", "\\\\").replace('"', '\\"')


def main():
    series = {}   # metric -> list of (labels, value)
    def add(metric, labels, value):
        series.setdefault(metric, []).append((labels, value))

    for dev, model, serial in sata_disks():
        labels = f'device="{esc(dev)}",model="{esc(model)}",serial="{esc(serial)}",role="{esc(ROLES.get(model, "other"))}"'
        try:
            data = read_disk(dev)
        except Exception as e:
            print(f"{dev}: {e}", file=sys.stderr)
            add("scrape_success", labels, 0)
            continue
        add("scrape_success", labels, 1)
        add("smart_passed", labels, 1 if data.get("smart_status", {}).get("passed") else 0)
        if "temperature" in data:
            add("temperature_celsius", labels, data["temperature"].get("current", 0))
        if "power_on_time" in data:
            add("power_on_hours", labels, data["power_on_time"].get("hours", 0))
        table = {a["id"]: a for a in data.get("ata_smart_attributes", {}).get("table", [])}
        for aid, (name, normalised) in ATTRS.items():
            if aid in table:
                a = table[aid]
                add(name, labels, a["value"] if normalised else a["raw"]["value"])
        if 246 in table:
            add("host_written_bytes_total", labels, table[246]["raw"]["value"] * 512)

    lines = []
    for metric, rows in series.items():
        full = f"strawhats_sata_{metric}"
        kind = "counter" if metric.endswith("_total") else "gauge"
        lines += [f"# HELP {full} {HELP[metric]}", f"# TYPE {full} {kind}"]
        lines += [f"{full}{{{l}}} {v}" for l, v in rows]
    lines += ["# HELP strawhats_sata_export_timestamp_seconds When this file was written",
              "# TYPE strawhats_sata_export_timestamp_seconds gauge",
              f"strawhats_sata_export_timestamp_seconds {int(time.time())}"]
    text = "\n".join(lines) + "\n"

    if "--dry-run" in sys.argv:
        print(text, end="")
        return
    fd, tmp = tempfile.mkstemp(dir=OUT_DIR, prefix=".sata.", suffix=".tmp")
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chmod(tmp, 0o644)
    os.replace(tmp, OUT)   # atomic: node_exporter never sees a half-written file


if __name__ == "__main__":
    main()
