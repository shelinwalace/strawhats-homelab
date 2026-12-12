#!/usr/bin/env python3
"""STRAWHATS SECURITY COMMAND: read-only security page backed by Prometheus.

Python standard library only. Serves security.html and /api/state.
Run with --demo to use built-in sample data (no Prometheus needed).
"""
import hmac, json, os, re, secrets, sys, threading, time, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = json.load(open(os.path.join(HERE, "config.json")))
DEMO = "--demo" in sys.argv
STATE = {"model": None, "error": "starting", "updated": 0}
LAST_RAW = {}
LOCK = threading.Lock()
STATE_DIR = os.environ.get("STATE_DIRECTORY") or os.path.join(HERE, "state")
STATE_FILE = os.path.join(STATE_DIR, "state.json")
ACKS = set()
SCORE_HISTORY = []   # [[epoch, score], ...] hourly, 30 days
EVENTS = []          # newest first: {"t": epoch, "level": ok|info|warn|bad, "kind": str, "msg": str}
PREV = {}

Q = {
    "fw": "strawhats_sec_firewall_active",
    "upd": "strawhats_sec_updates_pending",
    "sec": "strawhats_sec_security_updates",
    "port": "strawhats_sec_listen_port",
    "chk": "strawhats_sec_guest_check_ok",
    "running": "strawhats_sec_guest_running",
    "pkg": "strawhats_sec_pending_pkg",
    "drops24": "sum by (guest) (increase(strawhats_sec_fw_drops_total[24h]))",
    "ts": "strawhats_sec_tailscale_peer",
    "exp_ts": "max(strawhats_sec_exporter_timestamp_seconds)",
    "guest_up": 'pve_up{id=~"qemu/.*|lxc/.*"}',
    "firing": 'ALERTS{alertstate="firing",alertname!="Watchdog"}',
    "since": 'ALERTS_FOR_STATE{alertname!="Watchdog"}',
    "backup_ok": "max(strawhats_backup_job_last_success)",
    "backup_ts": "max(strawhats_backup_last_timestamp_seconds)",
    "verify_bad": "max(strawhats_backup_failed_verify_any)",
    "offsite_ts": "max(strawhats_offsite_last_timestamp_seconds)",
    "snapshots": "sum(strawhats_backup_snapshot_count)",
    "cert_days": "(min(traefik_tls_certs_not_after) - time()) / 86400",
    "traefik_up": 'max(up{job="traefik"})',
    "authelia_up": 'max(up{job="authelia"})',
    "zfs_ok": "min(strawhats_zpool_healthy)",
    "login_ok_24h": 'sum(increase(authelia_authn{success="true"}[24h])) or vector(0)',
    "login_bad_24h": 'sum(increase(authelia_authn{success="false"}[24h])) or vector(0)',
    "login_bad_7d": 'sum(increase(authelia_authn{success="false"}[7d])) or vector(0)',
}
STREAK_Q = "min_over_time(strawhats_backup_job_last_success[1d])"
TREND_Q = {
    "sec_updates_7d": ("sum(strawhats_sec_security_updates)", 168, 3600),
    "drops_24h": ("sum(increase(strawhats_sec_fw_drops_total[1h]))", 24, 3600),
    "logins_ok_24h": ('sum(increase(authelia_authn{success="true"}[1h]))', 24, 3600),
    "logins_bad_24h": ('sum(increase(authelia_authn{success="false"}[1h]))', 24, 3600),
}
TRENDS = {"data": {}, "time": 0}


def prom(query):
    url = f"{CFG['prometheus_url']}/api/v1/query?" + urllib.parse.urlencode({"query": query})
    with urllib.request.urlopen(url, timeout=8) as r:
        body = json.load(r)
    if body.get("status") != "success":
        raise RuntimeError(body.get("error", "prometheus error"))
    return body["data"]["result"]


def prom_range(query, hours, step):
    end = time.time()
    url = f"{CFG['prometheus_url']}/api/v1/query_range?" + urllib.parse.urlencode(
        {"query": query, "start": end - hours * 3600, "end": end, "step": step})
    with urllib.request.urlopen(url, timeout=10) as r:
        body = json.load(r)
    res = body.get("data", {}).get("result", [])
    return [float(v) for _, v in res[0]["values"]] if res else []


def scalar(res):
    try:
        return float(res[0]["value"][1])
    except Exception:
        return None


def fetch():
    raw = {}
    for k, q in Q.items():
        try:
            raw[k] = prom(q)
        except Exception:
            raw[k] = None
    if time.time() - TRENDS["time"] > 300:
        t = {}
        for k, (q, hrs, step) in TREND_Q.items():
            try: t[k] = prom_range(q, hrs, step)
            except Exception: t[k] = []
        TRENDS.update(data=t, time=time.time())
    try:
        raw["streak"] = prom_range(STREAK_Q, 24 * 60, 86400)
    except Exception:
        raw["streak"] = []
    return raw


# ------------------------------------------------------------------ demo data (shaped like the lab)
T0 = time.time()
NAMES_DEMO = {"100": "monitoring", "102": "immich", "103": "wikijs", "104": "docs-automation", "105": "pbs", "106": "edge"}


def demo_raw():
    now = T0
    def v(labels, val):
        return {"metric": labels, "value": [now, str(val)]}
    ids = ["host", "100", "102", "103", "104", "105", "106"]
    upd = {"host": 43, "100": 34, "102": 32, "103": 66, "104": 64, "105": 21, "106": 0}
    sec = {"host": 30, "100": 9, "102": 9, "103": 40, "104": 42, "105": 19, "106": 0}
    ports = {"host": [22, 111, 139, 445, 2049, 3128, 8006, 9100, 34779, 40369], "100": [22, 3000, 3100, 8085],
             "102": [22, 111, 2283], "103": [80, 443], "104": [8443], "105": [22, 111, 8007], "106": [80, 443, 8082]}
    pv = [{"metric": {"id": f"{'lxc' if i in ('103','104','106') else 'qemu'}/{i}"}, "value": [now, "1"]} for i in ids[1:]]
    ts = [("strawhats", "linux", 1), ("edgerouter-x-sfp-6-port", "linux", 1), ("iphone-15-pro-max", "iOS", 1),
          ("luffy-14na", "windows", 1), ("shelins-macbook-pro", "macOS", 0), ("strawhats-india", "linux", 0)]
    return {
        "fw": [v({"guest": i}, 1) for i in ids] + [v({"guest": "107"}, 0)], "upd": [v({"guest": i}, upd[i]) for i in ids] + [v({"guest": "107"}, 5)],
        "sec": [v({"guest": i}, sec[i]) for i in ids],
        "port": [v({"guest": i, "port": str(p)}, 1) for i in ids for p in ports[i]] + [v({"guest": "107", "port": p}, 1) for p in ("22", "11434", "8080")],
        "chk": [v({"guest": i}, 1) for i in ids] + [v({"guest": "107", "name": "ai-ollama", "type": "qemu"}, 1)],
        "running": [v({"guest": i, "name": NAMES_DEMO.get(i, i), "type": "lxc" if i in ("103", "104", "106") else "qemu"}, 1) for i in ids[1:]]
                   + [v({"guest": "107", "name": "ai-ollama", "type": "qemu"}, 1), v({"guest": "101", "name": "old-k8s", "type": "qemu"}, 0)],
        "ts": [v({"name": n, "os": o}, on) for n, o, on in ts],
        "exp_ts": [v({}, now - 120)], "guest_up": pv, "firing": [], "since": [],
        "backup_ok": [v({}, 1)], "backup_ts": [v({}, now - 9500)], "verify_bad": [v({}, 0)],
        "offsite_ts": [v({}, now - 20000)], "snapshots": [v({}, 54)], "cert_days": [v({}, 84.6)],
        "traefik_up": [v({}, 1)], "authelia_up": [v({}, 1)], "zfs_ok": [v({}, 1)],
        "login_ok_24h": [v({}, 3)], "login_bad_24h": [v({}, 0)], "login_bad_7d": [v({}, 0)],
        "streak": [1.0] * 14,
        "pkg": [v({"guest": "103", "pkg": p}, 1) for p in ("libssl3t64", "openssl", "libc6", "nodejs", "curl")] + [v({"guest": "105", "pkg": p}, 1) for p in ("proxmox-backup-server", "libssl3t64", "zfsutils-linux")],
        "drops24": [v({"guest": "102"}, 4), v({"guest": "105"}, 23), v({"guest": "100"}, 11)],
    }


