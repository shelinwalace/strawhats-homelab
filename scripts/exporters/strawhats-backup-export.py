#!/usr/bin/env python3
"""STRAWHATS backup exporter.

Reads backup state from Proxmox Backup Server (via the same restricted token
Proxmox uses) and from Proxmox itself, and writes Prometheus metrics to the
Node Exporter textfile collector. Read-only. Runs every 5 minutes from
strawhats-backup-export.timer.
"""
import json
import os
import re
import socket
import subprocess
import tempfile
import time

OUT = "/var/lib/node_exporter/textfile_collector/backup.prom"
STORAGE_ID = "pbs-ssd"
HOST_BACKUP_UNIT = "strawhats-host-backup.service"
NODE = socket.gethostname()

metrics = {}      # name -> (help, [(labels_dict, value)])
ok = 1


def add(metric, help_text, value, **labels):
    metrics.setdefault(metric, (help_text, []))[1].append((labels, value))


def esc(v):
    return str(v).replace("\\", "\\\\").replace("\n", " ").replace('"', '\\"')


def run(cmd, env=None):
    return subprocess.run(cmd, capture_output=True, text=True, check=True,
                          env=env, timeout=120).stdout


def storage_cfg(storage_id):
    """Return the key/value block of one storage from /etc/pve/storage.cfg."""
    cfg, cur = {}, None
    with open("/etc/pve/storage.cfg") as f:
        for line in f:
            m = re.match(r"^(\w+):\s+(\S+)", line)
            if m:
                cur = m.group(2)
                continue
            if cur == storage_id and line.strip():
                k, _, v = line.strip().partition(" ")
                cfg[k] = v.strip()
    return cfg


# ---------- 1. Snapshots in PBS (per guest / host) ----------
try:
    cfg = storage_cfg(STORAGE_ID)
    env = dict(os.environ)
    env["PBS_REPOSITORY"] = f"{cfg['username']}@{cfg['server']}:{cfg['datastore']}"
    with open(f"/etc/pve/priv/storage/{STORAGE_ID}.pw") as f:
        env["PBS_PASSWORD"] = f.read().strip()
    if cfg.get("fingerprint"):
        env["PBS_FINGERPRINT"] = cfg["fingerprint"]

    snaps = json.loads(run(["proxmox-backup-client", "snapshot", "list",
                            "--output-format", "json"], env=env))
    groups = {}
    for s in snaps:
        groups.setdefault((s["backup-type"], str(s["backup-id"])), []).append(s)

    for (btype, bid), items in sorted(groups.items()):
        items.sort(key=lambda s: s["backup-time"])
        last = items[-1]
        name = (last.get("comment") or "").strip()
        if btype == "host":
            name = name or f"{bid}-host"
        name = name or f"{btype}/{bid}"
        lbl = dict(type=btype, id=bid, name=name)

        add("strawhats_backup_last_timestamp_seconds",
            "Time of the newest backup snapshot in PBS (unix seconds).",
            last["backup-time"], **lbl)
        add("strawhats_backup_snapshot_count",
            "Number of restore points kept in PBS for this guest/host.",
            len(items), **lbl)
        if last.get("size") is not None:
            add("strawhats_backup_last_size_bytes",
                "Logical size of the newest backup snapshot.",
                last["size"], **lbl)
        vstate = (last.get("verification") or {}).get("state")
        add("strawhats_backup_last_verify_state",
            "Verify state of the newest snapshot: 1=ok, 0=not verified yet, -1=failed.",
            1 if vstate == "ok" else (-1 if vstate == "failed" else 0), **lbl)
        failed_any = any((s.get("verification") or {}).get("state") == "failed" for s in items)
        add("strawhats_backup_failed_verify_any",
            "1 if any kept snapshot of this group failed verification.",
            1 if failed_any else 0, **lbl)
except Exception as e:  # keep exporting the rest
    ok = 0
    print(f"snapshot list failed: {e}")

