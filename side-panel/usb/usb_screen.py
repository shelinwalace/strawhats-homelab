"""STRAWHATS USB screen sender: draws the LUFFY // CORE HUD and pushes it to the
Turing Smart Screen 3.5" (revision A, USB VID 1A86 PID 5722, "USB35INCHIPSV2").

  pyw usb_screen.py              live stats -> screen
  python usb_screen.py --demo    made-up stats -> screen
  python usb_screen.py --png     draw one frame to preview.png (no screen needed)

The same process also serves the browser preview at http://127.0.0.1:8766/.
Settings: config-usb.json (theme, brightness, com_port, motion, max_fps).
The screen talks over a slow USB serial link, so only the parts of the picture
that changed are sent each frame.
"""
import json, math, os, sys, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import usb_server as SRV                                    # stats collectors + browser preview
from PIL import Image, ImageDraw, ImageFont
import numpy as np

W, H, SS = 480, 320, 2                                      # screen size, supersampling for smooth edges
THEMES = {"stark": ("#ffb547", "#ff5f3a"), "arc": ("#3ad0ff", "#ff9a3c"), "toxic": ("#7cff6b", "#20d4a0"),
          "crimson": ("#ff4d6d", "#ff9a3c"), "violet": ("#b18cff", "#ff6bd6"), "mono": ("#e8eef5", "#8a99ab")}
BG, GRID, TRACK = (3, 6, 10), (10, 19, 29), (18, 28, 39)
GN, RD, DIM, TX = (63, 214, 138), (255, 90, 90), (93, 113, 134), (232, 244, 255)


def hexc(h): return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))
def mix(c, a, base=BG): return tuple(int(base[i] + (c[i] - base[i]) * a) for i in range(3))


# ---------------------------------------------------------------- fonts (Windows first, then Linux for tests)
def font(size, kind="sans"):
    names = {"sans": ["segoeui.ttf", "Inter-Regular.otf", "DejaVuSans.ttf"],
             "bold": ["seguisb.ttf", "segoeuib.ttf", "Inter-Bold.otf", "DejaVuSans-Bold.ttf"],
             "black": ["seguibl.ttf", "segoeuib.ttf", "Inter-ExtraBold.otf", "DejaVuSans-Bold.ttf"],
             "mono": ["consola.ttf", "DejaVuSansMono.ttf"]}[kind]
    dirs = [os.path.join(os.environ.get("WINDIR", "C:\\Windows"), "Fonts"), "/usr/share/fonts/opentype/inter",
            "/usr/share/fonts/truetype/dejavu"]
    for n in names:
        for d in dirs:
            p = os.path.join(d, n)
            if os.path.exists(p): return ImageFont.truetype(p, size * SS)
    return ImageFont.load_default()


F = {k: font(*k) for k in [(9, "bold"), (8, "sans"), (10, "bold"), (11, "bold"), (14, "bold"), (16, "bold"),
                           (24, "black"), (14, "black"), (9, "sans"), (10, "mono"), (12, "mono"), (14, "mono"), (13, "black")]}


class Painter:
    def __init__(s, img): s.d = ImageDraw.Draw(img)
    def S(s, v): return v * SS
    def text(s, x, y, t, f, col, anchor="ls", spacing=0):
        if spacing:                                          # letter-spaced labels
            if anchor[0] in "mr":
                w = sum(s.d.textlength(ch, font=F[f]) for ch in t) + s.S(spacing) * (len(t) - 1)
                x = x - (w / SS) / (2 if anchor[0] == "m" else 1)
            cx = s.S(x)
            for ch in t:
                s.d.text((cx, s.S(y)), ch, font=F[f], fill=col, anchor="l" + anchor[1]); cx += s.d.textlength(ch, font=F[f]) + s.S(spacing)
            return
        s.d.text((s.S(x), s.S(y)), t, font=F[f], fill=col, anchor=anchor)
    def tlen(s, t, f): return s.d.textlength(t, font=F[f]) / SS
    def line(s, x0, y0, x1, y1, col, w=1): s.d.line([(s.S(x0), s.S(y0)), (s.S(x1), s.S(y1))], fill=col, width=max(1, int(w * SS)))
    def rect(s, x, y, w, h, col, r=0, outline=None):
        s.d.rounded_rectangle([s.S(x), s.S(y), s.S(x + w), s.S(y + h)], radius=s.S(r), fill=col, outline=outline, width=SS if outline else 0)
    def circle(s, cx, cy, r, fill=None, outline=None, w=1):
        s.d.ellipse([s.S(cx - r), s.S(cy - r), s.S(cx + r), s.S(cy + r)], fill=fill, outline=outline, width=max(1, int(w * SS)))
    def arc(s, cx, cy, r, a0, a1, col, w, cap=True):
        if a1 - a0 < .5: return
        bb = [s.S(cx - r - w / 2), s.S(cy - r - w / 2), s.S(cx + r + w / 2), s.S(cy + r + w / 2)]
        s.d.arc(bb, a0, a1, fill=col, width=int(w * SS))
        if cap:
            for a in (a0, a1):
                x, y = cx + r * math.cos(math.radians(a)), cy + r * math.sin(math.radians(a))
                s.circle(x, y, w / 2 - .2, fill=col)
    def poly(s, pts, col): s.d.polygon([(s.S(x), s.S(y)) for x, y in pts], fill=col)
    def polyline(s, pts, col, w=1.4): s.d.line([(s.S(x), s.S(y)) for x, y in pts], fill=col, width=int(w * SS), joint="curve")