# ------------------------------------------------------------------ build the model the page draws
def by_guest(res):
    out = {}
    for r in res or []:
        g = r["metric"].get("guest")
        if g is not None:
            out[g] = float(r["value"][1])
    return out


def add_event(level, kind, msg, t=None):
    EVENTS.insert(0, {"t": t or time.time(), "level": level, "kind": kind, "msg": msg})
    EVENTS.sort(key=lambda e: -e["t"])
    del EVENTS[60:]


def load_state():
    try:
        d = json.load(open(STATE_FILE))
        EVENTS[:] = d.get("events", [])[:60]
        ACKS.update(d.get("acks", []))
        SCORE_HISTORY[:] = d.get("score_history", [])[-720:]
        if d.get("inventory"):
            INVENTORY.update(data=d["inventory"], time=d.get("inventory_time", 0))
    except Exception:
        pass


def load_audit():
    try:
        lines = open(os.path.join(STATE_DIR, "audit.log")).read().splitlines()[-100:]
        AUDIT[:] = [json.loads(l) for l in reversed(lines)]
    except Exception:
        pass


def save_state():
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"events": EVENTS[:60], "acks": sorted(ACKS), "score_history": SCORE_HISTORY[-720:],
                       "inventory": INVENTORY.get("data"), "inventory_time": INVENTORY.get("time", 0)}, f)
        os.replace(tmp, STATE_FILE)
    except Exception:
        pass


CHECK_INFO = {
    "Zero open ports": ("Nothing on the internet can start a connection into your house. Every remote path (Tailscale, Cloudflare Tunnel) is an outbound connection.",
                        "Keep the Sky hub with no port forwards and no DMZ. Phase 2 adds an outside scan that proves it daily."),
    "Guest firewalls": ("Each guest only accepts its own service ports, from the machines that need them (KI-29).",
                        "If one is off: VM 100 -> sudo systemctl restart vm100-firewall. Others, on the host -> /root/fw-deploy.sh test, then check, then keep."),
    "2FA + SSO": ("Every *.lab page needs password + TOTP through Authelia before the app even sees you.",
                  "Ticks automatically while Traefik and Authelia are up."),
    "Tailscale ACL": ("Only you (tailnet admin) can reach anything. Anyone invited later gets nothing until a rule is added.",
                      "Tailscale admin console -> Access controls. Manual tick in config.json."),
    "Encrypted off-site": ("A client-side encrypted copy of every backup lives in Backblaze B2, away from the house.",
                           "Ticks automatically while the B2 sync is less than 36 hours old."),
    "Auto security updates": ("AI tools turn a published patch into a working exploit in days, so patches can't wait for 'when I remember'.",
                              "unattended-upgrades (security only) on every guest, weekly check for the host and Docker images. Then set auto_security_updates to true in config.json."),
    "Backups locked (B2)": ("Ransomware deletes backups first. With Object Lock even a stolen B2 key can't delete or change them for N days.",
                            "Backblaze B2 bucket -> enable Object Lock with a retention period, use a key without delete rights. Then set backups_locked to true."),
    "Egress firewall": ("An attacker inside can't download tools, call home or upload your data if guests may only talk out to what they need.",
                        "Outbound allow-lists in each guest firewall (to-do). Then set egress_firewall to true."),
    "Tripwires": ("Fake files, accounts and ports that nothing legitimate ever touches. Automated tools grab everything, so they trip them fast.",
                  "Canary files + honeypot ports that alert ntfy (to-do). Then set tripwires to true."),
    "Host change detect": ("The Proxmox host is the crown. Any unexpected change to its system files or config is the alarm.",
                           "AIDE file-integrity checks with a daily alert (to-do). Then set host_change_detection to true."),
}