# ---------- 2. Datastore capacity (as Proxmox sees it) ----------
try:
    st = json.loads(run(["pvesh", "get", f"/nodes/{NODE}/storage/{STORAGE_ID}/status",
                         "--output-format", "json"]))
    for key in ("total", "used", "avail"):
        add(f"strawhats_backup_datastore_{key}_bytes",
            f"PBS datastore {key} bytes as reported to Proxmox.",
            st.get(key, 0), storage=STORAGE_ID)
    add("strawhats_backup_datastore_active",
        "1 if Proxmox can reach the PBS storage.",
        1 if st.get("active") else 0, storage=STORAGE_ID)
except Exception as e:
    ok = 0
    add("strawhats_backup_datastore_active", "1 if Proxmox can reach the PBS storage.",
        0, storage=STORAGE_ID)
    print(f"storage status failed: {e}")

# ---------- 3. Last Proxmox backup (vzdump) task ----------
try:
    tasks = json.loads(run(["pvesh", "get", f"/nodes/{NODE}/tasks", "--typefilter", "vzdump",
                            "--limit", "10", "--output-format", "json"]))
    done = [t for t in tasks if t.get("endtime")]
    if done:
        t = max(done, key=lambda t: t["starttime"])
        status = str(t.get("status", ""))
        add("strawhats_backup_job_last_success",
            "Last vzdump task result: 1=OK, 0.5=finished with warnings, 0=failed.",
            1 if status == "OK" else (0.5 if status.startswith("WARNINGS") else 0))
        add("strawhats_backup_job_last_start_timestamp_seconds",
            "Start time of the last vzdump task.", t["starttime"])
        add("strawhats_backup_job_last_duration_seconds",
            "Duration of the last vzdump task.", t["endtime"] - t["starttime"])
except Exception as e:
    ok = 0
    print(f"task list failed: {e}")

# ---------- 4. Host configuration backup service ----------
try:
    result = run(["systemctl", "show", HOST_BACKUP_UNIT, "-p", "Result", "--value"]).strip()
    add("strawhats_backup_host_service_success",
        "1 if the last host-config backup service run succeeded.",
        1 if result == "success" else 0, unit=HOST_BACKUP_UNIT)
except Exception as e:
    ok = 0
    print(f"systemctl show failed: {e}")

# ---------- 5. Off-site copy (PBS datastore b2-offsite -> Backblaze B2) ----------
# Same restricted token; needs DatastoreAudit on /datastore/b2-offsite (list only, no data access).
OFFSITE_STORE = "b2-offsite"
try:
    env5 = dict(env)
    env5["PBS_REPOSITORY"] = f"{cfg['username']}@{cfg['server']}:{OFFSITE_STORE}"
    osnaps = json.loads(run(["proxmox-backup-client", "snapshot", "list",
                             "--output-format", "json"], env=env5))
    ogroups = {}
    for s in osnaps:
        ogroups.setdefault((s["backup-type"], str(s["backup-id"])), []).append(s)
    unencrypted = 0
    for (btype, bid), items in sorted(ogroups.items()):
        items.sort(key=lambda s: s["backup-time"])
        last = items[-1]
        name = (last.get("comment") or "").strip()
        if btype == "host":
            name = name or f"{bid}-host"
        name = name or f"{btype}/{bid}"
        lbl = dict(type=btype, id=bid, name=name, store=OFFSITE_STORE)
        add("strawhats_offsite_last_timestamp_seconds",
            "Backup time of the newest snapshot in the off-site datastore (unix seconds).",
            last["backup-time"], **lbl)
        add("strawhats_offsite_snapshot_count",
            "Number of restore points kept off-site for this guest/host.", len(items), **lbl)
        vstate = (last.get("verification") or {}).get("state")
        add("strawhats_offsite_last_verify_state",
            "Verify state of the newest off-site snapshot: 1=ok, 0=not verified yet, -1=failed.",
            1 if vstate == "ok" else (-1 if vstate == "failed" else 0), **lbl)
        for s in items:
            modes = {f.get("crypt-mode") for f in s.get("files", []) if f.get("filename", "").endswith((".didx", ".fidx"))}
            if "none" in modes:
                unencrypted += 1
    add("strawhats_offsite_unencrypted_snapshots",
        "Snapshots in the off-site datastore containing unencrypted archives (must be 0).",
        unencrypted, store=OFFSITE_STORE)
    add("strawhats_offsite_list_success", "1 if the off-site datastore could be listed.", 1, store=OFFSITE_STORE)
