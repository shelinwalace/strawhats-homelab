#!/usr/bin/env python3
"""STRAWHATS runner: the only part of the control centre with power.

Runs as root on the Proxmox host. Polls the Security Command page (VM 100)
for queued jobs, checks each one against a fixed allow-list, verifies the
one-time code (TOTP secret lives only on this host), and executes it with
argument lists (never a shell string built from user input).

Modes per module live in /etc/strawhats-runner/config.json: off | dry | live.
--fake   use a simulated Proxmox (for testing, no real commands)
--setup  create the TOTP secret and the runner token (prints the secret ONCE)
"""
import base64, hashlib, hmac, json, os, re, secrets, shutil, struct, subprocess, sys, threading, time
import calendar, urllib.parse, urllib.request, xml.etree.ElementTree as ET

ETC = os.environ.get("RUNNER_ETC", "/etc/strawhats-runner")
CONF_FILE = os.path.join(ETC, "config.json")
TOTP_FILE = os.path.join(ETC, "totp.secret")
TOKEN_FILE = os.path.join(ETC, "runner.token")
STATE_FILE = os.path.join(ETC, "state.json")
FAKE = "--fake" in sys.argv

DEFAULT_CONF = {
    "server": "http://192.168.0.101:8090",
    "modes": {"updates": "dry", "snapshots": "dry", "power": "dry", "backups": "dry",
              "drill": "dry", "network": "live", "scans": "live", "maintenance": "live",
              "autopatch": "dry", "tripwires": "live", "integrity": "live"},
    "guided_updates": ["105"],          # PBS: guided procedure only
    "no_stop": ["100", "106"],          # the control centre itself and the front door
    "no_backup": ["105"],               # PBS can't back itself up
    "backup_storage": "pbs-ssd",
    "restore_storage": "one_piece",
    "drill_ids": [990, 999],
    "lan": "192.168.0.0/24",
    "network_scan_minutes": 15,
    "inventory_seconds": 60,
    "packages_minutes": 10,
    "health": [
        {"name": "Wiki.js", "guest": "103", "url": "https://192.168.0.103/", "codes": [200]},
        {"name": "wiki-push", "guest": "104", "url": "https://192.168.0.104:8443/", "codes": [200, 302, 401, 403]},
        {"name": "Immich", "guest": "102", "url": "http://192.168.0.102:2283/api/server/ping", "codes": [200], "body": "pong"},
        {"name": "Traefik gate", "guest": "106", "url": "https://grafana.lab.devopscorp.co.uk/", "resolve": "192.168.0.106", "codes": [302, 303, 401]},
        {"name": "Authelia", "guest": "106", "url": "https://auth.lab.devopscorp.co.uk/api/health", "resolve": "192.168.0.106", "codes": [200]},
        {"name": "Grafana", "guest": "100", "url": "http://192.168.0.101:3000/api/health", "codes": [200]},
        {"name": "Loki", "guest": "100", "url": "http://192.168.0.101:3100/loki/api/v1/labels", "codes": [200]},
        {"name": "ntfy", "guest": "100", "url": "http://192.168.0.101:8085/v1/health", "codes": [200]},
        {"name": "PBS", "guest": "105", "url": "https://192.168.0.105:8007/", "codes": [200]},
        {"name": "Proxmox UI", "guest": "host", "url": "https://127.0.0.1:8006/", "codes": [200]}
    ],
    "autopatch": {"time": "05:30", "guests": ["104", "103", "106", "102", "100"], "settle_seconds": 90,
                  "wait_for_backup_minutes": 60},   # don't patch while a vzdump backup is running
    "keep_update_snapshots": 2,      # after a successful update, older sc-upd-* snapshots of that guest are deleted
    "honey_user": "svc-backup-admin",
    "integrity_host": ["/etc/pve/firewall/cluster.fw", "/etc/network/interfaces", "/etc/ssh/sshd_config", "/etc/sudoers",
                       "/etc/crontab", "/etc/passwd", "/etc/group", "/etc/shadow", "/etc/hosts", "/etc/fstab",
                       "/etc/pve/priv/authorized_keys", "/usr/local/sbin/strawhats-runner.py", "/root/fw-deploy.sh"],
    "integrity_guest": ["/etc/ssh/sshd_config", "/etc/sudoers", "/etc/crontab", "/etc/passwd", "/etc/shadow", "/etc/group",
                        "/etc/guest-firewall.nft", "/usr/local/sbin/vm100-firewall.sh", "/etc/traefik/traefik.yml",
                        "/etc/traefik/dynamic/routes.yml", "/etc/authelia/configuration.yml", "/opt/security-command/sec_server.py"],
    "secrets_host": ["/etc/strawhats-runner/totp.secret", "/etc/strawhats-runner/runner.token", "/etc/cloudflared/*", "/root/.cloudflared/*",
                     "/etc/pve/priv/storage/*", "/root/.config/rclone/*"],
    "secrets_guest": {"106": ["/etc/authelia/secrets/*"], "100": ["/etc/security-command/runner.token"]},
    "cloudflare_zone": "b4241372aa18941fdc5b49e9a5a75c49",
    "cloud_minutes": 10,
    # documented in the wiki (Start Here / Network). Trusted on first sight by IP, then pinned to that MAC:
    # if a documented IP later answers from a different MAC, it shows as UNKNOWN ("MAC changed").
    "known_ips": {"192.168.0.1": "Sky hub (router)", "192.168.0.31": "Mac (Wi-Fi)", "192.168.0.38": "Luffy PC",
                  "192.168.0.60": "EdgeRouter X (WAN)", "192.168.0.77": "Apple TV",
                  "192.168.0.100": "Proxmox host", "192.168.0.101": "VM 100 monitoring", "192.168.0.102": "VM 102 Immich",
                  "192.168.0.103": "LXC 103 Wiki.js", "192.168.0.104": "LXC 104 docs-automation",
                  "192.168.0.105": "VM 105 PBS", "192.168.0.106": "LXC 106 edge"},
}
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9.+:~-]{0,80}$")
SNAP_RE = re.compile(r"^sc-[a-z0-9-]{1,40}$")
MAC_RE = re.compile(r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$")
ID_RE = re.compile(r"^[0-9]{3,4}$")


def load_json(p, default):
    try:
        return json.load(open(p))
    except Exception:
        return default


CONF = dict(DEFAULT_CONF, **load_json(CONF_FILE, {}))
CONF["modes"] = dict(DEFAULT_CONF["modes"], **load_json(CONF_FILE, {}).get("modes", {}))
RSTATE = load_json(STATE_FILE, {"last_totp_step": 0, "fails": [], "locked_until": 0, "known_devices": {}})


def save_rstate():
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(RSTATE, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, STATE_FILE)


# ------------------------------------------------------------------ TOTP (RFC 6238), stdlib only
def totp_at(secret_b32, step):
    key = base64.b32decode(secret_b32.upper() + "=" * (-len(secret_b32) % 8))
    h = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return "%06d" % ((struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % 1000000)


def check_code(code):
    """True if the code is valid, unused and we're not locked. Records failures."""
    now = time.time()
    if now < RSTATE.get("locked_until", 0):
        return False, "actions locked after repeated wrong codes"
    if not os.path.exists(TOTP_FILE):
        return False, "runner not set up (no code secret)"
    if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code):
        ok, why = False, "code must be 6 digits"
    else:
        secret = open(TOTP_FILE).read().strip()
        cur = int(now // 30)
        ok, why = False, "wrong code"
        for step in (cur - 1, cur, cur + 1):
            if hmac.compare_digest(totp_at(secret, step), code):
                if step <= RSTATE.get("last_totp_step", 0):
                    ok, why = False, "code already used"
                else:
                    RSTATE["last_totp_step"] = step
                    ok, why = True, "ok"
                break
    if not ok:
        RSTATE["fails"] = [t for t in RSTATE.get("fails", []) if now - t < 900] + [now]
        if len(RSTATE["fails"]) >= 5:
            RSTATE["locked_until"] = now + 1800
            RSTATE["fails"] = []
            why += " · LOCKED for 30 minutes"
    else:
        RSTATE["fails"] = []
    save_rstate()
    return ok, why


# ------------------------------------------------------------------ talking to the page
TOKEN = ""


def api(path, payload=None, timeout=20):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(CONF["server"] + path, data=data, method="POST" if data else "GET",
                                 headers={"X-Runner-Token": TOKEN, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


# ------------------------------------------------------------------ command execution
class Log:
    def __init__(self, job):
        self.job, self.lines, self.last = job, [], 0

    def __call__(self, line):
        for l in str(line).rstrip().splitlines() or [""]:
            self.lines.append(time.strftime("%H:%M:%S ") + l[:400])
        del self.lines[:-400]
        if time.time() - self.last > 2:
            self.flush("running")

    def flush(self, status, result=None):
        self.last = time.time()
        final = status in ("done", "failed", "rejected")
        for attempt in range(30 if final else 1):     # the page may be restarting (e.g. VM 100 updating itself)
            try:
                api("/api/runner/result", {"id": self.job["id"], "status": status, "log": self.lines[-400:], "result": result})
                return
            except Exception:
                if final: time.sleep(10)


def run(args, log=None, timeout=3600, check=True):
    """Run an argument list (no shell). Returns stdout."""
    if log: log("$ " + " ".join(args))
    if FAKE:
        out = fake(args)
        if log and out.strip(): log(out)
        return out
    p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    out = (p.stdout or "") + (p.stderr or "")
    if log and out.strip(): log(out[-6000:])
    if check and p.returncode != 0:
        raise RuntimeError(f"{args[0]} exited {p.returncode}")
    return p.stdout or ""


def guests():
    """{id: {"type": qemu|lxc, "name":, "running": bool}} straight from Proxmox."""
    g = {}
    for line in run(["pct", "list"]).splitlines()[1:]:
        f = line.split()
        if f: g[f[0]] = {"type": "lxc", "running": f[1] == "running", "name": f[-1]}
    for line in run(["qm", "list"]).splitlines()[1:]:
        f = line.split()
        if f: g[f[0]] = {"type": "qemu", "running": f[2] == "running", "name": f[1]}
    return g


def in_guest(gid, typ, script, log=None, timeout=1800):
    """Run a FIXED script inside a guest (script never contains browser input except validated names)."""
    if typ == "lxc":
        return run(["pct", "exec", gid, "--", "sh", "-c", script], log, timeout)
    out = run(["qm", "guest", "exec", gid, "--timeout", str(timeout), "--", "sh", "-c", script], None, timeout + 30)
    try:
        d = json.loads(out) if not FAKE else {"out-data": out, "exitcode": 0}
    except Exception:
        d = {"out-data": out, "exitcode": 1}
    text = (d.get("out-data") or "") + (d.get("err-data") or "")
    if log:
        log("$ (in guest %s) %s" % (gid, script[:200]))
        if text.strip(): log(text[-6000:])
    if d.get("exitcode", 0) != 0:
        raise RuntimeError(f"command in guest {gid} exited {d.get('exitcode')}")
    return d.get("out-data") or ""


def zvols(gid):
    """ZFS datasets of a VM's own disks (for VMs Proxmox can't snapshot: passthrough)."""
    ds = []
    for line in run(["qm", "config", gid]).splitlines():
        m = re.match(r"^(scsi|sata|virtio|ide)\d+: ([^,]+)", line)
        if m and ":" in m.group(2) and not m.group(2).startswith("none") and "media=cdrom" not in line:
            path = run(["pvesm", "path", m.group(2)]).strip()
            if path.startswith("/dev/zvol/"):
                ds.append(path[len("/dev/zvol/"):])
    return ds


def has_passthrough(gid):
    return any(re.match(r"^(scsi|sata|virtio|ide)\d+: /dev/", l) for l in run(["qm", "config", gid]).splitlines())


# ------------------------------------------------------------------ inventory (read-only)
APT_SIM = 'apt-get -s -o Debug::NoLocking=1 upgrade 2>/dev/null | grep "^Inst" | head -300'


def parse_inst(text):
    pk = []
    for l in text.splitlines():
        m = re.match(r"^Inst (\S+) (?:\[(\S+)\] )?\((\S+) (.*?)\)", l)
        if m and NAME_RE.match(m.group(1)):
            pk.append({"name": m.group(1), "old": m.group(2) or "", "new": m.group(3),
                       "security": "security" in m.group(4).lower()})
    return pk


def snapshots(gid, g):
    out = []
    try:
        if g["type"] == "lxc":
            txt = run(["pct", "listsnapshot", gid])
        elif has_passthrough(gid):
            names = {}
            for ds in zvols(gid):
                for l in run(["zfs", "list", "-H", "-t", "snapshot", "-o", "name,creation", "-p", ds]).splitlines():
                    n, c = l.split("\t")
                    names.setdefault(n.split("@")[1], int(c))
            return [{"name": n, "time": t, "via": "zfs"} for n, t in sorted(names.items(), key=lambda x: x[1])]
        else:
            txt = run(["qm", "listsnapshot", gid])
        for l in txt.splitlines():
            m = re.search(r"`-> (\S+)\s+(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)?", l)
            if m and m.group(1) != "current":
                t = time.mktime(time.strptime(m.group(2), "%Y-%m-%d %H:%M:%S")) if m.group(2) else 0
                out.append({"name": m.group(1), "time": t, "via": "pve"})
    except Exception:
        pass
    return out


def backups():
    b = {}
    try:
        for l in run(["pvesm", "list", CONF["backup_storage"]]).splitlines()[1:]:
            f = l.split()
            if len(f) >= 5 and f[2] == "backup":
                vmid = f[-1]
                m = re.search(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)", f[0])
                t = calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%SZ")) if m else 0
                b.setdefault(vmid, []).append({"volid": f[0], "time": t, "size": int(f[3]) if f[3].isdigit() else 0})
    except Exception:
        pass
    for v in b.values():
        v.sort(key=lambda x: x["time"])
    return b


NET = {"devices": [], "time": 0}
PKGS = {"data": {}, "time": 0}
LYNIS = {"index": None, "warnings": [], "time": 0}


def network_scan(log=None):
    xml = run(["nmap", "-sn", "-T4", "-oX", "-", CONF["lan"]], log, timeout=300)
    devs = []
    try:
        root = ET.fromstring(xml)
        for h in root.findall("host"):
            if h.find("status").get("state") != "up": continue
            ip = mac = vendor = ""
            for a in h.findall("address"):
                if a.get("addrtype") == "ipv4": ip = a.get("addr")
                if a.get("addrtype") == "mac": mac, vendor = a.get("addr", "").upper(), a.get("vendor", "")
            hn = h.find("hostnames/hostname")
            devs.append({"ip": ip, "mac": mac, "vendor": vendor, "host": hn.get("name") if hn is not None else ""})
    except Exception as e:
        if log: log(f"parse error {e}")
    known = RSTATE.setdefault("known_devices", {})
    pins = RSTATE.setdefault("ip_macs", {})
    learned = False
    for d in devs:
        doc = CONF.get("known_ips", {}).get(d["ip"])
        if doc and d["mac"] and d["mac"] not in known:
            if d["ip"] not in pins:                       # first sight of a documented device: trust and pin it
                pins[d["ip"]] = d["mac"]; known[d["mac"]] = doc; learned = True
        d["known"] = d["mac"] in known or not d["mac"]     # no MAC = this host itself
        d["label"] = known.get(d["mac"], "") or ("Proxmox host" if not d["mac"] else "")
        if doc and d["mac"] and pins.get(d["ip"]) not in (None, d["mac"]):
            d["known"] = False; d["label"] = f"{doc}? MAC changed (was {pins[d['ip']]})"
    if learned: save_rstate()
    NET.update(devices=sorted(devs, key=lambda d: [int(x) for x in d["ip"].split(".")]), time=time.time())


def lynis_scan(log=None):
    if not shutil.which("lynis") and not FAKE:
        LYNIS.update(index=None, warnings=["lynis not installed: apt install lynis"], time=time.time()); return
    run(["lynis", "audit", "system", "--quick", "--no-colour", "--cronjob"], log, timeout=900, check=False)
    rep = "/var/log/lynis-report.dat" if not FAKE else None
    idx, warns, sugg = None, [], []
    txt = open(rep).read() if rep and os.path.exists(rep) else ("hardening_index=64\nwarning[]=SSH-7408|example|\nsuggestion[]=PKGS-7370|Install debsums|\n" if FAKE else "")
    for l in txt.splitlines():
        if l.startswith("hardening_index="): idx = int(l.split("=")[1])
        if l.startswith("warning[]="): warns.append(l.split("=", 1)[1].split("|")[0:2])
        if l.startswith("suggestion[]="): sugg.append(l.split("=", 1)[1].split("|")[0:2])
    LYNIS.update(index=idx, warnings=warns[:30], suggestions=sugg[:40], time=time.time())


def collect_packages(gs):
    data = {}
    for gid, g in gs.items():
        if not g["running"]: continue
        try:
            data[gid] = parse_inst(in_guest(gid, g["type"], APT_SIM, timeout=120))
        except Exception:
            data[gid] = None
    try:
        data["host"] = parse_inst(run(["sh", "-c", APT_SIM]))
    except Exception:
        data["host"] = None
    PKGS.update(data=data, time=time.time())


# ------------------------------------------------------------------ health checks (does each app really work)
HEALTH = {"checks": [], "time": 0}


def check_one(c):
    args = ["curl", "-sk", "-o", "-", "-w", "\n%{http_code}", "--max-time", "8"]
    if c.get("resolve"):
        host = re.match(r"https?://([^/:]+)", c["url"]).group(1)
        port = "443" if c["url"].startswith("https") else "80"
        args += ["--resolve", f"{host}:{port}:{c['resolve']}"]
    args.append(c["url"])
    t0 = time.time()
    try:
        out = run(args, timeout=12, check=False) if not FAKE else ("pong\n200" if "ping" in c["url"] else ("\n302" if 302 in c.get("codes", []) else "\n200"))
        body, _, code = out.rpartition("\n")
        code = int(code) if code.strip().isdigit() else 0
        ok = code in c.get("codes", [200]) and (c.get("body", "") in body)
    except Exception:
        code, ok = 0, False
    return {"name": c["name"], "guest": c["guest"], "ok": ok, "code": code, "ms": int((time.time() - t0) * 1000), "time": time.time()}


def health_checks(guest=None):
    res = [check_one(c) for c in CONF["health"] if guest is None or c["guest"] == guest]
    if guest is None:
        HEALTH.update(checks=res, time=time.time())
    return res


# ------------------------------------------------------------------ integrity (config change detection), ssh keys, secrets age
INTEG = {"files": {}, "changes": [], "time": 0}
KEYS = {"keys": [], "time": 0}
SECRETS = {"files": [], "time": 0}


def hash_script(paths):
    # fixed list from the host config; quoted for the guest shell
    q = " ".join("'" + p.replace("'", "") + "'" for p in paths)
    return f"for f in {q}; do [ -f \"$f\" ] && sha256sum \"$f\"; done 2>/dev/null; true"


def collect_integrity(gs):
    cur = {}
    if FAKE:
        cur = {"host:/etc/ssh/sshd_config": "a1", "host:/etc/passwd": "b2", "106:/etc/traefik/dynamic/routes.yml": "c3" + ("x" if os.path.exists("/tmp/fake-drift") else "")}
    else:
        for l in run(["sh", "-c", hash_script(CONF["integrity_host"])], check=False).splitlines():
            h, _, f = l.partition("  ")
            if f: cur["host:" + f] = h
        for gid, g in gs.items():
            if not g["running"]: continue
            try:
                for l in in_guest(gid, g["type"], hash_script(CONF["integrity_guest"]), timeout=60).splitlines():
                    h, _, f = l.partition("  ")
                    if f: cur[f"{gid}:{f}"] = h
            except Exception:
                pass
    base = RSTATE.setdefault("baseline", {})
    if not base:
        RSTATE["baseline"] = dict(cur); save_rstate(); base = RSTATE["baseline"]
    seen = RSTATE.setdefault("change_seen", {})
    changes = []
    for k in sorted(set(cur) | set(base)):
        if cur.get(k) != base.get(k):
            seen.setdefault(k, time.time())
            changes.append({"key": k, "what": "changed" if k in cur and k in base else ("new" if k in cur else "gone"), "since": seen[k]})
        else:
            seen.pop(k, None)
    save_rstate()
    INTEG.update(files=cur, changes=changes, time=time.time())


def fingerprint(line):
    f = line.split()
    for i, part in enumerate(f):
        if part.startswith(("ssh-", "ecdsa-", "sk-")) and i + 1 < len(f):
            try:
                blob = base64.b64decode(f[i + 1])
                fp = "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
                return part, fp, " ".join(f[i + 2:])[:60]
            except Exception:
                return None
    return None


# ------------------------------------------------------------------ batch 2: Cloudflare edge + Tailscale API (read-only)
CLOUD = {"cf": {"error": "not collected yet"}, "ts": {"error": "not collected yet"}, "time": 0}


def _secret(name):
    p = os.path.join(ETC, name)
    return open(p).read().strip() if os.path.exists(p) else ""


def _http_json(url, data=None, headers=None, form=None, timeout=20):
    """Secrets only ever travel in headers/body, never on a command line."""
    body = None
    h = dict(headers or {})
    if form is not None:
        body = urllib.parse.urlencode(form).encode(); h["Content-Type"] = "application/x-www-form-urlencoded"
    elif data is not None:
        body = json.dumps(data).encode(); h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def _clean_err(e):
    t = str(e)
    for name in ("cf.token", "ts-oauth.secret"):
        v = _secret(name)
        if v: t = t.replace(v, "***")
    return t[:200]


def collect_cloudflare():
    tok = _secret("cf.token")
    if not tok: return {"error": "no token (/etc/strawhats-runner/cf.token)"}
    if FAKE:
        return {"time": time.time(), "requests": 35, "threats": 0, "hours": [0] * 20 + [3, 18, 12, 2],
                "events": [{"t": time.time() - 900, "action": "block", "source": "waf", "ip": "203.0.113.9", "country": "NL",
                            "host": "alert.devopscorp.co.uk", "path": "/wp-login.php"}], "countries": {"NL": 1}}
    now = time.time()
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 86400))
    q = """query($z:String!,$s:Time!){viewer{zones(filter:{zoneTag:$z}){
 fw: firewallEventsAdaptive(limit:50, filter:{datetime_geq:$s}, orderBy:[datetime_DESC]){datetime action source clientIP clientCountryName clientRequestHTTPHost clientRequestPath}
 http: httpRequests1hGroups(limit:48, filter:{datetime_geq:$s}, orderBy:[datetime_ASC]){dimensions{datetime} sum{requests threats}}}}}"""
    d = _http_json("https://api.cloudflare.com/client/v4/graphql",
                   data={"query": q, "variables": {"z": CONF["cloudflare_zone"], "s": since}},
                   headers={"Authorization": "Bearer " + tok})
    if d.get("errors"): return {"error": "; ".join(str(e.get("message")) for e in d["errors"])[:200]}
    zs = ((d.get("data") or {}).get("viewer") or {}).get("zones") or []
    z = zs[0] if zs else {}
    hours = [0] * 24
    req = thr = 0
    for g in z.get("http") or []:
        r, t = g["sum"]["requests"], g["sum"]["threats"]; req += r; thr += t
        try:
            ts = calendar.timegm(time.strptime(g["dimensions"]["datetime"][:19], "%Y-%m-%dT%H:%M:%S"))
            i = 23 - int((now - ts) // 3600)
            if 0 <= i < 24: hours[i] += r
        except Exception: pass
    evs, countries = [], {}
    for e in z.get("fw") or []:
        try: ts = calendar.timegm(time.strptime(e["datetime"][:19], "%Y-%m-%dT%H:%M:%S"))
        except Exception: ts = now
        evs.append({"t": ts, "action": e.get("action", ""), "source": e.get("source", ""), "ip": e.get("clientIP", ""),
                    "country": e.get("clientCountryName", ""), "host": e.get("clientRequestHTTPHost", ""),
                    "path": (e.get("clientRequestPath") or "")[:80]})
        c = e.get("clientCountryName") or "?"; countries[c] = countries.get(c, 0) + 1
    return {"time": now, "requests": req, "threats": thr, "hours": hours, "events": evs, "countries": countries}


def collect_tailscale():
    cid, sec = _secret("ts-oauth.id"), _secret("ts-oauth.secret")
    if not (cid and sec): return {"error": "no OAuth client (/etc/strawhats-runner/ts-oauth.id + .secret)"}
    if FAKE:
        return {"time": time.time(), "devices": [{"id": "1", "name": "strawhats", "ip": "100.64.0.1", "os": "linux", "online": True,
                 "last_seen": time.time(), "expires": None, "key_expiry_disabled": True, "update": False, "authorized": True,
                 "client_version": "1.90.0", "tags": [], "user": "me"}]}
    at = _http_json("https://api.tailscale.com/api/v2/oauth/token", form={"client_id": cid, "client_secret": sec}).get("access_token")
    if not at: return {"error": "token exchange failed"}
    d = _http_json("https://api.tailscale.com/api/v2/tailnet/-/devices?fields=all", headers={"Authorization": "Bearer " + at})
    def ts(v):
        if not v or v.startswith("0001"): return None
        try: return calendar.timegm(time.strptime(v[:19], "%Y-%m-%dT%H:%M:%S"))
        except Exception: return None
    out = []
    for x in d.get("devices", []):
        ls = ts(x.get("lastSeen"))
        out.append({"id": x.get("nodeId") or x.get("id"), "name": (x.get("name") or "").split(".")[0] or x.get("hostname", ""),
                    "ip": next((a for a in x.get("addresses", []) if "." in a), ""), "os": x.get("os", ""),
                    "online": bool(x.get("connectedToControl")) or (ls is not None and time.time() - ls < 300),
                    "last_seen": ls, "expires": ts(x.get("expires")), "key_expiry_disabled": bool(x.get("keyExpiryDisabled")),
                    "update": bool(x.get("updateAvailable")), "authorized": bool(x.get("authorized", True)),
                    "client_version": (x.get("clientVersion") or "").split("-")[0], "tags": x.get("tags") or [],
                    "user": x.get("user", "")})
    return {"time": time.time(), "devices": out}


def collect_cloud():
    CLOUD["time"] = time.time()
    for k, fn in (("cf", collect_cloudflare), ("ts", collect_tailscale)):
        try: CLOUD[k] = fn()
        except Exception as e: CLOUD[k] = {"error": _clean_err(e), "time": time.time()}


def collect_keys(gs):
    out = []
    script = 'for f in /root/.ssh/authorized_keys /home/*/.ssh/authorized_keys; do [ -f "$f" ] && sed "s|^|$f |" "$f"; done 2>/dev/null; true'
    srcs = [("host", lambda: run(["sh", "-c", script.replace("/root/.ssh/authorized_keys", "/etc/pve/priv/authorized_keys")], check=False))]
    for gid, g in gs.items():
        if g["running"]: srcs.append((gid, lambda gid=gid, g=g: in_guest(gid, g["type"], script, timeout=60)))
    for where, fn in srcs:
        try:
            txt = fn() if not FAKE else "/root/.ssh/authorized_keys ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl shelin@mac\n"
        except Exception:
            continue
        for l in txt.splitlines():
            path, _, rest = l.partition(" ")
            fp = fingerprint(rest)
            if fp: out.append({"where": where, "file": path, "type": fp[0], "fp": fp[1], "comment": fp[2]})
    KEYS.update(keys=out, time=time.time())


def stat_script(globs):
    q = " ".join(g.replace("'", "").replace(" ", "") for g in globs)
    return f"for f in {q}; do [ -f \"$f\" ] && stat -c '%Y %n' \"$f\"; done 2>/dev/null; true"


def collect_secrets(gs):
    out = []
    srcs = [("host", CONF["secrets_host"])] + [(g, p) for g, p in CONF["secrets_guest"].items() if g in gs and gs[g]["running"]]
    for where, globs in srcs:
        try:
            txt = (run(["sh", "-c", stat_script(globs)], check=False) if where == "host"
                   else in_guest(where, gs[where]["type"], stat_script(globs), timeout=60)) if not FAKE else f"{int(time.time()) - 200 * 86400} /etc/authelia/secrets/jwt\n{int(time.time()) - 3600} /etc/strawhats-runner/totp.secret\n"
        except Exception:
            continue
        for l in txt.splitlines():
            t, _, f = l.partition(" ")
            if t.isdigit(): out.append({"where": where, "file": f, "mtime": int(t)})
    SECRETS.update(files=out, time=time.time())


TRIVY = {"images": [], "time": 0}
TRIVY_SCRIPT = r"""command -v trivy >/dev/null || { echo NOTRIVY; exit 0; }
for i in $(docker images --format '{{.Repository}}:{{.Tag}}' | grep -v '<none>' | sort -u); do
  echo "IMG $i"
  trivy image --quiet --scanners vuln --severity HIGH,CRITICAL --format json "$i" 2>/dev/null | python3 -c 'import json,sys; t=sys.stdin.read(); d=json.loads(t) if t.strip() else {}; v=[x for r in (d.get("Results") or []) for x in (r.get("Vulnerabilities") or [])]; c=[x for x in v if x["Severity"]=="CRITICAL"]; print("SUM", len(c), len(v)-len(c), " ".join(sorted({x["VulnerabilityID"] for x in c})[:5]))'
done"""


def collect_trivy(gs):
    imgs, any_trivy = [], False
    for gid in ("100", "102"):
        g = gs.get(gid)
        if not g or not g["running"]: continue
        try:
            txt = in_guest(gid, g["type"], TRIVY_SCRIPT, timeout=1800) if not FAKE else "NOTRIVY"
        except Exception:
            continue
        if "NOTRIVY" in txt: continue
        any_trivy, cur = True, None
        for l in txt.splitlines():
            if l.startswith("IMG "): cur = l[4:].strip()
            elif l.startswith("SUM ") and cur:
                f = l.split()
                imgs.append({"guest": gid, "image": cur, "critical": int(f[1]), "high": int(f[2]), "top": f[3:]})
    TRIVY.update(images=imgs, installed=any_trivy, time=time.time())


# ------------------------------------------------------------------ tripwires
TRIP = {"deployed": [], "time": 0}


def job_tripwires(p, log, live):
    gs = guests()
    user = CONF["honey_user"]
    decoy = ("# old credentials - DO NOT USE (migrated 2025)\n"
             f"proxmox  {user} / {secrets.token_urlsafe(10)}\n"
             f"wiki     {user} / {secrets.token_urlsafe(10)}\n"
             f"ssh      {user}@192.168.0.100  key: id_backup_admin\n")
    targets = [g for g, v in gs.items() if v["running"]]
    log(f"place a decoy file /root/old-passwords.txt on the host and {len(targets)} guests, naming the honey account '{user}'")
    log("any login attempt with that account (SSH, Authelia, Proxmox) trips the alarm")
    if not live:
        return {"dry": True, "targets": targets}
    tmp = os.path.join(ETC, "decoy.txt")
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f: f.write(decoy)
    done = []
    try:
        run(["install", "-m", "600", tmp, "/root/old-passwords.txt"], log); done.append("host")
        for gid in targets:
            try:
                if gs[gid]["type"] == "lxc":
                    run(["pct", "push", gid, tmp, "/root/old-passwords.txt", "--perms", "600"], log)
                else:
                    with open(tmp) as fh:
                        if not FAKE:
                            subprocess.run(["qm", "guest", "exec", gid, "--pass-stdin", "1", "--", "sh", "-c",
                                            "umask 077; cat > /root/old-passwords.txt"], stdin=fh, capture_output=True, timeout=60)
                    log(f"decoy placed in {gid}")
                done.append(gid)
            except Exception as e:
                log(f"{gid}: {e}")
    finally:
        os.remove(tmp)
    RSTATE["tripwires"] = {"deployed": done, "time": time.time(), "user": user}; save_rstate()
    return {"deployed": done}


# ------------------------------------------------------------------ auto-patch with auto-rollback
AUTOPATCH = {"last": None}


def autopatch_due():
    hh, mm = map(int, CONF["autopatch"]["time"].split(":"))
    now = time.localtime()
    today = time.strftime("%Y-%m-%d")
    return (now.tm_hour, now.tm_min) >= (hh, mm) and RSTATE.get("autopatch_day") != today


def backup_running():
    """True while a vzdump backup runs on this host (the nightly PBS backup, or a manual one)."""
    if FAKE: return False
    out = run(["pgrep", "-af", "vzdump"], None, 20, check=False)
    return any("vzdump" in l and "pgrep" not in l for l in out.splitlines())


def run_autopatch(force=False):
    mode = CONF["modes"].get("autopatch", "off")
    if mode == "off" or (not force and not autopatch_due()): return
    live = mode == "live"
    if not force and backup_running():
        hh, mm = map(int, CONF["autopatch"]["time"].split(":"))
        waited = (time.localtime().tm_hour * 60 + time.localtime().tm_min) - (hh * 60 + mm)
        if waited < CONF["autopatch"].get("wait_for_backup_minutes", 60):
            return                                            # try again on the next loop (every few seconds)
        RSTATE["autopatch_day"] = time.strftime("%Y-%m-%d")
        report = {"time": time.time(), "live": live, "guests": {},
                  "skipped": f"a backup was still running {waited} min after {CONF['autopatch']['time']}; nothing patched tonight",
                  "log": [time.strftime("%H:%M:%S ") + "skipped: backup still running"]}
        AUTOPATCH["last"] = report; RSTATE["autopatch_last"] = report; save_rstate()
        return
    RSTATE["autopatch_day"] = time.strftime("%Y-%m-%d"); save_rstate()
    lines, report = [], {"time": time.time(), "live": live, "guests": {}}
    def lg(x): lines.append(time.strftime("%H:%M:%S ") + str(x)[:300])
    gs = guests()
    for gid in CONF["autopatch"]["guests"]:
        g = gs.get(gid)
        if not g or not g["running"] or gid in CONF["guided_updates"]:
            report["guests"][gid] = {"skipped": "not running or guided"}; continue
        before = health_checks(gid)
        lg(f"== {gid}: health before: " + ", ".join(f"{c['name']} {'ok' if c['ok'] else 'FAIL'}" for c in before))
        try:
            r = job_update({"guest": gid, "scope": "security"}, g, lg, live)
        except Exception as e:
            report["guests"][gid] = {"error": str(e)[:200]}; lg(f"{gid} update failed: {e}"); continue
        if not live or not r.get("installed"):
            report["guests"][gid] = dict(r, health="unchanged"); continue
        time.sleep(CONF["autopatch"]["settle_seconds"] if not FAKE else 0)
        after = health_checks(gid)
        broke = [c["name"] for c, b in zip(after, before) if b["ok"] and not c["ok"]]
        if broke:
            lg(f"{gid}: health got WORSE after patching ({', '.join(broke)}) - rolling back to {r['snapshot']}")
            try:
                job_snapshot({"guest": gid, "action": "rollback", "name": r["snapshot"]}, guests()[gid], lg, True)
                again = health_checks(gid)
                r.update(rolled_back=True, broke=broke, healthy_after_rollback=all(c["ok"] for c in again))
            except Exception as e:
                r.update(rolled_back=False, broke=broke, rollback_error=str(e)[:200])
        else:
            r["health"] = "ok"
        report["guests"][gid] = r
    report["log"] = lines[-200:]
    AUTOPATCH["last"] = report
    RSTATE["autopatch_last"] = report; save_rstate()


def inventory():
    gs = guests()
    if time.time() - PKGS["time"] > CONF["packages_minutes"] * 60:
        collect_packages(gs)
    if CONF["modes"]["network"] != "off" and time.time() - NET["time"] > CONF["network_scan_minutes"] * 60:
        try: network_scan()
        except Exception: pass
    if CONF["modes"]["scans"] != "off" and time.time() - LYNIS["time"] > 86400:
        try: lynis_scan()
        except Exception: pass
    if time.time() - HEALTH["time"] > 55:
        try: health_checks()
        except Exception: pass
    if CONF["modes"].get("integrity", "off") != "off" and time.time() - INTEG["time"] > 600:
        try: collect_integrity(gs)
        except Exception: pass
    if time.time() - KEYS["time"] > 3600:
        try: collect_keys(gs)
        except Exception: pass
    if time.time() - SECRETS["time"] > 3600:
        try: collect_secrets(gs)
        except Exception: pass
    if time.time() - CLOUD["time"] > CONF["cloud_minutes"] * 60:
        collect_cloud()
    if CONF["modes"]["scans"] != "off" and time.time() - TRIVY["time"] > 86400:
        try: collect_trivy(gs)
        except Exception: pass
    b = backups()
    return {
        "time": time.time(), "modes": CONF["modes"], "locked_until": RSTATE.get("locked_until", 0),
        "policy": {"guided_updates": CONF["guided_updates"], "no_stop": CONF["no_stop"], "no_backup": CONF["no_backup"]},
        "guests": {gid: dict(g, snapshots=snapshots(gid, g),
                             backups=[{"time": x["time"], "size": x["size"]} for x in b.get(gid, [])[-10:]],
                             backup_count=len(b.get(gid, [])),
                             packages=PKGS["data"].get(gid)) for gid, g in gs.items()},
        "host_packages": PKGS["data"].get("host"), "packages_time": PKGS["time"],
        "network": NET, "lynis": LYNIS, "trivy": TRIVY,
        "health": HEALTH, "integrity": {"changes": INTEG["changes"], "count": len(INTEG["files"]), "time": INTEG["time"],
                                        "baseline": bool(RSTATE.get("baseline"))},
        "keys": KEYS, "secrets": SECRETS, "cloudflare": CLOUD["cf"], "ts_api": CLOUD["ts"], "tripwires": RSTATE.get("tripwires"), "honey_user": CONF["honey_user"],
        "autopatch": {"config": CONF["autopatch"], "last": RSTATE.get("autopatch_last")},
    }


# ------------------------------------------------------------------ jobs
MODULE = {"tripwires": "tripwires", "accept_change": "integrity", "autopatch_now": "autopatch", "health_now": "scans",
          "update": "updates", "snapshot": "snapshots", "power": "power", "backup": "backups",
          "drill": "drill", "scan_network": "network", "known_device": "network", "lynis": "scans", "silence": "maintenance"}
NEEDS_CODE_EVEN_DRY = {"known_device", "silence"}
READ_ONLY = {"scan_network", "lynis", "health_now"}          # only look, never change: no code needed


def stamp():
    return time.strftime("%Y%m%d-%H%M")


def job_update_many(p, log, live):
    gs, results = guests(), {}
    ids = [str(x) for x in p.get("guests", [])][:20]
    if not ids: raise RuntimeError("no guests selected")
    for gid in ids:
        if not ID_RE.match(gid) or gid not in gs: raise RuntimeError(f"unknown guest {gid}")
    for gid in ids:
        log(f"==== guest {gid} ({gs[gid]['name']}) ====")
        sub = {"guest": gid, "scope": p.get("scope"), "pkgs": (p.get("pkgs") or {}).get(gid, [])}
        try:
            if not gs[gid]["running"]: raise RuntimeError("guest is not running")
            results[gid] = job_update(sub, gs[gid], log, live)
        except Exception as e:
            log(f"guest {gid} FAILED: {e}")
            results[gid] = {"error": str(e)[:200]}
    failed = [g for g, r in results.items() if r.get("error")]
    if failed and len(failed) == len(ids):
        raise RuntimeError("all guests failed: " + "; ".join(f"{g}: {results[g]['error']}" for g in failed))
    return {"guests": results, "failed": failed}


def job_update(p, g, log, live):
    gid = p["guest"]
    if gid in CONF["guided_updates"]:
        raise RuntimeError(f"guest {gid} uses the guided update procedure (wiki), not one-click")
    scope = p.get("scope")
    if scope not in ("security", "all", "selected"):
        raise RuntimeError("bad scope")
    log(f"[1] refresh package lists and list pending packages in {gid}")
    if live:  # fresh lists first, so the job sees the same updates the install step will see
        in_guest(gid, g["type"], "export DEBIAN_FRONTEND=noninteractive; apt-get update -q >/dev/null 2>&1; true", None, 600)
    pending = parse_inst(in_guest(gid, g["type"], APT_SIM, log, 120))
    names = {x["name"] for x in pending}
    if scope == "selected":
        want = [n for n in p.get("pkgs", []) if isinstance(n, str) and NAME_RE.match(n)]
        bad = [n for n in want if n not in names]
        if bad: raise RuntimeError(f"not pending in this guest: {' '.join(bad[:10])}")
        pk = want
    elif scope == "security":
        pk = [x["name"] for x in pending if x["security"]]
    else:
        pk = [x["name"] for x in pending]
    if not pk:
        log("nothing to install"); return {"installed": 0}
    snap = f"sc-upd-{stamp()}"
    log(f"[2] snapshot {gid} as {snap}")
    log(f"[3] install {len(pk)} package(s): {' '.join(pk[:40])}{' …' if len(pk) > 40 else ''}")
    log("[4] check whether a reboot is needed")
    if not live:
        log("DRY RUN: nothing was changed"); return {"dry": True, "would_install": pk, "snapshot": snap}
    snapshot_create(gid, g, snap, log)
    # every name is an already-installed package that apt lists as upgradable (validated above), so a plain
    # install upgrades it AND pulls any new dependency it needs (otherwise apt keeps it back)
    script = ("export DEBIAN_FRONTEND=noninteractive; apt-get update -q && "
              "apt-get install -y -q -o Dpkg::Options::=--force-confold -o Dpkg::Options::=--force-confdef "
              + " ".join(pk) + "; rc=$?; [ -f /var/run/reboot-required ] && echo REBOOT-REQUIRED; exit $rc")
    out = in_guest(gid, g["type"], script, log, 3600)
    after = parse_inst(in_guest(gid, g["type"], APT_SIM, None, 120))
    left = [x["name"] for x in after if x["name"] in set(pk)]
    newer = [x["name"] for x in after if x["security"] and x["name"] not in set(pk)]
    if newer:
        log(f"note: {len(newer)} more security update(s) appeared after the refresh: {' '.join(newer[:40])} (run again)")
    if left:
        log(f"still pending after the update ({len(left)}): {' '.join(left[:40])}")
    log(f"[5] done: {len(pk) - len(left)} of {len(pk)} upgraded" + (" · REBOOT NEEDED" if "REBOOT-REQUIRED" in out else ""))
    if len(pk) - len(left) > 0:
        prune_update_snapshots(gid, g, log)
    return {"installed": len(pk) - len(left), "requested": len(pk), "still_pending": left[:40],
            "snapshot": snap, "reboot_required": "REBOOT-REQUIRED" in out}


def prune_update_snapshots(gid, g, log):
    """Keep the newest N sc-upd-* snapshots of a guest; delete older ones. Never touches other snapshots."""
    keep = int(CONF.get("keep_update_snapshots", 2))
    if keep < 1 or (g["type"] != "lxc" and has_passthrough(gid)): return     # PBS (zvol snapshots): guided only
    try:
        out = run(["pct" if g["type"] == "lxc" else "qm", "listsnapshot", gid], None, 60)
        names = sorted(set(re.findall(r"\bsc-upd-\d{8}-\d{4,6}\b", out)))
        for name in names[:-keep]:
            log(f"[6] prune old snapshot {name} (keeping newest {keep})")
            run(["pct" if g["type"] == "lxc" else "qm", "delsnapshot", gid, name], log, 600)
    except Exception as e:
        log(f"snapshot prune skipped: {str(e)[:150]}")


def snapshot_create(gid, g, name, log):
    if g["type"] == "lxc":
        run(["pct", "snapshot", gid, name, "--description", "security command"], log)
    elif has_passthrough(gid):
        ds = zvols(gid)
        if not ds: raise RuntimeError("no ZFS disks found to snapshot")
        for d in ds: run(["zfs", "snapshot", f"{d}@{name}"], log)
    else:
        run(["qm", "snapshot", gid, name, "--description", "security command"], log)


def job_snapshot(p, g, log, live):
    gid, act = p["guest"], p.get("action")
    if act == "create":
        name = f"sc-manual-{stamp()}"
        log(f"create snapshot {name} of {gid}")
        if live: snapshot_create(gid, g, name, log)
        return {"snapshot": name, "dry": not live}
    name = p.get("name", "")
    if not SNAP_RE.match(name):
        raise RuntimeError("only snapshots made by the control centre (sc-…) can be rolled back or deleted here")
    snaps = snapshots(gid, g)
    if name not in [s["name"] for s in snaps]:
        raise RuntimeError("snapshot not found")
    if act == "delete":
        log(f"delete snapshot {name} of {gid}")
        if live:
            if g["type"] == "lxc": run(["pct", "delsnapshot", gid, name], log)
            elif has_passthrough(gid):
                for d in zvols(gid): run(["zfs", "destroy", f"{d}@{name}"], log)
            else: run(["qm", "delsnapshot", gid, name], log)
        return {"deleted": name, "dry": not live}
    if act == "rollback":
        if snaps[-1]["name"] != name:
            raise RuntimeError("only the newest snapshot can be rolled back to (protects newer ones)")
        was = g["running"]
        log(f"roll back {gid} to {name}: shut down, roll back, start again" if was else f"roll back {gid} to {name}")
        if live:
            tool = "pct" if g["type"] == "lxc" else "qm"
            if was: run([tool, "shutdown", gid, "--timeout", "120"], log, check=False); run([tool, "stop", gid], log, check=False)
            if g["type"] == "lxc": run(["pct", "rollback", gid, name], log)
            elif has_passthrough(gid):
                for d in zvols(gid): run(["zfs", "rollback", f"{d}@{name}"], log)
            else: run(["qm", "rollback", gid, name], log)
            if was: run([tool, "start", gid], log)
        return {"rolled_back": name, "dry": not live}
    raise RuntimeError("bad snapshot action")


def job_power(p, g, log, live):
    gid, act = p["guest"], p.get("action")
    if act not in ("start", "shutdown", "reboot"): raise RuntimeError("bad power action")
    if act == "shutdown" and gid in CONF["no_stop"]:
        raise RuntimeError(f"guest {gid} can't be shut down from here (it runs the control centre or the front door); use reboot")
    tool = "pct" if g["type"] == "lxc" else "qm"
    args = [tool, act, gid] + (["--timeout", "180"] if act == "shutdown" else [])
    log(f"{act} {gid}")
    if live: run(args, log, timeout=300)
    return {"action": act, "dry": not live}


def job_backup(p, g, log, live):
    gid = p["guest"]
    if gid in CONF["no_backup"]: raise RuntimeError(f"guest {gid} is not backed up (by design)")
    args = ["vzdump", gid, "--storage", CONF["backup_storage"], "--mode", "snapshot", "--notes-template", "security command {{guestname}}"]
    log("back up now to " + CONF["backup_storage"])
    if live: run(args, log, timeout=7200)
    return {"dry": not live}


def free_drill_id():
    used = set(guests())
    for i in range(CONF["drill_ids"][0], CONF["drill_ids"][1] + 1):
        if str(i) not in used: return str(i)
    raise RuntimeError("no free sandbox id")


def job_drill(p, g, log, live):
    gid = p["guest"]
    b = backups().get(gid)
    if not b: raise RuntimeError("no backup found for this guest")
    vol, nid = b[-1]["volid"], free_drill_id()
    log(f"restore {vol} into sandbox {nid} with its network UNPLUGGED, start it, check it, delete it")
    if not live: return {"dry": True, "volid": vol, "sandbox": nid}
    t0 = time.time()
    try:
        if g["type"] == "lxc":
            run(["pct", "restore", nid, vol, "--storage", CONF["restore_storage"], "--unique", "1", "--start", "0"], log, timeout=7200)
            cfg = run(["pct", "config", nid])
            for k in re.findall(r"^(net\d+):", cfg, re.M): run(["pct", "set", nid, "--delete", k], log)
            run(["pct", "set", nid, "--onboot", "0"], log)
            run(["pct", "start", nid], log)
            ok = False
            for _ in range(36):
                time.sleep(5)
                if FAKE or subprocess.run(["pct", "exec", nid, "--", "true"], capture_output=True).returncode == 0: ok = True; break
        else:
            run(["qmrestore", vol, nid, "--storage", CONF["restore_storage"], "--unique", "1", "--start", "0"], log, timeout=7200)
            cfg = run(["qm", "config", nid])
            for k, v in re.findall(r"^(net\d+): (.*)$", cfg, re.M):
                run(["qm", "set", nid, f"--{k}", v + ",link_down=1"], log)
            run(["qm", "set", nid, "--onboot", "0"], log)
            run(["qm", "start", nid], log)
            ok = False
            for _ in range(60):
                time.sleep(5)
                if FAKE or subprocess.run(["qm", "agent", nid, "ping"], capture_output=True).returncode == 0: ok = True; break
        took = int(time.time() - t0)
        log(f"sandbox {'BOOTED ✓' if ok else 'did NOT come up ✗'} after {took}s")
        return {"ok": ok, "seconds": took, "volid": vol}
    finally:
        tool = "pct" if g["type"] == "lxc" else "qm"
        run([tool, "stop", nid], log, check=False)
        run([tool, "destroy", nid, "--purge", "1"] + (["--destroy-unreferenced-disks", "1"] if tool == "qm" else []), log, check=False)
        log(f"sandbox {nid} deleted")


def job_known(p, log, live):
    mac, name = str(p.get("mac", "")).upper(), str(p.get("name", ""))[:40]
    if not MAC_RE.match(mac): raise RuntimeError("bad MAC")
    name = re.sub(r"[^A-Za-z0-9 ._'-]", "", name) or "known device"
    log(f"mark {mac} as known: {name}")
    if live:
        RSTATE.setdefault("known_devices", {})[mac] = name; save_rstate()
        for d in NET["devices"]:
            if d["mac"] == mac: d["known"], d["label"] = True, name
    return {"mac": mac, "name": name}


def execute(job):
    log = Log(job)
    t, p = job.get("type"), job.get("params") or {}
    mod = MODULE.get(t)
    if not mod:
        return log.flush("rejected", {"error": "unknown job type"})
    mode = CONF["modes"].get(mod, "off")
    if mode == "off":
        return log.flush("rejected", {"error": f"module '{mod}' is switched off on the host"})
    live = mode == "live" and not job.get("dry")
    if (live or t in NEEDS_CODE_EVEN_DRY) and t not in READ_ONLY:
        ok, why = check_code(job.get("code"))
        if not ok:
            log(f"code rejected: {why}")
            return log.flush("rejected", {"error": why})
    try:
        if t == "health_now":
            res = {"checks": health_checks()}
        elif t == "tripwires":
            res = job_tripwires(p, log, live)
        elif t == "accept_change":
            key = str(p.get("key", ""))
            cur_keys = {c["key"] for c in INTEG["changes"]}
            if key != "ALL" and key not in cur_keys: raise RuntimeError("no such change")
            log(f"accept change(s): {key}")
            if live:
                base = RSTATE.setdefault("baseline", {})
                for k in (cur_keys if key == "ALL" else {key}):
                    if k in INTEG["files"]: base[k] = INTEG["files"][k]
                    else: base.pop(k, None)
                save_rstate(); INTEG["time"] = 0
            res = {"accepted": key}
        elif t == "autopatch_now":
            log("run tonight's auto-patch now (same rules: snapshot, security updates, health check, auto-rollback)")
            run_autopatch(force=True)
            res = {"report": RSTATE.get("autopatch_last", {}).get("guests")}
        elif t in ("scan_network", "lynis"):
            (network_scan if t == "scan_network" else lynis_scan)(log)
            res = {"done": True}
        elif t == "update":
            res = job_update_many(p, log, live)
        elif t == "known_device":
            res = job_known(p, log, live)
        elif t == "silence":
            g = str(p.get("guest", ""))
            mins = int(p.get("minutes", 0))
            if mins not in (30, 60, 120) or not (ID_RE.match(g) or g == "host"): raise RuntimeError("bad silence request")
            log(f"{'approved' if live else 'DRY RUN'}: silence alerts for {g} for {mins} minutes")
            res = {"approved": live, "guest": g, "minutes": mins}
        else:
            gid = str(p.get("guest", ""))
            gs = guests()
            if not ID_RE.match(gid) or gid not in gs: raise RuntimeError("unknown guest")
            g = gs[gid]
            res = {"snapshot": job_snapshot, "power": job_power,
                   "backup": job_backup, "drill": job_drill}[t](p, g, log, live)
        if t in ("update", "autopatch_now", "snapshot") and live:
            PKGS["time"] = 0                       # refresh package lists right after a change
        res = dict(res or {}, live=live)
        log("finished" + ("" if live else " (dry run)"))
        log.flush("done", res)
    except Exception as e:
        log(f"FAILED: {e}")
        log.flush("failed", {"error": str(e)[:300], "live": live})


# ------------------------------------------------------------------ fake Proxmox for testing
def fake(args):
    a = " ".join(args)
    if args[:2] == ["pct", "list"]:
        return "VMID Status Lock Name\n103 running wikijs\n104 running docs-automation\n106 running edge\n"
    if args[:2] == ["qm", "list"]:
        return " VMID NAME STATUS MEM(MB) BOOTDISK(GB) PID\n 100 Monitoring running 8192 32.00 1\n 102 immich running 8192 55.00 2\n 105 pbs running 4096 32.00 3\n"
    if args[:2] == ["qm", "config"]:
        if args[2] == "105": return "scsi0: one_piece:vm-105-disk-0,size=32G\nscsi1: /dev/disk/by-id/ata-X,backup=0\nscsi2: one_piece:vm-105-disk-1,size=32G\n"
        return "scsi0: one_piece:vm-%s-disk-0,size=32G\nnet0: virtio=BC:24:11:00:00:01,bridge=vmbr0\n" % args[2]
    if args[:2] == ["pvesm", "path"]: return "/dev/zvol/vm_storage/" + args[2].split(":")[1] + "\n"
    if args[:2] == ["pvesm", "list"]:
        return "Volid Format Type Size VMID\npbs-ssd:backup/vm/100/2026-12-12T01:00:05Z pbs-vm backup 34359738368 100\npbs-ssd:backup/ct/103/2026-12-12T01:02:11Z pbs-ct backup 2147483648 103\npbs-ssd:backup/vm/102/2026-12-12T01:04:01Z pbs-vm backup 59055800320 102\n"
    if "listsnapshot" in a: return "`-> sc-upd-20261210-0300 2026-12-10 03:00:12 security command\n `-> current You are here!\n"
    if args[0] == "zfs" and args[1] == "list": return "%s@pre-ki36\t1796500000\n" % args[-1]
    if args[0] == "nmap":
        return ('<nmaprun><host><status state="up"/><address addr="192.168.0.1" addrtype="ipv4"/><address addr="AA:BB:CC:00:00:01" addrtype="mac" vendor="Sky"/></host>'
                '<host><status state="up"/><address addr="192.168.0.38" addrtype="ipv4"/><address addr="AA:BB:CC:00:00:38" addrtype="mac" vendor="Intel"/></host>'
                '<host><status state="up"/><address addr="192.168.0.57" addrtype="ipv4"/><address addr="DE:AD:BE:EF:00:57" addrtype="mac" vendor="Unknown"/></host>'
                '<host><status state="up"/><address addr="192.168.0.100" addrtype="ipv4"/></host></nmaprun>')
    if "apt-get -s" in a:
        return ("Inst libssl3t64 [3.5.1-1] (3.5.4-1~deb13u1 Debian-Security:13/stable-security [amd64])\n"
                "Inst curl [8.14.1-2] (8.14.1-2+deb13u1 Debian-Security:13/stable-security [amd64])\n"
                "Inst tzdata [2025b-4] (2025c-0+deb13u1 Debian:13.3/stable [all])\n")
    if "apt-get install" in a: return "Setting up libssl3t64 ...\nREBOOT-REQUIRED\n"
    return ""


# ------------------------------------------------------------------ main loop
def setup():
    os.makedirs(ETC, mode=0o700, exist_ok=True)
    os.chmod(ETC, 0o700)
    if not os.path.exists(TOKEN_FILE):
        with open(os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT, 0o600), "w") as f: f.write(secrets.token_hex(32))
        print("runner token created:", TOKEN_FILE)
    if not os.path.exists(CONF_FILE):
        with open(os.open(CONF_FILE, os.O_WRONLY | os.O_CREAT, 0o600), "w") as f: json.dump(DEFAULT_CONF, f, indent=2)
        print("config created (all action modules in DRY RUN):", CONF_FILE)
    if os.path.exists(TOTP_FILE):
        print("TOTP secret already exists - not shown again. Delete", TOTP_FILE, "and re-run --setup to make a new one."); return
    sec = base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
    with open(os.open(TOTP_FILE, os.O_WRONLY | os.O_CREAT, 0o600), "w") as f: f.write(sec)
    print("\nAdd this to your authenticator app (manual entry, time-based, 6 digits, SHA1).")
    print("Account: STRAWHATS control   Key:", " ".join(sec[i:i + 4] for i in range(0, len(sec), 4)))
    print("This is shown ONCE. Do not paste it anywhere else.\n")


def main():
    global TOKEN
    if "--setup" in sys.argv: return setup()
    TOKEN = open(TOKEN_FILE).read().strip()
    last_inv = 0
    print("STRAWHATS runner started · modes:", CONF["modes"], flush=True)
    while True:
        try:
            run_autopatch()
        except Exception as e:
            print("autopatch:", str(e)[:200], flush=True)
        try:
            if time.time() - last_inv > CONF["inventory_seconds"]:
                api("/api/runner/inventory", inventory(), timeout=60); last_inv = time.time()
            for job in api("/api/runner/poll").get("jobs", []):
                execute(job)
                last_inv = 0
        except Exception as e:
            print("runner loop:", str(e)[:200], flush=True)
        time.sleep(4)


if __name__ == "__main__":
    main()