def build(raw):
    now = time.time()
    names = CFG["names"]
    fw, upd, sec, chk = by_guest(raw["fw"]), by_guest(raw["upd"]), by_guest(raw["sec"]), by_guest(raw["chk"])
    ports = {}
    for r in raw["port"] or []:
        ports.setdefault(r["metric"]["guest"], []).append(int(r["metric"]["port"]))
    pkgs, drops24 = {}, by_guest(raw.get("drops24"))
    for r in raw.get("pkg") or []:
        pkgs.setdefault(r["metric"]["guest"], []).append(r["metric"]["pkg"])
    up = {}
    for r in raw["guest_up"] or []:
        up[r["metric"].get("id", "").split("/")[-1]] = float(r["value"][1])
    firing = raw["firing"] or []
    alerts_by_guest = {}
    for a in firing:
        m = a["metric"]
        key = next((g for g, n in names.items() if n in (m.get("host"), m.get("instance", "").split(":")[0], m.get("name"))), "host")
        alerts_by_guest[key] = alerts_by_guest.get(key, 0) + 1

    def unexpected(g):
        exp = set(CFG["expected_ports"].get(g, []))
        dyn = CFG["host_dynamic_ports_from"] if g == "host" else 10**9
        return sorted(p for p in ports.get(g, []) if p not in exp and p < dyn)

    # discover guests from the exporter (every VM/LXC on the host), plus anything Proxmox reports
    meta = {}
    for r in raw.get("running") or []:
        m_ = r["metric"]; meta[m_["guest"]] = {"name": m_.get("name", m_["guest"]), "type": m_.get("type", "qemu"), "running": r["value"][1] == "1"}
    for g in set(chk) | set(fw) | set(up):
        if g != "host" and g not in meta:
            meta[g] = {"name": names.get(g, g), "type": "qemu", "running": up.get(g, 1) == 1}
    inv = INVENTORY["data"] or {}
    apps = {}
    for c in (inv.get("health") or {}).get("checks", []):
        apps.setdefault(c["guest"], []).append({"name": c["name"], "ok": c["ok"], "code": c["code"], "ms": c["ms"]})
    guests = []
    for g in sorted(meta, key=lambda x: int(x) if x.isdigit() else 0):
        mt = meta[g]
        reviewed = g in CFG["expected_ports"]
        running = mt["running"] and up.get(g, 1) == 1
        fwok = fw.get(g) == 1
        st, reasons = "ok", []
        if not running:
            st = "off"; reasons.append("stopped")
        else:
            if not reviewed: st = "bad"; reasons.append("NEW GUEST · not reviewed")
            if not fwok: st = "bad"; reasons.append("firewall OFF")
            if chk.get(g, 0) != 1: st = "warn" if st == "ok" else st; reasons.append("check failed (agent?)")
            if reviewed and unexpected(g): st = "bad"; reasons.append("new port " + ",".join(map(str, unexpected(g))))
            if alerts_by_guest.get(g): st = "bad"; reasons.append(f"{alerts_by_guest[g]} alert(s)")
            down = [a["name"] for a in apps.get(g, []) if not a["ok"]]
            if down: st = "bad"; reasons.append("app down: " + ", ".join(down))
            if (sec.get(g) or 0) > 0 and st == "ok": st = "warn"; reasons.append(f"{int(sec[g])} security updates")
        ack_key = f"{g}:updates" if st == "warn" and (sec.get(g) or 0) > 0 else None
        acked = bool(ack_key and ack_key in ACKS)
        kind = "LXC" if mt["type"] == "lxc" else "VM"
        title = CFG["titles"].get(g, f"{kind} {g} {mt['name']}")
        sub = CFG["subtitles"].get(g, "NEW · not reviewed" if not reviewed else mt["name"])
        guests.append({"id": g, "name": mt["name"], "title": title, "sub": sub, "type": mt["type"],
                       "up": running, "fw": fwok, "upd": int(upd.get(g) or 0), "sec": int(sec.get(g) or 0),
                       "ports": sorted(ports.get(g, [])), "unexpected": unexpected(g) if reviewed else sorted(ports.get(g, [])),
                       "reviewed": reviewed, "alerts": alerts_by_guest.get(g, 0), "state": st, "reasons": reasons,
                       "expected": CFG["expected_ports"].get(g), "pkgs": sorted(pkgs.get(g, [])), "apps": apps.get(g, []), "drops24": int(round(drops24.get(g) or 0)),
                       "ack_key": ack_key, "acked": acked, "ip": CFG.get("ips", {}).get(g, ""),
                       "fix": fixes(g, mt["type"], st, reasons, reviewed, fwok, sec.get(g) or 0, unexpected(g) if reviewed else [])})
    host = {"apps": apps.get("host", []), "pkgs": sorted(pkgs.get("host", [])), "fw": fw.get("host") == 1, "upd": int(upd.get("host") or 0), "sec": int(sec.get("host") or 0),
            "unexpected": unexpected("host"), "zfs": scalar(raw["zfs_ok"]) == 1, "alerts": alerts_by_guest.get("host", 0)}

    known = set(CFG["known_tailscale"])
    tail = [{"name": r["metric"].get("name"), "os": r["metric"].get("os"), "online": r["value"][1] == "1",
             "new": r["metric"].get("name") not in known} for r in raw["ts"] or []]
    tail = [t for t in tail if t["name"] != "strawhats"]
    new_devices = sum(1 for t in tail if t["new"])

    backup_ok = scalar(raw["backup_ok"]) == 1
    backup_ts, offsite_ts = scalar(raw["backup_ts"]), scalar(raw["offsite_ts"])
    streak = 0
    for x in reversed(raw.get("streak") or []):
        if x >= 1: streak += 1
        else: break
    sec_total = sum(int(v or 0) for v in sec.values())
    cert = scalar(raw["cert_days"])
    m = dict(CFG["manual_checks"])
    modes = inv.get("modes") or {}
    integ = inv.get("integrity") or {}
    trip = inv.get("tripwires") or {}
    if modes.get("autopatch") == "live": m["auto_security_updates"] = True
    if modes.get("integrity") == "live" and integ.get("baseline"): m["host_change_detection"] = True
    if trip.get("deployed") and HONEY["listening"]: m["tripwires"] = True
    all_fw = host_fw_ok = fw.get("host") == 1
    all_fw = all_fw and all(g["fw"] for g in guests if g["up"])
    sso = scalar(raw["authelia_up"]) == 1 and scalar(raw["traefik_up"]) == 1
    offsite_fresh = offsite_ts is not None and now - offsite_ts < CFG["offsite_max_age_hours"] * 3600
    checklist = [
        {"name": "Zero open ports", "ok": m["zero_open_ports"], "auto": False},
        {"name": "Guest firewalls", "ok": all_fw, "auto": True},
        {"name": "2FA + SSO", "ok": sso, "auto": True},
        {"name": "Tailscale ACL", "ok": m["tailscale_acl"], "auto": False},
        {"name": "Encrypted off-site", "ok": offsite_fresh, "auto": True},
        {"name": "Auto security updates", "ok": m["auto_security_updates"], "auto": False},
        {"name": "Backups locked (B2)", "ok": m["backups_locked"], "auto": False},
        {"name": "Egress firewall", "ok": m["egress_firewall"], "auto": False},
        {"name": "Tripwires", "ok": m["tripwires"], "auto": False},
        {"name": "Host change detect", "ok": m["host_change_detection"], "auto": False},
    ]
    health = [
        {"name": "No firing alerts", "ok": len(firing) == 0},
        {"name": "Backup in last 26 h", "ok": backup_ok and backup_ts is not None and now - backup_ts < CFG["backup_max_age_hours"] * 3600},
        {"name": "No security updates waiting", "ok": sec_total == 0},
        {"name": "Certificate > 14 days", "ok": cert is not None and cert > 14},
    ]
    for c in checklist:
        c["why"], c["how"] = CHECK_INFO.get(c["name"], ("", ""))
        c["points"] = 8
    for hh in health:
        hh["points"] = 5
    score = 8 * sum(1 for c in checklist if c["ok"]) + 5 * sum(1 for h in health if h["ok"])
    if not SCORE_HISTORY or now - SCORE_HISTORY[-1][0] >= 3600:
        SCORE_HISTORY.append([now, score]); del SCORE_HISTORY[:-720]

    lan_unknown = [d for d in ((INVENTORY["data"] or {}).get("network") or {}).get("devices", []) if not d.get("known")]
    recent_trips = [h for h in HONEY["hits"] if now - h["t"] < 86400]
    host_down = [a["name"] for a in host["apps"] if not a["ok"]]
    bad = [g for g in guests if g["state"] == "bad"] or ([1] if not host["fw"] or host["unexpected"] or new_devices or lan_unknown
                                                         or integ.get("changes") or recent_trips or host_down else [])
    overall = "ALERT" if (bad or firing) else ("ATTENTION" if any(g["state"] == "warn" and not g["acked"] for g in guests) or (host["sec"] and "host:updates" not in ACKS) else "LOCKED")
    new_guests = [g for g in guests if not g["reviewed"] and g["up"]]

    exp_ts = scalar(raw["exp_ts"])
    model = {
        "now": now, "overall": overall, "score": score, "checklist": checklist, "health": health,
        "guests": guests, "host": host, "tailscale": tail,
        "counters": {"drops24": int(round(sum(drops24.values()))), "failed_7d": int(round(scalar(raw["login_bad_7d"]) or 0)),
                     "logins_24h": int(round(scalar(raw["login_ok_24h"]) or 0)),
                     "alerts": len(firing), "new_devices": new_devices,
                     "cert_days": cert, "sec_updates": sec_total},
        "backups": {"ok": backup_ok, "last_ts": backup_ts, "offsite_ts": offsite_ts,
                    "verify_bad": scalar(raw["verify_bad"]) == 1, "snapshots": scalar(raw["snapshots"]),
                    "streak": streak, "locked": m["backups_locked"]},
        "firing": [{"name": a["metric"].get("alertname"), "sev": a["metric"].get("severity", "")} for a in firing],
        "exporter_age": (now - exp_ts) if exp_ts else None,
        "new_guests": len(new_guests),
        "lan_unknown": [d for d in ((INVENTORY["data"] or {}).get("network") or {}).get("devices", []) if not d.get("known")],
        "runner_age": (now - INVENTORY["time"]) if INVENTORY["time"] else None,
        "modes": (INVENTORY["data"] or {}).get("modes"),
        "score_history": SCORE_HISTORY[-720:],
        "integrity": integ, "tripwires": {"hits": HONEY["hits"][:30], "listening": HONEY["listening"], "deployed": trip,
                                         "honey_user": CFG.get("honey_user")},
        "logins": LOGINS["rows"][:60],
        "secrets": [dict(x, days=int((now - x["mtime"]) / 86400)) for x in (inv.get("secrets") or {}).get("files", [])],
        "secret_max_days": CFG.get("secret_max_days", 180),
        "keys": (inv.get("keys") or {}).get("keys", []),
        "trivy": inv.get("trivy") or {},
        "cloudflare": inv.get("cloudflare") or {}, "ts_api": inv.get("ts_api") or {},
        "autopatch": inv.get("autopatch") or {},
        "health": (inv.get("health") or {}).get("checks", []),
        "trends": TRENDS["data"] if not DEMO else {"sec_updates_7d": [149]*120 + [149 - i for i in range(0, 48)],
                                                  "drops_24h": [0, 2, 0, 1, 5, 0, 0, 3, 0, 0, 1, 0, 0, 0, 2, 7, 1, 0, 0, 4, 2, 0, 1, 3],
                                                  "logins_ok_24h": [0]*18 + [1, 0, 1, 0, 1, 0], "logins_bad_24h": [0]*24},
        "host_ack": "host:updates" in ACKS,
        "events": EVENTS[:12],
    }
    detect(model)
    weekly_check(model)
    model["events"] = EVENTS[:60]
    save_state()
    return model