# ---------------------------------------------------------------- drawing
HIST = {"dr": [], "dw": [], "rx": [], "tx": []}
SMOOTH = {"cpu": 0.0, "gpu": 0.0, "cores": []}


def push(a, v, n=60):
    a.append(v)
    if len(a) > n: del a[0]


def base_layer(A):
    img = Image.new("RGB", (W * SS, H * SS), BG); p = Painter(img)
    for x in range(0, W, 16): p.line(x, 0, x, H, GRID)
    for y in range(0, H, 16): p.line(0, y, W, y, GRID)
    for x, y, sx, sy in ((6, 6, 1, 1), (474, 6, -1, 1), (6, 314, 1, -1), (474, 314, -1, -1)):
        p.line(x, y, x, y + sy * 18, A, 2); p.line(x, y, x + sx * 18, y, A, 2)
    p.poly([(150, 8), (330, 8), (318, 22), (162, 22)], mix(A, .12)); p.polyline([(150, 8), (330, 8), (318, 22), (162, 22), (150, 8)], mix(A, .55), 1)
    for x, y, t in ((14, 50, "RAM"), (14, 98, "VRAM"), (14, 146, "DISK"), (14, 202, "PROCESSES"), (356, 50, "NET ↓ / ↑"),
                    (356, 122, "PING"), (356, 222, "UPTIME")):
        p.text(x, y, t, (9, "bold"), DIM, spacing=1.6)
    p.line(14, 292, 466, 292, mix(A, .3))
    return img


def spark(p, x, y, w, h, vals, col, fill, mx):
    if len(vals) < 2: return
    pts = [(x + i * w / (len(vals) - 1), y + h - min(1, v / mx) * h) for i, v in enumerate(vals)]
    if fill: p.poly([(x, y + h)] + pts + [(x + w, y + h)], mix(col, .14))
    p.polyline(pts, col)


def segbar(p, x, y, w, frac, col, n=18):
    sw = w / n
    for i in range(n):
        on = i / n < frac
        p.rect(x + i * sw, y, sw - 2, 8, mix(col, .55 + .45 * i / n) if on else (15, 26, 38), 1)