except Exception as e:
    add("strawhats_offsite_list_success", "1 if the off-site datastore could be listed.", 0, store=OFFSITE_STORE)
    print(f"off-site snapshot list failed: {e}")

# ---------- 6. PBS job results (prune / GC / verify / sync) via the guest agent ----------
# The restricted backup token can't see PBS's own jobs (they run as root@pam), so ask
# PBS directly through VM 105's QEMU guest agent. Read-only API GETs; no token involved.
PBS_VMID = "105"


def pbs_api(path):
    r = json.loads(run(["qm", "guest", "exec", PBS_VMID, "--timeout", "30", "--",
                        "proxmox-backup-debug", "api", "get", path, "--output-format", "json"]))
    if r.get("exitcode") != 0:
        raise RuntimeError((r.get("err-data") or "").strip() or f"exit {r.get('exitcode')}")
    return json.loads(r.get("out-data") or "[]")


try:
    for task, path in (("prune", "/admin/prune"), ("gc", "/admin/gc"),
                       ("verify", "/admin/verify"), ("sync", "/admin/sync")):
        for j in pbs_api(path):
            lbl = dict(task=task, store=j.get("store", "?"), schedule=j.get("schedule", ""))
            if j.get("next-run"):
                add("strawhats_pbs_job_next_run_timestamp_seconds",
                    "Next scheduled run of this PBS job (unix seconds).", j["next-run"], **lbl)
            if j.get("last-run-endtime"):
                add("strawhats_pbs_job_last_run_timestamp_seconds",
                    "When the last run of this PBS job finished (unix seconds).", j["last-run-endtime"], **lbl)
                add("strawhats_pbs_job_last_success",
                    "1 if the last run of this PBS job finished OK, 0 if it failed.",
                    1 if j.get("last-run-state") == "OK" else 0, **lbl)
            if task == "gc":
                for key in ("removed-bytes", "pending-bytes", "disk-bytes"):
                    add(f"strawhats_pbs_gc_{key.replace('-', '_')}",
                        f"Garbage collection {key.replace('-', ' ')} from the last run.",
                        j.get(key, 0), store=lbl["store"])
    add("strawhats_pbs_jobs_read_success", "1 if PBS job status could be read via the guest agent.", 1)
except Exception as e:
    add("strawhats_pbs_jobs_read_success", "1 if PBS job status could be read via the guest agent.", 0)
    print(f"PBS job status failed: {e}")

# ---------- write atomically ----------
add("strawhats_backup_exporter_success", "1 if every backup data source was read successfully.", ok)
add("strawhats_backup_exporter_timestamp_seconds", "When this file was written.", int(time.time()))

lines = []
for name, (help_text, samples) in metrics.items():
    lines.append(f"# HELP {name} {help_text}")
    lines.append(f"# TYPE {name} gauge")
    for labels, value in samples:
        lab = ",".join(f'{k}="{esc(v)}"' for k, v in labels.items())
        lines.append(f"{name}{{{lab}}} {value}" if lab else f"{name} {value}")

d = os.path.dirname(OUT)
fd, tmp = tempfile.mkstemp(dir=d, prefix=".backup.prom.")
with os.fdopen(fd, "w") as f:
    f.write("\n".join(lines) + "\n")
os.chmod(tmp, 0o644)
os.replace(tmp, OUT)