def fixes(g, typ, st, reasons, reviewed, fwok, sec, unexp):
    ip = CFG.get("ips", {}).get(g, "")
    out = []
    if not reviewed:
        out += ["NEW GUEST - make it reviewed:",
                "1. Proxmox host: add its rules + id to /root/fw-deploy.sh, then /root/fw-deploy.sh test -> check -> keep",
                f'2. VM 100: add "{g}": [its ports] to expected_ports in /opt/security-command/config.json',
                "3. VM 100: sudo systemctl restart security-command"]
    if not fwok and reviewed:
        out += (["VM 100: sudo systemctl restart vm100-firewall"] if g == "100" else
                ["Proxmox host: /root/fw-deploy.sh test   (then check, then keep)"])
    for p in unexp:
        out += [f"New port {p}: on the guest run  ss -tlnp | grep :{p}  to see which program opened it.",
                "If it belongs there, add it to expected_ports in config.json; if not, stop that program."]
    if sec:
        if typ == "lxc":
            out += [f'Proxmox host: pct exec {g} -- bash -c "apt update && apt upgrade -y"']
        elif g == "105":
            out += ["PBS: follow the PBS update procedure in the wiki (snapshot first, then apt full-upgrade, reboot)"]
        else:
            out += [f"ssh shelin@{ip or 'the VM'}  then  sudo apt update && sudo apt upgrade -y"]
    if "check failed (agent?)" in reasons:
        out += [f"Proxmox host: qm agent {g} ping  (VM) or  pct status {g}  (LXC)"]
    return out