def draw(img, st, conf, t, motion=True):
    A, B = (hexc(c) for c in THEMES.get(conf.get("theme"), THEMES["stark"]))
    p = Painter(img); g = st.get("gpu") or {}; cx, cy = 240, 156
    SMOOTH["cpu"] += ((st.get("cpu") or 0) - SMOOTH["cpu"]) * .35
    SMOOTH["gpu"] += ((g.get("util") or 0) - SMOOTH["gpu"]) * .35
    cpu, gpu = max(0, min(100, SMOOTH["cpu"])), max(0, min(100, SMOOTH["gpu"]))
    name = (conf.get("pc_name") or "LUFFY").upper()
    p.text(240, 19, f"{name} // CORE", (10, "bold"), A, "ms", 3)
    lt = time.localtime()
    p.text(14, 26, time.strftime("%a %d %b", lt).upper(), (9, "sans"), DIM, spacing=1.5)
    hhmm = time.strftime("%H:%M", lt); w = p.tlen(f":{lt.tm_sec:02d}", (10, "mono"))
    p.text(468 - w, 26, hhmm, (14, "mono"), TX, "rs"); p.text(468, 26, f":{lt.tm_sec:02d}", (10, "mono"), DIM, "rs")
    # reactor
    for r, a in ((70, .05), (55, .08), (40, .12)): p.circle(cx, cy, r, fill=mix(A, a))
    spin = (1 + cpu / 25) if motion else 0
    for i in range(60):
        a = math.radians(i * 6 + t * 12 * spin); r1 = 108 if i % 5 else 112
        p.line(cx + 104 * math.cos(a), cy + 104 * math.sin(a), cx + r1 * math.cos(a), cy + r1 * math.sin(a), mix(B, .35 if i % 5 else .9), 1.3)
    for i in range(12):
        a = i * 30 - t * 30 * spin; p.arc(cx, cy, 97, a, a + 18, mix(A, .6), 3, cap=False)
    ca, ga = 135 + 270 * cpu / 100, 135 + 270 * gpu / 100
    p.arc(cx, cy, 86, 135, 405, TRACK, 9); p.arc(cx, cy, 86, 135, ca, A, 9); p.arc(cx, cy, 86, ca - 2, ca, (255, 255, 255), 9, cap=False)
    p.arc(cx, cy, 72, 135, 405, TRACK, 9)
    if g.get("util") is not None: p.arc(cx, cy, 72, 135, ga, B, 9); p.arc(cx, cy, 72, ga - 2, ga, (255, 255, 255), 9, cap=False)
    for i in range(8):
        a = i * 45 + t * 60 * (1 if motion else 0); p.arc(cx, cy, 60, a, a + 28, mix(A, .5), 2, cap=False)
    if motion:
        sw = (t * 120) % 360
        pts = [(cx, cy)] + [(cx + 56 * math.cos(math.radians(sw - k)), cy + 56 * math.sin(math.radians(sw - k))) for k in range(0, 41, 4)]
        p.poly(pts, mix(A, .12))
    p.circle(cx, cy, 50, fill=(5, 11, 18), outline=mix(A, .5))
    p.text(cx, cy - 18, "CPU · GPU", (8, "sans"), DIM, "ms", 2)
    a_t, b_t = f"{round(cpu)}", (f"{round(gpu)}" if g.get("util") is not None else "–")
    wa, ws, wb = p.tlen(a_t, (24, "black")), p.tlen("/", (14, "black")), p.tlen(b_t, (24, "black"))
    x0 = cx - (wa + ws + wb) / 2
    p.text(x0, cy + 8, a_t, (24, "black"), A); p.text(x0 + wa, cy + 8, "/", (14, "black"), DIM); p.text(x0 + wa + ws, cy + 8, b_t, (24, "black"), B)
    sub = (f"{round(g['power'])} W · " if g.get("power") is not None else "") + (f"{st['freq']:.1f} GHz" if st.get("freq") else "")
    p.text(cx, cy + 24, sub, (9, "sans"), TX, "ms")
    # left column
    rt = st.get("ram_total") or 1; ru = st.get("ram_used") or 0
    vt, vu = g.get("vram_total"), g.get("vram_used")
    p.text(124, 50, f"{ru:.1f} / {round(rt)} GB", (11, "bold"), TX, "rs")
    p.text(124, 98, (f"{vu / 1024:.1f} / {round(vt / 1024)} GB" if vt else "– / – GB"), (11, "bold"), TX, "rs")
    segbar(p, 14, 58, 110, ru / rt, A); segbar(p, 14, 106, 110, (vu / vt) if vt else 0, B)
    mx = max([1] + HIST["dr"] + HIST["dw"]) * 1.15
    p.text(124, 146, f"{(st.get('disk_r') or 0) / 1e6:.1f}/{(st.get('disk_w') or 0) / 1e6:.1f} MB/s", (9, "sans"), TX, "rs")
    spark(p, 14, 152, 110, 30, HIST["dr"], A, True, mx); spark(p, 14, 152, 110, 30, HIST["dw"], B, False, mx)
    pr = st.get("procs"); p.text(14, 226, str(pr if pr is not None else "–"), (16, "bold"), TX)
    p.text(14 + p.tlen(str(pr if pr is not None else "–"), (16, "bold")) + 3, 226, f"· {st.get('threads') or 0:,} threads", (9, "sans"), DIM)
    # right column
    mx = max([1] + HIST["rx"] + HIST["tx"]) * 1.15
    rx, tx = (st.get("net_rx") or 0) * 8 / 1e6, (st.get("net_tx") or 0) * 8 / 1e6
    p.text(356, 68, f"{rx:.1f}", (14, "black"), TX); p.text(356 + p.tlen(f"{rx:.1f}", (14, "black")) + 3, 68, f"/ {tx:.1f} Mb/s", (9, "sans"), DIM)
    spark(p, 356, 74, 110, 30, HIST["rx"], A, True, mx); spark(p, 356, 74, 110, 30, HIST["tx"], B, False, mx)
    for i, (k, v) in enumerate(list((st.get("pings") or {}).items())[:3]):
        y = 140 + i * 22; c = RD if v is None else (B if v > 80 else GN)
        if motion:
            pr_ = (t * 1.5 + i * .4) % 1; p.circle(362, y - 4, 3 + pr_ * 7, outline=mix(c, 1 - pr_))
        p.circle(362, y - 4, 3, fill=c); p.text(374, y, k, (10, "bold"), TX)
        p.text(466, y, "DOWN" if v is None else f"{round(v)} ms", (12, "mono"), c, "rs")
    up = time.time() - st["boot"] if st.get("boot") else 0
    p.text(466, 222, (f"{int(up // 86400)}d " if up >= 86400 else "") + f"{int(up % 86400 // 3600)}h {int(up % 3600 // 60):02d}m", (12, "mono"), TX, "rs")
    # threads
    cores = st.get("cores") or []
    p.text(14, 284, f"{len(cores)} THREADS", (8, "sans"), DIM, spacing=1.5)
    n = min(32, len(cores)); bw, gap = (6.4, 7.2) if n > 16 else (10, 14.3)
    while len(SMOOTH["cores"]) < n: SMOOTH["cores"].append(0)
    for i in range(n):
        SMOOTH["cores"][i] += (cores[i] - SMOOTH["cores"][i]) * .5
        v = max(.06, min(1, SMOOTH["cores"][i] / 100)); p.rect(128 + i * gap, 284 - v * 20, bw, v * 20, mix(B if v > .6 else A, .85), 1.5)
    # ticker
    L = st.get("lab") or {}; dot = GN
    if st.get("error"): msg, dot = f"ERROR: {st['error']}  ·  ", RD
    elif not L.get("ok"): msg, dot = "STRAWHATS: NO DATA (REACTOR PANEL NOT RUNNING?)  ·  ", B
    else:
        bad = (L.get("alerts") or 0) > 0 or L.get("backup_ok") == 0 or (L.get("verify_bad") or 0) > 0; dot = RD if bad else GN
        bt = time.strftime("%H:%M", time.localtime(L["backup_ts"])) if L.get("backup_ts") else "--:--"
        off = f"{round((time.time() - L['offsite_ts']) / 3600)}H AGO" if L.get("offsite_ts") else "—"
        msg = (f"STRAWHATS {'ATTENTION' if bad else 'OK'}  ·  {L.get('alerts') or 0} ALERTS  ·  {L.get('up', '?')}/{L.get('total', '?')} TARGETS UP  ·  "
               f"BACKUP {'OK' if L.get('backup_ok') else 'FAILED'} {bt}  ·  B2 OFFSITE {off}  ·  CERT {round(L.get('cert_days') or 0)} DAYS  ·  "
               f"FAILED LOGINS {L.get('logins_bad') or 0}  ·  ")
    if g.get("name"): msg += g["name"].upper() + "  ·  "
    p.circle(20, 304, 4, fill=dot)
    strip = Image.new("RGB", (436 * SS, 20 * SS), BG); sp = Painter(strip)
    mw = sp.tlen(msg, (10, "mono")); off = -((t * 40) % mw) if motion else 0
    sp.text(4 + off, 14, msg + msg, (10, "mono"), TX)
    img.paste(strip, (30 * SS, 294 * SS))


