"""STRAWHATS USB screen: Luffy's own stats for the small 480x320 screen.

  pyw usb_server.py           live stats from this PC
  pyw usb_server.py --demo    made-up stats, to check the look

Serves usb.html and /api/stats on http://127.0.0.1:<port> (localhost only).
Reads: psutil (CPU, RAM, disk, network, processes), nvidia-smi (GPU), TCP connect
time to the lab / web / B2 (no admin needed), and the Reactor panel's /api/lab
for the STRAWHATS status line. Nothing is sent anywhere.
"""
import json, math, os, random, socket, subprocess, sys, threading, time
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler

HERE = os.path.dirname(os.path.abspath(__file__))
DEMO = "--demo" in sys.argv
DEFAULT = {"port": 8766, "theme": "stark", "pc_name": "LUFFY", "lab_panel": "http://127.0.0.1:8765/api/lab",
           "ping_targets": {"LAB": ["192.168.0.100", 8006], "WEB": ["1.1.1.1", 443], "B2": ["s3.eu-central-003.backblazeb2.com", 443]},
           "rotate_themes_minutes": 0, "com_port": "COM3", "brightness": 60, "flip": False, "motion": "full", "max_fps": 8}
try:
    CONF = {**DEFAULT, **json.load(open(os.path.join(HERE, "config-usb.json"), encoding="utf-8-sig"))}
except FileNotFoundError:
    CONF = dict(DEFAULT)

try:
    import psutil
except ImportError:
    psutil = None

NOWIN = 0x08000000 if os.name == "nt" else 0          # CREATE_NO_WINDOW: no console flash for nvidia-smi
STATE = {"t": 0, "error": None}
LOCK = threading.Lock()


def gpu():
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name,utilization.gpu,power.draw,memory.used,memory.total,clocks.gr",
                              "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5, creationflags=NOWIN).stdout
        f = [x.strip() for x in out.splitlines()[0].split(",")]
        num = lambda s: float(s) if s.replace(".", "", 1).isdigit() else None
        return {"name": f[0], "util": num(f[1]), "power": num(f[2]), "vram_used": num(f[3]), "vram_total": num(f[4]), "clock": num(f[5])}
    except Exception:
        return None


def tcp_ms(host, port):
    t0 = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=2):
            return round((time.perf_counter() - t0) * 1000, 1)
    except Exception:
        return None


def lab():
    import urllib.request
    try:
        with urllib.request.urlopen(CONF["lab_panel"], timeout=2) as r:
            s = (json.load(r).get("data") or {}).get("scalars") or {}
        return {"ok": True, "alerts": s.get("alerts_firing"), "backup_ok": s.get("backup_ok"), "verify_bad": s.get("verify_bad"),
                "offsite_ts": s.get("offsite_ts"), "backup_ts": s.get("backup_last_ts"), "up": s.get("targets_up"),
                "total": s.get("targets_total"), "cert_days": s.get("cert_days"), "logins_bad": s.get("logins_bad_24h")}
    except Exception:
        return {"ok": False}


def slow_loop():                                     # every 5 s: pings + lab status
    while True:
        pings = {k: (tcp_ms(*v) if not DEMO else round(random.uniform(*{"LAB": (0.5, 2), "WEB": (8, 14)}.get(k, (14, 22))), 1))
                 for k, v in CONF["ping_targets"].items()}
        lb = lab() if not DEMO else {"ok": True, "alerts": 0, "backup_ok": 1, "verify_bad": 0, "offsite_ts": time.time() - 15 * 3600,
                                     "backup_ts": time.time() - 15.5 * 3600, "up": 6, "total": 6, "cert_days": 61, "logins_bad": 0}
        with LOCK:
            STATE.update(pings=pings, lab=lb)
        time.sleep(5)