def detect(m):
    """Compare with the previous poll and log what changed."""
    global PREV
    p = PREV
    if not p and EVENTS:
        add_event("info", "START", f"security command restarted · watching {1 + len(m['guests'])} machines")
    elif not p:
        b = m["backups"]
        if b["offsite_ts"]: add_event("ok", "OFFSITE", "encrypted sync to Backblaze B2", b["offsite_ts"])
        if b["last_ts"]: add_event("ok" if b["ok"] else "bad", "BACKUP", "nightly backup " + ("OK" if b["ok"] else "FAILED"), b["last_ts"])
        if m["counters"]["sec_updates"]:
            add_event("warn", "PATCH", f"{m['counters']['sec_updates']} security updates waiting across the lab")
        for a in m["firing"]: add_event("bad", "ALERT", f"{a['name']} firing")
        for g in m["guests"]:
            if not g["reviewed"] and g["up"]: add_event("bad", "GUEST", f"{g['title']}: not reviewed · firewall {'ON' if g['fw'] else 'OFF'}")
        add_event("info", "START", f"security command online · watching {1 + len(m['guests'])} machines")
    else:
        for g in m["guests"]:
            pg = next((x for x in p["guests"] if x["id"] == g["id"]), None)
            if not pg: continue
            if pg["fw"] and not g["fw"]: add_event("bad", "FIREWALL", f"{g['title']}: firewall went OFF")
            if not pg["fw"] and g["fw"]: add_event("ok", "FIREWALL", f"{g['title']}: firewall back ON")
            for port in set(g["unexpected"]) - set(pg["unexpected"]):
                add_event("bad", "PORT", f"{g['title']}: new listening port {port}")
            if g["sec"] < pg["sec"]: add_event("ok", "PATCH", f"{g['title']}: {pg['sec'] - g['sec']} security updates installed")
        ph = {c["name"]: c["ok"] for c in p.get("health", [])}
        for c in m.get("health", []):
            if c["name"] in ph and ph[c["name"]] != c["ok"]:
                add_event("ok" if c["ok"] else "bad", "HEALTH", f"{c['name']} {'is back' if c['ok'] else 'is DOWN'} (HTTP {c['code']})")
                if not c["ok"]: notify(f"{c['name']} is down", f"Health check failed with HTTP {c['code']}. Check Security Command.", "critical")
        pk = {c["key"] for c in (p.get("integrity") or {}).get("changes", [])}
        for c in (m.get("integrity") or {}).get("changes", []):
            if c["key"] not in pk:
                add_event("bad", "CHANGE", f"config {c['what']}: {c['key']}")
                notify("Config change detected", f"{c['key']} was {c['what']}. If you did it, approve it in Security Command → Change detection.", "warning")
        pa_ = ((p.get("autopatch") or {}).get("last") or {}).get("time")
        la_ = ((m.get("autopatch") or {}).get("last") or {})
        if la_.get("time") and la_.get("time") != pa_:
            gs_ = la_.get("guests") or {}
            rb = [g for g, r in gs_.items() if r.get("rolled_back")]
            inst = sum(int(r.get("installed") or 0) for r in gs_.values())
            msg = f"auto-patch {'(dry run) ' if not la_.get('live') else ''}{inst} updates on {len(gs_)} guests" + (f" · ROLLED BACK {', '.join(rb)}" if rb else "")
            if la_.get("skipped"): msg = f"auto-patch skipped: {la_['skipped']}"
            add_event("bad" if rb else "ok", "AUTOPATCH", msg)
            if la_.get("live"): notify("Auto-patch finished", msg, "critical" if rb else "warning")
        pmacs = {d["mac"] for d in p.get("lan_unknown", [])}
        for d in m.get("lan_unknown", []):
            if d["mac"] not in pmacs:
                add_event("bad", "NETWORK", f"unknown device on the LAN: {d['ip']} {d['mac']} {d.get('vendor','')}".strip())
                notify("Unknown device on your network", f"{d['ip']} · {d['mac']} · {d.get('vendor') or 'unknown vendor'}")
        pids = {x["id"] for x in p["guests"]}
        for g in m["guests"]:
            if g["id"] not in pids: add_event("bad" if not g["reviewed"] else "info", "GUEST", f"new guest appeared: {g['title']}")
        pn = {t["name"]: t for t in p["tailscale"]}
        for t in m["tailscale"]:
            if t["name"] not in pn: add_event("bad" if t["new"] else "info", "DEVICE", f"Tailscale device joined: {t['name']}")
            elif t["online"] != pn[t["name"]]["online"]:
                add_event("info", "DEVICE", f"{t['name']} {'online' if t['online'] else 'offline'}")
        # batch 2: Cloudflare edge events and Tailscale API (read-only)
        pcf = p.get("cloudflare") or {}; ncf = m.get("cloudflare") or {}
        if ncf.get("events") is not None and pcf.get("events") is not None:
            last = max([e["t"] for e in pcf["events"]] or [0])
            new = [e for e in ncf["events"] if e["t"] > last]
            for e in new[:5]:
                add_event("warn", "EDGE", f"Cloudflare {e['action']}: {e['ip']} {e['country']} {e['host']}{e['path']}"[:140])
            if len(new) >= 10:
                notify("Cloudflare is blocking a burst", f"{len(new)} firewall events since the last check on {CFG.get('cf_zone_name', 'devopscorp.co.uk')}. See Security Command.", "warning")
        if ncf.get("error") and not pcf.get("error"): add_event("warn", "EDGE", f"Cloudflare feed: {ncf['error'][:100]}")
        pts = {d["id"]: d for d in (p.get("ts_api") or {}).get("devices", [])}
        nts = (m.get("ts_api") or {}).get("devices")
        if nts is not None and pts:
            for d in nts:
                if d["id"] not in pts:
                    add_event("bad", "DEVICE", f"new Tailscale device (API): {d['name']} {d['os']} {d['ip']}")
                    notify("New Tailscale device", f"{d['name']} ({d['os']}, {d['ip']}) joined your tailnet. If it isn't yours, remove it in the Tailscale admin console now.", "critical")
                    continue
                o = pts[d["id"]]
                if d.get("expires") and not d.get("key_expiry_disabled"):
                    soon = lambda x: x.get("expires") and x["expires"] - m["now"] < 14 * 86400
                    if soon(d) and not soon(o):
                        add_event("warn", "DEVICE", f"{d['name']}: Tailscale key expires in {max(0, int((d['expires'] - m['now']) / 86400))} days")
                        notify("Tailscale key expiring", f"{d['name']} loses Tailscale access in under 14 days. Re-authenticate it or disable key expiry.", "warning")
                if not d.get("authorized") and o.get("authorized"):
                    add_event("bad", "DEVICE", f"{d['name']} is no longer authorized on the tailnet")
        if m["counters"]["failed_7d"] > p["counters"]["failed_7d"]:
            add_event("warn", "LOGIN", f"failed Authelia login ({m['counters']['failed_7d']} in 7 days)")
        if m["counters"]["logins_24h"] > p["counters"]["logins_24h"]:
            add_event("ok", "LOGIN", "successful Authelia login (password + 2FA)")
        pa = {a["name"] for a in p["firing"]}; na = {a["name"] for a in m["firing"]}
        for a in na - pa: add_event("bad", "ALERT", f"{a} firing")
        for a in pa - na: add_event("ok", "ALERT", f"{a} resolved")
        if m["backups"]["last_ts"] and m["backups"]["last_ts"] != p["backups"]["last_ts"]:
            add_event("ok" if m["backups"]["ok"] else "bad", "BACKUP", "nightly backup " + ("OK" if m["backups"]["ok"] else "FAILED"))
        if m["host"]["fw"] != p["host"]["fw"]:
            add_event("ok" if m["host"]["fw"] else "bad", "FIREWALL", "host firewall " + ("ON" if m["host"]["fw"] else "OFF"))
    PREV = m


def poller():
    while True:
        try:
            raw = demo_raw() if DEMO else fetch()
            LAST_RAW["raw"] = raw
            with LOCK:
                model = build(raw)
            with LOCK:
                STATE.update(model=model, error=None, updated=time.time())
        except Exception as e:
            with LOCK:
                STATE["error"] = str(e)[:200]
        time.sleep(5 if DEMO else CFG["poll_seconds"])



# ================================================================== control centre (jobs go to the host runner)
JOBS = {}             # id -> job
INVENTORY = {"data": None, "time": 0}
AUDIT = []            # newest first
RATE = []
ALLOWED = {
    "update":       {"guests": "guest_list", "scope": ("security", "all", "selected"), "pkgs": "pkg_map"},
    "snapshot":     {"guest": "guest", "action": ("create", "rollback", "delete"), "name": "snap"},
    "power":        {"guest": "guest", "action": ("start", "shutdown", "reboot")},
    "backup":       {"guest": "guest"},
    "drill":        {"guest": "guest"},
    "scan_network": {},
    "lynis":        {},
    "known_device": {"mac": "mac", "name": "label"},
    "silence":      {"guest": "guest_or_host", "minutes": (30, 60, 120)},
    "tripwires":    {},
    "accept_change": {"key": "integ_key"},
    "autopatch_now": {},
    "health_now":   {},
}
PKG_RE = re.compile(r"^[a-z0-9][a-z0-9.+:~-]{0,80}$")


def runner_token():
    try:
        return open(CFG.get("runner_token_file", "")).read().strip()
    except Exception:
        return ""


def known_guest_ids():
    inv = INVENTORY["data"] or {}
    return set((inv.get("guests") or {}).keys())