# ---------------------------------------------------------------- Turing Smart Screen 3.5" revision A
class RevA:
    HELLO, CLEAR, SCREEN_OFF, SCREEN_ON, BRIGHT, ORIENT, BITMAP = 69, 102, 108, 109, 110, 121, 197
    LANDSCAPE, REVERSE_LANDSCAPE = 2, 3

    def __init__(s, port, flip=False):
        import serial
        s.ser = serial.Serial(port, 115200, timeout=1, rtscts=True, write_timeout=5)
        s.orient = s.REVERSE_LANDSCAPE if flip else s.LANDSCAPE

    def cmd(s, c, x=0, y=0, ex=0, ey=0, extra=b""):
        b = bytes([x >> 2, ((x & 3) << 6) + (y >> 4), ((y & 15) << 4) + (ex >> 6), ((ex & 63) << 2) + (ey >> 8), ey & 255, c])
        s.ser.write(b + extra)

    def setup(s, brightness):
        s.cmd(s.SCREEN_ON)
        s.cmd(s.BRIGHT, x=int(255 - brightness * 255 / 100))
        s.cmd(s.ORIENT, extra=bytes([s.orient + 100, W >> 8, W & 255, H >> 8, H & 255]) + bytes(5))

    def blit(s, arr565, x, y, w, h):                      # arr565: uint16 little-endian, shape (h, w)
        s.cmd(s.BITMAP, x, y, x + w - 1, y + h - 1)
        data = arr565.astype("<u2").tobytes(); step = w * 8 * 2
        for i in range(0, len(data), step): s.ser.write(data[i:i + step])

    def close(s):
        try: s.ser.close()
        except Exception: pass


