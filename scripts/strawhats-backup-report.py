#!/usr/bin/env python3
"""STRAWHATS morning backup report -> ntfy.

Reads the backup metrics Prometheus already has (strawhats-backup-export.py on the host)
and sends ONE phone notification: quiet if everything is fine, high priority if not.

Runs on VM 100 from strawhats-backup-report.timer (08:30, after the 08:00 B2 prune).
ntfy credentials come from the alertmanager-ntfy bridge.env, handed over by systemd
LoadCredential (never read directly, never printed).

  --dry-run   print the message instead of sending it
"""
import json, os, sys, time, datetime, urllib.parse, urllib.request, base64

PROM = "http://127.0.0.1:9090/api/v1/query"
NTFY = "http://192.168.0.101:8085"
TOPIC = "strawhats-alerts"
J = '{job="strawhats"}'
BACKUP_MAX_H, OFFSITE_MAX_H = 26, 32

def q(expr):
    url = PROM + "?" + urllib.parse.urlencode({"query": expr})
    with urllib.request.urlopen(url, timeout=10) as r:
        data = json.load(r)
    return [(s["metric"], float(s["value"][1])) for s in data["data"]["result"]]

def one(expr, default=None):
    r = q(expr)
    return r[0][1] if r else default

def gib(b): return f"{b / 1024**3:.1f} GiB"

def build():
    now, problems, lines = time.time(), [], []
    def line(ok, text):
        lines.append(("✅ " if ok else "⚠️ ") + text)
        if not ok: problems.append(text)

    job = one(f"strawhats_backup_job_last_success{J}")
    dur = one(f"strawhats_backup_job_last_duration_seconds{J}", 0)
    started = one(f"strawhats_backup_job_last_start_timestamp_seconds{J}")
    when = datetime.datetime.fromtimestamp(started).strftime("%H:%M") if started else "?"
    word = {1.0: "SUCCESS", 0.5: "WARNINGS", 0.0: "FAILED"}.get(job, "NO DATA")
    line(job == 1.0, f"Nightly job: {word} (started {when}, {dur:.0f} s)")

    host = one(f"strawhats_backup_host_service_success{J}")
    line(host == 1.0, f"Host config backup: {'SUCCESS' if host == 1.0 else 'FAILED' if host == 0 else 'NO DATA'}")

    ages = {m.get("name", "?"): (now - v) / 3600 for m, v in q(f"strawhats_backup_last_timestamp_seconds{J}")}
    old = [f"{n} {h:.0f}h" for n, h in ages.items() if h > BACKUP_MAX_H]
    line(bool(ages) and not old, f"PBS ssd-store: {len(ages) - len(old)}/{len(ages)} fresh" + (f" — OLD: {', '.join(old)}" if old else ""))

    ver = {m.get("name", "?"): v for m, v in q(f"strawhats_backup_last_verify_state{J}")}
    bad = [n for n, v in ver.items() if v < 1]
    line(bool(ver) and not bad, f"Verify: {len(ver) - len(bad)}/{len(ver)} verified" + (f" — not yet: {', '.join(bad)}" if bad else ""))

    used = one(f"strawhats_backup_datastore_used_bytes{J}", 0)
    total = one(f"strawhats_backup_datastore_total_bytes{J}", 0)
    pct = 100 * used / total if total else 0
    avail = one(f"strawhats_backup_datastore_avail_bytes{J}", total - used)
    pts = one(f"sum(strawhats_backup_snapshot_count{J})", 0)
    line(total > 0 and pct < 80, f"Datastore: {pct:.1f}% used, {gib(one(f"strawhats_backup_datastore_avail_bytes{J}", total - used))} free, {pts:.0f} restore points")

    reach = one(f"strawhats_offsite_list_success{J}")
    oages = {m.get("name", "?"): (now - v) / 3600 for m, v in q(f"strawhats_offsite_last_timestamp_seconds{J}")}
    oold = [f"{n} {h:.0f}h" for n, h in oages.items() if h > OFFSITE_MAX_H]
    opts = one(f"sum(strawhats_offsite_snapshot_count{J})", 0)
    line(reach == 1.0 and bool(oages) and not oold,
         f"Off-site B2: {len(oages) - len(oold)}/{len(oages)} synced, {opts:.0f} copies" + (f" — OLD: {', '.join(oold)}" if oold else "") + ("" if reach == 1.0 else " — B2 UNREACHABLE"))

    unenc = one(f"strawhats_offsite_unencrypted_snapshots{J}", 0)
    over = one(f"min(strawhats_offsite_last_verify_state{J})")
    line(unenc == 0 and over != -1, f"B2 encryption: {'all encrypted' if unenc == 0 else f'{unenc:.0f} UNENCRYPTED'}, verify {'OK' if over == 1 else 'pending' if over == 0 else 'FAILED' if over == -1 else '?'}")

    # PBS's own jobs: prune, GC, verify, sync. "Overdue" = scheduled time passed 2 h ago without a run.
    readok = one(f"strawhats_pbs_jobs_read_success{J}")
    last = {(m.get("task"), m.get("store")): v for m, v in q(f"strawhats_pbs_job_last_success{J}")}
    nxt = {(m.get("task"), m.get("store")): v for m, v in q(f"strawhats_pbs_job_next_run_timestamp_seconds{J}")}
    bad_jobs = [f"{t} {s} FAILED" for (t, s), v in last.items() if v == 0]
    bad_jobs += [f"{t} {s} OVERDUE" for (t, s), n in nxt.items() if now > n + 7200]
    never = [f"{t} {s}" for (t, s) in nxt if (t, s) not in last]
    freed = one('strawhats_pbs_gc_removed_bytes{job="strawhats",store="ssd-store"}', 0)
    pending = one('strawhats_pbs_gc_pending_bytes{job="strawhats",store="ssd-store"}', 0)
    line(readok == 1.0 and bool(nxt) and not bad_jobs,
         f"PBS jobs: {len(nxt) - len(bad_jobs)}/{len(nxt)} OK (prune, GC, verify, sync); GC freed {gib(freed)}, {gib(pending)} pending"
         + (f" — {', '.join(bad_jobs)}" if bad_jobs else "")
         + (f" — not run yet: {', '.join(never)}" if never else "")
         + ("" if readok == 1.0 else " — PBS JOB STATUS UNREADABLE"))

    exp = one(f"strawhats_backup_exporter_success{J}")
    if exp != 1.0: line(False, "Backup exporter is degraded: these numbers may be stale")

    day = datetime.datetime.now().strftime("%a %d %b")
    if problems:
        title, prio, tags = f"STRAWHATS backups: {len(problems)} problem(s), {day}", "high", "warning"
    else:
        title, prio, tags = f"STRAWHATS backups all good, {day}", "low", "white_check_mark,floppy_disk"
    return title, prio, tags, "\n".join(lines)