def validate_job(d):
    t = d.get("type")
    if t not in ALLOWED:
        raise ValueError("unknown action")
    spec, raw, params = ALLOWED[t], d.get("params") or {}, {}
    if not isinstance(raw, dict):
        raise ValueError("bad params")
    for k, rule in spec.items():
        v = raw.get(k)
        if v is None:
            if k in ("pkgs", "name"):
                continue
            raise ValueError(f"missing {k}")
        if rule == "guest_list":
            if not isinstance(v, list) or not v or len(v) > 20: raise ValueError("pick 1-20 guests")
            v = [str(x) for x in v]
            if any(x not in known_guest_ids() for x in v): raise ValueError("unknown guest")
        elif rule == "pkg_map":
            if not isinstance(v, dict) or len(v) > 20: raise ValueError("bad package list")
            out = {}
            for g_, lst in v.items():
                if str(g_) not in known_guest_ids() or not isinstance(lst, list) or len(lst) > 300 \
                        or not all(isinstance(x, str) and PKG_RE.match(x) for x in lst):
                    raise ValueError("bad package list")
                out[str(g_)] = lst
            v = out
        elif rule == "guest":
            v = str(v)
            if v not in known_guest_ids(): raise ValueError("unknown guest")
        elif rule == "guest_or_host":
            v = str(v)
            if v != "host" and v not in known_guest_ids(): raise ValueError("unknown guest")
        elif rule == "pkgs":
            if not isinstance(v, list) or len(v) > 300 or not all(isinstance(x, str) and PKG_RE.match(x) for x in v):
                raise ValueError("bad package list")
        elif rule == "snap":
            v = str(v)
            if not re.fullmatch(r"sc-[a-z0-9-]{1,40}", v): raise ValueError("bad snapshot name")
        elif rule == "mac":
            v = str(v).upper()
            if not re.fullmatch(r"([0-9A-F]{2}:){5}[0-9A-F]{2}", v): raise ValueError("bad MAC")
        elif rule == "integ_key":
            v = str(v)
            if v != "ALL" and not re.fullmatch(r"(host|[0-9]{3,4}):/[A-Za-z0-9._/*-]{1,160}", v): raise ValueError("bad change key")
        elif rule == "label":
            v = re.sub(r"[^A-Za-z0-9 ._'-]", "", str(v))[:40]
        elif isinstance(rule, tuple):
            if v not in rule: raise ValueError(f"bad {k}")
        params[k] = v
    if t == "update" and params.get("scope") == "selected" and not params.get("pkgs"):
        raise ValueError("no packages selected")
    code = d.get("code")
    if code is not None and not (isinstance(code, str) and re.fullmatch(r"[0-9]{6}", code)):
        raise ValueError("code must be 6 digits")
    return {"type": t, "params": params, "dry": bool(d.get("dry")), "code": code}


def audit(kind, msg, job=None):
    e = {"t": time.time(), "kind": kind, "msg": msg, "job": job}
    AUDIT.insert(0, e); del AUDIT[200:]
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(os.path.join(STATE_DIR, "audit.log"), "a") as f:
            f.write(json.dumps(e) + "\n")
    except Exception:
        pass