def to565(img):
    a = np.asarray(img.convert("RGB"), dtype=np.uint16)
    return ((a[..., 0] >> 3) << 11) | ((a[..., 1] >> 2) << 5) | (a[..., 2] >> 3)


def changed_rects(prev, cur, tile=16):
    """Rows of 16x16 tiles; per row, one rectangle spanning the changed tiles."""
    if prev is None: return [(0, 0, W, H)]
    diff = (prev != cur)
    rects = []
    for ty in range(0, H, tile):
        row = diff[ty:ty + tile].any(axis=0)
        if not row.any(): continue
        xs = np.nonzero(row)[0]; x0, x1 = (xs[0] // tile) * tile, min(W, ((xs[-1] // tile) + 1) * tile)
        if rects and rects[-1][1] + rects[-1][3] == ty and rects[-1][0] == x0 and rects[-1][2] == x1 - x0:
            r = rects[-1]; rects[-1] = (r[0], r[1], r[2], r[3] + tile)     # merge with the row above
        else:
            rects.append((x0, ty, x1 - x0, min(tile, H - ty)))
    return rects


def conf_now():
    try: return {**SRV.CONF, **json.load(open(os.path.join(HERE, "config-usb.json"), encoding="utf-8-sig"))}
    except Exception: return dict(SRV.CONF)


def snapshot():
    with SRV.LOCK:
        st = json.loads(json.dumps(SRV.STATE))
    return st


def main():
    threading.Thread(target=SRV.fast_loop, daemon=True).start()
    threading.Thread(target=SRV.slow_loop, daemon=True).start()
    threading.Thread(target=lambda: SRV.ThreadingHTTPServer(("127.0.0.1", SRV.CONF["port"]), SRV.H).serve_forever(), daemon=True).start()
    time.sleep(2.5)
    conf = conf_now(); last_hist = 0; last_conf = time.time(); themes = list(THEMES)
    if "--png" in sys.argv:
        img = base_layer(hexc(THEMES[conf.get("theme", "stark")][0])); draw(img, snapshot(), conf, 2.4)
        img.reduce(SS).save(os.path.join(HERE, "preview.png")); print("wrote preview.png"); return
    lcd = None; prev = None; base = None; base_theme = None; t0 = time.time()
    while True:
        try:
            if lcd is None:
                lcd = RevA(conf.get("com_port", "COM3"), conf.get("flip", False)); lcd.setup(conf.get("brightness", 60)); prev = None
            now = time.time()
            if now - last_conf > 5:
                conf = conf_now(); last_conf = now
                m = conf.get("rotate_themes_minutes") or 0
                if m > 0: conf["theme"] = themes[int(now / 60 / m) % len(themes)]
            st = snapshot()
            if now - last_hist >= 1:
                last_hist = now
                push(HIST["dr"], (st.get("disk_r") or 0) / 1e6); push(HIST["dw"], (st.get("disk_w") or 0) / 1e6)
                push(HIST["rx"], (st.get("net_rx") or 0) * 8 / 1e6); push(HIST["tx"], (st.get("net_tx") or 0) * 8 / 1e6)
            if base_theme != conf.get("theme"):
                base = base_layer(hexc(THEMES.get(conf.get("theme"), THEMES["stark"])[0])); base_theme = conf.get("theme"); prev = None
            img = base.copy(); draw(img, st, conf, now - t0, conf.get("motion", "full") != "calm")
            cur = to565(img.reduce(SS))
            for x, y, w, h in changed_rects(prev, cur): lcd.blit(cur[y:y + h, x:x + w], x, y, w, h)
            prev = cur
            spare = 1 / max(1, conf.get("max_fps", 8)) - (time.time() - now)
            if spare > 0: time.sleep(spare)
        except Exception as e:
            SRV.STATE["error"] = f"screen: {str(e)[:120]}"
            if lcd: lcd.close()
            lcd = None; time.sleep(5)                       # port busy (vendor app?) or unplugged: retry


if __name__ == "__main__":
    main()