def fast_loop():                                     # every 1 s: PC stats
    last_d = last_n = None
    t_last = time.time()
    while True:
        try:
            now = time.time(); dt = max(0.5, now - t_last); t_last = now
            if DEMO or psutil is None:
                k = now / 3
                cores = [max(1, 25 + 20 * math.sin(k + i * 1.7) + random.uniform(-8, 8)) for i in range(16)]
                s = {"cpu": sum(cores) / 16, "cores": cores, "freq": 4.2, "ram_used": 13.7, "ram_total": 32,
                     "disk_r": abs(3 * math.sin(k)) * 1e6, "disk_w": abs(2 * math.cos(k / 2)) * 1e6,
                     "net_rx": abs(8 + 6 * math.sin(k * 1.3)) * 125000, "net_tx": abs(1 + math.sin(k)) * 125000,
                     "procs": 216, "threads": 3104, "boot": now - 3 * 3600 - 720,
                     "gpu": {"name": "NVIDIA GeForce RTX (demo)", "util": 40 + 15 * math.sin(k / 2), "power": 115 + 20 * math.sin(k / 2),
                             "vram_used": 5500, "vram_total": 12288, "clock": 1470}}
                if psutil is None and not DEMO: s["error"] = "psutil missing: pip install psutil"
            else:
                cores = psutil.cpu_percent(percpu=True)
                vm = psutil.virtual_memory(); d = psutil.disk_io_counters(); n = psutil.net_io_counters()
                fr = psutil.cpu_freq()
                s = {"cpu": sum(cores) / len(cores), "cores": cores, "freq": round(fr.current / 1000, 2) if fr else None,
                     "ram_used": vm.used / 2**30, "ram_total": vm.total / 2**30,
                     "disk_r": (d.read_bytes - last_d.read_bytes) / dt if last_d else 0,
                     "disk_w": (d.write_bytes - last_d.write_bytes) / dt if last_d else 0,
                     "net_rx": (n.bytes_recv - last_n.bytes_recv) / dt if last_n else 0,
                     "net_tx": (n.bytes_sent - last_n.bytes_sent) / dt if last_n else 0,
                     "boot": psutil.boot_time(), "gpu": gpu()}
                last_d, last_n = d, n
                if int(now) % 10 == 0 or "procs" not in STATE:
                    procs = list(psutil.process_iter(["num_threads"]))
                    s["procs"] = len(procs); s["threads"] = sum((p.info.get("num_threads") or 0) for p in procs)
                else:
                    s["procs"], s["threads"] = STATE.get("procs"), STATE.get("threads")
            with LOCK:
                STATE.update(s, t=now, error=s.get("error"))
        except Exception as e:
            with LOCK:
                STATE["error"] = str(e)[:200]
        time.sleep(1)


class H(SimpleHTTPRequestHandler):
    def __init__(self, *a, **k): super().__init__(*a, directory=HERE, **k)
    def log_message(self, *a): pass
    def do_GET(self):
        if self.path.startswith("/api/stats"):
            with LOCK:
                body = json.dumps({"stats": STATE, "config": {k: CONF.get(k) for k in ("theme", "pc_name", "rotate_themes_minutes")},
                                   "now": time.time()}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(body); return
        if self.path.startswith("/api/theme?name="):          # browser preview click -> the USB screen follows
            name = self.path.split("=", 1)[1][:20]
            ok = name.isalnum()
            if ok:
                CONF["theme"] = name
                path = os.path.join(HERE, "config-usb.json")
                try: cur = json.load(open(path, encoding="utf-8-sig"))
                except Exception: cur = {}
                cur["theme"] = name
                with open(path, "w", encoding="utf-8") as f: json.dump(cur, f, indent=2)
            self.send_response(200 if ok else 400); self.end_headers(); return
        if self.path in ("/", ""): self.path = "/usb.html"
        if self.path.split("?")[0] not in ("/usb.html",):            # serve only the page, nothing else in the folder
            self.send_error(404); return
        return super().do_GET()


if __name__ == "__main__":
    if psutil: psutil.cpu_percent(percpu=True)
    threading.Thread(target=fast_loop, daemon=True).start()
    threading.Thread(target=slow_loop, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", CONF["port"]), H).serve_forever()