def notify(summary, desc, severity="warning"):
    """Send to the phone through the existing Alertmanager -> ntfy path (no new secrets)."""
    if DEMO: return
    now = time.time()
    body = json.dumps([{"labels": {"alertname": "SecurityCommandAction", "severity": severity, "host": "security-command"},
                        "annotations": {"summary": summary[:200], "description": desc[:500]},
                        "startsAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
                        "endsAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 120))}]).encode()
    try:
        urllib.request.urlopen(urllib.request.Request(CFG.get("alertmanager_url", "http://127.0.0.1:9093") + "/api/v2/alerts",
                               data=body, method="POST", headers={"Content-Type": "application/json"}), timeout=5)
    except Exception:
        pass


def silence(guest, minutes):
    name = CFG["names"].get(guest) or ((INVENTORY["data"] or {}).get("guests", {}).get(guest, {}).get("name")) or guest
    if guest == "host": name = "strawhats"
    now = time.time()
    body = json.dumps({"matchers": [{"name": "host", "value": name, "isRegex": False, "isEqual": True}],
                       "startsAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
                       "endsAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + minutes * 60)),
                       "createdBy": "security-command", "comment": f"maintenance mode {minutes} min"}).encode()
    if DEMO: return True
    try:
        urllib.request.urlopen(urllib.request.Request(CFG.get("alertmanager_url", "http://127.0.0.1:9093") + "/api/v2/silences",
                               data=body, method="POST", headers={"Content-Type": "application/json"}), timeout=5)
        return True
    except Exception:
        return False


def describe(job):
    p = job["params"]
    bits = [job["type"]] + [f"{k}={v if k != 'pkgs' else str(sum(len(x) for x in v.values())) + ' pkgs'}" for k, v in p.items()]
    return " ".join(bits) + (" (dry run)" if job.get("dry") else "")


def public_job(j, full=False):
    out = {k: j[k] for k in ("id", "type", "params", "dry", "status", "created", "updated", "result")}
    out["log"] = j.get("log", []) if full else j.get("log", [])[-3:]
    return out


def queue_job(d):
    now = time.time()
    RATE[:] = [t for t in RATE if now - t < 600]
    if len(RATE) >= 20:
        raise ValueError("too many actions, wait a few minutes")
    job = validate_job(d)
    RATE.append(now)
    job.update(id=secrets.token_hex(8), status="queued", created=now, updated=now, log=[], result=None)
    JOBS[job["id"]] = job
    while len(JOBS) > 100:
        JOBS.pop(min(JOBS, key=lambda k: JOBS[k]["created"]))
    audit("QUEUED", describe(job), job["id"])
    return job


# ================================================================== tripwires: honeypot ports + honey account (Loki)
import socket
HONEY = {"hits": [], "listening": []}
HONEY_NOTIFIED = {}


def honeypot(port):
    try:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1" if DEMO else CFG["listen"], port)); srv.listen(16)
        HONEY["listening"].append(port)
    except Exception:
        return
    while True:
        try:
            c, addr = srv.accept()
            try:
                if port == 2222: c.sendall(b"SSH-2.0-OpenSSH_8.4p1 Debian-5\r\n")
                c.settimeout(2)
                try: c.recv(256)
                except Exception: pass
            finally:
                c.close()
            ip = addr[0]
            with LOCK:
                HONEY["hits"].insert(0, {"t": time.time(), "ip": ip, "port": port, "kind": "port"})
                del HONEY["hits"][100:]
                add_event("bad", "TRIPWIRE", f"honeypot port {port} touched by {ip}")
                if time.time() - HONEY_NOTIFIED.get(ip, 0) > 600:
                    HONEY_NOTIFIED[ip] = time.time()
                    notify(f"TRIPWIRE: {ip} touched honeypot port {port}", "Something on your network is probing ports nothing legitimate uses. Check Security Command.", "critical")
                save_state()
        except Exception:
            time.sleep(1)


LOGINS = {"rows": [], "time": 0}
HONEY_LOKI = {"seen": set()}


def loki_range(query, hours=168, limit=200):
    end = time.time()
    url = CFG.get("loki_url", "http://192.168.0.101:3100") + "/loki/api/v1/query_range?" + urllib.parse.urlencode(
        {"query": query, "start": int((end - hours * 3600) * 1e9), "end": int(end * 1e9), "limit": limit, "direction": "backward"})
    with urllib.request.urlopen(url, timeout=10) as r:
        d = json.load(r)
    rows = []
    for st in d.get("data", {}).get("result", []):
        for ts, line in st["values"]:
            rows.append((int(ts) / 1e9, st["stream"], line))
    return sorted(rows, key=lambda x: -x[0])


def parse_login(t, line):
    ip = (re.search(r"remote_ip=([0-9a-fA-F.:]+)", line) or [None, ""])[1]
    user = (re.search(r"(?:username=|user ')([A-Za-z0-9._@-]+)", line) or [None, ""])[1]
    path = (re.search(r"path=(\S+)", line) or [None, ""])[1]
    msg = (re.search(r'msg="([^"]*)"', line) or [None, line[:120]])[1]
    failed = bool(re.search(r"(?i)unsuccessful|level=error|banned|invalid", line))
    step = "2FA" if "secondfactor" in path else ("password" if "firstfactor" in path else "")
    return {"t": t, "ip": ip, "user": user, "step": step, "failed": failed, "msg": msg[:140]}


def loki_poller():
    while True:
        try:
            if DEMO:
                now = time.time()
                rows = [{"t": now - 300, "ip": "192.168.0.100", "user": "shelin", "step": "password", "failed": False, "msg": "requires 2FA, cannot be redirected yet"},
                        {"t": now - 290, "ip": "192.168.0.100", "user": "shelin", "step": "2FA", "failed": False, "msg": "2FA ok"},
                        {"t": now - 86400, "ip": "192.168.0.57", "user": "admin", "step": "password", "failed": True, "msg": "Unsuccessful 1FA authentication attempt by user 'admin'"}]
            else:
                rows = [parse_login(t, l) for t, _, l in loki_range('{host="edge"} |~ "path=/api/(firstfactor|secondfactor)|(?i)unsuccessful|banned"', 168, 150)]
            hu = CFG.get("honey_user", "svc-backup-admin")
            hits = [] if DEMO else loki_range('{job="journal"} |= "%s" != "old-passwords.txt" !~ "(?i)tripwire|alertmanager|ntfy|security-command|strawhats-runner"' % hu, 24 * 7, 50)
            with LOCK:
                LOGINS.update(rows=rows[:100], time=time.time())
                for t, st, line in hits:
                    key = f"{t}:{hash(line)}"
                    if key in HONEY_LOKI["seen"]: continue
                    HONEY_LOKI["seen"].add(key)
                    if time.time() - t > 3600 and HONEY_LOKI.get("primed"): continue
                    HONEY["hits"].insert(0, {"t": t, "ip": (re.search(r"from ([0-9.]+)", line) or re.search(r"remote_ip=([0-9.]+)", line) or [None, "?"])[1],
                                             "port": None, "kind": "honey account", "host": st.get("host", "?"), "line": line[:160]})
                    if HONEY_LOKI.get("primed"):
                        add_event("bad", "TRIPWIRE", f"honey account '{hu}' used on {st.get('host', '?')}")
                        notify(f"TRIPWIRE: honey account used on {st.get('host', '?')}", "Someone tried to log in with the decoy account. Check Security Command -> Tripwires.", "critical")
                HONEY_LOKI["primed"] = True
                del HONEY["hits"][100:]
        except Exception:
            pass
        time.sleep(120)


# ================================================================== weekly report
def report_due():
    lt = time.localtime()
    hh, mm = map(int, CFG.get("report_time", "08:30").split(":"))
    wk = time.strftime("%G-W%V")
    return lt.tm_wday == CFG.get("report_day", 0) and (lt.tm_hour, lt.tm_min) >= (hh, mm) and REPORT.get("sent") != wk


REPORT = {}


def weekly_check(m):
    if DEMO or not report_due(): return
    REPORT["sent"] = time.strftime("%G-W%V")
    k = m["counters"]
    summary = (f"Score {m['score']}/100 · {k['sec_updates']} security updates waiting · {k['failed_7d']} failed logins · "
               f"{len(HONEY['hits'])} tripwire hits · {sum(1 for g in m['guests'] if g['state'] == 'bad')} guests in alert. "
               "Full report: https://security.lab.devopscorp.co.uk/report")
    notify("Weekly security report", summary, "warning")
    add_event("info", "REPORT", "weekly security report sent")


def report_html(m):
    inv = INVENTORY["data"] or {}
    e = lambda x: str(x).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    t = lambda x: time.strftime("%d %b %H:%M", time.localtime(x)) if x else "—"
    rows = lambda items: "".join(f"<tr>{''.join(f'<td>{e(c)}</td>' for c in r)}</tr>" for r in items)
    jobs = [j for j in JOBS.values() if j.get("status") in ("done", "failed", "rejected") and time.time() - j["created"] < 7 * 86400]
    hc = (inv.get("health") or {}).get("checks", [])
    ap = ((inv.get("autopatch") or {}).get("last") or {})
    html = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>STRAWHATS weekly security report</title>
<style>body{{font:13px/1.5 "JetBrains Mono",Consolas,monospace;color:#111;max-width:980px;margin:30px auto;padding:0 20px}}
h1{{letter-spacing:4px;font-size:22px;margin:0}}h2{{font-size:14px;letter-spacing:3px;border-bottom:1px solid #999;padding-bottom:4px;margin-top:26px}}
table{{border-collapse:collapse;width:100%}}td,th{{border-bottom:1px solid #ddd;padding:4px 6px;text-align:left;vertical-align:top}}
.big{{font-size:40px;font-weight:800}}.k{{display:inline-block;margin-right:28px}}@media print{{button{{display:none}}}}</style></head><body>
<button onclick="print()">Print / save as PDF</button>
<h1>STRAWHATS · WEEKLY SECURITY REPORT</h1><div>{time.strftime('%A %d %B %Y, %H:%M')}</div>
<h2>SUMMARY</h2><div class="k"><div class="big">{m['score']}</div>score / 100</div><div class="k"><div class="big">{m['counters']['sec_updates']}</div>security updates waiting</div>
<div class="k"><div class="big">{m['counters']['failed_7d']}</div>failed logins (7 d)</div><div class="k"><div class="big">{len(HONEY['hits'])}</div>tripwire hits</div>
<div class="k"><div class="big">{m['counters']['alerts']}</div>alerts firing</div>
<h2>CHECKLIST</h2><table>{rows([(('✓' if c['ok'] else '○') + ' ' + c['name'], ('+' if c['ok'] else '0/') + str(c['points'])) for c in m['checklist']])}</table>
<h2>MACHINES</h2><table><tr><th>guest</th><th>state</th><th>firewall</th><th>security upd</th><th>ports</th><th>notes</th></tr>{rows([(g['title'], g['state'], 'on' if g['fw'] else 'OFF', g['sec'], ' '.join(map(str, g['ports'])), '; '.join(g['reasons'])) for g in m['guests']])}</table>
<h2>APP HEALTH</h2><table>{rows([(c['name'], 'ok' if c['ok'] else 'FAIL', c['code'], str(c['ms']) + ' ms') for c in hc])}</table>
<h2>BACKUPS</h2><table>{rows([('last nightly', ('OK ' if m['backups']['ok'] else 'FAILED ') + t(m['backups']['last_ts'])), ('off-site (B2)', t(m['backups']['offsite_ts'])), ('verify', 'FAILED' if m['backups']['verify_bad'] else 'all OK'), ('streak', str(m['backups']['streak']) + ' nights')])}</table>
<h2>AUTO-PATCH (LAST RUN)</h2><table>{rows([(g, json.dumps(r)[:160]) for g, r in (ap.get('guests') or {}).items()]) or '<tr><td>no run yet</td></tr>'}</table>
<h2>ACTIONS THIS WEEK</h2><table>{rows([(t(j['created']), j['type'], j['status'], json.dumps(j['params'])[:90]) for j in sorted(jobs, key=lambda j: -j['created'])]) or '<tr><td>none</td></tr>'}</table>
<h2>TRIPWIRES</h2><table>{rows([(t(h['t']), h['kind'], h.get('ip', ''), h.get('port') or h.get('host', '')) for h in HONEY['hits'][:30]]) or '<tr><td>untouched ✓</td></tr>'}</table>
<h2>CONFIG CHANGES</h2><table>{rows([(c['key'], c['what'], t(c['since'])) for c in (inv.get('integrity') or {}).get('changes', [])]) or '<tr><td>none ✓</td></tr>'}</table>
<h2>LOGIN FAILURES (7 D)</h2><table>{rows([(t(r['t']), r['user'], r['ip'], r['msg']) for r in LOGINS['rows'] if r['failed']][:30]) or '<tr><td>none ✓</td></tr>'}</table>
</body></html>"""
    return html.encode()


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def body(self, limit):
        n = int(self.headers.get("Content-Length", "0") or 0)
        if n <= 0 or n > limit: raise ValueError("size")
        return json.loads(self.rfile.read(n))

    def is_runner(self):
        tok = runner_token()
        given = self.headers.get("X-Runner-Token", "")
        ip_ok = self.client_address[0] == CFG.get("runner_ip", "192.168.0.100")
        return bool(tok) and ip_ok and hmac.compare_digest(tok, given)

    def runner_post(self, path):
        if not self.is_runner():
            audit("DENIED", f"runner call refused from {self.client_address[0]}")
            return self.send(403, b"forbidden", "text/plain")
        try:
            d = self.body(4_000_000)
        except Exception:
            return self.send(400, b"bad request", "text/plain")
        with LOCK:
            if path == "/api/runner/inventory":
                INVENTORY.update(data=d, time=time.time())
            else:
                j = JOBS.get(str(d.get("id")))
                if not j: return self.send(404, b"no job", "text/plain")
                st = d.get("status")
                if st not in ("running", "done", "failed", "rejected"): return self.send(400, b"bad status", "text/plain")
                j.update(status=st, updated=time.time(), log=[str(x)[:500] for x in (d.get("log") or [])][-400:],
                         result=d.get("result") if isinstance(d.get("result"), (dict, type(None))) else None)
                if st in ("done", "failed", "rejected"):
                    r = j["result"] or {}
                    live = bool(r.get("live"))
                    audit(st.upper(), describe(j) + (f" · {r.get('error')}" if r.get("error") else ""), j["id"])
                    if j["type"] == "silence" and st == "done" and r.get("approved"):
                        ok = silence(j["params"]["guest"], j["params"]["minutes"])
                        audit("SILENCE", f"alerts for {j['params']['guest']} silenced {j['params']['minutes']} min" if ok else "silence FAILED", j["id"])
                    if live or st == "rejected" or (st == "failed" and not j.get("dry")):
                        lvl = "critical" if st == "rejected" else "warning"
                        notify(f"Control centre: {j['type']} {st}", describe(j) + (f" · {r.get('error')}" if r.get('error') else ""), lvl)
                    add_event({"done": "ok", "failed": "bad", "rejected": "bad"}[st], "ACTION", f"{describe(j)} → {st}")
        self.send(200, b'{"ok":true}', "application/json")

    def do_POST(self):
        path = self.path.split("?")[0]
        if path in ("/api/runner/inventory", "/api/runner/result"):
            return self.runner_post(path)
        if self.headers.get("X-Requested-With") != "seccmd":
            return self.send(403, b"forbidden", "text/plain")
        if path == "/api/jobs":
            try:
                d = self.body(20_000)
                with LOCK:
                    job = queue_job(d)
                return self.send(200, json.dumps({"id": job["id"]}).encode(), "application/json")
            except ValueError as e:
                return self.send(400, json.dumps({"error": str(e)}).encode(), "application/json")
            except Exception:
                return self.send(400, b'{"error":"bad request"}', "application/json")
        if path != "/api/ack":
            return self.send(404, b"not found", "text/plain")
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if n > 300: raise ValueError
            d = json.loads(self.rfile.read(n))
            key = str(d.get("key", ""))
            if not key.endswith(":updates") or len(key) > 20: raise ValueError
        except Exception:
            return self.send(400, b"bad request", "text/plain")
        with LOCK:
            (ACKS.add if d.get("ack") else ACKS.discard)(key)
            add_event("info", "ACK", f"{'acknowledged' if d.get('ack') else 'un-acknowledged'} {key}")
            if LAST_RAW.get("raw"):
                STATE["model"] = build(LAST_RAW["raw"])
            save_state()
        self.send(200, b'{"ok":true}', "application/json")

    def send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            self.send(200, open(os.path.join(HERE, "security.html"), "rb").read(), "text/html; charset=utf-8")
        elif path == "/api/state":
            with LOCK:
                body = json.dumps({"model": STATE["model"], "error": STATE["error"],
                                   "age": time.time() - STATE["updated"] if STATE["updated"] else None}).encode()
            self.send(200, body, "application/json")
        elif path == "/api/runner/poll":
            if not self.is_runner():
                audit("DENIED", f"runner poll refused from {self.client_address[0]}")
                return self.send(403, b"forbidden", "text/plain")
            with LOCK:
                now, out = time.time(), []
                for j in sorted(JOBS.values(), key=lambda j: j["created"]):
                    if j["status"] == "queued":
                        if now - j["created"] > 600:
                            j.update(status="rejected", result={"error": "expired: runner did not pick it up in 10 min"}); continue
                        out.append({"id": j["id"], "type": j["type"], "params": j["params"], "dry": j["dry"], "code": j.get("code")})
                        j["status"], j["updated"] = "sent", now
                        j.pop("code", None)          # the code never stays on the page
                        if len(out) >= 1: break      # one at a time
            self.send(200, json.dumps({"jobs": out}).encode(), "application/json")
        elif path == "/api/inventory":
            with LOCK:
                body = json.dumps({"inventory": INVENTORY["data"], "age": time.time() - INVENTORY["time"] if INVENTORY["time"] else None,
                                   "jobs": [public_job(j) for j in sorted(JOBS.values(), key=lambda j: -j["created"])[:40]],
                                   "audit": AUDIT[:100]}).encode()
            self.send(200, body, "application/json")
        elif path.startswith("/api/jobs/"):
            with LOCK:
                j = JOBS.get(path.rsplit("/", 1)[-1])
                body = json.dumps(public_job(j, True)).encode() if j else None
            self.send(200, body, "application/json") if body else self.send(404, b"no job", "text/plain")
        elif path == "/report":
            with LOCK:
                m = STATE["model"]
                body = report_html(m) if m else b"starting"
            self.send(200, body, "text/html; charset=utf-8")
        elif path == "/api/health":
            with LOCK:
                ok = STATE["model"] is not None and STATE["error"] is None
            self.send(200 if ok else 503, b'{"ok":%s}' % (b"true" if ok else b"false"), "application/json")
        else:
            self.send(404, b"not found", "text/plain")


def main():
    load_state()
    load_audit()
    host = "127.0.0.1" if DEMO else CFG["listen"]
    threading.Thread(target=poller, daemon=True).start()
    threading.Thread(target=loki_poller, daemon=True).start()
    for port in CFG.get("honeypot_ports", []):
        threading.Thread(target=honeypot, args=(port,), daemon=True).start()
    srv = ThreadingHTTPServer((host, CFG["port"]), H)
    print(f"STRAWHATS SECURITY COMMAND on http://{host}:{CFG['port']}/ ({'demo' if DEMO else 'live'})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
