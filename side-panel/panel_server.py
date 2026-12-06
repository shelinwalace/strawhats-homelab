"""STRAWHATS Reactor panel server.

Runs on Luffy. Python standard library only: nothing to pip install.

  py panel_server.py          live data from the lab
  py panel_server.py --demo   made-up data with the same shape, to check the look

How it works:
  * keeps `ssh -N -L ...` open to the monitoring VM (host "grafana" in ~/.ssh/config),
    so Prometheus and Loki are reachable on 127.0.0.1 without opening anything on the lab;
  * a background thread asks Prometheus for everything in queries.json every few seconds
    (24-hour histories only every few minutes) and keeps the answers in memory;
  * the page asks this server for /api/lab, so the browser never talks to the lab directly.

Endpoints (127.0.0.1 only):  /  (the panel)   /api/lab   /api/health
"""
import argparse
import json
import math
import os
import random
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))


def load(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as f:
        return json.load(f)


CONFIG = load("config.json")
QUERIES = load("queries.json")

STATE = {"data": None, "updated": 0, "error": "starting"}
LOCK = threading.Lock()


# ---------------------------------------------------------------- talking to Prometheus and Loki

def http_json(url, timeout=8):
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.load(resp)


def prom(path, params):
    url = f"{CONFIG['prometheus_url']}/api/v1/{path}?{urllib.parse.urlencode(params)}"
    body = http_json(url)
    if body.get("status") != "success":
        raise RuntimeError(body.get("error", "prometheus error"))
    return body["data"]["result"]


def sub(q):
    return q.replace("$HOST", QUERIES["host"])


def fetch_scalars():
    out = {}
    for key, q in QUERIES["scalars"].items():
        try:
            res = prom("query", {"query": sub(q)})
            out[key] = float(res[0]["value"][1]) if res else None
        except Exception:
            out[key] = None
    return out


def fetch_vectors():
    out = {}
    for key, q in QUERIES["vectors"].items():
        try:
            res = prom("query", {"query": sub(q)})
            out[key] = [{"labels": r["metric"], "value": float(r["value"][1])} for r in res]
        except Exception:
            out[key] = []
    return out


def fetch_ranges():
    out, now = {}, time.time()
    for key, r in QUERIES["ranges"].items():
        try:
            res = prom("query_range", {"query": sub(r["query"]), "start": now - r["hours"] * 3600,
                                       "end": now, "step": r["step"]})
            out[key] = [{"labels": s["metric"], "values": [[float(t), float(v)] for t, v in s["values"]]} for s in res]
        except Exception:
            out[key] = []
    return out


def fetch_heartbeat():
    try:
        url = f"{CONFIG['loki_url']}/loki/api/v1/query?" + urllib.parse.urlencode({"query": CONFIG["loki_heartbeat_query"]})
        res = http_json(url)["data"]["result"]
        return float(res[0]["value"][1]) if res else 0.0
    except Exception:
        return None


def poller():
    ranges, ranges_at = {}, 0.0
    while True:
        try:
            if time.time() - ranges_at > CONFIG["range_refresh_seconds"] or not ranges:
                ranges, ranges_at = fetch_ranges(), time.time()
            data = {"scalars": fetch_scalars(), "vectors": fetch_vectors(), "ranges": ranges,
                    "heartbeat": fetch_heartbeat()}
            ok = any(v is not None for v in data["scalars"].values())
            with LOCK:
                STATE.update(data=data, updated=time.time(), error=None if ok else "no answer from Prometheus")
        except Exception as exc:
            with LOCK:
                STATE["error"] = str(exc)
        time.sleep(CONFIG["refresh_seconds"])


class Tunnel(threading.Thread):
    """Keeps the SSH tunnel to the monitoring VM open, and restarts it if it drops."""
    daemon = True

    def run(self):
        t = CONFIG["ssh_tunnel"]
        cmd = ["ssh", "-N", "-o", "BatchMode=yes", "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=30"]
        for fwd in t["forwards"]:
            cmd += ["-L", fwd]
        cmd.append(t["ssh_host"])
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        while True:
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
            proc.wait()
            time.sleep(10)


# ---------------------------------------------------------------- demo data (same shape as the real thing)

T0 = time.time()


def w(period, lo, hi, ph=0.0):
    t = time.time() - T0
    return lo + (hi - lo) * (0.5 + 0.5 * math.sin(2 * math.pi * t / period + ph)) + random.uniform(-0.5, 0.5)


def demo():
    now = time.time()
    ids = [("qemu/100", "Monitoring"), ("qemu/102", "immich"), ("qemu/105", "pbs"),
           ("lxc/103", "wikijs"), ("lxc/104", "docs-automation"), ("lxc/106", "edge")]
    vec = lambda items: [{"labels": l, "value": v} for l, v in items]
    hist = lambda n, step, base, amp, ph: [[now - (n - i) * step, max(0.2, base + amp * math.sin(i / 5 + ph) + random.uniform(0, amp / 2))] for i in range(n)]
    nightly = time.mktime(time.strptime(time.strftime("%Y-%m-%d") + " 01:02", "%Y-%m-%d %H:%M"))
    if nightly > now:
        nightly -= 86400
    return {
        "scalars": {
            "host_cpu": w(60, 2, 14), "host_mem": w(300, 29, 31), "host_mem_used": 19.9e9, "host_uptime": now - T0 + 9193,
            "load1": w(40, 0.1, 0.9), "load5": 0.16, "load15": 0.21, "net_rx": w(9, 2e3, 9e4), "net_tx": w(7, 2e3, 4e4),
            "zfs_pct": 26.2, "zfs_used": 2.096e11, "zfs_healthy": 1, "alerts_firing": 0, "targets_up": 6, "targets_total": 6,
            "backup_ok": 1, "backup_last_ts": nightly, "backup_size": 1.002e11, "verify_bad": 0, "gc_removed": 1.41e10,
            "offsite_ts": nightly + 5.5 * 3600 - 86400, "offsite_snaps": 7, "boot_pct": 29.4, "boot_life": 99, "boot_smart": 1,
            "traefik_up": 1, "authelia_up": 1, "pve_version": 1,
            "edge_rps": w(20, 0.3, 4), "edge_conns": 7, "cert_days": 61.4, "logins_ok_24h": 5, "logins_bad_24h": 0,
            "iowait": w(30, 0.05, 0.4), "swap_pct": 0, "disk_read": w(11, 5e4, 9e5), "disk_write": w(13, 2e5, 2e6), "procs": 3,
            "cpu_alloc": 34.4, "ram_alloc": 46.9, "dimm_temp": 34, "vrm_temp": 42},
        "vectors": {
            "ipmi": vec([({"sensor": "CPU Temp"}, 30), ({"sensor": "System Temp"}, 37), ({"sensor": "AOC_NIC Temp"}, 50),
                         ({"sensor": "VRMSoc Temp"}, 42), ({"sensor": "FAN1"}, 800), ({"sensor": "FAN4"}, 900)]),
            "nvme_temp": vec([({"device": "nvme0n1"}, 43), ({"device": "nvme1n1"}, 49)]),
            "nvme_used": vec([({"device": "nvme0n1"}, 0), ({"device": "nvme1n1"}, 0)]),
            "sata_temp": vec([({"exported_role": "pbs-backup"}, 35), ({"exported_role": "boot"}, 30)]),
            "datastore_used": vec([({"store": "ssd-store"}, 3.38e10)]), "datastore_total": vec([({"store": "ssd-store"}, 4.91e11)]),
            "snapshots": vec([({"id": i}, 8) for i, _ in ids]),
            "pbs_job_ok": vec([({"store": s, "task": t, "schedule": sc}, 1) for s, t, sc in
                               [("ssd-store", "prune", "03:00"), ("ssd-store", "gc", "04:00"), ("ssd-store", "verify", "05:00"),
                                ("b2-offsite", "sync", "06:30"), ("b2-offsite", "prune", "08:00")]]),
            "pbs_job_last": vec([({"store": s, "task": t}, nightly + h * 3600) for s, t, h in
                                 [("ssd-store", "prune", 2), ("ssd-store", "gc", 3), ("ssd-store", "verify", 4), ("b2-offsite", "sync", 5.5), ("b2-offsite", "prune", 7)]]),
            "pbs_job_next": [],
            "guest_info": vec([({"id": i, "name": n}, 1) for i, n in ids]),
            "guest_up": vec([({"id": i}, 1) for i, _ in ids]),
            "guest_cpu": vec([({"id": i}, w(30 + k * 7, 0.2, [6, 3, 1, 1, 0.5, 1][k] * 2, k)) for k, (i, _) in enumerate(ids)]),
            "guest_mem": vec([({"id": i}, [37, 41, 33, 9, 12, 21][k]) for k, (i, _) in enumerate(ids)]),
            "guest_uptime": vec([({"id": i}, now - T0 + 9171) for i, _ in ids]),
            "guest_net": vec([({"id": i}, w(8 + k, 500, [9e4, 3e5, 2e4, 8e3, 1e3, 5e4][k], k)) for k, (i, _) in enumerate(ids)]),
            "firing": [], "alerts_since": []},
        "ranges": {
            "host_cpu_24h": [{"labels": {}, "values": hist(96, 900, 3, 2.5, 0)}],
            "guest_cpu_24h": [{"labels": {"id": i}, "values": hist(48, 1800, [4, 2, 1, 0.6, 0.3, 0.8][k], [3, 2, 1, 0.5, 0.3, 0.6][k], k)} for k, (i, _) in enumerate(ids)],
            "net_rx_10m": [{"labels": {}, "values": hist(41, 15, 3e4, 2.5e4, 2)}],
            "backup_7d": [{"labels": {}, "values": [[nightly - (7 - i) * 86400 + 8 * 3600, 1] for i in range(8)]}],
            "backup_60d": [{"labels": {}, "values": [[nightly - (37 - i) * 86400 + 8 * 3600, 1] for i in range(38)]}],
            "alerts_30d": [{"labels": {}, "values": [[now - (720 - i) * 3600, 1 if i == 430 else 0] for i in range(721)]}]},
        "heartbeat": 7,
    }


# ---------------------------------------------------------------- web server

class Handler(SimpleHTTPRequestHandler):
    demo = False

    def __init__(self, *a, **kw):
        super().__init__(*a, directory=HERE, **kw)

    def log_message(self, *a):
        pass

    def send_json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/api/lab":
            if self.demo:
                return self.send_json({"data": demo(), "age": 0, "error": None, "config": CONFIG})
            with LOCK:
                age = time.time() - STATE["updated"] if STATE["updated"] else None
                return self.send_json({"data": STATE["data"], "age": age, "error": STATE["error"], "config": CONFIG})
        if path == "/api/health":
            with LOCK:
                return self.send_json({"updated": STATE["updated"], "error": STATE["error"]})
        if path in ("/", "/index.html"):
            self.path = "/panel.html"
            return super().do_GET()
        self.send_error(404)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true")
    args = ap.parse_args()
    Handler.demo = args.demo
    if not args.demo:
        if CONFIG["ssh_tunnel"]["enabled"]:
            Tunnel().start()
            time.sleep(3)
        threading.Thread(target=poller, daemon=True).start()
    server = ThreadingHTTPServer(("127.0.0.1", CONFIG["port"]), Handler)
    print(f"STRAWHATS Reactor on http://127.0.0.1:{CONFIG['port']}/  ({'demo' if args.demo else 'live'})")
    server.serve_forever()


if __name__ == "__main__":
    main()