def creds():
    d = os.environ.get("CREDENTIALS_DIRECTORY")
    if not d: sys.exit("no credentials (run via systemd, or use --dry-run)")
    kv = {}
    for raw in open(os.path.join(d, "ntfy-env")):
        if "=" in raw and not raw.lstrip().startswith("#"):
            k, v = raw.strip().split("=", 1)
            kv[k.strip()] = v.strip().strip("\"'")
    user = next((v for k, v in kv.items() if "USER" in k.upper()), None)
    pw = next((v for k, v in kv.items() if "PASS" in k.upper()), None)
    if not (user and pw): sys.exit("bridge.env has no *USER*/*PASS* keys")
    return user, pw

def send(title, prio, tags, body):
    user, pw = creds()
    url = f"{NTFY}/{TOPIC}?" + urllib.parse.urlencode({"title": title, "priority": prio, "tags": tags})
    req = urllib.request.Request(url, data=body.encode(), method="POST")
    req.add_header("Authorization", "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode())
    with urllib.request.urlopen(req, timeout=10) as r:
        r.read()

if __name__ == "__main__":
    try:
        msg = build()
    except Exception as e:
        msg = ("STRAWHATS backup report FAILED", "high", "x", f"Could not read Prometheus: {e}")
    if "--dry-run" in sys.argv:
        print(f"[{msg[1]}] {msg[0]}\n{msg[3]}")
    else:
        send(*msg)
        print("sent:", msg[0])
