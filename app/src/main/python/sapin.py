# -*- coding: utf-8 -*-
"""Sapin Studio : moteur et interface de l'application Android."""
import base64
import bisect
import zlib
import colorsys
import concurrent.futures
import json
import math
import os
import queue
import re
import secrets
import random
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HTTP_PORT = 80
VERSION = "1.08"
RELEASES = "https://github.com/gatapass/SapinStudio/releases/latest"
RELEASE_API = "https://api.github.com/repos/gatapass/SapinStudio/releases/latest"
UDP_FRAMES = 7777
UDP_DISCOVERY = 5555
FPS = 30
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ---------------------------------------------------------------- Twinkly
def http_json(ip, path, data=None, token=None, timeout=4):
    url = "http://%s:%d/xled/v1/%s" % (ip, HTTP_PORT, path)
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Auth-Token"] = token
    body = None if data is None else json.dumps(data).encode()
    req = urllib.request.Request(url, data=body, headers=headers)
    with _opener.open(req, timeout=timeout) as rep:
        return json.loads(rep.read().decode("utf-8", "replace"))


SERVER_PORT = 0


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.168.1.1", 9))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "?"


def local_ips():
    ips = set()
    try:
        ips.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.168.1.1", 9))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return [i for i in ips if not i.startswith("127.")]


def discover(wait=2.0):
    """Retourne une liste de (ip, infos). Diffusion UDP, puis balayage si rien."""
    found = set()
    socks = []
    for ip in local_ips() or [""]:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            s.bind((ip, 0))
            s.setblocking(False)
            targets = ["255.255.255.255"]
            if ip:
                targets.append(ip.rsplit(".", 1)[0] + ".255")
            for t in targets:
                try:
                    s.sendto(b"\x01discover", (t, UDP_DISCOVERY))
                except OSError:
                    pass
            socks.append(s)
        except OSError:
            pass
    end = time.time() + wait
    while time.time() < end:
        for s in socks:
            try:
                data, addr = s.recvfrom(1024)
                if len(data) >= 6 and data[4:6] == b"OK":
                    found.add(addr[0])
            except OSError:
                pass
        time.sleep(0.05)
    for s in socks:
        s.close()

    def probe(ip, timeout):
        try:
            info = http_json(ip, "gestalt", timeout=timeout)
            if "number_of_led" in info:
                return ip, info
        except Exception:
            pass
        return None

    candidates = list(found)
    timeout = 4
    if not candidates:
        timeout = 1.2
        for ip in local_ips():
            base = ip.rsplit(".", 1)[0]
            candidates += ["%s.%d" % (base, n) for n in range(1, 255)]
    with concurrent.futures.ThreadPoolExecutor(64) as pool:
        results = pool.map(lambda i: probe(i, timeout), candidates)
        return sorted(r for r in results if r)


class Twinkly:
    def __init__(self, ip):
        self.ip = ip
        self.token = None
        self.info = http_json(ip, "gestalt")
        self.n = int(self.info["number_of_led"])
        self.bpl = int(self.info.get("bytes_per_led") or
                       len(self.info.get("led_profile", "RGB")))
        self.version = self._protocol()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.lock = threading.Lock()
        self.previous_mode = None
        self.login()

    def _protocol(self):
        try:
            v = http_json(self.ip, "fw/version")["version"]
            parts = tuple(int(p) for p in v.split(".")[:3])
        except Exception:
            return 3
        if parts[0] < 2:
            return 1
        return 2 if parts < (2, 4, 14) else 3

    def login(self):
        challenge = base64.b64encode(os.urandom(32)).decode()
        r = http_json(self.ip, "login", {"challenge": challenge})
        token = r["authentication_token"]
        http_json(self.ip, "verify",
                  {"challenge-response": r.get("challenge-response", "")}, token)
        self.token = token

    def call(self, path, data=None, timeout=4):
        with self.lock:
            try:
                return http_json(self.ip, path, data, self.token, timeout)
            except urllib.error.HTTPError as e:
                if e.code != 401:
                    raise
                self.login()
                return http_json(self.ip, path, data, self.token, timeout)

    def layout(self):
        r = self.call("led/layout/full")
        return r.get("source", "?"), r.get("coordinates", [])

    def start(self):
        mode = self.call("led/mode").get("mode")
        if mode != "rt":
            if mode != "off":
                self.previous_mode = mode
            self.call("led/mode", {"mode": "rt"})

    def stop(self):
        self.call("led/mode", {"mode": self.previous_mode or "movie"}, timeout=2)

    def off(self):
        """Vraie extinction : la guirlande s'éteint toute seule, sans envoi continu."""
        self.call("led/mode", {"mode": "off"}, timeout=3)

    def send(self, colors):
        buf = bytearray()
        for r, g, b in colors:
            if self.bpl == 4:
                buf.append(0)
            buf += bytes((int(r * 255), int(g * 255), int(b * 255)))
        token = base64.b64decode(self.token)
        dest = (self.ip, UDP_FRAMES)
        if self.version == 1:
            self.sock.sendto(b"\x01" + token + bytes((self.n & 255,)) + buf, dest)
        elif self.version == 2:
            self.sock.sendto(b"\x02" + token + b"\x00" + buf, dest)
        else:
            for i in range(0, len(buf), 900):
                head = b"\x03" + token + b"\x00\x00" + bytes((i // 900,))
                self.sock.sendto(head + buf[i:i + 900], dest)


# ---------------------------------------------------------------- Géométrie
DIRECTIONS = ["Bas vers haut", "Haut vers bas", "Gauche vers droite",
              "Droite vers gauche", "Arrière vers avant", "Avant vers arrière",
              "Diagonale", "Du centre vers l'extérieur", "Autour du sapin",
              "Spirale"]


class Geometry:
    def __init__(self, coords, flip_y=False, flip_z=False):
        def axis(key):
            v = [float(c.get(key, 0.0)) for c in coords]
            lo, hi = min(v), max(v)
            if hi - lo < 1e-6:
                return [0.5] * len(v), 0.0
            return [(a - lo) / (hi - lo) for a in v], hi - lo

        self.x, _ = axis("x")
        self.y, _ = axis("y")
        self.z, depth = axis("z")
        if flip_y:
            self.y = [1 - v for v in self.y]
        if flip_z:
            self.z = [1 - v for v in self.z]
        self.has_depth = depth > 0.05
        self.n = len(coords)
        self.angle = [(math.atan2(z - .5, x - .5) / math.tau) % 1
                      for x, z in zip(self.x, self.z)]
        dist = [math.dist((x, y, z), (.5, .5, .5))
                for x, y, z in zip(self.x, self.y, self.z)]
        top = max(dist) or 1
        self.center = [d / top for d in dist]
        self._cache = {}

    def half_width(self, y):
        """Demi-largeur du sapin à la hauteur y (pour les objets qui voyagent)."""
        return max(0, .38 * (1 - y))

    def oriented(self, direction, base):
        """Même sapin vu sous un autre angle : l'effet croit tomber (base
        « Haut vers bas ») ou monter (« Bas vers haut ») le long de l'axe
        choisi. Sans changement quand direction == base."""
        if direction == base or direction not in STD6:
            return self
        key = ("orient", direction, base)
        if key not in self._cache:
            u = self.along(direction)
            y2 = list(u) if base == "Bas vers haut" else [1 - v for v in u]
            x2, z2 = list(self.x), list(self.z)
            if direction in ("Gauche vers droite", "Droite vers gauche"):
                x2 = list(self.y)
            elif direction in ("Arrière vers avant", "Avant vers arrière"):
                z2 = list(self.y)
            h = object.__new__(Geometry)
            h.__dict__.update(self.__dict__)
            h.x, h.y, h.z = x2, y2, z2
            h.angle = [(math.atan2(z - .5, x - .5) / math.tau) % 1
                       for x, z in zip(x2, z2)]
            dist = [math.dist(q, (.5, .5, .5)) for q in zip(x2, y2, z2)]
            top = max(dist) or 1
            h.center = [d / top for d in dist]
            h._cache = {}
            bins = [0.0] * 21
            for x, z, y in zip(x2, z2, y2):
                i = max(0, min(20, int(y * 20)))
                bins[i] = max(bins[i], math.hypot(x - .5, z - .5))
            for i in range(21):   # lisse un peu le profil
                bins[i] = max(bins[max(0, i - 1):i + 2]) * .95
            h.half_width = lambda yy, b=bins: b[max(0, min(20, int(yy * 20)))]
            self._cache[key] = h
        return self._cache[key]

    def along(self, direction):
        """Position 0..1 de chaque LED le long d'une direction."""
        if direction not in self._cache:
            x, y, z = self.x, self.y, self.z
            table = {
                "Bas vers haut": lambda: y,
                "Haut vers bas": lambda: [1 - v for v in y],
                "Gauche vers droite": lambda: x,
                "Droite vers gauche": lambda: [1 - v for v in x],
                "Arrière vers avant": lambda: z,
                "Avant vers arrière": lambda: [1 - v for v in z],
                "Diagonale": lambda: [(a + b) / 2 for a, b in zip(x, y)],
                "Du centre vers l'extérieur": lambda: self.center,
                "Autour du sapin": lambda: self.angle,
                "Spirale": lambda: [(a + 2 * b) % 1
                                    for a, b in zip(self.angle, y)],
            }
            self._cache[direction] = table.get(direction, table["Bas vers haut"])()
        return self._cache[direction]


STD6 = ["Haut vers bas", "Bas vers haut", "Gauche vers droite",
        "Droite vers gauche", "Arrière vers avant", "Avant vers arrière"]


def demo_coords(n=400):
    rnd = random.Random(1)
    out = []
    for i in range(n):
        h = i / (n - 1)
        a = i * 0.42 + rnd.uniform(-.2, .2)
        r = (1 - h) * .85 + .04
        out.append({"x": r * math.cos(a), "y": h, "z": r * math.sin(a)})
    return out


# ---------------------------------------------------------------- Couleurs
BLACK = (0.0, 0.0, 0.0)
WHITE = (1.0, 1.0, 1.0)


def hex_rgb(h):
    return tuple(int(h[i:i + 2], 16) / 255 for i in (1, 3, 5))


def mix(a, b, t):
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t,
            a[2] + (b[2] - a[2]) * t)


def dim(c, k):
    k = 0.0 if k < 0 else 1.0 if k > 1 else k
    return (c[0] * k, c[1] * k, c[2] * k)


def add(a, b):
    return (min(1.0, a[0] + b[0]), min(1.0, a[1] + b[1]), min(1.0, a[2] + b[2]))


def cyc(pal, u):
    """Dégradé cyclique dans la palette, u en tours."""
    u = (u % 1) * len(pal)
    i = int(u) % len(pal)
    return mix(pal[i], pal[(i + 1) % len(pal)], u - int(u))


# ---------------------------------------------------------------- Effets
# g : géométrie, t : temps x vitesse, p : réglages (z = grosseur),
# pal : couleurs, s : mémoire de l'effet, dt : temps écoulé.
def cells(g, size):
    """Découpe le sapin en petits cubes pour grossir les points."""
    key = ("cells", round(size, 3))
    if key not in g._cache:
        ids, out = {}, []
        for q in zip(g.x, g.y, g.z):
            c = tuple(int(v / size) for v in q)
            out.append(ids.setdefault(c, len(ids)))
        g._cache[key] = (out, len(ids))
    return g._cache[key]


def fx_bands(g, t, p, pal, s, dt):
    k = p["count"] / p["zoom"]
    soft = p["size"] / 100
    out = []
    for u in g.along(p["direction"]):
        v = u * k - t * 1.5
        i = math.floor(v)
        f = v - i
        c = pal[i % len(pal)]
        if soft and f > 1 - soft:
            c = mix(c, pal[(i + 1) % len(pal)], (f - 1 + soft) / soft)
        out.append(c)
    return out


def fx_fill(g, t, p, pal, s, dt):
    phase = t * .45
    i = int(phase)
    soft = .12 * p["zoom"]
    front = (phase - i) * (1.05 + soft)
    new, old = pal[i % len(pal)], pal[(i - 1) % len(pal)]
    return [mix(old, new, max(0, min(1, (front - u) / soft)))
            for u in g.along(p["direction"])]


def fx_bigwave(g, t, p, pal, s, dt):
    width = .37 * p["zoom"]
    phase = t * .5
    i = int(phase)
    pos = (phase - i) * (1 + 2 * width) - width
    c = pal[i % len(pal)]
    return [dim(c, 1 - abs(u - pos) / width) for u in g.along(p["direction"])]


def fx_solid(g, t, p, pal, s, dt):
    """Couleur fixe : une couleur, ou des bandes / un dégradé selon l'orientation.
    « Respiration » = 0 : parfaitement immobile."""
    breath = p["taille"] / 100
    k = 1 - breath * .5 * (1 + math.sin(t * 1.6))
    n = len(pal)
    if n == 1:
        return [dim(pal[0], k)] * g.n
    soft = p["size"] / 100
    out = []
    for u in g.along(p["direction"]):
        v = max(0.0, min(.9999, u)) * n
        i = int(v)
        f = v - i
        c = pal[i]
        if soft and f > 1 - soft / 2 and i < n - 1:
            c = mix(c, pal[i + 1], (f - 1 + soft / 2) / soft + .5)
        elif soft and f < soft / 2 and i > 0:
            c = mix(pal[i - 1], c, f / soft + .5)
        out.append(dim(c, k))
    return out


def fx_gradient(g, t, p, pal, s, dt):
    spread = .8 / p["zoom"]
    return [cyc(pal, u * spread - t * .25) for u in g.along(p["direction"])]


def fx_breathe(g, t, p, pal, s, dt):
    low = 1 - p["size"] / 100
    c = dim(cyc(pal, t * .12), low + (1 - low) * (.5 + .5 * math.sin(t * 2)))
    return [c] * g.n


def fx_twinkle(g, t, p, pal, s, dt):
    ids, n = cells(g, .022 * p["zoom"])
    if len(s.get("v", ())) != n:
        s["v"], s["c"] = [0.0] * n, [0] * n
    v, col = s["v"], s["c"]
    for i in range(n):
        v[i] -= dt * 1.8 * p["speed"]
        if v[i] <= 0 and random.random() < dt * (p["size"] + 4) / 40 * p["speed"]:
            v[i], col[i] = 1.0, random.randrange(8)
    return [dim(pal[col[c] % len(pal)], v[c]) for c in ids]


def fx_cascade(g, t, p, pal, s, dt):
    ids, n = cells(g, .045 * p["zoom"])
    flash = [random.random() for _ in range(n)]
    length = .6 * p["zoom"]
    head = (t * .35 % 1) * (1 + length)
    out = []
    for i, u in enumerate(g.along(p["direction"])):
        d = head - u
        k = 1 - d / length if 0 <= d < length else 0
        color = pal[ids[i] % len(pal)]
        if k and flash[ids[i]] < k * p["size"] / 250:
            out.append(mix(color, WHITE, .6))
        else:
            out.append(dim(color, k * .35))
    return out


def fx_snow(g, t, p, pal, s, dt):
    flakes = s.setdefault("f", [])
    wanted = 5 + p["count"] * 4
    while len(flakes) < wanted:
        flakes.append([random.random(), random.uniform(0, 1.6),
                       random.random(), random.uniform(.6, 1.4)])
    del flakes[wanted:]
    for f in flakes:
        f[1] -= dt * .3 * f[3] * p["speed"]
        if f[1] < -.1:
            f[0], f[1], f[2] = random.random(), 1.1, random.random()
    rad = .117 * p["zoom"]
    out = [BLACK] * g.n
    order, ys, pts = by_height(g)
    best = {}
    for fx, fy, fz, _ in flakes:
        for j in range(bisect.bisect_left(ys, fy - rad),
                       bisect.bisect_right(ys, fy + rad)):
            i = order[j]
            v = 1 - math.dist(pts[i], (fx, fy, fz)) / rad
            if v > best.get(i, 0.0):
                best[i] = v
    for i, v in best.items():
        out[i] = mix(out[i], pal[0], min(1, v * 1.5))
    return out


def fx_drift(g, t, p, pal, s, dt):
    """La neige tombe et s'accumule en bas."""
    level = (t * .045) % 1.15
    snow = fx_snow(g, t, p, pal, s, dt)
    out = []
    for i in range(g.n):
        top = level + .04 * math.sin(g.angle[i] * math.tau * 3)
        out.append(pal[0] if g.y[i] < top else snow[i])
    return out


def fx_lightning(g, t, p, pal, s, dt):
    s["wait"] = s.get("wait", 0) - dt * p["speed"]
    if s["wait"] <= 0:
        s["wait"] = random.uniform(.15, 1.4)
        x, z, path = random.random(), random.random(), []
        for k in range(11):
            path.append((x, z))
            x += random.uniform(-.18, .18)
            z += random.uniform(-.18, .18)
        s.update(path=path, life=1.0, color=random.randrange(8))
    s["life"] = max(0, s["life"] - dt * 3.5)
    life = s["life"] * random.choice((1, 1, .35))
    c = pal[s["color"] % len(pal)]
    width = .16 * p["zoom"]
    out = []
    for i in range(g.n):
        px, pz = s["path"][max(0, min(10, int((1 - g.y[i]) * 10 + .5)))]
        near = 1 - math.hypot(g.x[i] - px, g.z[i] - pz) / (width * 2)
        out.append(add(dim(c, life * life * .25),
                       dim(mix(c, WHITE, .5), near * life * 1.6)))
    return out


def fx_fireworks(g, t, p, pal, s, dt):
    booms = s.setdefault("b", [])
    s["wait"] = s.get("wait", 0) - dt * p["speed"]
    if s["wait"] <= 0:
        s["wait"] = 2.5 / p["count"]
        i = random.randrange(g.n)
        booms.append([(g.x[i], g.y[i], g.z[i]), 0.0,
                      random.randrange(len(pal))])
    out = [BLACK] * g.n
    size = .25 + .27 * p["zoom"]
    thick = .1 * p["zoom"]
    points = list(zip(g.x, g.y, g.z))
    for b in booms:
        b[1] += dt * .9 * p["speed"]
        center, age, color = b
        for i, q in enumerate(points):
            k = (1 - abs(math.dist(q, center) - age * size) / thick) * (1 - age)
            if k > 0:
                out[i] = add(out[i], dim(pal[color % len(pal)], k * 1.5))
    s["b"] = [b for b in booms if b[1] < 1]
    return out


def fx_fire(g, t, p, pal, s, dt):
    height = .3 + p["size"] / 120
    f = 1 / p["zoom"]
    low, high = pal[0], pal[1 % len(pal)]
    out = []
    for x, y, z in zip(g.x, g.y, g.z):
        n = (math.sin(x * 11 * f + t * 3.1) + math.sin(z * 13 * f - t * 4.3)
             + math.sin(((x + z) * 7 + y * 9) * f - t * 8)) / 6
        h = max(0, min(1, 1.2 - y / height + n + random.uniform(-.1, .1)))
        out.append(dim(low, h * 2) if h < .5 else mix(low, high, h * 2 - 1))
    return out


def fx_meteors(g, t, p, pal, s, dt):
    drops = s.setdefault("d", [])

    def new(top):
        return [random.random(), random.uniform(1, top), random.random(),
                random.randrange(8)]

    while len(drops) < p["count"] * 2:
        drops.append(new(2.5))
    del drops[p["count"] * 2:]
    tail = .35 * p["zoom"]
    rad = .14 * p["zoom"]
    for d in drops:
        d[1] -= dt * .8 * p["speed"]
        if d[1] < -tail:
            d[:] = new(1.8)
    out = [BLACK] * g.n
    for i in range(g.n):
        for x, y, z, c in drops:
            up = g.y[i] - y
            if 0 <= up < tail and math.hypot(g.x[i] - x, g.z[i] - z) < rad:
                out[i] = add(out[i], dim(pal[c % len(pal)], 1 - up / tail))
    return out


def fx_plasma(g, t, p, pal, s, dt):
    k = 3 / p["zoom"]
    return [cyc(pal, (math.sin(x * k * 2 + t) + math.sin(y * k * 3 - t * 1.3)
                      + math.sin(z * k * 2 + t * .7)) / 6 + t * .05)
            for x, y, z in zip(g.x, g.y, g.z)]


def fx_bubble(g, t, p, pal, s, dt):
    c = (.5 + .35 * math.sin(t * 1.3), .5 + .4 * math.sin(t * .9),
         .5 + .35 * math.cos(t * 1.7))
    color = cyc(pal, t * .15)
    rad = .4 * p["zoom"]
    return [mix(BLACK, color, max(0, min(1, (rad - math.dist(q, c)) * 8)))
            for q in zip(g.x, g.y, g.z)]


def fx_aurora(g, t, p, pal, s, dt):
    k = 1 / p["zoom"]
    out = []
    for a, y, x in zip(g.angle, g.y, g.x):
        wave = (math.sin(a * math.tau * 2 + t * .8)
                + math.sin(x * 5 * k - t * .5)) / 2
        curtain = .55 + .25 * wave
        light = max(0, 1 - abs(y - curtain) / (.31 * p["zoom"]))
        ripple = .65 + .35 * math.sin(a * math.tau * 7 * k + t * 2)
        out.append(dim(cyc(pal, y * .8 * k + wave * .3 + t * .04),
                       light * ripple))
    return out


def fx_galaxy(g, t, p, pal, s, dt):
    arms = p["count"]
    sharp = 3.4
    out = []
    for x, y in zip(g.x, g.y):
        dx, dy = x - .5, y - .45
        r = math.hypot(dx, dy)
        v = (math.atan2(dy, dx) / math.tau) * arms + r * 4 / p["zoom"] - t * .6
        k = (.5 + .5 * math.cos(v * math.tau)) ** (sharp / p["zoom"] ** .5)
        core = max(0, 1 - r / (.14 * p["zoom"]))
        out.append(mix(dim(cyc(pal, r * 1.4 - t * .05), k), WHITE, core))
    return out


def fx_kaleido(g, t, p, pal, s, dt):
    n = p["count"] + 2
    out = []
    for x, y in zip(g.x, g.y):
        dx, dy = x - .5, y - .45
        r = math.hypot(dx, dy) / p["zoom"]
        a = (math.atan2(dy, dx) / math.tau * n) % 1
        a = abs(a - .5) * 2
        v = math.sin(r * 14 - t * 2) + math.sin(a * 4 + t + r * 5)
        out.append(dim(cyc(pal, v * .35 + t * .08), .25 + .75 * abs(v) / 2))
    return out


def fx_pop(g, t, p, pal, s, dt):
    """Des bulles gonflent puis éclatent en flash."""
    items = s.setdefault("b", [])
    while len(items) < p["count"]:
        i = random.randrange(g.n)
        items.append([(g.x[i], g.y[i], g.z[i]), -random.random(),
                      random.randrange(8)])
    del items[p["count"]:]
    top = .22 * p["zoom"]
    out = [BLACK] * g.n
    points = list(zip(g.x, g.y, g.z))
    for b in items:
        b[1] += dt * .6 * p["speed"]
        center, age, c = b
        if age < 0:
            continue
        burst = age > .85
        rad = top * (1.7 if burst else .3 + age)
        color = mix(pal[c % len(pal)], WHITE, .8 if burst else 0)
        for i, q in enumerate(points):
            d = math.dist(q, center)
            if d < rad:
                k = max(0, (1 - age) * 7) if burst else .35 + .65 * d / rad
                out[i] = add(out[i], dim(color, k))
    s["b"] = [b for b in items if b[1] < 1]
    return out


def fx_startree(g, t, p, pal, s, dt):
    """Les étoiles s'allument une à une jusqu'à former le sapin."""
    ids, n = cells(g, .045 * p["zoom"])
    if len(s.get("r", ())) != n:
        s["r"] = [random.random() for _ in range(n)]
    phase = (t * .12) % 1
    full = min(1, phase / .7)
    out = []
    for i in range(g.n):
        r = s["r"][ids[i]]
        born = g.y[i] * .7 + r * .3
        if born > full:
            out.append(BLACK)
            continue
        glow = .6 + .4 * math.sin(t * 4 + r * 40)
        c = dim(pal[ids[i] % len(pal)], glow)
        if full - born < .05 or (phase > .75 and g.y[i] > .86):
            c = WHITE
        out.append(dim(c, (1 - phase) * 12))
    return out


DIGITS = ["111101101101111", "010110010010111", "111001111100111",
          "111001111001111", "101101111001001", "111100111001111",
          "111100111101111", "111001001001001", "111101111101111",
          "111101111001111"]


def fx_countdown(g, t, p, pal, s, dt):
    """10, 9, 8... puis feu d'artifice."""
    step = int(t) % 14
    if step >= 10:
        return fx_fireworks(g, t, dict(p, count=8), pal,
                            s.setdefault("fw", {}), dt)
    text = str(10 - step)
    wide = len(text) * 4 - 1
    h = min(.9, .55 * p["zoom"] ** .5)
    px = min(h / 5, .95 / wide)
    color = pal[step % len(pal)]
    out = []
    for x, y in zip(g.x, g.y):
        col = math.floor((x - .5) / px + wide / 2)
        row = math.floor((.4 + px * 2.5 - y) / px)
        on = (0 <= col < wide and 0 <= row < 5 and col % 4 < 3
              and DIGITS[int(text[col // 4])][row * 3 + col % 4] == "1")
        out.append(color if on else BLACK)
    return out


def points(g):
    if "pts" not in g._cache:
        g._cache["pts"] = list(zip(g.x, g.y, g.z))
    return g._cache["pts"]


def led(g):
    """Une position prise au hasard sur le sapin."""
    return points(g)[random.randrange(g.n)]


def by_height(g):
    """Les LED rangées de bas en haut : (numéros, hauteurs, positions)."""
    if "ysort" not in g._cache:
        pts = points(g)
        order = sorted(range(g.n), key=lambda i: pts[i][1])
        g._cache["ysort"] = (order, [pts[i][1] for i in order], pts)
    return g._cache["ysort"]


def splat(out, g, center, rad, color, k=1.0):
    """Ajoute une boule de lumière (ne regarde que les LED à portée)."""
    cy = center[1]
    order, ys, pts = by_height(g)
    for j in range(bisect.bisect_left(ys, cy - rad),
                   bisect.bisect_right(ys, cy + rad)):
        i = order[j]
        d = math.dist(pts[i], center)
        if d < rad:
            out[i] = add(out[i], dim(color, (1 - d / rad) * 1.8 * k))


def on_tree(angle, y):
    r = .5 * (1 - y) + .02
    return (.5 + r * math.cos(angle), y, .5 + r * math.sin(angle))


def fx_fairy(g, t, p, pal, s, dt):
    """Des fées montent en tournant et laissent de la poussière d'étoiles."""
    out = [BLACK] * g.n
    length = int(4 + 5 * p["zoom"])
    for f in range(p["count"]):
        color = pal[f % len(pal)]
        for k in range(length):
            u = t * .18 + f / p["count"] - k * .012
            pos = on_tree(u * math.tau * 3 + f * 2.4, u % 1)
            c = mix(color, WHITE, .8) if k == 0 else color
            tw = 1 if k == 0 else random.uniform(.3, 1)
            splat(out, g, pos, .09, c, (1 - k / length) * tw)
    return out


def fx_fireflies(g, t, p, pal, s, dt):
    flies = s.setdefault("f", [])
    while len(flies) < p["count"] * 3:
        flies.append([led(g), led(g), random.random(), random.random()])
    del flies[p["count"] * 3:]
    out = [BLACK] * g.n
    for i, f in enumerate(flies):
        f[2] += dt * .35 * p["speed"]
        if f[2] >= 1:
            f[0], f[1], f[2] = f[1], led(g), 0.0
        pos = tuple(a + (b - a) * f[2] for a, b in zip(f[0], f[1]))
        glow = max(0, math.sin(t * 2.5 + f[3] * 20))
        splat(out, g, pos, .06 * p["zoom"] + .02, pal[i % len(pal)], glow)
    return out


def fx_tornado(g, t, p, pal, s, dt):
    out = []
    for a, y in zip(g.angle, g.y):
        v = a * p["count"] + y * y * 4 / p["zoom"] - t * 1.8
        k = (.5 + .5 * math.cos(v * math.tau)) ** 3
        out.append(dim(cyc(pal, y * .7 - t * .1), k * (.35 + .65 * y)))
    return out


def fx_helix(g, t, p, pal, s, dt):
    width = .07 * p["zoom"]
    out = []
    for a, y in zip(g.angle, g.y):
        c = BLACK
        for strand in (0, 1):
            d = (a - y * p["count"] / 2 + t * .25 - strand / 2) % 1
            d = min(d, 1 - d)
            c = add(c, dim(pal[strand % len(pal)], (1 - d / width) * 1.5))
        out.append(c)
    return out


def fx_lava(g, t, p, pal, s, dt):
    blobs = []
    for i in range(p["count"] + 2):
        blobs.append((.5 + .3 * math.sin(t * .31 + i * 2.1),
                      .5 + .5 * math.sin(t * (.23 + i * .037) + i * 1.7),
                      .5 + .3 * math.cos(t * .27 + i * 4.2)))
    rad = .16 * p["zoom"]
    out = []
    for q in points(g):
        field, near, best = 0.0, 0, 9.0
        for i, b in enumerate(blobs):
            d = math.dist(q, b)
            field += max(0, 1 - d / (rad * 2)) ** 2
            if d < best:
                near, best = i, d
        k = max(0, min(1, (field - .15) * 5))
        out.append(dim(pal[near % len(pal)], k))
    return out


def fx_shock(g, t, p, pal, s, dt):
    n = int(t * .8)
    if s.get("n") != n:
        s["n"], s["c"] = n, led(g)
    age = t * .8 - n
    thick = .09 * p["zoom"]
    color = pal[n % len(pal)]
    out = []
    for q in points(g):
        d = math.dist(q, s["c"])
        k = max(0, 1 - abs(d - age * 1.4) / thick) * (1 - age * .6)
        flash = max(0, 1 - age * 7) if d < .25 else 0
        out.append(add(dim(color, k * 1.5), dim(WHITE, flash)))
    return out


CURTAIN_WAYS = ["Du centre vers les côtés", "Des côtés vers le centre",
                "De haut en bas", "De bas en haut", "De gauche à droite",
                "De droite à gauche",
                "Du centre vers le haut et le bas",
                "Du haut et du bas vers le centre"]
CURTAIN_BOTH = [CURTAIN_WAYS[0], CURTAIN_WAYS[1],
                CURTAIN_WAYS[6], CURTAIN_WAYS[7]]   # le rideau arrive des deux côtés à la fois


def fx_curtain(g, t, p, pal, s, dt):
    """Un rideau s'ouvre et dévoile la couleur suivante."""
    phase = t * .3
    i = int(phase)
    gap = min(1, (phase - i) * 1.5) * .65
    soft = .04 * p["zoom"]
    front, back = pal[i % len(pal)], pal[(i + 1) % len(pal)]
    way = p.get("direction")
    out = []
    for x, y in zip(g.x, g.y):
        if way == CURTAIN_WAYS[1]:
            d = .5 - abs(x - .5)
        elif way == CURTAIN_WAYS[2]:
            d = (1 - y) * .5
        elif way == CURTAIN_WAYS[3]:
            d = y * .5
        elif way == CURTAIN_WAYS[4]:
            d = x * .5
        elif way == CURTAIN_WAYS[5]:
            d = (1 - x) * .5
        elif way == CURTAIN_WAYS[6]:
            d = abs(y - .5)
        elif way == CURTAIN_WAYS[7]:
            d = .5 - abs(y - .5)
        else:
            d = abs(x - .5)
        k = max(0, min(1, (gap - d) / soft))
        fold = .6 + .4 * abs(math.sin(x * 22))
        out.append(mix(dim(front, fold), back, k))
    return out


def fx_stack(g, t, p, pal, s, dt):
    """Les guirlandes tombent et s'empilent."""
    n = p["count"] + 2
    phase = (t * .7) % (n + 2)
    done = int(phase)
    falling = 1 - (phase - done) * (1 - done / n) if done < n else -9
    fade = min(1, (n + 2 - phase) * 1.5)
    out = []
    for y in g.y:
        band = min(n - 1, int(y * n))
        if band < done:
            out.append(dim(pal[band % len(pal)], fade))
        elif abs(y - falling) < .5 / n:
            out.append(pal[done % len(pal)])
        else:
            out.append(BLACK)
    return out


def fx_butterfly(g, t, p, pal, s, dt):
    k = 1 / p["zoom"]
    out = []
    for x, y in zip(g.x, g.y):
        dx, dy = (x - .5) * k, (y - .45) * k
        r2 = dx * dx + dy * dy + 1e-4
        n = (dx * dx - dy * dy) / r2
        wing = abs(math.sin(r2 * 22 - t * 2 + n * 2))
        out.append(dim(cyc(pal, n * .4 + math.sqrt(r2) - t * .12), wing))
    return out


def fx_glass(g, t, p, pal, s, dt):
    """Vitrail : des morceaux de couleur qui changent doucement."""
    n = p["count"] * 3 + 3
    if len(s.get("c", ())) != n:
        s["c"] = [led(g) for _ in range(n)]
    joint = p["size"] / 600
    out = []
    for q in points(g):
        a = b = 9.0
        who = 0
        for i, c in enumerate(s["c"]):
            d = math.dist(q, c)
            if d < a:
                a, b, who = d, a, i
            elif d < b:
                b = d
        if b - a < joint:
            out.append(BLACK)
        else:
            glow = .65 + .35 * math.sin(t * 1.5 + who * 2.3)
            out.append(dim(cyc(pal, who * .37 + t * .06), glow))
    return out


def fx_comets(g, t, p, pal, s, dt):
    out = [BLACK] * g.n
    length = int(5 + 4 * p["zoom"])
    rad = .03 + .1 * p["size"] / 100      # largeur des comètes
    for c in range(p["count"]):
        color = pal[c % len(pal)]
        for k in range(length):
            u = t - k * .05
            y = .45 + .42 * math.sin(u * (.7 + c * .13) + c * 2)
            pos = on_tree(u * (2.2 + c * .2) + c * 1.9, y)
            splat(out, g, pos, rad, mix(color, WHITE, .7 if k < 2 else 0),
                  1 - k / length)
    return out


def fx_candles(g, t, p, pal, s, dt):
    wanted = p["count"] * 4
    if len(s.get("c", ())) != wanted:
        s["c"] = [[led(g), 1.0] for _ in range(wanted)]
    out = [BLACK] * g.n
    for i, c in enumerate(s["c"]):
        if random.random() < dt * p["speed"] * 4:
            c[1] = random.uniform(.35, 1)
        splat(out, g, c[0], .07 * p["zoom"], pal[i % len(pal)], c[1])
    return out


def fx_spiral(g, t, p, pal, s, dt):
    fill = max(.05, p["size"] / 100)
    turns = 1.5 / p["zoom"]
    out = []
    for a, y in zip(g.angle, g.y):
        v = (a + y * turns) * p["count"] - t
        i = math.floor(v)
        out.append(pal[i % len(pal)] if v - i <= fill else BLACK)
    return out


def fx_radar(g, t, p, pal, s, dt):
    fill = max(.05, p["size"] / 100)
    out = []
    for a in g.angle:
        v = t * .4 - a * p["count"]
        f = v % 1
        # à 100 % les faisceaux se touchent sans zone sombre
        k = (1 if fill >= 1 else 1 - (f / fill) ** 3) if f <= fill else 0
        out.append(dim(pal[(-math.floor(v)) % len(pal)], k))
    return out


def fx_rings(g, t, p, pal, s, dt):
    fill = max(.05, p["size"] / 100)
    out = []
    for d in g.center:
        v = d * p["count"] - t
        i = math.floor(v)
        out.append(pal[i % len(pal)] if v - i <= fill else BLACK)
    return out


# -- effets de fêtes et de saisons (formes dessinées sur la face du sapin)
def sprite(out, g, cx, cy, size, shape, color):
    """Dessine une forme. shape(u, v) reçoit des coordonnées de -1 à 1."""
    for i, (x, y) in enumerate(zip(g.x, g.y)):
        u, v = (x - cx) / size, (y - cy) / size
        if -1.3 < u < 1.3 and -1.3 < v < 1.3:
            k = shape(u, v)
            if k:
                out[i] = dim(color, k)


def heart(u, v):
    u, v = u * 1.2, v * 1.2 + .1
    return 1 if (u * u + v * v - 1) ** 3 - u * u * v ** 3 <= 0 else 0


def risers(g, s, dt, p, n, direction=1):
    """Objets qui montent (1) ou descendent (-1) le long du sapin."""
    items = s.setdefault("o", [])
    while len(items) < n:
        i = len(items)
        items.append([random.uniform(-1, 1), (i + random.random()) / n * 1.3
                      - .15, random.randrange(8), random.uniform(.8, 1.2)])
    del items[n:]
    for o in items:
        o[1] += dt * .17 * p["speed"] * o[3] * direction
        if not -.2 <= o[1] <= 1.15:
            o[0], o[1] = random.uniform(-1, 1), -.15 if direction > 0 else 1.12
            o[2] = random.randrange(8)
    for o in items:
        wide = g.half_width(o[1])
        yield .5 + o[0] * wide, o[1], o[2], o[3]


def fx_hearts(g, t, p, pal, s, dt):
    out = [BLACK] * g.n
    for x, y, c, _ in risers(g, s, dt, p, p["count"]):
        sprite(out, g, x, y, .09 * p["zoom"], heart, pal[c % len(pal)])
    return out


def fx_heartbeat(g, t, p, pal, s, dt):
    beat = (t * 1.1) % 1
    kick = max(0, 1 - beat * 5) + .7 * max(0, 1 - abs(beat - .3) * 6)
    out = [dim(pal[-1], kick * .12)] * g.n
    sprite(out, g, .5, .4, .2 * p["zoom"] * (1 + .35 * kick), heart,
           dim(pal[0], .55 + kick * .45))
    return out


def fx_pumpkins(g, t, p, pal, s, dt):
    stem = pal[1 % len(pal)]
    lit = [random.uniform(.7, 1) for _ in range(2)]

    glow = pal[2 % len(pal)]

    def inside(u, v):
        """Yeux et bouche, éclairés comme par une bougie."""
        eye = .02 < v < .55 and abs(abs(u) - .42) < (.55 - v) * .6
        teeth = .1 * (1 if int((u + 2) * 3) % 2 else -1)
        mouth = abs(u) < .75 and abs(v + .46 - u * u * .45 - teeth) < .17
        return eye or mouth

    def skin(u, v):
        return .55 if u * u / 1.2 + v * v <= 1 and not inside(u, v) else 0

    def face(u, v):
        return lit[0] if u * u / 1.2 + v * v <= 1 and inside(u, v) else 0

    out = [BLACK] * g.n
    size = (.22 if p["count"] == 1 else .13) * p["zoom"]
    places = [(.5, .3), (.5, .64), (.27, .1), (.73, .1), (.5, .08),
              (.5, .85)]
    bob = .015 * math.sin(t * 2)
    for i, (x, y) in enumerate(places[:max(1, min(6, p["count"]))]):
        k = size if i < 2 else size * .7
        sprite(out, g, x, y + bob * (-1) ** i, k, skin, pal[0])
        sprite(out, g, x, y + bob * (-1) ** i, k, face, glow)
        sprite(out, g, x, y + k * 1.05, k * .28,
               lambda u, v: 1 if abs(u) < .6 else 0, stem)
    return out


def fx_bats(g, t, p, pal, s, dt):
    flap = math.sin(t * 9)

    def bat(u, v):
        a = abs(u)
        if a < .18:
            return 1 if -.35 < v < .45 else 0
        wing = v - flap * a * .55
        return 1 if a < 1.2 and -.3 + .18 * abs(
            math.sin(a * 8)) < wing < .35 - a * .12 else 0

    out = [dim(pal[-1], .1)] * g.n
    for i in range(p["count"]):
        a = t * (.5 + i * .09) + i * 2.4
        y = .45 + .33 * math.sin(t * .37 + i * 1.7)
        sprite(out, g, .5 + math.sin(a) * .4 * (1 - y), y, .1 * p["zoom"],
               bat, pal[0])
    return out


def fx_ghosts(g, t, p, pal, s, dt):
    def ghost(u, v):
        if abs(u) > .75 or v < -.8 + .15 * math.sin(u * 12 + t * 6):
            return 0
        if v > .2 and u * u + (v - .2) ** 2 > .56:
            return 0
        if (abs(u) - .28) ** 2 + (v - .28) ** 2 < .035:
            return 0
        return .9

    out = [BLACK] * g.n
    for i in range(p["count"]):
        phase = (t * .16 + i / p["count"]) % 1
        turn = int(t * .16 + i / p["count"])
        y = .15 + .55 * ((turn * .37 + i * .61) % 1)
        x = .5 + .6 * ((turn * .73 + i * .29) % 1 - .5) * (1 - y)
        fade = math.sin(phase * math.pi)
        sprite(out, g, x, y + phase * .08, .13 * p["zoom"], ghost,
               dim(pal[i % len(pal)], fade))
    return out


def fx_leaves(g, t, p, pal, s, dt):
    out = [BLACK] * g.n
    rad = .075 * p["zoom"]
    items = list(risers(g, s, dt, p, p["count"] * 5, -1))
    for i, (x, y, c, k) in enumerate(items):
        z = .5 + .4 * (1 - y) * math.sin(i * 2.4 + t * k)
        splat(out, g, (x + .06 * math.sin(t * 2 * k + i), y, z), rad,
              pal[c % len(pal)])
    return out


def fx_confetti(g, t, p, pal, s, dt):
    ids, n = cells(g, .045 * p["zoom"])
    if len(s.get("v", ())) != n:
        s["v"], s["c"] = [0.0] * n, [0] * n
    v, col = s["v"], s["c"]
    rate = dt * p["speed"] * p["count"] * .25
    for i in range(n):
        v[i] -= dt * p["speed"] * .9
        if v[i] <= 0 and random.random() < rate:
            v[i], col[i] = 1.0, random.randrange(8)
    return [pal[col[c] % len(pal)] if v[c] > .25 else BLACK for c in ids]


def fx_balloons(g, t, p, pal, s, dt):
    def balloon(u, v):
        if u * u / .5 + (v - .15) ** 2 / .7 <= 1:
            return 1 if (u + .25) ** 2 + (v - .45) ** 2 > .03 else .35
        return .3 if v < -.65 and abs(u - .1 * math.sin(v * 9)) < .12 else 0

    out = [BLACK] * g.n
    for x, y, c, _ in risers(g, s, dt, p, p["count"]):
        sprite(out, g, x, y, .11 * p["zoom"], balloon, pal[c % len(pal)])
    return out


def fx_rockets(g, t, p, pal, s, dt):
    """Des fusées montent puis explosent en gerbe."""
    rockets = s.setdefault("r", [])
    while len(rockets) < p["count"]:
        rockets.append([-random.random(), random.uniform(.55, .85),
                        random.random() * math.tau, random.randrange(8)])
    del rockets[p["count"]:]
    out = [BLACK] * g.n
    reach = .26 * p["zoom"]
    for r in rockets:
        r[0] += dt * .55 * p["speed"]
        age, top, angle, c = r
        color = pal[c % len(pal)]
        center = on_tree(angle, top)
        if 0 <= age < .5:
            for k in range(4):
                y = top * max(0, age * 2 - k * .07)
                splat(out, g, on_tree(angle, y), .07, WHITE, 1 - k / 4)
        elif age >= .5:
            u = (age - .5) * 2
            for i, q in enumerate(points(g)):
                d = math.dist(q, center)
                if d < reach * (u ** .5) * 1.3:
                    spark = random.random() < .55 * (1 - u) + .05
                    if spark:
                        out[i] = add(out[i], dim(color, (1 - u) * 1.6))
    s["r"] = [r for r in rockets if r[0] < 1]
    return out


def fx_equalizer(g, t, p, pal, s, dt):
    n = p["count"] + 3
    levels = [.15 + .75 * abs(math.sin(t * (2.1 + (i * .77) % 1.9) + i * 1.9))
              * (.6 + .4 * abs(math.sin(t * 3.3 + i))) for i in range(n)]
    height = min(1.3, .5 + .5 * p["zoom"])
    out = []
    for a, y in zip(g.angle, g.y):
        v = a * n
        i = int(v) % n
        on = y < levels[i] * height and .08 < v % 1 < .92
        out.append(cyc(pal, min(.99, y) * (len(pal) - 1) / len(pal))
                   if on else BLACK)
    return out


def fx_ocean(g, t, p, pal, s, dt):
    k = 1 / p["zoom"]
    out = []
    for a, y, x in zip(g.angle, g.y, g.x):
        swell = (math.sin(a * math.tau * 2 + t * 1.3)
                 + .6 * math.sin(x * 9 * k - t * 2)) / 1.6
        level = .45 + .2 * k ** .3 * swell + .15 * math.sin(t * .5)
        if y < level - .06:
            out.append(dim(cyc(pal, y * 1.2 * k + swell * .15),
                           .45 + .55 * y / max(.1, level)))
        elif y < level:
            out.append(WHITE)
        else:
            out.append(BLACK)
    return out


def fx_flowers(g, t, p, pal, s, dt):
    out = [BLACK] * g.n
    places = [(.5, .35), (.32, .14), (.68, .16), (.5, .66), (.37, .5),
              (.64, .47), (.5, .12), (.5, .83)]
    for i, (cx, cy) in enumerate(places[:max(1, min(8, p["count"]))]):
        age = (t * .22 + i * .31) % 1
        grow = min(1, age * 2.5)
        fade = min(1, (1 - age) * 4)

        def flower(u, v):
            r = math.hypot(u, v)
            if r < .22:
                return -1
            petal = .35 + .65 * abs(math.cos(math.atan2(v, u) * 3 + t * .4))
            return fade if r < petal * grow else 0

        size = .15 * p["zoom"]
        sprite(out, g, cx, cy, size, lambda u, v: max(0, flower(u, v)),
               pal[i % len(pal)])
        sprite(out, g, cx, cy, size,
               lambda u, v: fade if flower(u, v) < 0 else 0,
               hex_rgb("#ffd000"))
    return out


def fx_candy(g, t, p, pal, s, dt):
    out = []
    n = p["count"]
    for a, y in zip(g.angle, g.y):
        v = (a + y * 1.6 / p["zoom"]) * n - t * .8
        i = math.floor(v)
        f = v - i
        c = pal[i % len(pal)]
        if .4 < f < .5 or .6 < f < .7:
            c = pal[(i + 1) % len(pal)]
        out.append(c)
    return out


def fx_gifts(g, t, p, pal, s, dt):
    def box(u, v):
        if abs(u) < .8 and -.8 < v < .55:
            return 1
        return 0

    def ribbon(u, v):
        if abs(u) < .14 and -.8 < v < .55:
            return 1
        bow = (abs(u) - .27) ** 2 + (v - .75) ** 2
        return 1 if .015 < bow < .08 or (abs(u) < .8 and abs(v - .2) < .12) \
            else 0

    out = [BLACK] * g.n
    places = [(.37, .16), (.64, .22), (.5, .48), (.46, .73), (.5, .1),
              (.6, .56)]
    for i, (x, y) in enumerate(places[:max(1, min(6, p["count"]))]):
        hop = max(0, math.sin(t * 2.5 + i * 2)) * .05
        size = .11 * p["zoom"]
        sprite(out, g, x, y + hop, size, box, pal[i % len(pal)])
        sprite(out, g, x, y + hop, size, ribbon, pal[(i + 1) % len(pal)])
    return out


def fx_cake(g, t, p, pal, s, dt):
    """Un gâteau avec ses bougies qui vacillent."""
    z = min(1.5, p["zoom"] ** .5)
    candles = p["count"]
    flames = [.95 + .25 * math.sin(t * (7 + i % 3) + i * 2.1)
              for i in range(candles)]
    out = []
    for x, y in zip(g.x, g.y):
        u, c = (x - .5) / z, BLACK
        if abs(u) < .34 and .05 < y < .24 * z:
            c = pal[0]
        elif abs(u) < .24 and .24 * z <= y < .4 * z:
            c = pal[1 % len(pal)]
        elif abs(u) < .24:
            v = (u + .22) / .44 * max(1, candles - 1)
            i = int(v + .5)
            if i < candles and abs(v - i) < .22:
                if .4 * z <= y < .52 * z:
                    c = pal[2 % len(pal)]
                elif .54 * z <= y < .54 * z + .1 * flames[i]:
                    c = (1.0, .55, .05)
        out.append(c)
    return out


def fx_ola(g, t, p, pal, s, dt):
    """La ola du stade : une vague qui fait le tour."""
    width = .22 * p["zoom"]
    turn = int(t * .6)
    out = []
    for a, y in zip(g.angle, g.y):
        d = (t * .6 - a) % 1
        k = max(0, 1 - d / width)
        team = int(y * (p["count"] + 1)) + turn
        out.append(mix(dim(pal[team % len(pal)], .08 + .92 * k), WHITE,
                       max(0, k - .85) * 5))
    return out


# -- effets 3D déjantés
def turned(g, a, b):
    """Positions centrées puis tournées dans les trois dimensions."""
    ca, sa, cb, sb = math.cos(a), math.sin(a), math.cos(b), math.sin(b)
    for x, y, z in points(g):
        x, y, z = x - .5, y - .45, z - .5
        x, z = x * ca - z * sa, x * sa + z * ca
        y, z = y * cb - z * sb, y * sb + z * cb
        yield x, y, z


def fx_blades(g, t, p, pal, s, dt):
    width = .07 * p["zoom"]
    out = [BLACK] * g.n
    for k in range(p["count"]):
        pts = turned(g, t * (1.1 + k * .37) + k * 2, t * (.8 + k * .23) + k)
        color = pal[k % len(pal)]
        for i, (x, y, z) in enumerate(pts):
            d = abs(y)
            if d < width:
                out[i] = add(out[i], dim(color, (1 - d / width) * 2))
    return out


def fx_gyro(g, t, p, pal, s, dt):
    width = .08 * p["zoom"]
    out = [BLACK] * g.n
    for k in range(p["count"]):
        radius = .42 - .3 * k / max(1, p["count"])
        pts = turned(g, t * (1 + k * .5), t * (1.7 - k * .21) + k * 1.3)
        for i, (x, y, z) in enumerate(pts):
            d = math.hypot(math.hypot(x, z) - radius, y)
            if d < width:
                out[i] = add(out[i], dim(pal[k % len(pal)],
                                         (1 - d / width) * 2))
    return out


def fx_checker(g, t, p, pal, s, dt):
    size = .22 * p["zoom"]
    jump = int(t * 1.5)
    out = []
    for x, y, z in turned(g, t * .9, math.sin(t * .7) * 1.4):
        v = (math.floor(x / size) + math.floor(y / size)
             + math.floor(z / size))
        out.append(pal[(v + jump) % len(pal)] if (v + jump) % 2 else
                   dim(pal[(v + jump) % len(pal)], .1))
    return out


def fx_slices(g, t, p, pal, s, dt):
    """Des quartiers de couleur qui culbutent dans tous les sens."""
    n = p["count"] + 1
    swing = 3 * math.sin(t * .6)
    out = []
    for x, y, z in turned(g, t * 1.6, swing):
        v = (math.atan2(z, x) / math.tau + y * (p["zoom"] - 1) * .5) * n
        out.append(pal[math.floor(v) % len(pal)])
    return out


def fx_balls(g, t, p, pal, s, dt):
    balls = s.setdefault("b", [])
    while len(balls) < p["count"]:
        balls.append([[random.random() for _ in range(3)],
                      [random.choice((-1, 1)) * random.uniform(.35, .8)
                       for _ in range(3)]])
    del balls[p["count"]:]
    out = [BLACK] * g.n
    for n, (pos, vel) in enumerate(balls):
        for a in range(3):
            pos[a] += vel[a] * dt * p["speed"]
            low, high = 0, 1
            if a != 1:      # le sapin se resserre vers le haut
                low = max(0, min(.45, pos[1] / 2))
                high = 1 - low
            if pos[a] < low:
                pos[a], vel[a] = low, abs(vel[a])
            elif pos[a] > high:
                pos[a], vel[a] = high, -abs(vel[a])
        splat(out, g, tuple(pos), .13 * p["zoom"], pal[n % len(pal)])
    return out


def fx_quake(g, t, p, pal, s, dt):
    """Tout le sapin est secoué."""
    power = .12 * p["zoom"]
    hit = int(t * 9)
    rnd = random.Random(hit)
    dx, dy = rnd.uniform(-power, power), rnd.uniform(-power, power)
    n = p["count"]
    out = []
    for x, y in zip(g.x, g.y):
        band = math.floor((y + dy + (x + dx - .5) * math.sin(hit) * .8) * n)
        out.append(pal[band % len(pal)])
    return out


def fx_washer(g, t, p, pal, s, dt):
    """Tambour de machine à laver : ça tourne, ça s'arrête, ça repart."""
    spin = 7 * math.sin(t * .8) + t
    twist = 5 * math.sin(t * .8) / p["zoom"]
    n = p["count"]
    out = []
    for a, y in zip(g.angle, g.y):
        v = (a + spin * .16 + (y - .4) * twist * .25) * n
        i = math.floor(v)
        out.append(dim(pal[i % len(pal)], .15 + .85 * math.sin((v - i)
                                                              * math.pi)))
    return out


def fx_bigbang(g, t, p, pal, s, dt):
    cycle = t * .6
    n, age = int(cycle), cycle % 1
    thick = .12 * p["zoom"]
    out = []
    for d in g.center:
        if age < .4:        # tout s'effondre vers le centre
            edge = 1.15 * (1 - age / .4)
            k = 1 if abs(d - edge) < thick else 0
            c = dim(pal[n % len(pal)], k)
        else:               # puis explose
            u = (age - .4) / .6
            c = BLACK
            for ring in range(3):
                k = 1 - abs(d - u * 1.8 + ring * .25) / thick
                c = add(c, dim(pal[(n + ring) % len(pal)], k * (1 - u * .5)))
            c = add(c, dim(WHITE, (1 - u * 5) * (1 - d)))
        out.append(c)
    return out


def fx_blackhole(g, t, p, pal, s, dt):
    arms = p["count"]
    pull = 3 / p["zoom"]
    out = []
    for x, y, z in points(g):
        dx, dy = x - .5, y - .42
        r = math.sqrt(dx * dx + dy * dy + (z - .5) ** 2) + .02
        v = math.atan2(dy, dx) / math.tau * arms + math.log(r) * pull + t * 1.4
        k = (.5 + .5 * math.cos(v * math.tau)) ** 2
        out.append(dim(cyc(pal, r * 1.5 + t * .3),
                       k * min(1, max(0, r - .09) * 9)))
    return out


def fx_glitch(g, t, p, pal, s, dt):
    step = int(t * 6)
    rnd = random.Random(step)
    n = p["count"] + 2
    shift = [rnd.uniform(-1, 1) for _ in range(n)]
    pick = [rnd.randrange(len(pal)) for _ in range(n)]
    width = .25 * p["zoom"]
    out = []
    for x, y, z in points(g):
        band = min(n - 1, int(y * n))
        u = (x + z * .5 + shift[band]) / width
        out.append(pal[(pick[band] + math.floor(u)) % len(pal)]
                   if math.floor(u) % 3 else BLACK)
    return out


def fx_elevator(g, t, p, pal, s, dt):
    """Des disques qui montent, descendent et se croisent."""
    width = .07 * p["zoom"]
    out = [BLACK] * g.n
    for k in range(p["count"]):
        level = .5 + .48 * math.sin(t * (1.8 + k * .43) + k * 1.9)
        tilt = .45 * math.sin(t * (1.1 + k * .3) + k)
        turn = t * 2 + k
        for i, (x, y, z) in enumerate(points(g)):
            h = level + tilt * ((x - .5) * math.cos(turn)
                                + (z - .5) * math.sin(turn))
            d = abs(y - h)
            if d < width:
                out[i] = add(out[i], dim(pal[k % len(pal)],
                                         (1 - d / width) * 2))
    return out


def fx_jelly(g, t, p, pal, s, dt):
    """Une gelée qui tremblote."""
    k = 1 / p["zoom"]
    out = []
    for x, y, z in points(g):
        wob = math.sin(t * 7) * .13 * math.sin(y * 7)
        wob2 = math.cos(t * 5.3) * .1 * math.sin((x + z) * 6)
        v = (math.hypot(x - .5 - wob, z - .5 - wob) * 3 + y * 2 + wob2 * 3) * k
        out.append(cyc(pal, v - t * .5))
    return out


# -- boîte de nuit et laser show (faisceaux sur la face du sapin)
ORIGIN_POINTS = {
    # nom : liste de (x, y, angle central, ouverture en degrés)
    "En bas": [(.5, 0, 90, 80)],
    "Au centre": [(.5, .4, 90, 360)],
    "En haut": [(.5, 1, -90, 80)],
    "À gauche": [(.05, .3, 20, 100)],
    "À droite": [(.95, .3, 160, 100)],
    "En bas et en haut": [(.5, 0, 90, 80), (.5, 1, -90, 80)],
    "Les deux coins du bas": [(.08, 0, 60, 70), (.92, 0, 120, 70)],
}
ORIGINS = list(ORIGIN_POINTS)


def noise(i, x):
    """Hasard qui évolue en douceur, entre 0 et 1."""
    k = math.floor(x)
    f = x - k
    f = f * f * (3 - 2 * f)
    a = (math.sin(i * 127.1 + k * 311.7) * 43758.5453) % 1
    b = (math.sin(i * 127.1 + (k + 1) * 311.7) * 43758.5453) % 1
    return a + (b - a) * f


def polar(g, origin):
    """Angle et distance de chaque LED vues depuis un point de départ."""
    key = ("polar", origin)
    if key not in g._cache:
        ox, oy = origin
        g._cache[key] = [(math.atan2(y - oy, x - ox), math.hypot(x - ox,
                                                                 y - oy))
                         for x, y in zip(g.x, g.y)]
    return g._cache[key]


def beams(out, g, origin, rays):
    """Trace des faisceaux : rays = [(angle, demi-largeur, couleur)]."""
    for i, (a, r) in enumerate(polar(g, origin)):
        for angle, width, color in rays:
            d = abs((a - angle + math.pi) % math.tau - math.pi)
            if d < 1.5:
                limit = max(.016, r * width)
                off = r * math.sin(d)
                if off < limit:
                    out[i] = add(out[i], dim(color, (1 - off / limit) * 2.5))


def width_of(p, i, t):
    """Demi-largeur d'un faisceau, qui varie au hasard si demandé."""
    change = p["size"] / 100
    return .05 * p["zoom"] * max(.15, 1 + change * (noise(i, t * 1.7) * 3
                                                    - 1.5))


def fan(spread, centre, i, n):
    if spread >= 360:
        return math.tau * i / n
    pos = i / (n - 1) - .5 if n > 1 else 0
    return math.radians(centre + pos * spread)


def fx_laser_fan(g, t, p, pal, s, dt):
    """Un éventail de faisceaux qui s'ouvre, se ferme et ondule."""
    n = p["count"] + 1
    out = [BLACK] * g.n
    for k, (x, y, centre, spread) in enumerate(ORIGIN_POINTS[p["origin"]]):
        if spread >= 360:
            turn, openness = t * 25, spread
        else:
            turn = 12 * math.sin(t * .9 + k)
            openness = spread * (.45 + .55 * abs(math.sin(t * .6 + k)))
        rays = [(fan(openness, centre + turn, i, n), width_of(p, i, t),
                 pal[i % len(pal)]) for i in range(n)]
        beams(out, g, (x, y), rays)
    return out


def fx_laser_sweep(g, t, p, pal, s, dt):
    """Les faisceaux balaient d'un côté à l'autre, chacun à son rythme."""
    n = p["count"]
    out = [BLACK] * g.n
    for k, (x, y, centre, spread) in enumerate(ORIGIN_POINTS[p["origin"]]):
        rays = []
        for i in range(n):
            if spread >= 360:
                angle = t * (1.3 if i % 2 else -1) + i * math.tau / n
            else:
                swing = math.sin(t * (1.1 + .23 * i) + i * 1.9 + k)
                angle = math.radians(centre + swing * spread * .55)
            rays.append((angle, width_of(p, i, t), pal[i % len(pal)]))
        beams(out, g, (x, y), rays)
    return out


def fx_laser_cross(g, t, p, pal, s, dt):
    """Deux sources dont les faisceaux se croisent."""
    n = p["count"]
    place = p["origin"]
    sources = {
        "En bas": [(.05, 0, 65), (.95, 0, 115)],
        "En haut": [(.05, 1, -65), (.95, 1, -115)],
        "Au centre": [(.5, .4, 0), (.5, .4, 180)],
        "À gauche": [(.05, .05, 40), (.05, .75, -20)],
        "À droite": [(.95, .05, 140), (.95, .75, 200)],
        "En bas et en haut": [(.5, 0, 90), (.5, 1, -90)],
        "Les deux coins du bas": [(.08, 0, 55), (.92, 0, 125)],
    }[place]
    out = [BLACK] * g.n
    for k, (x, y, centre) in enumerate(sources):
        sway = 28 * math.sin(t * 1.4 + k * math.pi)
        rays = [(math.radians(centre + sway + (i - (n - 1) / 2) * 60 / n),
                 width_of(p, i + k * 20, t), pal[(k + i // 3) % len(pal)])
                for i in range(n)]
        beams(out, g, (x, y), rays)
    return out


def fx_laser_show(g, t, p, pal, s, dt):
    """La figure change toutes les mesures, comme un vrai laser show."""
    beat = t * 2.2
    scene = int(beat / 4)
    figure = int(noise(7, scene) * 997) % 4
    n = p["count"] + 1
    color = pal[scene % len(pal)]
    other = pal[(scene + 1) % len(pal)]
    punch = 1 - .35 * (beat % 1)
    out = [BLACK] * g.n
    for x, y, centre, spread in ORIGIN_POINTS[p["origin"]]:
        rays = []
        for i in range(n):
            width = width_of(p, i, t)
            c = color if i % 2 else other
            if figure == 0:      # ouverture
                opening = spread * min(1, (beat % 4) / 3)
                angle = fan(opening, centre, i, n)
            elif figure == 1:    # un faisceau sur deux, en rythme
                if (i + int(beat)) % 2:
                    continue
                angle = fan(spread, centre, i, n)
                width *= 1.6
            elif figure == 2:    # rotation
                angle = fan(spread * .6, centre, i, n) + math.sin(t * 2) * .7
                c = color
            else:                # sauts au hasard
                jump = noise(i + 40, int(beat)) - .5
                angle = math.radians(centre + jump * spread)
            rays.append((angle, width, dim(c, punch)))
        beams(out, g, (x, y), rays)
    return out


def fx_moving_heads(g, t, p, pal, s, dt):
    """Des projecteurs motorisés : un cône qui finit en rond lumineux."""
    n = p["count"]
    out = [BLACK] * g.n
    starts = ORIGIN_POINTS[p["origin"]]
    size = .075 * p["zoom"]
    for i in range(n):
        x, y, _, _ = starts[i % len(starts)]
        tx = .5 + .3 * math.sin(t * (1.1 + i * .31) + i * 2)
        ty = .42 + .36 * math.sin(t * (.8 + i * .19) + i)
        color = pal[i % len(pal)]
        angle = math.atan2(ty - y, tx - x)
        reach = math.hypot(tx - x, ty - y)
        for j, (a, r) in enumerate(polar(g, (x, y))):
            d = abs((a - angle + math.pi) % math.tau - math.pi)
            if r < reach and d < 1.2:
                limit = max(.016, r * size / max(.2, reach))
                off = r * math.sin(d)
                if off < limit:
                    out[j] = add(out[j], dim(color, (1 - off / limit) * .8))
        sprite(out, g, tx, ty, size, lambda u, v: 1 if u * u + v * v < 1
               else 0, color)
    return out


def fx_bass(g, t, p, pal, s, dt):
    """Les basses cognent : une onde part à chaque temps."""
    beat = t * 2.1
    n = int(beat)
    age = beat - n
    thick = .09 * p["zoom"]
    starts = ORIGIN_POINTS[p["origin"]]
    out = [BLACK] * g.n
    for x, y, _, _ in starts:
        for i, (_, r) in enumerate(polar(g, (x, y))):
            for wave in range(3):
                k = 1 - abs(r - (age + wave) * .42) / thick
                if k > 0:
                    out[i] = add(out[i], dim(pal[(n - wave) % len(pal)],
                                             k * (1.4 - wave * .35)))
            if r < .22:
                out[i] = add(out[i], dim(pal[n % len(pal)], 1 - age * 2.5))
    return out


def fx_laser_rain(g, t, p, pal, s, dt):
    """De fins traits rapides qui filent depuis le point de départ."""
    n = p["count"] * 3
    out = [BLACK] * g.n
    starts = ORIGIN_POINTS[p["origin"]]
    length = .16 * p["zoom"]
    for x, y, centre, spread in starts:
        data = polar(g, (x, y))
        shots = []
        for i in range(n):
            phase = t * 1.3 + i / n * 3
            turn = int(phase)
            angle = math.radians(centre + (noise(i, turn) - .5) * spread)
            shots.append((angle, (phase - turn) * 1.3, pal[i % len(pal)]))
        for j, (a, r) in enumerate(data):
            for angle, head, color in shots:
                if head - length < r < head:
                    d = abs((a - angle + math.pi) % math.tau - math.pi)
                    if d < 1.2 and r * math.sin(d) < .028:
                        out[j] = add(out[j], dim(color,
                                                 1 - (head - r) / length * .7))
    return out


# nom : (fonction, icône, famille, curseurs, couleurs, orientation ?, défauts)
# curseurs : count = nombre, taille = grosseur, size = réglage propre.
RB = "rainbow"
FAMILIES = ["Formes", "Noël", "Magie"]
SPECIAL = "Spéciaux"
EFFECTS = {}


def _span(p):
    """Hauteur occupée par un sablier : de 40 % à 100 % du sapin."""
    return max(.3, min(1.0, .2 + .4 * p["zoom"]))


def _streams(g, p, s):
    n = max(1, min(8, int(p["count"])))
    shift = s.setdefault("shift", random.random())
    return [(shift + k / n) % 1 for k in range(n)]


def _angdist(a, b):
    d = abs(a - b) % 1
    return min(d, 1 - d)


FLOWS = ["Filet", "Gouttes"]


def fx_waterfill(g, t, p, pal, s, dt):
    """Du liquide tombe du haut du sapin (filet continu ou gouttes), le niveau
    monte en ondulant jusqu'en haut, puis tout se vide d'un coup comme une
    chasse d'eau en laissant quelques éclaboussures."""
    s["ph"] = (s.get("ph", 0.0) + dt * p["speed"] / 24) % 1
    ph = s["ph"]
    if len(s.get("rnd", ())) != g.n:
        s["rnd"] = [random.random() for _ in range(g.n)]
    rnd = s["rnd"]
    FILL, FULL = .72, .84
    level = ph / FILL if ph < FILL else 1.0
    flush = 0.0
    if ph >= FULL:
        flush = min(1.0, (ph - FULL) / .09)
    running = ph < FILL
    streams = _streams(g, p, s)
    width = .008 + p["size"] / 100 * .06
    drops = p.get("flow") == "Gouttes"
    liquid, glint = pal[0], pal[1 % len(pal)]
    fall = [[((t * .5 + j / 3 + k * .37) % 1) for j in range(3)]
            for k in range(len(streams))]
    splash = max(0.0, 1 - (ph - FULL) / .15) if ph >= FULL else 0.0
    out = [BLACK] * g.n
    along = g.along(p["direction"])
    top = 1.02
    for i in range(g.n):
        u = along[i]
        a = g.angle[i]
        wave = .014 * math.sin(a * math.tau * 3 + t * 3 * p["speed"]) \
            + .008 * math.sin(a * math.tau * 5 - t * 2 * p["speed"])
        lvl = level + wave * (1 if level < 1 else .0)
        if flush > 0:
            lvl = (1 - flush ** 1.4) - .12 * flush * (1 - flush) * 4 * \
                math.sin(math.tau * (a * 2 - flush * 2))
        c = BLACK
        if level > 0 and u < lvl:
            near = lvl - u
            if near < .03 and flush == 0:
                c = mix(liquid, glint, .55)
            else:
                shim = .5 + .5 * math.sin(u * 30 + a * math.tau * 2 + t * 2)
                c = dim(mix(liquid, glint, .12 * shim), .75 + .25 * shim)
        elif running:
            da, kn = min((_angdist(a, q), k) for k, q in enumerate(streams))
            if da < width and u <= top:
                if not drops:
                    c = mix(liquid, glint, .35 + .3 * math.sin(u * 40 + t * 8))
                else:
                    reach = top - level
                    for pos in fall[kn]:
                        d = top - reach * pos * pos
                        if 0 <= d - u < .04 + width * .6:
                            c = mix(liquid, glint, .55)
                            break
            if c == BLACK and drops and da < width * 2.5 \
                    and abs(u - level) < .035 and any(q > .9 for q in fall[kn]):
                c = dim(glint, .6)
        if c == BLACK and splash > 0 and rnd[i] < .1 and u < .8 and u >= lvl:
            c = dim(glint, splash * (.4 + .6 * rnd[i] * 10 % 1))
        if c != BLACK:
            out[i] = c
    return out


def fx_snowpile(g, t, p, pal, s, dt):
    """La neige tombe, s'accumule, tient un moment puis fond."""
    s["ph"] = (s.get("ph", 0.0) + dt * p["speed"] / 16) % 1
    ph = s["ph"]
    top = .06 + p["size"] / 100 * .55
    if ph < .7:
        grow = (ph / .7) ** .8
    elif ph < .85:
        grow = 1.0
    else:
        grow = max(0.0, 1 - (ph - .85) / .15)
    melt = 1.0 if ph < .85 else max(0.0, 1 - (ph - .85) / .15) ** .5
    snow = fx_snow(g, t, p, pal, s, dt)
    out = []
    for i in range(g.n):
        lvl = top * grow * (1 + .25 * math.sin(g.angle[i] * math.tau * 5 + 1)
                            + .12 * math.sin(g.angle[i] * math.tau * 11))
        if g.y[i] < lvl:
            out.append(dim(pal[0], .55 + .45 * melt
                           if g.y[i] > lvl - .03 else .45 + .4 * melt))
        else:
            out.append(snow[i])
    return out


def _tetris_shapes():
    base = [[(0, 0), (1, 0), (2, 0), (3, 0)],      # I
            [(0, 0), (1, 0), (0, 1), (1, 1)],      # O
            [(0, 0), (1, 0), (2, 0), (1, 1)],      # T
            [(1, 0), (2, 0), (0, 1), (1, 1)],      # S
            [(0, 0), (1, 0), (1, 1), (2, 1)],      # Z
            [(0, 0), (1, 0), (2, 0), (0, 1)],      # J
            [(0, 0), (1, 0), (2, 0), (2, 1)]]      # L
    out = []
    for cells in base:
        turns, cur = [], cells
        for _ in range(4):
            cur = [(y, -x) for x, y in cur]
            lo_x, lo_y = min(x for x, _ in cur), min(y for _, y in cur)
            cur = sorted((x - lo_x, y - lo_y) for x, y in cur)
            if cur not in turns:
                turns.append(cur)
        out.append(turns)
    return out


TETRIS = _tetris_shapes()      # 7 pièces, chacune avec ses rotations
# Couleurs classiques : I cyan, O jaune, T violet, S vert, Z rouge, J bleu, L orange
TETRIS_COLORS = "#00e5ff #ffe000 #b000ff #00e040 #ff1010 #2050ff #ff9000"


def fx_tetris(g, t, p, pal, s, dt):
    """Un vrai Tetris autour du sapin : les pièces tournent et glissent en
    tombant du haut, un joueur parfait les range sans trou."""
    cols = 4 + 2 * max(1, min(8, int(p["count"])))
    rows = max(8, min(40, int(round(1 / (.05 * p["zoom"])))))
    if s.get("dim") != (cols, rows):
        s.update(dim=(cols, rows), board=[[None] * cols for _ in range(rows)],
                 piece=None, flash=0.0, full=[], step=0.0, bag=[])
    board = s["board"]
    along = g.along(p["direction"])

    def fits(cells, x, y):
        return all(0 <= y + dy < rows and board[y + dy][(x + dx) % cols] is None
                   for dx, dy in cells)

    def rate(cells, x, y):
        """Note d'une position finale : peu de hauteur, pas de trou, lignes."""
        grid = [row[:] for row in board]
        for dx, dy in cells:
            grid[y + dy][(x + dx) % cols] = 1
        lines = sum(all(c is not None for c in row) for row in grid)
        heights, holes = [], 0
        for cx in range(cols):
            top = 0
            for ry in range(rows - 1, -1, -1):
                if grid[ry][cx] is not None:
                    top = ry + 1
                    break
            heights.append(top)
            holes += sum(grid[ry][cx] is None for ry in range(top))
        bump = sum(abs(heights[i] - heights[(i + 1) % cols]) for i in range(cols))
        return -.5 * sum(heights) + 5 * lines - 12 * holes - .25 * bump

    def spawn():
        if not s["bag"]:
            s["bag"] = list(range(7))
            random.shuffle(s["bag"])
        kind = s["bag"].pop()
        turns = TETRIS[kind]
        top = rows - 4
        best = None
        for r, cells in enumerate(turns):
            for x in range(cols):
                y = top
                if not fits(cells, x, y):
                    continue
                while fits(cells, x, y - 1):
                    y -= 1
                sc = rate(cells, x, y) + random.random() * .01
                if best is None or sc > best[0]:
                    best = (sc, r, x, y)
        if best is None:
            return None
        return {"kind": kind, "turns": turns, "rot": 0, "x": cols // 2 - 1,
                "y": top, "tr": best[1], "tx": best[2], "ty": best[3]}

    s["step"] += dt * p["speed"]
    s["flash"] = max(0.0, s["flash"] - dt)
    if s["full"] and s["flash"] <= 0:
        for y in sorted(s["full"], reverse=True):
            del board[y]
            board.append([None] * cols)
        s["full"] = []
    while s["step"] > .14 and not s["full"]:
        s["step"] -= .14
        pc = s["piece"]
        if pc is None:
            pc = s["piece"] = spawn()
            if pc is None:                         # plein : on recommence
                s["dim"] = None
                break
        cells = pc["turns"][pc["rot"]]
        need_rot = (pc["tr"] - pc["rot"]) % len(pc["turns"])
        shift = (pc["tx"] - pc["x"]) % cols
        if shift > cols // 2:
            shift -= cols
        remaining = max(1 if need_rot else 0, abs(shift))
        if need_rot:
            nxt = pc["turns"][(pc["rot"] + 1) % len(pc["turns"])]
            if fits(nxt, pc["x"], pc["y"]):
                pc["rot"] = (pc["rot"] + 1) % len(pc["turns"])
        cells = pc["turns"][pc["rot"]]
        if shift:
            nx = (pc["x"] + (1 if shift > 0 else -1)) % cols
            if fits(cells, nx, pc["y"]):
                pc["x"] = nx
        need_rot = (pc["tr"] - pc["rot"]) % len(pc["turns"])
        shift = (pc["tx"] - pc["x"]) % cols
        if shift > cols // 2:
            shift -= cols
        remaining = max(1 if need_rot else 0, abs(shift))
        if pc["y"] - pc["ty"] > remaining and fits(cells, pc["x"], pc["y"] - 1):
            pc["y"] -= 1
        elif remaining == 0:
            if fits(cells, pc["x"], pc["y"] - 1):
                pc["y"] -= 1
            else:
                for dx, dy in cells:
                    board[pc["y"] + dy][(pc["x"] + dx) % cols] = pc["kind"]
                s["piece"] = None
                s["full"] = [y for y in range(rows)
                             if all(c is not None for c in board[y])]
                if s["full"]:
                    s["flash"] = .5
    if s["dim"] is None:
        return [BLACK] * g.n
    cell = {}
    for y, row in enumerate(board):
        for x, c in enumerate(row):
            if c is not None:
                cell[(x, y)] = c
    pc = s["piece"]
    if pc:
        for dx, dy in pc["turns"][pc["rot"]]:
            cell[((pc["x"] + dx) % cols, pc["y"] + dy)] = pc["kind"]
    out = []
    blink = int(s["flash"] * 12) % 2 == 0
    for i in range(g.n):
        gx = g.angle[i] * cols
        gy = max(0.0, min(.999, along[i])) * rows
        x, y = int(gx) % cols, int(gy)
        c = cell.get((x, y))
        if c is None:
            out.append(BLACK)
            continue
        col = pal[c % len(pal)]
        if y in s["full"]:
            col = WHITE if blink else dim(col, .3)
        out.append(col)
    return out


def fx_ripples(g, t, p, pal, s, dt):
    """Des gouttes tombent sur le sapin et y dessinent des ondulations."""
    drops = s.setdefault("d", [])
    rate = p["count"] * .35 * p["speed"]
    if random.random() < rate * dt and len(drops) < 3 + 2 * p["count"]:
        i = random.randrange(g.n)
        drops.append({"x": g.x[i], "y": g.y[i], "z": g.z[i], "fall": 1.15,
                      "age": -1.0, "c": random.random()})
    reach = .15 + .12 * p["zoom"]
    ring_w = .02 + p["size"] / 100 * .08
    out = [BLACK] * g.n
    keep = []
    for d in drops:
        if d["age"] < 0:
            d["fall"] -= dt * 1.3 * p["speed"]
            if d["fall"] <= d["y"]:
                d["age"] = 0.0
        else:
            d["age"] += dt * p["speed"] * .55
        if d["age"] < 1:
            keep.append(d)
    drops[:] = keep
    for d in drops:
        col = cyc(pal, d["c"])
        if d["age"] < 0:
            for i in range(g.n):
                if abs(g.y[i] - d["fall"]) < .03 and math.hypot(
                        g.x[i] - d["x"], g.z[i] - d["z"]) < .04:
                    out[i] = add(out[i], WHITE)
            continue
        r = d["age"] * reach * 2
        fade = (1 - d["age"]) ** 1.3
        for i in range(g.n):
            dist = math.sqrt((g.x[i] - d["x"]) ** 2 + (g.y[i] - d["y"]) ** 2
                             + (g.z[i] - d["z"]) ** 2)
            k = 1 - abs(dist - r) / ring_w
            if k > 0:
                out[i] = add(out[i], dim(col, k * fade))
    return out


def effect(name, fn, icon, family, sliders, colors, direction=False, **extra):
    EFFECTS[name] = (fn, icon, family, sliders, colors.split(), direction,
                     extra)


effect("Bandes de couleurs", fx_bands, "🎀", "Formes",
       {"count": "Nombre de bandes", "size": "Fondu entre les bandes"},
       "#ff0000 #ffffff #00ff00", True, size=0)
effect("Spirale", fx_spiral, "🌀", "Formes",
       {"count": "Nombre de bras",
        "size": "Largeur des bandes (100 = collées)",
        "taille": "Écart entre les tours"}, "#ff0000 #ffffff", size=50)
effect("Phare tournant", fx_radar, "🚨", "Formes",
       {"count": "Nombre de faisceaux",
        "size": "Largeur des faisceaux (100 = collés)"},
       "#00ffff #ff00ff", size=50)
effect("Anneaux du centre", fx_rings, "🎯", "Formes",
       {"count": "Nombre d'anneaux",
        "size": "Largeur des anneaux (100 = collés)"},
       "#0060ff #00ffc0", size=60)
effect("Vague qui remplit", fx_fill, "🌊", "Formes",
       {"taille": "Douceur du bord"}, "#ff0000 #0040ff #00ff40 #ffb000", True)
effect("Grosse vague", fx_bigwave, "💫", "Formes",
       {"taille": "Largeur de la vague"}, "#00c8ff #ff00c8 #ffb000", True)
effect("Couleur fixe", fx_solid, "🎨", "Formes",
       {"size": "Fondu entre les couleurs",
        "taille": "Respiration (0 = parfaitement fixe)"},
       "#ff0000 #ffffff #00ff00", True, size=0, taille=20)
effect("Dégradé qui défile", fx_gradient, "🎨", "Formes",
       {"taille": "Largeur des couleurs"}, "#ff0000 #ffb000 #ff00a0", True)
effect("Rideau de scène", fx_curtain, "🎭", "Formes",
       {"taille": "Douceur du bord"}, "#c00000 #ffc000 #0040ff")
effect("Guirlandes empilées", fx_stack, "📚", "Formes",
       {"count": "Nombre d'étages"}, "#ff0000 #00ff00 #ffb000 #0060ff")
effect("Plasma", fx_plasma, "🔮", "Formes",
       {"taille": "Taille des taches"}, "#ff0080 #4000ff #00ffc0")

effect("Scintillements", fx_twinkle, "✨", "Noël",
       {"size": "Quantité d'étoiles", "taille": "Taille des points"},
       "#ffffff #ffc040 #80c0ff")
effect("Cascade scintillante", fx_cascade, "🎇", "Noël",
       {"size": "Quantité d'éclats", "taille": "Longueur de la cascade"},
       "#ffd060 #ffffff", True)
effect("Congère de neige", fx_drift, "⛄", "Noël",
       {"count": "Nombre de flocons", "taille": "Taille des flocons"},
       "#ffffff", bg=8, bg_color="#0030ff")
effect("Feux d'artifice", fx_ripples, "🎆", "Magie",
       {"count": "Nombre d'explosions", "size": "Largeur de l'ondulation",
        "taille": "Taille de l'explosion"}, "#00c8ff #ffffff #7040ff", size=40)
effect("Illumination du sapin", fx_startree, "🌟", "Noël",
       {"taille": "Taille des étoiles"}, "#00ff40 #00a020 #ffd000")
effect("Feu", fx_fire, "🔥", "Noël",
       {"size": "Hauteur des flammes", "taille": "Largeur des flammes"},
       "#ff1800 #ffc000")
effect("Compte à rebours", fx_countdown, "⏱️", SPECIAL,
       {"taille": "Taille des chiffres"}, "rainbow #ffffff")

effect("Poussière de fée", fx_fairy, "🧚", "Magie",
       {"count": "Nombre de fées", "taille": "Longueur de la traînée"},
       "#ffd040 #ff40c0 #40e0ff")
effect("Tornade enchantée", fx_tornado, "🌪️", "Magie",
       {"count": "Nombre de bras", "taille": "Écart entre les tours"},
       "#8000ff #00c0ff #ff00a0")
effect("Double hélice", fx_helix, "🧬", "Magie",
       {"count": "Nombre de tours", "taille": "Épaisseur des brins"},
       "#00ffc0 #ff00ff")
effect("Comètes magiques", fx_comets, "🌠", "Magie",
       {"count": "Nombre de comètes", "taille": "Longueur de la traîne",
        "size": "Largeur des comètes"},
       "#00c0ff #ff00a0 #ffc000")
effect("Papillon", fx_butterfly, "🦋", "Magie",
       {"taille": "Taille des ailes"}, "#ff0080 #8000ff #00c0ff #ffc000")
effect("Lampe à lave", fx_lava, "🌋", "Magie",
       {"count": "Nombre de bulles", "taille": "Taille des bulles"},
       "#ff2000 #ff9000 #6000a0")
effect("Aurore boréale", fx_aurora, "🌌", SPECIAL,
       {"taille": "Hauteur du rideau"}, "#00ff60 #00c0ff #8000ff")
effect("Galaxie", fx_galaxy, "🪐", "Magie",
       {"count": "Nombre de bras", "taille": "Taille de la galaxie"},
       "#8000ff #0060ff #ff0080")
effect("Éclairs", fx_lightning, "⚡", "Magie",
       {"taille": "Épaisseur de l'éclair"}, "#4060ff #a040ff")
effect("Bulle voyageuse", fx_bubble, "🫧", "Magie",
       {"taille": "Taille de la bulle"}, "#ff0000 #00ff00 #0040ff")
effect("Bulles qui éclatent", fx_pop, "🎈", "Magie",
       {"count": "Nombre de bulles", "taille": "Taille des bulles"},
       "#00a0ff #ff00a0 #40ff00")
effect("Chauves-souris", fx_bats, "🦇", "Magie",
       {"count": "Nombre de chauves-souris", "taille": "Envergure"},
       "#a000ff #ff5000")
effect("Gâteau d'anniversaire", fx_cake, "🎂", SPECIAL,
       {"count": "Nombre de bougies", "taille": "Taille du gâteau"},
       "#ff4080 #ffb0c0 #00c0ff")
effect("Fusées de fête", fx_rockets, "🚀", "Boîte de nuit",
       {"count": "Nombre de fusées", "taille": "Taille des gerbes"},
       "#ffc000 #ff0060 #00c0ff #40ff40")
effect("Égaliseur", fx_equalizer, "🎚️", SPECIAL,
       {"count": "Nombre de colonnes", "taille": "Hauteur des colonnes"},
       "#00ff00 #ffff00 #ff0000")
effect("Ola du stade", fx_ola, "🏟️", "Boîte de nuit",
       {"count": "Nombre d'étages", "taille": "Largeur de la ola"},
       "#0040ff #ffffff #ff0000")
effect("Océan", fx_ocean, "🐚", "Magie",
       {"taille": "Taille des vagues"}, "#0020a0 #0080ff #00c0a0")
effect("Cadeaux", fx_gifts, "🎁", SPECIAL,
       {"count": "Nombre de cadeaux", "taille": "Taille des cadeaux"},
       "#ff0000 #ffd000 #00a040 #0060ff")


CRAZY = "Déjantés 3D"
FAMILIES.append(CRAZY)
effect("Lames tournantes", fx_blades, "⚔️", CRAZY,
       {"count": "Nombre de lames", "taille": "Épaisseur des lames"},
       "#ff0040 #00c0ff #ffd000", count=2)
effect("Culbuto", fx_slices, "🤸", CRAZY,
       {"count": "Nombre de quartiers", "taille": "Torsion"},
       "#ff0000 #ffff00 #0060ff #00ff40")
effect("Balles rebondissantes", fx_balls, "🏓", CRAZY,
       {"count": "Nombre de balles", "taille": "Taille des balles"},
       "#ff0000 #00ff00 #0060ff #ffd000 #ff00c0")
effect("Tremblement de terre", fx_quake, "🫨", CRAZY,
       {"count": "Nombre de bandes", "taille": "Force des secousses"},
       "#ff2000 #ffb000 #4000a0")
effect("Machine à laver", fx_washer, "🧺", CRAZY,
       {"count": "Nombre de couleurs en rond", "taille": "Calme la torsion"},
       "#00c0ff #ffffff #ff00a0")
effect("Big bang", fx_bigbang, "🌟", CRAZY,
       {"taille": "Épaisseur des ondes"}, "#ff4000 #8000ff #00c0ff")
effect("Ascenseurs fous", fx_elevator, "🛗", CRAZY,
       {"count": "Nombre de disques", "taille": "Épaisseur des disques"},
       "#ff0000 #00ff80 #0080ff #ffb000", count=3)


# -- musique : AUDIO est alimenté par le micro du téléphone (page web)
AUDIO = {"on": False, "stamp": 0.0, "bands": [0.0] * 8, "bass": 0.0,
         "mid": 0.0, "high": 0.0, "kick": 0.0, "gain": 50, "loud": 0.0,
         "beats": []}
REACTS = ["Aucune", "Luminosité au rythme", "Vitesse selon le volume",
          "Luminosité et vitesse"]


def hearing():
    return AUDIO["on"] and time.time() - AUDIO["stamp"] < 1.5


def tempo():
    """Tempo estimé (battements par minute) d'après les derniers temps forts."""
    now = time.time()
    beats = [b for b in AUDIO["beats"] if now - b < 8]
    gaps = sorted(b - a for a, b in zip(beats, beats[1:]) if .25 < b - a < 1.5)
    if len(gaps) < 3:
        return 0.0
    bpm = 60 / gaps[len(gaps) // 2]
    while bpm < 70:
        bpm *= 2
    while bpm > 180:
        bpm /= 2
    return bpm


def listen(t):
    """Niveaux du son de 0 à 1. Sans micro, un rythme imaginaire sert d'aperçu."""
    if hearing():
        k = AUDIO["gain"] / 50

        def cut(v):
            return min(1.0, v * k)
        return {"bands": [cut(b) for b in AUDIO["bands"]],
                "bass": cut(AUDIO["bass"]), "mid": cut(AUDIO["mid"]),
                "high": cut(AUDIO["high"]), "kick": cut(AUDIO["kick"]),
                "loud": cut(AUDIO["loud"]), "bpm": tempo()}
    kick = max(0.0, 1 - ((t * 2.1) % 1) * 3.5)
    bands = [min(1.0, .25 + .6 * abs(math.sin(t * (1.3 + i * .55) + i * 1.7))
                 * (.6 + .4 * kick if i < 3 else 1)) for i in range(8)]
    return {"bands": bands, "bass": .35 + .65 * kick,
            "mid": sum(bands[2:5]) / 3, "high": sum(bands[5:]) / 3,
            "kick": kick, "loud": .5, "bpm": 128.0}


def height_of(zoom):
    return .4 + .3 * math.log2(2 * zoom)


def fx_spectrum(g, t, p, pal, s, dt):
    levels = listen(t)["bands"]
    n = p["count"] + 2
    h = height_of(p["zoom"])
    out = []
    for a, y in zip(g.angle, g.y):
        v = a * n
        i = int(v) % n
        on = y < levels[min(7, i * 8 // n)] * h and .08 < v % 1 < .92
        out.append(cyc(pal, min(.99, y / max(.2, h)) * (len(pal) - 1)
                       / len(pal)) if on else BLACK)
    return out


def fx_pulses(g, t, p, pal, s, dt):
    """Un anneau part du centre à chaque temps fort."""
    kick = listen(t)["kick"]
    rings = s.setdefault("r", [])
    if kick > s.get("k", 0) + .25 or "n" not in s:
        s["n"] = s.get("n", 0) + 1
        rings.extend([-i * .14, s["n"]] for i in range(p["count"]))
    s["k"] = kick
    del rings[:-p["count"] * 3]
    for r in rings:
        r[0] += dt * .9 * p["speed"]
    rings[:] = [r for r in rings if r[0] < 1.3]
    thick = .09 * p["zoom"]
    out = []
    for d in g.center:
        c = BLACK
        for age, n in rings:
            k = 1 - abs(d - age) / thick
            if k > 0:
                c = add(c, dim(pal[n % len(pal)], k * 1.6 * (1 - age / 1.3)))
        out.append(c)
    return out


def fx_beatflash(g, t, p, pal, s, dt):
    m = listen(t)
    if m["kick"] > s.get("k", 0) + .25:
        s["i"] = s.get("i", 0) + 1
    s["k"] = m["kick"]
    color = pal[s.get("i", 0) % len(pal)]
    top = (.2 + .8 * max(m["kick"], m["bass"] * .7)) * height_of(p["zoom"])
    return [dim(color, 1 - y / max(.1, top)) for y in g.y]


def fx_vu(g, t, p, pal, s, dt):
    m = listen(t)
    level = m["bass"] * .5 + m["mid"] * .35 + m["high"] * .15
    s["lvl"] = max(level, s.get("lvl", 0) - dt * 1.2)
    s["peak"] = max(s["lvl"], s.get("peak", 0) - dt * .35)
    h = height_of(p["zoom"])
    top, peak = s["lvl"] * h, s["peak"] * h
    out = []
    for y in g.y:
        if y < top:
            out.append(cyc(pal, min(.99, y / max(.2, h)) * (len(pal) - 1)
                           / len(pal)))
        else:
            out.append(WHITE if abs(y - peak) < .035 else BLACK)
    return out


# -- boîte de nuit : boule à facettes, stroboscope, tunnel
def ybins(g):
    if "ybins" not in g._cache:
        bins = [[] for _ in range(21)]
        for i, y in enumerate(g.y):
            bins[max(0, min(20, int(y * 20)))].append(i)
        g._cache["ybins"] = bins
    return g._cache["ybins"]


def fx_facets(g, t, p, pal, s, dt):
    """De petites boules (au moins une LED) qui tournent autour du sapin."""
    n = p["count"] * 8
    if s.get("gn") != g.n or len(s.get("sites", ())) != n:
        s["gn"], s["sites"] = g.n, []
        for _ in range(n):
            i = random.randrange(g.n)
            s["sites"].append((g.angle[i] * math.tau, g.y[i],
                               math.hypot(g.x[i] - .5, g.z[i] - .5),
                               random.random() * 6.28))
    bins = ybins(g)
    rad = .02 * p["zoom"]
    shimmer = p["size"] / 100
    out = [BLACK] * g.n
    for k, (a0, y0, r0, ph) in enumerate(s["sites"]):
        a = a0 + t * .9
        pos = (.5 + r0 * math.cos(a), y0, .5 + r0 * math.sin(a))
        light = 1 - shimmer * (.5 + .5 * math.sin(t * 6 + ph))
        color = pal[k % len(pal)]
        best, near = None, 9.0
        for b in range(max(0, int((y0 - rad - .06) * 20)),
                       min(20, int((y0 + rad + .06) * 20)) + 1):
            for i in bins[b]:
                d = math.dist((g.x[i], g.y[i], g.z[i]), pos)
                if d < rad:
                    out[i] = add(out[i], dim(color, (1 - .6 * d / rad) * light))
                if d < near:
                    near, best = d, i
        if best is not None and rad <= near < .12:
            out[best] = add(out[best], dim(color, light))
    return out


def fx_strobe(g, t, p, pal, s, dt):
    rate = p["count"] * .6
    n = int(t * rate)
    if t * rate - n >= .05 + .4 * p["size"] / 100:
        return [BLACK] * g.n
    ids, count = cells(g, .2 * p["zoom"])
    rnd = random.Random(n)
    keep = min(1.0, .35 * p["zoom"])
    on = [rnd.random() < keep for _ in range(count)]
    color = pal[n % len(pal)]
    return [color if on[c] else BLACK for c in ids]


def fx_tunnel(g, t, p, pal, s, dt):
    fill = max(.05, p["size"] / 100)
    out = []
    for d in g.center:
        v = math.sqrt(d) * p["count"] - t * 1.2
        i = math.floor(v)
        out.append(dim(pal[i % len(pal)], .3 + .7 * d) if v - i <= fill
                   else BLACK)
    return out


def fx_snakes(g, t, p, pal, s, dt):
    """Petits serpents d'une LED d'épaisseur qui rampent le long du fil."""
    n = g.n
    length = max(2, int(10 * p["zoom"]))
    out = [BLACK] * n
    for k in range(p["count"]):
        way = 1 if k % 2 == 0 else -1
        head = (t * 22 * way + k * n / p["count"] + k * 7) % n
        color = pal[k % len(pal)]
        for j in range(length):
            i = int(head - way * j) % n
            out[i] = add(out[i], dim(color, (1 - j / length) ** 1.5))
    return out


def fx_matrix(g, t, p, pal, s, dt):
    """Gouttes de lumière qui tombent en colonnes, avec une traînée."""
    cols = p["count"] * 4
    trail = .1 + .5 * p["size"] / 100
    if s.get("cols") != cols:
        s["cols"] = cols
        s["rnd"] = [(.12 + .25 * r.random(), r.random() * 1.6)
                    for r in (random.Random(c * 977) for c in range(cols))]
    out = []
    for a, y in zip(g.angle, g.y):
        c = int(a * cols) % cols
        speed, off = s["rnd"][c]
        head = 1.15 - ((t * speed + off) % 1.6)
        d = y - head
        if 0 <= d < trail:
            k = 1 - d / trail
            out.append(WHITE if d < .02 else dim(pal[c % len(pal)], k * k))
        else:
            out.append(BLACK)
    return out


def fx_pingpong(g, t, p, pal, s, dt):
    """Des anneaux de lumière qui rebondissent entre le bas et le haut."""
    thick = .02 + .12 * p["size"] / 100
    rings = []
    for i in range(p["count"]):
        v = (t * .18 + i / p["count"]) % 2
        rings.append((v if v < 1 else 2 - v, pal[i % len(pal)]))
    out = []
    for y in g.y:
        c = BLACK
        for pos, color in rings:
            k = 1 - abs(y - pos * 1.05) / thick
            if k > 0:
                c = add(c, dim(color, k))
        out.append(c)
    return out


def fx_lanes(g, t, p, pal, s, dt):
    """Des bandes qui avancent dans un sens, leurs voisines dans l'autre."""
    lanes = p["count"]
    fill = max(.05, p["size"] / 100)
    freq = 4 / p["zoom"]
    across = g.y if p["direction"] in (
        "Autour du sapin", "Gauche vers droite", "Droite vers gauche",
        "Arrière vers avant", "Avant vers arrière") else g.angle
    out = []
    for u, w in zip(g.along(p["direction"]), across):
        lane = int(w * lanes) % lanes
        v = u * freq - (1 if lane % 2 == 0 else -1) * t * 1.2
        i = math.floor(v)
        out.append(pal[(i + lane) % len(pal)] if v - i <= fill else BLACK)
    return out


def fx_cross_spirals(g, t, p, pal, s, dt):
    """Des spirales qui tournent dans un sens et d'autres en sens contraire."""
    fill = max(.05, p["size"] / 100)
    turns = 1.5 / p["zoom"]
    out = []
    for a, y in zip(g.angle, g.y):
        v = (a + y * turns) * p["count"] - t
        w = (a - y * turns) * p["count"] + t
        i, j = math.floor(v), math.floor(w)
        if v - i <= fill:
            out.append(pal[i % len(pal)])
        elif w - j <= fill:
            out.append(pal[(j + 1) % len(pal)])
        else:
            out.append(BLACK)
    return out


CLUB = "Boîte de nuit"
FAMILIES.append(CLUB)
WIDTHS = "Largeurs qui changent au hasard"
effect("Laser éventail", fx_laser_fan, "🔦", CLUB,
       {"count": "Nombre de faisceaux", "taille": "Largeur des faisceaux",
        "size": WIDTHS}, "#ff0020 #00ff40 #0050ff #c000ff", count=6)
effect("Laser show", fx_laser_show, "🎇", CLUB,
       {"count": "Nombre de faisceaux", "taille": "Largeur des faisceaux",
        "size": WIDTHS}, "#ff00c0 #00ffff #40ff00 #ffd000 #4000ff", count=6)
effect("Pluie de lasers", fx_laser_rain, "🌧️", CLUB,
       {"count": "Quantité de traits", "taille": "Longueur des traits"},
       "#00ff40 #ff0040 #00c0ff")
effect("Projecteurs", fx_moving_heads, "💡", CLUB,
       {"count": "Nombre de projecteurs", "taille": "Taille des ronds"},
       "#ff0060 #00c0ff #ffd000 #8000ff", count=3)
ORIGIN_EFFECTS = [n for n, v in EFFECTS.items()
                  if v[2] == CLUB and n not in ("Fusées de fête", "Ola du stade")]
FLOW_EFFECTS = []
MUSIC = "Musique"
FAMILIES.append(MUSIC)
FAMILIES.append(SPECIAL)
effect("Bandes en sens inverse", fx_lanes, "↕️", "Formes",
       {"count": "Nombre de couloirs",
        "size": "Largeur des bandes (100 = collées)",
        "taille": "Écart entre les bandes"},
       "#ff0000 #ffffff #00c0ff", True, count=6, size=50)
effect("Spirales contraires", fx_cross_spirals, "🔀", "Formes",
       {"count": "Nombre de bras", "size": "Largeur des bras",
        "taille": "Écart entre les tours"},
       "#ff0080 #00c0ff #ffffff", count=3, size=30)
effect("Petits serpents", fx_snakes, "🐍", "Formes",
       {"count": "Nombre de serpents", "taille": "Longueur des serpents"},
       "#00ff40 #ff00c0 #ffd000 #00c0ff", count=4)
effect("Pluie numérique", fx_matrix, "🟩", "Magie",
       {"count": "Nombre de colonnes", "size": "Longueur des traînées"},
       "#00ff40 #00c0ff", size=40)
effect("Ping-pong de lumière", fx_pingpong, "🏓", "Formes",
       {"count": "Nombre d'anneaux", "size": "Épaisseur des anneaux"},
       "#ff0080 #00c0ff #ffd000", count=3, size=30)
effect("Boule à facettes", fx_facets, "🪩", CLUB,
       {"count": "Densité des boules", "taille": "Taille des boules",
        "size": "Scintillement des boules"},
       "#ffffff #00c0ff #ff00c0 #ffd000", count=5)
effect("Stroboscope", fx_strobe, "📸", CLUB,
       {"count": "Rythme des éclairs", "size": "Durée de chaque éclair",
        "taille": "Taille des zones qui flashent"},
       "#ffffff #00c0ff", size=25, taille=100)
effect("Spectre musical", fx_spectrum, "📊", MUSIC,
       {"count": "Nombre de colonnes", "taille": "Hauteur des colonnes"},
       "#00ff00 #ffff00 #ff0000")
effect("Pulsations", fx_pulses, "💓", MUSIC,
       {"count": "Anneaux à chaque temps fort",
        "taille": "Épaisseur des anneaux"},
       "#ff0080 #00c0ff #ffd000 #8000ff", count=3)
effect("Flash au rythme", fx_beatflash, "📣", MUSIC,
       {"taille": "Hauteur de la lumière"},
       "#ff0040 #00c0ff #ffd000 #40ff00")
effect("Niveau de volume", fx_vu, "🎙️", MUSIC,
       {"taille": "Hauteur maximale"}, "#00ff00 #ffff00 #ff0000")




# Effets dont on peut choisir le sens : nom -> (sens d'origine, choix possibles)
_DOWN = ["Neige", "Congère de neige", "Neige qui s'accumule",
         "Pluie de météores", "Pluie numérique", "Feuilles d'automne",
         "Guirlandes empilées"]
_UP = ["Feu", "Cœurs qui montent", "Ballons", "Océan", "Ola du stade",
       "Aurore boréale", "Sucre d'orge", "Plasma", "Ping-pong de lumière",
       "Ascenseurs fous"]
_DOWN = [n for n in _DOWN if n in EFFECTS]
_UP = [n for n in _UP if n in EFFECTS]
ORIENT = {n: ("Haut vers bas", STD6) for n in _DOWN}
ORIENT.update({n: ("Bas vers haut", STD6) for n in _UP})
ORIENT["Rideau de scène"] = (CURTAIN_WAYS[0], CURTAIN_WAYS)
for _n in ORIENT:
    assert _n in EFFECTS, _n


MODES = ["Ajouter la lumière", "Poser par-dessus"]


SPARK_STYLES = ["Au hasard", "Balayage", "Vague", "Pulsations"]
SPARK_CMODES = ["Mélangées", "L'une après l'autre"]


def default_params(name):
    p = {"effect": name, "speed": 1.0, "count": 4, "size": 40, "taille": 33,
         "direction": "Bas vers haut", "colors": list(EFFECTS[name][4]),
         "rainbow": False, "sparkle": 0, "sparkle_color": "#ffffff",
         "sparkle_colors": [], "spark_style": SPARK_STYLES[0],
         "spark_cmode": SPARK_CMODES[0], "spark_dir": DIRECTIONS[0],
         "spark_fade": 0, "mode": MODES[0], "bg": 0, "lum": 100,
         "bg_color": "#0030ff", "origin": ORIGINS[0], "flow": FLOWS[0],
         "ov": 1}
    p.update(EFFECTS[name][6])
    if name in ORIENT:
        p["direction"] = ORIENT[name][0]
    return p


def copy_params(p):
    return dict(p, colors=list(p["colors"]),
                sparkle_colors=list(p.get("sparkle_colors", [])))


def rainbow(shift):
    return colorsys.hsv_to_rgb(shift % 1, 1, 1)


class Player:
    """Un effet en cours, avec son temps et sa mémoire."""

    def __init__(self, params):
        self.p = params
        self.name = None
        self.t = self.clock = 0.0
        self.state = {}
        self.sparks = {}

    def frame(self, g, dt, background=True):
        p = self.p
        if p["effect"] != self.name:
            self.name, self.state, self.t = p["effect"], {}, 0.0
            self.sparks = {}
        self.t += dt * p["speed"]
        self.clock += dt
        if p["rainbow"]:
            pal = [rainbow(self.clock * .08 + i / 6) for i in range(6)]
        else:
            pal = [rainbow(self.clock * .12 + i * .17) if c == RB
                   else hex_rgb(c)
                   for i, c in enumerate(p["colors"])] or [WHITE]
        inner = dict(p, zoom=.5 * 8 ** (p["taille"] / 100))
        if self.name in ORIENT:
            way = p.get("direction", ORIENT[self.name][0])
            if self.state.get("_way") != way:
                self.state = {"_way": way}
            if self.name != "Rideau de scène":
                g = g.oriented(way, ORIENT[self.name][0])
        out = list(EFFECTS[self.name][0](g, self.t, inner, pal, self.state, dt))
        lum = p.get("lum", 100)
        if lum < 100:
            k = lum / 100
            out = [dim(c, k) if c != BLACK else c for c in out]
        if background and p["bg"]:
            back = (rainbow(self.clock * .08) if p["bg_color"] == RB
                    else hex_rgb(p["bg_color"]))
            back = dim(back, p["bg"] / 100)
            out = [add(c, dim(back, 1 - max(c))) for c in out]
        if p["sparkle"]:
            self.sparkle(g, dt, out, p)
        return out

    def sparkle(self, g, dt, out, p):
        """Scintillements : au hasard, par balayage, par vague ou en pulsations,
        avec une ou plusieurs couleurs et un fondu réglable."""
        cols = p.get("sparkle_colors") or [p["sparkle_color"]]
        fade = p.get("spark_fade", 0)
        life = 0.0 if fade <= 0 else .08 + fade / 100 * 1.5
        style = p.get("spark_style", SPARK_STYLES[0])
        clk = self.clock
        along = (g.along(p.get("spark_dir", DIRECTIONS[0]))
                 if style in ("Balayage", "Vague") else None)
        rate = g.n * p["sparkle"] / 1000 / max(1.0, life / max(dt, .02))
        if style == "Pulsations":
            rate *= 2.67 * (.5 - .5 * math.cos(clk * math.tau / 3.0)) ** 2
        if p.get("spark_cmode") == SPARK_CMODES[1]:
            fixed = cols[int(clk / 1.5) % len(cols)]
        else:
            fixed = None
        for _ in range(int(rate + random.random())):
            for _try in range(8):
                i = random.randrange(g.n)
                if style == "Balayage":
                    d = abs(along[i] - (clk * .35) % 1)
                    if min(d, 1 - d) > .1:
                        continue
                elif style == "Vague":
                    w = .5 + .5 * math.sin(math.tau * (along[i] * 2 - clk * .4))
                    if random.random() > w * w:
                        continue
                c = fixed or random.choice(cols)
                col = rainbow(random.random()) if c == RB else hex_rgb(c)
                if life:
                    self.sparks[i] = [col, 0.0, life]
                else:
                    out[i] = col
                break
        if life:
            attack = max(.01, life * fade / 100 * .5)
            for i in list(self.sparks):
                col, age, span = self.sparks[i]
                age += dt
                if age >= span:
                    del self.sparks[i]
                    continue
                self.sparks[i][1] = age
                env = age / attack if age < attack else (
                    1 - (age - attack) / max(.01, span - attack))
                out[i] = mix(out[i], col, max(0.0, min(1.0, env)))


class Stack:
    """Plusieurs effets superposés."""

    def __init__(self, layers):
        self.layers = layers
        self.players = []

    def frame(self, g, dt):
        del self.players[len(self.layers):]
        out = None
        for i, p in enumerate(self.layers):
            if i == len(self.players):
                self.players.append(Player(p))
            self.players[i].p = p
            top = self.players[i].frame(g, dt, background=i == 0)
            if out is None:
                out = top
            elif p["mode"] == MODES[0]:
                out = [add(a, b) for a, b in zip(out, top)]
            else:
                for j, c in enumerate(top):
                    alpha = max(c)
                    if alpha > .02:
                        full = (c[0] / alpha, c[1] / alpha, c[2] / alpha)
                        out[j] = mix(out[j], full, alpha)
        return out


TRANSITIONS = ["Fondu", "Balayage vers le haut", "Balayage vers le bas",
               "Balayage gauche-droite", "Balayage arrière-avant",
               "Spirale magique", "Depuis le centre", "Étincelles magiques",
               "Passage par le noir", "Éclair blanc", "Pixels aléatoires",
               "Vague douce", "Vers le centre", "Persiennes",
               "Rideau qui s'ouvre", "Cascade de colonnes", "Flash coloré",
               "Bandes alternées", "Anneau lumineux", "Aucune"]
WIPES = {"Balayage vers le haut": "Bas vers haut",
         "Balayage vers le bas": "Haut vers bas",
         "Balayage gauche-droite": "Gauche vers droite",
         "Balayage arrière-avant": "Arrière vers avant",
         "Spirale magique": "Spirale",
         "Depuis le centre": "Du centre vers l'extérieur"}


def transition(kind, old, new, k, g):
    if kind == "Fondu":
        return [mix(a, b, k) for a, b in zip(old, new)]
    if kind in WIPES:
        front = k * 1.2
        return [mix(a, b, max(0, min(1, (front - v) / .2)))
                for a, b, v in zip(old, new, g.along(WIPES[kind]))]
    if kind == "Passage par le noir":
        src = old if k < .5 else new
        return [dim(c, abs(1 - 2 * k)) for c in src]
    if kind == "Éclair blanc":
        src = old if k < .5 else new
        return [mix(c, WHITE, 1 - abs(1 - 2 * k)) for c in src]
    if kind in ("Pixels aléatoires", "Étincelles magiques"):
        out = []
        for i, (a, b) in enumerate(zip(old, new)):
            when = ((i * 7919) % 997) / 997 * .9
            c = b if when < k else a
            if kind == "Étincelles magiques" and abs(when - k) < .07:
                c = WHITE
            out.append(c)
        return out
    def ramp(v):
        return max(0.0, min(1.0, v))
    tau = math.tau
    if kind == "Vague douce":
        front = -.2 + k * 1.75
        return [mix(a, b, ramp((front - y - .12 * math.sin(an * tau * 3 + k * 6)) / .25))
                for a, b, y, an in zip(old, new, g.y, g.angle)]
    if kind == "Vers le centre":
        return [mix(a, b, ramp((k * 1.2 - (1 - c)) / .2))
                for a, b, c in zip(old, new, g.center)]
    if kind == "Persiennes":
        out = []
        for a, b, y in zip(old, new, g.y):
            slat = min(11, int(y * 12))
            out.append(mix(a, b, ramp((k - slat / 12 * .5) / .5)))
        return out
    if kind == "Rideau qui s'ouvre":
        return [mix(a, b, ramp((k * 1.2 - abs(x - .5) * 2) / .2))
                for a, b, x in zip(old, new, g.x)]
    if kind == "Cascade de colonnes":
        out = []
        for a, b, y, an in zip(old, new, g.y, g.angle):
            col = int(an * 16) % 16
            delay = ((col * 7919) % 97) / 97 * .5
            loc = ramp((k - delay) / .5)
            out.append(mix(a, b, ramp((loc * 1.3 - (1 - y)) / .3)))
        return out
    if kind == "Flash coloré":
        n = max(1, len(new))
        mean = (sum(c[0] for c in new) / n, sum(c[1] for c in new) / n,
                sum(c[2] for c in new) / n)
        top = max(mean) or 1.0
        flash = (mean[0] / top, mean[1] / top, mean[2] / top)
        if max(mean) < .02:
            flash = WHITE
        if k < .5:
            return [mix(c, flash, k * 2) for c in old]
        return [mix(flash, c, (k - .5) * 2) for c in new]
    if kind == "Bandes alternées":
        out = []
        for a, b, x, y in zip(old, new, g.x, g.y):
            band = min(7, int(y * 8))
            pos = x if band % 2 == 0 else 1 - x
            out.append(mix(a, b, ramp((k * 1.3 - pos) / .3)))
        return out
    if kind == "Anneau lumineux":
        front = k * 1.3 - .1
        out = []
        for a, b, d in zip(old, new, g.center):
            c = mix(a, b, ramp((front - d) / .03))
            glow = max(0.0, 1 - abs(d - front) / .08)
            out.append(mix(c, WHITE, glow * .9) if glow else c)
        return out
    return new


class Playlist:
    def __init__(self):
        self.items = []
        self.loop = True
        self.stop()

    def stop(self):
        self.index = -1
        self.current = self.old = None
        self.elapsed = 0.0

    def start(self, index=0):
        self.stop()
        if self.items:
            self._go(index)

    def _go(self, index):
        self.old = self.current
        self.index = index
        self.current = Stack([copy_params(p)
                              for p in self.items[index]["layers"]])
        self.elapsed = 0.0

    def frame(self, g, dt):
        """Image suivante, ou None quand la liste est terminée."""
        if self.current is None or not self.items:
            return None
        self.elapsed += dt
        item = self.items[min(self.index, len(self.items) - 1)]
        if self.elapsed >= item["duration"]:
            nxt = self.index + 1
            if nxt >= len(self.items):
                if not self.loop:
                    self.stop()
                    return None
                nxt = 0
            self._go(nxt)
            item = self.items[nxt]
        out = self.current.frame(g, dt)
        length = min(item["trans_time"], item["duration"])
        if self.old and self.elapsed < length and item["transition"] != "Aucune":
            out = transition(item["transition"], self.old.frame(g, dt), out,
                             self.elapsed / length, g)
        else:
            self.old = None
        return out


# ---------------------------------------------------------------- Serveur
PORT = 8080
SAVE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                    "sapin_reglages.json")


def valid(c):
    return c == RB or (isinstance(c, str) and len(c) == 7 and c[0] == "#"
                       and all(h in "0123456789abcdefABCDEF" for h in c[1:]))


# Effets supprimés en 1.07 : par quoi les remplacer dans les anciennes listes
REMOVED = {
    "Respiration": "Couleur fixe", "Neige": "Congère de neige",
    "Neige qui s'accumule": "Congère de neige", "Bougies": "Feu",
    "Sucre d'orge": "Cadeaux", "Eau qui remplit": "Feux d'artifice",
    "Gouttes et ondulations": "Feux d'artifice",
    "Étoiles en sapin": "Illumination du sapin", "Lucioles": "Poussière de fée",
    "Vitrail": "Galaxie", "Onde de choc": "Feux d'artifice",
    "Kaléidoscope": "Galaxie", "Pluie de météores": "Comètes magiques",
    "Tetris": "Culbuto", "Gyroscope fou": "Lames tournantes",
    "Damier 3D": "Culbuto", "Trou noir": "Big bang", "Glitch": "Ascenseurs fous",
    "Gelée tremblotante": "Culbuto", "Cœurs qui montent": "Océan",
    "Cœur battant": "Océan", "Citrouilles": "Chauves-souris",
    "Fantômes": "Chauves-souris", "Feuilles d'automne": "Océan",
    "Confettis": "Fusées de fête", "Ballons": "Fusées de fête",
    "Fleurs qui éclosent": "Océan", "Laser balayage": "Laser éventail",
    "Lasers croisés": "Laser show", "Basses": "Projecteurs",
    "Tunnel de lumière": "Pluie de lasers"}


def migrate(name):
    for _ in range(4):
        if name in EFFECTS or name not in REMOVED:
            break
        name = REMOVED[name]
    return name


MULTI_FX = {"Plasma", "Dégradé qui défile", "Aurore boréale", "Lampe à lave",
            "Galaxie", "Océan", "Vitrail", "Kaléidoscope", "Rideau de scène",
            "Gelée tremblotante", "Tunnel de lumière", "Spectre musical",
            "Niveau de volume", "Damier 3D", "Guirlandes empilées",
            "Fleurs qui éclosent", "Papillon", "Ballons", "Confettis",
            "Bandes en sens inverse", "Spirales contraires"}


def two_colors(p):
    """Les effets de dégradé n'ont aucun intérêt avec une seule couleur."""
    cols = list(p["colors"])
    if (p["effect"] in MULTI_FX and not p.get("rainbow")
            and RB not in cols and len(set(cols)) < 2):
        for c in EFFECTS[p["effect"]][4] + ["#ffffff", "#00c0ff", "#ff0080"]:
            if c not in cols:
                cols.append(c)
                break
    p["colors"] = cols
    return p


def clean(p):
    """Complète et vérifie les réglages d'un effet."""
    p = dict(p)
    if p["effect"] in ("Ondes du centre", "Ondes depuis le centre"):
        p["effect"] = "Anneaux du centre"
    if p["effect"] == "Boule disco":
        p = {"effect": "Boule à facettes"}
    if p["effect"] in ("Sablier de sable", "Sablier liquide"):
        p["effect"] = "Eau qui remplit"
    p["effect"] = migrate(p["effect"])
    if "taille" not in p and "zoom" in p:  # réglages de la version d'avant
        p["taille"] = 100 * math.log(max(.5, p["zoom"]) / .5, 8)
    colors = p.get("colors", [])
    if ("bg" not in p and len(colors) > 1
            and p["effect"] in ("Neige", "Congère de neige")):
        p.update(colors=colors[:-1], bg_color=colors[-1], bg=8)
    out = default_params(p["effect"])
    old_way = "ov" not in p and p["effect"] in ORIENT   # avant la 1.06
    out.update({k: v for k, v in p.items() if k in out})
    if p["effect"] in ORIENT and (old_way or p.get("direction")
                                  not in ORIENT[p["effect"]][1]):
        out["direction"] = ORIENT[p["effect"]][0]
    out["colors"] = [c for c in out["colors"] if valid(c)][:8] or ["#ffffff"]
    if not valid(out["bg_color"]):
        out["bg_color"] = "#0030ff"
    for key, lo, hi, kind in (("speed", .1, 4, float), ("count", 1, 12, int),
                              ("size", 0, 100, int), ("taille", 0, 100, int),
                              ("sparkle", 0, 100, int), ("bg", 0, 100, int),
                              ("lum", 0, 100, int)):
        out[key] = max(lo, min(hi, kind(out[key])))
    if not valid(out["sparkle_color"]):
        out["sparkle_color"] = "#ffffff"
    out["sparkle_colors"] = [c for c in (out.get("sparkle_colors") or [])
                             if isinstance(c, str) and valid(c)][:8]
    if out["spark_style"] not in SPARK_STYLES:
        out["spark_style"] = SPARK_STYLES[0]
    if out["spark_cmode"] not in SPARK_CMODES:
        out["spark_cmode"] = SPARK_CMODES[0]
    if out["spark_dir"] not in DIRECTIONS:
        out["spark_dir"] = DIRECTIONS[0]
    out["spark_fade"] = max(0, min(100, int(out["spark_fade"])))
    if out["origin"] not in ORIGINS:
        out["origin"] = ORIGINS[0]
    if out["flow"] not in FLOWS:
        out["flow"] = FLOWS[0]
    if out["mode"] not in MODES:
        out["mode"] = MODES[0]
    return two_colors(out)


PALETTES = ["#ff0000 #ffffff #00ff00", "#00c0ff #0040ff #ffffff",
            "#ff00c0 #8000ff #00c0ff", "#ffb000 #ff4000 #ffffff",
            "#00ff60 #00c0ff #8000ff", "rainbow", "rainbow #ffffff",
            "#ffd040 #ff0000", "#ff0080 #ffc000 #00ffc0"]
# ---------------------------------------------------------------- Thèmes
def theme(icon, base, extra, colors, speed, length, trans, fade, first=()):
    return {"icon": icon, "base": base.split(","), "extra": extra.split(","),
            "colors": colors.split("|"), "speed": speed, "length": length,
            "trans": trans.split(","), "fade": fade, "first": list(first)}


SOFT = "Fondu,Passage par le noir,Depuis le centre"
LIVELY = ("Éclair blanc,Pixels aléatoires,Balayage gauche-droite,"
          "Étincelles magiques")
MAGIC = "Étincelles magiques,Spirale magique,Fondu,Balayage vers le haut"
THEMES = {
    "Aucun thème": None,
    "Calme": theme(
        "🧘", "Aurore boréale,Lampe à lave,Respiration,Dégradé qui défile,"
        "Océan,Galaxie,Plasma", "Lucioles,Scintillements",
        "#0040ff #00c0a0 #6000c0|#00ff80 #0080ff|#ff8040 #ff4080 #8000ff|"
        "#80c0ff #ffffff|#a0ff80 #00c0c0|#ff80c0 #80a0ff|#ffd080 #ff8060",
        (.3, .6), (1.2, 1.8), SOFT, (4, 6)),
    "Dynamique": theme(
        "⚡", "Égaliseur,Boule à facettes,Tornade enchantée,Phare tournant,"
        "Kaléidoscope,Anneaux du centre,Grosse vague,Lames tournantes,"
        "Gyroscope fou,Tremblement de terre,Big bang,Culbuto,Laser show,"
        "Lasers croisés",
        "Éclairs,Onde de choc,Comètes magiques",
        "#ff0000 #ffff00 #00c0ff|rainbow|#ff00c0 #00ff80 #0040ff|"
        "#00ffa0 #ff00ff|#ffffff #ff0040 #0040ff|#ffa000 #00ffff #ff00a0",
        (1.4, 2.4), (.4, .8), LIVELY, (.5, 1)),
    "Noël": theme(
        "🎄", "Neige,Illumination du sapin,Spirale,Bougies,"
        "Bandes de couleurs,Guirlandes empilées",
        "Scintillements,Neige,Poussière de fée",
        "#ff0000 #00a020 #ffffff|#ffd070 #fff0d0|#80d0ff #ffffff #a0a0ff|"
        "#00a0ff #ffffff|#ffb000 #ff0000 #006020|#c040ff #ff60c0 #ffc040|"
        "#ffe0a0 #ffffff|#ff0000 #ffffff",
        (.6, 1.1), (.9, 1.4), MAGIC, (2, 3)),
    "Boîte de nuit": theme(
        "🪩", "Laser éventail,Laser show,Laser balayage,Lasers croisés,"
        "Pluie de lasers,Projecteurs,Basses,Boule à facettes,"
        "Stroboscope,Tunnel de lumière,Fusées de fête,Ola du stade,"
        "Ping-pong de lumière,Petits serpents",
        "Confettis,Onde de choc,Scintillements",
        "#ff0020 #00ff40 #0050ff|#ff00c0 #00ffff #8000ff|"
        "#00ff40 #00c0ff|rainbow|#ff00ff #00ffff|#ffff00 #ff0080 #00ff80|"
        "#ffffff #ff0020 #0050ff", (.9, 1.7), (.5, 1), LIVELY, (.5, 1)),
    "Musique": theme(
        "🎵", "Spectre musical,Pulsations,Flash au rythme,Niveau de volume,"
        "Égaliseur", "Scintillements,Onde de choc",
        "#00ff40 #ffff00 #ff0000|#ff0080 #00c0ff #ffd000|rainbow|"
        "#00ffff #ff00ff|#ffa000 #00ff80 #8000ff",
        (.9, 1.6), (.7, 1.2), LIVELY, (.5, 1.2)),
    "Sport": theme(
        "⚽", "Ola du stade,Égaliseur,Bandes de couleurs,Vague qui remplit,"
        "Phare tournant", "Onde de choc,Feux d'artifice,Confettis",
        "#0040ff #ffffff #ff0000|#00c040 #ffffff|#ffd000 #0040ff|"
        "#ff6000 #ffffff #0060ff|#ffff00 #00a040 #0040ff",
        (1.2, 2), (.5, .9), "Balayage gauche-droite,Balayage vers le haut,"
        "Éclair blanc", (.5, 1.5)),
    "Fête": theme(
        "🥳", "Boule à facettes,Confettis,Égaliseur,Fusées de fête,Kaléidoscope,"
        "Bulles qui éclatent,Balles rebondissantes,Machine à laver,Damier 3D,"
        "Petits serpents,Pluie numérique,Ping-pong de lumière,"
        "Gelée tremblotante,Laser éventail,Projecteurs,Basses",
        "Confettis,Onde de choc,Comètes magiques",
        "rainbow|#ff00c0 #00c0ff #ffff00|#ff0060 #40ff00 #8000ff|"
        "#ffa000 #00ffa0 #a000ff|#00c0ff #ff00ff #ffff00",
        (1.1, 2), (.5, 1), LIVELY, (.5, 1.5)),
    "Anniversaire": theme(
        "🎂", "Papillon,Comètes magiques,Illumination du sapin,Spirale,Bandes de couleurs,Galaxie",
        "Confettis,Scintillements,Feux d'artifice",
        "#ff4080 #ffc000 #00c0ff|#ff0000 #00c040 #0060ff #ffc000|"
        "#a060ff #ffc0e0 #ffe060|#00e0a0 #ffb000 #ff4080",
        (.8, 1.4), (.8, 1.2), MAGIC, (1.5, 2.5), ["Gâteau d'anniversaire"]),
    "Nouvel An": theme(
        "🥂", "Fusées de fête,Feux d'artifice,Boule à facettes,"
        "Confettis,Galaxie",
        "Scintillements,Confettis,Feux d'artifice",
        "#ffd000 #ffffff|#ffd000 #ff0060 #00c0ff|rainbow #ffffff|"
        "#ffffff #c0e0ff|#ffd000 #a040ff|#c0c0ff #ffd0ff #ffffe0",
        (1, 1.8), (.6, 1.2), LIVELY, (.8, 2),
        ["Compte à rebours", "Fusées de fête"]),
    "Amour": theme(
        "💘", "Cœurs qui montent,Cœur battant,Fleurs qui éclosent,Spirale,"
        "Anneaux du centre", "Scintillements,Lucioles,Poussière de fée",
        "#ff0020 #ff40a0|#ff0060 #ff80c0 #ff0000|#ff0060 #ffffff|"
        "#ff60a0 #ffd0e0 #c060ff", (.6, 1), (1, 1.4),
        "Fondu,Depuis le centre,Étincelles magiques", (2, 3.5)),
    "Tendresse": theme(
        "🤍", "Dégradé qui défile,Papillon,Galaxie,Lampe à lave,"
        "Illumination du sapin", "Lucioles,Scintillements",
        "#ff80a0 #ffd0a0 #c080ff|#ffb060 #ff80c0|#a0d0ff #ffe0f0|"
        "#ffe0a0 #ffffff", (.3, .65), (1.2, 1.7),
        SOFT, (4, 6)),
    "Automne": theme(
        "🍁", "Feuilles d'automne,Feu,Bougies,Dégradé qui défile,Lampe à lave",
        "Lucioles,Feuilles d'automne",
        "#ff3000 #ff8000 #c09000|#a02000 #ff6000 #ffb000", (.4, .9),
        (1, 1.5), "Fondu,Balayage vers le bas,Pixels aléatoires", (2.5, 4)),
    "Hiver": theme(
        "❄️", "Neige,Congère de neige,Aurore boréale,Cascade scintillante,"
        "Vitrail", "Neige,Scintillements,Pluie de météores",
        "#ffffff #00c0ff|#80c0ff #0040ff #ffffff", (.4, .9), (1, 1.5),
        "Fondu,Balayage vers le bas,Étincelles magiques", (2.5, 4)),
    "Printemps": theme(
        "🌷", "Fleurs qui éclosent,Papillon,Dégradé qui défile,Ballons",
        "Lucioles,Poussière de fée",
        "#ff60a0 #80ff40 #ffd000|#40ff80 #ff80c0 #80c0ff", (.6, 1.1),
        (.9, 1.3), MAGIC, (2, 3)),
    "Été & océan": theme(
        "🏖️", "Océan,Plasma,Ballons,Grosse vague,Dégradé qui défile",
        "Bulles qui éclatent,Lucioles",
        "#0040ff #00c0ff #00ffa0|#ffb000 #ff4000 #00c0ff", (.6, 1.2),
        (1, 1.4), "Fondu,Balayage vers le haut,Balayage gauche-droite",
        (2, 3.5)),
    "Féerie": theme(
        "🧚", "Poussière de fée,Vitrail,Double hélice,Papillon,"
        "Illumination du sapin,Galaxie", "Lucioles,Scintillements,Comètes magiques",
        "#ffd040 #ff40c0 #40e0ff|#a040ff #40ffc0 #ffffff", (.6, 1.2),
        (.9, 1.4), MAGIC, (2, 3)),
    "Espace": theme(
        "🚀", "Galaxie,Aurore boréale,Tornade enchantée,Anneaux du centre,"
        "Plasma,Trou noir,Gyroscope fou,Big bang",
        "Comètes magiques,Pluie de météores,Scintillements",
        "#6000ff #0060ff #ff00a0|#00c0ff #ffffff #4000c0", (.5, 1.2),
        (.9, 1.4), "Spirale magique,Depuis le centre,Fondu", (2, 3.5)),
}
LIGHT = ["Scintillements", "Neige", "Lucioles", "Poussière de fée",
         "Pluie de météores", "Comètes magiques", "Éclairs",
         "Feux d'artifice", "Bulles qui éclatent", "Onde de choc"]
# Les effets « Spéciaux » ne sortent jamais au hasard (sauf si on coche leur famille)
NO_RANDOM = {n for n, v in EFFECTS.items() if v[2] == SPECIAL}


def _keep(names):
    return list(dict.fromkeys(n for n in names
                              if n in EFFECTS and n not in NO_RANDOM))


LIGHT = _keep(LIGHT)
for _t in THEMES.values():
    if _t:
        _t["extra"] = _keep(_t["extra"]) or LIGHT[:3]
        _t["base"] = _keep(_t["base"]) or list(_t["extra"])
        _t["first"] = _keep(_t["first"])


FAV = "Mes favoris"
FAV_MUSIC = "Favoris musique"
CALM_FX = {"Couleur fixe", "Aurore boréale", "Lampe à lave", "Respiration", "Dégradé qui défile",
           "Océan", "Galaxie", "Plasma", "Bougies", "Lucioles", "Neige",
           "Congère de neige", "Fleurs qui éclosent", "Rideau de scène",
           "Illumination du sapin", "Papillon", "Vitrail", "Bulle voyageuse",
           "Poussière de fée", "Cœur battant", "Feuilles d'automne",
           "Neige qui s'accumule", "Eau qui remplit",
           "Feux d'artifice"}
LIVELY_FX = {"Tetris", "Bandes en sens inverse", "Spirales contraires", "Petits serpents", "Pluie numérique", "Ping-pong de lumière", "Laser show", "Laser éventail", "Laser balayage", "Lasers croisés",
             "Pluie de lasers", "Projecteurs", "Basses", "Boule à facettes", "Égaliseur", "Éclairs", "Onde de choc",
             "Tremblement de terre", "Glitch", "Big bang", "Lames tournantes",
             "Gyroscope fou", "Culbuto", "Tornade enchantée", "Confettis",
             "Phare tournant", "Feux d'artifice", "Fusées de fête",
             "Damier 3D", "Machine à laver", "Stroboscope", "Spectre musical",
             "Pulsations", "Flash au rythme", "Kaléidoscope", "Tunnel de lumière",
             "Pluie de météores", "Comètes magiques", "Balles rebondissantes",
             "Ascenseurs fous", "Ola du stade", "Anneaux du centre"}
KEEP_TAILLE = {"Stroboscope"}
KEEP_COLORS = {"Tetris"}   # couleurs classiques, aussi dans les listes au hasard
SOFT_TRANS = ["Fondu", "Passage par le noir", "Depuis le centre",
              "Balayage vers le haut", "Balayage vers le bas",
              "Vague douce", "Vers le centre", "Persiennes"]
SHARP_TRANS = ["Éclair blanc", "Pixels aléatoires", "Étincelles magiques",
               "Balayage gauche-droite", "Spirale magique",
               "Balayage arrière-avant", "Rideau qui s'ouvre",
               "Cascade de colonnes", "Flash coloré", "Bandes alternées",
               "Anneau lumineux"]
# en durée automatique, certains effets passent plus vite ou plus lentement
QUICK = ["Éclairs", "Onde de choc", "Tremblement de terre", "Glitch",
         "Confettis", "Big bang", "Stroboscope"]
SLOW = ["Aurore boréale", "Lampe à lave", "Galaxie", "Océan", "Neige",
        "Congère de neige", "Illumination du sapin"]


DYNAMIC_ONLY = {"Big bang", "Stroboscope", "Ascenseurs fous"}   # violents
FAVORED = {"Feu": 2.5}      # sort plus souvent


# effets à bandes larges : ils sortent un peu plus souvent, et plus souvent collés
THICK_BANDS = {"Bandes de couleurs", "Spirale", "Phare tournant",
               "Anneaux du centre", "Bandes en sens inverse"}


def weight(name, mood):
    """Poids d'un effet selon la jauge calme (0) / dynamique (100)."""
    if name in DYNAMIC_ONLY and mood < 60:
        return .0001
    return _weight(name, mood) * FAVORED.get(name, 1) * (
        1.7 if name in THICK_BANDS else 1)


def _weight(name, mood):
    k = (mood - 50) / 50
    if name in LIVELY_FX:
        return max(.08, 1 + 2 * k)
    if name in CALM_FX:
        return max(.08, 1 - 2 * k)
    return 1.0


def read_options(a):
    def gauge(key, default):
        try:
            return max(0, min(100, int(a.get(key, default))))
        except (TypeError, ValueError):
            return default
    return {"spark": gauge("spark", 0), "mood": gauge("mood", 50),
            "trans": gauge("trans", 50)}


# Effets où le hasard n'ajoute jamais de scintillements
NO_SPARK = {"Feux d'artifice", "Feu", "Lampe à lave", "Bulles qui éclatent",
            "Chauves-souris", "Fusées de fête", "Égaliseur", "Océan",
            "Lames tournantes", "Culbuto", "Balles rebondissantes",
            "Machine à laver", "Laser éventail", "Laser show",
            "Pluie de lasers", "Projecteurs", "Spirales contraires",
            "Pluie numérique", "Ping-pong de lumière", "Boule à facettes",
            "Compte à rebours"}
SPARK_FEW = {"Petits serpents"}      # quelques points seulement
WHITE_GOLD = [["#ffffff"], ["#ffd040"], ["#ffffff", "#ffd040"],
              ["#ffd040", "#ffffff"], ["#ffffff"], ["#ffd040"]]
SPARK_MIX = [["#ffd040", "#ff2000"], ["#ffffff", "#2080ff"],
             ["#ffd040", "#ff2000", "#ffffff"], ["#ffffff", "#ff40a0"]]


# Effets où une ou deux bandes traversent le sapin : pas de scintillement en
# vague ou en balayage (il irait à une autre vitesse que la bande).
BAND_SPARK = {n for n in (
    "Cascade scintillante", "Vague qui remplit", "Grosse vague",
    "Eau qui remplit", "Ola du stade", "Ping-pong de lumière",
    "Ascenseurs fous", "Bandes de couleurs", "Bandes en sens inverse",
    "Guirlandes empilées", "Océan", "Dégradé qui défile", "Rideau de scène",
    "Aurore boréale", "Tremblement de terre") if n in EFFECTS}


def with_sparkles(layers, percent, mood=50):
    """Ajoute des scintillements à l'effet principal, une fois sur `percent`.
    Points nets (douceur à 0), environ la moitié de densité, le plus souvent
    blancs ou dorés. Le style varie ; une ambiance calme préfère les vagues
    et les pulsations, une ambiance dynamique les balayages."""
    p = layers[0]
    if p["effect"] in NO_SPARK or not (percent and random.random() * 100 < percent):
        return
    pal = [c for c in p["colors"] if c != "#000000"][:5]
    p["sparkle"] = (random.randint(8, 15) if p["effect"] in SPARK_FEW
                    else random.randint(35, 65))
    r = random.random()
    if r < .62:
        cols = random.choice(WHITE_GOLD)
    elif r < .85:
        cols = random.choice(SPARK_MIX)
    else:
        cols = random.sample(pal, min(len(pal), random.randint(1, 2))) or ["#ffffff"]
        if random.random() < .25:
            cols.append(RB)
    p["sparkle_color"] = cols[0]
    p["sparkle_colors"] = list(cols) if len(cols) > 1 else []
    p["spark_cmode"] = (random.choice(SPARK_CMODES) if len(cols) > 1
                        else SPARK_CMODES[0])
    if mood < 40:
        weights = (22, 12, 33, 33)
    elif mood > 60:
        weights = (25, 38, 19, 18)
    else:
        weights = (25, 25, 25, 25)
    p["spark_style"] = random.choices(SPARK_STYLES, weights)[0]
    if p["effect"] in BAND_SPARK:     # allumé en continu, ou qui respire sur place
        p["spark_style"] = random.choice([SPARK_STYLES[0], "Pulsations"])
    p["spark_fade"] = 0
    if p["spark_style"] in ("Balayage", "Vague"):
        p["spark_dir"] = random.choice(DIRECTIONS[:6])


# Règles du hasard (listes au hasard et ambiances rapides), effet par effet.
# Les réglages faits à la main ne sont jamais limités.
SPEED_MAX = {"Tornade enchantée": 1.0, "Comètes magiques": 2, "Papillon": 2,
             "Bulles qui éclatent": 1.5, "Ola du stade": 2,
             "Tremblement de terre": 1.0, "Machine à laver": 2,
             "Ascenseurs fous": 2, "Balles rebondissantes": 2,
             "Spirales contraires": 2, "Petits serpents": 2.5,
             "Pluie de lasers": 1.5, "Pluie numérique": 2.5,
             "Ping-pong de lumière": 2, "Boule à facettes": 3}
SPEED_MIN = {"Lampe à lave": 1.0, "Boule à facettes": 1.0}
COUNT_MAX = {"Tornade enchantée": 5, "Double hélice": 7, "Chauves-souris": 8,
             "Lames tournantes": 3, "Culbuto": 5, "Ascenseurs fous": 5,
             "Bulles qui éclatent": 9, "Spirales contraires": 3,
             "Ping-pong de lumière": 6, "Machine à laver": 7,
             "Petits serpents": 11, "Spirale": 6, "Phare tournant": 6,
             "Anneaux du centre": 7}
COUNT_MIN = {"Petits serpents": 4, "Spirale": 2, "Phare tournant": 2,
             "Anneaux du centre": 3}
BANDED = {"Bandes de couleurs", "Spirale", "Phare tournant",
          "Anneaux du centre", "Tremblement de terre", "Culbuto",
          "Machine à laver", "Bandes en sens inverse", "Spirales contraires",
          "Rideau de scène", "Guirlandes empilées", "Tornade enchantée",
          "Double hélice", "Lames tournantes", "Petits serpents",
          "Ping-pong de lumière"}
STRONG = ["#ff0000 #0060ff #ffd000 #00c040", "#ff00c0 #00ff40 #0040ff #ffa000",
          "#ff2000 #ffffff #0040ff", "#ffd000 #8000ff #00ffa0 #ff0000"]
FIRE = ["#ff1800 #ffc000", "#ff3000 #ffa000 #ffff60", "#ff2000 #ff8000 #ffffff",
        "#ff0000 #ffd000"]
NO_LANES = ("Spirale", "Du centre vers l'extérieur", "Avant vers arrière",
            "Arrière vers avant")


def tune(name, p):
    """Garde le hasard dans des réglages qui donnent de beaux résultats."""
    if name in SPEED_MAX:
        p["speed"] = min(p["speed"], SPEED_MAX[name])
    if name in SPEED_MIN:
        p["speed"] = max(p["speed"], SPEED_MIN[name])
    if name == "Poussière de fée":
        p["speed"] = max(.1, round(p["speed"] * .75, 1))
    if name in COUNT_MAX:
        p["count"] = min(p["count"], COUNT_MAX[name])
    if name in COUNT_MIN:
        p["count"] = max(p["count"], COUNT_MIN[name])
    if name == "Chauves-souris":
        p["taille"] = min(p["taille"], 40)
    if name == "Pluie de lasers" and len(ORIGIN_POINTS[p["origin"]]) > 1:
        p["count"] = min(p["count"], 5)
    # largeur des bandes : ni trop fines, ni trop nombreuses
    if name in ("Spirale", "Phare tournant", "Anneaux du centre"):
        p["size"] = 100 if random.random() < .4 else random.randint(45, 90)
    if name == "Scintillements":
        p["taille"] = random.randint(12, 28)       # petits points nets
    if name == "Congère de neige":
        p["taille"] = random.randint(6, 18)        # petits flocons
        p["direction"] = "Haut vers bas"
    if name == "Comètes magiques":
        p["size"] = random.randint(25, 55)         # largeur des comètes
    if name == "Océan":
        p["direction"] = random.choice(["Bas vers haut", "Haut vers bas"])
    if name == "Pluie numérique":
        p["direction"] = "Avant vers arrière"
    if name == "Bandes en sens inverse":
        p["direction"] = random.choice([d for d in DIRECTIONS
                                        if d not in NO_LANES])
    if name in ("Lampe à lave", "Lames tournantes"):
        p["bg"] = 0
    if name == "Lampe à lave":     # sans « tout en arc-en-ciel » : pas d'arc-en-ciel
        p["colors"] = [c for c in p["colors"] if c != RB] or ["#ff2000", "#6000a0"]
        p["rainbow"] = False
    if name == "Feu":
        p["colors"] = random.choice(FIRE).split()
        p["rainbow"] = False
        p["size"] = random.randint(15, 75)         # pas forcément tout le sapin
        p["bg"] = 0
    if name == "Rideau de scène":   # un vrai rideau : pas de couleurs qui défilent
        p["colors"] = [c for c in p["colors"] if c != RB]
        p["rainbow"] = False
    if name == "Tremblement de terre" and not p.get("rainbow"):
        p["colors"] = random.choice(STRONG).split()
    if name in BANDED and not p.get("rainbow") and len(set(p["colors"])) < 2:
        for c in PALETTES[0].split() + ["#00c0ff", "#ffd000"]:
            if c not in p["colors"]:
                p["colors"].append(c)
                break
        else:
            p["colors"] = PALETTES[0].split()
    if name == "Rideau de scène" and len(set(p["colors"])) < 2:
        p["colors"] = ["#c00000", "#ffc000", "#0040ff"][:3]
    return p


# Couleurs du hasard et des ambiances : fonds clairs (jamais de bleu terne),
# couleurs bien distinctes entre elles, pas de jaune criard sur le sapin.
BG_PASTEL = ["#ff9cc4", "#ff9cc4", "#ffc4dc", "#fff0e0", "#ffffff", "#70ff9c"]
WARM_WHITE = "#ffe2b0"


def _hsv(c):
    r, g, b = hex_rgb(c)
    return colorsys.rgb_to_hsv(r, g, b)


def flashy_yellow(c):
    if c == RB or not valid(c):
        return False
    h, sat, v = _hsv(c)
    return .13 <= h <= .19 and sat > .85 and v > .9


def too_close(a, b):
    ra, rb = hex_rgb(a), hex_rgb(b)
    d = math.dist(ra, rb) * 255
    pale = lambda x: (max(x) - min(x)) * 255 < 110
    return d < (110 if pale(ra) and pale(rb) else 70)


# Harmonies de couleurs toutes faites : le hasard et les ambiances piochent ici
# (environ 2 fois sur 3) au lieu de tirer les teintes une par une.
HARM_SOFT = [   # douces : des teintes voisines qui glissent l'une vers l'autre
    "#00a0ff #00e0d0", "#1060ff #00c0d0 #ffffff", "#ff9cc4 #c8a0ff",
    "#ffc4dc #ffffff #ffd8b8", "#ff80a0 #ffb070 #ffe0a0",
    "#ff6040 #ffa040 #ffd870", "#00c0a0 #60e0ff #c0ffe0",
    "#8060ff #c080ff #ff80d0", "#40a0ff #a0d8ff #ffffff",
    "#80ffb0 #00c0a0 #ffffff", "#ff4060 #ff80a0 #ffd0e0",
    "#a060ff #4060ff #00c0ff", "#ffb000 #ff6020 #ff2060",
    "#00d080 #80ff60 #e0ff90", "#ffa0c0 #ffe0a0 #a0e0ff",
    "#ff8060 #ff4080 #a040ff", "#0060ff #6040ff #c040ff",
    "#ffe2b0 #ffb060", "#b0e0ff #ffb0d0", "#00b0b0 #ffa070"]
HARM_BOLD = [   # franches : des couleurs vives qui tranchent bien ensemble
    "#ffffff #00ff00 #ff0000", "#ffffff #ffd040", "#ff0000 #ffffff",
    "#00ff40 #ffffff", "#ff0030 #ffd040", "#0060ff #ffffff #ff0030",
    "#ff00c0 #00ffd0", "#8000ff #ffd000", "#ff6000 #0080ff",
    "#00ff60 #ff00a0", "#ffffff #00c0ff", "#ffd040 #00c040 #ff0000",
    "#ff2000 #ffd000 #00c040", "#ff00a0 #ffffff #00d0ff",
    "#00ffc0 #ff2060 #ffffff"]
HARM_VIVID = [  # vives et saturées, bien lumineuses, qui se marient bien
    "#ff00c0 #00e0ff", "#ff6a00 #a000ff", "#0080ff #80ff00",
    "#ff0040 #ffc000", "#00ffd0 #ff0090", "#ff00ff #00ff90",
    "#ff4000 #00d0ff", "#a000ff #00ffa0", "#ffc000 #ff0070 #a000ff",
    "#00e0ff #ff00c0 #ffc000", "#00ff60 #00c0ff #a000ff",
    "#ff0090 #ff6a00 #ffe000", "#00a0ff #00ffc0 #80ff00",
    "#ff2000 #ff00a0 #8000ff", "#00ff80 #ffe000 #ff3000",
    "#ff00a0 #ffffff #00e0ff", "#ffe000 #00c0ff #ff0090",
    "#8000ff #00e0ff #ff00c0", "#ff5000 #ffd000 #ff0060",
    "#00ffa0 #0090ff #c000ff", "#ff0000 #ff7000 #ff00a0",
    "#00d0ff #ff6a00", "#ff0070 #00ffb0", "#c000ff #ffc000",
    "#00ff40 #ff0060 #ffe000", "#2090ff #ff3050 #ffffff",
    "#ff3000 #00e0b0", "#ff80ff #00ffe0 #ffff40",
    "#80ff00 #ff0090 #00c0ff", "#ff9000 #ff0050 #b000ff",
    "#00ffff #ff00ff #ffff00", "#40ff00 #00a0ff #ff0090",
    "#ff0050 #ff9000 #ffffff", "#7000ff #00ff70 #ffffff",
    "#00c0ff #ffe000 #ff3000", "#ff40c0 #40ffa0 #ffd000",
    # bleus profonds, mais à pleine luminosité
    "#0000ff #00e0ff", "#0000ff #ff0090", "#0010ff #ffffff #ff0030",
    "#0000ff #00ff80 #ffffff", "#0020ff #8000ff #ff00c0",
    "#0000ff #ffc000", "#0000ff #00ffd0 #ff00a0", "#1000ff #ff5000",
    # encore d'autres belles harmonies, bien lumineuses
    "#ff0080 #ff8000", "#00ff90 #0080ff", "#ff00ff #0040ff",
    "#ffb000 #ff0040 #ff00c0", "#00ffff #0060ff #8000ff",
    "#ff3000 #ffb000 #ffffff", "#00ff50 #00ffff #0050ff",
    "#ff0060 #ff00ff #6000ff", "#a0ff00 #00ff80 #00c0ff",
    "#ff2060 #ffffff #00d0ff", "#ffe000 #ff6000 #ff0030",
    "#00e0ff #0000ff #ff00d0", "#ff00c0 #ffe000", "#00ffb0 #ff7000",
    "#6000ff #ff0090 #ffb000", "#00ff00 #ffff00 #ff6000",
    "#00b0ff #ff2080 #ffe040", "#ff1030 #ff00e0 #ffffff",
    "#00ffd0 #0040ff #ff0070", "#ffa000 #00ff60 #00a0ff",
    "#ff0000 #ff00ff", "#00ff80 #ffff00 #ff00a0 #00a0ff",
    "#ff6000 #ff0080 #8000ff #00c0ff"]
HARM_XMAS = [   # vert, rouge, blanc, or
    "#ff0000 #00c040 #ffffff", "#ff0000 #00ff40", "#00a040 #ffffff #ffd040",
    "#c00020 #ffd040 #ffffff", "#00c050 #ffd040", "#ff0020 #ffffff",
    "#00b040 #ff2040 #ffd040", "#ffffff #ffd040 #ff0020",
    "#00c060 #80ffb0 #ffffff", "#ff2040 #ffa0b0 #ffffff"]


def pick_harmony(style=None):
    """Une harmonie au hasard, dans un ordre de départ au hasard.
    Noël : plus souvent du vert, du rouge, du blanc et de l'or."""
    if style == "Noël" and random.random() < .55:
        pool = HARM_XMAS
    else:
        r = random.random()
        if r < .5:                    # une harmonie sur deux est bien vive
            pool = HARM_VIVID + HARM_BOLD
        else:
            pool = HARM_SOFT + HARM_BOLD + (
                HARM_XMAS if style == "Noël" else [])
    cols = random.choice(pool).split()
    k = random.randrange(len(cols))
    return cols[k:] + cols[:k]


def nice_bg(p, keep=False):
    """Un fond n'est jamais faiblement allumé : soit éteint, soit bien allumé
    dans une couleur de l'harmonie."""
    if not p.get("bg"):
        return
    if not keep and random.random() < .7:
        p["bg"] = 0
        return
    cols = [c for c in p["colors"] if c != RB and valid(c) and c != "#000000"]
    p["bg_color"] = random.choice(cols[1:] or cols or BG_PASTEL)
    p["bg"] = random.randint(35, 55)


def nice_colors(cols, spare=()):
    """Retire les jaunes criards et les couleurs trop proches l'une de
    l'autre (blanc et blanc cassé). Garde au moins le nombre de teintes
    distinctes possible en piochant dans `spare`."""
    want = len({c for c in cols if c != "#000000"})
    cols = [WARM_WHITE if flashy_yellow(c) else c for c in cols]
    out = []
    for c in cols:
        if c == RB or not any(o != RB and too_close(c, o) for o in out):
            if c not in out:
                out.append(c)
    for c in spare:
        if len(out) >= min(want, 2):
            break
        if (c != "#000000" and c != RB and not flashy_yellow(c)
                and not any(o != RB and too_close(c, o) for o in out)):
            out.append(c)
    return out or list(cols)


def random_layers(count, style="Aucun thème", base=None, opts=None,
                  stars=(), memory=None, music_stars=()):
    opts = opts or {}
    factor = .55 + .9 * opts.get("mood", 50) / 100
    th = THEMES.get(style)
    if base is None:
        if style == FAV and stars:
            pool = list(stars)
        elif style == FAV_MUSIC and music_stars:
            pool = list(music_stars)
        elif th:
            pool = th["base"]
        else:
            pool = [n for n in EFFECTS if n not in NO_RANDOM
                    and EFFECTS[n][2] != MUSIC]
        base = random.choices(
            pool, [weight(n, opts.get("mood", 50)) for n in pool])[0]
    extras = th["extra"] if th else LIGHT
    pool = [n for n in extras if n != base]
    random.shuffle(pool)
    spare = [n for n in LIGHT if n != base and n not in pool]
    random.shuffle(spare)
    names = [base] + (pool + spare)[:count - 1]
    layers = []
    for i, name in enumerate(names):
        if i == 0 and style in (FAV, FAV_MUSIC) and memory and name in memory:
            p = copy_params(memory[name])   # mes propres réglages
            p["speed"] = max(.1, min(4, round(p["speed"] * factor, 1)))
            layers.append(p)
            continue
        p = default_params(name)
        speed = th["speed"] if th else (.6, 1.6)
        p.update(speed=max(.1, min(4, round(random.uniform(*speed) * factor,
                                            1))),
                 direction=random.choice(DIRECTIONS),
                 origin=random.choice(ORIGINS))
        if name in ORIENT:
            p["direction"] = (ORIENT[name][0] if random.random() < .7
                              else random.choice(ORIENT[name][1]))
            if name == "Rideau de scène":   # au hasard : toujours des deux côtés
                p["direction"] = (CURTAIN_WAYS[0] if random.random() < .5
                                  else random.choice(CURTAIN_BOTH))
        p["colors"] = (random.choice(th["colors"]) if th
                       else random.choice(PALETTES)).split()
        harm = (name not in KEEP_COLORS and name != "Compte à rebours"
                and random.random() < (.8 if style == "Noël" else .66))
        if harm:
            p["colors"] = pick_harmony(style)
            p["rainbow"] = False
        if name in KEEP_COLORS:
            p["colors"] = list(EFFECTS[name][4])
            p["rainbow"] = False
        elif (name != "Compte à rebours" and not harm
              and random.random() < .34):
            # une fois sur trois : une ou deux couleurs de plus (jusqu'à 5)
            more = [c for q in (th["colors"] if th else PALETTES)
                    for c in q.split() if c not in p["colors"]
                    and c != "#000000"]
            random.shuffle(more)
            for c in more[:random.randint(1, 2)]:
                if c not in p["colors"] and len(p["colors"]) < 5:
                    p["colors"].append(c)
        if not harm:
            p["colors"] = nice_colors(p["colors"], [
                c for q in (th["colors"] if th else PALETTES)
                for c in q.split()]
                + ["#ff0000", "#00c0ff", "#ff00c0", "#00ff60"])
        # largeur des bandes : « 100 = collées » sort bien plus souvent
        if "100 = coll" in " ".join(EFFECTS[name][3].values()) and "size" in EFFECTS[name][3]:
            p["size"] = 100 if random.random() < .65 else random.randint(60, 90)
        # on reste près des réglages d'origine pour garder des formes lisibles
        p["count"] = max(1, min(12, p["count"] + random.randint(-1, 2)))
        if name in THICK_BANDS and p.get("size") == 100 and name != "Bandes de couleurs":
            p["count"] = min(p["count"], random.randint(2, 5))   # grosses bandes collées
        if name not in KEEP_TAILLE:
            p["taille"] = random.randint(25, 50)
        if name == "Compte à rebours":
            p.update(speed=1.0, taille=45)
        elif not (i and name in ("Scintillements", "Congère de neige")):
            tune(name, p)
        if i:
            p.update(bg=0, taille=random.randint(20, 35))
        if p.get("bg"):
            p["bg_color"] = random.choice(BG_PASTEL)
            nice_bg(p)
        layers.append(two_colors(p))
    return layers


FAMILY_FLAVOR = {"Noël": "Noël",
                 "Boîte de nuit": "Boîte de nuit", "Musique": "Musique"}


def chosen_groups(names):
    """Familles d'effets (et favoris) valides parmi ceux demandés."""
    if not isinstance(names, list):
        return []
    return ([FAV] if FAV in names else []) + (
        [FAV_MUSIC] if FAV_MUSIC in names else []) + [
        f for f in FAMILIES if f in names]


def resolve_pool(pool, groups, stars, music_stars):
    """Effets où le hasard peut piocher (tous si rien n'est choisi)."""
    names = {n for n in (pool or []) if n in EFFECTS}
    if FAV in groups:
        names |= {n for n in stars if n in EFFECTS}
    if FAV_MUSIC in groups:
        names |= {n for n in music_stars if n in EFFECTS}
    names.discard("Compte à rebours")
    return sorted(names) or [n for n in EFFECTS if n not in NO_RANDOM
                             and EFFECTS[n][2] != MUSIC]   # le micro : sur demande


def style_of(name, groups, stars, music_stars):
    """Thème qui donne ses couleurs et son rythme à l'effet tiré."""
    if FAV in groups and name in stars:
        return FAV
    if FAV_MUSIC in groups and name in music_stars:
        return FAV_MUSIC
    flavor = FAMILY_FLAVOR.get(EFFECTS[name][2], "Aucun thème")
    return flavor if flavor in THEMES else "Aucun thème"


def chosen_themes(names):
    """Les thèmes valides parmi ceux demandés (liste vide = aucun)."""
    if not isinstance(names, list):
        return []
    return ([FAV] if FAV in names else []) + ([FAV_MUSIC] if FAV_MUSIC in names else []) + [
        n for n in THEMES if THEMES[n] and n in names]


# Ambiances rapides : thème (couleurs, rythme), effets choisis un à un selon
# leur énergie et leur allure (pas selon leur famille), jauges (scintillements,
# calme/dynamique, transitions) et durée moyenne visée d'un effet.
_STATIC = "Compte à rebours"
MOODS = {
    "Noël": ("Noël", "Neige,Illumination du sapin,Spirale,"
             "Bougies,Bandes de couleurs,Guirlandes empilées,"
             "Neige qui s'accumule,Congère de neige,Cascade scintillante,Feu,"
             "Rideau de scène,Lucioles,Poussière de fée,Comètes magiques,"
             "Aurore boréale,Eau qui remplit,Pluie de météores,"
             "Ping-pong de lumière,Spirales contraires,Feux d'artifice",
             25, 30, 20, 55),
    "Nouvel An": ("Nouvel An", "Fusées de fête,Feux d'artifice,"
                  "Boule à facettes,Confettis,Galaxie,Comètes magiques,"
                  "Pluie de météores,Kaléidoscope,Onde de choc,"
                  "Cascade scintillante,Ola du stade,Tornade enchantée,"
                  "Illumination du sapin,Laser show,Ping-pong de lumière,"
                  "Anneaux du centre,Bandes de couleurs,Spirale,Ballons",
                  50, 75, 65, 35),
    "Calme": ("Calme", "Aurore boréale,Lampe à lave,Respiration,"
              "Dégradé qui défile,Océan,Galaxie,Plasma,Lucioles,"
              "Illumination du sapin,Bougies,Neige,Cœur battant,Poussière de fée,"
              "Papillon,Bulle voyageuse,Feux d'artifice,"
              "Eau qui remplit,Vitrail,Fleurs qui éclosent,Couleur fixe,"
              "Congère de neige,Rideau de scène,Cascade scintillante",
              10, 8, 10, 60),
    "Dynamique": ("Dynamique", "Égaliseur,Boule à facettes,Tornade enchantée,"
                  "Phare tournant,Kaléidoscope,Anneaux du centre,Grosse vague,"
                  "Lames tournantes,Gyroscope fou,Tremblement de terre,"
                  "Big bang,Culbuto,Laser show,Lasers croisés,Pluie de lasers,"
                  "Laser balayage,Laser éventail,Tunnel de lumière,"
                  "Projecteurs,Pluie numérique,Ping-pong de lumière,"
                  "Petits serpents,Bandes en sens inverse,Spirales contraires,"
                  "Tetris,Damier 3D,Glitch,Machine à laver,Ascenseurs fous,"
                  "Comètes magiques,Confettis,Fusées de fête,Feux d'artifice",
                  25, 90, 80, 30),
    "Fête": ("Fête", "Boule à facettes,Confettis,Égaliseur,Fusées de fête,"
             "Kaléidoscope,Bulles qui éclatent,Balles rebondissantes,"
             "Machine à laver,Damier 3D,Petits serpents,Pluie numérique,"
             "Ping-pong de lumière,Gelée tremblotante,Laser éventail,"
             "Projecteurs,Basses,Laser show,Laser balayage,Lasers croisés,"
             "Tunnel de lumière,Pluie de lasers,Tetris,Ballons,"
             "Feux d'artifice,Comètes magiques,Bandes en sens inverse,"
             "Spirales contraires,Glitch",
             35, 85, 85, 30),
    "Aléatoire": (None, None, 20, 50, 50, 40),
}
MOOD_HOURS = 5


def mood_items(name, favs, fmem, music_stars, spark_pct=None):
    """Une liste d'au moins 5 heures pour l'ambiance demandée."""
    style, pool, spark, mood, trans, target = MOODS[name]
    if spark_pct is not None:
        spark = max(0, min(100, int(spark_pct)))
    names = list(dict.fromkeys(n for n in (pool or "").split(",")
                            if n in EFFECTS and n not in NO_RANDOM))
    items, total = [], 0
    while total < MOOD_HOURS * 3600 and len(items) < 1000:
        want = min(1000 - len(items),
                   int(MOOD_HOURS * 3600 / target * 1.15) + 5)
        batch = random_show(want, 1, None, [style] if style else None,
                            {"spark": spark, "mood": mood, "trans": trans},
                            favs, fmem, music_stars, names or None,
                            force_style=style)
        batch = [b for b in batch if b["layers"][0]["effect"] != _STATIC]
        if not batch:
            break
        avg = sum(b["duration"] for b in batch) / len(batch)
        k = target / avg if avg else 1
        for b in batch:   # durée moyenne visée, mais jamais moins qu'un tour
            first = b["layers"][0]
            dur = max(30, round(b["duration"] * k))
            cyc_s = cycle_seconds(first["effect"], first)
            if cyc_s:
                dur = max(dur, min(300, math.ceil(cyc_s / max(.1, first["speed"]))))
            b["duration"] = dur
            b["trans_time"] = round(max(.5, min(b["trans_time"], dur / 2)) * 2) / 2
        items += batch
        total = sum(i["duration"] for i in items)
    return items


def cycle_seconds(name, p):
    """Durée d'un tour complet de l'effet à vitesse 1 (0 = sans fin)."""
    fixed = {"Tetris": 90, "Neige qui s'accumule": 16, "Congère de neige": 26,
             "Eau qui remplit": 24, "Illumination du sapin": 9}
    if name in fixed:
        return fixed[name]
    if name == "Guirlandes empilées":
        return (p["count"] + 4) / .7
    if name == "Rideau de scène":
        return 3.4 * max(2, len(p["colors"]))
    return 0


def random_show(number, count, seconds, styles, opts=None, stars=(),
                memory=None, music_stars=(), pool=None, force_style=None):
    """Une suite d'effets qui puise dans un ou plusieurs thèmes.

    seconds = None : la durée est choisie selon le thème et l'effet.
    opts : jauges spark (% d'effets scintillants), mood (calme/dynamique),
    trans (transitions douces/vives).
    """
    opts = dict({"spark": 0, "mood": 50, "trans": 50}, **(opts or {}))
    stars = [n for n in stars if n in EFFECTS]
    if pool is not None:
        groups = chosen_groups(styles)
        names = resolve_pool(pool, groups, stars, music_stars)
        order, uses = [], {}
        while len(order) < number:
            last = order[-1][0] if order else None
            cand = [n for n in names if n != last] or names
            name = random.choices(cand, [
                weight(n, opts["mood"]) / (1 + 1.5 * uses.get(n, 0))
                for n in cand])[0]
            uses[name] = uses.get(name, 0) + 1
            order.append((name, force_style
                          or style_of(name, groups, stars, music_stars)))
    else:
        styles = chosen_themes(styles)
        if FAV in styles and not stars:
            styles.remove(FAV)
        if FAV_MUSIC in styles and not music_stars:
            styles.remove(FAV_MUSIC)
        styles = styles or ["Aucun thème"]
        everything = [n for n in EFFECTS if n not in NO_RANDOM
                      and EFFECTS[n][2] != MUSIC]

        def pool_of(style):
            if style == FAV:
                return list(stars)
            if style == FAV_MUSIC:
                return list(music_stars)
            th = THEMES.get(style)
            return list(th["base"] if th else everything)

        order = [(n, st) for st in styles if THEMES.get(st)
                 for n in THEMES[st]["first"]][:number]
        uses, turn = {}, []
        for n, _ in order:
            uses[n] = uses.get(n, 0) + 1
        while len(order) < number:
            if not turn:   # chaque thème choisi passe à tour de rôle
                turn = styles[:]
                random.shuffle(turn)
            style = turn.pop()
            last = order[-1][0] if order else None
            pool = [n for n in pool_of(style) if n != last] or pool_of(style)
            name = random.choices(pool, [
                weight(n, opts["mood"]) / (1 + 1.5 * uses.get(n, 0))
                for n in pool])[0]
            uses[name] = uses.get(name, 0) + 1
            order.append((name, style))
    items = []
    for name, style in order:
        th = THEMES.get(style)
        length = (random.uniform(*th["length"]) if th else 1) \
            * (1.5 - opts["mood"] / 100)
        if seconds is None:
            # durée automatique : 1 minute pour une ambiance calme,
            # 30 secondes (jamais moins) pour une ambiance dynamique
            duration = round((60 - .3 * opts["mood"]) * random.uniform(.95, 1.1))
            duration = max(30, duration)
        else:
            duration = max(3, round(seconds * length))
        layers = random_layers(1 if name == "Compte à rebours" else count,
                               style, name, opts, stars, memory, music_stars)
        if name == "Compte à rebours":
            duration = 14   # de 10 à 1 puis le bouquet
        else:
            with_sparkles(layers, opts["spark"], opts.get("mood", 50))
            # un effet lent va au bout de son tour complet
            cyc_s = cycle_seconds(name, layers[0])
            if cyc_s:
                duration = max(duration, min(300, math.ceil(
                    cyc_s / max(.1, layers[0]["speed"]))))
        fade = (random.uniform(*th["fade"]) if th else 2) \
            * (1.6 - 1.2 * opts["trans"] / 100)
        if opts["trans"] == 50:
            kind = random.choice(th["trans"] if th else TRANSITIONS[:-1])
        else:
            kind = random.choice(SHARP_TRANS
                                 if random.random() < opts["trans"] / 100
                                 else SOFT_TRANS)
        items.append({
            "layers": layers, "duration": duration, "transition": kind,
            "trans_time": round(max(.5, min(fade, duration / 2)) * 2) / 2})
    return items



# ---------------------------------------------------------------- Mode DJ
DJ_GAUGES = {"speed": (0, 80), "sparkle": (0, 10), "bright": (0, 100),
             "interval": (0, 30), "flash": (0, 40), "accel": (0, 60),
             "slow": (0, 20), "reverse": (0, 20), "color": (0, 30),
             "pulse": (0, 60)}


def dj_settings(d=None):
    """Réglages du mode DJ, vérifiés (mini <= maxi, de 0 à 100)."""
    d = d if isinstance(d, dict) else {}
    out = {"on": False, "themes": chosen_groups(d.get("themes", [])), "g": {}}
    got = d.get("g") if isinstance(d.get("g"), dict) else {}
    for k, (lo, hi) in DJ_GAUGES.items():
        try:
            a, b = got[k]
            lo, hi = int(a), int(b)
            # Migration de l'ancien réglage continu de scintillement :
            # son ancien maximum par défaut (60) devient une probabilité modérée (10 %).
            if k == "sparkle" and (lo, hi) == (0, 60):
                hi = 10
        except (KeyError, TypeError, ValueError):
            pass
        lo = max(0, min(100, lo))
        if k == "interval":
            lo, hi = 0, max(5, min(90, hi))
        elif k in ("speed", "bright"):
            lo = 0
        out["g"][k] = [lo, max(lo, min(100, hi))]
    return out


class DJ:
    """Choisit seul les effets selon la musique entendue."""

    def __init__(self):
        self.slow = self.fast = 0.0
        self.since = 99.0
        self.stack = self.old = None
        self.fade, self.fade_len, self.kind = 1.0, 1.0, "Fondu"
        self.name, self.mode, self.speed = "", "attente", .6
        self.lively = None
        self.last_bass = 0.0
        self.event_wait = 0.0
        self.reverse_wait = 0.0
        self.spark_wait = 0.0
        self.bpm = 0.0
        self.score = 0.0
        self.burst = 0.0
        self.rev_time = self.slow_time = 0.0
        self.kick_power = 0.0

    def pick(self, cfg, stars, music_stars, memory, lively):
        stars = [n for n in stars if n in EFFECTS]
        music_stars = [n for n in music_stars if n in EFFECTS]
        themes = [t for t in cfg["themes"]
                  if (t != FAV or stars) and (t != FAV_MUSIC or music_stars)]
        allowed = set()
        for t in themes:
            if t == FAV:
                allowed |= set(stars)
            elif t == FAV_MUSIC:
                allowed |= set(music_stars)
            else:
                allowed |= {n for n, v in EFFECTS.items() if v[2] == t}
        allowed = allowed or {n for n in EFFECTS if n != "Compte à rebours"}
        allowed.discard("Compte à rebours")
        kind = LIVELY_FX if lively else CALM_FX
        pool = [n for n in allowed if n in kind and n != self.name]
        pool = pool or [n for n in allowed if n != self.name] or list(allowed)
        name = random.choices(pool, [
            2.5 if EFFECTS[n][2] == MUSIC else 1 for n in pool])[0]
        style = style_of(name, [t for t in themes if t in (FAV, FAV_MUSIC)],
                         stars, music_stars)
        layers = random_layers(1, style, name, {"mood": 50}, stars, memory,
                               music_stars)
        layers[0]["sparkle_color"] = random.choice(["#ffffff", RB])
        if self.stack:
            self.old, self.fade = self.stack, 0.0
            sharp = lively
            self.kind = random.choice(SHARP_TRANS if sharp else SOFT_TRANS)
            self.fade_len = .8 if sharp else 2.0
        self.stack, self.name, self.since = Stack(layers), name, 0.0
        self.lively = lively

    def frame(self, g, dt, cfg, stars, memory, music_stars=()):
        m = listen(0) if hearing() else None
        vol = m["loud"] if m else 0
        self.bpm = m["bpm"] if m else 0.0
        self.slow += (vol - self.slow) * min(1, dt / 5)
        self.fast += (vol - self.fast) * min(1, dt / .8)
        # volume et tempo ensemble : doux et lent = calme, fort et rapide = intense
        self.score = .75 * self.slow + .25 * min(1.0, max(0.0, (self.bpm - 80) / 70))
        self.mode = ("attente" if m is None else
                     "intense" if self.score > .42 else "calme")
        lively = self.mode == "intense"
        self.since += dt
        self.event_wait = max(0.0, self.event_wait - dt)
        self.reverse_wait = max(0.0, self.reverse_wait - dt)
        self.spark_wait = max(0.0, self.spark_wait - dt)

        def lv(k, x):
            lo, hi = cfg["g"][k]
            if k == "speed":
                lo = hi * .4
            elif k == "bright":
                lo = hi * .5
            return (lo + (hi - lo) * min(1, max(0, x))) / 100

        interval = cfg["g"]["interval"][1]
        bass = m["bass"] if m else 0.0
        kick = m["kick"] if m else 0.0
        # Un drop est une montée rapide du niveau global ou un gros coup de basse.
        drop = (m is not None and
                ((self.fast > self.slow + .20 and self.fast > .48) or
                 (bass > .72 and self.last_bass < .48)))
        beat = m is not None and (kick > .48 or
                                  (bass > .78 and self.last_bass < .58))
        strong_event = drop or (beat and bass > .62)
        # durée moyenne choisie : on change sur un temps fort après 70 % de
        # cette durée, ou d'office à 130 % (sans musique : à 100 %)
        if (self.stack is None
                or self.since >= interval * (1.0 if m is None else 1.3)
                or (strong_event and self.since >= interval * .7)):
            self.pick(cfg, stars, music_stars, memory, lively or strong_event)

        # vitesse : selon l'intensité de la musique et son tempo
        tempo_k = min(1.8, max(.6, self.bpm / 110)) if self.bpm else 1.0
        target = .6 if m is None else (
            .35 + 1.9 * lv("speed", self.score * 1.6)) * tempo_k ** .8
        # mouvement au tempo : l'effet avance par pulsations sur chaque temps,
        # plus nettement quand la musique est intense
        if m is not None:
            amount = cfg["g"]["pulse"][1] / 100 * min(1.0, self.score * 2.2)
            target *= max(.25, 1 + amount * (1.8 * kick - .6))
        # Accélération : chaque coup de basse donne un coup d'accélérateur,
        # d'autant plus fort que la jauge est haute.
        if beat:
            self.kick_power = max(self.kick_power, min(1.0, bass))
        self.kick_power = max(0.0, self.kick_power - dt * 2.8)
        target *= 1 + 2.0 * (cfg["g"]["accel"][1] / 100) * self.kick_power
        self.rev_time = max(0.0, self.rev_time - dt)
        self.slow_time = max(0.0, self.slow_time - dt)
        if self.slow_time:
            target *= .2          # ralenti
        self.speed += (target - self.speed) * min(1, dt * 3.5)

        # Sur un gros temps fort : changement de couleurs, ralenti ou
        # marche arrière, chacun selon sa jauge.
        if strong_event and self.event_wait <= 0 and self.stack:
            layer = self.stack.layers[0]
            chance = lambda k: random.random() < cfg["g"][k][1] / 100
            if chance("color"):
                layer["colors"] = list(random.choice(PALETTES).split())
            if chance("reverse"):
                self.rev_time = random.uniform(.8, 2.0)
                self.slow_time = 0.0
            elif chance("slow"):
                self.slow_time = random.uniform(.6, 1.5)
            self.event_wait = .8 + 1.5 * bool(self.rev_time or self.slow_time) \
                + self.rev_time + self.slow_time

        step = dt * self.speed
        out = self.stack.frame(g, step)
        if self.rev_time:         # marche arrière : le temps recule
            for pl in self.stack.players:
                pl.t -= 2 * step * pl.p["speed"]
        if self.old:
            before = self.old.frame(g, step)
            self.fade += dt
            k = min(1.0, self.fade / self.fade_len)
            out = transition(self.kind, before, out, k, g)
            if k >= 1:
                self.old = None

        # Scintillement flashy, indépendant des basses : de temps en temps
        # (selon la probabilité réglée) une salve de points qui flashent à
        # pleine intensité, une image chacun.
        if self.spark_wait <= 0:
            if random.random() < cfg["g"]["sparkle"][1] / 100:
                self.burst = random.uniform(.15, .45)
            self.spark_wait = random.uniform(.25, .6)
        if self.burst > 0:
            self.burst -= dt
            color = self.stack.layers[0].get("sparkle_color", "#ffffff")
            for _ in range(int(g.n * .03 + random.random())):
                out[random.randrange(g.n)] = (
                    rainbow(random.random()) if color == RB
                    else hex_rgb(color))

        if m:
            # Le flash suit les coups de basse/pics, avec une commande de quantité.
            pulse = max(kick, max(0.0, bass - self.last_bass) * 2.2)
            flash = lv("flash", 1.0) * pulse * .85 * min(1.0, self.score * 2.2)
            if flash > .015:
                out = [mix(c, WHITE, min(.95, flash)) for c in out]
            light = lv("bright", max(kick, bass * .6))
        else:
            light = cfg["g"]["bright"][1] / 100
        self.last_bass = bass
        return out, light



def minutes(text):
    h, m = str(text).split(":")
    return int(h) * 60 + int(m)


def slot_days(sl):
    """Jours d'une plage (0 = lundi … 6 = dimanche) ; tous si la clé manque,
    aucun si la liste est vide (plage neuve, pas encore réglée)."""
    try:
        return sorted({int(x) for x in sl.get("days", range(7)) if 0 <= int(x) <= 6})
    except (TypeError, ValueError, AttributeError):
        return list(range(7))


def slot_week(sl):
    """Minutes de la semaine couvertes par la plage. Une plage qui passe
    minuit appartient au jour où elle commence."""
    a, b = minutes(sl["start"]), minutes(sl["end"])
    n = (b - a) % 1440
    return {(d * 1440 + a + k) % 10080 for d in slot_days(sl) for k in range(n)}


def clean_slots(slots):
    """Plages horaires valides (début, fin, mode, action, jours), 12 au
    maximum 30. Les plages peuvent se chevaucher : la plus lumineuse gagne."""
    out = []
    for sl in list(slots or [])[:30]:
        try:
            a, b = minutes(sl["start"]), minutes(sl["end"])
            mode = sl.get("mode")
            act = sl.get("act", "keep")
            if act not in ("list", "dj", "keep"):
                act = "keep"
            if (mode in ("day", "night") and 0 <= a < 1440 and 0 <= b < 1440
                    and a != b):
                item = {"start": "%02d:%02d" % divmod(a, 60),
                        "end": "%02d:%02d" % divmod(b, 60), "mode": mode,
                        "act": act, "days": slot_days(sl)}
                out.append(item)
        except (KeyError, ValueError, TypeError, AttributeError):
            continue
    return out


class Engine:
    def __init__(self):
        self.lock = threading.RLock()
        self.memory = {n: default_params(n) for n in EFFECTS}
        self.layers = [default_params("Bandes de couleurs")]
        self.sel = 0
        self.playlist = Playlist()
        self.playing_list = False
        self.preview = None
        self.favorites = []
        self.shows = []        # listes enregistrées
        self.stars = []        # favoris généraux
        self.music_stars = []  # favoris réservés aux ambiances musicales
        self.music = {"react": REACTS[0], "gain": 50}
        self.dj = dj_settings()
        self.djrun = DJ()
        self.perf = {"fps": 0, "calc": 0, "worst": 0, "pauses": 0, "neterr": 0}
        self.pingms = []         # temps de réponse des guirlandes (test de fluidité)
        self.show_name = ""
        self.devices = {}      # ip -> Twinkly connectée
        self.coords_of = {}    # ip -> positions de ses LED
        self.wanted = []       # guirlandes réunies dans le sapin
        self.seen = {}         # ip -> description
        self.ranges = {}       # ip -> [bas, haut] en % du sapin
        self.live = False
        self.bright = 100
        self.night = 70
        self.schedule = {"on": False, "slots": []}
        self.tzoff = None      # décalage horaire du téléphone (minutes)
        self.sched_seen = -1
        self.djwarned = False
        self.sched_pending = False
        self.autostart = False
        self.spark_pct = 50         # scintillements : valeur de départ des ambiances et du hasard
        self.sleep_at = 0.0         # minuteur d'extinction (heure d'arrêt)
        self.kept = {}              # dernière vérification réussie de chaque guirlande
        self.dark = False           # sapin éteint (noir envoyé) sans rendre la main à la guirlande
        self.dark_slot = None
        self.force_on = False       # allumé à la main hors plage, jusqu'au prochain changement de plage
        self.force_slot = None
        self.nyear = False          # compte à rebours automatique le 31/12
        self.nyear_year = 0         # année du dernier compte à rebours joué
        self.nyear_end = 0.0        # fin du compte à rebours en cours
        self.nyear_was_live = True
        self.resume = {"list": False, "dj": False, "index": -1}
        self.auto_pending = True
        self.fails = {}
        self.sig = None
        self.import_ok = None
        self.remote = {"on": False, "pin": ""}
        self.tokens = []
        self.pin_fail = {}
        self.upd = {"state": "idle", "tag": "", "url": RELEASES}
        self.black_at = 0.0
        self.off_at = 0.0
        self.flip_y = self.flip_z = False
        self.busy = False
        self.status = "Appuie sur Chercher mes guirlandes."
        self.first_run = not os.path.exists(SAVE)
        self.welcomed = not self.first_run
        self.fps = FPS           # images par seconde envoyées (10 à 60)
        self.autoupd = True      # recherche automatique de mise à jour
        self.last_check = 0.0
        self.load()
        self.rebuild()
        self.stack = Stack(self.layers)
        self.colors = [BLACK] * self.geo.n
        if self.first_run:
            # premier lancement : un spectacle au hasard démarre tout seul
            favs, fmem = self.fav_view()
            self.playlist.items[:] = random_show(
                200, 1, None, None, {"spark": 20, "mood": 50, "trans": 50},
                favs, fmem, self.music_stars, [])
            self.playlist.items[:] = [
                it for it in self.playlist.items
                if not any(EFFECTS[l["effect"]][2] == "Musique"
                           for l in it["layers"])]
            self.show_name = "Spectacle au hasard"
            self.playlist.start()
            self.playing_list = True
            try:
                self.save()
            except Exception:
                pass

    # -- sauvegarde
    def load(self):
        try:
            with open(SAVE, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            return
        self.apply(d)

    def apply(self, d):
        try:
            for n, p in d.get("settings", d.get("memory", {})).items():
                if n in EFFECTS:
                    self.memory[n] = clean(dict(p, effect=n))
            if d.get("layers"):
                self.layers = [clean(p) for p in d["layers"]]
            elif d.get("name") in EFFECTS:
                self.layers = [copy_params(self.memory[d["name"]])]
            for it in d.get("items", []):
                old = it.pop("params", None)  # liste de la version précédente
                layers = it.get("layers") or [old]
                it["layers"] = [clean(p) for p in layers]
                self.playlist.items.append(it)
            for f in d.get("favorites", []):
                self.favorites.append({"name": f["name"],
                                       "star": bool(f.get("star")), "layers": [
                    clean(p) for p in f["layers"]]})
            for sh in d.get("shows", []):
                self.shows.append({"name": sh["name"], "items": [dict(
                    it, layers=[clean(p) for p in it["layers"]])
                    for it in sh["items"]]})
            self.stars = list(dict.fromkeys(migrate(n) for n in d.get("stars", []) if migrate(n) in EFFECTS))
            self.music_stars = list(dict.fromkeys(migrate(n) for n in d.get("music_stars", []) if migrate(n) in EFFECTS))
            m = d.get("music", {})
            pass
            self.music["gain"] = max(0, min(100, int(m.get("gain", 50))))
            AUDIO["gain"] = self.music["gain"]
            self.dj = dj_settings(d.get("dj"))
            self.autostart = bool(d.get("autostart"))
            self.nyear = bool(d.get("nyear"))
            try:
                self.spark_pct = max(0, min(100, int(d.get("spark_pct", 50))))
            except (TypeError, ValueError):
                self.spark_pct = 50
            if "welcomed" in d:
                self.welcomed = bool(d["welcomed"])
            if "autoupd" in d:
                self.autoupd = bool(d["autoupd"])
            try:
                self.fps = max(10, min(60, int(d.get("fps", FPS))))
            except (TypeError, ValueError):
                self.fps = FPS
            try:
                self.last_check = float(d.get("last_check", 0))
            except (TypeError, ValueError):
                pass
            rs = d.get("resume") if isinstance(d.get("resume"), dict) else {}
            self.resume = {"list": bool(rs.get("list")), "dj": bool(rs.get("dj")),
                           "index": int(rs.get("index", -1) or -1)}
            self.playlist.loop = d.get("loop", True)
            self.wanted = d.get("wanted") or [i for i in [d.get("ip")] if i]
            self.seen = d.get("seen", {})
            self.ranges = d.get("ranges", {})
            self.bright = d.get("bright", 100)
            self.night = max(1, min(100, int(d.get("night", 70))))
            self.djwarned = bool(d.get("djwarned"))
            if "remote" in d:
                rm = d.get("remote") or {}
                pin = str(rm.get("pin", ""))
                self.remote = {"on": bool(rm.get("on")) and len(pin) == 4 and pin.isdigit(),
                               "pin": pin if len(pin) == 4 and pin.isdigit() else ""}
                self.tokens = [t for t in d.get("tokens", []) if isinstance(t, str)][-10:]
            sc = d.get("schedule") or {}
            self.schedule = {"on": bool(sc.get("on")),
                             "slots": clean_slots(sc.get("slots"))}
            self.tzoff = d.get("tzoff")
            self.flip_y = False
            self.flip_z = d.get("flip_z", False)
        except (KeyError, ValueError, TypeError) as e:
            self.status = "Anciens réglages en partie illisibles : %s" % e

    def save(self):
        with self.lock:
            d = {k: getattr(self, k) for k in (
                "memory", "layers", "wanted", "seen", "ranges", "bright",
                "flip_y", "flip_z", "favorites", "shows",
                "stars", "music_stars", "music", "dj", "night", "schedule",
                "tzoff", "djwarned", "remote", "tokens", "autostart", "nyear", "spark_pct",
                "welcomed", "autoupd", "last_check", "fps")}
            d.update(items=self.playlist.items, loop=self.playlist.loop,
                     resume={"list": bool(self.playing_list),
                             "dj": bool(self.dj["on"]),
                             "index": self.playlist.index})
            try:
                with open(SAVE, "w", encoding="utf-8") as f:
                    json.dump(d, f, ensure_ascii=False)
            except OSError as e:
                self.status = "Réglages non enregistrés : %s" % e

    # -- guirlandes
    def active(self):
        return [ip for ip in self.wanted if ip in self.devices]

    def rebuild(self):
        """Réunit les LED de toutes les guirlandes dans un seul sapin."""
        with self.lock:
            ips = self.active()
            every = [c for ip in ips for c in self.coords_of[ip]]
            if not every:
                self.geo = Geometry(demo_coords(), self.flip_y, self.flip_z)
                return
            ys = [c.get("y", 0) for c in every]
            low, height = min(ys), (max(ys) - min(ys)) or 1
            merged = []
            for ip in ips:
                coords = self.coords_of[ip]
                bottom, top = self.ranges.get(ip, [0, 100])
                if (bottom, top) != (0, 100):
                    mine = [c.get("y", 0) for c in coords]
                    m0, span = min(mine), (max(mine) - min(mine)) or 1
                    coords = [dict(c, y=low + height * (
                        bottom + (c.get("y", 0) - m0) / span * (top - bottom)
                    ) / 100) for c in coords]
                merged += coords
            self.geo = Geometry(merged, self.flip_y, self.flip_z)

    def summary(self):
        ips = self.active()
        if not ips:
            self.status = "Aucune guirlande connectée."
            return
        total = sum(self.devices[ip].n for ip in ips)
        missing = len(self.wanted) - len(ips)
        self.status = "%d guirlande%s réunie%s : %d LED.%s" % (
            len(ips), "s" * (len(ips) > 1), "s" * (len(ips) > 1), total,
            " %d injoignable(s)." % missing if missing else "")

    def connect(self, ip):
        try:
            d = Twinkly(ip)
            source, coords = d.layout()
            if len(coords) < d.n:
                coords = demo_coords(max(2, d.n))
                source = "absent (à refaire dans l'appli Twinkly)"
            if self.live and ip in self.wanted:
                d.start()
        except Exception as e:
            self.status = "Connexion impossible à %s : %s" % (ip, e)
            return False
        with self.lock:
            self.devices[ip] = d
            self.coords_of[ip] = coords[:d.n]
            self.seen[ip] = "%s - %d LED - mappage %s" % (
                d.info.get("device_name", "Twinkly"), d.n, source.upper())
            self.rebuild()
        return True

    def add(self, ip):
        with self.lock:
            if ip not in self.wanted:
                self.wanted.append(ip)
        if self.connect(ip):
            self.summary()
        elif ip not in self.seen:
            self.wanted.remove(ip)
        self.save()

    def scan(self):
        if self.busy:
            return
        self.busy = True
        self.status = "Recherche en cours (jusqu'à 20 secondes)..."
        try:
            found = discover()
            for ip, _ in found:
                if ip not in self.wanted:
                    self.wanted.append(ip)
                self.connect(ip)
            if found:
                self.summary()
                self.save()
            else:
                self.status = "Aucune guirlande trouvée. Vérifie le Wi-Fi."
        except Exception as e:
            self.status = "Recherche impossible : %s" % e
        finally:
            self.busy = False

    def toggle(self, ip, on):
        """Met une guirlande dans le sapin, ou l'en retire."""
        if on:
            self.add(ip)
            return
        with self.lock:
            if ip in self.wanted:
                self.wanted.remove(ip)
            d = self.devices.get(ip)
            self.rebuild()
        if d and self.live:
            self.safely(d.stop)
        self.summary()
        self.save()

    def journal_path(self):
        return os.path.join(os.path.dirname(os.path.abspath(SAVE)),
                            "sapin_journal.txt")

    def life_path(self):
        return os.path.join(os.path.dirname(os.path.abspath(SAVE)), "sapin_vie.json")

    def log(self, text):
        """Ajoute une ligne datée au journal (gardé à 300 lignes)."""
        line = "%s  %s" % (time.strftime("%d/%m %H:%M"), text)
        try:
            path = self.journal_path()
            try:
                with open(path, encoding="utf-8") as f:
                    lines = f.read().splitlines()
            except OSError:
                lines = []
            lines = (lines + [line])[-300:]
            with open(path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        except OSError:
            pass

    def journal_text(self):
        try:
            with open(self.journal_path(), encoding="utf-8") as f:
                return f.read()
        except OSError:
            return ""

    def check_last_stop(self):
        """Au démarrage : l'appli précédente a-t-elle été coupée sans prévenir ?"""
        try:
            with open(self.life_path(), encoding="utf-8") as f:
                last = json.load(f)
            if not last.get("clean", True):
                when = time.strftime("%d/%m %H:%M", time.localtime(last["t"]))
                self.log("L'appli s'est arrêtée vers %s sans avoir été fermée "
                         "(coupée par Android ?)." % when)
        except (OSError, ValueError, KeyError, TypeError):
            pass
        self.log("Appli démarrée (version %s)." % VERSION)
        self.beat(False)

    def measure_ping(self):
        """Temps de réponse de chaque guirlande à une petite question."""
        out = []
        for ip in self.active():
            t = time.time()
            try:
                http_json(ip, "gestalt", timeout=3)
                out.append(round((time.time() - t) * 1000))
            except Exception:
                out.append(-1)
        self.pingms = out

    def beat(self, clean=False):
        try:
            with open(self.life_path(), "w", encoding="utf-8") as f:
                json.dump({"t": time.time(), "clean": clean}, f)
        except OSError:
            pass

    def note(self, text):
        """Journal affiché dans Termux pour comprendre les coupures."""
        now = time.monotonic()
        if now - getattr(self, "noted", -9) > 3:
            self.noted = now
            print(time.strftime("%H:%M:%S"), text, flush=True)

    def safely(self, work):
        try:
            work()
        except Exception as e:
            self.perf["neterr"] += 1
            self.status = "Guirlande injoignable : %s" % e
            self.note("RESEAU : guirlande injoignable (%s)" % e)

    def clock(self):
        """Minutes écoulées depuis minuit, à l'heure du téléphone."""
        if isinstance(self.tzoff, (int, float)):
            t = time.gmtime(time.time() - self.tzoff * 60)
        else:
            t = time.localtime()
        return t.tm_hour * 60 + t.tm_min

    def weekday(self):
        """0 = lundi … 6 = dimanche, à l'heure du téléphone."""
        if isinstance(self.tzoff, (int, float)):
            return time.gmtime(time.time() - self.tzoff * 60).tm_wday
        return time.localtime().tm_wday

    def sched_current(self):
        """(numéro, plage) en cours, ou (None, None)."""
        if not self.schedule["on"]:
            return None, None
        wk = self.weekday() * 1440 + self.clock()
        best = None
        for i, sl in enumerate(self.schedule["slots"]):
            a, b = minutes(sl["start"]), minutes(sl["end"])
            n = (b - a) % 1440
            if not n:
                continue
            for d in slot_days(sl):
                if (wk - (d * 1440 + a)) % 10080 < n:
                    # chevauchement : la plage la plus lumineuse gagne,
                    # à égalité la plus basse de la liste
                    light = self.night if sl["mode"] == "night" else self.bright
                    if best is None or light >= best[0]:
                        best = (light, i, sl)
                    break
        return (best[1], best[2]) if best else (None, None)

    def export(self, kind):
        with self.lock:
            d = {"sapin": "export", "version": VERSION}
            if kind == "fav":
                d["favorites"] = self.favorites
            elif kind == "list":
                d["items"] = self.playlist.items
            elif kind == "shows":
                d["shows"] = self.shows
            elif kind == "all":
                d = {k: getattr(self, k) for k in (
                    "memory", "layers", "wanted", "ranges", "bright", "flip_y",
                    "flip_z", "favorites", "shows", "stars", "music_stars",
                    "music", "dj", "night", "schedule", "autostart", "fps")}
                d.update(sapin="backup", version=VERSION,
                         items=self.playlist.items, loop=self.playlist.loop)
                d["dj"] = dict(self.dj, on=False)
            return json.loads(json.dumps(d))

    def import_data(self, d):
        """Ajoute les favoris et les listes d'un fichier exporté."""
        def item(it):
            layers = []
            for p in it["layers"][:3]:
                try:
                    layers.append(clean(dict(p)))
                except (KeyError, ValueError, TypeError):
                    continue
            if not layers:
                return None
            trans = it.get("transition")
            return {"layers": layers,
                    "duration": max(3.0, float(it.get("duration", 30))),
                    "transition": trans if trans in TRANSITIONS else TRANSITIONS[0],
                    "trans_time": max(.5, min(10.0, float(it.get("trans_time", 2))))}
        with self.lock:
            if isinstance(d, dict) and d.get("sapin") == "backup":
                self.restore(d)
                return
            if not isinstance(d, dict) or d.get("sapin") != "export":
                self.import_ok = False
                return
            try:
                for f in list(d.get("favorites", []))[:300]:
                    layers = []
                    for p in f["layers"][:3]:
                        try:
                            layers.append(clean(dict(p)))
                        except (KeyError, ValueError, TypeError):
                            continue
                    names = [p["effect"] for p in layers]
                    new = {"name": str(f["name"])[:60], "star": bool(f.get("star")),
                           "layers": layers}
                    if layers and not any(
                            x["name"] == new["name"]
                            and [p["effect"] for p in x["layers"]] == names
                            for x in self.favorites):
                        self.favorites.append(new)
                if d.get("items"):
                    items = [i for i in (item(it) for it in d["items"][:1000]) if i]
                    if items:
                        self.playlist.items[:] = items
                        self.playlist.stop()
                        self.playing_list = False
                for sh in list(d.get("shows", []))[:100]:
                    items = [i for i in (item(it) for it in sh["items"][:1000]) if i]
                    if items:
                        self.shows.append({"name": str(sh["name"])[:60],
                                           "items": items})
                self.import_ok = True
            except (KeyError, ValueError, TypeError, AttributeError):
                self.import_ok = False

    def restore(self, d):
        """Remplace tous les réglages par ceux d'une sauvegarde complète."""
        try:
            if not isinstance(d.get("layers", []), list):
                raise ValueError("layers")
            for p in d.get("layers", []):
                clean(dict(p))
            for it in d.get("items", []):
                [clean(dict(p)) for p in it["layers"]]
            keep = (self.remote, self.tokens, self.seen, self.tzoff,
                    self.djwarned)
            self.memory.clear()
            self.playlist.items[:] = []
            self.playlist.stop()
            self.favorites[:] = []
            self.shows[:] = []
            d = {k: v for k, v in d.items() if k not in ("remote", "tokens")}
            d.pop("resume", None)
            self.apply(d)
            self.remote, self.tokens, self.seen, self.tzoff, self.djwarned = keep
            self.playing_list = False
            self.preview = None
            self.stack = Stack(self.layers)
            self.sel = 0
            self.rebuild()
            self.save()
            self.import_ok = True
        except Exception:
            self.import_ok = False

    def check_update(self):
        try:
            req = urllib.request.Request(RELEASE_API, headers={
                "User-Agent": "SapinStudio", "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(req, timeout=10) as r:
                tag = str(json.load(r).get("tag_name", ""))
            def num(t):
                return tuple(int(x) for x in re.findall(r"\d+", t))
            if not num(tag):
                raise ValueError("pas de version")
            state = "new" if num(tag) > num(VERSION) else "ok"
            self.upd = {"state": state, "tag": tag, "url": RELEASES}
        except Exception:
            self.upd = {"state": "error", "tag": "", "url": RELEASES}

    def sched_apply(self, slot):
        """Au début d'une plage : lance la liste ou le mode DJ voulu.
        Hors plage : coupe le mode DJ (la liste reste en pause)."""
        with self.lock:
            if slot is None:
                self.dj["on"] = False
                return
            act = slot.get("act", "keep")
            if act == "dj":
                if not self.dj["on"]:
                    self.dj["on"] = True
                    self.playing_list = False
                    self.preview = None
                    self.djrun = DJ()
            elif act == "list" and self.playlist.items:
                self.dj["on"] = False
                self.preview = None
                if not self.playing_list:
                    if self.playlist.index < 0:
                        self.playlist.start()
                    self.playing_list = True

    def nyear_check(self):
        """31 décembre : à 23 h 59 min 50 s lance le compte à rebours pour
        qu'il finisse sur le feu d'artifice à minuit pile, même si le sapin
        est éteint ou hors plage horaire ; ensuite rend la main."""
        now = time.localtime()
        if self.nyear_end:
            if time.time() >= self.nyear_end:
                self.nyear_end = 0.0
                self.preview = None
                if not self.nyear_was_live:
                    self.set_live(False)
            return
        if (self.nyear_year != now.tm_year and now.tm_mon == 12
                and now.tm_mday == 31 and now.tm_hour == 23
                and now.tm_min == 59 and now.tm_sec >= 50):
            if not self.active():
                return
            t0 = now.tm_sec - 50 + (time.time() % 1)
            p = clean(default_params("Compte à rebours"))
            demo = Playlist()
            demo.loop = False
            demo.items = [{"layers": [p], "duration": 60,
                           "transition": "Aucune", "trans_time": 1}]
            demo.start()
            pl = Player(demo.current.layers[0])
            pl.name, pl.t = "Compte à rebours", t0 * p["speed"]
            demo.current.players = [pl]
            self.nyear_year = now.tm_year
            self.nyear_was_live = self.live
            self.preview, self.previewing = demo, -1
            self.playing_list = False
            self.dj["on"] = False
            if not self.live:
                self.set_live(True)
            self.nyear_end = time.time() + (14 - t0 * p["speed"]) / max(.1, p["speed"])

    def sched_off(self):
        """Vrai quand les plages sont actives et qu'aucune ne couvre l'heure."""
        if self.nyear_end:
            return False
        if self.force_on and self.sched_current()[0] == self.force_slot:
            return False
        return (self.schedule["on"] and bool(self.schedule["slots"])
                and self.sched_current()[1] is None)

    def sched_next(self):
        """(heure, jour) de début de la prochaine plage."""
        wk, best = self.weekday() * 1440 + self.clock(), None
        for sl in self.schedule["slots"]:
            a = minutes(sl["start"])
            for d in slot_days(sl):
                wait = (d * 1440 + a - wk) % 10080
                if wait and (best is None or wait < best[0]):
                    best = (wait, sl["start"], d)
        return (best[1], best[2]) if best else None

    def auto_resume(self):
        """Démarrage automatique : rallume ce qui jouait à la fermeture."""
        with self.lock:
            rs = self.resume
            if rs["dj"]:
                self.dj["on"] = True
                self.playing_list = False
                self.djrun = DJ()
            elif rs["list"] and self.playlist.items:
                idx = rs["index"]
                if not 0 <= idx < len(self.playlist.items):
                    idx = 0
                self.playlist.start(idx)
                self.playing_list = True
        self.set_live(True)

    def keep(self, ip):
        """Garde la guirlande en direct ; la retire après quelques échecs
        pour que la reconnexion automatique la reprenne toute seule."""
        d = self.devices.get(ip)
        if d is None:
            return
        try:
            d.start()
            self.fails[ip] = 0
            self.kept[ip] = time.monotonic()
        except Exception as e:
            self.perf["neterr"] += 1
            self.status = "Guirlande injoignable : %s" % e
            self.note("RESEAU : guirlande injoignable (%s)" % e)
            self.fails[ip] = self.fails.get(ip, 0) + 1
            if self.fails[ip] >= 3:
                self.fails[ip] = 0
                self.log("Guirlande %s injoignable : connexion perdue." % ip)
                with self.lock:
                    self.devices.pop(ip, None)
                    self.rebuild()
                self.summary()

    def power(self, on=None):
        """on=None : bascule. Allumé -> éteint pour de bon ; éteint -> allumé."""
        with self.lock:
            if on is None:
                on = not (self.live and not self.dark and not self.sched_off())
            if on:
                self.wake()
                if self.sched_off():     # hors plage : l'appui l'emporte jusqu'au changement de plage
                    self.force_on = True
                    self.force_slot = self.sched_current()[0]
                if not self.live:
                    self.set_live(True)
            else:
                self.blackout()

    def blackout(self):
        """Éteint vraiment le sapin : on envoie du noir et le moteur reste actif
        (sinon la guirlande reprendrait son propre effet). Les plages horaires
        peuvent le rallumer."""
        self.force_on = False
        if not self.live:
            self.set_live(True)
        self.dark = True
        self.dark_slot = self.sched_current()[0]
        self.off_at = time.time()
        for ip in self.active():
            self.safely(self.devices[ip].off)

    def wake(self):
        """Rallume après une extinction : la guirlande repasse en envoi direct."""
        if self.dark:
            self.dark = False
            self.kept.clear()       # on revérifie tout de suite après l'allumage
            if self.live:
                for ip in self.active():
                    self.safely(self.devices[ip].start)

    def set_live(self, on):
        if on and not self.active():
            self.status = "Connecte d'abord une guirlande."
            return
        self.dark = False
        self.kept.clear()
        self.live = on
        for ip in self.active():
            d = self.devices[ip]
            self.safely(d.start if on else d.stop)

    # -- boucles
    def fav_view(self):
        """Effets favoris (étoilés + enregistrés mis en favori) et leurs réglages."""
        names, memory = list(self.stars), dict(self.memory)
        for f in self.favorites:
            if f.get("star") and f["layers"]:
                first = f["layers"][0]
                if first["effect"] not in names:
                    names.append(first["effect"])
                memory[first["effect"]] = copy_params(first)
        return names, memory

    def now_names(self):
        """Effets actuellement affichés (pour la visionneuse)."""
        if self.preview and getattr(self.preview, "layers", None):
            layers = self.preview.layers
        elif self.dj["on"]:
            return [self.djrun.name] if self.djrun.name else []
        elif self.playing_list and 0 <= self.playlist.index < len(
                self.playlist.items):
            layers = self.playlist.items[self.playlist.index]["layers"]
        else:
            layers = self.layers
        return [p["effect"] for p in layers]

    def hear(self, a):
        """Niveaux envoyés par le micro (page Musique)."""
        def level(v):
            return max(0.0, min(1.0, float(v)))
        bands = [level(v) for v in a["bands"]][:8]
        bands += [0.0] * (8 - len(bands))
        AUDIO.update(on=True, stamp=time.time(), bands=bands,
                     bass=level(a["bass"]), mid=level(a["mid"]),
                     high=level(a["high"]))
        AUDIO["loud"] = level(a.get("loud", sum(bands) / 8))
        if a.get("beat"):
            AUDIO["kick"] = 1.0
            AUDIO["beats"] = (AUDIO["beats"] + [time.time()])[-12:]

    def step(self, dt):
        with self.lock:
            if self.sleep_at and time.time() >= self.sleep_at:
                self.sleep_at = 0.0
                self.preview = None
                self.blackout()
            if self.nyear or self.nyear_end:
                self.nyear_check()
            AUDIO["kick"] = max(0.0, AUDIO["kick"] - dt * 4)
            light = self.bright / 100
            _, slot = self.sched_current()
            if self.force_on and self.sched_current()[0] != self.force_slot:
                self.force_on = False   # une plage change : la programmation reprend
            if self.dark and self.sched_current()[0] != self.dark_slot:
                self.wake()             # une autre plage commence : on rallume
            if slot and slot["mode"] == "night" and not self.dark:
                light = self.night / 100
            elif self.sched_off() or self.dark:
                self.colors = [BLACK] * self.geo.n
                if self.dark and not self.sched_off() and self.live \
                        and time.time() - self.off_at > 60:
                    # ordre « off » répété chaque minute par sécurité
                    self.off_at = time.time()
                    for ip in self.active():
                        self.safely(self.devices[ip].off)
                if self.live and time.time() - self.black_at > .4:
                    self.black_at = time.time()
                    for ip in self.active():
                        d = self.devices[ip]
                        try:
                            d.send([BLACK] * d.n)
                        except OSError as e:
                            self.status = "Envoi impossible : %s" % e
                return
            if (hearing() and self.music["react"] != REACTS[0]
                    and not self.dj["on"]):
                m = listen(0)
                if "Luminosité" in self.music["react"]:
                    light *= .3 + .7 * max(m["kick"], m["bass"] * .6)
                if "vitesse" in self.music["react"]:
                    dt *= .5 + 1.6 * (m["bass"] * .6 + m["mid"] * .4)
            colors = None
            if self.preview:
                colors = self.preview.frame(self.geo, dt)
            elif self.dj["on"]:
                favs, fmem = self.fav_view()
                colors, mult = self.djrun.frame(self.geo, dt, self.dj,
                                                favs, fmem,
                                                self.music_stars)
                light *= mult
            elif self.playing_list:
                colors = self.playlist.frame(self.geo, dt)
                if colors is None:
                    self.playing_list = False
            if colors is None:
                colors = self.stack.frame(self.geo, dt)
            self.colors = colors
            if not self.live:
                return
            start = 0
            for ip in self.active():
                d = self.devices[ip]
                try:
                    d.send([dim(c, light)
                            for c in colors[start:start + d.n]])
                except OSError as e:
                    self.status = "Envoi impossible : %s" % e
                    self.note("RESEAU : envoi impossible (%s)" % e)
                start += d.n

    def run(self):
        last = window = time.time()
        frames, busy, worst = 0, 0.0, 0.0
        nxt = time.monotonic()
        while True:
            start = time.time()
            gap = start - last
            if gap > .5:
                self.perf["pauses"] += 1
            worst = max(worst, gap)
            if gap > 1:
                print(time.strftime("%H:%M:%S"),
                      "PAUSE : Android a arrêté le programme %.0f s" % gap,
                      flush=True)
            dt, last = max(0, min(.2, gap)), start
            self.step(dt)
            done = time.time()
            busy, frames = busy + done - start, frames + 1
            if done - window >= 2:     # mesure affichée dans l'onglet Guirlandes
                self.perf.update(fps=round(frames / (done - window), 1),
                                 calc=round(busy / frames * 1000, 1),
                                 worst=int(worst * 1000))
                window, frames, busy, worst = done, 0, 0.0, 0.0
            # cadence sur une horloge fixe : on vise l'heure exacte de l'image
            # suivante, sans dériver ; en retard, on enchaîne sans accumuler
            nxt += 1 / self.fps
            now = time.monotonic()
            if nxt < now - 1 / self.fps:
                nxt = now
            time.sleep(max(.001, nxt - now))

    def keepalive(self):
        count = 0
        while True:
            time.sleep(4)
            count += 1
            idx, _ = self.sched_current()
            _, slot = self.sched_current()
            if not self.schedule["on"]:
                self.sched_seen = -1
                self.sched_pending = False
            elif idx != self.sched_seen:
                self.sched_seen = idx
                if self.schedule["slots"]:
                    self.sched_apply(slot)
                    self.sched_pending = True
            if self.sched_pending:
                if self.live:
                    self.sched_pending = False
                elif self.active():
                    self.set_live(True)
                    self.sched_pending = False
            if self.auto_pending and self.autostart and not self.schedule["on"]:
                if self.live:
                    self.auto_pending = False
                elif self.active():
                    self.auto_pending = False
                    self.auto_resume()
            elif self.auto_pending and (self.schedule["on"] or not self.autostart):
                self.auto_pending = False
            if count % 15 == 0:
                self.beat(False)
            # recherche automatique : au lancement puis au plus une fois par jour
            if (self.autoupd and self.welcomed and count % 20 == 2
                    and time.time() - self.last_check > 20 * 3600
                    and self.upd["state"] != "checking"):
                self.last_check = time.time()
                self.save()
                threading.Thread(target=self.check_update, daemon=True).start()
            if self.live:
                # une fois par minute : chaque demande peut faire hésiter la
                # guirlande en pleine animation ; après un échec, on insiste
                for ip in self.active():
                    if (time.monotonic() - self.kept.get(ip, -1e9) >= 60
                            or self.fails.get(ip)):
                        self.keep(ip)
            sig = (self.live, bool(self.playing_list), bool(self.dj["on"]))
            if sig != self.sig:
                self.sig = sig
                self.save()
            missing = [i for i in list(self.wanted) if i not in self.devices]
            if missing and count % 5 == 0 and not self.busy:
                for ip in missing:
                    if self.connect(ip):
                        self.log("Guirlande %s reconnectée." % ip)
                        self.summary()

    # -- page web
    def state(self):
        with self.lock:
            return {
                "autostart": self.autostart, "nyear": self.nyear,
                "dark": self.dark,
                "lit": bool(self.live and not self.dark and not self.sched_off()),
                "spark_pct": self.spark_pct,
                "sleep_left": max(0, int(self.sleep_at - time.time())) if self.sleep_at else 0,
                "welcomed": self.welcomed, "autoupd": self.autoupd,
                "journal": self.journal_text(),
                "effects": {n: {"icon": v[1], "family": v[2], "sliders": v[3],
                                "direction": v[5] or n in ORIENT,
                                "orient": ORIENT[n][1] if n in ORIENT else None,
                                "origin": n in ORIGIN_EFFECTS,
                                "flow": n in FLOW_EFFECTS}
                            for n, v in EFFECTS.items()},
                "families": FAMILIES, "origins": ORIGINS, "flows": FLOWS, "stars": self.stars,
                "music_stars": self.music_stars,
                "directions": DIRECTIONS, "transitions": TRANSITIONS,
                "modes": MODES, "spark_styles": SPARK_STYLES, "spark_cmodes": SPARK_CMODES,
                "layers": self.layers, "sel": self.sel,
                "items": [{"names": [p["effect"] for p in i["layers"]],
                           "duration": i["duration"],
                           "transition": i["transition"],
                           "trans_time": i["trans_time"]}
                          for i in self.playlist.items],
                "favorites": [{"name": f["name"], "star": f.get("star", False),
                               "names": [p["effect"] for p in f["layers"]]}
                              for f in self.favorites],
                "previewing": self.previewing if self.preview else -1,
                "themes": dict(
                    [("Aucun thème", "🎲")]
                    + ([(FAV, "⭐")] if self.fav_view()[0] else [])
                    + ([(FAV_MUSIC, "🎵")] if self.music_stars else [])
                    + [(n, t["icon"]) for n, t in THEMES.items() if t]),
                "perf": dict(self.perf), "now": self.now_names(),
                "fps": self.fps, "pingms": self.pingms,
                "framerates": [(getattr(d, "info", None) or {}).get("frame_rate")
                               for d in self.devices.values()
                               if (getattr(d, "info", None) or {}).get("frame_rate")],
                "music": dict(self.music, reacts=REACTS, hearing=hearing()),
                "dj": dict(self.dj, now=self.djrun.name,
                           mode=self.djrun.mode,
                           level=int(self.djrun.score * 100),
                           bpm=int(self.djrun.bpm)),
                "shows": [{"name": sh["name"], "count": len(sh["items"]),
                           "seconds": sum(i["duration"] for i in sh["items"])}
                          for sh in self.shows],
                "loop": self.playlist.loop, "playing": self.playing_list,
                "index": self.playlist.index, "live": self.live,
                "bright": self.bright, "flip_y": self.flip_y,
                "djwarn": self.djwarned, "import_ok": self.import_ok, "version": VERSION, "upd": dict(self.upd),
                "remote": {"on": self.remote["on"], "pin": self.remote["pin"],
                           "url": "http://%s:%d" % (lan_ip(), (SERVER_PORT or PORT))},
                "sched": dict(self.schedule, night=self.night,
                              clock="%02d:%02d" % divmod(self.clock(), 60),
                              mode=((self.sched_current()[1] or {}).get("mode")
                                    or ("off" if self.sched_off() else "day")),
                              until=((self.sched_current()[1] or {}).get("end")
                                     or ((self.sched_next() or [None])[0]
                                         if self.sched_off() else None)),
                              until_day=((self.sched_next() or [0, None])[1]
                                         if self.sched_off() else None),
                              today=self.weekday()),
                "flip_z": self.flip_z, "status": self.status,
                "busy": self.busy,
                "lights": [{"ip": ip, "label": label,
                            "used": ip in self.wanted,
                            "online": ip in self.devices,
                            "range": self.ranges.get(ip, [0, 100])}
                           for ip, label in sorted(self.seen.items())]}

    def frame(self):
        with self.lock:
            g = self.geo
            return [[round(g.x[i], 3), round(g.y[i], 3), round(g.z[i], 3),
                     "#%02x%02x%02x" % tuple(int(18 + v * 237) for v in c)]
                    for i, c in enumerate(self.colors[:g.n])]

    def edit(self):
        """On modifie un effet : on quitte la liste de lecture."""
        self.playing_list = False
        self.preview = None

    def item(self, layers, a):
        """Un élément de liste de lecture."""
        kind = a.get("transition", "Fondu")
        return {"layers": [copy_params(p) for p in layers],
                "duration": max(3, min(3600, int(a.get("duration", 30)))),
                "transition": kind if kind in TRANSITIONS else "Fondu",
                "trans_time": max(.5, min(10, float(a.get("trans_time", 2))))}

    def show_transition(self, i):
        """Aperçu en boucle du passage vers l'élément i."""
        items = self.playlist.items
        before, after = items[i - 1], items[i]
        demo = Playlist()
        demo.items = [
            dict(before, duration=2, transition="Aucune"),
            dict(after, duration=after["trans_time"] + 2)]
        demo.start()
        self.preview, self.previewing = demo, i

    def action(self, a):
        kind = a["do"]
        if kind in ("list_next", "list_prev", "mood") and self.dark:
            self.wake()                 # un effet est demandé : on rallume
        if kind in ("list_next", "list_prev") and not self.playlist.items:
            a, kind = {"do": "mood", "name": "Aléatoire"}, "mood"
        slow = {"scan": lambda: self.scan(),
                "connect": lambda: self.add(a["ip"].strip()),
                "light": lambda: self.toggle(a["ip"], bool(a["on"])),
                "live": lambda: self.power(),
                "power": lambda: self.power(
                    bool(a["on"]) if a.get("on") is not None else None)}
        if kind in slow:
            if kind in ("live", "power"):
                slow[kind]()
            else:
                threading.Thread(target=slow[kind], daemon=True).start()
            return
        with self.lock:
            pl = self.playlist
            layers = self.layers
            if kind in ("play", "surprise", "show", "show_load", "fav_load",
                        "effect"):
                self.dj["on"] = False
            if kind == "effect" and a["name"] in EFFECTS:
                mode = layers[self.sel]["mode"]
                layers[self.sel] = dict(copy_params(self.memory[a["name"]]),
                                        mode=mode)
                self.edit()
            elif kind == "param":
                p = clean(dict(layers[self.sel], **{a["key"]: a["value"]}))
                layers[self.sel] = p
                self.memory[p["effect"]] = copy_params(p)
                self.edit()
            elif kind == "randomize":
                current = layers[self.sel]
                name = current["effect"]
                meta = EFFECTS[name]
                p = default_params(name)
                p["mode"] = current["mode"]
                p["speed"] = round(random.uniform(.5, 2.8), 1)
                p["colors"] = random.choice(PALETTES).split()
                harm = name not in KEEP_COLORS and random.random() < .66
                if harm:
                    p["colors"] = pick_harmony()
                if "count" in meta[3]:
                    p["count"] = random.randint(2, 10)
                if "size" in meta[3]:
                    p["size"] = random.randint(15, 90)
                if "taille" in meta[3]:
                    p["taille"] = random.randint(15, 85)
                if meta[5]:
                    p["direction"] = random.choice(DIRECTIONS)
                if name in ORIGIN_EFFECTS:
                    p["origin"] = random.choice(ORIGINS)
                p["rainbow"] = random.random() < .18 and not harm
                if name in KEEP_COLORS:
                    p["colors"], p["rainbow"] = list(meta[4]), False
                if name in ORIENT:
                    p["direction"] = random.choice(
                        CURTAIN_BOTH if name == "Rideau de scène"
                        else ORIENT[name][1])
                p["sparkle"] = random.choice([0, 0, 0, 15, 25, 40, 60])
                p["sparkle_color"] = random.choice(
                    ["#ffffff", "#ffd040", "#00c0ff", "#ff80c0"])
                p["bg_color"] = random.choice(BG_PASTEL)
                p["bg"] = random.choice([0, 0, 0, 45])
                nice_bg(p, keep=True)
                layers[self.sel] = clean(p)
                self.memory[name] = copy_params(layers[self.sel])
                self.edit()
            elif kind == "select":
                self.sel = max(0, min(len(layers) - 1, int(a["i"])))
                self.edit()
            elif kind == "layer_add" and len(layers) < 3:
                layers.append(copy_params(self.memory["Scintillements"]))
                self.sel = len(layers) - 1
                self.edit()
            elif kind == "layer_del" and len(layers) > 1:
                del layers[self.sel]
                self.sel = max(0, self.sel - 1)
                self.edit()
            elif kind == "set" and a["key"] in ("bright", "flip_y", "flip_z"):
                setattr(self, a["key"], a["value"])
                self.rebuild()
            elif kind == "sched":
                self.schedule = {"on": bool(a.get("on")),
                                 "slots": clean_slots(a.get("slots"))}
                self.night = max(1, min(100, int(a.get("night", self.night))))
                self.sched_seen = -1
            elif kind == "djwarned":
                self.djwarned = True
            elif kind == "import":
                self.import_data(a.get("data"))
            elif kind == "journal_clear":
                try:
                    os.remove(self.journal_path())
                except OSError:
                    pass
            elif kind == "welcome":
                self.welcomed = True
                if "autoupd" in a:
                    self.autoupd = bool(a["autoupd"])
            elif kind == "autoupd":
                self.autoupd = bool(a.get("on"))
            elif kind == "mood":
                name = a.get("name")
                if name == "DJ":
                    self.dj["on"] = True
                    self.playing_list = False
                    self.preview = None
                    self.djrun = DJ()
                elif name in MOODS:
                    self.dj["on"] = False
                    favs, fmem = self.fav_view()
                    try:
                        pct = int(a["spark"]) if a.get("spark") is not None else self.spark_pct
                    except (TypeError, ValueError):
                        pct = None
                    pl.items[:] = mood_items(name, favs, fmem, self.music_stars,
                                             pct)
                    pl.loop = True
                    self.show_name = "Ambiance : " + name
                    self.preview = None
                    pl.start()
                    self.playing_list = True
            elif kind == "ping":
                threading.Thread(target=self.measure_ping, daemon=True).start()
            elif kind == "fps":
                try:
                    self.fps = max(10, min(60, int(a.get("value", FPS))))
                except (TypeError, ValueError):
                    pass
            elif kind == "autostart":
                self.autostart = bool(a.get("on"))
            elif kind in ("spark", "spark_step"):
                try:
                    v = (int(a.get("value", self.spark_pct)) if kind == "spark"
                         else self.spark_pct + int(a.get("delta", 0)))
                except (TypeError, ValueError):
                    v = self.spark_pct
                self.spark_pct = max(0, min(100, round(v / 5) * 5))
            elif kind == "sleep":
                try:
                    mins = int(a.get("min", 0))
                except (TypeError, ValueError):
                    mins = 0
                self.sleep_at = time.time() + mins * 60 if 0 < mins <= 720 else 0.0
            elif kind == "nyear":
                self.nyear = bool(a.get("on"))
            elif kind == "remote":
                new = dict(self.remote)
                pin = str(a.get("pin", new["pin"]))
                if len(pin) == 4 and pin.isdigit():
                    if pin != new["pin"]:
                        self.tokens = []      # les autres appareils doivent retaper le code
                    new["pin"] = pin
                if "on" in a:
                    new["on"] = bool(a["on"])
                    if new["on"] and not new["pin"]:
                        new["pin"] = "%04d" % random.randrange(10000)
                if not new["on"]:
                    self.tokens = []
                self.remote = new
            elif kind == "upd":
                if self.upd["state"] != "checking":
                    self.upd = {"state": "checking", "tag": "", "url": RELEASES}
                    threading.Thread(target=self.check_update, daemon=True).start()
            elif kind == "tz":
                self.tzoff = int(a["offset"])
            elif kind == "range":
                bottom = max(0, min(90, int(a["bottom"])))
                top = max(bottom + 10, min(100, int(a["top"])))
                self.ranges[a["ip"]] = [bottom, top]
                self.rebuild()
            elif kind == "surprise":
                favs, fmem = self.fav_view()
                groups = chosen_groups(a.get("themes"))
                names = resolve_pool(a.get("pool"), groups, favs,
                                     self.music_stars)
                opts = read_options(a)
                base = random.choices(
                    names, [weight(n, opts["mood"]) for n in names])[0]
                layers[:] = random_layers(
                    max(1, min(3, int(a["layers"]))),
                    style_of(base, groups, favs, self.music_stars), base,
                    opts, favs, fmem, self.music_stars)
                with_sparkles(layers, opts["spark"], opts.get("mood", 50))
                self.sel = 0
                self.edit()
            elif kind == "show":
                number = max(1, min(1000, int(a["number"])))
                count = max(1, min(3, int(a["layers"])))
                seconds = (None if a.get("auto") else
                           max(3, min(600, int(a["duration"]))))
                favs, fmem = self.fav_view()
                pl.items[:] = random_show(
                    number, count, seconds, a.get("themes"),
                    read_options(a), favs, fmem, self.music_stars,
                    a.get("pool") or [])
                self.show_name = "Spectacle au hasard"
                self.preview = None
                pl.start()
                self.playing_list = True
            elif kind == "show_save" and pl.items:
                name = str(a["name"]).strip()[:40]
                if not name:
                    base = self.show_name or "Ma liste"
                    taken = {sh["name"] for sh in self.shows}
                    name, n = base, 2
                    while name in taken:
                        name, n = "%s %d" % (base, n), n + 1
                self.shows.append({"name": name, "items": json.loads(
                    json.dumps(pl.items))})
            elif kind == "show_load":
                saved = self.shows[int(a["i"])]
                pl.items[:] = json.loads(json.dumps(saved["items"]))
                self.show_name = saved["name"]
                self.preview = None
                pl.start()
                self.playing_list = True
            elif kind == "dj":
                if "themes" in a:
                    self.dj["themes"] = chosen_groups(a["themes"])
                if "g" in a:
                    keep = self.dj["on"]
                    self.dj = dict(dj_settings({"themes": self.dj["themes"],
                                                "g": a["g"]}), on=keep)
                if "on" in a:
                    self.dj["on"] = bool(a["on"])
                    if self.dj["on"]:
                        self.playing_list = False
                        self.preview = None
                        self.djrun = DJ()
            elif kind == "music":
                if a.get("react") in REACTS:
                    self.music["react"] = a["react"]
                if "gain" in a:
                    self.music["gain"] = max(0, min(100, int(a["gain"])))
                    AUDIO["gain"] = self.music["gain"]
            elif kind == "star" and a["name"] in EFFECTS:
                if a["name"] in self.stars:
                    self.stars.remove(a["name"])
                else:
                    self.stars.append(a["name"])
            elif kind == "music_star" and a["name"] in EFFECTS:
                if a["name"] in self.music_stars:
                    self.music_stars.remove(a["name"])
                else:
                    self.music_stars.append(a["name"])
            elif kind == "show_delete":
                del self.shows[int(a["i"])]
            elif kind == "fav_save":
                # on garde ce qu'on voit : l'effet de la liste si elle joue
                seen = (pl.current.layers
                        if self.playing_list and pl.current else layers)
                name = str(a["name"]).strip()[:40] or " + ".join(
                    p["effect"] for p in seen)
                self.favorites.append({"name": name, "layers": [
                    copy_params(p) for p in seen]})
            elif kind == "fav_star":
                f = self.favorites[int(a["i"])]
                f["star"] = not f.get("star", False)
            elif kind == "fav_load":
                layers[:] = [copy_params(p)
                             for p in self.favorites[int(a["i"])]["layers"]]
                self.sel = 0
                self.edit()
            elif kind == "fav_delete":
                del self.favorites[int(a["i"])]
            elif kind == "fav_add":
                pl.items.append(self.item(
                    self.favorites[int(a["i"])]["layers"], a))
            elif kind == "add":
                if len(pl.items) < 1000:
                    pl.items.append(self.item(layers, a))
            elif kind == "item":
                i = int(a["i"])
                pl.items[i] = self.item(pl.items[i]["layers"],
                                        dict(pl.items[i], **a["change"]))
                if self.preview:
                    self.show_transition(i)
            elif kind == "preview":
                self.playing_list = False
                self.show_transition(int(a["i"]))
            elif kind == "preview_stop":
                self.preview = None
            elif kind in ("up", "down", "delete"):
                self.preview = None
                i = int(a["i"])
                j = i + (1 if kind == "down" else -1)
                if kind == "delete":
                    del pl.items[i]
                    if self.playing_list:
                        pl.start()
                elif 0 <= j < len(pl.items):
                    pl.items[i], pl.items[j] = pl.items[j], pl.items[i]
            elif kind in ("list_next", "list_prev") and pl.items:
                self.preview = None
                here = pl.index if self.playing_list and pl.index >= 0 else (
                    -1 if kind == "list_next" else 0)
                pl._go((here + (1 if kind == "list_next" else -1))
                       % len(pl.items))
                self.playing_list = True
            elif kind == "item_fav":
                it = pl.items[int(a["i"])]
                self.favorites.append({"name": " + ".join(
                    p["effect"] for p in it["layers"])[:40], "layers": [
                    copy_params(p) for p in it["layers"]]})
            elif kind == "list_shuffle":
                self.preview = None
                random.shuffle(pl.items)
                if self.playing_list:
                    pl.start()
            elif kind == "list_duration":
                seconds = max(3, min(600, int(a["duration"])))
                for it in pl.items:
                    it["duration"] = seconds
                    it["trans_time"] = min(it["trans_time"], seconds / 2)
            elif kind == "list_transitions":
                for it in pl.items:
                    it["transition"] = random.choice(TRANSITIONS[:-1])
                    it["trans_time"] = min(random.choice((1, 1.5, 2, 3)),
                                           it["duration"] / 2)
            elif kind == "play" and pl.items:
                self.preview = None
                pl.start()
                self.playing_list = True
            elif kind == "stop_list":
                self.playing_list = False
                self.preview = None
            elif kind == "loop":
                pl.loop = bool(a["value"])
        if kind == "mood" and not self.live:
            self.set_live(True)
        self.save()


GIF_Z = (
    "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"
    "81IMy3ntml7p3PrCBGX5APPbrpENs0bmvJii9y7ztG2pI0CK84ahLXHTCoM4s3KhPsOsmAYHUvrGnqgesLhTz2rqr9vdpq1C"
    "h3/RGjfKHV4Y9TAv5+WN2tbZKpNOncJobZv8YosWDCBQvmC3x8G0O0iFnjbBMTm3XVG8OV/ZZjpoWHr7zpixpNSkyau2fHHy"
    "psyxYSsvMw3Fkz6fJTMJd7ccQulr+HBe5/vTbO065KG9WFSQHLbLUUXMpHTQdVtCRrxxoFOVbgLRlBqpH2NrmR9DR7h0TmU8"
    "r8ZJurrObVrThqR/hU1d5mT3IEe6NX5xy1uyr762uFDH359zj2yw8Fape0SpKDy538w5WFzlqVXiCy06dp0lwqwj9Gj2h2iB"
    "bqdrjjQxGA6hfISJtCG3sWHGbM/MGrtDYJY9FQPkqVlnjotTh2RBx3z7wYJtlQ/xwYPpOF/Y/EZhHPRm3aCHbSedt/Jz7c1H"
    "FufQCQb+SQgJRgHuwAPefoA95Q388aaDy9+PsC2M7eThTVmw+9D8vdow3Us+giUZeFCjv42wsGMXOvFOsOuFfzBvhwHS1rQo"
    "bCc7m7DJcTi+e2Ns9mDzu8zFLea5/eXC5nJuZ7m4rVzYUy7ZUC7sJs9tH7+db3fPP89ajS3O3X5jwY5qvxcEvV7a6qDba3c6"
    "ptUtv9lrNrJW7/jb7XYrbXVvb7vd6Bd3VFfcVJ0ndxQMHWrvNLcb/azdjV5rq7nrUru12Wy10nY3+1v+5qZpd38TLNbK2r3X"
    "6+z6GbWDRmd3yy9Suy2bw1emdgLZlTUbu9PtxRvYm8iymza7u9PrBJZJsJW6u9lzNrCbO41dP212q7PT7+5dG7mDaOySu9HO"
    "kbsPZnfb3dxr9IW+2u5Nv9nd3rbkbge+tMK029/b7Xa7DnO3Or3tPLkBH2n6Drk7m9udlcjtz+Io9p2Gbzd6UlLnaJ9N8+ON"
    "Iy64EJk1cFAvOFr/EF3rNbseXKkfNjqt5uam127jGWOOGUwkyk/XnJ53mn6r4/aco9LJGK235csckGm93e/0N51pvd1p+9mI"
    "Yax3/Xau540WGK33LowWjDrAK2Ud76LrbUcc+UhxJ0hru7nZ6Kbt3vJbrWY6Yv0gcCdId2/P3205I7atNHBGzG9s5ybIyiMW"
    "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"
    "48P+dndza+smClp3vnwq7bFfNjqbvb2mZN/qdzf7O/rlFk/uFb80inb6aaO7t6s1tfxt5udjp7HVm/+U0YuT7FMcMvUbDa0K"
    "Z87Sx15rc/7TaNyR1dx+utX3N23+ZrArj7v9drekwXF3IxhvdMNg6Hy/2dnsuPXxcbPTa27bx93FfXnepcaXkWGrtbWpZGj4"
    "u31fG7QT9Bu97blP4/SzHX/L9jto+K2mb5rUb3Z2i599Drd/Vt8OjsVq7lan1d/Rxz3f355v6uH5eDqg9ZN+jWPqja2mqYsn"
    "fU1BvT3TZyxHTfBPsQWiQaVNwJnEZkuphe+aW8XyGo2gra1BGXnDGfikGgNB0WjmiRAedsJZrLuIioJ/7giv14fB+GgKKzq8"
    "dWvNA0yoxtRX4ev62Lt7966n3xtnh33VrWPF7QY1ODncN43cm9TIfpp3nkzWvYgtipAceb/+tffm7YEX1Y0ARWIySYuNHC/K"
    "Z8+fP8qmJrWmuY0KWahJR7hI9kU1zGcAwYTNFZbn51gWx6Q9x3oH7Zyp3wtH+94e1sdf7uOI9Lp3iCVyHcUeUeJvwmsRneyj"
    "Hxg0LKpvGMs+sZOv01o0A1rzMwCL6ASRB6QGCt99dcgk2AP3kYpD2m8zhlmpo9/NQnrQoAKJ1Hy/nmqTVuqy0znT5axzLaek"
    "d+la5sQwW12+0zfj6dCepULN7dpuw3ZteX9SIWgknzvrlgxWq7F6j1KzToZL+pR1yfFGmfFSOSV94rBwuNI+SVesmrrVXs+0"
    "k000SERL+vpml5Dam04ek8KMkRLDZM1RJeVmh0ArUkXakFaXK5V/jJDt7WRiEtEeyngnV+q20NpSG/JBt5MLMsHyebqwQ0OG"
    "J2J2Vk1pd2ZstctJLVbAdmM9tQ3a8wPvVn3ITe+csrdS9VUjbWnZXlJt0emwWp/LK00NEooJJcBmY3H1xvc5V3/qHS2TRY2C"
    "LMpPWFvzko4bB1exYusAW1BvFamXjbB64YoVWsP1HSpcRlyVcx4cuGI1vbuUF4GRJ7L1xS1vRd5TV8VfVjFWpi6fU26dqzKY"
    "deXCjuC0NtJV2mDdvSUN2F00qduu+GwtqT9zVnHr0vir3mdmG9u83bhCIzLHYVXNqYmwqOrMq8A3jmfCHQSI2ZzvN+eVKsre"
    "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"
    "VdSqI6Jc2+FiO7bYcT6ptS7V8jq2sV31rS3z/DTz/GPm2QZ5NVJoCZpumGDvu8R71dxw1iBbxvhAUr3Yb3BJgJNzg52+yHzY"
    "31RnTzWFG6QjmTBnqq5xMnt1ifEpzQn7aPE/O5x2PbSBW1Vvt3Xs+I0d7Ne2Tr2XWeZt05UwxHZu2yo38EbTEvXz4g3bVBum"
    "gjmfc35lSb/CwgaC9dCg6bWb5txYs8qVvwiGtu2wWYyiihcPTd36fB7csA2a9/495L/ZWEhhuW8uXEqXQklLwhiVjXNPpy+i"
    "fHYEqZew+UDKTtiuQjFxhmSdZ6UJqYlH4cwRhz+8+AFxKVss8GhtqT8mZaqXHwLB0Z5QDhsVEEJe/CUZec9a59++6Aw5IwvF"
    "yzdZryiU5TMTgyLtwxtqksR9bc1DP/GKKax6R79nFMSQ3l5QvnObFQxPKt0ZMLSjdm9PkHCmMqEzMmlmE1dZDQ2ZrqlwxBRV"
    "ayppKQ7oF74NnbTITqTh55kYwzoN0LDqmfeoFBd/oevv7tNR+2IS9R4nSfu6siQ/E/Mgpikan7DCkFQSneGxYagUrdkUwooZ"
    "pdkEZ7wyQdrpSYPTSg4lhCpl33ItP4YUU3WTuTW6WLSvON8rEa239KNSDTjD/WLiC9OYZLn2ZNFutE4psweUhQvWQbQVRAhr"
    "YgBN6rTwllApP8ArZZmUNKjfoPIBB1mW3yxwIQr2PIkveD1QV9ZE+mAwmXAqrPPoBUw7ElgoTdocMafOQVMdyQzJWdrXbuTx"
    "Vs3PYN/wLC4ArZQLlxE8QfUB+eNS+yolJvdSJXCi0+ZCgGw9z4b2mMJjDAHuZ0pFmSmGUgdQN1IjHEmE/qVgM+R0H9eQaZuc"
    "71cDTZAdu7CUq4vHlUlBxE75v/iBta+lzWtqE6Gtr3MxtTk/ObK1nyG5thtJm+vPpf4c9SlS9lwye4N0U/8nqMf5beeE6OGY"
    "j+bucBr4M5WM7FwaOKcG6NU56tOSncRU7JzDA+07EbNLtk4zV4e2e3L9dojgvxXpBwnA3qqFlDdvA4G49V/eazmDvIzYb7Xb"
    "DDhVjgZoyow+XD2Bz0Baob6rn39EW2IDsviIOv1nQOmkMd98Ym7C6iijDDB4heshYj1Mt8hmnNXad4GqHYu9zKnug8NFhHZX"
    "EtBxM0KoS7fNCaGRNjEWqZ+CM3iL4rUy71SYZm8BCTKYhuQ8CctPM8TxP/7Lf3eFsC7yzwe0l5hHQByy2JqINEzeBV1qRKiY"
    "w4yfnGwhjPgO8krhLt7ST7ANaBHmQJ7sRoO/Nd1vTfnWst92tnKf8NKE/ijDqafjEt5xzBHcEaDprMY20tYGQJ0J81I+P1Aj"
    "N/n98NY/3GccJguFTvDRsVfXUixZHA+7m9jwWCnorNAZvINrpa177rNz0ETahfmQwItMd4YfIhofXvBvNkaQ2Xb29VTPoHDg"
    "gVjiwH1b+iCBadGK3FEkjzatJ8QeBy7aYMDV3UHCxmwQIQ0ycTzP2gg6XA/q7Ae5HNHX6YsZMspotkf3p3glm0bkL0eHFIj1"
    "Mj6PJKcEPZtCgZwiCTF3fhoRy32hKTHPtE1hrNV9L+V4PU26pYe6ngvV57GvJbOLc5f5QfBLnLvG7hJRD141VwU3DNnlmB3B"
    "blDeeIJzHSvEGtTAeua5uCfoAhUaFN3KmSv9Vswg6Y0aj2v8yJWU18qLmA3kzmP35Z/jMpeqMCyxTR06oaQIFO2ZPaOceB7e"
    "TDwrVjhI8MB4KcjbhpQgybicrzxCvMfIswO7hTomoXEQg+lWDyPm7Xsff520EUykVXoR10tHyEtKKSKHnNOURC3IKhPPeBL/"
    "1o82yBScR4Kqk+Tj/5zWS8/GSdQn5ijB19JkRlWHF7AL4uceGQmV3lAcyfPRdd2OP4OXFQ7WsR3LgGod01Gll9BwmjjuwMEZ"
    "0oYftp1LTJuikHQH8YxytVYIEqp1AAHa4TDqSVInZJ0ScEhio0qZXnEsllOfAno0o5DqqIm4FxpN5nTpYmGOpnw2YqzZ4XUk"
    "QK6YrIDltEW+QTLZbZaCONmwP1V6ZWm3lUQSUrEgwtH49wQq6NIyo9vjJaWGhnF1e9LuwoOw9Pf/RRfjq/EobpPM6u//ToRn"
    "OMb8zobk9kDAWx9ML0YElATIU05tSHELOdAMIp9JMBxxNoIlaz0TsIpySw7H36nmPaFZe4EVehs3w1kBCtSYW61duz4gFQCV"
    "ndGFqq5nohAiDjlei1cFAc5ErgZlmmFUdoJTIwOCZzTexv2szrtuJGVFKUhCOH/G9SUkNwsaa+AbNNdRwO3gmDtr+/HXeunV"
    "7JJCJ6gTXSs9/3Hj7fADeQrXsG/q4COqEWOXv/97vXQ8FKJCcY5YXZvijk8zmw0pRlCMlBa8Y5wv+T+VdXZy4a7qfgQGpJL5"
    "BDXSLbNDHgfJn1SE267AImEA/02dcsyqVKUu2IQMech5SijuxGY/t42QB7CG6XKO7i5pnVy6L0gQTJtHtrG0exOiS4No7Gx6"
    "L5MU4xa/WNau4dd7pOOjpa3QFZwkavAz3jPQWmMHuD3Ln9zkene5uwWAFGks8Clg5DjXeYJ4lxyEe3dRfdfEtCBCDy8mJBxj"
    "Sp1BUe3xGElR6yVFJmnpiaYLxTO28Zk6GHXKqVU/jdCU3Myg3tYVy+qIfF+06SLWz8c2BhwkUW/WhY5aIWtHYqkROVMAkaiq"
    "0Pk9MgrpTjnu+Arh8lEJlSthVQTnEsuF+SdsOtLiOAmLvm+C94dc6UZufu0iJB1PUBinK7Zh+5lbj7NRemHGQiPwEGzsyElH"
    "9iqo56c00ufYTJVgI40pA7Lv3qtP1Fwnw0CSqxtOzKJyMqTngZwMKPUl8jGIvZjQh2CGgtXMrr2MBUaxnclX4CTmMlkRQtbZ"
    "9F1hw59/7rE6yXuks6DD/i5MMS3TovArnGTo0Vf0EzSSfG/BDjz6f1aHVcc="
)
GIF_SHIM = '<a href="/" id="backtab" style="position:fixed;z-index:99999;left:4px;top:50%;transform:translateY(-50%);writing-mode:vertical-rl;padding:16px 7px;background:#101427;color:#ffb454;border:1px solid #272e4c;border-radius:12px;font:600 13px DM Sans,system-ui,sans-serif;letter-spacing:.04em;text-decoration:none;box-shadow:0 2px 10px #0007;opacity:.92">\u2190 Sapin Studio</a>\n<script>\n(function(){\n  if(!window.AndroidSave)return;\n  function save(href,name){\n    fetch(href).then(function(r){return r.blob();}).then(function(b){\n      var fr=new FileReader();\n      fr.onload=function(){AndroidSave.saveB64(name||\'fichier\',b.type||\'application/octet-stream\',String(fr.result).split(\',\')[1]);};\n      fr.readAsDataURL(b);});\n  }\n  var oc=HTMLAnchorElement.prototype.click;\n  HTMLAnchorElement.prototype.click=function(){\n    if(this.hasAttribute(\'download\')&&/^(blob|data):/.test(this.href)){save(this.href,this.download);return;}\n    return oc.call(this);};\n  document.addEventListener(\'click\',function(e){\n    var a=e.target.closest&&e.target.closest(\'a[download]\');\n    if(a&&/^(blob|data):/.test(a.href)){e.preventDefault();save(a.href,a.download);}},true);\n})();\n</script>'


GIF_FONTS = {
    "dm": (
        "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"
        "/PTL77+6eG96ALgB/4WwBI0AAAAAFAAvADsARwBTAF8AawB3AJsA0gEAAQwBLwFaAXABfAGIAZQBoAG0AeoCBAIQAhsCJgIxAjwC"
        "WwJ2AoUCkQKtAsQC0AMCAw4DGgMmAzIDbAN4A7sD3gQCBDwEZwSwBMEE5QTxBP0FCQUVBSkFRwVjBXkFhQWbBdQGGQYlBjEGPQZJ"
        "BlUGYAbKBwIHMwc/B3cHvAf0CAAIDAgYCCQIQQixCNUI8Qj9CQgJEwkeCSkJNAlbCXUJgQmNCccJ6wn3CikKNQpBCk0KWQqSCp4K"
        "+wszC2oLowu+DAQMUgxyDJcMowyvDLsMxwzaDPgNEg0pDTUNQQ1XDY4Nmg2mDbINvg3KDdYOPA6MDq0OuQ7FDtEO3Q8XDyMPLw9h"
        "D20Pnw/REAMQExBBEIcQoxDcEScRORGHEdMR6hIaEjUSbRKlEq4StxLAEskS0RLZEuES6RL3EwYTFRMlEzYTXxOcE7UTtRO1E8sT"
        "2BPkE/AUABQdFDoUdhSzFMkU5RUHFSkVNxVEFVwVaBVwFX0VihWWFbcV1xYcFmAWcRaCFo8Woha1FsgW1RbiFvwXFBcnFzQXTBdX"
        "F4AXjRelF64X9Bg7GLIZChknGaAZ+RpKGnYagxqXGtQbIhtxG60b1hvpG/YcDxw7HE4cXhxuHIccrxy+HNIc9x1dHXcdjR2nHb8d"
        "2B3vHgoeIh5IHmoemR7HHvYfJR9VH4Qfsx/hIBggTyB0IIogmCCmILUg2yD/IR8hRCFSIWAhbyGVIbkh2SH+IgYiFCIgIkAAAHic"
        "rXsJeBvV1ei9d2IrxI4cRZZHki1Lo7E12rfRaGRJXiVLsmTHi2THtpw4iRPixCFAgBKaBELDUigUyqMFyk4KpaUUym/g/a15LaVt"
        "0te+Av0L3VJoXynQAi2l+dJC0Oj/7sxIlu2kab/3ks9azsycc89yz3aPAAIDAMDX0AIggAIAVkWpWikVNQA/JzwNq4TTaKEQb0Np"
        "gIARAHQALQAFqAGAhSykCR/B8xRphGgCwsmfvdqshe1a/ADKFh6fj8dBsSg9RdyLLAACABSwAbwGFuHXleEk+H4FfK4Mrwf/B5wJ"
        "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"
        "l4Hs2we475geTBt5rUwsryZePVe7ZqJe1JvrGthC6FzeyCle7N+XMYQRBB+2Kr7UTENpGA2nETSSRtHx1E4djGpOlXfGvYQ4OTvu"
        "JSTIoch9SKTTuMyTbB3yGC3b6O6pqSU30y20VGpRhho5PU71+S5E7oMVI9nKGRjbcLVXCdIVeQWJ1ACHNEbeQoLciWxDIvVFnrT5"
        "qsigcrtcx0zslquRK9UTmMiV2EtL5X3fKeo5J7LcTzhdEbUv3PEzK+sImFNV8nVkEExwSFOkajW7IrNV39Z9LNk8lmy2akc5+jnK"
        "0c9Rjn6OcvRzlKOfoxz9HOXopzRyraozkWvVU8yIMlTI65FOHOTcSqaPMLZXLe9EqnFwa6QTtVLOtvXvEY+qcsN7qfI8EHFKPZWL"
        "dKqncpFOdEh95LMYC4ecjGhTvbsIlTvKWbwaGXQ2zaRzaBadS+fR+XQZzabLaQ5dQVfRXLqG5kk3TuEZ9q7yOWUr3S3tEW3qPhLx"
        "kephRHyEUjnpfVNdh4g21EhXxJs4jXERb+IM/Uo+NVbAzPv3JGjyevgV6NRAjdREPagn9ZJt4b2wSVWED5LlZtgtpNBUOp066Qya"
        "RtPpLLke3osMOptm0jk0i86l8+h8uoxm0+U0h66gq2guXUPXybUIH+QzvZUWSgmfN3wY3ovd0hV+xf2Us1iqtCiUyHktGv9bvg7f"
        "iSMsB9WyN+wWamVfhAUdcjb8CjqlNfyK6g2wrqvavw7eSAw7Ah9uyZf6cYo/HUqH0eE0gI6gZi4/kmkLtdJAJOvPYxQm6i8hiFNc"
        "ffBgph+iIXQ0HUPH0lBuM4yG0wgaScfJVX07opgeTydwrYnUzikPM+1g2ZrKnmMcDGGfIgEjw1qQSKdxyWQ5G/YGUmgqnU6ddAZN"
        "o+l0ljSFNiCDzqaZdA7NonPpPDqfLpQP9SIsls/0N7GU/pY+QZdxmWy6nObQFXQVzaVr6FqutY7Hn88pW+k21p+d0h7WgkKpCmvB"
        "Li6zW66FtajnfWHPqacKYS3qyZReghI5o6texDV9PyrkJf3Ngaf5Kn1EToSpMdvXYU+gWl7k8/0/hX2K9+W90As4Tk/QWlkX1oLT"
        "8pewFpyhzVyyhXbIvrCr7udZH/G6fEx7pD7sU/RyC37uyJw321KNPXSN9y2wbQdLqytirKanwkf6x06BLzXTUBpGw2kEjaRRdDy1"
        "U4f8H20TpvKM46R+7BQksGVNpNO4zCy5OcYfGXQ2zaRzaBadS+fR+XQZzabLaQ5dQVfRXLqG5tOtdJtcGxuq6vaY26oNHBuNPdI+"
        "NlTdkQCUyB3PNpRKtfYsDiJxrNEdha+RzWOn4H2mj9MTrp42xo8NxWk4xhpxhp6Vt8dOQQPPsZHpc0x/IK+PuY0LtJVT2ulF2ut6"
        "N4N930D2EyLhI82eC+BLzTSUhtFwGkEjaRQdT+3UwbyPYbswicbSyXSKO4ZTOnof4ngUd18ftYUl8EI3tnE72+Xs6E0opLukefRz"
        "2C0HR+9DkXSOnoc9nLKX6xZLI3pRIq24iVL5I27jsDSO3ocq2Tf6DdTI46PfQCf3bnb3iVx68OxV/ygRmnSGLIBODdRITdSDelIf"
        "qQ6phC8101AaRsNpBI2kUXQ8tdNpNFlaQ7YghabS6dRJZ9A0mk5n0Qw6m2bSOTSLzqXz6Hy6jGbT5TSHrqCraC5dQ9e5e279IZXI"
        "55StdJu0h7yGQrqbpWcPp++VrpAtKlqgLUGpnNWeUCOtkNfc+e3j7rOqvuxo+EjXQ2b4UjMNpWE0nEbQSBpFx1M7nUZnse3JoLNp"
        "Jp1Ds+hcOo/Op8toNl1Oc+gKuorm0jU0n26l6v22+uBd0KmBGqmJelBP6iXVwbvgcI+zXT3Gf4ywK+hB6Qpegkr3U5/DcifYCzXy"
        "N9s38IKNPetCluxd0mX7TI2+gyegRE4iFkfkb7bPUM1+Q4f8JTgQo9iOqvVqbKtRKJdt6ulzq+2Q+92FEnkfsaiW/2G7gg6u1yln"
        "bYcQ6H5GWCTtNhXzt3GPhXLa9pz7PlPEO22JNCPS/RbDCF5J9XygDZEDTxKbDaHq3SnYB1qvd2xZ8OMIM5Dtu3HgrFxvQr1vC0cH"
        "9xcFTT4I8oJODdRITdSDelIvtgsOqbclDbTzrUHfIl7qcRMJ8hdbFBLpRum3JWETy/JmuoVuFwn6Fjvkki1p4A0ztWSRvBd0AXuk"
        "2zYFxdKL2+r5Im6riAev1oc2HxX3AAaekqop38VAGhgDcT2BqLJF4QNptEXhAv2cfsG1vnI/WfLk2E3lSzh85E6QH3ypmYbSMBpO"
        "I2gkjaLjqZ06pDnID1PlbJDKj64gVd5OBKnyppzGZfLkDi5iI9Ob6Ga6hRbKN6Ms6u4UFOd+ulosd6Deh/tGX4TDPOoquYhu9fw/"
        "yA8NchvdOEc/kPOj3sIFepFTvpLr6lx4lsNYNn0Zl9NQhJGjUlmXLo3KhE4N1EhN1IN6UoecHBWnoiyjMtU9fZR6pvDOKD8k0iI5"
        "g071hpCmYpFNamsokpOBF1EtjYEXUUMDoElPoIo8KQ3USE3Ug3pSLzmDDe772FSpCqxDnDRjI+KlHflI4PREukn6A9tUnD+wTcX5"
        "A9UIpzPwKfjyjA3uqMtwPuHeLt3wV/P5boGNc4ax71PEvC2Wr2FX54FY91uYle7SdDLQjg6pDkyFhSN4f7anRhTLNwhSsS6MQZ37"
        "mZ5yGEuVD8fO+gi+AT7i8shARGAs/ks/VvuDriG9li3f+/cfBtJ3rBXSb71y3/WbrRUPuk+u12DdwP83Wo8PTPvEWjaQvmz55kfX"
        "a7Q2sJb/2LyP/7GtBz6eNsvzd/27z3JjIN1jeYn19X7r/yAfLNt/1n7vcS4/uZ7Kh584prs/1gL52MKaoNb7br/yn4PO87DVVS9U"
        "+qj7/+3WBjloKXEtb3lNWqzv3ve4TljL1DbkT5b97v36q2kPdG5fWOru+vctV1kZ+PdNy5kH2d4v+Xz/GB54/YYfmdb10/nwXX0b"
        "vKyqh9+f/4P1HqgsuNfpsVTKMcubuEc5VL0YXs+rg8qDSu+wlkmVlWf4Y+c5sP5566MD5enFQdMPDzqf/7DUqTbgu2ksbx9bKu9a"
        "RpXXNnf66KA8OmltkL9ZL/CY1DLvWY7Kf7M2yF+/VxfH3T/fpcnyHlx5/rPaMrlmveus77pWZ11peefByvxP7nPQ9RlcBn6qff7R"
        "bd2jrMhZS51qg6XRfS36rVdUXfvu2n9/n+paDUxT1611UD6wDbBekaOW8w96fD/9sbTdb67ctHT++vsc2PdH/++2/WAf6bm7jEnf"
        "3fc/uWE99U9t330PlM/u3+bfc/1ey+cDaXcdkU5r/gNto9xyS/UF5JBV57/rrVekweolB1XZs/rD3QYNlMkqa4OctpoHppdbg9Q+"
        "WT7PWsuk1NogFdYxD34uD7rG/5/PwH385N11cSDdYI386a3c3W8cvP5d03utsf/Uwf4KH+mzJvxT63/5I9Pu25pYU3+w/E3rzH/m"
        "GH6djzXrv/oIfupz/3z9lfZx1boIrmvywo/OH3Sv5v3sB/dL66s/e1/X7lEvrt57HudXWh8d6Bd893/Vfx+0xs/NK7lHD0U+tC6V"
        "VmuO3LCuHpj2vXO9a3+3rBsG2g720awbv38/eZDjGlj+u23+SHup+mWD+3Fw3w/udU4/WH9wn/AXjTp/6mMt+DW2IpddZVG+sb58"
        "n33tHFj+mnXv9+b97DJ5z2O4x7j8547Fvn/d5c+/bJz/qx5D3i/pU1sPPMjSvzSecd9tHrMeUrEJOeXqR8k163H50npK9Y/vWu67"
        "ulM/qH+v+i0nrBe+q0+q3Mtz1ou/VvmXtx98/PDAn3/8BQAf/gUAM4Lgi2BEIgBRiMJDeBhx/OVKEqKQjNmYiDmYj3gsxCIk4zE8"
        "jlQsxQo4sQqrkYm1WId5eBJPYgE2YiMWYhOewSL+ZYBHsB3b8S+oQAUeRSUq8a84hmNYgvdxAo+hAQ1YinNowm/5FwCWoR0XsRIf"
        "4WPk4lN8itXoRS/WQMcUHrcJPvCFF/wwBDqji6MQzO9DCIE3QhEJnWeiu/+KQTSi1fvUcCAAMZgCI6ZiKsIQhzgMQQIS4YMkJGEE"
        "kpEGD6QjHRpmYiYMmIUM+GM2ZmMoc0HDQizESCzCInjiMTyG0Xgcj2MoluIJeGIZVsCAVVgFA3Kh3rj7HVbDgLVYCwvWYR2GMaes"
        "zKnh2IQt8MUzeAaBzC+NOfUQc+oh5pSNOWVmToXiHM4hFE1oQgg+wAWMQTNaYEMrWjGWfz1hLC7iIsKZd37MOzN09VtreMKLXwu8"
        "1S/WmY8G9XYoNPirXwozNw0YiSBoCMZYaMxNA6IwHgb+ZQgNdthhYM5qg3J2GHPWxJx96K6cnYZpMCAZ6TAyT70xC/OhMx8DmI/e"
        "+A1+g9FYjMXwYPnyZm56MDd1rEIudKxhGVD56MF89Gc+jsAGPAVP5ubQQblpRj7yoTNPdfwRf0QIc9bKnLUyZ0cyZ4czNwNxHucx"
        "inlqY56OZJ4GM0+DmadjWCq1QTk7HF/hK9Yf1y90XL9N8eF7ACM5xcT0cMa/fTjFwN/puyLmHq6/I8G0L9f1YNqTGvm+rs5f2Lt+"
        "q+DLX1RrXAu8PZq4zSF8V07nFvw4xXU8Rk7x5JKurRmo65dnYFxd4zIG7sXACD1cf9GAy3hzy57cu4FLuo5zCDVyyzqXcW3TdQze"
        "XN71S0zXUwFvLmngkiaehSsHXO8tu9578+a6JqZNXNL11qZrriuXDAX4v+3ARXUAeJyNlVtslFUQx39zdvfb7bb0sm2REEo2hEhC"
        "GrNKRaMVqeWShkIvaXxYadamxIZetrVfUYKKiloRpBYaDTdRESMqNjH6oEZjH/bJKw8q2BLik+HREB+415zpR/kWdtGHM998M/+Z"
        "M5dzziBAlH9MFLNqTWMbxb0dQ2li7AJqiNQlV8cZr69ri7OxvrUtzvi6umSc8fVNjXGGW5vWxxlus9rxttZ1ccZhepoyQAgQJIRD"
        "AVEKKWIOxZRQShkxyhUXU5zxcJHbIMuykP/XYzgPsqKjo3eIbZ2W7ujs7Btgp9KRTen+Pt56YrCjk8O9m7s6ONrb39nLcaXj6S19"
        "g3zRP7gpzdeum7ibCddN3MP3rptYxq+um6jhrOsm7uWc6yaWc951E/dxxXUT94vjbhlwpRQwGqFdxV6sVmY8eYHSqNI5XhUtDSqN"
        "KC3EQShRN5YrBRHlykCMcjGQgHLlIEHlKkBCylWCOMrNBQmr1zB3kOCsrJJu2S4T8qfBFJsFpsYMmC/NZMA4g84x5xvnpHMuTLgi"
        "/ICXRQRDG0vYwwgP8gzP8hzbeZ4XeJEdPMoIL/EyrzDMq+zkNXZxmLf5jgl+43f+YFKMBCQoIXEkLBEpkKgUIixBWEQ1D7GCh1lJ"
        "HY9QTxMtpEjTzwBPMshTPM1W3mQ/n/E5P/Ajv3CSC1zkEpe5wlWuMS22PgEvWqGRMBXMZzHVLGclazBsYw9BDnCEo3xMgHd4n08I"
        "cpB3OcYJghziPT7gUwynmMJwmjNatVpG2cs+xviJn70uRrSHhhjztMO7eR3DBlqUJmcrZ7sWQhBacG6yvFMtqxQd1DPyFUKV2jpZ"
        "shl/odkzYrs/8w3ymIexqFz6hbP6Kl9Ui5jv+6tQ/I2IizEIo4yBz2c1hihxjCKOE+BbxvhQv3t1r488mc1rlH2asbVZTEDtxbu9"
        "UKQYoVY1dvcFsxorf4P93t1ZRMp3DosJ6jm0y+5oM6klRVAjtGu+h3QoYjeGFu1MUiuw4UY2gcdtZIEiKljKRkaY4LwslmbZKkck"
        "I3+ZiFlqGk3ajJoTJmMmzd8SZR7ddJNiiAxJGthAHxm6aaGJZo+3Z7edtTSQlECWRTspuumjmQwN1NKTw6Igr8UQDTktQlkWPaq7"
        "/R7hvBb59iik0meRposMa/Wv/RZskHIfNn9tHGI+XD5vkSyUv+Z+FJT+R2cuZiFydWI6L+J6VS5nIXJV+mpehOdDTBZippLZudip"
        "kK/WlyjMWdsrRHPU8lqW9HpVLhC5yb+9K3dxhnLSpOijgQyrSZKiR/ms+Jgi5sOl6KLh1r7pza1ls+/mziUyOxNOcdrOBdVcf9Xt"
        "22pfdv87tMJ7I+pnJ+qMfJne5qYsWaVi0wzehI3phJ2ZIn55ifqo9kVYSogDHOSQzi8hpG/YmM6eG6iFFDHFmZwzzc54mwdcEMH8"
        "C6dWdJgAAHiclVZ7cFTVGf/OfX333t1kEwkUaJGXEmprlQgOrYJatHRsqbVjbWu1th071c50ptOpYzvtjHkJWrHa+mgRVChYVETT"
        "gqiIJooQSDZLAiQkJEoSH3kQssnu3XvvOfecezq7m4VQ6B+e39y9v3O+5z3f2XMOEMi2MgDrK1Bo2bGfwjQAGAQgBgBZCEC+DUDu"
        "BCB/ACDrAcibAOQ4gGICKLcAKGsBlN0ASgpAvR1AXQuAGwAwAWDOBDCvATDvADA3ggIRgDlw7US4LLsWJrcGSE3ik3t5zaxFYTTP"
        "s728n/x4gZ/p5W0LsXK/GmQfAgqooPWPbvvjSOrE0hF3eOGIO1wBek6ak4GR3HEP9zq+Sv2eRVHa++VMSO2xnL1esAd9JJnNJ5Go"
        "AHBbr5OFuSSgTfgx4OHhpxeBAgpoORMFDPkr6Ou6Uv4OGrorQAEABCg4BAOsS72uJZo6cE2q/oeI7bnSmKdDGoBggt0h0qVcBnZO"
        "ap1JqCCXwcA8yaUkuQB2Lqv/URl5x6+7lRWzYs1/jjbfGJiydCg3A+dqW2B/utXbcq8/PeNYQbPac6mvZhyDv+c33MwV5hu8ke77"
        "Vp7FacN3A4VSBPU8vsysr6E3+ZGVTKh09qnt7rO/5osWZ5JhnPdfaHyu6DA7T8aYt+MJcWAFc7kbFQdZ8zLBBIudE8UoaGe6x7b+"
        "5otG+alx1ubsus0y5jlt5VFyskzjxqAK5mm7ybNigZ3+ZNc9qRnulGQ6PfTaPamZqZJk0m9tv5zFghKX+Uffvcm1HTMlWcO7q1w1"
        "JVN2kGha4REndKwcUxzpWMGhzsVU94ibLTkBO7dyyMSamIgENao38lJEmyKGcnSbrV0ghuB2gOy/5ZyKWWB3vizr7nIi4+aY/PAN"
        "95W7GXNdv+zj94OOpQIFcueTnezAN7nKCNU/3eptvtefkSGONRDniau5FZg0HHqeNa/gsbCUjQ4N8d6LwtvkxeWZU3W8/jt0CivL"
        "jCV34HCEipTrzB4b9Nb9ybtEXJ5qHRv0n7kvT8frj23/2ryl85c7A+l0snNJtDRaOjzs9PFtv3CnezNG3cxHwQt3e+XB3FOO28ga"
        "vsd0qmVCN8575pGYLEqG3tsscWWoczWwvHhy4yr9S/olPvN6s2YlmeLx0Bv2dt8kppMv0F6/KbP+fmp5hqP6bbL1ahqjMZf6Pokv"
        "9aOundZpsx9fJiMyEjL6MWtbJsrI9OAj1qA0rchXhzUUE3eC7pUty2nEt13K9rP6m5lBdVcyxhpX8iiP0nTwlty/MlfKSLCXdC9g"
        "mkdcKzjzFUEL/3CujMqooEGL6J8ti2SRoEHC3/L7ibr3ke6FDH3dI8GonooEBtU8hb9lz0/IDe4HooLH/fe+HtrcDHTek9pTrl+G"
        "80uFEN7uH3PlcCc9Eu5JPX8fl37ApoUHwu7r/dAsZvPCQ3zfLW44JlgmbOOtV3OVCmqFR+me68LAz3hTww55+Mp84PCDoOkqISil"
        "RWGvW3dXEHrMLwk9p/V6UqyVKmOh57RdT4q0EmUsDOmuHzHmpL1ZoUwfukGJ6RcoyVA6rTfkdJMhYfHruKCS0TNUky204eaAeS6d"
        "Kju0gIuIMAST3clN9wsW+DIq+5ydt8pSWRpIpYl2XiH9wAlL1Q7WdpVAYYRMi8Z33iRulCUio0UP7V3Obwgj3NGibc2L+DfCKHeM"
        "ev3ELFrsRtLESChHK3zTNRzDSBgfT6F2xnBMI4EflfkRB9NoHAuaF4clIhYI41jQvji0hBkI80jQfoUwhRmEZidvr+AmN7mMNHoH"
        "F6o6KRNWJB32lAsj0AK1aK/72g/CTeON/pziPqfzCsPSzYDGeuXgXGFKi7EYMXFIXMhUppb0+K/fEZgMM+EFffSNn1DuUq94Wk+4"
        "+9b8OpvVLPpni5MkhsEcT+leSDWXuMYcqg9Mp0omdO2Li8KeBfnAC4qVk1O5wTRKFsRoy/fp8dQR/dLyy/av/61YKYu4k9sP/89+"
        "0N9tHL/IjTp2Ci4E3rCKFtGky3InXGTSjjPJAh7sfcx5yrdczATwUH//2JM8xmPeONSq8uSLJKqXiUF4EE+O1oaz+OczQe40s8/x"
        "lfW0XQ6cfJQZNBATZ9TZSlY7jrS1UUpBzR3/6mn5pHTknZBoaRmkpXQok5E/g/eH+5POZWzJaFz+HLrTn4ymZrplyTSYoIB9Hhe2"
        "TMIK1kogBAB5Ai6CkdwdoUw+AY+DO0gUooBshFXgpvP8l9AN0Jm93gAQWQdwAmBkZER2wRIAj2T9QESOZ0/ksWysaWQObsC3JkOv"
        "0iuxBVuwA4/hpgK0KvwXrjdqT6MGn8Jn8Bk8mu1hVwGGgl3YZqw2HsAu3GhU44tYfxrbcRu+jDtwB67GLnz8LLyEB3EdrsNmbMeG"
        "06jGNfgY1mnVZ4D/wbe1WgvwMD6Lz+KWAnQFt+AePIgHsBlr8G94BB/EfxagA1aZNfhODg9g01loxbgGBeArOSTMSlyLh7ATK/Eh"
        "/Cs+ie/jftyK+7ARQAW7EjfjZqiyV0MNVBfepNKuVUAhhT6+gC8YlfgwPop/sRWd6MQEE4wq/Ac+jcfxTdyNbxiA7+FefBe78VV8"
        "VSMa0SqxFv9sE7varrZr7BqohEqzCp/D181qJAj4Gu4kKlFNYhB8Hv9ur4FatTJXh3X4b6PaWIO7yHkaPqHV2GBXZRMENXs3yL7t"
        "B6zKrLfPBqUKH8FHlEqi/Bfrb3yqAHicY2BkAAEOBiYGmeKSonwGBgbGioz0ErAoSI4HTE5hYGLgZmBQYHBggAAQC8aGgAMMn5DY"
        "yDyISpAOmCiEDeJBzIGIw9gIHkQvzC4wycQAwYyPHr17BwD1OBnseJxNzk0KQWEUxvH/ed/JvT4ul+t7IhkY3CzAAizAyEgp5SNF"
        "EWUoY1mBBViAkZGRkQVYgCzAAuSqk9H51fP0dBAEBwsE+ECImc0XG3FgPRwtxUXGy/5UyhhqNGnRpkOPCSu27Dly4syVOw+eCIBk"
        "cb8ncoCnzpFR5ymqC9TVRRqRBSTGQB3npk5ICFgEI0k5gLlo5slbnTJddfqv49uqOmN36pJ9RbsGIxX4/fQBSzMWwQAAeJxjYGQA"
        "ASYG1gMMB8BMrmAJBrkfCgwODA4MDFwg0auhNxlerf4EkV3NfVQ0VKpGgUG1RWu1ppFpqEEvSCUA7NgQDQB4nC3IsQnCQBiA0fcn"
        "jacxRskAlhYO5ACCdgoKgrUDZCAHcBQHcADh7ooPHp/AoNEYJd3lentK5HYQs8fpfHckJtpvfinm6Ml/Uf0huuLYE8vqieirf8Sq"
        "uDkQQ/WbWBe3W2JT/eIPNboLmAB4nOS9CXgc13kg+I66+wYaNwgCBEBSPESJhyzqIiXSJiVRF2VbTiQlSmwnmWy+eLKZTCaenQ1e"
        "dYOUJVvxOMlMYsexPTlsZxzH6zhxJNMUKYukeEokJV4ASdz31Y2+6t7vf9UAihQhyUrWkb8tEujuQnXV+9/77+shjBAiKIQQ+Thu"
        "RvBBRwj9B9yGn8dZ8gvkAF1BXxA+Kj4qfVkW5bPKPnW9+ueqq31KOx66P/zfI7HIZyJvRe+MfiMmx74V/9X4ucTmisqKH1TWJ29N"
        "/lnSq/q1qpPVszW/WJes31R/tVFrnGmaXvqrzUua081jLY+1/MuyXa0rW7Nt32+va//28u6bNt30F6voqt9cdXr17au/tq7xlsH1"
        "n13fv/Hvbpu6/fjm9Zv/bLN3x6/dufOe41tDWy/ce8e9X79PvO//uO/1bZu2P/lh+cOf+vDxHYfvV+7/zIPig7/14Oldt+366sPb"
        "Hv7WY3/6+NMfa/h4zxN9v7jhqb98+n/80rlfvvuXv/6M+Mxv/Yr2q8Kvmp/89qein/rdT0d/7civr//1v/gN6Td+5ze6/sOHf+sL"
        "n7nvP37kP37ndxK/859/p/t3f/t33/xPd/7e7/3e5d//zH/Jf/ZDnz3zfzX9t0v/9x92PKL/aaqus2LvU3u/+uzvPnv2c8PPdT9/"
        "8/Ps+bOfb//873/+2Bcav/DbX/j6F+wXnnjh+y9M/9FvfHHJFz//xZH/vv1L9Et/8KXLf3z/H3/3T/7oT//z/7zjz8mff/fLD3zl"
        "Y3+x+S++/dWar772lxv+8k+/Jn3ts18b//qFbxz+q+//zfN/K/9t6pv0m9/61vpv/fO3m7+999v7vp35u6/87yX/e/Y7v/D3X/x7"
        "57tH/2HT9/7m+1X/1PEv6//l0EtX923cN/3jjh/37H/swC0Hs68mDv2fh792ZMmR//LaPUd/4WjXsd88Zhy/68SzJ/af/PSpj7y+"
        "/w31jQff+Ls3Jk6vPv3bp0+eiZ/5z2dmz647++tn//ps95u1bz765gtvHn4r8dZTb507t/LcP52/7/wfnO+98NCFf7gYufjlSysu"
        "ffLSi121XZ/tbu3+w8s1l3/lch9CWxFCBxBCWdTMfw7wM4BgW/l7OLeV/+sIoQ4kbpUQ8r+FxK1i88J74t8HIRR+Bs/dE4n8bxSV"
        "74vCzwiofF8kblWaF87LzQvnVf8ZW+G91lx+TwkSROI4pk56eg7oRJajukCRQCjFGOEUsayCzn/NnyU0RQwjO3fC85DnnyCiqOk+"
        "RHIAorpnFiBqeGYBooYARA3N8HkBokQAooZnFiCqCUAkByCqfWYeIlEgGAuiAOPy0oqMMMYEE1EeOmsPjQ0NnUzR1atXIBQRaD4n"
        "2HYe2baBDJaWEgmUkKRECkVEcvBHXl/fK9n+vrPoAEtLjz+OdtXX70qhSD7zS0+iFSsenUDbPo4eY2npO99B3Y2N3SkUcZHtOq7r"
        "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"
        "+czM9Ex2NgM63vT4+OjEbMl2ZqazudmZsawpooJpl3XACCiB445rZsdHx1H2xsqgVbRSMehuQQix8vm84Tiup9eLoYgM2qGnziuH"
        "pZIQCoUkJ7XlxkriuWM//sGBEyde+wkc3/rb7/3kVJ+JfvLK0TdOHTryelfflZOXR8p6YwQUx29iOn7q0Pf+Cu1bRIG8sL9Hj1Nq"
        "OVI4XLx08uTJAdu2Xb2+bs2yCDp58tz5E/Ma5eXLlRs2bFhBUlsi4Op9m2ZZVVFfH5PU6paWlualO3esi8uTR19taUqG1FhlTMFi"
        "e3ymz1c2I6BtPnj4yJRWv3kXWrGI1lnZEk/FjMnJ4ZGR8IZt27atDIc1Qa8fv9g7izZvbsqcm9dCJakX0sBnUlsiCu8qoYVkWZIk"
        "VZElUVYlSVPBCcaVUlWWIzFN1aD1kqKGK0K0aFMiwgdFIBFer6kqohYNy/Oaqm/DlDVVTElKxhI4AxzH77GXqnLMooUIxDZsUHnA"
        "26ooWMdESm2p5kdtY3N7e3tLQ7K6qrq6qrqhZeWKlTetu3XtypUrV97Uvrx9+Zq25pbWlpb21e1ty9saq5a0r161fHl9dbI6Ul1d"
        "Xde+as3qtTe1t6N1c6qtLMvSgmorKERXXE+VRWiNpwuF8fGMqVPHyRt6lCTa4WpRlQgixNKx66a2NMZvqPJCG+ew5h+qGkuEtHBI"
        "DWlqKFIRlh1RcHFZC+ZTpYY0ORQLK0i+oTrseTgdEcBF4jhlSzBV79mGDdF4X7HkyrEsQ0DfoaktbUtupCQ3LW9vb1+5ctkSONra"
        "li1rb1nS1LRkydL2ZS1tN61eUVvXVNabI/DttqXNLSuXt7Wh1kUUaCJgPe6ikKqIIoI2jJ5p2i40IyRUr7RRbE6jRqJomKZpOKkt"
        "Qlj2w+2KIgmQfgVdDAUtFk/EozGusFeHY/F4NFqVrEhWxCKqJIaScaqEQ4pCiedGQDsOJZPxcCQcRglALd6fQ9ME3Ak9EIlIdQU7"
        "EAs2TFfnSnuKioos6FGhYmkoFFIFUSTIMDwdu1ZquWfbN9DNPUEUKYIMFwrBFwhBc1+xl6p3bIeHDOaUdQ8RzpQwcq5X2nWwwXSK"
        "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"
        "tM1q3cWIeN826i72C8GwLOD0IGQmJ7jg2YaOVIABsagWNKKHjCFUEDnL8PK73mAQIsNjM/PlimlUyrOjyBR59dCFi4gccvnKjUMX"
        "bgyPjIxcPn/x8ms/OH5jgajGwsXDbx5jXf+mZlyDk6oCsDbCohl1q2bzMkKZFy5erQgtLUr1yrnJRcvPShlxPaGVw1235EEnV8iI"
        "+/GZs9KcZ1Nu7hhVlQZLLyEKEn+JC65hMgYeChqFtGEEUYg8z/3FX1y8+MYb8Bc0K6dSqZiqqmKe27w5D+lIxGPh4Jbl/c7v7Nr1"
        "7LPwf9KsPDk5OV+rlOp57vXX85JIZBaGhEs71xiELwKhX146ywhMKoMsMsCu0KUYpJWyUr6+wvrqG30AX1gh9uoLoVrSwizfoVoa"
        "WK4lhjsRrJpkXuKkACRFEjietPEE3tdGHMfMBXtTUydzwMIuDaPu+AKSd8s83c3CddkLed0cXHPLAji1Ws2suw3iRPbyQFIikYgi"
        "8oJvWzgUGA4nSrwogU9zbb7nWbVqtWoj/pOEAAaEMTWRF9sIQfqbiAQ+mwuZVjBD8HyaqdRsz+clWVIiUY1HpAwG6aTD7qnpGhHf"
        "eOPQhXGvo6OjSalOzVQY4Q52s+rU+Mj540dT6ag1debVV1/9p6PDM5PD58+fv3D27Llz54YnxVSms7Mz5tbcsdPHX//Wt771gwvz"
        "nMiLmKfQybm12uipt98+Ou5JiZbOvr6OhKI2pxJxpODa5vOall5z333buoldKoxevXJlorIwv7BQqbkcHD41XueSnb3dazbvvCcJ"
        "lfFrl8+fOXVch93dGcWpf+SjH9rWwV2+fHm0lujrTjCyKHzFOztXb9/96PVrBbXvwY997GM/8/g9nT337Ny5c+euXbt2PbCxd+pa"
        "5vz589PSwKYdTz33s5/4xCd+5rENzVF/DlMlOn0xmWzf9lNPPrkm5s/duDR09uK1GxMzM4Xigs3ltnHW/PzE0e9973sXyyTdObB+"
        "3V2rujtaW1qa0woHD27vyzhjVy+fHzryw6PD035m1V1r1m24ny0WAvJBt0HFs5RY4YRzLNzGnNK55eV5GUbkY1ZNy2Kfwwmpg+Rz"
        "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"
        "/y8jtd4gAAA="
    ),
    "bric": (
        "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"
        "Aq0CuQLFAtEC5AMDAzADQgNgA3kDhQO7A8cD0wPfBBwEWgRmBMME6QUWBWoFoAXtBgAGJQYxBj0GSQZ1BogGpwbDBtgG5Ab8B1IH"
        "XgdpB3QH0QfdB+gIawiwCOgI9Ak4CYkJxgnSCd0J6AosClsKzgr5CwQLEAsbCyYLMQs8C08LWgt1C6ILrgvvDBQMIAxQDFwMZwxy"
        "DKkM4QzsDVUNmg3lDisOTg6XDuoPEg84D0QPTw9aD4cPmg+5D9QQEBAcECcQPxCVEMQQ+hEMEUARdxGWEdESIxI+EqcS/BMxE0UT"
        "dhOtE8wUBxRZFHUU3hUzFWoVhBW5FfEWEBZLFpoWtRceF3MXqBfDF/YYLRhMGIcY1hjyGVsZrxnfGfEaIBpOGmsaoBrpGwMbZRuw"
        "G7kbwhvLG9Qb3RvmG+8b+BwBHAocGBwpHDocSxxUHF0cZhxvHHgcgRyKHJMcnBylHK4ctxzAHMkc0hzbHOQc7Rz2HP8c/xz/HP8d"
        "Ex0nHTMdPx1PHWsdhx3EHgIeCx4hHkYeaR53HoQejR6WHqIerh66HsYezh7WHt4e/x8fH2Ifph++H9Uf3R/pIAwgGSAuIDcgQyB0"
        "IJAgnCCpITAhoSHLIkIipiL/IywjOSNNI5Yj3CQ3JL0k5ST4JQQlHCVIJVslbiWCJZ0lxiXYJesmGiaDJqwm0yb7JyInSCdeJ2sn"
        "eyehJ8sn2Cf/KCUoNSg9KEooUihaKGIAAHictXwHnBvHee/MLMrhcOjYXfS2i130tljgDgfgKq5XHo9H8th7EymK5UgdxWaqUKRE"
        "SqK6JdkUKZGKWxw7ThzZyYtlO7YsKZYSPeVZkWPHJbFlR6LsuEQHvN8sgONRoiwlz+/34xHAh52Zb2a++X//+eYbABnor7yAetFX"
        "AQGUQAfCAEwZvAa/1+A1+cS0kCLNPFckxDTH+BQKJZ/JCCmKIs1agu6H5fIq2FP+8m2ZTHYlMjhdZgetcTl1Mkva6m320V4PhQT0"
        "9pxuBWopM4lEIvExT8BisppoSqlp7NXqLDHW6bdSbgsACBgBQJfQOaAEagD2mAQTQzAEL3pJ4w9f/uHHn9ZdcsJPo3NzO5Bv7o3j"
        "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"
        "zJRynqfIITIyI763zr4nIlMY9+vV3V6r/3g3liIj4t57hn32+O19rgiAGKfzcSKf/fxVX6X0pu/c+iNKyQWQcOeDH37vlh8RdZ/s"
        "Xy6FRMmhmCrmEhABZoZ/F68J/37nDYJglbWyJfLdyM7IbyObIjsj70eORI5Hkjnn5nw+Z03Ov+b8Irc698y8l3J/nvtobn1uf97Z"
        "ed/NezbvpbwNeUP51flfz68vOLPgMwXfjcaip0fPjj4aHSk8t/CRwucLD8SisdLYzNipsaWxa2M3xn4Uezp2pCi3KFY0s+jCoquK"
        "flC0puhI8T8Wby5+u/hASXnJ4pIvlFxbsqrk2ZKXSjaUvF1ypJTSb5beWNpZOlGWX1ZctqTsU2V/X3ZT2W1lD5ftLP9E+d+V/6I8"
        "WVFecUnFsoqnKo5XJKf947R05ZmVd1Y+XflO5fHKdNXpVV+p+o+qrVXd06unf2r6D6b/YvrW6e3Te6f3Th+anqymOr+6uLq6em71"
        "qdU3Vj9SfXzGkhkPz+id+dmZv5z5h1mlsy6d9c1Zy2Y9NWv7rN7Z0dlnz142+19nPz8nMucTc/55zhNzRuYunXv53KvmPjVv7rzH"
        "5nXPL51/7vwvzv/q/L9dwIKzF3x2wbULnliwYcHxUz5zyrJTdi782MLPL7xx4dZTLz31b099+NTe05ae9uJpfzj9708/tGjaou8u"
        "ShPhdALygAJi5FFMMYWUUkaMCiooppJZlDCHBVSxkIXMYjGLmc1ZnM8cPs7HOZWlXMJpXMrlnM2nuZLz+Gu+yFKu4mou5Bqu5xK+"
        "zrf4FDdwA5/lP/FtPsd3+R5X8g/cxF/zY37M1dzMrfwNy1jLV3mMV/gBG9jNXeylln9jP4f5GXU08O800swjtNLDr+ljhGdIMM4L"
        "QTQo5+WgKqhiMxVUqZ3pwEK1cY4GuE5plukAy1XDCom7NMw9GuVexblPndyvI6yimIdUyxoNkVQ/uZyjIZboTZbqVS7Sa+SQS7G1"
        "t1QvENiniPXh2g64WRPkW78rKOIeItyvAR5UF5u1391JHtcozQrKuIso91DE/erjASXtqg3qtyvf0AB1lJPPCqW4B3hQnaxSD5t0"
        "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"
        "qN2pSpiZjZO+0MLahbB24miDgj/4AVbyBzAAAAA="
    ),
    "jb": (
        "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"
        "AmMCbgJ5ApcCsQLAAu8DDgMZA0sDVgNhA2wDdwOxA7wD/AQfBEIEfASjBOIE8wURBRwFJwUyBT0FWAWVBcAF3gXpBf8GNwZCBk0G"
        "WAZjBm4GeQbaBw8HPAeBB7YH/AgyCD0ISAhTCF4Iewi5CNwI5wj6CQUJEAkbCSYJMQk8CVQJbAmGCb4J4AnrChsKJgoxCjwKRwp/"
        "CooK4QsXC1ELhgunC+gMJgxCDGAMawx2DIEMjAynDN4NCQ0nDTINPQ1TDY4NuA35Dg0ONg5kDnwOsA7lDvkPSQ9+D7gPwQ/KD9MP"
        "3A/lD+4P9xAAEAkQEhA8EFEQeBChELcQ5xEYESwReBGpEfESIhJiEngShhKtEs0TCBMqE0wTfhOxE7oT0BQqFFkUaBR3FIAUiRSp"
        "FMgVAxU+FU8VYBVtFXUVghWOFZoVohW4Fc4V5BXuFfcWERYrFkMWUxZmFn4WnBauFswW/RcUFzgXZhenF8AX6Bf0GDAYPBhMGF0Y"
        "aRh1GIEYkhijGK8ZGhlNGVkZZhlyGX4ZoRnPGdsZ5xnzGjYaRhq1GsEbDRt2G7McAxxRHLMdAx13Hg4eSx5+Hske1h7zHxAfNB9A"
        "H2UfdR+HH5QflB+UH8ggFiBkIKIgziDiIOohAyEzIUYhYSF9IZQhviHNIekiEiJeInMimSLBIucjDyMcIygjMyOII9Ij7SRZJLAl"
        "BSUrJTglTCWcJfImfSdIJ54nsSfUKBUoLig6KFMogiigKMgo3ykKKSwpjSmqKdAp+So5KnUqiSqkKskq7ismK1ErdCuRK78ryyvX"
        "K/ssKyw3LFgsgCyQLK4szCzmLQMtIC0sLW4t3i5iLoMuqi7YLxMvcy/nMC0wVzCWMLow3DD4MR8xRjFtMZgxpDHFMe0x/TJTMsQz"
        "TzNzM6wz2jRCNJc03TVbNYA1pjW9Ncs12DXpNg82ODZFNmM2azZzNns2gzaLNrE2vzbMNt03AzcsNzk3QTdJN1E3WTdZAAB4nMV9"
        "CXhU1dnwec+dJZmsk8mdIXtmbmYm+zKTO5N1tiSTlTAkhIQREpYgBBBlEagVF6yidfkKVVxQwaW1otWqiNaKC7aKS9tP6q9t9KvF"
        "D5fCV8WqFEnm3v85597ZkgDa7/mfX5479+bcc97znve8593Oe66IQUGEQMDjiEEqlIjQBq1RazZqAYxBeFC4H8qFl6BceAePhyw2"
        "3Cgg3IgwsiGELXgcqVE6Qht0dh1n5dQ6u9VisapUatsLPzh4QfV/VfuerUvPwDgjnTQ+dAhSj3rmp6TMdyNRlCAwB1QWBAghFWzL"
        "n6n0GhQtfSJSehWaqe7VH0VLP4qU/mhGCNcihDDKRwg34HGUhnRkFEaWY+0sp7WzRp6MRsvl74AbD9xzzwHh65uLHVfW4fG+Y30i"
        "6nvzTdDDeoQYtAghnIHHUQbKQUWEdnabns1Uqay8Q08fOKvd5uBrLRzHhx8W/XF0XelsR8NAVe3ilusud3d2ui/f1NDia9iMx0cX"
        "2LqKIQ0q5ze6FtbMbWlo6u518bwLIUBD4imswsdQAUJtJouF19Y6HHabXs9ytRbOpGK1mXrShT1TpYJq3xKeX+LzLa4NehsbW1oa"
        "G73B2sUa24gXunzDNvuw19XicwlPu1paXJ4RO8JoSOQp9AxCq8Ewsk67Oh+zmSrOeZ4ej/j1OU4bV89m11l8jsQZu3/TaUjRZo80"
        "M5lF2aaal8+KDMJoIfnB4ygJsTJV9aw2Qk4tIePCg+0r6utXtC9b5uvu9i3D446lLcJ/tSxzBLp8wHm7EIM0MhQGpaEshPp5I8vM"
        "CEsDs16NBwdzuruFJ6YDRYBGEcIJFDeyVlj6T2tkR+FB4WkoFv4M3Xi876O5QqiPcB6tTbk0VeJz20yl12RGS5+IlF6VOVPdq08R"
        "LEYQwin4fXnFyliMwGPCPmgSXsXv933VJzwfwzXcubmG53g7exbOufXzGVmntdUV7HuUTBiQdQATYZrY6T9Oy2kXBY8Hg8fxuHAY"
        "6kIWCAi/QoDGEIIv5Lq8XcvxRrrmxm67Da677bY+7OjrC71BaUdr0pHrY2TE1FJJRkilT0RKr0Iz1b36I0K7CvEUxUBLacLbJRIQ"
        "TLSZKkgd2xJs93jaH4fEH2g2XdjS2dkCB/pCpy/cRNoSzqzG4yhZHqnOzug4htMuDK65f+nTL67YN4bHhdegXrhPuBb6hMdImw0I"
        "YQMeR0qpjZHdEIQuPB7a0kfe9iCEk/E4yqVvDXq9weFwOgkBa13YyXBMPsNqezb1JGUolOmajk1DKk2SYtPIZqUmQYXH/6fQrdW6"
        "jSdCFkgsv+TS1cXCT+Ei64oN62uEfxHoYemupdB1lZgnc8PkY1Yb3PIhVjKDW/6KFQweD/1HVufcIrgrZMHrZnXONQsXiqLUmlK1"
        "IEZuEp5C+BjSTpdFZGFZ5WUlcReU+0bs9hGf9Nvodjc2eDwRdrINe4WnvSO2uS0u6CICQDjgaiEzR/ugM2eMmfuppdLcS6VPREqv"
        "QjPVJXPPIE78M+bx54hBLFkTg2AH53lGwMEL8wTf0zMMo5jRTx7P/45jieInUbFYPIXdVJ5XIDQYi4PBzsu6iKW6KBXHI/RKtd9s"
        "9ldzldmMEhKfuOOOJ4R/KZnsSk1pdXVpaXW1pnJ+A6xvHKjMK8kM9H3SJ/QFdKV5gUY7rLc3NtqFW+yNsoy1UE6OylgiFjmtNqyq"
        "Fp5oHXU6R1t37Ghsb2/cgcf5xT7vEl54B7Z2Nrs6yCiCMpQUssI2aO2sDIfj2AiYYPBO3xLHpmV33tnga6m/E4/vsgWbLrhoPyi8"
        "zjoPgRIQe3AqPoYMyIxQm9VgUnFTJ0VtmMJXP1+tUaQktCxzOJa1tC51NPCXfkSwbGxv3/+ECvglXvD4FvP8Yp/wUsto1stnuprB"
        "4+rsdAkvNXeFdYwRj6NUZIgZv5qu5igFPvIudcz23bnqpkuvr2ttrbsej/PD7q5VmcJL4BDegO3tDY1+ss46xFM4HX+MSqUVYZWF"
        "Sq3FarVYeGkcBlnmZuoNBonYUN2xog6C3S3u9qryZd1z+cXexRsh6G1s8FZXjHYG6pZrqoMup8flLPelFBjWdDYO1qxe4Gius1X4"
        "UgsNa7uagjbSu5OO5X2kJiORJKp4GI4fxjf09YU2UzkgngrLASLztHZZ8JMHFZRfuCbY2NzUFFytWbcEZ4Q+b/L7m8h96SVECpC2"
        "dCVVxazFqaXSWpRKn4iUXoVmqivJYVuEA9EGxq6TJJ/Oznz+/KLLUzIUCm3KDy84iMeF9NoFBsOCWjgZIvZbFkLYjcepvcXYdfmY"
        "dWGnjjwY6APDMZXYmorVzEXz5juJbGOUTOsiF6NUAjBKXN83f50LKxUASgXTgsdDx/RVpamppVV6nBv3bMEWQ7klOdlSbgiNE3yL"
        "ZdlP+EXHREU1o+Nky1ddfOS1lesSdSqlLnHDsteOrNiaqFMqdYlXwHpY+WetNSnJqv2zcK9w/Wdaa3KyRft3BEQKYZ7yIdqgjSWD"
        "Vvxg0Y7kVIzTkm9Z9AFo4XXhnSwuIYHLgnLBKXwhilJbSldneGYQoAGEMIPHqW3Ag5E3smBkB6BTeB72CM9AfxBX9gVDR/rIKvBS"
        "vqhGuchKpRBf67Dbecqnao5yLavleM6ZSYUiL7Hv5ODo6MC+5roanzKYuHFwZO1QWtoip6fvFxW1bs2CntlDTruzhGuft3SecN1Y"
        "WpO/3WPrtZVV8qIo9cdoVRbUQDG+lEMzlG5SRksTI6XrlTPV3fhptLQ1Uro5pm5ypHSLUtIBpzCPq1Et8qBOadQxw2a5WlkKuzAZ"
        "PsuxETuXSCWrLI8pLdhMvS7cbp+rs9/fVcjlcgOdTdbaHEbBZNeYW2f/1ZxfaBkIeM22LEbB5DsNhcUdBSbumRvMxoIiTY+nydXZ"
        "VV5synPPzjZrtebs+V07xsyV0b9nV5rHuPymPBPgbktFhYXILvEUnWE9WQVkPRs4akSp7WqKPMvK8yVhxmbqoae1LyMjGMSZGf0t"
        "/aOj6+p9vnqn16vpdLNjeHzvVtbVtXbkvuG1va2eXZ5Wv2uXi8q1AWo/VqM8WdNHRJklDNluczjt1HIkotg3spEJMt66Rr+/sc7L"
        "BJmNRNfv8g3bLhzi61tct7taG2qHLkQYDVCPoxploOqzehxn7e3tOH9Dc5aup3sc0xGhmJyCyVhq8hIRrXYrNVAj3B+lZnLf8tH+"
        "1r6MTBwMZmT0Weo8nrp6n0+zdvi+kbVdLnbr3pBljHV39lJCUpKSnvziKZyBP0RGVCnTM6LyLRarVc07rXaDk1XL6sFKaSLrDChr"
        "XVnPj7jzKgvVqYrCXO8DWzpWlt+6qrecb1jh98zm3GWu2bM1dRe2tCxzZmQna3jzBT2BumWetkDNOs8tHv9YQyDgLfcWBbzegDRq"
        "zOBqlBXxDcLIsKwxSmldeNRGKPcS38BLLIB9vuZajzqYeGmx19XsA6WmdsS9yzNcWzvsWcJ728zmtrnQYvb6/d48sg5pX3TNtkur"
        "Pn+m0k0oWpoYKV2PZqq7kWqQJtmy1kl6z06XMUvRJZ78B3v39nXcd1+B8ehRuKdvxNvdl5c30icsozZsD0zgapSPysPcxzvJRHOx"
        "888T7cgxcXN/3+OlVpyhDbQMLF060BLQahdcMNdM59/t3t9nKfaPpjX5Lx7eOLzW35Q2Fnq1az6Y/a4xwgVjhAuoD0F1sWwxseFF"
        "S0x+ybxZGNTpetv6lwbdjjovHt8/xnrbLxwSboGVjV6/R7ifUgQhXEbpFKAU2ZAWlv1l2CLJfupdae3swCv7QPHrPtjWJ5T3Rdtq"
        "I20vrZipdFPaTP2sn7F0Q9pMEDZ+Kc1dDxymdQelugOSZOmBp7AFpYTpLztg3MDVrrZPwLNl+f7+lmZ4ui/07ZL1ssdbEeN5SXqX"
        "Y0eCq/au+PXzY3tX43Fh7L+FM8LfvvkGAY3uWCS9uoQakxS83m5nYXN1R/GvQWcpfNzir4J/9IVeNlmpL+ZDCOtxNdGF1JZVhxlh"
        "2gxFHnxzMlJrSittOaU6e2ltfX9ebk5BR0Fubi62+GZVOlpdjlmVjl6PMAwPmCxmk7AQHuDM5B7lhGrZAj8vI1hi+MDdKvMBhUF1"
        "3AURHUdW92nM4MoYHy26umXJEiPOyiVLWfpt9PkaG1paEmwj3p2SW/NT74gt4PPs9PjojzSnp+X1uChuRceXhlf0aXlFL4pb0fF1"
        "N8r+2UeYx73T/LNzYM/BMxcIHY/H+mdNLS1NTS0t+XhN6NZMWezbhr23k3G0Ne8isYtdzW1RLJIjWGxBsRZCMXIgd9RCmMEqICIy"
        "ziqIoBWxC/a39Pa2FNuzQYGz7MUtvX8tKsg2KwY0PXXF9iysgGx7fkFRUUGhxfLrGyyFBUWawc4zXfPDtsCuUUtFYbarU7YFKixn"
        "iA1wxlIBaHbEGuihkpx6T4MxfET9OWodGFhnHHILgxkZ/a39yyrm1rXMy8jEP6j3euudPt9+PE7U1kUj97kX2qgeOx1rDzBoUJwv"
        "R4uziT08yNtZ53exPwaDu2Y2QPZ9/PHec9ogkqyexNWyfp5ZTE9h6PtxZkZfa/+SpX201yNh+RzuY+Qi0mfIcjpWPwO6WF7/U9Yj"
        "y8mgtRcPsXmzewZXBN0N9WQ9ehdccNEiY5a3jUpl6medxgm4kmgVyQ/U6+1xjqA9bM/EeYIc5NT11yiDKr68lK+tquyaO2d42DJn"
        "sSaoqi6x2KuKy7oWzF2yNIHzlOeZyoq4EnVyaqe/a26XO7vAYjEVqpNTezp6BsMRqgx8jGCwIeJAx8Wko7Ho8AMVNbUjHs9ivmwO"
        "CU07Fnt9dU3+tuby0jq3x+n0Yb1rkb2sv8nWWy7Fp5uH+b72hgZfr59v8PgaQsfDfmgCfhllUJnLU5Vsp6o4k8jdle1zdu8OfvBB"
        "066eNmjp2727Tzjo7ot4p5azeKdlI+uDHmedN7hRs24JDAv3u9raXOS+ZF3EtyRyZE2MJJpauinGD02MlK5HM9WVbAvJp7ZM806/"
        "eHbhZSQWl6HZfMGz2CLcYmzWapuNsD40HvHmLET7xLaKNucYyVVkfjgUcDJqjBOZ5vnNTCJ5qO9ZuKxRocE4QenCFuEyvV2rtevh"
        "uuhTaBwuz61LT6/LFX4U8aAt5/JIba88s+oidYqCSVGvHXvm0KpN6hSlIi1hM+RA0r6k7ISE7KR9wtfCJ/uT8hIT85L2k5GLPXTk"
        "RDM7YwYBT859a/QqdbJCkazaskT4cv+7WCE8qq1KT6/SwryQhdCStqW03BgzG1JpYqR0PYrGJi3xfmoQaoV3YIfwKrQF4bK+oHAd"
        "9VMfh0PwII05liDk5bl4F5VVy54rK60q6q6xnEoFlzJcfnYRY1M21/CunRWOuprly7PzTLnW8qQkjR1ec95kyNFnWEqrS19RVlmt"
        "lcWzWH12UUFFbiHp9ddwEPbgD1EKykHIGxU5092r8lq3u5ZceUVFeXlFRXCwoSpQ1UB/iovyAqQ4kFeEGBQQT+EEOXpadv74qVMa"
        "Gd1XgvJIuMuxrKWps7OJXDlGY06O0aiJC3l5l/CzZzeDp3n27GbhpebZX5hySb1ck0R3nIvHyf4IsRHVvNOutbPBV1/92Q/v78PN"
        "t47+kISmAZEAH4nKZZN6TkdYUnBUA9JgmdrILvywvralwdMZxPXLW3xLan3d+2H2wn80j5Q3+zvcviW1ZMfgst7nqH3ll6NQYZtE"
        "jpJJsshJOEDNy3oLjL5ljmBbM9HV3U8Lf4ZrXhnd5BzV8MPu5raOhlpXa/BXfcGDSesX17qHeQTE4oSvpX2FJbyRBzuwRDHAXcIB"
        "MC4V3jsZ3Hsz/FLwFD8p2V4Dsg9torhQQR2ZUjWnM7JGSZs5KD5QumC9Jqj0ON1ut8vakBJUwlXCe0xubrd7wbL1moW9ZVWtrnZX"
        "a4kJbu37KrvKARcva1+yDmHUKp7CmXgcsST6K/t8RBAYYkRzRApn6qHCP9ZQUPDM6B8VOl9J01B1w4p2T2+vx9Pbq2lc5XeuqgGr"
        "sJ/Jza+70O9f1RgY8PsHyCVRgHpDCQhtACNL4oDMr0Ep/E8QXgvh69e8MBS6Qoq2Eg78GGUjRxSj6PxGlJJ1agBTmnMVRZOwYvvs"
        "JeXVbofDXVWyJNCxeXlze2XZ4kCHbaHbvdDW0b+4pKJdUzXU6B02V7GtJdV19dXFrZmV5hHfgrGAmy/zs1XWoLuur7y8r869oKQq"
        "s63U4SEUQwhn4mMSxTborJKFFYsDo4uh2G8opRoXVDesbJNolyITDHoInVa0tY81No61O1fVCH+B4QjBECPrHWktTtshm74WrWAH"
        "KKe2pE/6bWxubmxwuX4Kc7qFJ6btagR8HugiRrNwwOPbQjSWKKId4vXwGrSp1Og/EAqFRBHtFnfCW9CoUqOfyCW3izvlOjvkkuvF"
        "6+FX0KRSo51yyU5xJzxKS34ql9wgXg9PUTi3yiVSX6Tktpi+DtKSXXLJLvEKOERLbkco9JUM+TDt/Q5SB2G0A26E15iO7yIHO/r7"
        "O8hVXFFRXFxRATfO8d/aNmdO263+Oe7K4ltJ8a3FlQjQbrgN3mJcRAr1R6XQ7msuWzKyEm7zQOngnHbhdg8CdDvcRnufRWrGyCGH"
        "LBbVajv78/v1WaUcV+pnAp7W3lLzVeNw2+AP0iv0lrIyi693tpfryBnxkHV/PdwIv2Lc4ZFEAvVEApFdUCqBMlWQ2xpoKzVzJcVc"
        "/qJnTl7q6w3AjT0errSU40paFnjmXJzb4fL0EIg74TZ4lHETyUM0k9OuliTPhe/s633yFj/ctnDRl2LaSmESAboBboSnGBeRgN6o"
        "1JGFDt32UYeHBXnNAbVfWVpQVFpmzuQSvaB6KUnNW+pb5sKNXmd2QZnZXJae+k/P/UqTtcPlm40iM+VCOrkHurTtansE6hRZM1+f"
        "sbpnq8mcwJuc3v4Oa0WF1VJZCTf2egvac+9/OTMrr6PZ2+sqNxM6msvleTvIuIiU6ddxkpT500N3tYGJvBlzXxkQHiKY7IIb4RDT"
        "gbKQPYrJeYRMeD5lEdM211HZy84qNhktOfquSn5um7ksS99Z5Zzt9c12VM1mZ5XBjW6+yJNRkGDKzCkozNEZE/MyPBbe7TLl6osS"
        "CzLdRlt9vc3UnFmYyOnzTAjT2TrMdEgU6ndyTslHinYeS6HPrjCZE2o5p3eev31Ar1uVYKmstFgrKuC2MGl6vXn+vAf/FCEQYiJ5"
        "JbmolMT5lszMs6yD2CvA23lipknczxAB07iF44gN0YTbHHVtFSWLkkr1F4WObVJkJLn8A6uPwnK3sNvTllmiz+O4vFqXy1bQZKjV"
        "YJUNbrP9j5rVOPzNwj9swmqSdhPGJ5fu0WWROG5/XJe6KMeyRrBDvtzPkscfv6Jt+4YmwUX7mwLaH3j8YPqCt8M9ZMs9JCErsWmW"
        "xMCEc6wxOty/yf1c0eBvMhfkm815+XPvfm+1s9X/A9qz3BX8pKEqKz8/Kyu/3m1z9mc0VFU1CJdQBAD9RTwFV6K7yQpsi7OXiIds"
        "qajQlJutlZVWyr8/ExfDZnQ7YhAa1NmZnwW2bdsLTuF1wrMUDq5GScSi9sZAYuKgmisrzQSyfIe7SkymEnIJC8NPBNo+cTFcjasR"
        "Q/wa0pfOFPYAicu3L7BtW7GxtKwws7Cs1EhxwA2lxsKyskJjKaFqk3gK56J9VOqWxEWm2UyVMe4ve9xfcFyfm6s35OQIF8kPD8l3"
        "TX6Wn1DxLD8E66PiBGym2Qo6hJYzvJ1l1HF4QzK7iq3KNpmy8/MKTNnvwY1btgiXfmDKzjYZs7M5CUYPbMblEoxBXmfXsUwcjH+x"
        "HtZNbOJM8rN/K2wXfrAVrzTl5BQWECMVYbRdnIDjeBxlEgttc6zLKhlNajYerT/ZPN3d3q1b/SvqqwfqmiP4/X4/2RQe4Bf76i9w"
        "MGNHYvFcK86Ht3GZ1Ec4Hu/kI26EfQraMK99RV3VQH1Q6mtbZAT77COe+qFaZmw/iZ0N4EWRkYgi+gso4ErYp1KjuxGCVARoP/oG"
        "HoSPCb8uj+Os2tbWWr6l5Rv6y9e2Uo9yGPN4KWpEaLPV6cJOayW2Wp2GfGxwVmJeyttRk71Pp0GditXqfGwwqEklLhWrn+5wpBSZ"
        "UxlddQ07lD/EVpSmKZXJCUMJySplekkFuyB/QWZNtU6RZuaSnR3OZINOpVbpDCnDtl6d2ZisxsokdWF/oTorJ1mhq+ENIyMGvkan"
        "SM7JosVJSpyQbDRn9Np6MyorM8hF6Bre08whMnYDWfL0sqvpxXL04pwky87J9ZsHlhQtXWv2m/ea/THPNXuL9h72HvYePnxYvkHi"
        "YaJvu8WdOIVx0RUMduiGZSPCPWuZRyfnTXnbRuTLY8I9I7CMvhZFMQsU4ouwT6FGPxM8xPsXt4AC5csle6hf+mvxeviY6SBRjDY5"
        "9OhkUzGxb/QG+PiWezu3L/QM19pHPFu4P9y2f+metYaBtIEr5uyffUV/Gsn3Ea+HPVL7Qd6FiXlksfL5BIBqg3fYXjvsWXRd571b"
        "FqT1XzF7/5wrBtIGDGv3LN1/2x8kv2QnZhgXiUETjnQ6HXKgxmq1OGQX12DQqzjeplerVTSg/W7jQDmjYSzetWu9FkbDlA80VlRU"
        "2bBG4fe42xUabKuqWGvtrn2QrwpU8Q/yXdZAWdmD3tnKXu+DZWWB+F4Hw53ZWVO0e324M7l7FTcg9dDu9vilHiqiWHisEhZraT+9"
        "ytm0H2sXL2NQ220lY/29uBMOMS6St0DiliSE+Ptvdu9eyzwamPyaOHRol7gTbpRr0P0Mu3bX7t3frA0wyQFpvm8CE7wF68l8kwy/"
        "m8ADpkCArDv5jUqFnqLzGgATTojWDMCztCbJCQUTHpLezOWNLB6iLwA1iXfjXPFTymm8kW2Cv412d4tiWIeoVOgeJEXbF+MUqlPU"
        "CLXp7IxRZ2egMbBtm/BGWL+EdUw3vI0ZJkGq6w3XrdkWCAh3bAsE4O1IZYwG4G2cMq1uBG60riiiT+A/4VlGrUhD9+BFeMVLhAJ7"
        "4W1YzyQo1OgecQKvozmvxbgBJyAllT1Wp11tMNJfePuN11f94Q/CY/RWfPLk5/8kF5rWhmxRqo30FxLeeHPsjdeFx+it+MsvTp4k"
        "l2T9PQaHqBYhVrGV6Hwj/YWLkpckCSeSlyTBY0eCwSPkQoBOwWMwKOXISbUB0yq7du3ahRAWaiOzrJZmjwQLKmDP5ErYQyaLzCMz"
        "8UFMraRoPZJPlQYHz6TDwRFp0mkDmPg54nAKXkf2iPrtOoZzOhwkCmGxWJ9f9elnYy8wGuZMrvKYIkmJ1wl/Ef7yhUKDA4okJQlc"
        "LRQfgQX4c4l3jWSfTSuGFuEHggOwOQCXTx5EEAqdD76amdzE/FiREIGfoAgoNWQHZ+JnkbbZCK2ItrTadYyd/Ck/X0KgTHQpDigS"
        "lM+t+vSzV17QZSuVuSx55sIAT1DohlyFsiCLPiMJO/garyMe2HKrkTc67Wq1wQA/PhxqxL97feyFSttznBgQv3A2n5DwkWtnEE0U"
        "qW9ndPQ+fHgyjflSanaIDC6mOVjBSsEgELToA/gCniWaYbPJQuDQgJ2LkbZ3pMheKjNa1a4THDjFWpBt5UrqS6varAOWwhxrUUnd"
        "B0WmgNJUlFdWnlfkLW9qKrSQR8IlLeJOaKNSrAyh9u8oPUm2atN0AbphQ7wA3bA/eA4RKmkfLPxGxoDyX5tWyg0mPQi/gauFv4D1"
        "8aAs3aQWim8nxZ0wj7YgeeiGqJwzyhKRcBa5Rnbv/ub0L77ZvRtWBuF4UBaBUWCShhNuEXfCHsalsKInQi/TaKvm7jTECC5xJ+YZ"
        "F9XJZH+TsJNTmsWZtDLIWPSbhSvh5iJhDhycUUOHArt3fzNNTYdelrATReFP4imoQncrrOju0BmCD7r7V0gUJ/9DPAU5UvnEAYQQ"
        "ef+w9P5u8v4S8RS04X6FFTSiT3o/cTtCSI3uDs0mmlu4WjwF1+FxCvkXtOUDpKWwEO3DDBxXWNHPQ78Q/wurIIHWf5tggqsVVnRv"
        "6DStfy/F5HXxFPpQKp84SXu6l8JTo3vFxaTlZCuqgKvxClpjNXLSGlXIidSQIF5BYT8l42IhOJCWJGUMKSfLxVPwGN21Jvtlzagb"
        "oUt5s7R6zbySukdR+zLe2lSe3+gFh86YkGjSCm/AY2dejzgTmZEnuOYsZrF38I7EFIxTEu8Mvjcq/DXsd8CD4aez280KoQ+NwrvU"
        "s0mTbLwWErw/i79kILoWWybfKiovL4q5jmML3BUICG+Um4vKyorM5VBeZibvzGWfBAJkflEF7MErFBZIlGn6C+SUyzdLs0FKkBo0"
        "4kY6C/eLi6GGzuQeeYb3kBkWfidOQCPllPtCx2j5fb8lEvA03a+6k3gpS2LWA4n9kkuYXCvcAj9fEfoKe9cF18GlwuAKnB56fu2+"
        "wN7A448H9gb2kcT3veIfcAJ+kkSU2iJQ4iGRK3RoKHQd/vmcUBJjnDP5E+buoblD+IehBXPwqckP5zCXTI4O2W7yb/Vv9d8k30RR"
        "uE08BZUU8weEVGl1PI7k8tlx5ff+gZQvESfgoFROOVCFHvgTmbFBcQLewuNIhTRSxvEKnmgU1swb2e/AZzdlzlLgYqEDnp1872x+"
        "VpFGnxw4GQicPAvjiOLEbjSMUxissKKHJrbQlfZQ6BdoL1Khh/6MEA79DnlwBr4KNZK9h+Xf39tRxi4tYWlHVwpnTqO+z+b8zdN8"
        "n835myO+T3dHN/F9ElQ6fQo8G7usPLY1kiek0qhL+0sjntDWrcQTYpJysmixRokTiSe0xrZG8oQqdKtjl5gohkKSZ0JGHxoXf4VV"
        "iMg7JvSm7G+QlWQjnBjvL4X5JyKZp/kkoQkilJddLAtouFzYUgSPCh0RIc3MiXFapgvrZ2ZwYyhekk9A8Or4DnidS9+q1GzEg5iK"
        "7u+EqiKYDJ2OousJq+PubqqOy+YTf8bOaJgsvripgaHuxgxKx9pd+zDVz3sk/bynqNmMlbjP+TDxcuiIqL8h68DzjkjWwOelL3Z+"
        "s3v3DPiE/RhF6E2E4HIaITMgO9lbPlt0SXkebxnKp4jRyUfO4T/DY2GRKrwTFrPbpjvVitCb4gTcKEd9qkjEdrPOaVeTyI/TQaWA"
        "WqXizOfB7UidYZVhaTA7R6ksycrPy1IqS7JD5nOgNzV2pJzB3yezNkF3THlUT7L/ps4a2aVzRAVXbFID2cOLpV2cTJsyq4eLG9d0"
        "dq5prJrXELR5O+a0+QPCmaJ1W6OTvDUS7gmjqfQt5h3LWpqH6xSjj3f5vN0d7qYw5kJpQW6OicSByPz/Xd6bK6PUdc4wihloGr4I"
        "7ga7k1PanZyQFUfPk9PoGi4jKB86WXQSMmLiKFHaHpawJP8hpJrYIePXiNyoBbWjbjRnhvUx5R6PqzHuTnE2Oo3KmPvEy3F4QurU"
        "h9i3wj/jH+h4ILVI+CdUxz/GDi5+gDGDpANN+LZeHicZXz8aRBegEbQMrTj/WL/LmM819vD927F4Gsw660McMT47y4NElVlFwmfQ"
        "cNbHqQSaTqQphJK4gkotetaR+NMckZj91FwwsueTUgF4lhgLE1+dSzYdCgTOBAKHZ1jzOPQmibzgcZRHd811FPKMPRpZIKviD3VT"
        "SUafS/GZyfl7i/aOQnlsP0e74aLDCE9sEO+G95kWRM4CnLsXYnvE6Vza7eSms3Sr2FDuMUka17bIfaZlBhRygxt9+yJKd1/P5fPS"
        "CVaiGPpK0rsKK3pY9kMeEv+AtiFG0Io74TiNbVL/cjkvGXAAdhDeYApD1fg/J600HLovQEyx0GnJy2Qm9p695eQ85a4zzyn93x6Y"
        "oSUIenEnvMu4yEnvNrCrgY0aWSDoYdmIF7uFPsliMmYIecKZtcyjvxROjL4XvD0xCeOkxL+HukWR+J9E9yos6OGnyZgeDn2FEFJM"
        "nJHhS5ilxeNGdqSEC5lLJv/GFE58SvEL/XUampLnO6kTd8JtEt0mDlPr8mHZL3z4eoRg0iTeDddJEZs2Gq8xspMmfG0QXzvazagn"
        "v+1GEDoWjfi18UY2dExRN9rdLcX4NmIVfhIxlCO1dq313OchZjUVneVYwk2Ma/LQtrOdRihD63Al/iEyEVtwuZT8YFVbnVKahtVJ"
        "80YMToNaSoUwmG2O8CkBsmehhy8G9c78AqdhwNWfrs1In+8eMjjy3dXzmvvT0rVpA4JobjSZGs3mJo5rWjeYmpaWOuCaZ2goKKyf"
        "Nd89lJpaMK+5f1ZdQUH9rAEP12SxkHrkFzGoQ9yI05kLEYfKiI3Qxksn3QxaafuW7Jzo6TE3Kyvt7qpZnmJXhbUUOwPohlfjYKMj"
        "p3vusnlN/aMQrKko7gyMDdU4qsqTm8prPE03XZMwNr/GpQZVgmFNZ2Blwo+uSVjZV9WoPp1iWNvVtybxmncSmqrLfSmKLkhRO8pq"
        "2xNpXJVK9mPIQs7gbSBx99pKJnK+Inz0Lp+hVoKRBd7Ids+ycZl5eZm1JPW5FkZ8zgYP+Zuzz4L1Qi2sHNXx9Vll7trqekt9f0XF"
        "QJOtqZ4vqCq3tVSXdfKpAaihccfIfgfhYX2MlIw/z9UEfxMK4W/Cf8ed60rt7t7V3b1l+vkuBMiLRrAB89KKjSRTsoBefHHoxRdH"
        "Xgm88krglRki3WPoevgcp5J2m62EZ5wGtUFtvdt+8832W3bYd9xSe/P1tTffYr95R+2Om2tvQQwaRQPwNW6le5UF0gjU5whNjMJP"
        "jkSsoegPWLu7j4TNHtgcMYAwGpBiMtH4LaHPADwm9MFjJApwksbbB5AXM7if5FxujnXlBmIdsrjIBYpvtdzMm1mlSqXW6w1KzBDo"
        "whtSU3B43xt9L9KWUpdwTAORORt4ewx97az/OUrh5/xHCYmP+mntM9gAr5Ed9M3UWs9naMIY8Ug5UyVDl7+3o8Fca84vzDTMGmhv"
        "lB71WaK/sT3bas3OzfH7GzrkJ5oPh36PM2APiXov52kC5EHhBnjr99sCR+h+xTyqfZNJpoVdF8kcDTw174m5lySkMIrUxA0wj+SH"
        "As40azTmTEGg2bQ9NK8yi+6qxKbSSpnqZD0YgsF6l7shuGqkymtWKiBBDUn78bhwd5PX2wSjwt2L12QVpeeY0x9CSIlSxQnchT+k"
        "3EH2onmSYWYH5ZRMIJ6v5Uwsm8nMVE6FYyr8s0tIheXunh43ubxe79Hoc6HRSDb0lR1ur7uD/rT5vC0tXh8EokWtLd4Wo8lrMiJA"
        "e6EGnsWd4cybyPpQjI4GRkehZsw/NuYnHwGg34LopTllNCvayZEECLOSJWmyHEn2EhWg0VT8GjgwPqfPUWowgxP0FSlp1nvH/nVq"
        "7F5driqlQk8CRuQcKIcb8Dqy0jeTQDyvUnFG3mjTG3g5Jv/3+zXZiSnFWuEAdGmLU9RZKfePffYp9/uULHUiMAEGJ6qy096S4/BI"
        "I57CvTRDELWZeYN0GkyaMLXd4XSyUCZ8+Jw+V6EBRZDBBE1NBCWcEDot4zkFt+UkME88IofDbmSNJouVCGcDpH/26SqKX0k6dAkH"
        "0ksofhyJ0VMEMQ4ogCJI9t/QETiEExAmHqFu165dR8i5Z7K3RN68BYLiOtD/tgkhD/IgJJUfhkMgKNpBjxD+Tw96iUjnCrEHV+Nj"
        "qBq5puXZSSfsuPiDd/K5N+nEji4+yaxt4Io27w/m9axtbM/VNVR729q81Q2pszSWTkdwdPUiv7LEai0pLi7e337NEMwLbvM3ru0R"
        "+pyZlqo5PVt65lRZWb+yvrd440rh0dEN3VBqq724qryiaktVBcLIKZ7CDnwMWemXUCSknLE5kFxU2RoMZOuMs5IsJqdVRbH7pG+R"
        "064uyK2Y62gYqAzOKi/IKdGzukfbh9dduszdNWJy639aUFClGZq9le9M05R2FFV3WEt7+LxSfaY5O6sh+x9Xvnbf4JJARfGbymLj"
        "1uIKekq3B76lGbupZE2HD6zSD22IA2NjA4FgYD8cH+4JzF40uZ65ZXI9ofls8UKchI+hJvKNiZlPIzh507lOJbDSWUyd3iG3kZV4"
        "nmNBfcJIoqs0v77JblvYNq/LmdNQPDacP+cizYi63ppvr7dXBtv7Opvy3GVrl6blV2SVc135FVllprusbZXGkiprUZVGl7qgob5P"
        "qc5x812DAW9eUbmlsEqjS5vf3BBQQ6HH3nsB9Kty6zmOV6epchwmi1NNtG0FWovLaNYmR07nLJ/pfBDlF2maiFHkjDIXVxtjqZFD"
        "vVDes8Hj2dAze73Hs352U9BmCzbRX29dW1tdXavXmE1Sp7ON3ta1TWs6dnWsaZJvtqr59bvqB6qrB+p31c+vGnDXbiMp4KT2NvJT"
        "60bKGGxZylONM2JMtlOnYW2VvyfEcWwkRBuHbaqnueXKGIxt6x1ut8PhyM7Pz3ZMQfamO+8MxuMbhOH66ur6m17Iy87Oo3u2h+AQ"
        "PjY9+ykuZ7C8pb+/pbWvr63EZisprqmBQ+RAKbnstaVltbVlpbUIkCjuhAVyjgZh0qCcn4Fj3hBLQGvXMvR9MAiH4HLhR6H/JL9y"
        "1hqR2ETfOKWvl+RjQyUjfcCkElvJd1HgHLmo+SOXqtK1KqxQYP/IeqVWq8YMg+HGYqezuMThKEll2dQUvR6PC41sa1ee3tFQq4Nn"
        "QxZ41dDamcs66nlW6IDyhqpPSB7/J1UNzgz9mQy9PuOMPgPh0P+hHuq/J9GMLMShKvzj3BKNqQrlyjJtlMg0RXCb3xqcLtMaMjeu"
        "FCaJTMMxMk0RComn8CxZps1HS767XDNH5ZrhPE0gvvrhc4vB0LWyHLTMXA8Glrm74OD3FpaBs9YUSuOEKlJNvCKegjMxVLmW5F//"
        "v6fM96y+79yEnBj7PoT8/0Tt7z4rJMYhnY/JofHeSNajfKxb8q/J6QxGpXLC2Ujo5I2s8FLfokV9aaml5VVlJrf+N1gr5N1lWfWk"
        "8NoM48+D98mwW/v8JdatJEkd5gSE461dGnh8JqT30bwh4SHxEXhQjijQeIJRKzwUxA+EFg0wLcKPAsINZH/wiJzJkYHQcrKfLxuJ"
        "UjYIO3EkqLxAzt2gGSFnfsbhXjGStKFIUIjhzIKDkdyG75ijRaIczg3xeVobNkzP0xKuDJ4jVYuK7im5De28kWa9kB6awCr8Ba4O"
        "bYomJUzOI7uR/y3uhDwS84HC3yKkhkK6+4onHxQfgfWUbklRyhFIQl8QvxpqCJ0OhgnItEweRIozr4uPoCP0u01q6VtDbXJWhFFr"
        "BxZ4kJxFmNwcDJ0OMjiI+0O/hIN6q0Zj1QstAwSMdAm3jAo/XQmpqaxCaUiBjFh8aPxJxkf+ploEpxi8JgN7AyJFDDGT74qPQA3F"
        "LJFmDM6A07tBmDczQtOQifJUUjwmMl+FeYuigHCEt5KJzqbcJbGWkeWN4SQh48SRoGJiNeGv1RNKZaNOShBKP/Mqh3u3bydctn37"
        "e7Ok7KBMidcegZX4c+L5USxiRyP8ZvpQptOUEXTiRviWuRBVIgfVkDPHimLCiWA5e9hI+Gts2Kiwx4x7hSVg1RUmJBq1QoqFzzpv"
        "EOlHilmZwhskKqlJwViTCAmZmfgcISUQCtEI/A3zNA9a9i6NsodJTj0IH7744hDsHHrxxSFhLY3FvEJ/EEyIaAQexjzJCIhtGdua"
        "XJMvSBDCQKJwXpFvCIfGUQXOwCtQEjn/EhsFMsdtdr/55ZdDX34J3thIScU3gW++CXyTGRcwUU3sRaM4gWZvqKmtRyP7LXJMxnye"
        "TI4sbPz2DmwMfYiNoJuyFfkFNsqxnJM0r6PIXEa2H+PyOkj/dD9vPBLxpSf9Y/un9xkyz2P6xhZsnHw0LhE92vXJQKBielZ66DTa"
        "hxPCMSiv3E/otCJ94qQiPRyEIrFyFMQJ2BKOlZOaIGM2sVe18ts7pAv+5vcLl/n9r/hJLCeSr6cjUQFjzOrj6ZJ8fvWZK5SHIkvP"
        "rdxGFiS3PRBed4HtMXl554Y0+S6zKgxp8nam9CyQcAxOBSSHcDqsuETC1RP7FLvCcCdWK+avnppOOLWP+IzCaI5gGpFGNEfQ6pyW"
        "KLh+1cQ9CrPbPfG+YnQVTRN8LJwuuJ3kZW6fkjE4cRM92XnWLJ3Q82tDS/GRFZOvMRetC67D94XKVjBNkz+Jz9IRkhGHGSkXc3lk"
        "1Aaa5pMcGeNh/LtQ4+tceFxiQEQw8ZRMxaz4lnFqXD3xFAWSl/ncqsOK+xTqqD6fGJYB5mefiFfrNF+HekMKKyQKySgNqdCTNI/n"
        "BlQBV5IcJ0gUahHCKnQvciIs/FE8ADX4eZRCzpQspxKAD6eS8WZW+CMc1xao1QVaQY+Xhu7FS3cFf6FSgRpUqkeGjo4K7uBRcvw3"
        "MqYUOipydjysONTOKJMYJp46cWLVKsVeWXmMrHpYcX+EQ0bcHFigeJoGIblbpcgD7+F+krv1DtH8iaH/I4pyv2QWEug80H7JNOoY"
        "u46Z/PDEiVWHmX9Opr4urD5xgjAcgS8GRHIL81gYQgqVyzIEg3oKmFWKwMTnbrciY+LxVbHAJA6LwBPFyYuk6DGh9OQssmtEZwJh"
        "FSSSWHroK5mnU6MRNSNrJJE0YVyeYeaHk9cpEhTP0RgaTblVJClPIJjYHcNz8W0nt8ltlR+dyVZqVNG23coUtdwW3qWaHXmlL/kY"
        "OAIDLg8Gz/z8DTIhb8J6MfSkKJKmIpL7k2ZV6i88p1J3byovfJM2O7P7DdqdKBIiiKLc29exLaWPCIRbKu57fezTT1cdnlgcaTku"
        "/FkU4zhVE8Opym9bxAl6vjqJ5rVmER0TpgEhgFnOzVbOIOfPlBLi6AwKRRb7nCBiI/xE8eKZBXHSXqKXIUepKMg+IZJZ7Z4q8nHo"
        "c+TBreF8sn/j9Iwydjth57+ZTia8FL8N8b9IKIvbwEDMxH7kga/xVagBtaN5NGPO4fhfjDA+fa6zo0vXqP/+w/1j/HDxsSnZdLnO"
        "jP/t2INxFg0W7hAfgbawvToIPNi1Vi1IozoR+iXuDwaFFsleHYCLRmH95MGV+BLh8xSDUsGmEit+c8S/oFY8iVkZ4+FsCYZOTwFF"
        "bPgZwCnOXCE+grbHeiuDYW8lHmYFcVZmBHsW0IiZ+ITuoyejZOk0Z3vEMOeBBfojwQaD1q7dAQczCdBMoQX3T24mHQktOktSkkUH"
        "B9cG56+G9GRWodQng34FMeJ3wMWjsH61cCJZr1SyScLnVzCXTV6HGEEtbsQwxZqPZR3999oEVjRfwoc+DnOJMQN+V77ImdPVN3VL"
        "uLosbM3jbMPnMgMwyQm/1bEY1AmG1V3x28MXdc9syzMTL4gb4ThzIapHXvLNx/Pj/10dk9+cfShcwIwvCKdGmLSh04X12d9tYPo1"
        "XYEVCddeq8jSCW9G+R40Wp0ifpje1NhdcMW3LfK3PxNQMiom3wCSpDlrpAIXzpO2QwXvmzAm3PEG06Swf7v3HOk7kh4IiGIgIPx1"
        "xhyez1EFtoQ9l82xnkss5f+LOi7CinipEXZdpku8Cvhahmme4g+dXZT9Qupj6bkk00w9TpUz8dZXuD/WpjcotWZeCTXE4hL02vyE"
        "hHwtHKf219HRo5IJplI9Irz20dBHCMfodm14hmQVT2xmNdW5qxUTweCEcvU+ZcOZ3zVTam/fHnpy+/b39s5BMbZFSnSO1dQUklor"
        "t51xNbuUL5+5YrXUNjBnbmA7wt+2RGwE3VQrwWp0Wo1qygSrVYJk832LV+9Tb/X6Tl8TxkG29ubMnSON5NzQ5LH8XLYgg6v3Kc1e"
        "35n3XWeBJlshuql2iJW4EmFoe1eNffbZqlUTS1bvU+x1uydGIriNC3/evv29QGAOOTOGiuEtvAYpyc7qpWay3asMc4XMJ0ItvAVv"
        "CXXQm2lQKGZphUeEZzKylcrsjOKToydPju7Yp0kmwYJfPZqYhCE5URSFduSFd6VzKaF/Sudr/oRkSkQtW3lGdEaGnPsOPUaNqAMT"
        "/j8KhA7Hj0urp1uYJHeCtTz69+NHH57TGDCrFZUTO90exUUTR1ZTYH//e8wER8CJ4sQ3yAsHJUwn9lLLVhP6pYTxc7JlizPwOrJx"
        "S3pj7NIpLJLXEL7H5TekMuG7WrJ9T+AkNj/XZDOba4vyCjLZgrwiu9lsM+Xky/kPNmNOPssW5BfZLWZ7UV4Bm5GXncvNOkARFv7C"
        "FhSwJBsifOXlFBc3dMaWpM/K1qs+oeveC1/jfsQjH8lMXR5OuOAiqRhnQfkcBs6lEqr6rIGOBnONiaCal2O0zTCCvBxjjfDauaTH"
        "x1JWR3GxlOkRvkiJlPFBrgfPIVso/5DZGEGr5fGRkG7syL7j5EQmKcbannzXbDPl5rNZWZYacpemLfb5O08hqV5jiTatuSzGWKdk"
        "6I6lwNQrniJTr0OxVj3x2kvlvMV08i0yiJlKsENxWeg9MiPaXLU6Vwu/h1xyDnwdsDT1MBnj5MRP8EmaxTjxjbiTfneFfMd4Cpz4"
        "lMbQV9OhNuPGqBoXCoV/TevkAeFodGpPhnzyOcevpXOOK2K5NZo5ZGSNKtVoSV1JkTWnwDpg9VeW1pdw1uxCC84QqnT+D8ixRkth"
        "U1O5lx52LM5XBoxmoln/jpw0m8JHvvm0fIZtxlQlN8MKUcbuTk75cM+m2D1HW6ezuqq+y252OyrL5AVCH818ebm9dcQrb1Tq5U1J"
        "Z1xeRUXX0IKuinDCk7QgyrsGB7vKI3kY7pjtSQShz2Ut4iERr0pFPDdbKJvrp/J/IybO/vMHZnG52XkZhHFtFnNtUT7h0BxjjaWh"
        "YyBLn5mfQ3ibMm5mQV5RrczzGtXnJCLwscqQPSs9lgE7GoqLc3JjS4iQIsKKxuaEQfQJPAZPkQyoFd9ZBo18L0HzyXcRJYSnd8lU"
        "W0pyc6ypirMJgrOSMOaOnTS0+HmGTDFbZHlb5OdzEdhim0rgWAGjz88ryn1IisBkwqwibtbZlv906sddZrPmT3QisFCP9sEefBql"
        "Em/Nq7OTHcHwJw9JWFeoPzxvNzwu5GzWJGGcknQ5FMHHcBcMC/8MHM3MV6vzM4+ScC9GW/EN8D6TOD3rIfarQLCbfGsnj+Mm5Du+"
        "wZSXz3H5eabwnWRffYxvgA0UVhwkKDdaLEajxRJtRWofwNfC9YyW5Eh4rXYDlGwYXYuvvYmEO9E7+FrYI73rd9rV76xacjF9BWgz"
        "vhaOMlqkom8MnFW9+cb+m5b1Bcj73l6E0X68GB5kWs+Xx+Hw+Rzkkr8fiBe77XY3uXhjbq7JlJtLMuxuwj+Gt5hk6WtZlTiW33GE"
        "z2F9viV7ljZF67UV06fUdG8N/jGby2oz8vMrbJEH+r0GfC+8hf8e870GfC/JsCZfg+DhLpQtfTdj6vfgfx/3xff4L7uLYngWFeFv"
        "esq0VaiAngwN01Ohgkvp3zIWChX8gP4t961QwWX0iw5bmRp4n3nie3IFUzMTVxxgSuF65kDcPDOl8jwzpbBHeheeZ/oK0GamFI4y"
        "B6bPM3kvz7MADzIffd95FmacZ6YK3mKe+Dfmmak6yzwzHfAW89OYeWY6ursJrWXaKsL/dxCZPgoVXC3NlUQThQq2SXMlQVKo4DqE"
        "/i+TccYCAHicjdFNLgRBGMbxXzEkPoK1WHSsEIyZJTZYmYSICOsx6cy0MC2tZ+EKlg7gAM4wB3EC55CU9hnEoir/vPW8z1NvFabc"
        "GRVqExhScbBgWPGIGU8Vj9r2XHHNaliseMx8OKx43ErovXJgOtxXXPvwCbOmw0PFcybDoz25a7cKma6eUqJpI67EiZ5UoiVV2lVo"
        "y/TdSBzI9eUSRwq5C6lO7N8xUOrJFVG5FH1L125sqqvryqJi4Ny6jtyV+g8pP9Xecpf/vNWxVNfApbZC07qmhoYtLbtx/8137Vvv"
        "37N/1Z5K48xZPE8+5f4/70z6/hf7Sm2XMh3H8ZXa+i8sZlfPAAB4nGNgZgCD/6kMRgwMDIwMaAAAJaMBmwAAAQAB//8AD3icJcGx"
        "CoIAAAXAezqI0NBfiPgVodAQ4iaIY0vREhL0+Tp4J7g4Fa6iErVGtFrRuYneIO4eYjSKySwWi1g9xctbfHzFZhM/f7HbJWVKOQCS"
        "nwpvAAABAAAACgAcAB4AAURGTFQACAAEAAAAAP//AAAAAAAAeJx9fA9cVNeZ9vOeO8DwH4YBAQEZhGGAYRyRgQFHRAKEGDTEUmss"
        "scYQa6011FjXGkutdamNrqXWWtf1s4mxhlhrrfGzfvn8/PxcS6211rWua62bWuq61lpLbWpd62f3d89575kBJv3d38Nw3znnPs/5"
        "9573nnPvgAAkoFd4IJpb2zuRsuyFlcvhgBNAGsQTMzoLUd455+lCtAJ//SsSABAEDNgQBzvikYBE+U1ixDcxf+O72Ijvkl54YdlK"
        "zHzR/DvnxRdeeYmWvvjip3qoZ/GKF16k1ctefnEZ9cq/G15e0b2cXnvlE8sX09ZXPrPoFdrxymd6XqHda15a8TLtBSAkB/AahNSW"
        "iDRkIBPjkIPxyEchiuFGGbzwwY9q1GIqpqERzXgSMzELz2AOPoyP4Dl0YSEWoRtL8El8Ci9jBT6Dv8Ma9GId1mMD+vBlbMYWfBVf"
        "w3b8I3ZhN97AtzCA/TiAg/gejuAY3sVx/F/8MwZxBj/GeVzARfwrruAafolf4df4D9zCbdzFMP6I+/gvPMJfSVAM2SmRUiiNMiiT"
        "simX8mgCFVExuclD5VRJk6iKqqmGglRPIWqgRmqiZmqlNppJ7TSbOmgOddJcmkfzqYsW0EJaRN1m3dDfmbVEi+kT8uwV+fdT8u8y"
        "+c1KWiXPPi3/9si/K+Tf1fRZ8b5RE7M+5lLM3djGuGWxs2NPxC2LWxZ7Lm6B+Rm3LG6NPanynL3cvt6+y3433h6/J/54QkqCJ2FN"
        "wraEB0n9ibGJq5L6k/oTNyTeSnyY1JvUn7Q7OSVwObkweSD53ZSmlK6UcylXU66m3EqtTx1MbUs9ljqYOph6Kc2dFkzblX44bX96"
        "bvrh9MPpnvQd6YfTTzrm+IYcPY7roaDjXsa2jH3OLN+Q0+N81zfkvJJZntmcuT1zIMsfCmY1ZB0MBUPBrOPjvOMaxx0adz57YeW5"
        "ynPZK7JvVJ7Lvp/TlbMq52rOndyuutjc5bnXfUO598ZvHr87L1gXm9ead7Quti4273R+fX57/u78QwUzC7oLrhbcmTA/FJywbMJw"
        "4HKhKFxR2O9C1X1XrqvX1e8acg27HhctD1wuWlc0HLg8MWHi3olHi3MDl4s9xScDlwOXi8+XNAQul3SUHCkZdGe7q9wb3LtLRVl/"
        "aVrpotKe0g2l75f1l/V7hGexZ7XnVlls2aqy/rLd5X5TdXlT+WDlufIrFeUVzRVHK89VnPHWV57ztnsPec9W+irbKk9Unqu86mv0"
        "Dflm+y75hnxDvuFJTZM6Ji2YdGrSNb/P3+bf6T8yObYqbbJz8urJW6tEVVpVWlVx1dqq7VW3qu5PsU1ZGbg8ZcuUx6FgdVr1ulCw"
        "emugKHA50Bg4HbgcuFHTWRdbs7jmcl1sza3aeXWxtStqh+pia98PLg2uDd6pi61z1q2ue60ejbn1KfW99bumOqYWT90WCk49GCoI"
        "BUOtoaOhS9Oapy2adnHacMPihg3T7Y2504um903f0WhvzG30NK5p3NZ4Z0bsjO4ZvTMuzxhuWtjU23Sh6fYTTU90PXHuidvNoea5"
        "zQebz7QEW+a2DLScas1trW7d23rqydwnq5/c+uSBNltbQduqtv62obZHT3U+tfypi0/dmdk8c8HMozMvPO15uunpE09fa29sn9++"
        "tX1r+7H24fbhWfZZebPmz1oya+2stbNem3Vi1sPZTbO7Z/fNPiC9CcEOgQIkYTU+i9XoxGfxbSqjTfQl2khfptdASALBhXo8g+dx"
        "AIcohV6ltfQ56oXBVyB6hCLMxBzMwwJ0Yyl6sAprsR4bsRV7MIBDOI5TOIcruIHbGMZ9AuWRh3xUT8vpCJ2jK/Qe3YSBDfh7fAUC"
        "feiHwJfwVQh5FYEv42sQeA3bILAJX4fAZmyHwD/gGxDYgh2w4QL+Bb+iTYjDv+IyhvBbeoKeoU0Q+HfaBAPv4Q5tQgx+hiv4NX4n"
        "v/k2DsCG/8D79Kz87qe4i99jWP7/n3iAh7RUpruFP0LgN/L/27QJNvyEyqmJNiEZp/DPVEpeaqQnaSY9TR30HHXTMnmNe/gLHtFE"
        "Mx99xLRQOlVTgObTJuTgEv4NV/FLXMcN/AF/Mn0luclHfqqlINVRPU2nZmqTvu4l+jRtQhFOYxA/xM/xC9zEn8kjveZkqqIpVENT"
        "KUTTaAa1UCs9RbNojvSVH6WPSU+5hD5Jy6mHNiERZ/AjnMdFXKMGmk0v0Iu0WOo9Sx+nT9DLUu+nzFqjYiqhTUjAD/BjnKMKaqcP"
        "USd9mJ6nTSAUYQ1exVp8Dr34PNbhC1iPL8pZ45t4A2/iW3gLA3gb38F38T0cxjv4PhHZyE7xlEBJlEO5VIhYADakoAA+NMIATT2v"
        "0FoEqJ429QREq6PVIc+pdRmo1ZoVDU6xC9QyzJZw/06AkPVvztHfp5yxXK0NGszV6oNo9bX6mMu0FDBXDKdIUgAQq7mo5R5a5fVj"
        "kIYiVKMNXeYVWq5JiJZrLdcsjpazMFrOmoe0iJadLTtBLceYxy7z9YFa9ioAiOec/RAt/S39UPFNmH0lnpTssXDAjXp0YDHWyut0"
        "SRgtXeahFbTB1tKmDlWLLVnmAWqpZhVJUhlazNQFCgCSzWs23wa12CFa7C12aU1RV22+B6P5nnlIa2pYX/MltEWcDeLX0dU2rpAw"
        "ai7VXGoesNQ2LoCt5mTNyeZtzduU2uYl5gFqXsdq0021zXOa54BqtoOal2orNYdANesgatY1d0qrg6+6BkbN0pqlzQ2cNtxvkmDQ"
        "JvxE9hzD7LvR+mmNRwHNls6abIiabFSrvvPEaRCKWZ9TpQjcB8HBFgLh0KjeWsa99VA0xumDCoGjFuP0oxCBfYF9zDgHFNjOjFmc"
        "YhsosIEtI7k24Zzk+h5z2ZEFN2rQirlYjFXYKDnnKEy7rzmbIKbdnHZTn1dBTLs8dak+L4KYNhga1OcOiGlH697T5wJi2r6GbKW5"
        "aTdomqU5W6VouA6atoEtozWfZ80JY+unoVqhervF1VAMUd1X3cdcVaDqVcyVyykEqLqbLaO5fiy5vhutLarLFWY8triqcyFm3J1x"
        "V3HNGATNeI+58lSKKQ9AM86xZSRXObe71dNML1IIPxoxx7xaaEiD2UIXIUIXQxf1+SmI0KnGBczeBgodZvYCTvG6AoAJ4bEY6sMz"
        "0fxWqEdChHpCPZpjAYzQAvNQfqtxqNHU1M48LjmCz4NCQQUARZyzGCJUHCqWtokR7HY8G628U+8pTN+iyjO9FzR1SH5ac8JFiOnL"
        "py9X3zfOA01fwDpKOMUh0PR2tujaLt0uW/ZP2v8Uo0aWuUfyrpEQU9dMz2JmG2jqEoipS6bbNPdcGFPnNtxruKfqYfrV6Vdlr1X8"
        "pdZYneoHNZzTNjNnHsTUvIZj0uaJUAWp6r/CNVN/F0PR2qX+ioRoWNmw0tJTPwijYZF5sJ6Z02eCGjpYT7nUUwNqCCkAqOCcmyEa"
        "PA0eTqf1uHuknvtSQRycKEY1mtGJbqySKuYoBK+rWgpeANU3yU9LUxVE8GTwpD4vgggeqtdzer0DIvh6iVD5G3aAgv2st1KlqBsG"
        "BXvZEh4teyHwPm36IGXBVoW6Y+rKdQOgYI38lOfFG0FBN6huh6UkmAVRt7Fuoz6PhahbHYxV6ac9BtUtYWWTVIraG6C6uWwZ7TP+"
        "U47jt/B2tNarHZAQtQO1enar3Q6jdrt5qNabtnnaZlDtBuacLFWsBtX2KACo4pxdELVdtV3SNiXcd2ob0RBxVoUbY/1X4LAG6wjs"
        "gQjsCezhcseCAltZQ4BTrFMAUBO+fmAx/NHKGuiQEIGOQIfmaIARaDAPVdbQ66ZHCniZJyg9z2ZQIFsBQB3ntEEEbAGbtNWH2atv"
        "YXLE2VV8aWxZi7Yp1C2zdBRtgKjrqlPxEIVyQXWWFwtxikWgunq26DYu7JVt/LNoPqvIp2GxFEAUFRQV6PMUiKKUmgOKdepekOsx"
        "szaoFK47CgCmh0vluojqaDXsOi4hXMddxy0O134Yrv3moWp4asPUBpBrB/PMkMzlINcGBQBNnLMHwtXjUj3siQj2TgSisjdICFdD"
        "QEe2Li8MlzdwNsCRbf3J+pOggBXZtkjfcQDkMnvXXm0DqPAeROG9gIpsW8eMqotyVO2iiJi38Dh+Hz2KDDRJGMFlk5yTnLrv+WAL"
        "zpsE81BRZH2ReYB8d1hfm9ScVJ8E8l1WAPCU9CP3QcFsCN9J30md1pz1r8AICt9+3362jooiqYOjyDfwDscso+qxepuEqN7mW6xj"
        "ifUwqtf7On2dqh7rVtetBvmaWOfTUlE3qLoL5PNpm5mzDaK6zadimfawGs8JCOpmv2lFerOxAMvRi36pI0mhUkdqUx5BVJ6vPK/P"
        "78CoPAFHtVx3A+FVtl+CqNw35ZJOdxqicntFmj4/AlHZV+3lueIAqNKKwmZziq2gym62hDWbbT+TNY+qtSkLJESlv9KvedphVBaY"
        "h6q1YFOwCVSZxFwdkt0H8j5QAPAs53RAeG94b3C68Ly8EYKeZgVj+lnVVQkjCO8B7wFLRdUgbLV3vDvMQ/Wz2nfNA+S1fPqHTHW1"
        "e2v3grzLFQB0yhliC6j2AIR3nneeTmtetcecJbxN3ia2ju5nz3E/G9D9bIQPrPIx9mmdBRBV26vUrEO1WaCqPtY3V6WY/AhUtZIt"
        "I0fkIhWvmnfyY7kmn1IILLC4Jh+GCMwOzFZcNfvlTKC45nGKfjkPKIvmSnsAIddxPmC2nzxPQ165Ihc0uU1CngdaQZODEpYSD8Rk"
        "z2SPPs+GmJwdcLOyNNBkOyubr1L47ysA+GjY+/iv4blo/dI/KCH8g359B+Q/AsN/xDxUvwzsD+wH+fcwz/NS6XaQf4sCgAWccw2E"
        "f41/jbR9LIJ9AbqisrdJiOq5fh15+WtgVDf7D/oPMrvXrGf/LmZ/QbJng6oLQP6N2gbQpEcQ1Qn+lWzTrVIgZI9bGH1kTjotIcq2"
        "+0OWhkmHYZRt8Jf7y5WG6oHqAZA/mzW8aPnBsgUgv03bzJyrIcpmThpm2+heP4t7/Tu6J44ZpZOqJQz3OvPQigphcy9Thxql1U7z"
        "ALnnsaqXTKVTHk95DHI3KQBYLL3PLZDbC+H2ulWf/bi6qu8sDHeWefAVtF6KNecx+rDWuFfeecyULU2+fglRcq1Ez6W+XhglZ0vO"
        "+tSdt5iycspKUIk1l35C6lgIKtmrAGAp52yGKOkv6ed04TpbLzV0RkQvVWhSfseXolAy3+KvfAyjZKZ5aMsdiJKgr1uNlaoboBIP"
        "q1nGKc6CSrLYMmoOpw9Jj5EQ/Q63dKFC8VV19cpeUGkHqPisxV7aCFH8bvG7zL4YVLyf2ZdzigJQ8Q62aHbHdRlB/CBaX3XflhCV"
        "/ZX9Fo/7CozKXvNQ9T75kekHK5cxl7xPnHwLVDlPAcCnOeduiMrmymZOFx4vO6WCH6q2z1jLd53c9u7FEsK9WM5U6kqdMNyd3ofe"
        "h6xh9eTVIO8t1vCK1NANcpuz2SVtM3PmQrhzvSpGWRmhIUtqOP3BKz2VS0Al7/EsZYBKzit41X0mebtBJSfkpzyf6AGVHAR5Oy3V"
        "JbshvM1etR5GZR2gki0gL6+H+Y+AvNZ62CrOsQzkdbBFa81fKrUOfrDWiisazF1xBqLiTMUZfX4MouLYpNn6fACiYsC635zkA1Xs"
        "kFDzxnpQxUYJpdUOqljNWlfzFRYrAPhs2BNXtGNatJ5VUSMhKmoqarSGYhgVxeahWnXSnkl7QBUO5nlVKtsCKn+sAEgPBlD5bYjy"
        "2+W3pe1zYfby82jUHqVIjuY56DavU35UwddusZfvg/CFfNonl2+H8HnL9VpZeR+EL688hWsoFuSzIqfPc4puUOVDtujWyvVAUDPP"
        "BSPigPIqhcq5mqMIorK1slVx+PaAKmuY4wucwvQixWzRHPYNEPTEqOh1RI8oG1Tw8YqQ+yKozCw/r4h5fKCyfSAfxyAlraCy7SBf"
        "A/fWdaCyPhlNs9ayVRC+Al8B+6P70j8qrV/kFJ2gykdsGentmvR6XnzU9gHIY46WAxNus74tCt5dFr+nF8K72btZny+H8K71cPkq"
        "F4O8lk/6e07RDvLOZ0t4NM2GoK5Rc3WrFd14smF4sr1uL0dAnlgJ4Yn1OnncPwJ5rf2WL0nLbVDpEKhiWNtM73seovR8xTVp2xjm"
        "zzsPQS9FxNAjVtxKt0uIir0Ve7Wn3wCjYqt5aMsKGBXrKtaVqtoS3iXeJaCK5bCejTCkH6KK+QoANnHOIERFa0UrpwurCkLQgugR"
        "TKmQEAWzS9dojzwMoyBUuqR0iVJQcbPiJqh0Liv4BznmL4IKskClTdpm5jxqRkylPraNjGDm0iYVwcg9scKonsQhIfJPVji0JwGM"
        "/IMVqACrmVcxD1R+l9V8ReZrBuVvBJVf1TZzfA1C5K8sH5S2/pG9Fn/Re2VR5+gyJ+MBj5lboDKb/LT66PsQZVfKlFem8lOgsjOs"
        "aSun4HEpLeHoaK30+L8c60M8r2tYHP0Qnn5PP3MsAHmsXaBteqRIAPh62Fd6OjEt4qwVt6PVtscvIcqcZXrlwFMAo0yYh6rtsttl"
        "t0GeYWb9hqyLyyDPNQUAO7j33YDwnPGc4XTh2t4sy3s9qoKtEqL0oEf3f886GKW7POs861jBkrIlsoxKwU6poBNUugrkma9tkOUU"
        "pYs8qv//05iYLCjb+w2yf7BnLekAeQSoWMXJVHpPoZhXz4rblTcoVjMNjU8DlV4EFeuZpvQURLG39JQ+PwxRnFecxx5nF6jYmmn+"
        "B6foB018yBatOeOE1ByKGj92aVgs7RCl7aV6/isNQZSGJvJemccNKrXWHb/JKXIVALwe7iml5hqsdf/pRhAzpe/aIGeZmxLCfdOt"
        "9sOoaBDkvgThvuTW6yHuUzDcp8xDWw7BcB9yH5qYq9qzdEfpDhk/Kj17ZIk2gNyvKQB4k3OugnCvcqtoaW9YpXs+qqJGuM0SouSi"
        "W+9TuqtglJx0V7mrmD3XLLW7kNn3SfZYUMlOkDtJ28x47QFESV+JWjt5K9wytibZMrXRWqbklOpDJad45m1k6JXnEj9EyZ4SXnl2"
        "bwaVWCvPb3MK885kHVs0q3FOjqKrY71G8TUF1zGLo/gchGvAxbsAbk/Emui3OcV+kKuPLaPGCX4hx8luns1HcvUoFOr2Ll4IUXi6"
        "8DSX9zio8AhzfYdTNIAK97BlNNc15kqIVpvFQoPZJt6DmHhv4j19PgQxcai4k9kbQBMvMvt3OcVJBSBi/5km7kPt2NJhoQZfHx0Q"
        "6EAHj/73QGjk6x/mFD4G8E74+nBG7kogFnfkGuI3o/XaiXkSYmLexDxdrgQYExPMQ/Xa4u7iblDRA+b+n1JNB6johgKAo7zufgGi"
        "6ELRBWn7flhD0REEo67k71ZwaQ9WtAXC5XV59XkvhCtvwny+E7oKclke7H9xii5Q4UO26BaOWyxb+Eq0Mhd5JETh4AS901iUBaPw"
        "SMG9At5pnNgzsQdUYO00/m/JbjJtARWc0zZzJf4aROGagmNsG71usgk/l+smu/Em9+nRq/s7JYRrZ5G+K3VthOHa6Hro4rvSoqGi"
        "IZDLuiv9P7IU50GuRSDXJW0zc86GcM12qT53YkyP/zfu8fZw27iy8bvo6znOQxKG85DzUL5eLXHugs25y7kr/0y+ugc0iprNA5Rv"
        "jb2TUrPP3KNxrgDl79ZWKsoGObsgnF35KnL9f3zVVhjOVmdr/gppPRURsdggqPKDolpnkoRwJuWrlUfKOwjKeAiR8TDfbWnOuAUj"
        "41a+M19FGsK11bUVlG/F2qdlO/SCMk6B8u5qm5nzIETGwTwV2f0goj6XQ9CkaPdiGWsU8vT6b8ZSiLztebz+68oC5Vnrvz/kFG2g"
        "vJVsGdlmVXr9NxwpRqxpZCRJGBlJmVszdRTjeADD8cDxIJNXVgr3mD4w07qL+ZGZ0+zJjougzHnaZuY8AeE4kalWVs6OagVvRBQf"
        "ocGxUcJwbJwwc4Jew3KshOFY6Vg5oYY1FBQWgCZY6xLnpIYEkGM2aEKatpk56yEc9QXqfu8nEfXxGIJ8ERoiPInDpuB8zeJPfx/C"
        "ucap7yvSb0A4l45XeyU0oR/knM9afsopToGcbWwZ2QqlHK+/Ez1eT+9TKGjTbKsgCoK5e/T5YogCT4GH2R2gAmtN9l84RTOoIJYt"
        "I9n93AfszD5mDSI9VoP50u5DpN1PUyualHsflHZTwvr+MkTa5QK1d0kF60Fpg6znZ5ziiAKAS2FvkbYTiRFnm/HJCJ+m1zhz+0CO"
        "RxCORzkcazhua1j94yqE46qDVyELTMtZVnCZUxxTAKTfYk7HbqRG+Kug7IUrJGsayNEHw9Hn6MvhPTDHCgnhWOFYoZkXwnAsNA/V"
        "M/M35G+Q/VCx/9zMl98j+6EEgKuc0w3hcDvc0vaLCE0JSAufpT/ieWeEX8jt0GAduY0QuY25jey3HoNy/azh3zlFgQKA98LXz7Wh"
        "MXyWcx+3ovXJnOsK45ssvpwLEOOrxlfp85MQ44vGb2P+XtB4a4XsOqfYDRpvWUbewQ7xiNiNN8eWNadbYbzeDcrphBjvGc/9P88B"
        "Gm/1/yFOUQUaH8uW0fPWDcn1Jt89jeDKfqAgCi2u7FsQIk3wSB+/D2Q6ennNG5xiEER32TKyXL/icu2KVi7q0mAuaoegdrLuyOpB"
        "FGKum5yiXAGQT6xwq1EaokadeKiQo592w22InLs5d/X5VYic97J43y33DCjnPDP+hlMcA+UcZ8vImnRrT5IbLRbBWgmBtVir+cy9"
        "jqXykKMld26uuUdp7d38Vqpokk9nKgB3OKcfAn74pe13I+LTCB+CWHzajE9Z0ciYmK+ZPazVVENkX8/mp6FyzoKyL7CS33MKByj7"
        "BFvMuHfXmN50iZ9xiNKbclI0rN70GCL7cfZjZpwHyrZWf/7AKa4pALgXLlf2KbREnB3BpWg1np0iIZwrsjXjuEcwnAvHPRr3SNV4"
        "9o3sG6Bxt5n1fZnvAshZDxp3WdvMnKcgnO5xKnr605g1iOmy3G9zuUcpyVglIZLbMlbpyKUbRnJNRndGNyuZnz0flDGHlfxZKmkF"
        "JaeBMhq0zcxZDpH0KEP1+wcRcfnrUsnsaAoc70uIccLxvvbVQzCyhh1DDvU8phh3ZdwVkMNq84dmvnGnQVlnQY7j2mbmHIDIOuoY"
        "kLa/RCgYkApeGBHzzkY31kgNPRJGVm9Wr0Ovtjm6YMtamrXUcclxiXV0jOsAOU6yjv8vbaFxIVBWE8hxQFtpnBuU5YXI8jq2S+tj"
        "vqYdRlZWVpZjHacdfefwMV6vtI/YcR0R/WYUgDIvQGRecNSr/pl5QkJknnDonffMAzAyDziyHOpJS5G1LWubjJakdpL5staBMs0o"
        "ZljbzJwrIDJXpMu+TRQRDe6WdTg13L8zm/HFaG2a6ZMQ6TvS9XOAmXkw0vvMg/XYsmyg9JWsx5D5hkHpCxUAsvFdwhBEent6O6cL"
        "60mReqLuD6VnSQjngfQsHY3ZYDh3ptvS1f2fyFyfaUZA91hBrFSwHORcCUp7T9vMqOgshHNhmoyMKS6izeQ6I7VEU5C2TUKkbXOW"
        "6/hrPYy09c5sZzYrQKZZvlhWEC/vbe6A0rpAGfe0zczZBpHWlqFUJYwa423av0e910xLkBBpCfHdlpLUBzBSH8TPiZ+jlDhXOVeB"
        "4nmlgZKkkkWg1IugeK+2mTlPQKSeiJdPD1JyRGs4IejJiDu2EbFqap+C/bpWsArCfsGun2hNXQxhP5mqn9FKnQthP5SinpaijMsg"
        "++usLpVTVIPsW9gysk0ao+88pMqkEPb5qbB4Uu7CsLel3E1Rc63IWJaxDJRyjbnkOw4Z80D2IlDKGW0zcx6BsKekyGiZHGP87gy+"
        "d4gPj5eUXqyPNv8nDyvYqy1Vydch7MX2Yn1+AcLuTOH533EGZLdGMr/7kHwQFHePLVpLjNwbp49Hb5W44xryuslLQHEHJJg3bhdE"
        "3K44vWsWtxkibnPySdbRCIpbyzr4jYi4pQrmxBQueVwHXozWIkn3JURcffJyiyPpBow4T3JXsoq3RPrV9Kug5JnMkyPH9yAoToCS"
        "a7TNzLkfIvZuchHbRvrWJSP2gpKi10hsUCFJ9UNKmguK9chPdX4CFJsNSmq11MbaIZJqktT9LqX7QEluVjpepYi5CUpysmWU78CZ"
        "aLUSc1hCJF5P1OMl5nUYiefNQ9VK2um006DE48yVL0f6IVDigALM2yuVczFE4rbEbZxudFz0I+6nUZ+eTO2WEIlzE/Uuc+ocGInN"
        "5sFK6tPqQYlVrKRQKnGDEgsUzAUqzpkNkZiQmMDpRo+YBvZiEU+hJlzCF6LpSjghIWz9IsHSlXAAhq2XHpDaPxOpe1L3gOgm65oo"
        "y7MFZJsHoovaZuZcAWFrphNsG7OaR+38FNQH7CEm+CVESgPpCDqhAEaKl5YSR9CpzlQniDiCphLLH6XEgqhZ20yXfwMi+R752TZW"
        "zfMcIXyAGtyVEMmHEnJ1BH0NRvLuBHuCXalJ6UvpA8XfZzXynYqUFaDk1aD4IW0zv90Dkdwdf55to9VMjohXoqtRq9tC3IzXe+3m"
        "c6niUvyaeLVOI5IfJD8AxfN7AFQmfdENkDgIiu/UNsi7CCF2xjeyzbyDKByjyRPx1Fph9BjK3ishxCmhd43sy2CIQ+ahLfNhiN1i"
        "t/0i6+xI7gCJzayzQuoMgcRqBYC8nLMQQnSLbk43uqd/gp/VSoo2G9ARBaFXMmkvhMgSOpKhbRAi1s7RX9K7ILJa0scpVoDoBlvC"
        "c7R67+RstHaiQxKCDsXd0Dy7YdDuuItxXP6kjqQOUBzHv+SX7CHzTX81b7DNzNltPg8dJ58Wo8kR5Td3ontk+1j3xDX4fJR77iKF"
        "OO11yAER1xrHz7Ykmv6fn22hKdw3hkFxxWwZWePL9XpqUpT7zaMMvYOHfRCott40TJwfftOQ+F0NbLDeNKSAvN98ZxTjMr12GI3R"
        "umvW66bmHS7qwS2acAuEcmasDd/hqvf1qFb2+yT5N2dM3/qULGlStPdxLd747ZG88X3x/AZfQg8onp8dp7owb3w3W0zGlFGMn9bR"
        "Z0rUucwpISgUo8d/jPmEa3nMmhge//EP4h+AYqzxP9XMF38DRDZQTKe2mbcEZyAwHNPIttEjfx57I4r+5LRtowL0CLethsDrUE8/"
        "ULz5VCG/J0XTOIW57tHLlpEl/wiXnKJxWXVt2xZZ17YNNn7+L94Gsll3P9PDdW1bxBazrmlM605hxqiRvjEgIShk0+tixnazrm0p"
        "NrXSIOyb7ZtBxiNmlm+s2FerujZuaZuZs8usa+MS20bX9Ue5rm3R69rIUwjXtZEUWdd2W0RdP6FSiNu6rp8YVfL5XNe2v1XXhiey"
        "ro1sg9+CNf2Qwc+dU0u4rsV9tpAq/6i6rmHGqHUtQhKCQuKIxSrKzboWe4Ra/xZxhXGFIGGV8kmpJUlxibXaZnq3YbOuxRK2ja7r"
        "OTyjvRW9rtl3R9Q1vR5Z17E7Iur6KU7Rq+v6qVElf5Z911t/q67peGRd0wHi965ivSDip9/p6XBdy9+8MC1mn35rdF3jJjNGrWtc"
        "kDCf+9N7LTgBg/xUQ7zTFHMkxpw3LT89S/qe12GOTXPd1bIp3y1wH4/YNrquP8l1/Xb0uta+++gI370P/ORLjHm3zG9c0zMRvnsD"
        "W0hpGlH+pVzjb/9Nxg+YLWzvRswWz46ZLZ6VNf625I0fU+9/Zt4oT17Y1imE50VbT+S8aGuKmBf5PRrbbD0vfkjyfncM428k4wC+"
        "G4UxRSHMaDyOZDQuRDB+mFNc04wflozfG8N4mxm/F8VL7WLoSNnYDGEkGAnMuAAkHjLjRzjFUpC4xZbRXLeY6ztRuPwKEaUrjCyd"
        "uBdRuufYozzWpXtOlu7NkYzyt1bkLgkGosWS4jhDryyIAxCiWOiVBbELQjhFLmtYDhLWysJHOcUaEN1jy+jy3uPyfn9seUWjQri8"
        "wj+ivCKivM9zihRd3udled8YVd47XN43uLwj/eB5hTAjnYhkpP4Ixo9xil2a8WOScfcoxt/qPa9ojLw3FMHYPoKxIILxhfDeEDO+"
        "IEelfUyt/kHVavQ1e9nHbkFgIfRqmdw9nY1O8BuN0h8R+I1Gkm8AySdCPdazQ8RvAGEXBJzq1xnoRVkD35d/I5+cUr/Y8Uf9Dtx3"
        "RrV3q7z+TIbe60Q9BBrBe52yzLzXSS/Jkm8a462kHYfl34FRLfFTbokBHJbspjVPXnmnhLryxzXXRrYsgZDXq1PnfMU0xKAj4veY"
        "YvCM/gWmyKub6UOyFc1rLdVXtzzuJ82r05fotYirm/tbSdL+KvWOssdILc9ojmJ5RaesN/UJWi7TPKe/qdHfvCy/yY+4ohNxI64f"
        "K1N8K8J2IGLnTSAPifgK+vFVbMXXsA1fx3Z8AzsoHQICa/BF042TDQmw6St4pVLTW8UiRT77+jZ68Y/y04xjbPgntpnt8yo+N6p0"
        "Xllnqr4+I9OYfcOqyTz9jWmXCmQaF56P0J0CG/+a1mclo/r1rOcjVDr500bm72I8L/cAKeLXOFSbf3tEmx/QbR5Zhwky55r/BmKP"
        "MZ94nC3LMQ6CYBQE4W8fxNhBQUVt5aFMrICEkoRreCArT2b843YzmRVxVZh0uKlzWY9gO557BnExu7em0udFHuRDe/xdvRtHZfRb"
        "+AJ0Nwc3AA=="
    ),
}


def gif_page():
    """Le générateur de GIF (caché), embarqué dans l'appli."""
    html = zlib.decompress(base64.b64decode(GIF_Z)).decode("utf-8")
    # polices embarquées : la page marche sans connexion
    html = re.sub(r'<link[^>]*fonts\.(?:googleapis|gstatic)\.com[^>]*>\s*', "", html)
    face = "".join(
        "@font-face{font-family:'%s';font-weight:%s;src:url(data:font/woff;base64,%s) "
        "format('woff')}" % (fam, weight, GIF_FONTS[key])
        for fam, weight, key in (("DM Sans", "400 600", "dm"),
                                 ("Bricolage Grotesque", "600 700", "bric"),
                                 ("JetBrains Mono", "400 500", "jb")))
    html = html.replace("<style>", "<style>" + face, 1)
    return html.replace("<body>", "<body>" + GIF_SHIM, 1)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body, kind="application/json", headers=None, code=200):
        if not isinstance(body, str):
            body = json.dumps(body)
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def is_local(self):
        return self.client_address[0] in ("127.0.0.1", "::1")

    def authorized(self):
        if self.is_local():
            return True
        eng = self.server.engine
        if not eng.remote["on"]:
            return False
        found = re.search(r"sapin_auth=([0-9a-f]+)", self.headers.get("Cookie", ""))
        return bool(found) and found.group(1) in eng.tokens

    def state(self):
        st = self.server.engine.state()
        if not self.is_local():
            st = dict(st, remote=dict(st["remote"], pin=""))
        return st

    def do_GET(self):
        if not self.authorized():
            if self.server.engine.remote["on"] and self.path == "/":
                return self.reply(PIN_PAGE, "text/html")
            return self.send_error(403)
        if self.path == "/":
            self.reply(PAGE, "text/html")
        elif self.path == "/state":
            self.reply(self.state())
        elif self.path == "/frame":
            self.reply(self.server.engine.frame())
        elif self.path == "/gif":
            self.reply(gif_page(), "text/html")
        elif self.path == "/journal":
            self.reply(self.server.engine.journal_text() or "(vide)\n",
                       "text/plain")
        elif self.path.startswith("/export/"):
            data = self.server.engine.export(self.path[8:])
            self.reply(json.dumps(data, ensure_ascii=False, indent=1),
                       "application/json",
                       {"Content-Disposition": 'attachment; filename="sapin-%s.json"'
                        % self.path[8:]})
        else:
            self.send_error(404)

    def do_POST(self):
        if self.headers.get("Content-Type") != "application/json":
            return self.send_error(400)
        eng = self.server.engine
        try:
            size = int(self.headers["Content-Length"])
            data = json.loads(self.rfile.read(size))
            if self.path == "/pin":
                return self.check_pin(data)
            if not self.authorized():
                return self.send_error(403)
            if not self.is_local() and data.get("do") in ("audio", "remote", "tz"):
                return self.send_error(403)
            if data.get("do") == "audio":
                eng.hear(data)
                return self.reply({"ok": 1})
            eng.action(data)
        except (ValueError, KeyError, IndexError, TypeError):
            return self.send_error(400)
        self.reply(self.state())

    def check_pin(self, data):
        eng = self.server.engine
        if not eng.remote["on"]:
            return self.send_error(403)
        ip = self.client_address[0]
        count, until = eng.pin_fail.get(ip, (0, 0.0))
        if time.time() < until:
            return self.reply({"ok": 0, "wait": int(until - time.time()) + 1},
                              code=429)
        if str(data.get("pin")) == eng.remote["pin"]:
            eng.pin_fail.pop(ip, None)
            token = secrets.token_hex(16)
            eng.tokens = (eng.tokens + [token])[-10:]
            eng.save()
            return self.reply({"ok": 1}, headers={
                "Set-Cookie": "sapin_auth=%s; Path=/; Max-Age=31536000; HttpOnly"
                              % token})
        count += 1
        eng.pin_fail[ip] = (count, time.time() + 60 if count >= 5 else 0.0)
        if count >= 5:
            eng.pin_fail[ip] = (0, time.time() + 60)
        self.reply({"ok": 0}, code=401)


PIN_PAGE = r"""<!doctype html><html><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sapin Studio</title>
<style>body{background:#0d0f1c;color:#eef;font:18px system-ui,sans-serif;text-align:center;padding:60px 20px}
input,button{font:inherit;border:0;border-radius:12px;padding:14px;margin:8px;background:#222643;color:#eef}
input{width:7em;text-align:center;letter-spacing:.3em;font-size:26px}button{background:#e0334c}</style>
<h2>🎄 Sapin Studio</h2><p id="t"></p>
<input id="p" inputmode="numeric" maxlength="4" autofocus><br>
<button id="b">OK</button><p id="m" style="color:#ffb3b3"></p>
<script>
const L={fr:['Code à 4 chiffres','Code incorrect','Trop d\'essais, attends'],
en:['4-digit code','Wrong code','Too many tries, wait'],
es:['Código de 4 cifras','Código incorrecto','Demasiados intentos, espera'],
de:['4-stelliger Code','Falscher Code','Zu viele Versuche, warte'],
pt:['Código de 4 dígitos','Código incorreto','Muitas tentativas, aguarde'],
it:['Codice a 4 cifre','Codice errato','Troppi tentativi, attendi']};
const l=L[(navigator.language||'fr').slice(0,2)]||L.en;
document.getElementById('t').textContent=l[0];
async function go(){
  const r=await fetch('/pin',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({pin:document.getElementById('p').value})});
  if(r.ok)location.reload();
  else document.getElementById('m').textContent=r.status===429?l[2]:l[1];
}
document.getElementById('b').onclick=go;
document.getElementById('p').onkeydown=e=>{if(e.key==='Enter')go();};
</script></html>
"""


PAGE = r"""<!doctype html><html lang="fr"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sapin Studio</title>
<style>
*{box-sizing:border-box}
[hidden]{display:none!important}
body{margin:0 auto;max-width:520px;background:#0d0f1c;color:#eef;
font:16px system-ui,sans-serif;padding-bottom:84px}
button,select,input{font:inherit;color:#eef;background:#222643;border:0;
border-radius:12px;padding:11px}
select{-webkit-appearance:none;appearance:none;padding-right:44px;
background-image:url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='24' height='24' viewBox='0 0 24 24'><path d='M4 8l8 9 8-9z' fill='%23ffffff'/></svg>");
background-repeat:no-repeat;background-position:right 12px center;
background-size:24px 24px;min-height:46px}
button{cursor:pointer}
header{position:sticky;top:0;z-index:5;background:#0d0f1c;padding:8px 12px;
border-bottom:1px solid #262a4a}
canvas{display:block;width:100%;height:30vh;min-height:170px;max-height:300px;
background:#05060d;border-radius:14px}
#meter{height:64px;min-height:0;max-height:none}
#viewbox{position:relative}
.vbtn{position:absolute;top:8px;height:34px;padding:0 13px;border-radius:17px;
background:rgba(13,15,28,.78);border:1px solid #4a5090;font-size:14px;font-weight:600}
#djwarn{position:fixed;inset:0;background:#000b;z-index:60;display:flex;align-items:center;justify-content:center;padding:20px}#djwarn[hidden]{display:none}#djwarn>div{background:#1b1e3a;border-radius:14px;padding:18px;max-width:380px}#helpbtn{left:8px}#viewtoggle{top:auto;bottom:8px;left:8px}#vprev,#vnext{top:auto;bottom:8px;padding:0 11px}#vprev{left:98px}#vnext{left:146px}
#viewbox.min{display:flex;gap:5px;flex-wrap:nowrap;padding:6px 0}#viewbox.min canvas{display:none}#viewbox.min .vbtn{position:static;padding:0 9px;font-size:14px;white-space:nowrap}#viewbox.min #vprev,#viewbox.min #vnext{padding:0 8px}
.foldh,summary{cursor:pointer;user-select:none;display:flex;align-items:center;justify-content:space-between;gap:10px;min-height:46px}.foldh::after,summary::after{content:'';flex:none;width:28px;height:28px;background:url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='24' height='24' viewBox='0 0 24 24'><path d='M4 8l8 9 8-9z' fill='%23ffffff'/></svg>") center/24px 24px no-repeat;transition:transform .15s}.fold.shut>.foldh::after,details:not([open])>summary::after{transform:rotate(-90deg)}summary{list-style:none}summary::-webkit-details-marker{display:none}.fold.shut>.foldbody{display:none}
h3.foldh,details>summary{background:#1b1f3d;border:1px solid #333a70;border-radius:12px;padding:0 6px 0 14px;color:#eef;font-size:15px;font-weight:600;text-transform:none;letter-spacing:0}
h3.foldh{margin:18px 0 8px}.foldbody{margin-top:8px}
.foldnow{margin-left:auto;font-weight:500;font-size:14px;color:#aab0e8;overflow:hidden;white-space:nowrap;text-overflow:ellipsis;min-width:0}
main section>h3:not(.foldh){border-top:1px solid #262a4a;padding-top:14px;margin-top:22px}
main section>h3:first-child{border-top:0;padding-top:0;margin-top:18px}
.fold.small>.foldh{font-size:14px}
#remotepin{flex:none;width:9em;font-size:26px;text-align:center;letter-spacing:.3em}#langbtn{right:8px}
#nowbar{display:flex;align-items:center;gap:8px;margin-top:7px;min-width:0}
#nowbar .lbl{font-size:11px;text-transform:uppercase;letter-spacing:.04em;
color:#9ea6ff;background:#1b1e38;border-radius:8px;padding:3px 8px;flex:none}
#nowname{font-size:15px;font-weight:600;overflow:hidden;white-space:nowrap;
text-overflow:ellipsis;min-width:0}
#langmenu{position:absolute;top:46px;right:8px;background:#1b1e38;
border:1px solid #3a3f6b;border-radius:12px;padding:6px;z-index:6}
#langmenu button{display:block;width:100%;margin:2px 0;text-align:left}
#langmenu button.on{background:#4a55d6}
#help{position:fixed;inset:0;z-index:30;background:rgba(5,6,13,.97);
overflow:auto;padding:16px}
#help>div{max-width:520px;margin:0 auto;line-height:1.45}
#help h2{margin:6px 0 8px}#help h3{margin:18px 0 4px;color:#9ea6ff}
#help p{margin:4px 0}
#slots .slot{display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin:8px 0}
#slots input[type=time]{width:132px;padding:9px 6px}
.modal{position:fixed;inset:0;background:#000b;z-index:90;display:flex;align-items:center;justify-content:center;padding:16px}
.modal .card{max-width:420px;width:100%}
.modal button{width:100%;margin-top:10px;padding:12px}
.moodgrid{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.moodgrid button{margin-top:0;padding:16px 6px;font-size:16px}
.moodspark{display:flex;flex-direction:column;justify-content:center;font-size:14px;color:#a9aed0}.moodspark label{margin:0 0 6px}
.modal .skip{background:transparent;border:1px solid #30365f;color:#a9aed0}
#slots .slot>button:last-child{margin-left:auto}
#slots .days{display:flex;gap:4px;width:100%}
#slots .days button{flex:1;padding:8px 0;font-size:13px;background:#1b1f3a;border:1px solid #30365f;color:#a9aed0}
#slots .days button.on{background:#ffd54a;color:#1b1500;border-color:#ffd54a;font-weight:700}
.livebar{display:flex;gap:8px;margin-top:8px}
#updbanner{display:flex;align-items:center;gap:10px;margin-top:8px;padding:8px 12px;border-radius:12px;background:#17361f;border:1px solid #2f7a48;font-size:14px}
#updbanner[hidden]{display:none}
#updbanner a{color:#9bf0b5;font-weight:700}
#updbanner button{margin-left:auto;background:transparent;border:0;color:#cfe;font-size:18px;padding:4px 8px}
#live{flex:1 1 0;min-width:0;font-weight:700;background:#c62f45;border:1px solid #c62f45}
#moodbtn{flex:1 1 0;min-width:0;font-weight:700;background:#3a2f7a;border:1px solid #6f5fd0}
#live.on{background:#178a47;border-color:#178a47}
#status{font-size:13px;color:#a9aed0;margin-top:5px;text-align:center}
main{padding:0 12px}
h3{font-size:13px;text-transform:uppercase;letter-spacing:.08em;color:#8f95c0;
margin:18px 0 8px}
.card{background:#171a30;border-radius:16px;padding:12px;margin-top:10px}
.row{display:flex;gap:8px;align-items:center;margin:8px 0}
.grow{flex:1;min-width:0}
.chips{display:flex;gap:8px;flex-wrap:wrap}
.on{background:#4b55d6}
#grid{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}
#grid button{font-size:12px;padding:8px 3px;line-height:1.25}
#grid i{display:block;font-style:normal;font-size:26px}
label{display:block;margin:10px 0 0;font-size:14px}
label b{float:right;color:#9ea6ff}
input[type=range]{width:calc(100% - 44px) !important;padding:0;
margin:6px 44px 2px 0;background:none;height:30px;accent-color:#6d77ff;
touch-action:pan-y;display:block}
input[type=range].hue{-webkit-appearance:none;appearance:none;height:30px;border-radius:15px;margin-top:8px;background:linear-gradient(90deg,#f00,#ff0,#0f0,#0ff,#00f,#f0f,#f00)}
input[type=range].hue.whitebar{background:linear-gradient(90deg,#fff,#fff)}
input[type=range].hue::-webkit-slider-thumb{-webkit-appearance:none;width:36px;height:36px;border-radius:50%;background:#fff;border:3px solid #222;box-shadow:0 1px 6px #0008}
.dot{display:inline-block;width:28px;height:28px;border-radius:50%;border:3px solid #fff;vertical-align:middle}
#bubble{position:fixed;left:0;top:0;width:70px;height:70px;border-radius:50%;border:5px solid #fff;box-shadow:0 4px 18px #000a;pointer-events:none;z-index:30;transform:translate(-50%,0) scale(.2);opacity:0;transition:transform .15s ease-out,opacity .15s}
#bubble.on{transform:translate(-50%,0) scale(1);opacity:1}
input[type=checkbox]{width:24px;height:24px;accent-color:#6d77ff}
.swatch{width:48px;height:48px;border:3px solid #444a78;border-radius:50%;
padding:0}
.swatch.on{border-color:#fff}
#families{margin-bottom:8px}
.themes{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}
.themes button{font-size:13px;padding:8px 3px}
.trans{margin:6px 0 0 24px;border-left:3px solid #4b55d6;padding-left:10px}
.trans select,.trans input{padding:8px;font-size:14px}
.rb{background:conic-gradient(red,#ff0,#0f0,#0ff,#00f,#f0f,red)!important}
nav{position:fixed;bottom:0;left:0;right:0;display:flex;gap:6px;padding:8px;
background:#151832;max-width:520px;margin:auto}
nav button{flex:1;font-size:11px;padding:8px 2px}
nav i{display:block;font-style:normal;font-size:20px}
</style>
<header>
<div id="viewbox"><canvas id="view"></canvas>
<button id="helpbtn" class="vbtn" title="Aide">❓ Aide</button>
<button id="viewtoggle" class="vbtn" title="Aperçu">Réduire</button>
<button id="langbtn" class="vbtn" title="Langue">🌐 FR ▾</button>
<button id="vprev" class="vbtn" title="Effet précédent">⏮</button>
<button id="vnext" class="vbtn" title="Effet suivant">⏭</button>
<div id="langmenu" hidden></div></div>
<div id="nowbar" hidden><span class="lbl">En cours</span><b id="nowname"></b></div>
<div id="updbanner" hidden><span>Nouvelle version disponible : <b id="bantag"></b></span> <a id="banlink" href="#" target="_blank">Télécharger</a><button id="bandel" title="Fermer">✕</button></div>
<div class="livebar"><button id="live">Allumer sur le sapin</button>
<button id="moodbtn">✨ Ambiance rapide</button></div>
<div id="status"></div>
</header>
<main>
<section id="tab-fx">
 <h3>Calques (effets superposés)</h3>
 <div class="chips" id="layers"></div>
 <div class="row" id="moderow">Mélange<select id="mode" class="grow"></select>
 <button id="layer_del">Retirer</button></div>
 <div class="fold" id="fold_fx"><h3 class="foldh" data-k="fx">Effet<span class="foldnow" id="foldnow"></span></h3><div class="foldbody">
 <div class="chips" id="families"></div>
 <div class="row"><button id="star" class="grow"></button>
 <button id="musicstar" class="grow"></button></div>
 <div id="grid"></div></div></div>
 <h3>Couleurs</h3>
 <div class="card">
  <div class="chips" id="colors"></div>
  <div id="picker" hidden>
   <div class="chips" id="presets" style="margin-top:12px"></div>
   <div class="row" style="margin-top:10px"><label class="grow" style="margin:0">Couleur sur mesure</label><span id="huedot" class="dot"></span></div>
   <input type="range" id="hue" min="0" max="359" class="hue">
   <label>Plus ou moins de blanc</label>
   <input type="range" id="white" min="0" max="100" class="hue whitebar">
   <div id="bubble"></div>
   <div class="row"><button id="delcolor" class="grow">Supprimer cette couleur</button></div>
  </div>
  <div class="row"><input type="checkbox" id="rainbow">Tout en arc-en-ciel</div>
 </div>
 <div class="fold" id="fold_gen"><h3 class="foldh" data-k="gen">Réglages</h3><div class="foldbody">
 <div class="row"><button id="random_effect" class="grow on">🎲 Aléatoire pour cet effet</button></div>
 <div class="card" id="sliders">
  <div id="w_origin"><label>Point de départ</label>
  <select id="origin" style="width:100%"></select></div>
  <div id="w_flow"><label>Écoulement</label>
  <select id="flow" style="width:100%"></select></div>
  <div id="w_direction"><label>Orientation</label>
  <select id="direction" style="width:100%"></select></div>
 </div>
 <div id="bgbox">
  <h3>Fond (derrière l'effet)</h3>
  <div class="card" id="bgcard"><div class="chips" id="bgcolors"></div></div>
 </div>
 </div></div>
 <div class="fold" id="fold_spark"><h3 class="foldh" data-k="spark">Scintillements</h3><div class="foldbody">
 <div class="card" id="sparkcard">
  <div id="sparkopts">
   <label>Couleur des scintillements</label>
   <div class="chips" id="sparkcolors"></div>
   <div class="row">Couleurs<select id="spark_cmode" class="grow"></select></div>
   <div class="row">Style<select id="spark_style" class="grow"></select></div>
   <div id="w_spark_dir"><label>Orientation</label>
   <select id="spark_dir" style="width:100%"></select></div>
  </div>
 </div></div></div>
 <h3>Garder cet effet</h3>
 <div class="row"><input id="favname" class="grow" placeholder="Nom (facultatif)">
 <button id="fav_save" class="on">⭐ Enregistrer</button></div>
</section>
<section id="tab-random" hidden>
 <h3>Effets où le hasard pioche</h3>
 <div class="card">
  <div class="row"><button id="pall" class="grow">Tous</button>
  <button id="pnone" class="grow">Aucun</button></div>
  <div id="themes" class="themes"></div>
  <div id="pcount" style="font-size:13px;color:#a9aed0;margin:6px 0"></div>
  <details><summary>Choisir effet par effet</summary><div id="plist"></div></details>
 </div>
 <h3>Style</h3>
 <div class="card" id="gauges"></div>
 <div class="card">
  <div class="row">Calques par effet<select id="rlayers" class="grow">
  <option selected>1</option><option>2</option><option>3</option></select></div>
  <div class="row"><button id="surprise" class="grow on">🎲 Un effet au hasard
  </button></div>
  <div class="row"><button id="rsave" class="grow">⭐ Enregistrer l'effet affiché
  </button></div>
 </div>
 <h3>Créer un spectacle au hasard</h3>
 <div class="card">
  <div class="row">Nombre d'effets<input type="number" id="rnumber" value="300"
  min="1" max="1000" class="grow"></div>
  <div class="row"><input type="checkbox" id="rauto" checked>Durées automatiques</div>
  <div class="row" id="rsecs" hidden>Secondes par effet<input type="number" id="rduration"
  value="30" min="3" class="grow"></div>
  <div class="row"><button id="show" class="grow on">Créer et lancer</button>
  </div>
  <div>Remplace la liste de lecture actuelle. Avec des thèmes, la durée de
  chaque effet varie autour de la valeur choisie.</div>
  <div class="row"><button id="ssave" class="grow">💾 Enregistrer ce spectacle
  </button></div>
 </div>
</section>
<section id="tab-music" hidden>
 <h3>Mode DJ automatique</h3>
 <div class="card">
  <div class="row"><button id="djon" class="grow"></button></div>
  <label>Sensibilité <b id="gainv2"></b></label>
  <input type="range" id="gain2" min="0" max="100" step="5" style="width:100%">
  <div id="djmicmsg" style="font-size:13px;color:#ffb3b3"></div>
  <div id="djnow" style="font-size:13px;color:#a9aed0;margin:6px 0"></div>
  <div style="font-size:13px;color:#a9aed0;margin-bottom:6px">Thèmes où le DJ
  pioche (aucun = tous les effets)</div>
  <div id="djthemes" class="themes"></div>
  <div id="djg"></div>
  <div style="font-size:13px;color:#a9aed0">Sur les basses : flashs généraux et
  accélérations. Sur les gros drops : ralentis, marche arrière, changements de
  couleurs et d'effet. Le scintillement ne dépend pas des basses : à 0 % il n'y
  en a jamais, sinon des salves de points flashy apparaissent au hasard.
  Sans micro, le DJ reste en ambiance douce.</div>
  <div style="font-size:13px;color:#a9aed0;margin-top:6px">Le micro s'active tout seul avec le mode DJ et s'arrête avec lui.</div>
 </div>
<button id="mic" hidden></button>
</section>
<section id="tab-fav" hidden>
 <h3>Mes effets enregistrés</h3><div id="favs"></div>
 <div class="card" style="margin-top:12px">⭐ Favoris : effets généraux · 🎵 Favoris musique :
 effets réservés aux ambiances musicales. Les deux sélections sont disponibles
 dans Hasard et dans le mode DJ.</div>
</section>
<section id="tab-list" hidden>
 <div class="card">
  <div class="row"><button id="prev" class="grow">⏮ Précédent</button>
  <button id="play" class="grow on">▶ Lancer</button>
  <button id="next" class="grow">Suivant ⏭</button></div>
  <div class="row"><input type="checkbox" id="loop">En boucle
  <button id="stop_list" class="grow">Stop</button>
  <button id="save_now" class="grow">💾 Enregistrer l'effet en cours</button></div>
 </div>
 <div class="card">
  <div class="row">Durée (secondes)<input type="number" id="duration" value="30"
  min="3" class="grow"></div>
  <div class="row"><button id="add" class="grow on">Ajouter l'effet en cours
  </button></div>
 </div>
 <div class="card">
  <div class="row">Même durée pour tous<input type="number" id="alldur"
  value="30" min="3" class="grow"><button id="setdur">Appliquer</button></div>
  <div class="row"><button id="shuffle" class="grow">🔀 Mélanger la liste</button>
  <button id="rtrans" class="grow">🎲 Transitions au hasard</button></div>
 </div>
 <div class="row"><input id="showname" class="grow" placeholder="Nom de la liste">
 <button id="show_save" class="on">💾 Enregistrer la liste</button></div>
 <details><summary>Mes listes enregistrées</summary><div id="shows"></div></details>
 <h3>Les effets de la liste</h3>
 <div style="font-size:14px;color:#a9aed0;margin-bottom:8px">Durée totale : <b id="listtotal"></b></div>
 <div id="items"></div>
</section>
<section id="tab-lights" hidden>
 <div class="fold" id="fold_conn"><h3 class="foldh" data-k="conn">Connexion</h3><div class="foldbody">
 <div class="row"><button id="scan" class="grow on">Chercher mes guirlandes
 </button></div>
 <div id="lights"></div>
 <div class="row"><input id="ip" class="grow" placeholder="ou adresse IP">
 <button id="connect">Ajouter</button></div>
 <div class="card">
  <b>Diagnostic</b>
  <div id="perf" style="font-size:13px;color:#a9aed0;margin-top:6px"></div>
  <div id="fpsdecl" style="font-size:13px;color:#a9aed0;margin-top:4px" hidden></div>
  <div class="row"><button id="fluid" class="grow">Tester la fluidité (10 s)</button></div>
  <div id="fluidres" style="font-size:13px;color:#a9aed0;margin-bottom:6px" hidden></div>
  <label>Images par seconde envoyées<b id="fpsval"></b></label>
  <input type="range" id="fps" min="10" max="60" step="1">
 </div>
 </div></div>
 <div class="fold" id="fold_bright"><h3 class="foldh" data-k="bright">Luminosité</h3><div class="foldbody">
 <div class="card">
  <label>Luminosité globale<b></b></label>
  <input type="range" id="bright" min="5" max="100">
  <label>Luminosité de nuit <b id="nightv"></b></label>
  <input type="range" id="night" min="1" max="100" style="width:100%">
  <div style="font-size:13px;color:#a9aed0;margin-top:6px">La luminosité de nuit ne sert qu'avec les plages horaires (mode Nuit).</div>
 </div>
 </div></div>
 <div class="fold" id="fold_auto"><h3 class="foldh" data-k="auto">Automatismes</h3><div class="foldbody">
 <div class="card" id="sched">
  <b>Plages horaires</b>
  <div class="row" style="margin-top:8px"><input type="checkbox" id="schedon">Activer les plages horaires</div>
  <div id="schednow" style="font-size:13px;color:#a9aed0;margin:6px 0"></div>
  <div id="slots"></div>
  <div id="schedover" hidden style="font-size:13px;color:#ffb3b3">Cette plage empiète sur une autre plage.</div>
  <div id="schedsame" hidden style="font-size:13px;color:#ffb3b3">Le début et la fin sont identiques.</div>
  <div class="row"><button id="addslot" class="grow">+ Ajouter une plage</button></div>
  <div style="font-size:13px;color:#a9aed0;margin-top:6px">Jour : luminosité normale. Nuit : luminosité réduite. En dehors des plages, le sapin est éteint. Les plages allument et éteignent le sapin toutes seules.</div>
 </div>
 <div class="card" id="remotecard">
  <b>Télécommande</b>
  <div class="row" style="margin-top:8px"><input type="checkbox" id="remoteon">Autoriser la commande depuis un autre appareil du même Wi-Fi</div>
  <div id="remotebox" hidden>
   <label>Code à 4 chiffres</label>
   <div class="row"><input id="remotepin" type="text" inputmode="numeric" pattern="[0-9]*" maxlength="4" autocomplete="off"><button id="remotesave" class="grow">Enregistrer le code</button></div>
   <div style="font-size:14px;color:#a9aed0">Code actuel : <b id="remotecur" style="font-size:20px;letter-spacing:.2em;color:#eef"></b> <span id="remotesaved" hidden>Code enregistré</span></div>
   <div style="font-size:13px;color:#a9aed0;margin-top:6px">Adresse à ouvrir : <b id="remoteurl"></b></div>
  </div>
  <div style="font-size:13px;color:#a9aed0;margin-top:6px">Sur l'autre appareil (iPhone, tablette, ordinateur), ouvre l'adresse dans le navigateur et tape le code. Ce téléphone doit rester allumé avec l'appli ouverte. N'active la télécommande que sur un Wi-Fi de confiance.</div>
 </div>
 <div class="card" id="rappcard">
  <div class="row"><input type="checkbox" id="rapp">Télécommande avec cette application</div>
  <div style="font-size:13px;color:#a9aed0;margin-top:4px">À cocher sur le téléphone qui sert de télécommande, pas sur celui qui pilote le sapin. L'appli ne lance plus le moteur : elle ouvre la télécommande de l'autre téléphone (adresse et code visibles dans le bloc Télécommande de celui-ci), et les boutons de la notification pilotent ce même téléphone.</div>
  <div id="rappbox" hidden>
   <div class="row"><input id="rappurl" class="grow" placeholder="Adresse, ex. http://192.168.1.20:8170"></div>
   <div class="row"><input id="rapppin" inputmode="numeric" maxlength="4" placeholder="Code à 4 chiffres"><button id="rappgo" class="on">Utiliser</button></div>
   <div id="rappmsg" style="font-size:13px;color:#ffb3b3;margin-top:4px" hidden></div>
  </div>
 </div>
 <div class="card" id="autocard">
  <div class="row"><input type="checkbox" id="autostart">Allumer automatiquement au démarrage</div>
  <div style="font-size:13px;color:#a9aed0;margin-top:4px">Au lancement de l'appli, le sapin se rallume tout seul avec ce qui jouait avant (liste ou mode DJ). Si les horaires sont activés, ce sont eux qui décident.</div>
  <div class="row" style="margin-top:10px"><b class="grow">Éteindre dans</b>
   <select id="sleepmin"><option value="30">30 min</option><option value="60" selected>1 h</option><option value="120">2 h</option><option value="180">3 h</option></select>
   <button id="sleepgo">Lancer</button></div>
  <div id="sleepnow" style="font-size:13px;color:#a9aed0;margin-top:4px" hidden></div>
  <div class="row" style="margin-top:10px"><input type="checkbox" id="nyear">Compte à rebours automatique le 31 décembre</div>
  <div style="font-size:13px;color:#a9aed0;margin-top:4px">Le 31 décembre à 23 h 59 min 50 s, le sapin affiche 10, 9, 8… et finit sur le feu d'artifice à minuit pile, même s'il était éteint. Ensuite il reprend comme avant. L'appli doit rester ouverte.</div>
 </div>
 </div></div>
 <div class="fold shut" id="fold_save"><h3 class="foldh" data-k="save">Sauvegardes</h3><div class="foldbody">
 <div class="card" id="backcard">
  <b>Sauvegarde complète</b>
  <div style="font-size:13px;color:#a9aed0;margin:6px 0">Un seul fichier avec tes effets, favoris, listes, horaires, réglages du DJ et guirlandes, pour changer de téléphone ou tout retrouver après une réinstallation. Le code de la télécommande n'y est pas.</div>
  <div class="row"><button id="exp_all" class="grow">Sauvegarder tout</button></div>
  <div class="row"><button id="imp_all" class="grow on">Restaurer une sauvegarde</button>
  <input type="file" id="impallfile" accept=".json,application/json,text/plain" hidden></div>
  <div id="back_ok" hidden style="font-size:13px;color:#a9aed0">Sauvegarde restaurée.</div>
  <div id="back_bad" hidden style="font-size:13px;color:#ffb3b3">Fichier de sauvegarde non reconnu.</div>
 </div>
 <div class="card" id="iocard">
  <b>Effets et listes</b>
  <div style="font-size:13px;color:#a9aed0;margin:6px 0">Exporte tes effets et tes listes dans un fichier pour les sauvegarder ou les partager, et importe-les sur un autre téléphone.</div>
  <div class="row"><button id="exp_fav" class="grow">Exporter mes favoris</button></div>
  <div class="row"><button id="exp_list" class="grow">Exporter la liste en cours</button></div>
  <div class="row"><button id="exp_shows" class="grow">Exporter mes listes enregistrées</button></div>
  <div class="row"><button id="imp" class="grow on">Importer un fichier</button>
  <input type="file" id="impfile" accept=".json,application/json,text/plain" hidden></div>
  <div id="imp_ok" hidden style="font-size:13px;color:#a9aed0">Import terminé.</div>
  <div id="imp_bad" hidden style="font-size:13px;color:#ffb3b3">Fichier non reconnu.</div>
 </div>
 </div></div>
 <div class="fold shut" id="fold_tools"><h3 class="foldh" data-k="tools">Outils et version</h3><div class="foldbody">
 <div class="card" id="jcard">
  <details><summary><b>Journal de l'appli</b></summary>
  <div style="font-size:13px;color:#a9aed0;margin:6px 0">Les arrêts inattendus de l'appli et les pertes de connexion avec les guirlandes, pour comprendre ce qui s'est passé.</div>
  <pre id="jtext" style="white-space:pre-wrap;font-size:12px;max-height:260px;overflow:auto;background:#10122a;border-radius:10px;padding:8px;margin:6px 0"></pre>
  <div class="row"><button id="jexp" class="grow">Exporter</button><button id="jclear" class="grow">Vider</button></div>
  </details>
 </div>
 <div class="card" id="gifcard">
  <b>Générateur de GIF</b>
  <div style="font-size:13px;color:#a9aed0;margin:6px 0">Crée un GIF animé à envoyer dans l'appli Twinkly.</div>
  <div class="row"><button id="gifopen" class="grow">Ouvrir le générateur de GIF</button></div>
 </div>
 <div class="card" id="vercard">
  <div>Version <b id="ver"></b></div>
  <div class="row"><input type="checkbox" id="autoupd">Rechercher automatiquement les mises à jour</div>
  <div style="font-size:13px;color:#a9aed0;margin:2px 0 6px">Au lancement, au plus une fois par jour, l'appli lit sur GitHub le numéro de la dernière version. Rien n'est envoyé de toi. C'est la seule connexion à internet de l'appli.</div>
  <div class="row"><button id="updbtn" class="grow">Rechercher une mise à jour</button></div>
  <div id="upd_wait" hidden style="font-size:13px;color:#a9aed0">Vérification en cours…</div>
  <div id="upd_ok" hidden style="font-size:13px;color:#a9aed0">Tu as la dernière version.</div>
  <div id="upd_err" hidden style="font-size:13px;color:#ffb3b3">Impossible de vérifier (pas de connexion ?).</div>
  <div id="credit" style="font-size:12px;color:#8f96b6;margin-top:10px">Conçue par Claude, une IA, à la demande d'un humain têtu qui voulait un sapin qui clignote mieux que celui des voisins.</div>
  <div id="upd_new" hidden style="font-size:13px;color:#a9aed0">Nouvelle version disponible : <b id="updtag"></b> <a id="updlink" href="#" target="_blank" style="color:#7fd0ff">Ouvrir la page de téléchargement</a></div>
 </div>
 </div></div>
</section>
</main>
<nav>
<button data-tab="fx" class="on"><i>✨</i>Effets</button>
<button data-tab="fav"><i>⭐</i>Mes effets</button>
<button data-tab="random"><i>🎲</i>Hasard</button>
<button data-tab="list"><i>📋</i>Liste</button>
<button data-tab="music"><i>🎵</i>Musique</button>
<button data-tab="lights"><i>🎄</i>Guirlandes</button>
</nav>
<div id="djwarn" hidden><div>
<p>Mode DJ : garde l'écran du téléphone allumé et l'appli ouverte, sinon la musique n'est plus écoutée et les guirlandes se figent. Lis l'aide (bouton ❓ Aide sur le sapin) ou le README pour les astuces.</p>
<button id="djwarnok" class="on" style="width:100%">OK, lancer le mode DJ</button>
<button id="djwarnhelp" style="width:100%;margin-top:8px">Lire l'aide</button></div></div>
<div id="help" hidden><div><button id="helpclose" class="on" style="width:100%">Fermer</button>
<div data-l="fr"><h2>Bienvenue dans Sapin Studio</h2>
<p>Sapin Studio pilote ta guirlande Twinkly depuis ce téléphone, avec des effets en 3D qui suivent la vraie forme de ton sapin. Tout reste sur ton Wi-Fi : pas de compte, pas de cloud.</p>
<h3>Démarrage rapide</h3>
<p>1. Onglet <b>Guirlandes</b> → <b>Chercher mes guirlandes</b>. 2. Touche le grand bouton rouge <b>Allumer sur le sapin</b>. 3. Choisis un effet dans l'onglet <b>Effets</b>, ou laisse faire le <b>Hasard</b>.</p>
<h3>Dans la visionneuse (en haut)</h3>
<p><b>❓ Aide</b> ouvre cette page. <b>🌐</b> change la langue. Sous l'aperçu, la ligne <b>En cours</b> indique le nom de l'effet affiché. Tant que le bouton rouge n'est pas vert, tu ne vois que l'aperçu sur le téléphone : le vrai sapin n'est pas encore piloté.</p>
<h3>1. Connecter la guirlande</h3>
<p>Configure d'abord ta guirlande une fois avec l'appli Twinkly officielle (connexion Wi-Fi, et la cartographie 3D du sapin pour que les effets suivent sa forme). Ensuite : téléphone sur le <b>même Wi-Fi</b> que la guirlande, appli Twinkly <b>fermée</b>, puis <b>Chercher mes guirlandes</b> (jusqu'à 20 secondes). Plusieurs guirlandes sont réunies en un seul sapin.</p>
<p>Rien trouvé ? Vérifie que ce n'est pas un Wi-Fi « invité » et que la guirlande est branchée. Certaines box bloquent la recherche : tape alors l'adresse IP de la guirlande (visible dans la liste des appareils de ta box) dans le champ <b>ou adresse IP</b>, puis <b>Ajouter</b>. Tu peux inverser haut/bas ou avant/arrière si le sapin est à l'envers.</p>
<h3>2. Effets</h3>
<p>Touche un effet pour l'essayer. Les familles et ★ Favoris filtrent la liste. Tu peux <b>superposer des calques</b> et choisir leur <b>mélange</b>. Pour chaque effet : <b>couleurs</b> (+ pour en ajouter, noir possible, minimum 2 pour les dégradés), <b>curseurs</b>, <b>point de départ</b>, <b>orientation</b>, <b>fond</b>, et <b>Scintillements ajoutés</b> (points qui flashent, couleur au choix). 🎲 donne un réglage aléatoire. <b>⭐ Enregistrer</b> garde l'effet avec tous ses réglages dans Mes effets. Fais défiler la page par la droite : la zone à droite des curseurs est libre pour ne pas les bouger sans le vouloir.</p>
<h3>3. Hasard</h3>
<p>Coche les familles (ou effet par effet, avec Tous / Aucun) où piocher. Les jauges règlent la part de scintillements, l'ambiance calme ou dynamique et les transitions. <b>Un effet au hasard</b> en crée un seul ; <b>Créer et lancer</b> fabrique une liste de lecture entière (jusqu'à 300 effets).</p>
<h3>4. Mes effets et Liste</h3>
<p><b>Mes effets</b> regroupe ce que tu as enregistré. ☆ = favori général, 🎵 = favori réservé à la musique ; les deux sont utilisables dans Hasard et dans le mode DJ. <b>Liste</b> : Lancer, Précédent / Suivant, durée de chaque effet (ou la même pour tous), transitions, mélange, en boucle, et enregistrement de la liste.</p>
<h3>5. Musique et mode DJ</h3>
<p>Le micro s'active tout seul (autorise-le la première fois) quand tu lances le mode DJ ou un effet de la famille Musique : le téléphone écoute l'enceinte, donc pose-le tout près d'elle. Les effets de la famille Musique suivent le rythme. Le <b>mode DJ</b> choisit seul les effets selon le volume et le tempo, avec trois jauges simples (vitesse, luminosité, durée moyenne d'un effet de 5 à 90 secondes ; le changement se fait sur une grosse basse ou un drop) ; réduis la <b>Sensibilité</b> si tout s'emballe, augmente-la si rien ne bouge.</p>
<p>Le <b>mode DJ</b> active le micro tout seul et le coupe quand tu l'arrêtes ; le réglage de <b>Sensibilité</b> est juste sous le bouton.</p>
<p><b>Garder l'écran allumé.</b> Le mode musique a besoin que l'appli reste ouverte et l'écran allumé. Deux solutions :</p>
<p>• <b>Options pour les développeurs d'Android</b> : Réglages → À propos du téléphone → touche 7 fois « Numéro de build », puis Réglages → Système → Options pour les développeurs → active <b>Rester allumé</b> : l'écran ne s'éteint plus tant que le téléphone est en charge (les menus varient selon la marque).</p>
<p>• Ou une <b>appli du Play Store</b> qui garde l'écran allumé.</p>
<p>Laisse le téléphone branché. Si la musique s'arrête quand l'écran se verrouille, autorise Sapin Studio à tourner sans restriction dans les réglages de batterie.</p>
<h3>6. Plages horaires et mode nuit</h3>
<p>Dans l'onglet <b>Guirlandes</b>, la carte <b>Plages horaires</b> programme ton sapin. Ajoute des plages « de telle heure à telle heure » en mode <b>Jour</b> (luminosité normale) ou <b>Nuit</b> (luminosité réglable avec <b>Luminosité de nuit</b>). En dehors de toutes les plages, le sapin est éteint. Exemple : 07:00–23:00 Jour → le sapin s'allume à 7 h et s'éteint à 23 h ; ajoute 23:00–07:00 Nuit pour une veilleuse douce la nuit. Les plages qui passent minuit sont acceptées. Le téléphone doit rester allumé et branché, avec l'appli lancée.</p>
<p><b>Télécommande</b> : dans l'onglet <b>Guirlandes</b>, active <b>Télécommande</b> et choisis un code à 4 chiffres. Sur un autre appareil du même Wi-Fi (iPhone, tablette, ordinateur), ouvre l'adresse affichée dans le navigateur et tape le code. Le téléphone Android reste le moteur : il doit rester allumé, avec l'appli ouverte (et c'est lui qui écoute la musique en mode DJ). N'active cette option que sur un Wi-Fi de confiance. En bas de l'onglet, tu vois la <b>version</b> et un bouton pour <b>rechercher une mise à jour</b>.</p>
<p><b>Nouveautés</b> : le bouton <b>Réduire</b> sous l'aperçu le replie et l'arrête pour économiser la batterie. Les blocs <b>Effet</b>, <b>Réglages</b> et <b>Scintillements</b> se replient d'un tap. Les <b>scintillements</b> ont plusieurs couleurs (mélangées ou l'une après l'autre), un style (au hasard, balayage, vague, pulsations) et un curseur de douceur. Chaque <b>plage horaire</b> choisit Jour ou Nuit et lance la liste de lecture, le mode DJ ou rien de plus ; les plages ne peuvent pas se chevaucher et la liste reprend là où elle s'était arrêtée. La durée totale de la liste s'affiche, et la carte <b>Effets et listes</b> (onglet Guirlandes) exporte ou importe tes favoris et tes listes dans un fichier.</p>
<p><b>Aussi</b> : <b>Couleur fixe</b> affiche une ou plusieurs couleurs sans bouger (curseur de respiration à 0). Chaque effet a sa <b>luminosité</b> : baisse-la pour que les scintillements ressortent. <b>Eau qui remplit</b> : un liquide tombe du haut, en filet ou en gouttes, le niveau monte en ondulant jusqu'en haut, puis tout se vide d'un coup comme une chasse d'eau, avec quelques éclaboussures. Dans l'onglet Guirlandes : <b>Allumer automatiquement au démarrage</b>, <b>Sauvegarde complète</b> et <b>Générateur de GIF</b>. Les listes peuvent contenir jusqu'à 1000 effets, et une guirlande qui se déconnecte est reconnectée toute seule.</p>
<p><b>Nouveau en 1.08</b> : L'appli dérange <b>moins souvent les guirlandes</b> pendant l'animation (vérification une fois par minute) et demande à Android un Wi-Fi plus réactif quand l'écran est allumé, pour limiter les petits à-coups. Les <b>grosses bandes collées</b> (sans espace noir) sortent plus souvent. <b>67 nouvelles harmonies vives</b> (dont des bleus profonds à pleine luminosité) (magenta et turquoise, orange et violet…) : une harmonie sur deux est désormais franche et bien lumineuse.</p>
<p><b>Nouveau en 1.07</b> : un bloc <b>Luminosité</b> (globale et de nuit) dans l'onglet Guirlandes ; la jauge <b>Images par seconde</b> va de 10 à 60 (30 par défaut) ; un bouton <b>Tester la fluidité</b> dans le Diagnostic ; 30 effets peu réussis sont retirés, et une famille <b>Spéciaux</b> (Compte à rebours, Aurore boréale, Gâteau d'anniversaire, Égaliseur, Cadeaux) n'est jamais tirée au hasard ; les ambiances rapides ont une jauge de <b>scintillements</b> et les scintillements au hasard sont plus nets, souvent blancs ou dorés. Les plages horaires peuvent se chevaucher (la plus lumineuse gagne) et une nouvelle plage arrive sans jour coché ; les boutons ⏮ ⏭ sont toujours visibles ; un <b>compte à rebours automatique</b> se lance le 31 décembre à minuit (bloc Automatismes) ; 30 images par seconde par défaut ; les couleurs du hasard évitent les fonds bleus ternes, les teintes trop proches et le jaune criard. Un <b>minuteur d'extinction</b> (Automatismes) ; la <b>notification</b> a des boutons ⏮ ⏭ 🎲, − et + pour le <b>scintillement</b> (par 10 %), Ouvrir et Arrêter ; la case <b>Télécommande avec cette application</b> fait d'un téléphone la télécommande de l'autre ; la jauge de scintillement des ambiances rapides et du Hasard démarre à <b>50 %</b>. Le hasard et les ambiances piochent d'abord dans plus de 40 <b>harmonies de couleurs</b> (douces, franches, vert-rouge pour Noël) ; les fonds sont éteints ou bien allumés ; les effets à bandes n'ont plus de scintillement en vague ; le bouton de la notification allume ou éteint vraiment le sapin, même hors plage horaire jusqu'au prochain changement de plage (vert quand il est allumé, rouge quand il est éteint, comme le minuteur) sans fermer l'appli.</p>
<p><b>Nouveau en 1.06</b> : le bouton <b>✨ Ambiance rapide</b> (et la carte qui s'ouvre au lancement) allume le sapin en un tap avec une ambiance — Noël, Nouvel An, Calme, Dynamique, Fête, Aléatoire ou Mode DJ — qui tourne en boucle pendant au moins 5 heures. Les plages horaires choisissent aussi les <b>jours de la semaine</b> et se dupliquent. Une vingtaine d'effets (neige, feu, pluie, ballons, rideau de scène…) ont un choix de <b>direction</b>. Le <b>Tetris</b> est un vrai jeu, joué parfaitement, aux couleurs classiques. Les effets de la famille <b>Musique</b> (qui utilisent le micro) ne sont plus tirés au hasard, sauf si tu les coches. Un <b>Journal</b> (onglet Guirlandes) note les arrêts inattendus de l'appli et les pertes de connexion.</p>
<p><b>Pour que le téléphone ne coupe pas l'appli</b> : verrouille-la dans la liste des applis récentes (touche l'icône de l'appli puis <b>Garder ouvert</b>, ou le cadenas), ajoute-la aux applis qui ne se mettent jamais en veille (Samsung : Batterie, Limites d'utilisation en arrière-plan) et règle la batterie de l'appli sur <b>Non restreinte</b>. Cela réduit beaucoup les coupures sans toujours les supprimer : le Journal te dira si l'appli a été arrêtée.</p>
<h3>Important : le show est envoyé en direct</h3>
<p>Sapin Studio envoie le show image par image à la guirlande : rien n'est enregistré dans la mémoire de la guirlande. Le téléphone doit donc rester allumé, avec l'appli lancée et sur le même Wi-Fi que la guirlande. S'il s'arrête ou perd le Wi-Fi, la guirlande se fige sur la dernière image, puis peut revenir à son propre mode enregistré dans l'appli Twinkly (ce n'est pas garanti).</p>
<h3>Si ça ne marche pas</h3>
<p><b>Saccades ou « Guirlande injoignable »</b> : rapproche-toi du routeur, ferme l'appli Twinkly, et regarde la carte Diagnostic (onglet Guirlandes). <b>Effets qui ne suivent pas le sapin</b> : refais la cartographie 3D dans l'appli Twinkly. <b>Pas de réaction à la musique</b> : vérifie l'autorisation du micro, rapproche le téléphone de l'enceinte, augmente la sensibilité.</p>
<h3>Santé</h3>
<p>Les effets très rapides (Stroboscope, flashs, mode DJ) peuvent gêner les personnes photosensibles ou épileptiques. Les réglages sont enregistrés automatiquement.</p>
</div>
<div data-l="en"><h2>Welcome to Sapin Studio</h2>
<p>Sapin Studio drives your Twinkly lights from this phone, with 3D effects that follow the real shape of your tree. Everything stays on your Wi-Fi: no account, no cloud.</p>
<h3>Quick start</h3>
<p>1. <b>Garlands</b> tab → <b>Search for my garlands</b>. 2. Tap the big red <b>Turn on the tree</b> button. 3. Pick an effect in the <b>Effects</b> tab, or let <b>Random</b> do it.</p>
<h3>In the viewer (top of the screen)</h3>
<p><b>❓ Help</b> opens this page. <b>🌐</b> changes the language. Under the preview, the <b>Now playing</b> line shows the name of the effect on display. As long as the red button is not green, you only see the preview on the phone: the real tree is not driven yet.</p>
<h3>1. Connect your lights</h3>
<p>First set your lights up once with the official Twinkly app (Wi-Fi connection, and the 3D mapping of the tree so effects follow its shape). Then: phone on the <b>same Wi-Fi</b> as the lights, Twinkly app <b>closed</b>, then <b>Search for my garlands</b> (up to 20 seconds). Several garlands are combined into one tree.</p>
<p>Nothing found? Make sure it isn't a “guest” Wi-Fi and the lights are powered. Some routers block discovery: type the lights' IP address (shown in your router's device list) in the <b>or IP address</b> field, then <b>Add</b>. You can flip top/bottom or front/back if the tree is upside down.</p>
<h3>2. Effects</h3>
<p>Tap an effect to try it. Families and ★ Favorites filter the list. You can <b>stack layers</b> and choose how they <b>blend</b>. For each effect: <b>colors</b> (+ to add one, black allowed, at least 2 for gradients), <b>sliders</b>, <b>starting point</b>, <b>orientation</b>, <b>background</b>, and <b>Added sparkles</b> (flashing dots, any color). 🎲 gives a random setup. <b>⭐ Save</b> keeps the effect with all its settings in My effects. Scroll with your finger on the right edge: that area is free of sliders so you don't move one by accident.</p>
<h3>3. Random</h3>
<p>Tick the families (or effect by effect, with All / None) to draw from. The gauges set the share of sparkles, the calm or lively mood and the transitions. <b>One random effect</b> creates a single one; <b>Create and start</b> builds a whole playlist (up to 300 effects).</p>
<h3>4. My effects and List</h3>
<p><b>My effects</b> holds what you saved. ☆ = general favorite, 🎵 = favorite reserved for music; both can be used in Random and in DJ mode. <b>List</b>: Start, Previous / Next, duration of each effect (or the same for all), transitions, shuffle, loop, and saving the list.</p>
<h3>5. Music and DJ mode</h3>
<p>The microphone turns on by itself (allow it the first time) when you start DJ mode or a Music-family effect: the phone listens to the speaker, so put it right next to it. Music-family effects follow the beat. <b>DJ mode</b> picks effects by itself from volume and tempo, with three simple gauges (speed, brightness, average effect duration from 5 to 90 seconds; the change happens on a big bass or drop); lower the <b>Sensitivity</b> if everything goes wild, raise it if nothing moves.</p>
<p><b>DJ mode</b> turns the microphone on by itself and turns it off when you stop it; the <b>Sensitivity</b> setting is right under the button.</p>
<p><b>Keeping the screen on.</b> Music mode needs the app open and the screen on. Two options:</p>
<p>• <b>Android developer options</b>: Settings → About phone → tap “Build number” 7 times, then Settings → System → Developer options → turn on <b>Stay awake</b>: the screen never turns off while the phone is charging (menus vary by brand).</p>
<p>• Or a <b>Play Store app</b> that keeps the screen on.</p>
<p>Keep the phone plugged in. If the music stops when the screen locks, allow Sapin Studio to run without restrictions in the battery settings.</p>
<h3>6. Schedule and night mode</h3>
<p>In the <b>Garlands</b> tab, the <b>Schedule</b> card programs your tree. Add slots “from this time to that time” in <b>Day</b> mode (normal brightness) or <b>Night</b> mode (brightness set with <b>Night brightness</b>). Outside all slots, the tree is off. Example: 07:00–23:00 Day → the tree turns on at 7 am and off at 11 pm; add 23:00–07:00 Night for a soft night light. Slots that cross midnight are fine. The phone must stay on and plugged in, with the app running.</p>
<p><b>Remote control</b>: in the <b>Garlands</b> tab, turn on <b>Remote control</b> and choose a 4-digit code. On another device on the same Wi-Fi (iPhone, tablet, computer), open the displayed address in the browser and type the code. The Android phone stays the engine: it must stay on with the app open (and it is the one listening to the music in DJ mode). Only turn this on for a Wi-Fi you trust. At the bottom of the tab you can see the <b>version</b> and a button to <b>check for updates</b>.</p>
<p><b>What's new</b>: the <b>Collapse</b> button under the preview folds it and stops it to save battery. The <b>Effect</b>, <b>Settings</b> and <b>Sparkles</b> blocks fold with a tap. <b>Sparkles</b> have several colors (mixed or one after another), a style (random, sweep, wave, pulses) and a softness slider. Each <b>time slot</b> picks Day or Night and starts the playlist, DJ mode or nothing more; slots cannot overlap and the list resumes where it stopped. The list's total duration is shown, and the <b>Effects and lists</b> card (Garlands tab) exports or imports your favorites and lists as a file.</p>
<p><b>Also</b>: <b>Solid color</b> shows one or more colors without moving (breathing slider at 0). Each effect has its own <b>brightness</b>: lower it so sparkles stand out. The <b>Liquid hourglass</b> flows from the middle, as a stream or drops. In the Garlands tab: <b>Turn on automatically at startup</b>, <b>Full backup</b> and the <b>GIF generator</b>. Lists can hold up to 1000 effects, and a garland that disconnects is reconnected by itself.</p>
<p><b>New in 1.08</b>: The app <b>interrupts the garlands less often</b> while animating (one check per minute) and asks Android for more responsive Wi-Fi while the screen is on, to reduce small jerks. <b>Thick touching bands</b> (no black gaps) come up more often. <b>67 new vivid colour harmonies</b> (including deep blues at full brightness) (magenta with turquoise, orange with purple…): half of the random picks are now bold and bright.</p>
<p><b>New in 1.07</b>: a <b>Brightness</b> block (global and night) in the Garlands tab; the <b>Frames per second</b> slider goes from 10 to 60 (30 by default); a <b>Test smoothness</b> button in Diagnostics; 30 weaker effects are removed, and a <b>Specials</b> family (Countdown, Northern lights, Birthday cake, Equalizer, Gifts) is never picked at random; quick moods have a <b>twinkle</b> slider and random twinkles are sharper, often white or gold. Schedule slots can overlap (the brighter one wins) and a new slot starts with no day ticked; the ⏮ ⏭ buttons are always visible; an <b>automatic countdown</b> runs on December 31 at midnight (Automations block); 30 frames per second by default; random colors avoid dull blue backgrounds, near-identical shades and flashy yellow. A <b>sleep timer</b> (Automations); the <b>notification</b> has ⏮ ⏭ 🎲 buttons, − and + for the <b>sparkle</b> level (steps of 10 %), Open and Stop; the <b>Use this app as a remote control</b> box turns one phone into the remote of the other; the sparkle gauge of the quick moods and of Random starts at <b>50 %</b>. Random and the quick moods now mostly draw from over 40 <b>color harmonies</b> (soft, bold, green and red for Christmas); backgrounds are either off or clearly lit; band effects no longer get wave sparkles; the notification button really turns the tree on or off, even outside schedule slots until the next slot change (green when lit, red when off, like the sleep timer) without closing the app.</p>
<p><b>New in 1.06</b>: the <b>✨ Quick mood</b> button (and the card that opens at launch) turns the tree on in one tap with a mood — Christmas, New Year, Calm, Lively, Party, Random or DJ mode — that loops for at least 5 hours. Schedule slots also pick the <b>days of the week</b> and can be duplicated. About twenty effects (snow, fire, rain, balloons, stage curtain…) have a <b>direction</b> choice. <b>Tetris</b> is a real game, played perfectly, in classic colors. Effects of the <b>Music</b> family (which use the microphone) are no longer drawn at random unless you tick them. A <b>Log</b> (Garlands tab) records unexpected stops of the app and lost connections.</p>
<p><b>To stop the phone from killing the app</b>: lock it in the recent apps list (tap the app icon then <b>Keep open</b>, or the padlock), add it to the apps that never go to sleep (Samsung: Battery, Background usage limits) and set the app's battery to <b>Unrestricted</b>. This greatly reduces stops without always removing them: the Log will tell you if the app was stopped.</p>
<h3>Important: the show is streamed live</h3>
<p>Sapin Studio sends the show frame by frame to the lights: nothing is stored in the lights' memory. The phone must therefore stay on, with the app running and on the same Wi-Fi as the lights. If it stops or loses the Wi-Fi, the lights freeze on the last frame, then may go back to their own mode saved in the Twinkly app (this is not guaranteed).</p>
<h3>If something goes wrong</h3>
<p><b>Stutter or “Garland unreachable”</b>: move closer to the router, close the Twinkly app, and check the Diagnostic card (Garlands tab). <b>Effects don't follow the tree</b>: redo the 3D mapping in the Twinkly app. <b>No reaction to music</b>: check the microphone permission, move the phone closer to the speaker, raise the sensitivity.</p>
<h3>Health</h3>
<p>Very fast effects (Strobe, flashes, DJ mode) can bother people who are photosensitive or epileptic. Settings are saved automatically.</p>
</div>
<div data-l="es"><h2>Bienvenido a Sapin Studio</h2>
<p>Sapin Studio controla tu guirnalda Twinkly desde este teléfono, con efectos 3D que siguen la forma real de tu árbol. Todo se queda en tu Wi-Fi: sin cuenta, sin nube.</p>
<h3>Inicio rápido</h3>
<p>1. Pestaña <b>Guirnaldas</b> → <b>Buscar mis guirnaldas</b>. 2. Toca el gran botón rojo <b>Encender en el árbol</b>. 3. Elige un efecto en la pestaña <b>Efectos</b>, o deja que el <b>Azar</b> lo haga.</p>
<h3>En el visor (arriba)</h3>
<p><b>❓ Ayuda</b> abre esta página. <b>🌐</b> cambia el idioma. Debajo de la vista previa, la línea <b>En reproducción</b> muestra el nombre del efecto. Mientras el botón rojo no sea verde, solo ves la vista previa en el teléfono: el árbol real aún no se controla.</p>
<h3>1. Conectar la guirnalda</h3>
<p>Primero configura tu guirnalda una vez con la app oficial de Twinkly (conexión Wi-Fi y el mapeo 3D del árbol para que los efectos sigan su forma). Después: teléfono en la <b>misma red Wi-Fi</b> que la guirnalda, app Twinkly <b>cerrada</b>, y <b>Buscar mis guirnaldas</b> (hasta 20 segundos). Varias guirnaldas se unen en un solo árbol.</p>
<p>¿No encuentra nada? Comprueba que no sea una red Wi-Fi de «invitados» y que la guirnalda esté enchufada. Algunos routers bloquean la búsqueda: escribe entonces la dirección IP de la guirnalda (aparece en la lista de dispositivos de tu router) en el campo <b>o dirección IP</b> y pulsa <b>Añadir</b>. Puedes invertir arriba/abajo o delante/detrás si el árbol está al revés.</p>
<h3>2. Efectos</h3>
<p>Toca un efecto para probarlo. Las familias y ★ Favoritos filtran la lista. Puedes <b>superponer capas</b> y elegir su <b>mezcla</b>. Para cada efecto: <b>colores</b> (+ para añadir, el negro está permitido, mínimo 2 para los degradados), <b>controles deslizantes</b>, <b>punto de partida</b>, <b>orientación</b>, <b>fondo</b> y <b>Destellos añadidos</b> (puntos que centellean, del color que quieras). 🎲 da un ajuste aleatorio. <b>⭐ Guardar</b> conserva el efecto con todos sus ajustes en Mis efectos. Desplázate por el borde derecho: esa zona no tiene controles, así no mueves uno sin querer.</p>
<h3>3. Azar</h3>
<p>Marca las familias (o efecto por efecto, con Todos / Ninguno) entre las que elegir. Los indicadores regulan la proporción de destellos, el ambiente calmado o dinámico y las transiciones. <b>Un efecto al azar</b> crea uno solo; <b>Crear y reproducir</b> genera una lista completa (hasta 300 efectos).</p>
<h3>4. Mis efectos y Lista</h3>
<p><b>Mis efectos</b> reúne lo que has guardado. ☆ = favorito general, 🎵 = favorito reservado a la música; ambos se pueden usar en Azar y en el modo DJ. <b>Lista</b>: Iniciar, Anterior / Siguiente, duración de cada efecto (o la misma para todos), transiciones, mezclar, en bucle y guardar la lista.</p>
<h3>5. Música y modo DJ</h3>
<p>El micrófono se activa solo (permítelo la primera vez) al iniciar el modo DJ o un efecto de la familia Música: el teléfono escucha el altavoz, así que ponlo muy cerca. Los efectos de la familia Música siguen el ritmo. El <b>modo DJ</b> elige los efectos por sí solo según el volumen y el tempo, con tres indicadores simples (velocidad, brillo, duración media de un efecto de 5 a 90 segundos; el cambio se hace con un bajo fuerte o un drop); baja la <b>Sensibilidad</b> si todo se desboca, súbela si nada se mueve.</p>
<p>El <b>modo DJ</b> activa el micrófono solo y lo apaga al detenerlo; el ajuste de <b>Sensibilidad</b> está justo debajo del botón.</p>
<p><b>Mantener la pantalla encendida.</b> El modo música necesita la app abierta y la pantalla encendida. Dos opciones:</p>
<p>• <b>Opciones de desarrollador de Android</b>: Ajustes → Acerca del teléfono → toca 7 veces «Número de compilación»; luego Ajustes → Sistema → Opciones de desarrollador → activa <b>Mantener activo</b>: la pantalla no se apaga mientras el teléfono carga (los menús varían según la marca).</p>
<p>• O una <b>app de Play Store</b> que mantenga la pantalla encendida.</p>
<p>Deja el teléfono enchufado. Si la música se detiene al bloquearse la pantalla, permite que Sapin Studio funcione sin restricciones en los ajustes de batería.</p>
<h3>6. Horarios y modo noche</h3>
<p>En la pestaña <b>Guirnaldas</b>, la tarjeta <b>Horarios</b> programa tu árbol. Añade franjas «de tal hora a tal hora» en modo <b>Día</b> (brillo normal) o <b>Noche</b> (brillo ajustable con <b>Brillo nocturno</b>). Fuera de todas las franjas, el árbol está apagado. Ejemplo: 07:00–23:00 Día → el árbol se enciende a las 7 y se apaga a las 23; añade 23:00–07:00 Noche para una luz suave nocturna. Se admiten franjas que pasan de medianoche. El teléfono debe seguir encendido y enchufado, con la app abierta.</p>
<p><b>Mando a distancia</b>: en la pestaña <b>Guirnaldas</b>, activa <b>Mando a distancia</b> y elige un código de 4 cifras. En otro dispositivo de la misma Wi-Fi (iPhone, tableta, ordenador), abre en el navegador la dirección mostrada y escribe el código. El teléfono Android sigue siendo el motor: debe seguir encendido con la app abierta (y es el que escucha la música en modo DJ). Actívalo solo en una Wi-Fi de confianza. Al final de la pestaña verás la <b>versión</b> y un botón para <b>buscar actualizaciones</b>.</p>
<p><b>Novedades</b>: el botón <b>Reducir</b> bajo la vista previa la pliega y la detiene para ahorrar batería. Los bloques <b>Efecto</b>, <b>Ajustes</b> y <b>Destellos</b> se pliegan con un toque. Los <b>destellos</b> tienen varios colores (mezclados o uno tras otro), un estilo (al azar, barrido, ola, pulsos) y un control de suavidad. Cada <b>franja horaria</b> elige Día o Noche y lanza la lista de reproducción, el modo DJ o nada más; las franjas no pueden solaparse y la lista continúa donde se detuvo. Se muestra la duración total de la lista, y la tarjeta <b>Efectos y listas</b> (pestaña Guirnaldas) exporta o importa tus favoritos y listas en un archivo.</p>
<p><b>También</b>: <b>Color fijo</b> muestra uno o varios colores sin moverse (respiración a 0). Cada efecto tiene su <b>brillo</b>: bájalo para que los destellos resalten. El <b>Reloj de arena líquido</b> fluye desde el centro, en hilo o en gotas. En la pestaña Guirnaldas: <b>Encender automáticamente al iniciar</b>, <b>Copia de seguridad completa</b> y <b>Generador de GIF</b>. Las listas admiten hasta 1000 efectos y una guirnalda desconectada se reconecta sola.</p>
<p><b>Novedades de la 1.08</b>: La app <b>molesta menos a las guirnaldas</b> durante la animación (una comprobación por minuto) y pide a Android una Wi-Fi más rápida con la pantalla encendida, para reducir los pequeños tirones. Las <b>bandas gruesas pegadas</b> (sin huecos negros) salen más a menudo. <b>67 nuevas armonías vivas</b> (con azules profundos a plena luminosidad) (magenta con turquesa, naranja con violeta…): la mitad de las elecciones al azar son ahora intensas y brillantes.</p>
<p><b>Novedades de la 1.07</b>: un bloque <b>Brillo</b> (global y nocturno) en la pestaña Guirnaldas; el control de <b>imágenes por segundo</b> va de 10 a 60 (30 por defecto); un botón <b>Probar la fluidez</b> en el Diagnóstico; se quitan 30 efectos menos logrados y una familia <b>Especiales</b> (Cuenta atrás, Aurora boreal, Tarta de cumpleaños, Ecualizador, Regalos) nunca sale al azar; los ambientes rápidos tienen un control de <b>destellos</b> y los destellos aleatorios son más nítidos, a menudo blancos o dorados. Los horarios pueden solaparse (gana el más luminoso) y un horario nuevo empieza sin días marcados; los botones ⏮ ⏭ siempre están visibles; una <b>cuenta atrás automática</b> se lanza el 31 de diciembre a medianoche (bloque Automatismos); 30 imágenes por segundo por defecto; los colores aleatorios evitan fondos azules apagados, tonos casi iguales y el amarillo chillón. Un <b>temporizador de apagado</b> (Automatismos); la <b>notificación</b> tiene botones ⏮ ⏭ 🎲, − y + para el <b>destello</b> (de 10 en 10 %), Abrir y Parar; la casilla <b>Usar esta app como mando</b> convierte un teléfono en el mando del otro; el control de destellos de los ambientes rápidos y de Aleatorio empieza en <b>50 %</b>. El azar y los ambientes rápidos eligen sobre todo entre más de 40 <b>armonías de color</b> (suaves, vivas, verde y rojo para Navidad); los fondos están apagados o bien encendidos; los efectos de bandas ya no llevan destellos en ola; el botón de la notificación enciende o apaga de verdad el árbol, incluso fuera de horario hasta el próximo cambio de franja (verde si está encendido, rojo si está apagado, como el temporizador) sin cerrar la app.</p>
<p><b>Novedades de la 1.06</b>: el botón <b>✨ Ambiente rápido</b> (y la tarjeta que se abre al iniciar) enciende el árbol con un toque con un ambiente — Navidad, Año Nuevo, Calma, Dinámico, Fiesta, Aleatorio o Modo DJ — que se repite en bucle durante al menos 5 horas. Los horarios también eligen los <b>días de la semana</b> y se pueden duplicar. Unos veinte efectos (nieve, fuego, lluvia, globos, telón…) tienen una <b>dirección</b> a elegir. El <b>Tetris</b> es un juego de verdad, jugado a la perfección y con los colores clásicos. Los efectos de la familia <b>Música</b> (que usan el micrófono) ya no salen al azar salvo que los marques. Un <b>Registro</b> (pestaña Guirnaldas) anota las paradas inesperadas de la app y las pérdidas de conexión.</p>
<p><b>Para que el teléfono no cierre la app</b>: bloquéala en la lista de apps recientes (toca el icono de la app y luego <b>Mantener abierta</b>, o el candado), añádela a las apps que nunca se suspenden (Samsung: Batería, Límites de uso en segundo plano) y pon la batería de la app en <b>Sin restricciones</b>. Reduce mucho los cierres sin eliminarlos siempre: el Registro te dirá si la app se detuvo.</p>
<h3>Importante: el espectáculo se envía en directo</h3>
<p>Sapin Studio envía el espectáculo imagen por imagen a la guirnalda: no se guarda nada en su memoria. Por eso el teléfono debe seguir encendido, con la app en marcha y en la misma red Wi-Fi que la guirnalda. Si se detiene o pierde el Wi-Fi, la guirnalda se congela en la última imagen y luego puede volver a su propio modo guardado en la app Twinkly (no está garantizado).</p>
<h3>Si algo falla</h3>
<p><b>Tirones o «Guirnalda inalcanzable»</b>: acércate al router, cierra la app Twinkly y mira la tarjeta Diagnóstico (pestaña Guirnaldas). <b>Los efectos no siguen el árbol</b>: repite el mapeo 3D en la app Twinkly. <b>No reacciona a la música</b>: revisa el permiso del micrófono, acerca el teléfono al altavoz, sube la sensibilidad.</p>
<h3>Salud</h3>
<p>Los efectos muy rápidos (Estroboscopio, destellos, modo DJ) pueden molestar a personas fotosensibles o epilépticas. Los ajustes se guardan automáticamente.</p>
</div>
<div data-l="de"><h2>Willkommen bei Sapin Studio</h2>
<p>Sapin Studio steuert deine Twinkly-Lichterkette von diesem Telefon aus, mit 3D-Effekten, die der echten Form deines Baums folgen. Alles bleibt in deinem WLAN: kein Konto, keine Cloud.</p>
<h3>Schnellstart</h3>
<p>1. Tab <b>Lichterketten</b> → <b>Meine Lichterketten suchen</b>. 2. Tippe auf den großen roten Knopf <b>Auf dem Baum einschalten</b>. 3. Wähle im Tab <b>Effekte</b> einen Effekt oder lass den <b>Zufall</b> entscheiden.</p>
<h3>In der Vorschau (oben)</h3>
<p><b>❓ Hilfe</b> öffnet diese Seite. <b>🌐</b> wechselt die Sprache. Unter der Vorschau zeigt die Zeile <b>Läuft gerade</b> den Namen des Effekts. Solange der rote Knopf nicht grün ist, siehst du nur die Vorschau auf dem Telefon: Der echte Baum wird noch nicht gesteuert.</p>
<h3>1. Lichterkette verbinden</h3>
<p>Richte deine Lichterkette zuerst einmal mit der offiziellen Twinkly-App ein (WLAN-Verbindung und die 3D-Erfassung des Baums, damit die Effekte seiner Form folgen). Dann: Telefon im <b>selben WLAN</b> wie die Lichterkette, Twinkly-App <b>geschlossen</b>, dann <b>Meine Lichterketten suchen</b> (bis zu 20 Sekunden). Mehrere Lichterketten werden zu einem Baum zusammengefasst.</p>
<p>Nichts gefunden? Prüfe, dass es kein „Gast“-WLAN ist und die Lichterkette Strom hat. Manche Router blockieren die Suche: Gib dann die IP-Adresse der Lichterkette (in der Geräteliste deines Routers) im Feld <b>oder IP-Adresse</b> ein und tippe auf <b>Hinzufügen</b>. Oben/unten oder vorn/hinten lassen sich vertauschen, falls der Baum auf dem Kopf steht.</p>
<h3>2. Effekte</h3>
<p>Tippe auf einen Effekt, um ihn auszuprobieren. Familien und ★ Favoriten filtern die Liste. Du kannst <b>Ebenen übereinanderlegen</b> und ihre <b>Mischung</b> wählen. Pro Effekt: <b>Farben</b> (+ fügt eine hinzu, Schwarz erlaubt, mindestens 2 für Verläufe), <b>Regler</b>, <b>Startpunkt</b>, <b>Richtung</b>, <b>Hintergrund</b> und <b>Hinzugefügtes Funkeln</b> (blitzende Punkte in beliebiger Farbe). 🎲 würfelt eine Einstellung. <b>⭐ Speichern</b> legt den Effekt mit allen Einstellungen unter Meine Effekte ab. Scrolle am rechten Rand: Dort sind keine Regler, so verstellst du nicht versehentlich einen.</p>
<h3>3. Zufall</h3>
<p>Hake die Familien an (oder Effekt für Effekt, mit Alle / Keine), aus denen gewählt wird. Die Regler bestimmen den Anteil an Funkeln, die ruhige oder lebhafte Stimmung und die Übergänge. <b>Ein zufälliger Effekt</b> erzeugt nur einen; <b>Erstellen und starten</b> baut eine ganze Wiedergabeliste (bis zu 300 Effekte).</p>
<h3>4. Meine Effekte und Liste</h3>
<p><b>Meine Effekte</b> enthält, was du gespeichert hast. ☆ = allgemeiner Favorit, 🎵 = Favorit nur für Musik; beide sind im Zufall und im DJ-Modus nutzbar. <b>Liste</b>: Start, Zurück / Weiter, Dauer jedes Effekts (oder für alle gleich), Übergänge, Mischen, Wiederholen und Speichern der Liste.</p>
<h3>5. Musik und DJ-Modus</h3>
<p>Das Mikrofon schaltet sich von selbst ein (beim ersten Mal erlauben), wenn du den DJ-Modus oder einen Effekt der Familie Musik startest: Das Telefon hört den Lautsprecher, leg es also direkt daneben. Effekte der Familie Musik folgen dem Beat. Der <b>DJ-Modus</b> wählt Effekte selbst nach Lautstärke und Tempo, mit drei einfachen Reglern (Tempo, Helligkeit, durchschnittliche Effektdauer von 5 bis 90 Sekunden; gewechselt wird bei einem starken Bass oder Drop); senke die <b>Empfindlichkeit</b>, wenn alles überdreht, erhöhe sie, wenn sich nichts bewegt.</p>
<p>Der <b>DJ-Modus</b> schaltet das Mikrofon von selbst ein und aus, wenn du ihn beendest; der Regler <b>Empfindlichkeit</b> sitzt direkt unter dem Knopf.</p>
<p><b>Bildschirm anlassen.</b> Der Musikmodus braucht die geöffnete App und einen eingeschalteten Bildschirm. Zwei Möglichkeiten:</p>
<p>• <b>Android-Entwickleroptionen</b>: Einstellungen → Über das Telefon → 7× auf „Build-Nummer“ tippen, dann Einstellungen → System → Entwickleroptionen → <b>Aktiv lassen</b> einschalten: Der Bildschirm bleibt an, solange das Telefon lädt (die Menüs unterscheiden sich je nach Marke).</p>
<p>• Oder eine <b>App aus dem Play Store</b>, die den Bildschirm anlässt.</p>
<p>Lass das Telefon am Ladegerät. Stoppt die Musik beim Sperren des Bildschirms, erlaube Sapin Studio in den Akku-Einstellungen den uneingeschränkten Betrieb.</p>
<h3>6. Zeitpläne und Nachtmodus</h3>
<p>Im Tab <b>Lichterketten</b> programmiert die Karte <b>Zeitpläne</b> deinen Baum. Füge Zeiträume „von … bis …“ im Modus <b>Tag</b> (normale Helligkeit) oder <b>Nacht</b> (Helligkeit über <b>Nachthelligkeit</b> einstellbar) hinzu. Außerhalb aller Zeiträume ist der Baum aus. Beispiel: 07:00–23:00 Tag → der Baum geht um 7 Uhr an und um 23 Uhr aus; füge 23:00–07:00 Nacht für ein sanftes Nachtlicht hinzu. Zeiträume über Mitternacht sind möglich. Das Telefon muss eingeschaltet und am Ladegerät bleiben, mit laufender App.</p>
<p><b>Fernbedienung</b>: Aktiviere im Tab <b>Lichterketten</b> die <b>Fernbedienung</b> und wähle einen 4-stelligen Code. Öffne auf einem anderen Gerät im selben WLAN (iPhone, Tablet, Computer) die angezeigte Adresse im Browser und gib den Code ein. Das Android-Telefon bleibt der Motor: Es muss eingeschaltet bleiben, mit geöffneter App (und es hört im DJ-Modus die Musik). Aktiviere sie nur in einem vertrauenswürdigen WLAN. Unten im Tab siehst du die <b>Version</b> und einen Knopf zur <b>Update-Suche</b>.</p>
<p><b>Neu</b>: Die Schaltfläche <b>Einklappen</b> unter der Vorschau klappt sie ein und stoppt sie, um Akku zu sparen. Die Blöcke <b>Effekt</b>, <b>Einstellungen</b> und <b>Funkeln</b> klappen per Tippen ein. Das <b>Funkeln</b> hat mehrere Farben (gemischt oder nacheinander), einen Stil (zufällig, Wischen, Welle, Pulsieren) und einen Weichheitsregler. Jeder <b>Zeitraum</b> wählt Tag oder Nacht und startet die Wiedergabeliste, den DJ-Modus oder nichts weiter; Zeiträume dürfen sich nicht überschneiden und die Liste läuft dort weiter, wo sie stehen blieb. Die Gesamtdauer der Liste wird angezeigt, und die Karte <b>Effekte und Listen</b> (Tab Lichterketten) exportiert oder importiert Favoriten und Listen als Datei.</p>
<p><b>Außerdem</b>: <b>Feste Farbe</b> zeigt eine oder mehrere Farben ohne Bewegung (Atmen auf 0). Jeder Effekt hat seine eigene <b>Helligkeit</b>: senke sie, damit das Funkeln hervortritt. Die <b>Flüssige Sanduhr</b> fließt aus der Mitte, als Strahl oder Tropfen. Im Tab Lichterketten: <b>Beim Start automatisch einschalten</b>, <b>Vollständige Sicherung</b> und <b>GIF-Generator</b>. Listen fassen bis zu 1000 Effekte, und eine getrennte Lichterkette verbindet sich von selbst neu.</p>
<p><b>Neu in 1.08</b>: Die App <b>stört die Lichterketten seltener</b> während der Animation (eine Prüfung pro Minute) und fordert bei eingeschaltetem Bildschirm ein reaktionsschnelleres WLAN an, um kleine Ruckler zu mindern. <b>Breite, lückenlose Bänder</b> (ohne schwarze Lücken) erscheinen öfter. <b>67 neue kräftige Farbharmonien</b> (auch tiefes Blau bei voller Helligkeit) (Magenta mit Türkis, Orange mit Violett …): jede zweite Zufallswahl ist jetzt kräftig und leuchtend.</p>
<p><b>Neu in 1.07</b>: ein Block <b>Helligkeit</b> (gesamt und nachts) im Tab Lichterketten; der Regler <b>Bilder pro Sekunde</b> reicht von 10 bis 60 (Standard 30); eine Schaltfläche <b>Flüssigkeit testen</b> in der Diagnose; 30 schwächere Effekte entfallen, und eine Familie <b>Spezial</b> (Countdown, Polarlicht, Geburtstagstorte, Equalizer, Geschenke) wird nie zufällig gewählt; Schnelle Stimmungen haben einen <b>Funkel</b>-Regler und zufälliges Funkeln ist schärfer, oft weiß oder golden. Zeitpläne dürfen sich überschneiden (der hellere gewinnt) und ein neuer Zeitplan startet ohne gewählte Tage; die Tasten ⏮ ⏭ sind immer sichtbar; ein <b>automatischer Countdown</b> läuft am 31. Dezember um Mitternacht (Block Automatik); standardmäßig 30 Bilder pro Sekunde; zufällige Farben meiden trübe blaue Hintergründe, fast gleiche Töne und grelles Gelb. Ein <b>Ausschalt-Timer</b> (Automatik); die <b>Benachrichtigung</b> hat Tasten ⏮ ⏭ 🎲, − und + für das <b>Funkeln</b> (in 10-%-Schritten), Öffnen und Stopp; mit <b>Diese App als Fernbedienung nutzen</b> wird ein Telefon zur Fernbedienung des anderen; der Funkel-Regler der Schnellstimmungen und von Zufall startet bei <b>50 %</b>. Zufall und Schnellstimmungen wählen jetzt meist aus über 40 <b>Farbharmonien</b> (sanft, kräftig, Grün und Rot für Weihnachten); Hintergründe sind aus oder klar beleuchtet; Bänder-Effekte bekommen kein Wellenfunkeln mehr; die Taste der Benachrichtigung schaltet den Baum wirklich ein oder aus, auch außerhalb der Zeitpläne bis zum nächsten Wechsel (grün = an, rot = aus, wie der Timer), ohne die App zu schließen.</p>
<p><b>Neu in 1.06</b>: Die Schaltfläche <b>✨ Schnelle Stimmung</b> (und die Karte beim Start) schaltet den Baum mit einem Tipp ein — mit einer Stimmung wie Weihnachten, Silvester, Ruhig, Dynamisch, Party, Zufall oder DJ-Modus, die mindestens 5 Stunden in Schleife läuft. Die Zeitfenster wählen auch die <b>Wochentage</b> und lassen sich duplizieren. Rund zwanzig Effekte (Schnee, Feuer, Regen, Ballons, Bühnenvorhang …) haben eine <b>Richtung</b> zur Auswahl. <b>Tetris</b> ist ein echtes Spiel, perfekt gespielt, in klassischen Farben. Effekte der Familie <b>Musik</b> (mit Mikrofon) werden nicht mehr zufällig gezogen, außer du hakst sie an. Ein <b>Protokoll</b> (Tab Lichterketten) hält unerwartete Stopps der App und Verbindungsverluste fest.</p>
<p><b>Damit das Handy die App nicht beendet</b>: Sperre sie in der Liste der zuletzt verwendeten Apps (App-Symbol antippen, dann <b>Geöffnet lassen</b> oder das Schloss), nimm sie in die Apps auf, die nie in den Ruhezustand gehen (Samsung: Akku, Hintergrundnutzungsbeschränkungen) und stelle den Akku der App auf <b>Unbeschränkt</b>. Das verringert die Abbrüche stark, ohne sie immer zu beseitigen: Das Protokoll zeigt dir, ob die App gestoppt wurde.</p>
<h3>Wichtig: Die Show wird live gesendet</h3>
<p>Sapin Studio sendet die Show Bild für Bild an die Lichterkette: Im Speicher der Lichterkette wird nichts abgelegt. Das Telefon muss deshalb eingeschaltet bleiben, mit laufender App und im selben WLAN wie die Lichterkette. Stoppt es oder verliert es das WLAN, friert die Lichterkette beim letzten Bild ein und kehrt dann eventuell zu ihrem eigenen, in der Twinkly-App gespeicherten Modus zurück (nicht garantiert).</p>
<h3>Wenn etwas nicht klappt</h3>
<p><b>Ruckeln oder „Lichterkette nicht erreichbar“</b>: Geh näher an den Router, schließe die Twinkly-App und sieh dir die Diagnose-Karte an (Tab Lichterketten). <b>Effekte folgen dem Baum nicht</b>: Wiederhole die 3D-Erfassung in der Twinkly-App. <b>Keine Reaktion auf Musik</b>: Prüfe die Mikrofon-Berechtigung, leg das Telefon näher an den Lautsprecher, erhöhe die Empfindlichkeit.</p>
<h3>Gesundheit</h3>
<p>Sehr schnelle Effekte (Stroboskop, Blitze, DJ-Modus) können lichtempfindliche Personen oder Epileptiker belasten. Die Einstellungen werden automatisch gespeichert.</p>
</div>
<div data-l="pt"><h2>Bem-vindo ao Sapin Studio</h2>
<p>O Sapin Studio controla seu pisca-pisca Twinkly a partir deste telefone, com efeitos 3D que seguem a forma real da sua árvore. Tudo fica no seu Wi-Fi: sem conta, sem nuvem.</p>
<h3>Início rápido</h3>
<p>1. Aba <b>Pisca-piscas</b> → <b>Procurar meus pisca-piscas</b>. 2. Toque no grande botão vermelho <b>Acender na árvore</b>. 3. Escolha um efeito na aba <b>Efeitos</b>, ou deixe o <b>Acaso</b> fazer isso.</p>
<h3>No visor (no alto)</h3>
<p><b>❓ Ajuda</b> abre esta página. <b>🌐</b> muda o idioma. Abaixo da prévia, a linha <b>Tocando agora</b> mostra o nome do efeito. Enquanto o botão vermelho não ficar verde, você vê apenas a prévia no telefone: a árvore de verdade ainda não está sendo controlada.</p>
<h3>1. Conectar o pisca-pisca</h3>
<p>Primeiro configure o pisca-pisca uma vez com o app oficial da Twinkly (conexão Wi-Fi e o mapeamento 3D da árvore, para os efeitos seguirem a forma dela). Depois: telefone no <b>mesmo Wi-Fi</b> do pisca-pisca, app Twinkly <b>fechado</b>, e <b>Procurar meus pisca-piscas</b> (até 20 segundos). Vários pisca-piscas são reunidos em uma única árvore.</p>
<p>Não achou nada? Verifique se não é um Wi-Fi de «convidados» e se o pisca-pisca está ligado na tomada. Alguns roteadores bloqueiam a busca: digite então o endereço IP do pisca-pisca (aparece na lista de dispositivos do roteador) no campo <b>ou endereço IP</b> e toque em <b>Adicionar</b>. Você pode inverter cima/baixo ou frente/trás se a árvore estiver de cabeça para baixo.</p>
<h3>2. Efeitos</h3>
<p>Toque em um efeito para testá-lo. As famílias e ★ Favoritos filtram a lista. Você pode <b>sobrepor camadas</b> e escolher a <b>mistura</b>. Para cada efeito: <b>cores</b> (+ para adicionar, preto permitido, mínimo de 2 para degradês), <b>controles deslizantes</b>, <b>ponto de partida</b>, <b>direção</b>, <b>fundo</b> e <b>Cintilações adicionadas</b> (pontos que piscam, na cor que quiser). 🎲 dá um ajuste aleatório. <b>⭐ Salvar</b> guarda o efeito com todos os ajustes em Meus efeitos. Role pela borda direita: essa área não tem controles, assim você não move um sem querer.</p>
<h3>3. Acaso</h3>
<p>Marque as famílias (ou efeito por efeito, com Todos / Nenhum) de onde sortear. Os indicadores definem a proporção de cintilações, o clima calmo ou dinâmico e as transições. <b>Um efeito aleatório</b> cria só um; <b>Criar e iniciar</b> monta uma lista de reprodução inteira (até 300 efeitos).</p>
<h3>4. Meus efeitos e Lista</h3>
<p><b>Meus efeitos</b> reúne o que você salvou. ☆ = favorito geral, 🎵 = favorito reservado à música; os dois podem ser usados em Acaso e no modo DJ. <b>Lista</b>: Iniciar, Anterior / Próximo, duração de cada efeito (ou a mesma para todos), transições, embaralhar, em loop e salvar a lista.</p>
<h3>5. Música e modo DJ</h3>
<p>O microfone liga sozinho (permita na primeira vez) quando você inicia o modo DJ ou um efeito da família Música: o telefone escuta a caixa de som, então coloque-o bem perto. Os efeitos da família Música seguem o ritmo. O <b>modo DJ</b> escolhe os efeitos sozinho conforme o volume e o tempo, com três indicadores simples (velocidade, brilho, duração média de um efeito de 5 a 90 segundos; a troca acontece num grave forte ou drop); diminua a <b>Sensibilidade</b> se tudo disparar, aumente se nada se mexer.</p>
<p>O <b>modo DJ</b> liga o microfone sozinho e o desliga quando você o para; o ajuste de <b>Sensibilidade</b> fica logo abaixo do botão.</p>
<p><b>Manter a tela acesa.</b> O modo música precisa do app aberto e da tela acesa. Duas opções:</p>
<p>• <b>Opções do desenvolvedor do Android</b>: Configurações → Sobre o telefone → toque 7 vezes em «Número da versão»; depois Configurações → Sistema → Opções do desenvolvedor → ative <b>Permanecer ativo</b>: a tela não apaga enquanto o telefone estiver carregando (os menus variam conforme a marca).</p>
<p>• Ou um <b>app da Play Store</b> que mantenha a tela acesa.</p>
<p>Deixe o telefone na tomada. Se a música parar quando a tela bloquear, permita que o Sapin Studio funcione sem restrições nas configurações de bateria.</p>
<h3>6. Horários e modo noite</h3>
<p>Na aba <b>Pisca-piscas</b>, o cartão <b>Horários</b> programa sua árvore. Adicione faixas «de tal hora até tal hora» no modo <b>Dia</b> (brilho normal) ou <b>Noite</b> (brilho ajustável em <b>Brilho noturno</b>). Fora de todas as faixas, a árvore fica apagada. Exemplo: 07:00–23:00 Dia → a árvore acende às 7h e apaga às 23h; adicione 23:00–07:00 Noite para uma luz noturna suave. Faixas que passam da meia-noite são aceitas. O telefone precisa ficar ligado e na tomada, com o app aberto.</p>
<p><b>Controle remoto</b>: na aba <b>Pisca-piscas</b>, ative <b>Controle remoto</b> e escolha um código de 4 dígitos. Em outro aparelho na mesma rede Wi-Fi (iPhone, tablet, computador), abra o endereço mostrado no navegador e digite o código. O telefone Android continua sendo o motor: precisa ficar ligado com o app aberto (e é ele que escuta a música no modo DJ). Ative apenas em uma rede Wi-Fi de confiança. No fim da aba você vê a <b>versão</b> e um botão para <b>procurar atualizações</b>.</p>
<p><b>Novidades</b>: o botão <b>Recolher</b> sob a prévia a recolhe e a para para economizar bateria. Os blocos <b>Efeito</b>, <b>Ajustes</b> e <b>Cintilações</b> se recolhem com um toque. As <b>cintilações</b> têm várias cores (misturadas ou uma após a outra), um estilo (aleatório, varredura, onda, pulsos) e um controle de suavidade. Cada <b>faixa de horário</b> escolhe Dia ou Noite e inicia a lista de reprodução, o modo DJ ou nada mais; as faixas não podem se sobrepor e a lista continua de onde parou. A duração total da lista é exibida, e o cartão <b>Efeitos e listas</b> (aba Pisca-piscas) exporta ou importa seus favoritos e listas em um arquivo.</p>
<p><b>Também</b>: <b>Cor fixa</b> mostra uma ou várias cores sem se mexer (respiração em 0). Cada efeito tem seu <b>brilho</b>: reduza-o para as cintilações aparecerem. A <b>Ampulheta líquida</b> escorre do meio, em fio ou em gotas. Na aba Cordões: <b>Ligar automaticamente ao iniciar</b>, <b>Backup completo</b> e <b>Gerador de GIF</b>. As listas aceitam até 1000 efeitos e um cordão desconectado se reconecta sozinho.</p>
<p><b>Novidades da 1.08</b>: O app <b>interrompe menos as guirlandas</b> durante a animação (uma verificação por minuto) e pede ao Android um Wi-Fi mais rápido com a tela ligada, para reduzir os pequenos solavancos. As <b>faixas grossas coladas</b> (sem espaços pretos) aparecem mais vezes. <b>67 novas harmonias vivas</b> (com azuis profundos em plena luminosidade) (magenta com turquesa, laranja com violeta…): metade das escolhas ao acaso agora é intensa e luminosa.</p>
<p><b>Novidades da 1.07</b>: um bloco <b>Brilho</b> (global e noturno) na aba Guirlandas; o controle de <b>quadros por segundo</b> vai de 10 a 60 (30 por padrão); um botão <b>Testar a fluidez</b> no Diagnóstico; 30 efeitos menos bem-sucedidos foram removidos, e uma família <b>Especiais</b> (Contagem regressiva, Aurora boreal, Bolo de aniversário, Equalizador, Presentes) nunca é sorteada; os ambientes rápidos têm um controle de <b>cintilações</b> e as cintilações aleatórias são mais nítidas, muitas vezes brancas ou douradas. Os horários podem se sobrepor (vale o mais luminoso) e um novo horário começa sem dias marcados; os botões ⏮ ⏭ ficam sempre visíveis; uma <b>contagem regressiva automática</b> roda em 31 de dezembro à meia-noite (bloco Automações); 30 quadros por segundo por padrão; as cores aleatórias evitam fundos azuis foscos, tons quase iguais e amarelo berrante. Um <b>temporizador de desligamento</b> (Automatismos); a <b>notificação</b> tem botões ⏮ ⏭ 🎲, − e + para o <b>brilho cintilante</b> (de 10 em 10 %), Abrir e Parar; a caixa <b>Usar este app como controle remoto</b> transforma um telefone no controle do outro; o controle de cintilação dos ambientes rápidos e do Aleatório começa em <b>50 %</b>. O aleatório e os ambientes rápidos escolhem agora sobretudo entre mais de 40 <b>harmonias de cores</b> (suaves, vivas, verde e vermelho para o Natal); os fundos ficam apagados ou bem acesos; os efeitos de faixas já não têm cintilação em onda; o botão da notificação liga ou desliga de verdade a árvore, mesmo fora do horário até a próxima troca de faixa (verde se aceso, vermelho se apagado, como o temporizador) sem fechar o app.</p>
<p><b>Novidades da 1.06</b>: o botão <b>✨ Ambiente rápido</b> (e o cartão que abre ao iniciar) acende a árvore com um toque com um ambiente — Natal, Ano Novo, Calmo, Dinâmico, Festa, Aleatório ou Modo DJ — que toca em ciclo por pelo menos 5 horas. Os horários também escolhem os <b>dias da semana</b> e podem ser duplicados. Cerca de vinte efeitos (neve, fogo, chuva, balões, cortina de palco…) têm uma <b>direção</b> à escolha. O <b>Tetris</b> é um jogo de verdade, jogado com perfeição e nas cores clássicas. Os efeitos da família <b>Música</b> (que usam o microfone) não saem mais ao acaso, a menos que você os marque. Um <b>Registro</b> (aba Cordões) anota as paradas inesperadas do app e as perdas de conexão.</p>
<p><b>Para o celular não encerrar o app</b>: bloqueie-o na lista de apps recentes (toque no ícone do app e depois em <b>Manter aberto</b>, ou no cadeado), adicione-o aos apps que nunca entram em repouso (Samsung: Bateria, Limites de uso em segundo plano) e deixe a bateria do app em <b>Sem restrições</b>. Isso reduz muito as paradas sem sempre eliminá-las: o Registro mostra se o app foi parado.</p>
<h3>Importante: o show é enviado ao vivo</h3>
<p>O Sapin Studio envia o show quadro a quadro ao pisca-pisca: nada é guardado na memória dele. Por isso o telefone precisa ficar ligado, com o app aberto e no mesmo Wi-Fi do pisca-pisca. Se ele parar ou perder o Wi-Fi, o pisca-pisca congela no último quadro e depois pode voltar ao seu próprio modo salvo no app Twinkly (não é garantido).</p>
<h3>Se algo der errado</h3>
<p><b>Travadas ou «Pisca-pisca inacessível»</b>: chegue mais perto do roteador, feche o app Twinkly e veja o cartão Diagnóstico (aba Pisca-piscas). <b>Os efeitos não seguem a árvore</b>: refaça o mapeamento 3D no app Twinkly. <b>Sem reação à música</b>: verifique a permissão do microfone, aproxime o telefone da caixa de som, aumente a sensibilidade.</p>
<h3>Saúde</h3>
<p>Efeitos muito rápidos (Estroboscópio, flashes, modo DJ) podem incomodar pessoas fotossensíveis ou epiléticas. Os ajustes são salvos automaticamente.</p>
</div>
<div data-l="it"><h2>Benvenuto in Sapin Studio</h2>
<p>Sapin Studio comanda le tue luci Twinkly da questo telefono, con effetti 3D che seguono la forma reale del tuo albero. Tutto resta sul tuo Wi-Fi: nessun account, nessun cloud.</p>
<h3>Avvio rapido</h3>
<p>1. Scheda <b>Luci</b> → <b>Cerca le mie luci</b>. 2. Tocca il grande pulsante rosso <b>Accendi sull'albero</b>. 3. Scegli un effetto nella scheda <b>Effetti</b>, oppure lascia fare al <b>Caso</b>.</p>
<h3>Nel visualizzatore (in alto)</h3>
<p><b>❓ Aiuto</b> apre questa pagina. <b>🌐</b> cambia la lingua. Sotto l'anteprima, la riga <b>In corso</b> mostra il nome dell'effetto. Finché il pulsante rosso non diventa verde vedi solo l'anteprima sul telefono: l'albero vero non è ancora comandato.</p>
<h3>1. Collegare le luci</h3>
<p>Configura prima le luci una volta con l'app ufficiale Twinkly (connessione Wi-Fi e mappatura 3D dell'albero, così gli effetti ne seguono la forma). Poi: telefono sullo <b>stesso Wi-Fi</b> delle luci, app Twinkly <b>chiusa</b>, quindi <b>Cerca le mie luci</b> (fino a 20 secondi). Più luci vengono unite in un solo albero.</p>
<p>Non trova nulla? Controlla che non sia un Wi-Fi «ospiti» e che le luci siano alimentate. Alcuni router bloccano la ricerca: scrivi allora l'indirizzo IP delle luci (nell'elenco dei dispositivi del router) nel campo <b>o indirizzo IP</b> e tocca <b>Aggiungi</b>. Puoi invertire alto/basso o davanti/dietro se l'albero è capovolto.</p>
<h3>2. Effetti</h3>
<p>Tocca un effetto per provarlo. Le famiglie e ★ Preferiti filtrano l'elenco. Puoi <b>sovrapporre livelli</b> e scegliere la <b>mescolanza</b>. Per ogni effetto: <b>colori</b> (+ per aggiungerne uno, nero consentito, minimo 2 per le sfumature), <b>cursori</b>, <b>punto di partenza</b>, <b>orientamento</b>, <b>sfondo</b> e <b>Scintille aggiunte</b> (punti che lampeggiano, del colore che vuoi). 🎲 dà un'impostazione casuale. <b>⭐ Salva</b> conserva l'effetto con tutte le impostazioni in I miei effetti. Scorri dal bordo destro: quella zona non ha cursori, così non ne sposti uno per sbaglio.</p>
<h3>3. Caso</h3>
<p>Spunta le famiglie (o effetto per effetto, con Tutti / Nessuno) da cui pescare. Gli indicatori regolano la quota di scintille, l'atmosfera calma o dinamica e le transizioni. <b>Un effetto a caso</b> ne crea uno solo; <b>Crea e avvia</b> costruisce un'intera playlist (fino a 300 effetti).</p>
<h3>4. I miei effetti e Lista</h3>
<p><b>I miei effetti</b> raccoglie ciò che hai salvato. ☆ = preferito generale, 🎵 = preferito riservato alla musica; entrambi sono usabili in Caso e nella modalità DJ. <b>Lista</b>: Avvia, Precedente / Successivo, durata di ogni effetto (o la stessa per tutti), transizioni, mescola, in ripetizione e salvataggio della lista.</p>
<h3>5. Musica e modalità DJ</h3>
<p>Il microfono si attiva da solo (consentilo la prima volta) quando avvii la modalità DJ o un effetto della famiglia Musica: il telefono ascolta la cassa, quindi mettilo proprio accanto. Gli effetti della famiglia Musica seguono il ritmo. La <b>modalità DJ</b> sceglie gli effetti da sola in base a volume e tempo, con tre indicatori semplici (velocità, luminosità, durata media di un effetto da 5 a 90 secondi; il cambio avviene su un basso forte o un drop); abbassa la <b>Sensibilità</b> se tutto si scatena, alzala se non si muove nulla.</p>
<p>La <b>modalità DJ</b> attiva il microfono da sola e lo spegne quando la fermi; il regolatore di <b>Sensibilità</b> è subito sotto il pulsante.</p>
<p><b>Tenere lo schermo acceso.</b> La modalità musica richiede l'app aperta e lo schermo acceso. Due soluzioni:</p>
<p>• <b>Opzioni sviluppatore di Android</b>: Impostazioni → Informazioni sul telefono → tocca 7 volte «Numero build»; poi Impostazioni → Sistema → Opzioni sviluppatore → attiva <b>Resta attivo</b>: lo schermo non si spegne finché il telefono è in carica (i menu variano secondo la marca).</p>
<p>• Oppure un'<b>app del Play Store</b> che tiene lo schermo acceso.</p>
<p>Lascia il telefono collegato alla corrente. Se la musica si ferma quando lo schermo si blocca, consenti a Sapin Studio di funzionare senza restrizioni nelle impostazioni della batteria.</p>
<h3>6. Fasce orarie e modalità notte</h3>
<p>Nella scheda <b>Luci</b>, la carta <b>Fasce orarie</b> programma il tuo albero. Aggiungi fasce «dalle … alle …» in modalità <b>Giorno</b> (luminosità normale) o <b>Notte</b> (luminosità regolabile con <b>Luminosità notturna</b>). Fuori da tutte le fasce l'albero è spento. Esempio: 07:00–23:00 Giorno → l'albero si accende alle 7 e si spegne alle 23; aggiungi 23:00–07:00 Notte per una luce notturna soffusa. Sono ammesse fasce che superano la mezzanotte. Il telefono deve restare acceso e collegato alla corrente, con l'app aperta.</p>
<p><b>Telecomando</b>: nella scheda <b>Luci</b>, attiva <b>Telecomando</b> e scegli un codice a 4 cifre. Su un altro dispositivo con lo stesso Wi-Fi (iPhone, tablet, computer) apri nel browser l'indirizzo mostrato e digita il codice. Il telefono Android resta il motore: deve restare acceso con l'app aperta (ed è lui ad ascoltare la musica in modalità DJ). Attivalo solo su un Wi-Fi fidato. In fondo alla scheda vedi la <b>versione</b> e un pulsante per <b>cercare aggiornamenti</b>.</p>
<p><b>Novità</b>: il pulsante <b>Riduci</b> sotto l'anteprima la comprime e la ferma per risparmiare batteria. I blocchi <b>Effetto</b>, <b>Impostazioni</b> e <b>Scintillii</b> si comprimono con un tocco. Gli <b>scintillii</b> hanno più colori (mescolati o uno dopo l'altro), uno stile (casuale, scansione, onda, pulsazioni) e un cursore di morbidezza. Ogni <b>fascia oraria</b> sceglie Giorno o Notte e avvia la playlist, la modalità DJ o nient'altro; le fasce non possono sovrapporsi e la lista riprende da dove si era fermata. Viene mostrata la durata totale della lista, e la carta <b>Effetti e liste</b> (scheda Luci) esporta o importa preferiti e liste in un file.</p>
<p><b>Inoltre</b>: <b>Colore fisso</b> mostra uno o più colori senza muoversi (respiro a 0). Ogni effetto ha la sua <b>luminosità</b>: abbassala per far risaltare gli scintillii. La <b>Clessidra liquida</b> scorre dal centro, a filo o a gocce. Nella scheda Luci: <b>Accendi automaticamente all'avvio</b>, <b>Backup completo</b> e <b>Generatore di GIF</b>. Le liste arrivano a 1000 effetti e una luce scollegata si riconnette da sola.</p>
<p><b>Novità della 1.08</b>: L'app <b>disturba meno le ghirlande</b> durante l'animazione (un controllo al minuto) e chiede ad Android un Wi-Fi più reattivo a schermo acceso, per ridurre i piccoli scatti. Le <b>fasce larghe e attaccate</b> (senza spazi neri) escono più spesso. <b>67 nuove armonie vivaci</b> (anche blu profondi a piena luminosità) (magenta e turchese, arancio e viola…): una scelta casuale su due è ora decisa e luminosa.</p>
<p><b>Novità della 1.07</b>: un blocco <b>Luminosità</b> (globale e notturna) nella scheda Ghirlande; il cursore dei <b>fotogrammi al secondo</b> va da 10 a 60 (30 di default); un pulsante <b>Testa la fluidità</b> nella Diagnostica; 30 effetti meno riusciti sono stati rimossi e una famiglia <b>Speciali</b> (Conto alla rovescia, Aurora boreale, Torta di compleanno, Equalizzatore, Regali) non viene mai estratta a caso; le atmosfere rapide hanno un cursore di <b>scintillii</b> e gli scintillii casuali sono più nitidi, spesso bianchi o dorati. Le fasce orarie possono sovrapporsi (vince la più luminosa) e una nuova fascia parte senza giorni selezionati; i pulsanti ⏮ ⏭ sono sempre visibili; un <b>conto alla rovescia automatico</b> parte il 31 dicembre a mezzanotte (blocco Automazioni); 30 fotogrammi al secondo di default; i colori casuali evitano sfondi blu spenti, tonalità quasi uguali e giallo acceso. Un <b>timer di spegnimento</b> (Automatismi); la <b>notifica</b> ha i pulsanti ⏮ ⏭ 🎲, − e + per lo <b>scintillio</b> (a passi del 10 %), Apri e Ferma; la casella <b>Usa questa app come telecomando</b> trasforma un telefono nel telecomando dell'altro; il cursore dello scintillio delle atmosfere rapide e di Casuale parte da <b>50 %</b>. Il casuale e le atmosfere rapide pescano ora soprattutto fra oltre 40 <b>armonie di colori</b> (morbide, decise, verde e rosso per Natale); gli sfondi sono spenti o ben accesi; gli effetti a fasce non hanno più scintillio a onda; il pulsante della notifica accende o spegne davvero l'albero, anche fuori fascia fino al prossimo cambio (verde se acceso, rosso se spento, come il timer) senza chiudere l'app.</p>
<p><b>Novità della 1.06</b>: il pulsante <b>✨ Atmosfera rapida</b> (e la scheda che si apre all'avvio) accende l'albero con un tocco con un'atmosfera — Natale, Capodanno, Calmo, Dinamico, Festa, Casuale o Modalità DJ — che gira in ciclo per almeno 5 ore. Le fasce orarie scelgono anche i <b>giorni della settimana</b> e si possono duplicare. Una ventina di effetti (neve, fuoco, pioggia, palloncini, sipario…) hanno una <b>direzione</b> a scelta. Il <b>Tetris</b> è un vero gioco, giocato alla perfezione e con i colori classici. Gli effetti della famiglia <b>Musica</b> (che usano il microfono) non vengono più estratti a caso, salvo che tu li selezioni. Un <b>Registro</b> (scheda Luci) annota gli arresti imprevisti dell'app e le perdite di connessione.</p>
<p><b>Perché il telefono non chiuda l'app</b>: bloccala nell'elenco delle app recenti (tocca l'icona dell'app poi <b>Mantieni aperta</b>, o il lucchetto), aggiungila alle app che non vanno mai in sospensione (Samsung: Batteria, Limiti di utilizzo in background) e imposta la batteria dell'app su <b>Senza restrizioni</b>. Riduce molto gli arresti senza sempre eliminarli: il Registro ti dirà se l'app è stata fermata.</p>
<h3>Importante: lo spettacolo viene inviato in diretta</h3>
<p>Sapin Studio invia lo spettacolo fotogramma per fotogramma alle luci: nella loro memoria non viene salvato nulla. Il telefono deve quindi restare acceso, con l'app aperta e sullo stesso Wi-Fi delle luci. Se si ferma o perde il Wi-Fi, le luci si bloccano sull'ultimo fotogramma e poi possono tornare alla propria modalità salvata nell'app Twinkly (non è garantito).</p>
<h3>Se qualcosa non va</h3>
<p><b>Scatti o «Luce non raggiungibile»</b>: avvicinati al router, chiudi l'app Twinkly e guarda la scheda Diagnostica (scheda Luci). <b>Gli effetti non seguono l'albero</b>: rifai la mappatura 3D nell'app Twinkly. <b>Nessuna reazione alla musica</b>: controlla il permesso del microfono, avvicina il telefono alla cassa, aumenta la sensibilità.</p>
<h3>Salute</h3>
<p>Gli effetti molto veloci (Stroboscopio, flash, modalità DJ) possono dare fastidio a persone fotosensibili o epilettiche. Le impostazioni vengono salvate automaticamente.</p>
</div>
<button id="helpclose2" class="on" style="width:100%;margin-top:14px">Fermer</button></div></div>
<script>
const $=id=>document.getElementById(id);
const PRESETS=['rainbow','#ff0000','#ff6000','#ffb000','#ffff00','#00ff00',
'#00ffc0','#00c0ff','#0040ff','#8000ff','#ff00c0','#ff80a0','#ffffff',
'#000000'];
const SLIDERS=[['speed','Vitesse',.1,4,.1],['lum','Luminosité de l\'effet',0,100,1],['count','',1,12,1],
['taille','',0,100,1],['size','',0,100,1],['sparkle','Scintillements ajoutés',
0,100,1],['spark_fade','Douceur des scintillements',0,100,1],['bg','Luminosité du fond (0 = éteint)',0,100,1]];
let family='Tous';
const sel=new Set(),favpick=new Set(),FAVN='Mes favoris',FAVM='Favoris musique';
let selInit=false;
const GAUGES=[['spark','Scintillements dans',0,'%',50],
 ['mood','Ambiance : calme ← → dynamique',50,'',50],
 ['trans','Transitions : douces ← → vives',50,'',50]];
const gv={spark:50,mood:50,trans:50};
const sparkUI=[];   // curseurs de scintillement (Hasard, ambiance rapide) : une seule valeur partagée
let sparkTimer=0;
function setSpark(v,send){gv.spark=v;
  for(const [inp,val] of sparkUI){if(document.activeElement!==inp)inp.value=v;val.textContent=v+' %';}
  if(send){clearTimeout(sparkTimer);sparkTimer=setTimeout(()=>post({do:'spark',value:v}),300);}}
for(const [k,name] of GAUGES){
  const val=el('b',{textContent:gv[k]+(k==='spark'?' %':'')});
  const input=el('input',{type:'range',min:0,max:100,step:5,value:gv[k]});
  input.style.width='100%';
  if(k==='spark')sparkUI.push([input,val]);
  input.oninput=()=>{gv[k]=Number(input.value);
    val.textContent=gv[k]+(k==='spark'?' %':'');
    if(k==='spark')setSpark(gv.spark,true);};
  $('gauges').append(el('div',null,k==='spark'?el('label',null,name+' ',val,' des effets'):el('label',null,name+' ',val),input));
}
const DJG=[['speed','Vitesse des effets','single'],
 ['sparkle','Probabilité de scintillement','single'],
 ['bright','Luminosité sur les temps forts','single'],
 ['interval','Durée moyenne d\'un effet','seconds'],
 ['flash','Flashs généraux sur les basses','single'],
 ['accel','Accélérations sur les basses','single'],
 ['slow','Ralentis sur les gros drops','single'],
 ['reverse','Marche arrière sur les gros drops','single'],
 ['color','Changements de couleurs sur les drops','single'],
 ['pulse','Mouvement au tempo (à-coups sur chaque temps)','single']];
const djin={};
for(const [k,name,kind] of DJG){
  const val=el('b'),lo=el('input',{type:'range',min:kind==='seconds'?5:0,max:kind==='seconds'?90:100,step:kind==='seconds'?5:1}),
    hi=kind==='range'?el('input',{type:'range',min:0,max:100,step:5}):null;
  lo.style.width='100%';if(hi)hi.style.width='100%';
  djin[k]={lo,hi,val,kind};
  const send=()=>{
    if(hi&&Number(lo.value)>Number(hi.value)){
      if(document.activeElement===lo)hi.value=lo.value;else lo.value=hi.value;}
    const g={};
    for(const [q,,type] of DJG)g[q]=type!=='range'
      ?[0,Number(djin[q].lo.value)]
      :[Number(djin[q].lo.value),Number(djin[q].hi.value)];
    post({do:'dj',g});};
  const text=()=>val.textContent=hi?lo.value+' → '+hi.value:lo.value+(kind==='seconds'?' s':' %');
  lo.oninput=()=>{text();};lo.onchange=send;
  if(hi){hi.oninput=text;hi.onchange=send;}
  $('djg').append(el('div',{style:'margin-top:10px'},
    el('label',null,name+' ',val),lo,
    ...(hi?[el('div',{textContent:'maximum',style:'font-size:12px;color:#8f95c0'}),hi]:[])));
}
async function djToggle(){
  const on=!S.dj.on;
  await post({do:'dj',on});
  $('djmicmsg').textContent='';
  await ensureMic(on);
}
$('djon').onclick=()=>{
  if(!S.dj.on&&!S.djwarn){$('djwarn').hidden=false;applyLang();return;}
  djToggle();
};
$('djwarnok').onclick=async()=>{
  $('djwarn').hidden=true;await post({do:'djwarned'});djToggle();
};
$('djwarnhelp').onclick=async()=>{
  $('djwarn').hidden=true;await post({do:'djwarned'});
  $('help').hidden=false;$('help').scrollTop=0;applyLang();
};
function djui(){
  $('djon').textContent=S.dj.on?'■ Arrêter le mode DJ':'🤖 Lancer le mode DJ';
  $('djon').className='grow'+(S.dj.on?'':' on');
  for(const [k,,kind] of DJG){const d=djin[k];
    d.lo.value=kind!=='range'?S.dj.g[k][1]:S.dj.g[k][0];
    if(d.hi)d.hi.value=S.dj.g[k][1];
    d.val.textContent=d.hi?d.lo.value+' → '+d.hi.value:d.lo.value+(kind==='seconds'?' s':' %');}
  const groups=[...S.families,...[FAVN,FAVM].filter(k=>S.themes[k])];
  $('djthemes').replaceChildren(...groups.map(n=>{
    const on=S.dj.themes.includes(n);
    return el('button',{className:on?'on':'',textContent:(on?'✓ ':'')+n,
      onclick:()=>post({do:'dj',themes:on?S.dj.themes.filter(x=>x!==n)
        :[...S.dj.themes,n]})});}));
}
function musicui(){
  djui();
  $('gain2').value=S.music.gain;$('gainv2').textContent=S.music.gain;
}
let mic=null;
async function listen(){
  if(mic){clearInterval(mic.timer);mic.stream.getTracks().forEach(t=>t.stop());
    mic.ctx.close();mic=null;$('mic').textContent='🎤 Écouter la musique';
    $('mic').className='grow on';return;}
  try{
    if(!navigator.mediaDevices)throw new Error(
      "ouvre la page par l'adresse localhost:8080");
    const stream=await navigator.mediaDevices.getUserMedia({audio:{
      echoCancellation:false,noiseSuppression:false,autoGainControl:false}});
    const ctx=new (window.AudioContext||window.webkitAudioContext)();
    const an=ctx.createAnalyser();an.fftSize=1024;an.smoothingTimeConstant=.5;
    ctx.createMediaStreamSource(stream).connect(an);
    mic={stream,ctx,an,peak:.08,avg:0,last:0,buf:new Uint8Array(an.frequencyBinCount)};
    mic.timer=setInterval(tick,50);
    $('mic').textContent='■ Arrêter l’écoute';$('mic').className='grow';
  }catch(e){$('djmicmsg').textContent='Micro impossible : '+e.message;}
}
const EDGES=[1,3,5,8,13,22,38,70,140];
function tick(){
  mic.an.getByteFrequencyData(mic.buf);
  const raw=[];
  for(let i=0;i<8;i++){let t=0;
    for(let j=EDGES[i];j<EDGES[i+1];j++)t+=mic.buf[j];
    raw.push(t/(EDGES[i+1]-EDGES[i])/255);}
  mic.peak=Math.max(.08,Math.max(...raw),mic.peak*.995);
  const bands=raw.map(v=>Math.min(1,v/mic.peak));
  const bass=(bands[0]+bands[1])/2,mid=(bands[2]+bands[3]+bands[4])/3,
    high=(bands[5]+bands[6]+bands[7])/3;
  let sum=0;for(let j=1;j<140;j++)sum+=mic.buf[j];
  const loud=Math.min(1,sum/139/255*2.2);
  const now=performance.now();
  let beat=false;
  if(bass>mic.avg*1.3+.05&&now-mic.last>240&&bass>.35){beat=true;mic.last=now;}
  mic.avg=mic.avg*.92+bass*.08;
  fetch('/',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({do:'audio',bands,bass,mid,high,beat,loud})}).catch(()=>{});
}
function modal(text,label,then){
  const ok=el('button',{textContent:label||'OK',className:'on',onclick:()=>{box.remove();if(then)then();}});
  const box=el('div',{className:'modal'},el('div',{className:'card'},
    el('p',{textContent:text}),ok));
  document.body.append(box);
}
const MICTXT='Les effets de la famille Musique réagissent au son : ils utilisent le micro du téléphone. Autorise le micro quand il le demande, et laisse l\'écran du téléphone allumé pendant que ça joue : si l\'écran s\'éteint, le micro s\'arrête et ces effets ne bougent plus.';
function micWarn(){modal(MICTXT,'OK');}
const MOODLIST=[['Noël','🎄'],['Nouvel An','🥂'],['Calme','🌙'],
  ['Dynamique','⚡'],['Fête','🥳'],['Aléatoire','🎲'],['Mode DJ','🎧']];
function moodPanel(auto){
  if(document.getElementById('moodpanel'))return;
  const close=()=>box.remove();
  const body=el('div',{className:'card'},
    el('b',{textContent:'Ambiance rapide'}),
    el('p',{textContent:'Touche une ambiance : le sapin s\'allume et la lumière tourne en boucle pendant des heures.'}),
    S.sched.on?el('p',{className:'small',textContent:'Les plages horaires restent prioritaires : l\'ambiance joue pendant une plage et s\'arrête à la fin.'}):'');
  const grid=el('div',{className:'moodgrid'},...MOODLIST.map(([n,ic])=>
    el('button',{textContent:ic+' '+n,onclick:async()=>{
      if(n==='Mode DJ'){
        await post({do:'mood',name:'DJ'});
        grid.hidden=true;gainrow.hidden=false;return;}
      grid.querySelectorAll('button').forEach(b=>b.disabled=true);
      await post({do:'mood',name:n,spark:gv.spark});close();}})));
  const sval=el('b',{textContent:gv.spark+' %'});
  const srange=el('input',{type:'range',min:0,max:100,step:5,value:gv.spark,
    oninput:()=>setSpark(Number(srange.value),true)});
  sparkUI.push([srange,sval]);
  srange.style.width='100%';
  grid.append(el('div',{className:'moodspark'},el('label',null,'Scintillements ',sval),srange));
  const gain=el('input',{type:'range',min:0,max:100,value:S&&S.music?S.music.gain:50,
    oninput:()=>post({do:'music',gain:Number(gain.value)})});
  const gainrow=el('div',{hidden:true},
    el('p',{textContent:'Le mode DJ écoute la musique avec le micro du téléphone. Règle la sensibilité :'}),
    gain,
    el('button',{textContent:'OK',className:'on',onclick:close}));
  body.append(grid,gainrow,el('button',{textContent:auto?'Passer':'Fermer',
    className:'skip',onclick:close}));
  const box=el('div',{className:'modal',id:'moodpanel'},body);
  document.body.append(box);
}
function welcomePanel(){
  const upd=el('input',{type:'checkbox',checked:true});
  const box=el('div',{className:'modal',id:'welcome'},el('div',{className:'card'},
    el('b',{textContent:'Bienvenue dans Sapin Studio'}),
    el('p',{textContent:'Je cherche tes guirlandes sur le réseau. Ce téléphone doit être connecté au même Wi-Fi que les guirlandes.'}),
    el('p',{textContent:'⚠️ Attention : les effets de lumière (éclairs, stroboscope, clignotements rapides) peuvent gêner les personnes sensibles aux lumières clignotantes ou sujettes à l\'épilepsie photosensible.'}),
    el('div',{className:'row'},upd,el('span',{textContent:'Rechercher automatiquement les mises à jour'})),
    el('p',{style:'font-size:13px;color:#a9aed0',textContent:'Au lancement, au plus une fois par jour, l\'appli lit sur GitHub le numéro de la dernière version. Rien n\'est envoyé de toi. Tu peux le décocher ici ou plus tard dans l\'onglet Guirlandes.'}),
    el('button',{textContent:'J\'ai compris, on commence',className:'on',onclick:async()=>{
      box.remove();await post({do:'welcome',autoupd:upd.checked});moodPanel(true);}})));
  document.body.append(box);
}
let startDone=false,bannerOff='';
function startUp(){
  if(startDone)return;
  startDone=true;
  if(REMOTE)return;
  if(!S.welcomed){post({do:'scan'});welcomePanel();}
}
function themes(){
  const all=Object.keys(S.effects);
  if(!selInit){all.filter(n=>S.effects[n].family!=='Musique').forEach(n=>sel.add(n));selInit=true;}
  const fam=f=>all.filter(n=>S.effects[n].family===f);
  const chips=S.families.map(f=>{
    const names=fam(f),n=names.filter(x=>sel.has(x)).length;
    return el('button',{className:n===names.length?'on':'',
      textContent:(n===names.length?'✓ ':n?'½ ':'')+f+' ('+n+'/'+names.length+')',
      onclick:()=>{
        if(n===names.length)names.forEach(x=>sel.delete(x));
        else{names.forEach(x=>sel.add(x));if(f==='Musique')micWarn();}
        themes();}});});
  for(const [key,label] of [[FAVN,'⭐ Mes favoris'],[FAVM,'🎵 Favoris musique']])
    if(S.themes[key])chips.push(el('button',{
      className:favpick.has(key)?'on':'',
      textContent:(favpick.has(key)?'✓ ':'')+label,
      onclick:()=>{if(!favpick.delete(key)){favpick.add(key);if(key===FAVM)micWarn();}themes();}}));
  $('themes').replaceChildren(...chips);
  $('plist').replaceChildren(...S.families.flatMap(f=>[
    el('h4',{textContent:f,style:'margin:10px 0 2px'}),
    ...fam(f).map(n=>{
      const box=el('input',{type:'checkbox',checked:sel.has(n)});
      box.onchange=()=>{if(box.checked){sel.add(n);if(S.effects[n].family==='Musique')micWarn();}else sel.delete(n);themes();};
      return el('div',{className:'row'},box,
        el('span',{textContent:S.effects[n].icon+' '+n}));})]));
  const extra=[...favpick].length?' + favoris':'';
  $('pcount').textContent=sel.size+' effet(s) sélectionné(s)'+extra;
}
function randomSettings(){
  if(!sel.size&&!favpick.size){
    $('pcount').textContent='Choisis au moins un effet.';return null;}
  return {themes:[...favpick],pool:[...sel]};
}
function grid(){
  const now=S.layers[S.sel].effect;
  $('families').replaceChildren(...['Tous','★ Favoris','🎵 Favoris musique',...S.families].map(f=>
    el('button',{className:f===family?'on':'',textContent:f,
      onclick:()=>{family=f;grid();}})));
  $('foldnow').textContent=(S.effects[now]?S.effects[now].icon+' ':'')+now;
  const starred=S.stars.includes(now);
  $('star').textContent=starred?'★ Retirer « '+now+' » des favoris'
    :'☆ Mettre « '+now+' » en favori';
  $('star').className='grow'+(starred?' on':'');
  $('star').onclick=()=>post({do:'star',name:now});
  const musicStarred=S.music_stars.includes(now);
  $('musicstar').textContent=musicStarred?'🎵 Retirer des favoris musique'
    :'🎵 Ajouter aux favoris musique';
  $('musicstar').className='grow'+(musicStarred?' on':'');
  $('musicstar').onclick=()=>post({do:'music_star',name:now});
  const list=Object.entries(S.effects).filter(([n,v])=>family==='Tous'||
    (family==='★ Favoris'?S.stars.includes(n):
     family==='🎵 Favoris musique'?S.music_stars.includes(n):v.family===family));
  $('grid').replaceChildren(...list.map(([n,v])=>el('button',
    {className:n===now?'on':'',
     onclick:()=>{editing=-1;post({do:'effect',name:n});$('fold_fx').classList.add('shut');}},
    el('i',{textContent:v.icon}),(S.stars.includes(n)?'★ ':'')+(S.music_stars.includes(n)?'🎵 ':'')+n)));
  if(!list.length)$('grid').append(el('span',{textContent:'Aucun effet dans cette sélection.'}));
}
let S,editing=-1,shown='',listShow=30;
async function post(a){
  const r=await fetch('/',{method:'POST',
    headers:{'Content-Type':'application/json'},body:JSON.stringify(a)});
  if(r.ok)show(await r.json(),true);
}
const param=(key,value)=>post({do:'param',key,value});
function el(tag,props,...kids){
  const e=Object.assign(document.createElement(tag),props||{});
  e.append(...kids);return e;
}
function swatch(c,fn,on){
  const b=el('button',{className:'swatch'+(c==='rainbow'?' rb':'')+
    (on?' on':''),onclick:fn,title:c==='rainbow'?'Arc-en-ciel':c});
  if(c!=='rainbow')b.style.background=c;return b;
}
for(const [k,name,min,max,step] of SLIDERS){
  const text=el('span',{id:'l_'+k,textContent:name}),val=el('b');
  const input=el('input',{type:'range',id:k,min,max,step});
  input.oninput=()=>val.textContent=input.value;
  input.onchange=()=>param(k,Number(input.value));
  $(k==='bg'?'bgcard':k==='sparkle'||k==='spark_fade'?'sparkcard':'sliders').append(el('div',{id:'w_'+k},
    el('label',null,text,val),input));
}
function fromHue(h,white){
  const f=n=>{const k=(n+h/60)%6;
    const v=1-(1-white/100)*Math.max(0,Math.min(k,4-k,1));
    return Math.round(v*255).toString(16).padStart(2,'0');};
  return '#'+f(5)+f(3)+f(1);
}
function toHue(c){
  if(c[0]!=='#')return [0,0];
  const [r,g,b]=[1,3,5].map(i=>parseInt(c.substr(i,2),16));
  const hi=Math.max(r,g,b),d=hi-Math.min(r,g,b);
  const h=!d?0:hi===r?((g-b)/d+6)%6:hi===g?(b-r)/d+2:(r-g)/d+4;
  return [Math.round(h*60)%360,hi?Math.round((1-d/hi)*100):0];
}
let hueDrag=false;
function bubble(inp,c){const b=$('bubble'),r=inp.getBoundingClientRect(),
  f=(inp.value-inp.min)/(inp.max-inp.min),x=r.left+18+f*(r.width-36);
  b.style.background=c;b.style.left=x+'px';
  b.style.top=Math.max(4,r.top-86)+'px';b.classList.add('on');}
function bubbleHide(){$('bubble').classList.remove('on');}
function colors(){
  const p=S.layers[S.sel],list=p.colors;
  if(editing>=list.length)editing=-1;
  const els=list.map((c,i)=>swatch(c,()=>{editing=editing===i?-1:i;colors();},
    editing===i));
  if(list.length<8)els.push(el('button',{className:'swatch',textContent:'+',
    onclick:()=>{editing=list.length;param('colors',[...list,'#ffffff']);}}));
  $('colors').replaceChildren(...els);
  $('picker').hidden=editing<0;
  if(editing<0)return;
  const set=c=>param('colors',list.map((x,i)=>i===editing?c:x));
  $('presets').replaceChildren(...PRESETS.map(c=>swatch(c,()=>set(c),
    list[editing]===c)));
  const [h,w]=toHue(list[editing]);
  if(!hueDrag){$('hue').value=h;$('white').value=w;}
  const paint=()=>{const hv=Number($('hue').value),wv=Number($('white').value);
    $('white').style.background='linear-gradient(90deg,'+fromHue(hv,0)+',#fff)';
    const c=fromHue(hv,wv);$('huedot').style.background=c;return c;};
  paint();
  for(const id of ['hue','white']){const bar=$(id);
    bar.oninput=()=>bubble(bar,paint());
    bar.onpointerdown=bar.ontouchstart=()=>{hueDrag=true;bubble(bar,paint());};
    bar.onpointerup=bar.onpointercancel=bar.ontouchend=()=>{bubbleHide();setTimeout(()=>{hueDrag=false;},400);};
    bar.onchange=()=>{hueDrag=false;bubbleHide();
      set(fromHue(Number($('hue').value),Number($('white').value)));};}
  $('delcolor').hidden=list.length<2;
  $('delcolor').onclick=()=>{const i=editing;editing=-1;
    param('colors',list.filter((x,j)=>j!==i));};
}
function fill(id,list){
  const cur=[...$(id).options].map(o=>o.value).join('|');
  if(cur!==list.join('|'))
    $(id).replaceChildren(...list.map(v=>new Option(v,v)));
}
let micBusy=false;
async function ensureMic(want){
  if(REMOTE)return;
  if(micBusy||want===!!mic)return;
  micBusy=true;
  try{await listen();}finally{micBusy=false;}
}
function micCheck(s){
  const key=JSON.stringify([s.now,s.playing,s.dj.on,s.index]);
  if(key===micCheck.key||micBusy)return;
  micCheck.key=key;
  const names=s.playing?s.items.flatMap(i=>i.names||[]):s.now;
  const need=s.dj.on
    ||names.some(n=>S.effects[n]&&S.effects[n].family==='Musique');
  ensureMic(need);
}
function show(s,force){
  S=s;
  if(s.spark_pct!==undefined&&s.spark_pct!==gv.spark&&!sparkTimer)setSpark(s.spark_pct,false);
  if(s.lit!==undefined&&window.AndroidRemote&&AndroidRemote.setLit&&s.lit!==window._lit_last){window._lit_last=s.lit;try{AndroidRemote.setLit(s.lit);}catch(e){}}
  if(s.spark_pct!==undefined&&window.AndroidRemote&&AndroidRemote.setSpark&&s.spark_pct!==window._sp_last){window._sp_last=s.spark_pct;try{AndroidRemote.setSpark(s.spark_pct);}catch(e){}}
  startUp();
  micCheck(s);
  $('status').textContent=s.status;
  $('status').hidden=!s.status||/ réunies? : \d+ LED\.$/.test(s.status);
  const nowtxt=s.now.map(n=>(S.effects[n]?S.effects[n].icon+' ':'')+n).join(' + ');
  $('nowname').textContent=nowtxt;$('nowbar').hidden=!nowtxt;
  $('perf').textContent='Images par seconde : '+s.perf.fps+' (objectif '+s.fps+') · calcul '
    +s.perf.calc+' ms par image · plus longue pause '+s.perf.worst+' ms · pauses de plus d\'une demi-seconde : '
    +s.perf.pauses+' · erreurs réseau : '+s.perf.neterr;
  schedui();metaui();
  $('djnow').textContent=!s.dj.on?'DJ arrêté.':'DJ actif · '+(s.dj.mode==='attente'
    ?'en attente de musique (ambiance douce)':'musique '+s.dj.mode+' (intensité '
    +s.dj.level+' %'+(s.dj.bpm?', '+s.dj.bpm+' battements/min':'')+')')+' · '+s.dj.now;
  $('live').textContent=s.lit?'● Allumé sur le sapin (toucher pour arrêter)'
    :'Allumer sur le sapin';
  $('live').className=s.lit?'on':'';
  $('scan').disabled=s.busy;
  const key=JSON.stringify([s.layers,s.sel,s.items,s.index,s.playing,s.lights,
    s.favorites,s.previewing,s.shows,s.stars,s.music_stars,s.music.react,s.music.gain,s.dj.on,s.dj.themes,s.dj.g]);
  if(!force&&key===shown)return;
  shown=key;
  const p=s.layers[s.sel],info=s.effects[p.effect];
  const chips=s.layers.map((l,i)=>el('button',{
    className:i===s.sel?'on':'',
    textContent:(i+1)+'. '+s.effects[l.effect].icon+' '+l.effect,
    onclick:()=>{editing=-1;post({do:'select',i});}}));
  if(s.layers.length<3)chips.push(el('button',{textContent:'+ Calque',
    onclick:()=>post({do:'layer_add'})}));
  $('layers').replaceChildren(...chips);
  $('moderow').hidden=s.sel===0;
  fill('mode',s.modes);fill('direction',info.orient||s.directions);
  fill('origin',s.origins);fill('flow',s.flows);
  $('flow').value=p.flow;$('w_flow').hidden=!info.flow;
  $('origin').value=p.origin;$('w_origin').hidden=!info.origin;
  $('mode').value=p.mode;$('direction').value=p.direction;
  grid();
  for(const [k] of SLIDERS){
    $(k).value=p[k];
    $(k).previousSibling.lastChild.textContent=p[k];
  }
  for(const k of ['count','taille','size']){
    $('w_'+k).hidden=!info.sliders[k];
    if(info.sliders[k])$('l_'+k).textContent=info.sliders[k];}
  $('w_direction').hidden=!info.direction;
  // ces effets couvrent tout le sapin : pas de fond, sauf avec du noir
  $('bgbox').hidden=s.sel>0||(['Bandes de couleurs','Dégradé qui défile',
    "Sucre d'orge",
    'Culbuto','Couleur fixe'].includes(p.effect)&&!p.colors.includes('#000000'));
  $('bgcolors').replaceChildren(...PRESETS.filter(c=>c!=='#000000').map(c=>
    swatch(c,()=>post({do:'param',key:'bg_color',value:c}),p.bg_color===c)));
  $('sparkopts').hidden=!p.sparkle;$('w_spark_fade').hidden=!p.sparkle;
  fill('spark_cmode',s.spark_cmodes);fill('spark_style',s.spark_styles);
  fill('spark_dir',s.directions);
  $('spark_cmode').value=p.spark_cmode;$('spark_style').value=p.spark_style;
  $('spark_dir').value=p.spark_dir;
  $('w_spark_dir').hidden=!['Balayage','Vague'].includes(p.spark_style);
  const scur=p.sparkle_colors.length?p.sparkle_colors:[p.sparkle_color];
  $('sparkcolors').replaceChildren(...PRESETS.filter(c=>c!=='#000000').map(c=>
    swatch(c,()=>{const n=scur.includes(c)?scur.filter(x=>x!==c):[...scur,c];
      if(n.length)post({do:'param',key:'sparkle_colors',value:n});},
      scur.includes(c))));
  $('rainbow').checked=p.rainbow;
  colors();
  $('bright').value=s.bright;
  $('bright').previousElementSibling.lastChild.textContent=s.bright+' %';
  for(const k of ['loop'])$(k).checked=s[k];
  if(document.activeElement!==$('fps'))$('fps').value=s.fps;
  $('fpsval').textContent=s.fps;
  const fd=$('fpsdecl');fd.hidden=!(s.framerates&&s.framerates.length);
  if(!fd.hidden)fd.textContent='Cadence annoncée par tes guirlandes : '+s.framerates.join(' · ')+' images par seconde';
  const act=(text,a)=>el('button',{textContent:text,onclick:()=>post(a())});
  const lkey=JSON.stringify([s.items,s.playing,s.index,s.previewing,s.transitions,listShow]);
  if(lkey!==window.lastList){window.lastList=lkey;
  $('items').replaceChildren(...s.items.slice(0,listShow).flatMap((it,i)=>{
    const now=s.playing&&i===s.index;
    const kind=el('select',{className:'grow'});
    kind.replaceChildren(...s.transitions.map(v=>new Option(v,v)));
    kind.value=it.transition;
    kind.onchange=()=>post({do:'item',i,change:{transition:kind.value}});
    const secs=el('input',{type:'number',min:.5,max:10,step:.5,
      value:it.trans_time});
    secs.style.width='68px';
    secs.onchange=()=>post({do:'item',i,change:{trans_time:secs.value}});
    const seeing=s.previewing===i;
    const trans=el('div',{className:'trans'},
      el('div',{textContent:i?'Transition entre '+i+' et '+(i+1)
        :'Transition quand la liste reboucle'}),
      el('div',{className:'row'},kind,secs,
        act(seeing?'■':'👁',()=>seeing?{do:'preview_stop'}:{do:'preview',i})));
    const time=el('input',{type:'number',min:3,value:it.duration});
    time.style.width='80px';
    time.onchange=()=>post({do:'item',i,change:{duration:time.value}});
    const card=el('div',{className:'card'},
      el('div',{textContent:(now?'▶ ':'')+(i+1)+'. '+it.names.join(' + ')}),
      el('div',{className:'row'},time,el('span',{className:'grow',
        textContent:'secondes'}),act('↑',()=>({do:'up',i})),
        act('↓',()=>({do:'down',i})),
        act('✕',()=>({do:'delete',i}))));
    return [trans,card];}));
  if(s.items.length>listShow)$('items').append(el('button',{className:'on',style:'width:100%;margin:10px 0',
    textContent:'Afficher la suite ('+(s.items.length-listShow)+' restants)',
    onclick:()=>{listShow+=30;window.lastList=null;show(S,true);}}));}
  {const tot=s.items.reduce((a,it)=>a+Number(it.duration||0),0),
    h=Math.floor(tot/3600),m=Math.floor(tot%3600/60),sec=Math.round(tot%60);
   $('listtotal').textContent=h?h+' h '+m+' min':m+' min '+sec+' s';}
  themes();musicui();
  $('shows').replaceChildren(...s.shows.map((l,i)=>el('div',{className:'card'},
    el('div',{textContent:'💾 '+l.name+' · '+l.count+' effets · '+
      Math.floor(l.seconds/60)+' min '+(l.seconds%60)+' s'}),
    el('div',{className:'row'},
      el('button',{className:'grow on',textContent:'Lancer',
        onclick:()=>post({do:'show_load',i})}),
      act('✕',()=>({do:'show_delete',i}))))));
  if(!s.shows.length)$('shows').textContent='Aucune liste enregistrée.';
  $('favs').replaceChildren(...s.favorites.map((f,i)=>el('div',
    {className:'card'},
    el('div',{textContent:(f.star?'★ ':'⭐ ')+f.name}),
    el('div',{className:'row'},
      el('button',{className:'grow on',textContent:'Jouer',
        onclick:()=>post({do:'fav_load',i})}),
      act(f.star?'★ Favori':'☆ Favori',()=>({do:'fav_star',i})),
      act('+ Liste',()=>({do:'fav_add',i,duration:$('duration').value})),
      act('✕',()=>({do:'fav_delete',i}))))));
  if(!s.favorites.length)$('favs').textContent=
    'Rien pour le moment. Dans Effets, touche « Enregistrer ».';
  $('lights').replaceChildren(...s.lights.map(l=>{
    const use=el('input',{type:'checkbox',checked:l.used});
    use.onchange=()=>post({do:'light',ip:l.ip,on:use.checked});
    const card=el('div',{className:'card'},el('div',{className:'row'},use,
      el('span',{className:'grow',textContent:l.label+' ('+l.ip+')'+
        (l.online?'':' - hors ligne')})));
    return card;}));
}
for(const b of document.querySelectorAll('nav button'))b.onclick=()=>{
  for(const o of document.querySelectorAll('nav button')){
    o.className=o===b?'on':'';$('tab-'+o.dataset.tab).hidden=o!==b;}
  window.scrollTo(0,0);
};
for(const k of ['scan','live','layer_del','play','stop_list'])
  $(k).onclick=()=>post({do:k});
$('prev').onclick=()=>post({do:'list_prev'});
$('next').onclick=()=>post({do:'list_next'});
$('vprev').onclick=()=>post({do:'list_prev'});
$('vnext').onclick=()=>post({do:'list_next'});
$('save_now').onclick=()=>post({do:'fav_save',name:''});
$('shuffle').onclick=()=>post({do:'list_shuffle'});
$('rtrans').onclick=()=>post({do:'list_transitions'});
$('setdur').onclick=()=>post({do:'list_duration',duration:$('alldur').value||30});
$('random_effect').onclick=()=>post({do:'randomize'});
$('connect').onclick=()=>post({do:'connect',ip:$('ip').value});
$('mode').onchange=e=>param('mode',e.target.value);
$('direction').onchange=e=>param('direction',e.target.value);
$('origin').onchange=e=>param('origin',e.target.value);
$('flow').onchange=e=>param('flow',e.target.value);
$('rainbow').onchange=e=>param('rainbow',e.target.checked);
$('bright').onchange=e=>post({do:'set',key:'bright',
  value:Number(e.target.value)});
$('fluid').onclick=async()=>{
  const out=$('fluidres');out.hidden=false;
  if(!S.live){out.textContent=tr('Allume d\'abord le sapin, puis relance le test.');return;}
  $('fluid').disabled=true;
  const base=S.perf.neterr;let worst=0,fpsMin=999,calc=0,n=0;
  post({do:'ping'});
  for(let i=1;i<=10;i++){
    out.textContent=tr('Mesure en cours :')+' '+i+' / 10 s';
    await new Promise(r=>setTimeout(r,1000));
    const p=S.perf;worst=Math.max(worst,p.worst);
    if(p.fps)fpsMin=Math.min(fpsMin,p.fps);calc=Math.max(calc,p.calc);n++;}
  const ping=(S.pingms||[]).slice();
  const target=S.fps,errs=S.perf.neterr-base;
  const slow=worst>150||fpsMin<target*.85||calc>1000/target*.8;
  const net=errs>0||ping.some(v=>v<0||v>150);
  let v;
  if(slow&&net)v=tr('Le téléphone et le réseau montrent tous les deux des à-coups.');
  else if(slow)v=tr('Le problème vient plutôt du téléphone : il envoie les images de façon irrégulière.');
  else if(net)v=tr('Le problème vient plutôt du réseau : les guirlandes répondent mal ou lentement.');
  else v=tr('Tout va bien : l\'envoi est régulier.');
  out.textContent=v+' '+tr('Plus longue pause :')+' '+worst+' ms · '+tr('cadence :')+' '+(fpsMin<999?fpsMin:'?')+' '+tr('images par seconde (objectif')+' '+target+')'+(ping.length?' · '+tr('réponse des guirlandes :')+' '+ping.map(x=>x<0?tr('aucune'):x+' ms').join(', '):'')+' · '+tr('erreurs réseau :')+' '+errs+'. '+tr('Mesure approximative.');
  $('fluid').disabled=false;};
$('fps').oninput=e=>{$('fpsval').textContent=e.target.value;};
$('fps').onchange=e=>post({do:'fps',value:e.target.value});
$('add').onclick=()=>post({do:'add',duration:$('duration').value});
$('pall').onclick=()=>{Object.keys(S.effects).filter(n=>S.effects[n].family!=='Musique').forEach(n=>sel.add(n));themes();};
$('pnone').onclick=()=>{sel.clear();favpick.clear();themes();};
$('surprise').onclick=()=>{const r=randomSettings();if(r)post(Object.assign(
  {do:'surprise',layers:$('rlayers').value},r,gv));};
$('rauto').onchange=()=>$('rsecs').hidden=$('rauto').checked;
$('show').onclick=()=>{const r=randomSettings();if(r)post(Object.assign(
  {do:'show',layers:$('rlayers').value,number:$('rnumber').value,
  auto:$('rauto').checked,duration:$('rduration').value||30},r,gv));};
$('mic').onclick=listen;
$('gain2').onchange=()=>post({do:'music',gain:Number($('gain2').value)});
$('gain2').oninput=()=>$('gainv2').textContent=$('gain2').value;
// ----- version, mise à jour, télécommande
const REMOTE=!['127.0.0.1','localhost','[::1]'].includes(location.hostname);
function metaui(){
  $('autostart').checked=!!S.autostart;
  if(window.AndroidRemote&&AndroidRemote.isOn&&AndroidRemote.isOn())$('rapp').checked=true;
  {const sl=S.sleep_left||0,b=$('sleepnow');b.hidden=!sl;b.textContent=sl?tr('Extinction dans')+' '+Math.ceil(sl/60)+' min':'';$('sleepgo').textContent=tr(sl?'Annuler':'Lancer');}$('nyear').checked=!!S.nyear;
  const jt=(S.journal||'').split('\n').map(l=>{
    const q=l.match(/^(\d\d\/\d\d \d\d:\d\d)  (.*)$/);
    return q?q[1]+'  '+(lang==='fr'?q[2]:trCore(q[2])):l;}).join('\n').trim();
  const jshow=jt||(lang==='fr'?'Aucun événement pour l\'instant.':trCore('Aucun événement pour l\'instant.'));
  if($('jtext').textContent!==jshow)$('jtext').textContent=jshow;
  $('ver').textContent=S.version;$('iocard').hidden=REMOTE&&false;
  const u=S.upd;
  $('upd_wait').hidden=u.state!=='checking';$('upd_ok').hidden=u.state!=='ok';
  $('upd_err').hidden=u.state!=='error';$('upd_new').hidden=u.state!=='new';
  $('updtag').textContent=u.tag;$('updlink').href=u.url;
  $('updbanner').hidden=!(u.state==='new'&&bannerOff!==u.tag);$('bantag').textContent=u.tag;$('banlink').href=u.url;
  $('autoupd').checked=!!S.autoupd;
  $('updbtn').disabled=u.state==='checking';
  $('remotecard').hidden=REMOTE;
  const r=S.remote;
  $('remoteon').checked=r.on;$('remotebox').hidden=!r.on;
  $('remoteurl').textContent=r.url;
  $('remotecur').textContent=r.pin;
  if(document.activeElement!==$('remotepin'))$('remotepin').value=r.pin;
}
async function exportFile(kind,name){
  const text=await(await fetch('/export/'+kind)).text();
  if(window.AndroidSave){AndroidSave.saveText(name,'application/json',text);return;}
  const a=el('a',{href:URL.createObjectURL(new Blob([text],{type:'application/json'})),
    download:name});
  document.body.append(a);a.click();a.remove();
}
$('jexp').onclick=async()=>{
  const text=await(await fetch('/journal')).text();
  if(window.AndroidSave){AndroidSave.saveText('sapin-journal.txt','text/plain',text);return;}
  const a=el('a',{href:URL.createObjectURL(new Blob([text],{type:'text/plain'})),download:'sapin-journal.txt'});
  document.body.append(a);a.click();a.remove();};
let jArm=0;
$('jclear').onclick=()=>{
  if(Date.now()-jArm>4000){jArm=Date.now();$('jclear').textContent='Touche encore pour vider';
    setTimeout(()=>$('jclear').textContent='Vider',4000);return;}
  jArm=0;$('jclear').textContent='Vider';post({do:'journal_clear'});};
$('exp_all').onclick=()=>exportFile('all','sapin-sauvegarde.json');
let impArm=0;
$('imp_all').onclick=()=>{
  if(Date.now()-impArm<4000){impArm=0;$('imp_all').textContent='Restaurer une sauvegarde';$('impallfile').click();return;}
  impArm=Date.now();$('imp_all').textContent='Ça remplace tout : touche encore pour confirmer';
  setTimeout(()=>{if(impArm){impArm=0;$('imp_all').textContent='Restaurer une sauvegarde';}},4000);};
$('impallfile').onchange=async()=>{
  const f=$('impallfile').files[0];$('impallfile').value='';if(!f)return;
  let data=null;try{data=JSON.parse(await f.text());}catch(e){}
  await post({do:'import',data});
  $('back_ok').hidden=S.import_ok!==true;$('back_bad').hidden=S.import_ok!==false;
  setTimeout(()=>{$('back_ok').hidden=$('back_bad').hidden=true;},5000);
};
$('gifopen').onclick=()=>{location.href='/gif';};
$('moodbtn').onclick=()=>moodPanel(false);
$('autostart').onchange=()=>post({do:'autostart',on:$('autostart').checked});
$('sleepgo').onclick=()=>post({do:'sleep',min:(S.sleep_left?0:+$('sleepmin').value)});
$('rapp').onchange=()=>{
  if(!$('rapp').checked&&window.AndroidRemote&&AndroidRemote.isOn&&AndroidRemote.isOn()){AndroidRemote.disable();return;}
  $('rappbox').hidden=!$('rapp').checked;
  const m=$('rappmsg');m.hidden=!($('rapp').checked&&!window.AndroidRemote);
  m.textContent=tr('Disponible seulement dans l\'appli Android.');};
$('rappgo').onclick=()=>{const m=$('rappmsg');
  if(!window.AndroidRemote){m.hidden=false;m.textContent=tr('Disponible seulement dans l\'appli Android.');return;}
  const u=$('rappurl').value.trim(),p=$('rapppin').value.trim();
  if(!u||!/^\d{4}$/.test(p)){m.hidden=false;m.textContent=tr('Écris l\'adresse et le code à 4 chiffres.');return;}
  AndroidRemote.enable(u,p);};
$('nyear').onchange=()=>post({do:'nyear',on:$('nyear').checked});
$('exp_fav').onclick=()=>exportFile('fav','sapin-favoris.json');
$('exp_list').onclick=()=>exportFile('list','sapin-liste.json');
$('exp_shows').onclick=()=>exportFile('shows','sapin-listes.json');
$('imp').onclick=()=>$('impfile').click();
$('impfile').onchange=async()=>{
  const f=$('impfile').files[0];$('impfile').value='';if(!f)return;
  let data=null;try{data=JSON.parse(await f.text());}catch(e){}
  await post({do:'import',data});
  $('imp_ok').hidden=S.import_ok!==true;$('imp_bad').hidden=S.import_ok!==false;
  setTimeout(()=>{$('imp_ok').hidden=$('imp_bad').hidden=true;},5000);
};
let verTaps=[];
$('ver').onclick=()=>{const n=Date.now();verTaps=verTaps.filter(t=>n-t<3000);verTaps.push(n);
  if(verTaps.length>=5)location.href='/gif';};
$('updbtn').onclick=()=>post({do:'upd'});
$('autoupd').onchange=()=>post({do:'autoupd',on:$('autoupd').checked});
$('bandel').onclick=()=>{bannerOff=S.upd.tag;$('updbanner').hidden=true;};
$('remoteon').onchange=()=>post({do:'remote',on:$('remoteon').checked});
function savePin(){const v=$('remotepin').value.replace(/\D/g,'');
  $('remotepin').value=v;
  if(/^\d{4}$/.test(v)){post({do:'remote',pin:v});
    $('remotesaved').hidden=false;setTimeout(()=>$('remotesaved').hidden=true,2000);}}
$('remotesave').onclick=savePin;
$('remotepin').oninput=()=>{if($('remotepin').value.replace(/\D/g,'').length===4)savePin();};
// ----- plages horaires
const DAYN=['Lun','Mar','Mer','Jeu','Ven','Sam','Dim'];
function slotSpan(sl){
  const t=x=>{const [h,m]=x.split(':');return h*60+ +m;};
  const a=t(sl.start),b=t(sl.end),set=new Set();
  for(const d of (sl.days||[0,1,2,3,4,5,6]))
    for(let k=0;k<(b-a+1440)%1440;k++)set.add((d*1440+a+k)%10080);
  return set;
}
function schedProblem(slots){
  const used=new Set();
  for(const sl of slots){
    if(sl.start===sl.end)return 'same';
    const sp=slotSpan(sl);
  }
  return '';
}
function sendSched(change){
  const c=JSON.parse(JSON.stringify(S.sched));
  change(c);
  const bad=schedProblem(c.slots);
  $('schedover').hidden=bad!=='overlap';$('schedsame').hidden=bad!=='same';
  if(bad){schedui.key=null;setTimeout(()=>{$('schedover').hidden=$('schedsame').hidden=true;},4000);
    show(S,true);return;}
  post({do:'sched',on:c.on,night:c.night,slots:c.slots});
}
const MODEN={day:'Jour',night:'Nuit',off:'Éteint'};
const SELN={day:'Jour',night:'Nuit'};
const SELA={list:'Liste de lecture',dj:'Mode DJ',keep:'Sans changement'};
function schedui(){
  const c=S.sched;
  $('schednow').textContent=c.on?'Il est '+c.clock+' · mode actuel : '+MODEN[c.mode]
    +(c.until?' (jusqu\'à '+(c.mode==='off'&&c.until_day!==c.today&&c.until_day!=null?DAYN[c.until_day]+' ':'')+c.until+')':''):'';
  const key=JSON.stringify([c.on,c.slots,c.night]);
  const act=document.activeElement;
  if(key===schedui.key||(act&&$('slots').contains(act)&&/INPUT|SELECT/.test(act.tagName)))return;
  schedui.key=key;
  $('schedon').checked=c.on;$('night').value=c.night;$('nightv').textContent=c.night+' %';
  $('slots').replaceChildren(...c.slots.map((sl,i)=>{
    const mode=el('select',{onchange:()=>sendSched(x=>x.slots[i].mode=mode.value)},
      ...Object.entries(SELN).map(([v,t])=>new Option(t,v)));
    mode.value=sl.mode in SELN?sl.mode:'day';
    const what=el('select',{onchange:()=>sendSched(x=>x.slots[i].act=what.value)},
      ...Object.entries(SELA).map(([v,t])=>new Option(t,v)));
    what.value=sl.act in SELA?sl.act:'keep';
    const days=sl.days||[0,1,2,3,4,5,6];
    const dayrow=el('div',{className:'days'},...DAYN.map((nm,d)=>
      el('button',{textContent:nm,className:days.includes(d)?'on':'',
        onclick:()=>sendSched(x=>{const cur=x.slots[i].days||[0,1,2,3,4,5,6];
          const has=cur.includes(d);
          x.slots[i].days=(has?cur.filter(v=>v!==d):cur.concat([d])).sort();})})));
    return el('div',{className:'slot'},
      el('input',{type:'time',value:sl.start,
        onchange:e=>e.target.value&&sendSched(x=>x.slots[i].start=e.target.value)}),
      el('span',{textContent:'à'}),
      el('input',{type:'time',value:sl.end,
        onchange:e=>e.target.value&&sendSched(x=>x.slots[i].end=e.target.value)}),
      mode,what,dayrow,
      el('button',{textContent:'Dupliquer',onclick:()=>sendSched(x=>{
        const cur=x.slots[i].days||[0,1,2,3,4,5,6];
        const rest=[0,1,2,3,4,5,6].filter(v=>!cur.includes(v));
        x.slots.splice(i+1,0,Object.assign({},x.slots[i],{days:rest.length?rest:cur}));})}),
      el('button',{textContent:'Supprimer',onclick:()=>sendSched(x=>x.slots.splice(i,1))}));}));
}
$('schedon').onchange=()=>sendSched(x=>x.on=$('schedon').checked);
$('night').oninput=()=>$('nightv').textContent=$('night').value+' %';
$('night').onchange=()=>sendSched(x=>x.night=Number($('night').value));
for(const k of ['spark_cmode','spark_style','spark_dir'])
  $(k).onchange=()=>param(k,$(k).value);
$('addslot').onclick=()=>sendSched(x=>{
  const last=x.slots[x.slots.length-1];
  x.slots.push({start:last?last.end:'18:00',end:last?(last.end==='07:00'?'12:00':'07:00'):'23:00',
    mode:last&&last.mode==='day'?'night':'day',act:'list',days:[]});});
$('rsave').onclick=async()=>{
  await post({do:'fav_save',name:''});
  $('rsave').textContent='✓ Enregistré dans Mes effets';
  setTimeout(()=>$('rsave').textContent="⭐ Enregistrer l'effet affiché",1500);
};
function saveList(id,name){
  const label=$(id).textContent;
  $(id).onclick=async()=>{
    if(!S.items.length)return;
    await post({do:'show_save',name:name()});
    $('showname').value='';$(id).textContent='✓ Enregistré';
    setTimeout(()=>$(id).textContent=label,1500);
  };
}
saveList('ssave',()=>'');
saveList('show_save',()=>$('showname').value);
$('fav_save').onclick=async()=>{
  await post({do:'fav_save',name:$('favname').value});
  $('favname').value='';$('fav_save').textContent='✓ Enregistré';
  setTimeout(()=>$('fav_save').textContent='⭐ Enregistrer',1500);
};
$('loop').onchange=e=>post({do:'loop',value:e.target.checked});
let viewOpen=true;
try{viewOpen=localStorage.getItem('sapin_view')!=='0';}catch(e){}
function viewApply(){
  $('viewbox').classList.toggle('min',!viewOpen);
  $('viewtoggle').textContent=viewOpen?'Réduire':'Aperçu';
}
$('viewtoggle').onclick=()=>{viewOpen=!viewOpen;
  try{localStorage.setItem('sapin_view',viewOpen?'1':'0');}catch(e){}
  viewApply();viewKick();};
viewApply();
for(const h of document.querySelectorAll('.foldh')){
  const box=h.parentNode,key='sapin_fold_'+h.dataset.k;
  try{const v=localStorage.getItem(key);if(v==='0')box.classList.add('shut');else if(v==='1')box.classList.remove('shut');}catch(e){}
  h.onclick=()=>{box.classList.toggle('shut');
    try{localStorage.setItem(key,box.classList.contains('shut')?'0':'1');}catch(e){}};
}
let drawOn=false;
function viewKick(){if(viewOpen&&!document.hidden&&!drawOn){drawOn=true;draw();}}
document.addEventListener('visibilitychange',viewKick);
async function draw(){
  if(document.hidden||!viewOpen){drawOn=false;return;}   /* replié : plus aucune demande ni minuteur */
  try{
    const f=await(await fetch('/frame')).json();
    const v=$('view'),w=v.clientWidth,h=v.clientHeight,d=devicePixelRatio||1;
    if(v.width!==Math.round(w*d)){v.width=Math.round(w*d);
      v.height=Math.round(h*d);}
    const c=v.getContext('2d');c.setTransform(d,0,0,d,0,0);
    c.clearRect(0,0,w,h);
    f.sort((a,b)=>a[2]-b[2]);
    const wide=Math.min(w*.9,h*.85);
    for(const [x,y,z,col] of f){
      c.fillStyle=col;c.beginPath();
      c.arc(w/2+(x-.5)*wide,h*.95-y*h*.9,1.8+z*1.2,0,7);c.fill();}
  }catch(e){}
  setTimeout(draw,150);
}
async function refresh(){
  try{show(await(await fetch('/state')).json());}
  catch(e){$('status').textContent="Le moteur est arrêté. Ferme et rouvre l'appli.";}
  setTimeout(refresh,1500);
}
if(!REMOTE)post({do:'tz',offset:new Date().getTimezoneOffset()});
viewKick();refresh();
// ---------------------------------------------------------------- Langues
const TR={"es": {"Bandes de couleurs": "Bandas de colores", "Spirale": "Espiral", "Phare tournant": "Faro giratorio", "Anneaux du centre": "Anillos del centro", "Vague qui remplit": "Ola que llena", "Grosse vague": "Gran ola", "Dégradé qui défile": "Degradado en movimiento", "Respiration": "Respiración", "Rideau de scène": "Telón de escenario", "Guirlandes empilées": "Guirnaldas apiladas", "Plasma": "Plasma", "Scintillements": "Destellos", "Cascade scintillante": "Cascada brillante", "Neige": "Nieve", "Congère de neige": "Ventisca", "Illumination du sapin": "Iluminación del árbol", "Bougies": "Velas", "Feu": "Fuego", "Feux d'artifice": "Fuegos artificiales", "Compte à rebours": "Cuenta atrás", "Poussière de fée": "Polvo de hadas", "Lucioles": "Luciérnagas", "Tornade enchantée": "Tornado encantado", "Double hélice": "Doble hélice", "Comètes magiques": "Cometas mágicos", "Papillon": "Mariposa", "Vitrail": "Vidriera", "Lampe à lave": "Lámpara de lava", "Onde de choc": "Onda de choque", "Aurore boréale": "Aurora boreal", "Galaxie": "Galaxia", "Kaléidoscope": "Caleidoscopio", "Éclairs": "Relámpagos", "Pluie de météores": "Lluvia de meteoros", "Bulle voyageuse": "Burbuja viajera", "Bulles qui éclatent": "Burbujas que estallan", "Cœurs qui montent": "Corazones que suben", "Cœur battant": "Corazón latiendo", "Citrouilles": "Calabazas", "Chauves-souris": "Murciélagos", "Fantômes": "Fantasmas", "Feuilles d'automne": "Hojas de otoño", "Confettis": "Confeti", "Ballons": "Globos", "Gâteau d'anniversaire": "Tarta de cumpleaños", "Fusées de fête": "Cohetes de fiesta", "Boule disco": "Bola de discoteca", "Égaliseur": "Ecualizador", "Ola du stade": "Ola de estadio", "Océan": "Océano", "Fleurs qui éclosent": "Flores que brotan", "Sucre d'orge": "Bastón de caramelo", "Cadeaux": "Regalos", "Lames tournantes": "Aspas giratorias", "Gyroscope fou": "Giroscopio loco", "Damier 3D": "Tablero 3D", "Culbuto": "Tentetieso", "Balles rebondissantes": "Pelotas rebotando", "Tremblement de terre": "Terremoto", "Machine à laver": "Lavadora", "Big bang": "Big bang", "Trou noir": "Agujero negro", "Glitch": "Glitch", "Ascenseurs fous": "Ascensores locos", "Gelée tremblotante": "Gelatina temblorosa", "Laser éventail": "Láser abanico", "Laser balayage": "Láser barrido", "Lasers croisés": "Láseres cruzados", "Laser show": "Show láser", "Pluie de lasers": "Lluvia de láseres", "Projecteurs": "Focos", "Basses": "Graves", "Bandes en sens inverse": "Bandas en sentido contrario", "Spirales contraires": "Espirales opuestas", "Petits serpents": "Serpientes pequeñas", "Pluie numérique": "Lluvia digital", "Ping-pong de lumière": "Ping-pong de luz", "Boule à facettes": "Bola de espejos", "Stroboscope": "Estroboscopio", "Tunnel de lumière": "Túnel de luz", "Spectre musical": "Espectro musical", "Pulsations": "Pulsaciones", "Flash au rythme": "Flash al ritmo", "Niveau de volume": "Nivel de volumen", "Formes": "Formas", "Noël": "Navidad", "Magie": "Magia", "Fêtes & saisons": "Fiestas y estaciones", "Déjantés 3D": "Locuras 3D", "Boîte de nuit": "Discoteca", "Musique": "Música", "Bas vers haut": "De abajo a arriba", "Haut vers bas": "De arriba a abajo", "Gauche vers droite": "De izquierda a derecha", "Droite vers gauche": "De derecha a izquierda", "Arrière vers avant": "De atrás hacia delante", "Avant vers arrière": "De delante hacia atrás", "Diagonale": "Diagonal", "Du centre vers l'extérieur": "Del centro hacia fuera", "Autour du sapin": "Alrededor del árbol", "Fondu": "Fundido", "Balayage vers le haut": "Barrido hacia arriba", "Balayage vers le bas": "Barrido hacia abajo", "Balayage gauche-droite": "Barrido izquierda-derecha", "Balayage arrière-avant": "Barrido atrás-delante", "Spirale magique": "Espiral mágica", "Depuis le centre": "Desde el centro", "Étincelles magiques": "Chispas mágicas", "Passage par le noir": "Paso por negro", "Éclair blanc": "Destello blanco", "Pixels aléatoires": "Píxeles aleatorios", "Aucune": "Ninguna", "En bas": "Abajo", "Au centre": "En el centro", "En haut": "Arriba", "À gauche": "A la izquierda", "À droite": "A la derecha", "En bas et en haut": "Abajo y arriba", "Les deux coins du bas": "Las dos esquinas de abajo", "Ajouter la lumière": "Sumar la luz", "Poser par-dessus": "Poner encima", "Luminosité au rythme": "Brillo al ritmo", "Vitesse selon le volume": "Velocidad según el volumen", "Luminosité et vitesse": "Brillo y velocidad", "Anneaux à chaque temps fort": "Anillos en cada tiempo fuerte", "Calme la torsion": "Calma la torsión", "Densité des boules": "Densidad de las bolas", "Douceur du bord": "Suavidad del borde", "Durée de chaque éclair": "Duración de cada relámpago", "Envergure": "Envergadura", "Faisceaux par source": "Haces por fuente", "Fondu entre les bandes": "Fundido entre bandas", "Force des secousses": "Fuerza de las sacudidas", "Hauteur de la lumière": "Altura de la luz", "Hauteur des colonnes": "Altura de las columnas", "Hauteur des flammes": "Altura de las llamas", "Hauteur du rideau": "Altura de la cortina", "Hauteur maximale": "Altura máxima", "Largeur de la ola": "Anchura de la ola", "Largeur de la vague": "Anchura de la ola", "Largeur des anneaux (100 = collés)": "Anchura de los anillos (100 = pegados)", "Largeur des bandes (100 = collées)": "Anchura de las bandas (100 = pegadas)", "Largeur des bras": "Anchura de los brazos", "Largeur des couleurs": "Anchura de los colores", "Largeur des faisceaux": "Anchura de los haces", "Largeur des faisceaux (100 = collés)": "Anchura de los haces (100 = pegados)", "Largeur des flammes": "Anchura de las llamas", "Largeur des pixels": "Anchura de los píxeles", "Largeurs qui changent au hasard": "Anchuras que cambian al azar", "Longueur de la cascade": "Longitud de la cascada", "Longueur de la traîne": "Longitud de la estela", "Longueur de la traînée": "Longitud de la estela", "Longueur des serpents": "Longitud de las serpientes", "Longueur des traits": "Longitud de los trazos", "Longueur des traînées": "Longitud de las estelas", "Nombre d'anneaux": "Número de anillos", "Nombre d'explosions": "Número de explosiones", "Nombre d'étages": "Número de pisos", "Nombre de balles": "Número de pelotas", "Nombre de ballons": "Número de globos", "Nombre de bandes": "Número de bandas", "Nombre de bougies": "Número de velas", "Nombre de branches": "Número de ramas", "Nombre de bras": "Número de brazos", "Nombre de bulles": "Número de burbujas", "Nombre de cadeaux": "Número de regalos", "Nombre de cercles": "Número de círculos", "Nombre de chauves-souris": "Número de murciélagos", "Nombre de citrouilles": "Número de calabazas", "Nombre de colonnes": "Número de columnas", "Nombre de comètes": "Número de cometas", "Nombre de couleurs en rond": "Número de colores en círculo", "Nombre de couloirs": "Número de carriles", "Nombre de cœurs": "Número de corazones", "Nombre de disques": "Número de discos", "Nombre de faisceaux": "Número de haces", "Nombre de fantômes": "Número de fantasmas", "Nombre de feuilles": "Número de hojas", "Nombre de fleurs": "Número de flores", "Nombre de flocons": "Número de copos", "Nombre de fusées": "Número de cohetes", "Nombre de fées": "Número de hadas", "Nombre de lames": "Número de cuchillas", "Nombre de lucioles": "Número de luciérnagas", "Nombre de morceaux": "Número de trozos", "Nombre de météores": "Número de meteoros", "Nombre de projecteurs": "Número de focos", "Nombre de quartiers": "Número de gajos", "Nombre de serpents": "Número de serpientes", "Nombre de torsades": "Número de torsiones", "Nombre de tours": "Número de vueltas", "Nombre de tranches": "Número de rebanadas", "Part de facettes allumées": "Proporción de facetas encendidas", "Profondeur (100 = jusqu'au noir)": "Profundidad (100 = hasta el negro)", "Quantité d'éclats": "Cantidad de chispas", "Quantité d'étoiles": "Cantidad de estrellas", "Quantité de confettis": "Cantidad de confeti", "Quantité de traits": "Cantidad de trazos", "Rythme des éclairs": "Ritmo de los relámpagos", "Scintillement des boules": "Destello de las bolas", "Taille de la bulle": "Tamaño de la burbuja", "Taille de la galaxie": "Tamaño de la galaxia", "Taille des ailes": "Tamaño de las alas", "Taille des balles": "Tamaño de las pelotas", "Taille des ballons": "Tamaño de los globos", "Taille des boules": "Tamaño de las bolas", "Taille des bulles": "Tamaño de las burbujas", "Taille des cadeaux": "Tamaño de los regalos", "Taille des cases": "Tamaño de las casillas", "Taille des chiffres": "Tamaño de los dígitos", "Taille des citrouilles": "Tamaño de las calabazas", "Taille des confettis": "Tamaño del confeti", "Taille des couches": "Tamaño de las capas", "Taille des cœurs": "Tamaño de los corazones", "Taille des explosions": "Tamaño de las explosiones", "Taille des facettes": "Tamaño de las facetas", "Taille des fantômes": "Tamaño de los fantasmas", "Taille des feuilles": "Tamaño de las hojas", "Taille des flammes": "Tamaño de las llamas", "Taille des fleurs": "Tamaño de las flores", "Taille des flocons": "Tamaño de los copos", "Taille des gerbes": "Tamaño de los estallidos", "Taille des lucioles": "Tamaño de las luciérnagas", "Taille des motifs": "Tamaño de los motivos", "Taille des météores": "Tamaño de los meteoros", "Taille des points": "Tamaño de los puntos", "Taille des ronds": "Tamaño de los círculos", "Taille des taches": "Tamaño de las manchas", "Taille des vagues": "Tamaño de las olas", "Taille des zones qui flashent": "Tamaño de las zonas que destellan", "Taille des étoiles": "Tamaño de las estrellas", "Taille du cœur": "Tamaño del corazón", "Taille du gâteau": "Tamaño de la tarta", "Torsion": "Torsión", "Écart des spirales": "Separación de las espirales", "Écart entre les bandes": "Separación entre bandas", "Écart entre les tours": "Separación entre vueltas", "Épaisseur de l'onde": "Grosor de la onda", "Épaisseur de l'éclair": "Grosor del rayo", "Épaisseur des anneaux": "Grosor de los anillos", "Épaisseur des brins": "Grosor de los hilos", "Épaisseur des cercles": "Grosor de los círculos", "Épaisseur des disques": "Grosor de los discos", "Épaisseur des joints noirs": "Grosor de las juntas negras", "Épaisseur des lames": "Grosor de las cuchillas", "Épaisseur des ondes": "Grosor de las ondas", "Allumer sur le sapin": "Encender en el árbol", "● Allumé sur le sapin (toucher pour arrêter)": "● Encendido en el árbol (toca para parar)", "Calques (effets superposés)": "Capas (efectos superpuestos)", "Mélange": "Mezcla", "Retirer": "Quitar", "Effet": "Efecto", "Couleurs": "Colores", "Autre": "Otro", "Supprimer": "Eliminar", "Supprimer cette couleur": "Eliminar este color", "Couleur sur mesure": "Color personalizado", "Plus ou moins de blanc": "Más o menos blanco", "Tout en arc-en-ciel": "Todo en arcoíris", "Réglages": "Ajustes", "🎲 Aléatoire pour cet effet": "🎲 Aleatorio para este efecto", "Point de départ": "Punto de partida", "Orientation": "Orientación", "Fond (derrière l'effet)": "Fondo (detrás del efecto)", "Couleur des scintillements": "Color de los destellos", "Garder cet effet": "Conservar este efecto", "⭐ Enregistrer": "⭐ Guardar", "Effets où le hasard pioche": "Efectos entre los que elige el azar", "Tous": "Todos", "Aucun": "Ninguno", "Choisir effet par effet": "Elegir efecto por efecto", "Style": "Estilo", "Calques par effet": "Capas por efecto", "🎲 Un effet au hasard": "🎲 Un efecto al azar", "⭐ Enregistrer l'effet affiché": "⭐ Guardar el efecto mostrado", "Créer un spectacle au hasard": "Crear un espectáculo al azar", "Nombre d'effets": "Número de efectos", "Durées automatiques": "Duraciones automáticas", "Secondes par effet": "Segundos por efecto", "Créer et lancer": "Crear y reproducir", "Remplace la liste de lecture actuelle. Avec des thèmes, la durée de chaque effet varie autour de la valeur choisie.": "Sustituye la lista de reproducción actual. La duración de cada efecto varía en torno al valor elegido.", "💾 Enregistrer ce spectacle": "💾 Guardar este espectáculo", "Mode DJ automatique": "Modo DJ automático", "Thèmes où le DJ pioche (aucun = tous les effets) :": "Temas entre los que elige el DJ (ninguno = todos los efectos):", "Le sapin écoute la musique": "El árbol escucha la música", "🎤 Écouter la musique": "🎤 Escuchar la música", "■ Arrêter l’écoute": "■ Dejar de escuchar", "Le téléphone écoute avec son micro : pose-le près de l'enceinte. Garde cette page ouverte et l'écran allumé. Les effets de la famille « Musique » suivent le rythme ; sans micro ils jouent un rythme d'exemple.": "El teléfono escucha con su micrófono: ponlo cerca del altavoz. Mantén esta página abierta y la pantalla encendida. Los efectos de la familia «Música» siguen el ritmo; sin micrófono reproducen un ritmo de ejemplo.", "Sensibilité": "Sensibilidad", "Tous les effets": "Todos los efectos", "« Tous les effets » : la lumière et/ou la vitesse de n'importe quel effet suit la musique.": "«Todos los efectos»: la luz y/o la velocidad de cualquier efecto sigue la música.", "Mes effets enregistrés": "Mis efectos guardados", "⭐ Favoris : effets généraux · 🎵 Favoris musique : effets réservés aux ambiances musicales. Les deux sélections sont disponibles dans Hasard et dans le mode DJ.": "⭐ Favoritos: efectos generales · 🎵 Favoritos de música: efectos reservados a ambientes musicales. Ambas selecciones están disponibles en Azar y en el modo DJ.", "⏮ Précédent": "⏮ Anterior", "▶ Lancer": "▶ Iniciar", "Suivant ⏭": "Siguiente ⏭", "En boucle": "En bucle", "Stop": "Parar", "💾 Enregistrer l'effet en cours": "💾 Guardar el efecto actual", "Durée (secondes)": "Duración (segundos)", "Ajouter l'effet en cours": "Añadir el efecto actual", "Même durée pour tous": "Misma duración para todos", "Appliquer": "Aplicar", "🔀 Mélanger la liste": "🔀 Mezclar la lista", "🎲 Transitions au hasard": "🎲 Transiciones al azar", "💾 Enregistrer la liste": "💾 Guardar la lista", "Mes listes enregistrées": "Mis listas guardadas", "Les effets de la liste": "Los efectos de la lista", "Chercher mes guirlandes": "Buscar mis guirnaldas", "Ajouter": "Añadir", "Luminosité": "Brillo", "Inverser haut et bas": "Invertir arriba y abajo", "Inverser avant et arrière": "Invertir delante y detrás", "Diagnostic": "Diagnóstico", "Effets": "Efectos", "Hasard": "Azar", "Mes effets": "Mis efectos", "Liste": "Lista", "Guirlandes": "Guirnaldas", "Nom de la liste": "Nombre de la lista", "ou adresse IP": "o dirección IP", "+ Calque": "+ Capa", "+ Liste": "+ Lista", "Accélérations sur les basses": "Aceleraciones en los graves", "Ambiance : calme ← → dynamique": "Ambiente: calmado ← → dinámico", "Aucun effet dans cette sélection.": "Ningún efecto en esta selección.", "Aucune liste enregistrée.": "Ninguna lista guardada.", "Changements de couleurs sur les drops": "Cambios de color en los drops", "Choisis au moins un effet.": "Elige al menos un efecto.", "Favoris musique": "Favoritos de música", "Mes favoris": "Mis favoritos", "Flashs généraux sur les basses": "Destellos generales en los graves", "Luminosité du fond (0 = éteint)": "Brillo del fondo (0 = apagado)", "Luminosité sur les temps forts": "Brillo en los tiempos fuertes", "Marche arrière sur les gros drops": "Marcha atrás en los grandes drops", "Mouvement au tempo (à-coups sur chaque temps)": "Movimiento al tempo (golpes en cada tiempo)", "Probabilité de scintillement": "Probabilidad de destello", "Ralentis sur les gros drops": "Cámara lenta en los grandes drops", "Rien pour le moment. Dans Effets, touche « Enregistrer ».": "Nada por ahora. En Efectos, toca «Guardar».", "Scintillements ajoutés": "Destellos añadidos", "Scintillements dans … des effets": "Destellos en … de los efectos", "Transition quand la liste reboucle": "Transición cuando la lista vuelve a empezar", "Transitions : douces ← → vives": "Transiciones: suaves ← → vivas", "Vitesse des effets": "Velocidad de los efectos", "DJ arrêté.": "DJ detenido.", "en attente de musique (ambiance douce)": "esperando música (ambiente suave)", "■ Arrêter le mode DJ": "■ Detener el modo DJ", "🤖 Lancer le mode DJ": "🤖 Iniciar el modo DJ", "★ Favori": "★ Favorito", "☆ Favori": "☆ Favorito", "★ Favoris": "★ Favoritos", "🎵 Ajouter aux favoris musique": "🎵 Añadir a favoritos de música", "🎵 Retirer des favoris musique": "🎵 Quitar de favoritos de música", "⭐ Mes favoris": "⭐ Mis favoritos", "🎵 Favoris musique": "🎵 Favoritos de música", "✓ Enregistré dans Mes effets": "✓ Guardado en Mis efectos", "Programme arrêté sur le téléphone.": "El programa se detuvo en el teléfono.", "Le moteur est arrêté. Ferme et rouvre l'appli.": "El motor está detenido. Cierra y vuelve a abrir la app.", "intense": "intensa", "calme": "tranquila", "Calme": "Calmado", "Dynamique": "Dinámico", "Spectacle au hasard": "Espectáculo al azar", "Ma liste": "Mi lista", "Ma spirale": "Mi espiral", "Aide": "Ayuda", "Langue": "Idioma", "Fermer": "Cerrar", "Que fait cet effet ?": "¿Qué hace este efecto?", "Appuie sur Chercher mes guirlandes.": "Pulsa Buscar mis guirnaldas.", "Aucune guirlande connectée.": "Ninguna guirnalda conectada.", "Recherche en cours (jusqu'à 20 secondes)...": "Buscando (hasta 20 segundos)...", "Aucune guirlande trouvée. Vérifie le Wi-Fi.": "No se encontró ninguna guirnalda. Comprueba el Wi-Fi.", "Connecte d'abord une guirlande.": "Conecta primero una guirnalda.", "Arc-en-ciel": "Arcoíris", "Vitesse": "Velocidad", "maximum": "máximo", "Fréquence des changements d'effet": "Frecuencia de cambio de efecto", "En cours": "En reproducción", "Astuce : pour que l'écran reste allumé pendant la musique, active « Rester allumé » dans les options pour les développeurs d'Android (l'écran reste allumé tant que le téléphone charge), ou utilise une appli du Play Store qui garde l'écran allumé. Détails dans l'aide ❓.": "Consejo: para que la pantalla siga encendida con la música, activa «Mantener activo» en las opciones de desarrollador de Android (la pantalla sigue encendida mientras el teléfono carga), o usa una app de Play Store que mantenga la pantalla encendida. Más detalles en la ayuda ❓.", "Plages horaires": "Horarios", "Activer les plages horaires": "Activar los horarios", "Luminosité de nuit": "Brillo nocturno", "Jour": "Día", "Nuit": "Noche", "Éteint": "Apagado", "+ Ajouter une plage": "+ Añadir un horario", "à": "a", "Jour : luminosité normale. Nuit : luminosité réduite. Éteint : le sapin reste noir. En dehors des plages, c'est le mode jour. Les plages allument et éteignent le sapin toutes seules.": "Día: brillo normal. Noche: brillo reducido. Apagado: el árbol se queda a oscuras. Fuera de cualquier horario se aplica el modo día. Los horarios encienden y apagan el árbol solos.", "Le micro s'active tout seul avec le mode DJ et s'arrête avec lui.": "El micrófono se activa solo con el modo DJ y se detiene con él.", "Sur les basses : flashs généraux et accélérations. Sur les gros drops : ralentis, marche arrière, changements de couleurs et d'effet. Le scintillement ne dépend pas des basses : à 0 % il n'y en a jamais, sinon des salves de points flashy apparaissent au hasard. Sans micro, le DJ reste en ambiance douce.": "En los graves: destellos generales y aceleraciones. En los grandes drops: cámara lenta, marcha atrás, cambios de color y de efecto. El destello no depende de los graves: al 0 % no hay nunca; si no, aparecen ráfagas de puntos llamativos al azar. Sin micrófono, el DJ se queda en ambiente suave.", "Neige qui s'accumule": "Nieve que se acumula", "Sablier liquide": "Reloj de arena líquido", "Sablier de sable": "Reloj de arena", "Tetris": "Tetris", "Nombre de filets": "Número de hilos", "Épaisseur du filet": "Grosor del hilo", "Taille du sablier": "Tamaño del reloj de arena", "Épaisseur de la neige": "Grosor de la nieve", "Nombre de gouttes": "Número de gotas", "Largeur des ondulations": "Anchura de las ondas", "Taille des ondulations": "Tamaño de las ondas", "Vague douce": "Ola suave", "Vers le centre": "Hacia el centro", "Persiennes": "Persianas", "Rideau qui s'ouvre": "Cortina que se abre", "Cascade de colonnes": "Cascada de columnas", "Flash coloré": "Destello de color", "Bandes alternées": "Bandas alternas", "Anneau lumineux": "Anillo luminoso", "Durée moyenne d'un effet": "Duración media de un efecto", "Jour : luminosité normale. Nuit : luminosité réduite. En dehors des plages, le sapin est éteint. Les plages allument et éteignent le sapin toutes seules.": "Día: brillo normal. Noche: brillo reducido. Fuera de las franjas, el árbol está apagado. Las franjas encienden y apagan el árbol solas.", "Thèmes où le DJ pioche (aucun = tous les effets)": "Temas entre los que elige el DJ (ninguno = todos los efectos)", "Mode DJ : garde l'écran du téléphone allumé et l'appli ouverte, sinon la musique n'est plus écoutée et les guirlandes se figent. Lis l'aide (bouton ❓ Aide sur le sapin) ou le README pour les astuces.": "Modo DJ: mantén la pantalla del teléfono encendida y la app abierta; si no, ya no se oye la música y las guirnaldas se congelan. Lee la ayuda (botón ❓ Ayuda sobre el árbol) o el README para ver consejos.", "OK, lancer le mode DJ": "OK, iniciar el modo DJ", "Lire l'aide": "Leer la ayuda", "Télécommande": "Mando a distancia", "Autoriser la commande depuis un autre appareil du même Wi-Fi": "Permitir el control desde otro dispositivo de la misma Wi-Fi", "Code à 4 chiffres": "Código de 4 cifras", "Enregistrer le code": "Guardar el código", "Adresse à ouvrir :": "Dirección que abrir:", "Sur l'autre appareil (iPhone, tablette, ordinateur), ouvre l'adresse dans le navigateur et tape le code. Ce téléphone doit rester allumé avec l'appli ouverte. N'active la télécommande que sur un Wi-Fi de confiance.": "En el otro dispositivo (iPhone, tableta, ordenador), abre la dirección en el navegador y escribe el código. Este teléfono debe seguir encendido con la app abierta. Activa el mando a distancia solo en una Wi-Fi de confianza.", "Version": "Versión", "Rechercher une mise à jour": "Buscar actualizaciones", "Vérification en cours…": "Comprobando…", "Tu as la dernière version.": "Tienes la última versión.", "Impossible de vérifier (pas de connexion ?).": "No se pudo comprobar (¿sin conexión?).", "Nouvelle version disponible :": "Nueva versión disponible:", "Ouvrir la page de téléchargement": "Abrir la página de descarga", "secondes": "segundos", "Réduire": "Reducir", "Aperçu": "Vista previa", "Douceur des scintillements": "Suavidad de los destellos", "Au hasard": "Al azar", "Balayage": "Barrido", "Vague": "Ola", "Mélangées": "Mezcladas", "L'une après l'autre": "Una tras otra", "Liste de lecture": "Lista de reproducción", "Mode DJ": "Modo DJ", "Sans changement": "Sin cambios", "Cette plage empiète sur une autre plage.": "Esta franja se solapa con otra.", "Le début et la fin sont identiques.": "El inicio y el fin son iguales.", "Durée totale :": "Duración total:", "Code actuel :": "Código actual:", "Code enregistré": "Código guardado", "Effets et listes": "Efectos y listas", "Exporte tes effets et tes listes dans un fichier pour les sauvegarder ou les partager, et importe-les sur un autre téléphone.": "Exporta tus efectos y listas a un archivo para guardarlos o compartirlos, e impórtalos en otro teléfono.", "Exporter mes favoris": "Exportar mis favoritos", "Exporter la liste en cours": "Exportar la lista actual", "Exporter mes listes enregistrées": "Exportar mis listas guardadas", "Importer un fichier": "Importar un archivo", "Import terminé.": "Importación terminada.", "Fichier non reconnu.": "Archivo no reconocido.", "Conçue par Claude, une IA, à la demande d'un humain têtu qui voulait un sapin qui clignote mieux que celui des voisins.": "Diseñada por Claude, una IA, a petición de un humano testarudo que quería un árbol que parpadeara mejor que el de los vecinos.", "Luminosité de l'effet": "Brillo del efecto", "Écoulement": "Flujo", "Filet": "Hilo", "Gouttes": "Gotas", "Épaisseur du filet ou des gouttes": "Grosor del hilo o tamaño de las gotas", "Couleur fixe": "Color fijo", "Fondu entre les couleurs": "Mezcla entre colores", "Respiration (0 = parfaitement fixe)": "Respiración (0 = totalmente fijo)", "Allumer automatiquement au démarrage": "Encender automáticamente al iniciar", "Au lancement de l'appli, le sapin se rallume tout seul avec ce qui jouait avant (liste ou mode DJ). Si les horaires sont activés, ce sont eux qui décident.": "Al abrir la app, el árbol se enciende solo con lo que sonaba antes (lista o modo DJ). Si el horario está activado, él decide.", "Sauvegarde complète": "Copia de seguridad completa", "Un seul fichier avec tes effets, favoris, listes, horaires, réglages du DJ et guirlandes, pour changer de téléphone ou tout retrouver après une réinstallation. Le code de la télécommande n'y est pas.": "Un solo archivo con tus efectos, favoritos, listas, horarios, ajustes del DJ y guirnaldas, para cambiar de teléfono o recuperarlo todo tras reinstalar. El código del mando no está incluido.", "Sauvegarder tout": "Guardar todo", "Restaurer une sauvegarde": "Restaurar una copia", "Ça remplace tout : touche encore pour confirmer": "Esto lo reemplaza todo: toca otra vez para confirmar", "Sauvegarde restaurée.": "Copia restaurada.", "Fichier de sauvegarde non reconnu.": "Archivo de copia no reconocido.", "Générateur de GIF": "Generador de GIF", "Crée un GIF animé à envoyer dans l'appli Twinkly.": "Crea un GIF animado para enviarlo a la app Twinkly.", "Ouvrir le générateur de GIF": "Abrir el generador de GIF", "Lun": "Lun", "Mar": "Mar", "Mer": "Mié", "Jeu": "Jue", "Ven": "Vie", "Sam": "Sáb", "Dim": "Dom", "Dupliquer": "Duplicar", "Du centre vers les côtés": "Del centro hacia los lados", "Des côtés vers le centre": "De los lados hacia el centro", "De haut en bas": "De arriba abajo", "De bas en haut": "De abajo arriba", "De gauche à droite": "De izquierda a derecha", "De droite à gauche": "De derecha a izquierda", "Ambiance rapide": "Ambiente rápido", "Touche une ambiance : le sapin s'allume et la lumière tourne en boucle pendant des heures.": "Toca un ambiente: el árbol se enciende y la luz gira en bucle durante horas.", "Passer": "Omitir", "Nouvel An": "Año Nuevo", "Halloween": "Halloween", "Fête": "Fiesta", "Aléatoire": "Aleatorio", "Le mode DJ écoute la musique avec le micro du téléphone. Règle la sensibilité :": "El modo DJ escucha la música con el micrófono del teléfono. Ajusta la sensibilidad:", "Bienvenue dans Sapin Studio": "Bienvenido a Sapin Studio", "Je cherche tes guirlandes sur le réseau. Ce téléphone doit être connecté au même Wi-Fi que les guirlandes.": "Busco tus guirnaldas en la red. Este teléfono debe estar conectado a la misma Wi-Fi que las guirnaldas.", "Attention : les effets de lumière (éclairs, stroboscope, clignotements rapides) peuvent gêner les personnes sensibles aux lumières clignotantes ou sujettes à l'épilepsie photosensible.": "Atención: los efectos de luz (relámpagos, estroboscopio, parpadeos rápidos) pueden afectar a personas sensibles a las luces intermitentes o con epilepsia fotosensible.", "J'ai compris, on commence": "Entendido, empecemos", "Les effets de la famille Musique réagissent au son : ils utilisent le micro du téléphone. Autorise le micro quand il le demande, et laisse l'écran du téléphone allumé pendant que ça joue : si l'écran s'éteint, le micro s'arrête et ces effets ne bougent plus.": "Los efectos de la familia Música reaccionan al sonido: usan el micrófono del teléfono. Permite el micrófono cuando lo pida y deja la pantalla encendida mientras suena: si la pantalla se apaga, el micrófono se detiene y estos efectos dejan de moverse.", "Journal de l'appli": "Registro de la app", "Les arrêts inattendus de l'appli et les pertes de connexion avec les guirlandes, pour comprendre ce qui s'est passé.": "Las paradas inesperadas de la app y las pérdidas de conexión con las guirnaldas, para entender lo que pasó.", "Exporter": "Exportar", "Vider": "Vaciar", "Touche encore pour vider": "Toca otra vez para vaciar", "Aucun événement pour l'instant.": "Ningún evento por ahora.", "Rechercher automatiquement les mises à jour": "Buscar actualizaciones automáticamente", "Au lancement, au plus une fois par jour, l'appli lit sur GitHub le numéro de la dernière version. Rien n'est envoyé de toi. C'est la seule connexion à internet de l'appli.": "Al iniciar, como máximo una vez al día, la app lee en GitHub el número de la última versión. No se envía nada tuyo. Es la única conexión a internet de la app.", "Au lancement, au plus une fois par jour, l'appli lit sur GitHub le numéro de la dernière version. Rien n'est envoyé de toi. Tu peux le décocher ici ou plus tard dans l'onglet Guirlandes.": "Al iniciar, como máximo una vez al día, la app lee en GitHub el número de la última versión. No se envía nada tuyo. Puedes desmarcarlo aquí o más tarde en la pestaña Guirnaldas.", "Télécharger": "Descargar", "Eau qui remplit": "Agua que llena", "Les plages horaires restent prioritaires : l'ambiance joue pendant une plage et s'arrête à la fin.": "Los horarios tienen prioridad: la ambiente suena durante una franja y se detiene al terminar.", "Images par seconde envoyées": "Imágenes por segundo enviadas", "Connexion": "Conexión", "Automatismes": "Automatismos", "Sauvegardes": "Copias de seguridad", "Outils et version": "Herramientas y versión", "Scintillements dans": "Destellos en", "des effets": "de los efectos", "Luminosité globale": "Brillo global", "La luminosité de nuit ne sert qu'avec les plages horaires (mode Nuit).": "El brillo nocturno solo se usa con los horarios (modo Noche).", "Tester la fluidité (10 s)": "Probar la fluidez (10 s)", "Largeur des comètes": "Anchura de los cometas", "Largeur de l'ondulation": "Anchura de la onda", "Taille de l'explosion": "Tamaño de la explosión", "Spéciaux": "Especiales", "auto": "auto", "Mesure approximative.": "Medición aproximada.", "Allume d'abord le sapin, puis relance le test.": "Enciende primero el árbol y repite la prueba.", "Mesure en cours :": "Midiendo:", "Le téléphone et le réseau montrent tous les deux des à-coups.": "Tanto el teléfono como la red muestran tirones.", "Le problème vient plutôt du téléphone : il envoie les images de façon irrégulière.": "El problema parece venir del teléfono: envía las imágenes de forma irregular.", "Le problème vient plutôt du réseau : les guirlandes répondent mal ou lentement.": "El problema parece venir de la red: las guirnaldas responden mal o despacio.", "Tout va bien : l'envoi est régulier.": "Todo bien: el envío es regular.", "Plus longue pause :": "Pausa más larga:", "cadence :": "cadencia:", "images par seconde (objectif": "imágenes por segundo (objetivo", "réponse des guirlandes :": "respuesta de las guirnaldas:", "aucune": "ninguna", "erreurs réseau :": "errores de red:", "15 par défaut, ce que les guirlandes annoncent en général. Plus haut, tu n'y gagnes souvent rien et le téléphone travaille plus ; plus bas, les mouvements rapides deviennent moins fluides. Si le sapin saccade, essaie plusieurs valeurs.": "15 por defecto, lo que suelen anunciar las guirnaldas. Más alto rara vez aporta algo y el teléfono trabaja más; más bajo, los movimientos rápidos son menos fluidos. Si el árbol va a tirones, prueba varios valores.", "Compte à rebours automatique le 31 décembre": "Cuenta atrás automática el 31 de diciembre", "Le 31 décembre à 23 h 59 min 50 s, le sapin affiche 10, 9, 8… et finit sur le feu d'artifice à minuit pile, même s'il était éteint. Ensuite il reprend comme avant. L'appli doit rester ouverte.": "El 31 de diciembre a las 23:59:50, el árbol muestra 10, 9, 8… y termina con los fuegos artificiales a medianoche en punto, aunque estuviera apagado. Después vuelve a lo que hacía. La app debe seguir abierta.", "Effet précédent": "Efecto anterior", "Effet suivant": "Efecto siguiente", "Éteindre dans": "Apagar en", "Lancer": "Iniciar", "Annuler": "Cancelar", "Extinction dans": "Apagado en", "Télécommande avec cette application": "Usar esta app como mando", "À cocher sur le téléphone qui sert de télécommande, pas sur celui qui pilote le sapin. L'appli ne lance plus le moteur : elle ouvre la télécommande de l'autre téléphone (adresse et code visibles dans le bloc Télécommande de celui-ci), et les boutons de la notification pilotent ce même téléphone.": "Márcalo en el teléfono que hace de mando, no en el que controla el árbol. La app ya no arranca el motor: abre el mando del otro teléfono (la dirección y el código aparecen en su bloque Mando a distancia), y los botones de la notificación controlan ese mismo teléfono.", "Adresse, ex. http://192.168.1.20:8170": "Dirección, p. ej. http://192.168.1.20:8170", "Utiliser": "Usar", "Disponible seulement dans l'appli Android.": "Solo disponible en la app de Android.", "Écris l'adresse et le code à 4 chiffres.": "Escribe la dirección y el código de 4 cifras.", "Du centre vers le haut et le bas": "Del centro hacia arriba y abajo", "Du haut et du bas vers le centre": "Desde arriba y abajo hacia el centro"}, "de": {"Bandes de couleurs": "Farbbänder", "Spirale": "Spirale", "Phare tournant": "Drehleuchte", "Anneaux du centre": "Ringe aus der Mitte", "Vague qui remplit": "Füllende Welle", "Grosse vague": "Große Welle", "Dégradé qui défile": "Laufender Farbverlauf", "Respiration": "Atmung", "Rideau de scène": "Bühnenvorhang", "Guirlandes empilées": "Gestapelte Lichterketten", "Plasma": "Plasma", "Scintillements": "Funkeln", "Cascade scintillante": "Funkelnde Kaskade", "Neige": "Schnee", "Congère de neige": "Schneewehe", "Illumination du sapin": "Baumbeleuchtung", "Bougies": "Kerzen", "Feu": "Feuer", "Feux d'artifice": "Feuerwerk", "Compte à rebours": "Countdown", "Poussière de fée": "Feenstaub", "Lucioles": "Glühwürmchen", "Tornade enchantée": "Verzauberter Wirbelsturm", "Double hélice": "Doppelhelix", "Comètes magiques": "Magische Kometen", "Papillon": "Schmetterling", "Vitrail": "Buntglasfenster", "Lampe à lave": "Lavalampe", "Onde de choc": "Schockwelle", "Aurore boréale": "Polarlicht", "Galaxie": "Galaxie", "Kaléidoscope": "Kaleidoskop", "Éclairs": "Blitze", "Pluie de météores": "Meteoritenregen", "Bulle voyageuse": "Wandernde Blase", "Bulles qui éclatent": "Platzende Blasen", "Cœurs qui montent": "Aufsteigende Herzen", "Cœur battant": "Schlagendes Herz", "Citrouilles": "Kürbisse", "Chauves-souris": "Fledermäuse", "Fantômes": "Geister", "Feuilles d'automne": "Herbstblätter", "Confettis": "Konfetti", "Ballons": "Luftballons", "Gâteau d'anniversaire": "Geburtstagstorte", "Fusées de fête": "Partyraketen", "Boule disco": "Discokugel", "Égaliseur": "Equalizer", "Ola du stade": "Stadionwelle", "Océan": "Ozean", "Fleurs qui éclosent": "Aufblühende Blumen", "Sucre d'orge": "Zuckerstange", "Cadeaux": "Geschenke", "Lames tournantes": "Drehende Klingen", "Gyroscope fou": "Verrücktes Gyroskop", "Damier 3D": "3D-Schachbrett", "Culbuto": "Stehaufmännchen", "Balles rebondissantes": "Hüpfende Bälle", "Tremblement de terre": "Erdbeben", "Machine à laver": "Waschmaschine", "Big bang": "Urknall", "Trou noir": "Schwarzes Loch", "Glitch": "Glitch", "Ascenseurs fous": "Verrückte Aufzüge", "Gelée tremblotante": "Wackelpudding", "Laser éventail": "Laser-Fächer", "Laser balayage": "Laser-Sweep", "Lasers croisés": "Gekreuzte Laser", "Laser show": "Lasershow", "Pluie de lasers": "Laserregen", "Projecteurs": "Scheinwerfer", "Basses": "Bass", "Bandes en sens inverse": "Gegenläufige Bänder", "Spirales contraires": "Gegenläufige Spiralen", "Petits serpents": "Kleine Schlangen", "Pluie numérique": "Digitaler Regen", "Ping-pong de lumière": "Licht-Pingpong", "Boule à facettes": "Spiegelkugel", "Stroboscope": "Stroboskop", "Tunnel de lumière": "Lichttunnel", "Spectre musical": "Musikspektrum", "Pulsations": "Pulsieren", "Flash au rythme": "Blitz im Takt", "Niveau de volume": "Lautstärkepegel", "Formes": "Formen", "Noël": "Weihnachten", "Magie": "Magie", "Fêtes & saisons": "Feste & Jahreszeiten", "Déjantés 3D": "Verrücktes 3D", "Boîte de nuit": "Nachtclub", "Musique": "Musik", "Bas vers haut": "Von unten nach oben", "Haut vers bas": "Von oben nach unten", "Gauche vers droite": "Von links nach rechts", "Droite vers gauche": "Von rechts nach links", "Arrière vers avant": "Von hinten nach vorn", "Avant vers arrière": "Von vorn nach hinten", "Diagonale": "Diagonal", "Du centre vers l'extérieur": "Von der Mitte nach außen", "Autour du sapin": "Um den Baum", "Fondu": "Überblendung", "Balayage vers le haut": "Wischen nach oben", "Balayage vers le bas": "Wischen nach unten", "Balayage gauche-droite": "Wischen links-rechts", "Balayage arrière-avant": "Wischen hinten-vorn", "Spirale magique": "Magische Spirale", "Depuis le centre": "Von der Mitte aus", "Étincelles magiques": "Magische Funken", "Passage par le noir": "Über Schwarz", "Éclair blanc": "Weißer Blitz", "Pixels aléatoires": "Zufällige Pixel", "Aucune": "Keine", "En bas": "Unten", "Au centre": "In der Mitte", "En haut": "Oben", "À gauche": "Links", "À droite": "Rechts", "En bas et en haut": "Unten und oben", "Les deux coins du bas": "Die beiden unteren Ecken", "Ajouter la lumière": "Licht addieren", "Poser par-dessus": "Darüberlegen", "Luminosité au rythme": "Helligkeit im Takt", "Vitesse selon le volume": "Tempo nach Lautstärke", "Luminosité et vitesse": "Helligkeit und Tempo", "Anneaux à chaque temps fort": "Ringe bei jedem Beat", "Calme la torsion": "Beruhigt die Verdrehung", "Densité des boules": "Dichte der Kugeln", "Douceur du bord": "Weichheit des Rands", "Durée de chaque éclair": "Dauer jedes Blitzes", "Envergure": "Spannweite", "Faisceaux par source": "Strahlen pro Quelle", "Fondu entre les bandes": "Überblendung zwischen den Bändern", "Force des secousses": "Stärke der Erschütterungen", "Hauteur de la lumière": "Höhe des Lichts", "Hauteur des colonnes": "Höhe der Spalten", "Hauteur des flammes": "Höhe der Flammen", "Hauteur du rideau": "Höhe des Vorhangs", "Hauteur maximale": "Maximale Höhe", "Largeur de la ola": "Breite der Welle", "Largeur de la vague": "Breite der Welle", "Largeur des anneaux (100 = collés)": "Breite der Ringe (100 = Kante an Kante)", "Largeur des bandes (100 = collées)": "Breite der Bänder (100 = Kante an Kante)", "Largeur des bras": "Breite der Arme", "Largeur des couleurs": "Breite der Farben", "Largeur des faisceaux": "Breite der Strahlen", "Largeur des faisceaux (100 = collés)": "Breite der Strahlen (100 = Kante an Kante)", "Largeur des flammes": "Breite der Flammen", "Largeur des pixels": "Breite der Pixel", "Largeurs qui changent au hasard": "Zufällig wechselnde Breiten", "Longueur de la cascade": "Länge der Kaskade", "Longueur de la traîne": "Länge des Schweifs", "Longueur de la traînée": "Länge des Schweifs", "Longueur des serpents": "Länge der Schlangen", "Longueur des traits": "Länge der Striche", "Longueur des traînées": "Länge der Schweife", "Nombre d'anneaux": "Anzahl der Ringe", "Nombre d'explosions": "Anzahl der Explosionen", "Nombre d'étages": "Anzahl der Etagen", "Nombre de balles": "Anzahl der Bälle", "Nombre de ballons": "Anzahl der Ballons", "Nombre de bandes": "Anzahl der Bänder", "Nombre de bougies": "Anzahl der Kerzen", "Nombre de branches": "Anzahl der Äste", "Nombre de bras": "Anzahl der Arme", "Nombre de bulles": "Anzahl der Blasen", "Nombre de cadeaux": "Anzahl der Geschenke", "Nombre de cercles": "Anzahl der Kreise", "Nombre de chauves-souris": "Anzahl der Fledermäuse", "Nombre de citrouilles": "Anzahl der Kürbisse", "Nombre de colonnes": "Anzahl der Spalten", "Nombre de comètes": "Anzahl der Kometen", "Nombre de couleurs en rond": "Anzahl der Farben im Kreis", "Nombre de couloirs": "Anzahl der Bahnen", "Nombre de cœurs": "Anzahl der Herzen", "Nombre de disques": "Anzahl der Scheiben", "Nombre de faisceaux": "Anzahl der Strahlen", "Nombre de fantômes": "Anzahl der Geister", "Nombre de feuilles": "Anzahl der Blätter", "Nombre de fleurs": "Anzahl der Blumen", "Nombre de flocons": "Anzahl der Flocken", "Nombre de fusées": "Anzahl der Raketen", "Nombre de fées": "Anzahl der Feen", "Nombre de lames": "Anzahl der Klingen", "Nombre de lucioles": "Anzahl der Glühwürmchen", "Nombre de morceaux": "Anzahl der Stücke", "Nombre de météores": "Anzahl der Meteore", "Nombre de projecteurs": "Anzahl der Scheinwerfer", "Nombre de quartiers": "Anzahl der Segmente", "Nombre de serpents": "Anzahl der Schlangen", "Nombre de torsades": "Anzahl der Windungen", "Nombre de tours": "Anzahl der Umdrehungen", "Nombre de tranches": "Anzahl der Scheiben", "Part de facettes allumées": "Anteil beleuchteter Facetten", "Profondeur (100 = jusqu'au noir)": "Tiefe (100 = bis Schwarz)", "Quantité d'éclats": "Menge der Funken", "Quantité d'étoiles": "Menge der Sterne", "Quantité de confettis": "Menge des Konfettis", "Quantité de traits": "Menge der Striche", "Rythme des éclairs": "Rhythmus der Blitze", "Scintillement des boules": "Funkeln der Kugeln", "Taille de la bulle": "Größe der Blase", "Taille de la galaxie": "Größe der Galaxie", "Taille des ailes": "Größe der Flügel", "Taille des balles": "Größe der Bälle", "Taille des ballons": "Größe der Ballons", "Taille des boules": "Größe der Kugeln", "Taille des bulles": "Größe der Blasen", "Taille des cadeaux": "Größe der Geschenke", "Taille des cases": "Größe der Felder", "Taille des chiffres": "Größe der Ziffern", "Taille des citrouilles": "Größe der Kürbisse", "Taille des confettis": "Größe des Konfettis", "Taille des couches": "Größe der Schichten", "Taille des cœurs": "Größe der Herzen", "Taille des explosions": "Größe der Explosionen", "Taille des facettes": "Größe der Facetten", "Taille des fantômes": "Größe der Geister", "Taille des feuilles": "Größe der Blätter", "Taille des flammes": "Größe der Flammen", "Taille des fleurs": "Größe der Blumen", "Taille des flocons": "Größe der Flocken", "Taille des gerbes": "Größe der Garben", "Taille des lucioles": "Größe der Glühwürmchen", "Taille des motifs": "Größe der Muster", "Taille des météores": "Größe der Meteore", "Taille des points": "Größe der Punkte", "Taille des ronds": "Größe der Kreise", "Taille des taches": "Größe der Flecken", "Taille des vagues": "Größe der Wellen", "Taille des zones qui flashent": "Größe der blitzenden Bereiche", "Taille des étoiles": "Größe der Sterne", "Taille du cœur": "Größe des Herzens", "Taille du gâteau": "Größe der Torte", "Torsion": "Verdrehung", "Écart des spirales": "Abstand der Spiralen", "Écart entre les bandes": "Abstand zwischen den Bändern", "Écart entre les tours": "Abstand zwischen den Windungen", "Épaisseur de l'onde": "Dicke der Welle", "Épaisseur de l'éclair": "Dicke des Blitzes", "Épaisseur des anneaux": "Dicke der Ringe", "Épaisseur des brins": "Dicke der Fäden", "Épaisseur des cercles": "Dicke der Kreise", "Épaisseur des disques": "Dicke der Scheiben", "Épaisseur des joints noirs": "Dicke der schwarzen Fugen", "Épaisseur des lames": "Dicke der Klingen", "Épaisseur des ondes": "Dicke der Wellen", "Allumer sur le sapin": "Auf dem Baum einschalten", "● Allumé sur le sapin (toucher pour arrêter)": "● Auf dem Baum an (zum Stoppen tippen)", "Calques (effets superposés)": "Ebenen (übereinanderliegende Effekte)", "Mélange": "Mischung", "Retirer": "Entfernen", "Effet": "Effekt", "Couleurs": "Farben", "Autre": "Andere", "Supprimer": "Löschen", "Supprimer cette couleur": "Diese Farbe löschen", "Couleur sur mesure": "Eigene Farbe", "Plus ou moins de blanc": "Mehr oder weniger Weiß", "Tout en arc-en-ciel": "Alles in Regenbogenfarben", "Réglages": "Einstellungen", "🎲 Aléatoire pour cet effet": "🎲 Zufall für diesen Effekt", "Point de départ": "Startpunkt", "Orientation": "Richtung", "Fond (derrière l'effet)": "Hintergrund (hinter dem Effekt)", "Couleur des scintillements": "Farbe des Funkelns", "Garder cet effet": "Diesen Effekt behalten", "⭐ Enregistrer": "⭐ Speichern", "Effets où le hasard pioche": "Effekte, aus denen der Zufall wählt", "Tous": "Alle", "Aucun": "Keine", "Choisir effet par effet": "Effekt für Effekt wählen", "Style": "Stil", "Calques par effet": "Ebenen pro Effekt", "🎲 Un effet au hasard": "🎲 Ein zufälliger Effekt", "⭐ Enregistrer l'effet affiché": "⭐ Angezeigten Effekt speichern", "Créer un spectacle au hasard": "Zufällige Show erstellen", "Nombre d'effets": "Anzahl der Effekte", "Durées automatiques": "Automatische Dauer", "Secondes par effet": "Sekunden pro Effekt", "Créer et lancer": "Erstellen und starten", "Remplace la liste de lecture actuelle. Avec des thèmes, la durée de chaque effet varie autour de la valeur choisie.": "Ersetzt die aktuelle Wiedergabeliste. Die Dauer jedes Effekts schwankt um den gewählten Wert.", "💾 Enregistrer ce spectacle": "💾 Diese Show speichern", "Mode DJ automatique": "Automatischer DJ-Modus", "Thèmes où le DJ pioche (aucun = tous les effets) :": "Gruppen, aus denen der DJ wählt (keine = alle Effekte):", "Le sapin écoute la musique": "Der Baum hört die Musik", "🎤 Écouter la musique": "🎤 Musik hören", "■ Arrêter l’écoute": "■ Hören beenden", "Le téléphone écoute avec son micro : pose-le près de l'enceinte. Garde cette page ouverte et l'écran allumé. Les effets de la famille « Musique » suivent le rythme ; sans micro ils jouent un rythme d'exemple.": "Das Telefon hört per Mikrofon zu: leg es neben den Lautsprecher. Lass diese Seite offen und den Bildschirm an. Die Effekte der Familie „Musik“ folgen dem Rhythmus; ohne Mikrofon spielen sie einen Beispielrhythmus.", "Sensibilité": "Empfindlichkeit", "Tous les effets": "Alle Effekte", "« Tous les effets » : la lumière et/ou la vitesse de n'importe quel effet suit la musique.": "„Alle Effekte“: Licht und/oder Tempo jedes beliebigen Effekts folgt der Musik.", "Mes effets enregistrés": "Meine gespeicherten Effekte", "⭐ Favoris : effets généraux · 🎵 Favoris musique : effets réservés aux ambiances musicales. Les deux sélections sont disponibles dans Hasard et dans le mode DJ.": "⭐ Favoriten: allgemeine Effekte · 🎵 Musik-Favoriten: Effekte für Musikstimmungen. Beide Auswahlen stehen im Zufall und im DJ-Modus zur Verfügung.", "⏮ Précédent": "⏮ Zurück", "▶ Lancer": "▶ Start", "Suivant ⏭": "Weiter ⏭", "En boucle": "Wiederholen", "Stop": "Stopp", "💾 Enregistrer l'effet en cours": "💾 Aktuellen Effekt speichern", "Durée (secondes)": "Dauer (Sekunden)", "Ajouter l'effet en cours": "Aktuellen Effekt hinzufügen", "Même durée pour tous": "Gleiche Dauer für alle", "Appliquer": "Anwenden", "🔀 Mélanger la liste": "🔀 Liste mischen", "🎲 Transitions au hasard": "🎲 Zufällige Übergänge", "💾 Enregistrer la liste": "💾 Liste speichern", "Mes listes enregistrées": "Meine gespeicherten Listen", "Les effets de la liste": "Die Effekte der Liste", "Chercher mes guirlandes": "Meine Lichterketten suchen", "Ajouter": "Hinzufügen", "Luminosité": "Helligkeit", "Inverser haut et bas": "Oben und unten vertauschen", "Inverser avant et arrière": "Vorne und hinten vertauschen", "Diagnostic": "Diagnose", "Effets": "Effekte", "Hasard": "Zufall", "Mes effets": "Meine Effekte", "Liste": "Liste", "Guirlandes": "Lichterketten", "Nom de la liste": "Name der Liste", "ou adresse IP": "oder IP-Adresse", "+ Calque": "+ Ebene", "+ Liste": "+ Liste", "Accélérations sur les basses": "Beschleunigungen bei Bässen", "Ambiance : calme ← → dynamique": "Stimmung: ruhig ← → lebhaft", "Aucun effet dans cette sélection.": "Kein Effekt in dieser Auswahl.", "Aucune liste enregistrée.": "Keine gespeicherte Liste.", "Changements de couleurs sur les drops": "Farbwechsel bei Drops", "Choisis au moins un effet.": "Wähle mindestens einen Effekt.", "Favoris musique": "Musik-Favoriten", "Mes favoris": "Meine Favoriten", "Flashs généraux sur les basses": "Allgemeine Blitze bei Bässen", "Luminosité du fond (0 = éteint)": "Hintergrundhelligkeit (0 = aus)", "Luminosité sur les temps forts": "Helligkeit bei starken Beats", "Marche arrière sur les gros drops": "Rückwärtslauf bei großen Drops", "Mouvement au tempo (à-coups sur chaque temps)": "Bewegung im Tempo (Ruck bei jedem Beat)", "Probabilité de scintillement": "Funkelwahrscheinlichkeit", "Ralentis sur les gros drops": "Zeitlupe bei großen Drops", "Rien pour le moment. Dans Effets, touche « Enregistrer ».": "Noch nichts. Tippe unter Effekte auf „Speichern“.", "Scintillements ajoutés": "Hinzugefügtes Funkeln", "Scintillements dans … des effets": "Funkeln in … der Effekte", "Transition quand la liste reboucle": "Übergang beim Neustart der Liste", "Transitions : douces ← → vives": "Übergänge: sanft ← → lebhaft", "Vitesse des effets": "Tempo der Effekte", "DJ arrêté.": "DJ gestoppt.", "en attente de musique (ambiance douce)": "wartet auf Musik (sanfte Stimmung)", "■ Arrêter le mode DJ": "■ DJ-Modus beenden", "🤖 Lancer le mode DJ": "🤖 DJ-Modus starten", "★ Favori": "★ Favorit", "☆ Favori": "☆ Favorit", "★ Favoris": "★ Favoriten", "🎵 Ajouter aux favoris musique": "🎵 Zu Musik-Favoriten hinzufügen", "🎵 Retirer des favoris musique": "🎵 Aus Musik-Favoriten entfernen", "⭐ Mes favoris": "⭐ Meine Favoriten", "🎵 Favoris musique": "🎵 Musik-Favoriten", "✓ Enregistré dans Mes effets": "✓ In Meine Effekte gespeichert", "Programme arrêté sur le téléphone.": "Das Programm wurde auf dem Telefon beendet.", "Le moteur est arrêté. Ferme et rouvre l'appli.": "Die Engine ist gestoppt. Schließe die App und öffne sie neu.", "intense": "intensiv", "calme": "ruhig", "Calme": "Ruhig", "Dynamique": "Lebhaft", "Spectacle au hasard": "Zufällige Show", "Ma liste": "Meine Liste", "Ma spirale": "Meine Spirale", "Aide": "Hilfe", "Langue": "Sprache", "Fermer": "Schließen", "Que fait cet effet ?": "Was macht dieser Effekt?", "Appuie sur Chercher mes guirlandes.": "Tippe auf „Meine Lichterketten suchen“.", "Aucune guirlande connectée.": "Keine Lichterkette verbunden.", "Recherche en cours (jusqu'à 20 secondes)...": "Suche läuft (bis zu 20 Sekunden)...", "Aucune guirlande trouvée. Vérifie le Wi-Fi.": "Keine Lichterkette gefunden. Prüfe das WLAN.", "Connecte d'abord une guirlande.": "Verbinde zuerst eine Lichterkette.", "Arc-en-ciel": "Regenbogen", "Vitesse": "Tempo", "maximum": "Maximum", "Fréquence des changements d'effet": "Häufigkeit der Effektwechsel", "En cours": "Läuft gerade", "Astuce : pour que l'écran reste allumé pendant la musique, active « Rester allumé » dans les options pour les développeurs d'Android (l'écran reste allumé tant que le téléphone charge), ou utilise une appli du Play Store qui garde l'écran allumé. Détails dans l'aide ❓.": "Tipp: Damit der Bildschirm bei Musik an bleibt, aktiviere in den Android-Entwickleroptionen „Aktiv lassen“ (der Bildschirm bleibt an, solange das Telefon lädt) oder nutze eine App aus dem Play Store, die den Bildschirm anlässt. Mehr in der Hilfe ❓.", "Plages horaires": "Zeitpläne", "Activer les plages horaires": "Zeitpläne aktivieren", "Luminosité de nuit": "Nachthelligkeit", "Jour": "Tag", "Nuit": "Nacht", "Éteint": "Aus", "+ Ajouter une plage": "+ Zeitraum hinzufügen", "à": "bis", "Jour : luminosité normale. Nuit : luminosité réduite. Éteint : le sapin reste noir. En dehors des plages, c'est le mode jour. Les plages allument et éteignent le sapin toutes seules.": "Tag: normale Helligkeit. Nacht: reduzierte Helligkeit. Aus: Der Baum bleibt dunkel. Außerhalb aller Zeiträume gilt der Tagmodus. Die Zeitpläne schalten den Baum von selbst ein und aus.", "Le micro s'active tout seul avec le mode DJ et s'arrête avec lui.": "Das Mikrofon startet automatisch mit dem DJ-Modus und stoppt mit ihm.", "Sur les basses : flashs généraux et accélérations. Sur les gros drops : ralentis, marche arrière, changements de couleurs et d'effet. Le scintillement ne dépend pas des basses : à 0 % il n'y en a jamais, sinon des salves de points flashy apparaissent au hasard. Sans micro, le DJ reste en ambiance douce.": "Bei den Bässen: allgemeine Blitze und Beschleunigungen. Bei großen Drops: Zeitlupe, Rückwärtslauf, Farb- und Effektwechsel. Das Funkeln hängt nicht vom Bass ab: bei 0 % gibt es keins, sonst erscheinen zufällig Salven greller Punkte. Ohne Mikrofon bleibt der DJ in sanfter Stimmung.", "Neige qui s'accumule": "Schnee, der sich auftürmt", "Sablier liquide": "Flüssige Sanduhr", "Sablier de sable": "Sanduhr mit Sand", "Tetris": "Tetris", "Nombre de filets": "Anzahl der Fäden", "Épaisseur du filet": "Dicke des Fadens", "Taille du sablier": "Größe der Sanduhr", "Épaisseur de la neige": "Schneehöhe", "Nombre de gouttes": "Anzahl der Tropfen", "Largeur des ondulations": "Breite der Wellen", "Taille des ondulations": "Größe der Wellen", "Vague douce": "Sanfte Welle", "Vers le centre": "Zur Mitte", "Persiennes": "Jalousien", "Rideau qui s'ouvre": "Sich öffnender Vorhang", "Cascade de colonnes": "Säulenkaskade", "Flash coloré": "Farbblitz", "Bandes alternées": "Wechselnde Streifen", "Anneau lumineux": "Leuchtring", "Durée moyenne d'un effet": "Durchschnittliche Effektdauer", "Jour : luminosité normale. Nuit : luminosité réduite. En dehors des plages, le sapin est éteint. Les plages allument et éteignent le sapin toutes seules.": "Tag: normale Helligkeit. Nacht: reduzierte Helligkeit. Außerhalb der Zeiträume ist der Baum aus. Die Zeiträume schalten den Baum von selbst ein und aus.", "Thèmes où le DJ pioche (aucun = tous les effets)": "Gruppen, aus denen der DJ wählt (keine = alle Effekte)", "Mode DJ : garde l'écran du téléphone allumé et l'appli ouverte, sinon la musique n'est plus écoutée et les guirlandes se figent. Lis l'aide (bouton ❓ Aide sur le sapin) ou le README pour les astuces.": "DJ-Modus: Lass den Bildschirm des Telefons an und die App geöffnet, sonst wird die Musik nicht mehr gehört und die Lichterketten frieren ein. Lies die Hilfe (Knopf ❓ Hilfe am Baum) oder die README für Tipps.", "OK, lancer le mode DJ": "OK, DJ-Modus starten", "Lire l'aide": "Hilfe lesen", "Télécommande": "Fernbedienung", "Autoriser la commande depuis un autre appareil du même Wi-Fi": "Steuerung von einem anderen Gerät im selben WLAN erlauben", "Code à 4 chiffres": "4-stelliger Code", "Enregistrer le code": "Code speichern", "Adresse à ouvrir :": "Zu öffnende Adresse:", "Sur l'autre appareil (iPhone, tablette, ordinateur), ouvre l'adresse dans le navigateur et tape le code. Ce téléphone doit rester allumé avec l'appli ouverte. N'active la télécommande que sur un Wi-Fi de confiance.": "Öffne auf dem anderen Gerät (iPhone, Tablet, Computer) die Adresse im Browser und gib den Code ein. Dieses Telefon muss eingeschaltet bleiben, mit geöffneter App. Aktiviere die Fernbedienung nur in einem vertrauenswürdigen WLAN.", "Version": "Version", "Rechercher une mise à jour": "Nach Updates suchen", "Vérification en cours…": "Prüfung läuft…", "Tu as la dernière version.": "Du hast die neueste Version.", "Impossible de vérifier (pas de connexion ?).": "Prüfung nicht möglich (keine Verbindung?).", "Nouvelle version disponible :": "Neue Version verfügbar:", "Ouvrir la page de téléchargement": "Download-Seite öffnen", "secondes": "Sekunden", "Réduire": "Einklappen", "Aperçu": "Vorschau", "Douceur des scintillements": "Weichheit der Funkeleffekte", "Au hasard": "Zufällig", "Balayage": "Wischen", "Vague": "Welle", "Mélangées": "Gemischt", "L'une après l'autre": "Nacheinander", "Liste de lecture": "Wiedergabeliste", "Mode DJ": "DJ-Modus", "Sans changement": "Unverändert", "Cette plage empiète sur une autre plage.": "Dieser Zeitraum überschneidet sich mit einem anderen.", "Le début et la fin sont identiques.": "Anfang und Ende sind gleich.", "Durée totale :": "Gesamtdauer:", "Code actuel :": "Aktueller Code:", "Code enregistré": "Code gespeichert", "Effets et listes": "Effekte und Listen", "Exporte tes effets et tes listes dans un fichier pour les sauvegarder ou les partager, et importe-les sur un autre téléphone.": "Exportiere deine Effekte und Listen in eine Datei, um sie zu sichern oder zu teilen, und importiere sie auf einem anderen Telefon.", "Exporter mes favoris": "Meine Favoriten exportieren", "Exporter la liste en cours": "Aktuelle Liste exportieren", "Exporter mes listes enregistrées": "Meine gespeicherten Listen exportieren", "Importer un fichier": "Datei importieren", "Import terminé.": "Import abgeschlossen.", "Fichier non reconnu.": "Datei nicht erkannt.", "Conçue par Claude, une IA, à la demande d'un humain têtu qui voulait un sapin qui clignote mieux que celui des voisins.": "Entwickelt von Claude, einer KI, auf Wunsch eines sturen Menschen, der einen Baum wollte, der schöner blinkt als der der Nachbarn.", "Luminosité de l'effet": "Helligkeit des Effekts", "Écoulement": "Fluss", "Filet": "Strahl", "Gouttes": "Tropfen", "Épaisseur du filet ou des gouttes": "Dicke des Strahls oder Tropfengröße", "Couleur fixe": "Feste Farbe", "Fondu entre les couleurs": "Übergang zwischen den Farben", "Respiration (0 = parfaitement fixe)": "Atmen (0 = völlig starr)", "Allumer automatiquement au démarrage": "Beim Start automatisch einschalten", "Au lancement de l'appli, le sapin se rallume tout seul avec ce qui jouait avant (liste ou mode DJ). Si les horaires sont activés, ce sont eux qui décident.": "Beim Start der App schaltet sich der Baum von selbst wieder ein, mit dem, was vorher lief (Liste oder DJ-Modus). Ist der Zeitplan aktiv, entscheidet er.", "Sauvegarde complète": "Vollständige Sicherung", "Un seul fichier avec tes effets, favoris, listes, horaires, réglages du DJ et guirlandes, pour changer de téléphone ou tout retrouver après une réinstallation. Le code de la télécommande n'y est pas.": "Eine einzige Datei mit deinen Effekten, Favoriten, Listen, Zeitplänen, DJ-Einstellungen und Lichterketten, um das Handy zu wechseln oder nach einer Neuinstallation alles wiederzufinden. Der Fernbedienungscode ist nicht enthalten.", "Sauvegarder tout": "Alles sichern", "Restaurer une sauvegarde": "Sicherung wiederherstellen", "Ça remplace tout : touche encore pour confirmer": "Das ersetzt alles: zum Bestätigen nochmal tippen", "Sauvegarde restaurée.": "Sicherung wiederhergestellt.", "Fichier de sauvegarde non reconnu.": "Sicherungsdatei nicht erkannt.", "Générateur de GIF": "GIF-Generator", "Crée un GIF animé à envoyer dans l'appli Twinkly.": "Erstelle ein animiertes GIF zum Senden an die Twinkly-App.", "Ouvrir le générateur de GIF": "GIF-Generator öffnen", "Lun": "Mo", "Mar": "Di", "Mer": "Mi", "Jeu": "Do", "Ven": "Fr", "Sam": "Sa", "Dim": "So", "Dupliquer": "Duplizieren", "Du centre vers les côtés": "Von der Mitte nach außen", "Des côtés vers le centre": "Von den Seiten zur Mitte", "De haut en bas": "Von oben nach unten", "De bas en haut": "Von unten nach oben", "De gauche à droite": "Von links nach rechts", "De droite à gauche": "Von rechts nach links", "Ambiance rapide": "Schnelle Stimmung", "Touche une ambiance : le sapin s'allume et la lumière tourne en boucle pendant des heures.": "Tippe auf eine Stimmung: Der Baum geht an und das Licht läuft stundenlang in Schleife.", "Passer": "Überspringen", "Nouvel An": "Silvester", "Halloween": "Halloween", "Fête": "Party", "Aléatoire": "Zufall", "Le mode DJ écoute la musique avec le micro du téléphone. Règle la sensibilité :": "Der DJ-Modus hört die Musik über das Mikrofon des Handys. Stelle die Empfindlichkeit ein:", "Bienvenue dans Sapin Studio": "Willkommen bei Sapin Studio", "Je cherche tes guirlandes sur le réseau. Ce téléphone doit être connecté au même Wi-Fi que les guirlandes.": "Ich suche deine Lichterketten im Netzwerk. Dieses Handy muss im selben WLAN sein wie die Lichterketten.", "Attention : les effets de lumière (éclairs, stroboscope, clignotements rapides) peuvent gêner les personnes sensibles aux lumières clignotantes ou sujettes à l'épilepsie photosensible.": "Achtung: Lichteffekte (Blitze, Stroboskop, schnelles Blinken) können Menschen beeinträchtigen, die empfindlich auf Blitzlicht reagieren oder an photosensibler Epilepsie leiden.", "J'ai compris, on commence": "Verstanden, los geht's", "Les effets de la famille Musique réagissent au son : ils utilisent le micro du téléphone. Autorise le micro quand il le demande, et laisse l'écran du téléphone allumé pendant que ça joue : si l'écran s'éteint, le micro s'arrête et ces effets ne bougent plus.": "Die Effekte der Familie Musik reagieren auf Geräusche: Sie nutzen das Mikrofon des Handys. Erlaube das Mikrofon, wenn danach gefragt wird, und lass den Bildschirm an, solange es läuft: Geht der Bildschirm aus, stoppt das Mikrofon und diese Effekte bewegen sich nicht mehr.", "Journal de l'appli": "App-Protokoll", "Les arrêts inattendus de l'appli et les pertes de connexion avec les guirlandes, pour comprendre ce qui s'est passé.": "Unerwartete Stopps der App und Verbindungsverluste zu den Lichterketten, um zu verstehen, was passiert ist.", "Exporter": "Exportieren", "Vider": "Leeren", "Touche encore pour vider": "Zum Leeren nochmal tippen", "Aucun événement pour l'instant.": "Noch keine Ereignisse.", "Rechercher automatiquement les mises à jour": "Automatisch nach Updates suchen", "Au lancement, au plus une fois par jour, l'appli lit sur GitHub le numéro de la dernière version. Rien n'est envoyé de toi. C'est la seule connexion à internet de l'appli.": "Beim Start, höchstens einmal am Tag, liest die App auf GitHub die Nummer der neuesten Version. Es wird nichts von dir gesendet. Das ist die einzige Internetverbindung der App.", "Au lancement, au plus une fois par jour, l'appli lit sur GitHub le numéro de la dernière version. Rien n'est envoyé de toi. Tu peux le décocher ici ou plus tard dans l'onglet Guirlandes.": "Beim Start, höchstens einmal am Tag, liest die App auf GitHub die Nummer der neuesten Version. Es wird nichts von dir gesendet. Du kannst es hier oder später im Tab Lichterketten abwählen.", "Télécharger": "Herunterladen", "Eau qui remplit": "Füllendes Wasser", "Les plages horaires restent prioritaires : l'ambiance joue pendant une plage et s'arrête à la fin.": "Die Zeitpläne haben Vorrang: die Stimmung läuft während eines Zeitfensters und endet mit ihm.", "Images par seconde envoyées": "Gesendete Bilder pro Sekunde", "Connexion": "Verbindung", "Automatismes": "Automatik", "Sauvegardes": "Sicherungen", "Outils et version": "Werkzeuge und Version", "Scintillements dans": "Funkeln in", "des effets": "der Effekte", "Luminosité globale": "Gesamthelligkeit", "La luminosité de nuit ne sert qu'avec les plages horaires (mode Nuit).": "Die Nachthelligkeit wirkt nur mit Zeitplänen (Nachtmodus).", "Tester la fluidité (10 s)": "Flüssigkeit testen (10 s)", "Largeur des comètes": "Breite der Kometen", "Largeur de l'ondulation": "Breite der Welle", "Taille de l'explosion": "Größe der Explosion", "Spéciaux": "Spezial", "auto": "auto", "Mesure approximative.": "Ungefähre Messung.", "Allume d'abord le sapin, puis relance le test.": "Schalte zuerst den Baum ein und starte den Test erneut.", "Mesure en cours :": "Messung läuft:", "Le téléphone et le réseau montrent tous les deux des à-coups.": "Sowohl das Telefon als auch das Netzwerk zeigen Ruckler.", "Le problème vient plutôt du téléphone : il envoie les images de façon irrégulière.": "Das Problem liegt eher beim Telefon: Es sendet die Bilder unregelmäßig.", "Le problème vient plutôt du réseau : les guirlandes répondent mal ou lentement.": "Das Problem liegt eher im Netzwerk: Die Lichterketten antworten schlecht oder langsam.", "Tout va bien : l'envoi est régulier.": "Alles gut: Das Senden ist gleichmäßig.", "Plus longue pause :": "Längste Pause:", "cadence :": "Rate:", "images par seconde (objectif": "Bilder pro Sekunde (Ziel", "réponse des guirlandes :": "Antwort der Lichterketten:", "aucune": "keine", "erreurs réseau :": "Netzwerkfehler:", "15 par défaut, ce que les guirlandes annoncent en général. Plus haut, tu n'y gagnes souvent rien et le téléphone travaille plus ; plus bas, les mouvements rapides deviennent moins fluides. Si le sapin saccade, essaie plusieurs valeurs.": "Standard 15, was die Lichterketten meist melden. Höher bringt oft nichts und das Telefon arbeitet mehr; niedriger wirken schnelle Bewegungen weniger flüssig. Wenn der Baum ruckelt, probiere mehrere Werte.", "Compte à rebours automatique le 31 décembre": "Automatischer Countdown am 31. Dezember", "Le 31 décembre à 23 h 59 min 50 s, le sapin affiche 10, 9, 8… et finit sur le feu d'artifice à minuit pile, même s'il était éteint. Ensuite il reprend comme avant. L'appli doit rester ouverte.": "Am 31. Dezember um 23:59:50 Uhr zeigt der Baum 10, 9, 8… und endet um Mitternacht mit dem Feuerwerk, auch wenn er aus war. Danach läuft alles wie vorher weiter. Die App muss geöffnet bleiben.", "Effet précédent": "Vorheriger Effekt", "Effet suivant": "Nächster Effekt", "Éteindre dans": "Ausschalten in", "Lancer": "Starten", "Annuler": "Abbrechen", "Extinction dans": "Ausschalten in", "Télécommande avec cette application": "Diese App als Fernbedienung nutzen", "À cocher sur le téléphone qui sert de télécommande, pas sur celui qui pilote le sapin. L'appli ne lance plus le moteur : elle ouvre la télécommande de l'autre téléphone (adresse et code visibles dans le bloc Télécommande de celui-ci), et les boutons de la notification pilotent ce même téléphone.": "Aktiviere dies auf dem Telefon, das als Fernbedienung dient, nicht auf dem, das den Baum steuert. Die App startet die Steuerung nicht mehr: Sie öffnet die Fernbedienung des anderen Telefons (Adresse und Code stehen dort im Block Fernbedienung), und die Benachrichtigungstasten steuern dasselbe Telefon.", "Adresse, ex. http://192.168.1.20:8170": "Adresse, z. B. http://192.168.1.20:8170", "Utiliser": "Verwenden", "Disponible seulement dans l'appli Android.": "Nur in der Android-App verfügbar.", "Écris l'adresse et le code à 4 chiffres.": "Gib die Adresse und den 4-stelligen Code ein.", "Du centre vers le haut et le bas": "Von der Mitte nach oben und unten", "Du haut et du bas vers le centre": "Von oben und unten zur Mitte"}, "pt": {"Bandes de couleurs": "Faixas de cores", "Spirale": "Espiral", "Phare tournant": "Farol giratório", "Anneaux du centre": "Anéis do centro", "Vague qui remplit": "Onda que preenche", "Grosse vague": "Grande onda", "Dégradé qui défile": "Degradê em movimento", "Respiration": "Respiração", "Rideau de scène": "Cortina de palco", "Guirlandes empilées": "Pisca-piscas empilhados", "Plasma": "Plasma", "Scintillements": "Cintilações", "Cascade scintillante": "Cascata cintilante", "Neige": "Neve", "Congère de neige": "Monte de neve", "Illumination du sapin": "Iluminação da árvore", "Bougies": "Velas", "Feu": "Fogo", "Feux d'artifice": "Fogos de artifício", "Compte à rebours": "Contagem regressiva", "Poussière de fée": "Pó de fada", "Lucioles": "Vaga-lumes", "Tornade enchantée": "Tornado encantado", "Double hélice": "Dupla hélice", "Comètes magiques": "Cometas mágicos", "Papillon": "Borboleta", "Vitrail": "Vitral", "Lampe à lave": "Lâmpada de lava", "Onde de choc": "Onda de choque", "Aurore boréale": "Aurora boreal", "Galaxie": "Galáxia", "Kaléidoscope": "Caleidoscópio", "Éclairs": "Raios", "Pluie de météores": "Chuva de meteoros", "Bulle voyageuse": "Bolha viajante", "Bulles qui éclatent": "Bolhas que estouram", "Cœurs qui montent": "Corações que sobem", "Cœur battant": "Coração batendo", "Citrouilles": "Abóboras", "Chauves-souris": "Morcegos", "Fantômes": "Fantasmas", "Feuilles d'automne": "Folhas de outono", "Confettis": "Confete", "Ballons": "Balões", "Gâteau d'anniversaire": "Bolo de aniversário", "Fusées de fête": "Foguetes de festa", "Boule disco": "Globo de discoteca", "Égaliseur": "Equalizador", "Ola du stade": "Ola de estádio", "Océan": "Oceano", "Fleurs qui éclosent": "Flores que desabrocham", "Sucre d'orge": "Bengala doce", "Cadeaux": "Presentes", "Lames tournantes": "Lâminas giratórias", "Gyroscope fou": "Giroscópio maluco", "Damier 3D": "Tabuleiro 3D", "Culbuto": "João-bobo", "Balles rebondissantes": "Bolas quicando", "Tremblement de terre": "Terremoto", "Machine à laver": "Máquina de lavar", "Big bang": "Big bang", "Trou noir": "Buraco negro", "Glitch": "Glitch", "Ascenseurs fous": "Elevadores malucos", "Gelée tremblotante": "Gelatina tremida", "Laser éventail": "Laser leque", "Laser balayage": "Laser varredura", "Lasers croisés": "Lasers cruzados", "Laser show": "Show de laser", "Pluie de lasers": "Chuva de lasers", "Projecteurs": "Holofotes", "Basses": "Graves", "Bandes en sens inverse": "Faixas em sentido oposto", "Spirales contraires": "Espirais opostas", "Petits serpents": "Cobrinhas", "Pluie numérique": "Chuva digital", "Ping-pong de lumière": "Ping-pong de luz", "Boule à facettes": "Globo de espelhos", "Stroboscope": "Estroboscópio", "Tunnel de lumière": "Túnel de luz", "Spectre musical": "Espectro musical", "Pulsations": "Pulsações", "Flash au rythme": "Flash no ritmo", "Niveau de volume": "Nível de volume", "Formes": "Formas", "Noël": "Natal", "Magie": "Magia", "Fêtes & saisons": "Festas e estações", "Déjantés 3D": "Malucos 3D", "Boîte de nuit": "Balada", "Musique": "Música", "Bas vers haut": "De baixo para cima", "Haut vers bas": "De cima para baixo", "Gauche vers droite": "Da esquerda para a direita", "Droite vers gauche": "Da direita para a esquerda", "Arrière vers avant": "De trás para a frente", "Avant vers arrière": "Da frente para trás", "Diagonale": "Diagonal", "Du centre vers l'extérieur": "Do centro para fora", "Autour du sapin": "Ao redor da árvore", "Fondu": "Fusão", "Balayage vers le haut": "Varredura para cima", "Balayage vers le bas": "Varredura para baixo", "Balayage gauche-droite": "Varredura esquerda-direita", "Balayage arrière-avant": "Varredura trás-frente", "Spirale magique": "Espiral mágica", "Depuis le centre": "A partir do centro", "Étincelles magiques": "Faíscas mágicas", "Passage par le noir": "Passagem pelo preto", "Éclair blanc": "Flash branco", "Pixels aléatoires": "Pixels aleatórios", "Aucune": "Nenhuma", "En bas": "Embaixo", "Au centre": "No centro", "En haut": "Em cima", "À gauche": "À esquerda", "À droite": "À direita", "En bas et en haut": "Embaixo e em cima", "Les deux coins du bas": "Os dois cantos de baixo", "Ajouter la lumière": "Somar a luz", "Poser par-dessus": "Colocar por cima", "Luminosité au rythme": "Brilho no ritmo", "Vitesse selon le volume": "Velocidade conforme o volume", "Luminosité et vitesse": "Brilho e velocidade", "Anneaux à chaque temps fort": "Anéis a cada batida forte", "Calme la torsion": "Acalma a torção", "Densité des boules": "Densidade das bolas", "Douceur du bord": "Suavidade da borda", "Durée de chaque éclair": "Duração de cada raio", "Envergure": "Envergadura", "Faisceaux par source": "Feixes por fonte", "Fondu entre les bandes": "Fusão entre as faixas", "Force des secousses": "Força dos tremores", "Hauteur de la lumière": "Altura da luz", "Hauteur des colonnes": "Altura das colunas", "Hauteur des flammes": "Altura das chamas", "Hauteur du rideau": "Altura da cortina", "Hauteur maximale": "Altura máxima", "Largeur de la ola": "Largura da ola", "Largeur de la vague": "Largura da onda", "Largeur des anneaux (100 = collés)": "Largura dos anéis (100 = colados)", "Largeur des bandes (100 = collées)": "Largura das faixas (100 = coladas)", "Largeur des bras": "Largura dos braços", "Largeur des couleurs": "Largura das cores", "Largeur des faisceaux": "Largura dos feixes", "Largeur des faisceaux (100 = collés)": "Largura dos feixes (100 = colados)", "Largeur des flammes": "Largura das chamas", "Largeur des pixels": "Largura dos pixels", "Largeurs qui changent au hasard": "Larguras que mudam aleatoriamente", "Longueur de la cascade": "Comprimento da cascata", "Longueur de la traîne": "Comprimento do rastro", "Longueur de la traînée": "Comprimento do rastro", "Longueur des serpents": "Comprimento das cobras", "Longueur des traits": "Comprimento dos traços", "Longueur des traînées": "Comprimento dos rastros", "Nombre d'anneaux": "Número de anéis", "Nombre d'explosions": "Número de explosões", "Nombre d'étages": "Número de andares", "Nombre de balles": "Número de bolas", "Nombre de ballons": "Número de balões", "Nombre de bandes": "Número de faixas", "Nombre de bougies": "Número de velas", "Nombre de branches": "Número de galhos", "Nombre de bras": "Número de braços", "Nombre de bulles": "Número de bolhas", "Nombre de cadeaux": "Número de presentes", "Nombre de cercles": "Número de círculos", "Nombre de chauves-souris": "Número de morcegos", "Nombre de citrouilles": "Número de abóboras", "Nombre de colonnes": "Número de colunas", "Nombre de comètes": "Número de cometas", "Nombre de couleurs en rond": "Número de cores em círculo", "Nombre de couloirs": "Número de pistas", "Nombre de cœurs": "Número de corações", "Nombre de disques": "Número de discos", "Nombre de faisceaux": "Número de feixes", "Nombre de fantômes": "Número de fantasmas", "Nombre de feuilles": "Número de folhas", "Nombre de fleurs": "Número de flores", "Nombre de flocons": "Número de flocos", "Nombre de fusées": "Número de foguetes", "Nombre de fées": "Número de fadas", "Nombre de lames": "Número de lâminas", "Nombre de lucioles": "Número de vaga-lumes", "Nombre de morceaux": "Número de pedaços", "Nombre de météores": "Número de meteoros", "Nombre de projecteurs": "Número de holofotes", "Nombre de quartiers": "Número de segmentos", "Nombre de serpents": "Número de cobras", "Nombre de torsades": "Número de torções", "Nombre de tours": "Número de voltas", "Nombre de tranches": "Número de fatias", "Part de facettes allumées": "Proporção de facetas acesas", "Profondeur (100 = jusqu'au noir)": "Profundidade (100 = até o preto)", "Quantité d'éclats": "Quantidade de faíscas", "Quantité d'étoiles": "Quantidade de estrelas", "Quantité de confettis": "Quantidade de confete", "Quantité de traits": "Quantidade de traços", "Rythme des éclairs": "Ritmo dos raios", "Scintillement des boules": "Cintilação das bolas", "Taille de la bulle": "Tamanho da bolha", "Taille de la galaxie": "Tamanho da galáxia", "Taille des ailes": "Tamanho das asas", "Taille des balles": "Tamanho das bolas", "Taille des ballons": "Tamanho dos balões", "Taille des boules": "Tamanho das bolas", "Taille des bulles": "Tamanho das bolhas", "Taille des cadeaux": "Tamanho dos presentes", "Taille des cases": "Tamanho dos quadrados", "Taille des chiffres": "Tamanho dos dígitos", "Taille des citrouilles": "Tamanho das abóboras", "Taille des confettis": "Tamanho do confete", "Taille des couches": "Tamanho das camadas", "Taille des cœurs": "Tamanho dos corações", "Taille des explosions": "Tamanho das explosões", "Taille des facettes": "Tamanho das facetas", "Taille des fantômes": "Tamanho dos fantasmas", "Taille des feuilles": "Tamanho das folhas", "Taille des flammes": "Tamanho das chamas", "Taille des fleurs": "Tamanho das flores", "Taille des flocons": "Tamanho dos flocos", "Taille des gerbes": "Tamanho dos jatos", "Taille des lucioles": "Tamanho dos vaga-lumes", "Taille des motifs": "Tamanho dos padrões", "Taille des météores": "Tamanho dos meteoros", "Taille des points": "Tamanho dos pontos", "Taille des ronds": "Tamanho das bolinhas", "Taille des taches": "Tamanho das manchas", "Taille des vagues": "Tamanho das ondas", "Taille des zones qui flashent": "Tamanho das áreas que piscam", "Taille des étoiles": "Tamanho das estrelas", "Taille du cœur": "Tamanho do coração", "Taille du gâteau": "Tamanho do bolo", "Torsion": "Torção", "Écart des spirales": "Espaçamento das espirais", "Écart entre les bandes": "Espaço entre as faixas", "Écart entre les tours": "Espaço entre as voltas", "Épaisseur de l'onde": "Espessura da onda", "Épaisseur de l'éclair": "Espessura do raio", "Épaisseur des anneaux": "Espessura dos anéis", "Épaisseur des brins": "Espessura dos fios", "Épaisseur des cercles": "Espessura dos círculos", "Épaisseur des disques": "Espessura dos discos", "Épaisseur des joints noirs": "Espessura das juntas pretas", "Épaisseur des lames": "Espessura das lâminas", "Épaisseur des ondes": "Espessura das ondas", "Allumer sur le sapin": "Acender na árvore", "● Allumé sur le sapin (toucher pour arrêter)": "● Aceso na árvore (toque para parar)", "Calques (effets superposés)": "Camadas (efeitos sobrepostos)", "Mélange": "Mistura", "Retirer": "Remover", "Effet": "Efeito", "Couleurs": "Cores", "Autre": "Outro", "Supprimer": "Excluir", "Supprimer cette couleur": "Excluir esta cor", "Couleur sur mesure": "Cor personalizada", "Plus ou moins de blanc": "Mais ou menos branco", "Tout en arc-en-ciel": "Tudo em arco-íris", "Réglages": "Ajustes", "🎲 Aléatoire pour cet effet": "🎲 Aleatório para este efeito", "Point de départ": "Ponto de partida", "Orientation": "Direção", "Fond (derrière l'effet)": "Fundo (atrás do efeito)", "Couleur des scintillements": "Cor das cintilações", "Garder cet effet": "Manter este efeito", "⭐ Enregistrer": "⭐ Salvar", "Effets où le hasard pioche": "Efeitos entre os quais o acaso escolhe", "Tous": "Todos", "Aucun": "Nenhum", "Choisir effet par effet": "Escolher efeito por efeito", "Style": "Estilo", "Calques par effet": "Camadas por efeito", "🎲 Un effet au hasard": "🎲 Um efeito aleatório", "⭐ Enregistrer l'effet affiché": "⭐ Salvar o efeito exibido", "Créer un spectacle au hasard": "Criar um show aleatório", "Nombre d'effets": "Número de efeitos", "Durées automatiques": "Durações automáticas", "Secondes par effet": "Segundos por efeito", "Créer et lancer": "Criar e iniciar", "Remplace la liste de lecture actuelle. Avec des thèmes, la durée de chaque effet varie autour de la valeur choisie.": "Substitui a lista de reprodução atual. A duração de cada efeito varia em torno do valor escolhido.", "💾 Enregistrer ce spectacle": "💾 Salvar este show", "Mode DJ automatique": "Modo DJ automático", "Thèmes où le DJ pioche (aucun = tous les effets) :": "Temas entre os quais o DJ escolhe (nenhum = todos os efeitos):", "Le sapin écoute la musique": "A árvore escuta a música", "🎤 Écouter la musique": "🎤 Ouvir a música", "■ Arrêter l’écoute": "■ Parar de ouvir", "Le téléphone écoute avec son micro : pose-le près de l'enceinte. Garde cette page ouverte et l'écran allumé. Les effets de la famille « Musique » suivent le rythme ; sans micro ils jouent un rythme d'exemple.": "O telefone escuta com o microfone: coloque-o perto da caixa de som. Mantenha esta página aberta e a tela acesa. Os efeitos da família «Música» seguem o ritmo; sem microfone tocam um ritmo de exemplo.", "Sensibilité": "Sensibilidade", "Tous les effets": "Todos os efeitos", "« Tous les effets » : la lumière et/ou la vitesse de n'importe quel effet suit la musique.": "«Todos os efeitos»: a luz e/ou a velocidade de qualquer efeito segue a música.", "Mes effets enregistrés": "Meus efeitos salvos", "⭐ Favoris : effets généraux · 🎵 Favoris musique : effets réservés aux ambiances musicales. Les deux sélections sont disponibles dans Hasard et dans le mode DJ.": "⭐ Favoritos: efeitos gerais · 🎵 Favoritos de música: efeitos reservados a climas musicais. As duas seleções estão disponíveis em Acaso e no modo DJ.", "⏮ Précédent": "⏮ Anterior", "▶ Lancer": "▶ Iniciar", "Suivant ⏭": "Próximo ⏭", "En boucle": "Em loop", "Stop": "Parar", "💾 Enregistrer l'effet en cours": "💾 Salvar o efeito atual", "Durée (secondes)": "Duração (segundos)", "Ajouter l'effet en cours": "Adicionar o efeito atual", "Même durée pour tous": "Mesma duração para todos", "Appliquer": "Aplicar", "🔀 Mélanger la liste": "🔀 Embaralhar a lista", "🎲 Transitions au hasard": "🎲 Transições aleatórias", "💾 Enregistrer la liste": "💾 Salvar a lista", "Mes listes enregistrées": "Minhas listas salvas", "Les effets de la liste": "Os efeitos da lista", "Chercher mes guirlandes": "Procurar meus pisca-piscas", "Ajouter": "Adicionar", "Luminosité": "Brilho", "Inverser haut et bas": "Inverter cima e baixo", "Inverser avant et arrière": "Inverter frente e trás", "Diagnostic": "Diagnóstico", "Effets": "Efeitos", "Hasard": "Acaso", "Mes effets": "Meus efeitos", "Liste": "Lista", "Guirlandes": "Pisca-piscas", "Nom de la liste": "Nome da lista", "ou adresse IP": "ou endereço IP", "+ Calque": "+ Camada", "+ Liste": "+ Lista", "Accélérations sur les basses": "Acelerações nos graves", "Ambiance : calme ← → dynamique": "Clima: calmo ← → dinâmico", "Aucun effet dans cette sélection.": "Nenhum efeito nesta seleção.", "Aucune liste enregistrée.": "Nenhuma lista salva.", "Changements de couleurs sur les drops": "Mudanças de cor nos drops", "Choisis au moins un effet.": "Escolha pelo menos um efeito.", "Favoris musique": "Favoritos de música", "Mes favoris": "Meus favoritos", "Flashs généraux sur les basses": "Flashes gerais nos graves", "Luminosité du fond (0 = éteint)": "Brilho do fundo (0 = apagado)", "Luminosité sur les temps forts": "Brilho nas batidas fortes", "Marche arrière sur les gros drops": "Marcha à ré nos grandes drops", "Mouvement au tempo (à-coups sur chaque temps)": "Movimento no tempo (solavancos a cada batida)", "Probabilité de scintillement": "Probabilidade de cintilação", "Ralentis sur les gros drops": "Câmera lenta nos grandes drops", "Rien pour le moment. Dans Effets, touche « Enregistrer ».": "Nada por enquanto. Em Efeitos, toque em «Salvar».", "Scintillements ajoutés": "Cintilações adicionadas", "Scintillements dans … des effets": "Cintilações em … dos efeitos", "Transition quand la liste reboucle": "Transição quando a lista recomeça", "Transitions : douces ← → vives": "Transições: suaves ← → vivas", "Vitesse des effets": "Velocidade dos efeitos", "DJ arrêté.": "DJ parado.", "en attente de musique (ambiance douce)": "aguardando música (clima suave)", "■ Arrêter le mode DJ": "■ Parar o modo DJ", "🤖 Lancer le mode DJ": "🤖 Iniciar o modo DJ", "★ Favori": "★ Favorito", "☆ Favori": "☆ Favorito", "★ Favoris": "★ Favoritos", "🎵 Ajouter aux favoris musique": "🎵 Adicionar aos favoritos de música", "🎵 Retirer des favoris musique": "🎵 Remover dos favoritos de música", "⭐ Mes favoris": "⭐ Meus favoritos", "🎵 Favoris musique": "🎵 Favoritos de música", "✓ Enregistré dans Mes effets": "✓ Salvo em Meus efeitos", "Programme arrêté sur le téléphone.": "O programa parou no telefone.", "Le moteur est arrêté. Ferme et rouvre l'appli.": "O motor está parado. Feche e reabra o app.", "intense": "intensa", "calme": "calma", "Calme": "Calmo", "Dynamique": "Dinâmico", "Spectacle au hasard": "Show aleatório", "Ma liste": "Minha lista", "Ma spirale": "Minha espiral", "Aide": "Ajuda", "Langue": "Idioma", "Fermer": "Fechar", "Que fait cet effet ?": "O que este efeito faz?", "Appuie sur Chercher mes guirlandes.": "Toque em Procurar meus pisca-piscas.", "Aucune guirlande connectée.": "Nenhum pisca-pisca conectado.", "Recherche en cours (jusqu'à 20 secondes)...": "Procurando (até 20 segundos)...", "Aucune guirlande trouvée. Vérifie le Wi-Fi.": "Nenhum pisca-pisca encontrado. Verifique o Wi-Fi.", "Connecte d'abord une guirlande.": "Conecte primeiro um pisca-pisca.", "Arc-en-ciel": "Arco-íris", "Vitesse": "Velocidade", "maximum": "máximo", "Fréquence des changements d'effet": "Frequência de troca de efeito", "En cours": "Tocando agora", "Astuce : pour que l'écran reste allumé pendant la musique, active « Rester allumé » dans les options pour les développeurs d'Android (l'écran reste allumé tant que le téléphone charge), ou utilise une appli du Play Store qui garde l'écran allumé. Détails dans l'aide ❓.": "Dica: para manter a tela acesa durante a música, ative «Permanecer ativo» nas opções do desenvolvedor do Android (a tela fica acesa enquanto o telefone carrega) ou use um app da Play Store que mantenha a tela acesa. Mais detalhes na ajuda ❓.", "Plages horaires": "Horários", "Activer les plages horaires": "Ativar horários", "Luminosité de nuit": "Brilho noturno", "Jour": "Dia", "Nuit": "Noite", "Éteint": "Apagado", "+ Ajouter une plage": "+ Adicionar horário", "à": "às", "Jour : luminosité normale. Nuit : luminosité réduite. Éteint : le sapin reste noir. En dehors des plages, c'est le mode jour. Les plages allument et éteignent le sapin toutes seules.": "Dia: brilho normal. Noite: brilho reduzido. Apagado: a árvore fica escura. Fora de qualquer horário vale o modo dia. Os horários ligam e desligam a árvore sozinhos.", "Le micro s'active tout seul avec le mode DJ et s'arrête avec lui.": "O microfone liga sozinho com o modo DJ e desliga junto com ele.", "Sur les basses : flashs généraux et accélérations. Sur les gros drops : ralentis, marche arrière, changements de couleurs et d'effet. Le scintillement ne dépend pas des basses : à 0 % il n'y en a jamais, sinon des salves de points flashy apparaissent au hasard. Sans micro, le DJ reste en ambiance douce.": "Nos graves: flashes gerais e aceleração. Nos grandes drops: câmera lenta, marcha à ré, mudanças de cor e de efeito. A cintilação não depende dos graves: com 0 % nunca aparece; senão surgem rajadas de pontos chamativos aleatórios. Sem microfone, o DJ fica em clima suave.", "Neige qui s'accumule": "Neve que se acumula", "Sablier liquide": "Ampulheta líquida", "Sablier de sable": "Ampulheta de areia", "Tetris": "Tetris", "Nombre de filets": "Número de fios", "Épaisseur du filet": "Espessura do fio", "Taille du sablier": "Tamanho da ampulheta", "Épaisseur de la neige": "Espessura da neve", "Nombre de gouttes": "Número de gotas", "Largeur des ondulations": "Largura das ondulações", "Taille des ondulations": "Tamanho das ondulações", "Vague douce": "Onda suave", "Vers le centre": "Em direção ao centro", "Persiennes": "Persianas", "Rideau qui s'ouvre": "Cortina que se abre", "Cascade de colonnes": "Cascata de colunas", "Flash coloré": "Flash colorido", "Bandes alternées": "Faixas alternadas", "Anneau lumineux": "Anel luminoso", "Durée moyenne d'un effet": "Duração média de um efeito", "Jour : luminosité normale. Nuit : luminosité réduite. En dehors des plages, le sapin est éteint. Les plages allument et éteignent le sapin toutes seules.": "Dia: brilho normal. Noite: brilho reduzido. Fora das faixas, a árvore fica apagada. As faixas ligam e desligam a árvore sozinhas.", "Thèmes où le DJ pioche (aucun = tous les effets)": "Temas entre os quais o DJ escolhe (nenhum = todos os efeitos)", "Mode DJ : garde l'écran du téléphone allumé et l'appli ouverte, sinon la musique n'est plus écoutée et les guirlandes se figent. Lis l'aide (bouton ❓ Aide sur le sapin) ou le README pour les astuces.": "Modo DJ: mantenha a tela do telefone ligada e o app aberto; senão a música deixa de ser ouvida e os pisca-piscas congelam. Leia a ajuda (botão ❓ Ajuda na árvore) ou o README para dicas.", "OK, lancer le mode DJ": "OK, iniciar o modo DJ", "Lire l'aide": "Ler a ajuda", "Télécommande": "Controle remoto", "Autoriser la commande depuis un autre appareil du même Wi-Fi": "Permitir controle de outro aparelho na mesma rede Wi-Fi", "Code à 4 chiffres": "Código de 4 dígitos", "Enregistrer le code": "Salvar código", "Adresse à ouvrir :": "Endereço para abrir:", "Sur l'autre appareil (iPhone, tablette, ordinateur), ouvre l'adresse dans le navigateur et tape le code. Ce téléphone doit rester allumé avec l'appli ouverte. N'active la télécommande que sur un Wi-Fi de confiance.": "No outro aparelho (iPhone, tablet, computador), abra o endereço no navegador e digite o código. Este telefone precisa ficar ligado com o app aberto. Ative o controle remoto apenas em uma rede Wi-Fi de confiança.", "Version": "Versão", "Rechercher une mise à jour": "Procurar atualizações", "Vérification en cours…": "Verificando…", "Tu as la dernière version.": "Você tem a versão mais recente.", "Impossible de vérifier (pas de connexion ?).": "Não foi possível verificar (sem conexão?).", "Nouvelle version disponible :": "Nova versão disponível:", "Ouvrir la page de téléchargement": "Abrir a página de download", "secondes": "segundos", "Réduire": "Recolher", "Aperçu": "Prévia", "Douceur des scintillements": "Suavidade das cintilações", "Au hasard": "Aleatório", "Balayage": "Varredura", "Vague": "Onda", "Mélangées": "Misturadas", "L'une après l'autre": "Uma após a outra", "Liste de lecture": "Lista de reprodução", "Mode DJ": "Modo DJ", "Sans changement": "Sem alteração", "Cette plage empiète sur une autre plage.": "Esta faixa se sobrepõe a outra.", "Le début et la fin sont identiques.": "O início e o fim são iguais.", "Durée totale :": "Duração total:", "Code actuel :": "Código atual:", "Code enregistré": "Código salvo", "Effets et listes": "Efeitos e listas", "Exporte tes effets et tes listes dans un fichier pour les sauvegarder ou les partager, et importe-les sur un autre téléphone.": "Exporte seus efeitos e listas para um arquivo para guardá-los ou compartilhá-los, e importe-os em outro telefone.", "Exporter mes favoris": "Exportar meus favoritos", "Exporter la liste en cours": "Exportar a lista atual", "Exporter mes listes enregistrées": "Exportar minhas listas salvas", "Importer un fichier": "Importar um arquivo", "Import terminé.": "Importação concluída.", "Fichier non reconnu.": "Arquivo não reconhecido.", "Conçue par Claude, une IA, à la demande d'un humain têtu qui voulait un sapin qui clignote mieux que celui des voisins.": "Criada por Claude, uma IA, a pedido de um humano teimoso que queria uma árvore que piscasse melhor que a dos vizinhos.", "Luminosité de l'effet": "Brilho do efeito", "Écoulement": "Fluxo", "Filet": "Fio", "Gouttes": "Gotas", "Épaisseur du filet ou des gouttes": "Espessura do fio ou tamanho das gotas", "Couleur fixe": "Cor fixa", "Fondu entre les couleurs": "Mistura entre as cores", "Respiration (0 = parfaitement fixe)": "Respiração (0 = totalmente fixo)", "Allumer automatiquement au démarrage": "Ligar automaticamente ao iniciar", "Au lancement de l'appli, le sapin se rallume tout seul avec ce qui jouait avant (liste ou mode DJ). Si les horaires sont activés, ce sont eux qui décident.": "Ao abrir o app, a árvore se acende sozinha com o que tocava antes (lista ou modo DJ). Se os horários estiverem ativos, são eles que decidem.", "Sauvegarde complète": "Backup completo", "Un seul fichier avec tes effets, favoris, listes, horaires, réglages du DJ et guirlandes, pour changer de téléphone ou tout retrouver après une réinstallation. Le code de la télécommande n'y est pas.": "Um único arquivo com seus efeitos, favoritos, listas, horários, ajustes do DJ e cordões de luzes, para trocar de celular ou recuperar tudo após reinstalar. O código do controle remoto não está incluído.", "Sauvegarder tout": "Salvar tudo", "Restaurer une sauvegarde": "Restaurar um backup", "Ça remplace tout : touche encore pour confirmer": "Isso substitui tudo: toque de novo para confirmar", "Sauvegarde restaurée.": "Backup restaurado.", "Fichier de sauvegarde non reconnu.": "Arquivo de backup não reconhecido.", "Générateur de GIF": "Gerador de GIF", "Crée un GIF animé à envoyer dans l'appli Twinkly.": "Crie um GIF animado para enviar ao app Twinkly.", "Ouvrir le générateur de GIF": "Abrir o gerador de GIF", "Lun": "Seg", "Mar": "Ter", "Mer": "Qua", "Jeu": "Qui", "Ven": "Sex", "Sam": "Sáb", "Dim": "Dom", "Dupliquer": "Duplicar", "Du centre vers les côtés": "Do centro para os lados", "Des côtés vers le centre": "Dos lados para o centro", "De haut en bas": "De cima para baixo", "De bas en haut": "De baixo para cima", "De gauche à droite": "Da esquerda para a direita", "De droite à gauche": "Da direita para a esquerda", "Ambiance rapide": "Ambiente rápido", "Touche une ambiance : le sapin s'allume et la lumière tourne en boucle pendant des heures.": "Toque em um ambiente: a árvore acende e a luz toca em ciclo por horas.", "Passer": "Pular", "Nouvel An": "Ano Novo", "Halloween": "Halloween", "Fête": "Festa", "Aléatoire": "Aleatório", "Le mode DJ écoute la musique avec le micro du téléphone. Règle la sensibilité :": "O modo DJ ouve a música com o microfone do celular. Ajuste a sensibilidade:", "Bienvenue dans Sapin Studio": "Bem-vindo ao Sapin Studio", "Je cherche tes guirlandes sur le réseau. Ce téléphone doit être connecté au même Wi-Fi que les guirlandes.": "Estou procurando seus cordões de luzes na rede. Este celular deve estar no mesmo Wi-Fi que os cordões.", "Attention : les effets de lumière (éclairs, stroboscope, clignotements rapides) peuvent gêner les personnes sensibles aux lumières clignotantes ou sujettes à l'épilepsie photosensible.": "Atenção: os efeitos de luz (relâmpagos, estroboscópio, piscadas rápidas) podem incomodar pessoas sensíveis a luzes intermitentes ou com epilepsia fotossensível.", "J'ai compris, on commence": "Entendi, vamos começar", "Les effets de la famille Musique réagissent au son : ils utilisent le micro du téléphone. Autorise le micro quand il le demande, et laisse l'écran du téléphone allumé pendant que ça joue : si l'écran s'éteint, le micro s'arrête et ces effets ne bougent plus.": "Os efeitos da família Música reagem ao som: usam o microfone do celular. Permita o microfone quando pedir e deixe a tela ligada enquanto toca: se a tela apagar, o microfone para e esses efeitos deixam de se mexer.", "Journal de l'appli": "Registro do app", "Les arrêts inattendus de l'appli et les pertes de connexion avec les guirlandes, pour comprendre ce qui s'est passé.": "As paradas inesperadas do app e as perdas de conexão com os cordões, para entender o que aconteceu.", "Exporter": "Exportar", "Vider": "Limpar", "Touche encore pour vider": "Toque de novo para limpar", "Aucun événement pour l'instant.": "Nenhum evento por enquanto.", "Rechercher automatiquement les mises à jour": "Procurar atualizações automaticamente", "Au lancement, au plus une fois par jour, l'appli lit sur GitHub le numéro de la dernière version. Rien n'est envoyé de toi. C'est la seule connexion à internet de l'appli.": "Ao iniciar, no máximo uma vez por dia, o app lê no GitHub o número da versão mais recente. Nada seu é enviado. É a única conexão do app com a internet.", "Au lancement, au plus une fois par jour, l'appli lit sur GitHub le numéro de la dernière version. Rien n'est envoyé de toi. Tu peux le décocher ici ou plus tard dans l'onglet Guirlandes.": "Ao iniciar, no máximo uma vez por dia, o app lê no GitHub o número da versão mais recente. Nada seu é enviado. Você pode desmarcar aqui ou depois na aba Cordões.", "Télécharger": "Baixar", "Eau qui remplit": "Água que enche", "Les plages horaires restent prioritaires : l'ambiance joue pendant une plage et s'arrête à la fin.": "Os horários têm prioridade: o ambiente toca durante um intervalo e para no fim.", "Images par seconde envoyées": "Quadros por segundo enviados", "Connexion": "Conexão", "Automatismes": "Automações", "Sauvegardes": "Backups", "Outils et version": "Ferramentas e versão", "Scintillements dans": "Cintilações em", "des effets": "dos efeitos", "Luminosité globale": "Brilho global", "La luminosité de nuit ne sert qu'avec les plages horaires (mode Nuit).": "O brilho noturno só vale com os horários (modo Noite).", "Tester la fluidité (10 s)": "Testar a fluidez (10 s)", "Largeur des comètes": "Largura dos cometas", "Largeur de l'ondulation": "Largura da ondulação", "Taille de l'explosion": "Tamanho da explosão", "Spéciaux": "Especiais", "auto": "auto", "Mesure approximative.": "Medição aproximada.", "Allume d'abord le sapin, puis relance le test.": "Acenda a árvore primeiro e repita o teste.", "Mesure en cours :": "Medindo:", "Le téléphone et le réseau montrent tous les deux des à-coups.": "Tanto o telefone quanto a rede apresentam travadas.", "Le problème vient plutôt du téléphone : il envoie les images de façon irrégulière.": "O problema parece vir do telefone: ele envia os quadros de forma irregular.", "Le problème vient plutôt du réseau : les guirlandes répondent mal ou lentement.": "O problema parece vir da rede: as guirlandas respondem mal ou devagar.", "Tout va bien : l'envoi est régulier.": "Tudo certo: o envio está regular.", "Plus longue pause :": "Maior pausa:", "cadence :": "taxa:", "images par seconde (objectif": "quadros por segundo (meta", "réponse des guirlandes :": "resposta das guirlandas:", "aucune": "nenhuma", "erreurs réseau :": "erros de rede:", "15 par défaut, ce que les guirlandes annoncent en général. Plus haut, tu n'y gagnes souvent rien et le téléphone travaille plus ; plus bas, les mouvements rapides deviennent moins fluides. Si le sapin saccade, essaie plusieurs valeurs.": "15 por padrão, o que as guirlandas costumam anunciar. Mais alto quase não ajuda e o telefone trabalha mais; mais baixo, os movimentos rápidos ficam menos fluidos. Se a árvore travar, teste vários valores.", "Compte à rebours automatique le 31 décembre": "Contagem regressiva automática em 31 de dezembro", "Le 31 décembre à 23 h 59 min 50 s, le sapin affiche 10, 9, 8… et finit sur le feu d'artifice à minuit pile, même s'il était éteint. Ensuite il reprend comme avant. L'appli doit rester ouverte.": "Em 31 de dezembro às 23:59:50, a árvore mostra 10, 9, 8… e termina com os fogos de artifício à meia-noite em ponto, mesmo que estivesse apagada. Depois volta ao que fazia. O app deve ficar aberto.", "Effet précédent": "Efeito anterior", "Effet suivant": "Próximo efeito", "Éteindre dans": "Desligar em", "Lancer": "Iniciar", "Annuler": "Cancelar", "Extinction dans": "Desligamento em", "Télécommande avec cette application": "Usar este app como controle remoto", "À cocher sur le téléphone qui sert de télécommande, pas sur celui qui pilote le sapin. L'appli ne lance plus le moteur : elle ouvre la télécommande de l'autre téléphone (adresse et code visibles dans le bloc Télécommande de celui-ci), et les boutons de la notification pilotent ce même téléphone.": "Marque no telefone que serve de controle, não no que comanda a árvore. O app deixa de iniciar o motor: abre o controle remoto do outro telefone (endereço e código aparecem no bloco Controle remoto dele), e os botões da notificação comandam esse mesmo telefone.", "Adresse, ex. http://192.168.1.20:8170": "Endereço, ex. http://192.168.1.20:8170", "Utiliser": "Usar", "Disponible seulement dans l'appli Android.": "Disponível apenas no app Android.", "Écris l'adresse et le code à 4 chiffres.": "Digite o endereço e o código de 4 dígitos.", "Du centre vers le haut et le bas": "Do centro para cima e para baixo", "Du haut et du bas vers le centre": "De cima e de baixo para o centro"}, "en": {"Bandes de couleurs": "Color bands", "Spirale": "Spiral", "Phare tournant": "Rotating beacon", "Anneaux du centre": "Center rings", "Vague qui remplit": "Filling wave", "Grosse vague": "Big wave", "Dégradé qui défile": "Scrolling gradient", "Respiration": "Breathing", "Rideau de scène": "Stage curtain", "Guirlandes empilées": "Stacked garlands", "Plasma": "Plasma", "Scintillements": "Twinkles", "Cascade scintillante": "Sparkling cascade", "Neige": "Snow", "Congère de neige": "Snowdrift", "Illumination du sapin": "Tree lighting", "Bougies": "Candles", "Feu": "Fire", "Feux d'artifice": "Fireworks", "Compte à rebours": "Countdown", "Poussière de fée": "Fairy dust", "Lucioles": "Fireflies", "Tornade enchantée": "Enchanted tornado", "Double hélice": "Double helix", "Comètes magiques": "Magic comets", "Papillon": "Butterfly", "Vitrail": "Stained glass", "Lampe à lave": "Lava lamp", "Onde de choc": "Shockwave", "Aurore boréale": "Northern lights", "Galaxie": "Galaxy", "Kaléidoscope": "Kaleidoscope", "Éclairs": "Lightning", "Pluie de météores": "Meteor shower", "Bulle voyageuse": "Traveling bubble", "Bulles qui éclatent": "Popping bubbles", "Cœurs qui montent": "Rising hearts", "Cœur battant": "Beating heart", "Citrouilles": "Pumpkins", "Chauves-souris": "Bats", "Fantômes": "Ghosts", "Feuilles d'automne": "Autumn leaves", "Confettis": "Confetti", "Ballons": "Balloons", "Gâteau d'anniversaire": "Birthday cake", "Fusées de fête": "Party rockets", "Boule disco": "Disco ball", "Égaliseur": "Equalizer", "Ola du stade": "Stadium wave", "Océan": "Ocean", "Fleurs qui éclosent": "Blooming flowers", "Sucre d'orge": "Candy cane", "Cadeaux": "Presents", "Lames tournantes": "Spinning blades", "Gyroscope fou": "Crazy gyroscope", "Damier 3D": "3D checkerboard", "Culbuto": "Tumbler", "Balles rebondissantes": "Bouncing balls", "Tremblement de terre": "Earthquake", "Machine à laver": "Washing machine", "Big bang": "Big bang", "Trou noir": "Black hole", "Glitch": "Glitch", "Ascenseurs fous": "Crazy elevators", "Gelée tremblotante": "Wobbly jelly", "Laser éventail": "Laser fan", "Laser balayage": "Laser sweep", "Lasers croisés": "Crossed lasers", "Laser show": "Laser show", "Pluie de lasers": "Laser rain", "Projecteurs": "Spotlights", "Basses": "Bass", "Bandes en sens inverse": "Opposite-way bands", "Spirales contraires": "Counter spirals", "Petits serpents": "Little snakes", "Pluie numérique": "Digital rain", "Ping-pong de lumière": "Light ping-pong", "Boule à facettes": "Mirror ball", "Stroboscope": "Strobe", "Tunnel de lumière": "Light tunnel", "Spectre musical": "Music spectrum", "Pulsations": "Pulses", "Flash au rythme": "Beat flash", "Niveau de volume": "Volume meter", "Formes": "Shapes", "Noël": "Christmas", "Magie": "Magic", "Fêtes & saisons": "Parties & seasons", "Déjantés 3D": "Crazy 3D", "Boîte de nuit": "Nightclub", "Musique": "Music", "Bas vers haut": "Bottom to top", "Haut vers bas": "Top to bottom", "Gauche vers droite": "Left to right", "Droite vers gauche": "Right to left", "Arrière vers avant": "Back to front", "Avant vers arrière": "Front to back", "Diagonale": "Diagonal", "Du centre vers l'extérieur": "Center outward", "Autour du sapin": "Around the tree", "Fondu": "Fade", "Balayage vers le haut": "Sweep up", "Balayage vers le bas": "Sweep down", "Balayage gauche-droite": "Sweep left-right", "Balayage arrière-avant": "Sweep back-front", "Spirale magique": "Magic spiral", "Depuis le centre": "From the center", "Étincelles magiques": "Magic sparks", "Passage par le noir": "Through black", "Éclair blanc": "White flash", "Pixels aléatoires": "Random pixels", "Aucune": "None", "En bas": "Bottom", "Au centre": "Center", "En haut": "Top", "À gauche": "Left", "À droite": "Right", "En bas et en haut": "Bottom and top", "Les deux coins du bas": "Both bottom corners", "Ajouter la lumière": "Add the light", "Poser par-dessus": "Lay on top", "Luminosité au rythme": "Brightness follows the beat", "Vitesse selon le volume": "Speed follows the volume", "Luminosité et vitesse": "Brightness and speed", "Anneaux à chaque temps fort": "Rings on every beat", "Calme la torsion": "Calm the twist", "Densité des boules": "Ball density", "Douceur du bord": "Edge softness", "Durée de chaque éclair": "Length of each flash", "Envergure": "Wingspan", "Faisceaux par source": "Beams per source", "Fondu entre les bandes": "Fade between bands", "Force des secousses": "Shake strength", "Hauteur de la lumière": "Light height", "Hauteur des colonnes": "Column height", "Hauteur des flammes": "Flame height", "Hauteur du rideau": "Curtain height", "Hauteur maximale": "Maximum height", "Largeur de la ola": "Wave width", "Largeur de la vague": "Wave width", "Largeur des anneaux (100 = collés)": "Ring width (100 = touching)", "Largeur des bandes (100 = collées)": "Band width (100 = touching)", "Largeur des bras": "Arm width", "Largeur des couleurs": "Color width", "Largeur des faisceaux": "Beam width", "Largeur des faisceaux (100 = collés)": "Beam width (100 = touching)", "Largeur des flammes": "Flame width", "Largeur des pixels": "Pixel width", "Largeurs qui changent au hasard": "Widths that change randomly", "Longueur de la cascade": "Cascade length", "Longueur de la traîne": "Trail length", "Longueur de la traînée": "Trail length", "Longueur des serpents": "Snake length", "Longueur des traits": "Streak length", "Longueur des traînées": "Trail length", "Nombre d'anneaux": "Number of rings", "Nombre d'explosions": "Number of explosions", "Nombre d'étages": "Number of levels", "Nombre de balles": "Number of balls", "Nombre de ballons": "Number of balloons", "Nombre de bandes": "Number of bands", "Nombre de bougies": "Number of candles", "Nombre de branches": "Number of branches", "Nombre de bras": "Number of arms", "Nombre de bulles": "Number of bubbles", "Nombre de cadeaux": "Number of presents", "Nombre de cercles": "Number of circles", "Nombre de chauves-souris": "Number of bats", "Nombre de citrouilles": "Number of pumpkins", "Nombre de colonnes": "Number of columns", "Nombre de comètes": "Number of comets", "Nombre de couleurs en rond": "Number of colors in the circle", "Nombre de couloirs": "Number of lanes", "Nombre de cœurs": "Number of hearts", "Nombre de disques": "Number of discs", "Nombre de faisceaux": "Number of beams", "Nombre de fantômes": "Number of ghosts", "Nombre de feuilles": "Number of leaves", "Nombre de fleurs": "Number of flowers", "Nombre de flocons": "Number of flakes", "Nombre de fusées": "Number of rockets", "Nombre de fées": "Number of fairies", "Nombre de lames": "Number of blades", "Nombre de lucioles": "Number of fireflies", "Nombre de morceaux": "Number of pieces", "Nombre de météores": "Number of meteors", "Nombre de projecteurs": "Number of spotlights", "Nombre de quartiers": "Number of segments", "Nombre de serpents": "Number of snakes", "Nombre de torsades": "Number of twists", "Nombre de tours": "Number of turns", "Nombre de tranches": "Number of slices", "Part de facettes allumées": "Share of lit facets", "Profondeur (100 = jusqu'au noir)": "Depth (100 = down to black)", "Quantité d'éclats": "Amount of sparks", "Quantité d'étoiles": "Amount of stars", "Quantité de confettis": "Amount of confetti", "Quantité de traits": "Amount of streaks", "Rythme des éclairs": "Flash rate", "Scintillement des boules": "Ball twinkle", "Taille de la bulle": "Bubble size", "Taille de la galaxie": "Galaxy size", "Taille des ailes": "Wing size", "Taille des balles": "Ball size", "Taille des ballons": "Balloon size", "Taille des boules": "Ball size", "Taille des bulles": "Bubble size", "Taille des cadeaux": "Present size", "Taille des cases": "Square size", "Taille des chiffres": "Digit size", "Taille des citrouilles": "Pumpkin size", "Taille des confettis": "Confetti size", "Taille des couches": "Layer size", "Taille des cœurs": "Heart size", "Taille des explosions": "Explosion size", "Taille des facettes": "Facet size", "Taille des fantômes": "Ghost size", "Taille des feuilles": "Leaf size", "Taille des flammes": "Flame size", "Taille des fleurs": "Flower size", "Taille des flocons": "Flake size", "Taille des gerbes": "Burst size", "Taille des lucioles": "Firefly size", "Taille des motifs": "Pattern size", "Taille des météores": "Meteor size", "Taille des points": "Dot size", "Taille des ronds": "Circle size", "Taille des taches": "Blob size", "Taille des vagues": "Wave size", "Taille des zones qui flashent": "Size of flashing areas", "Taille des étoiles": "Star size", "Taille du cœur": "Heart size", "Taille du gâteau": "Cake size", "Torsion": "Twist", "Écart des spirales": "Spiral spacing", "Écart entre les bandes": "Gap between bands", "Écart entre les tours": "Gap between turns", "Épaisseur de l'onde": "Wave thickness", "Épaisseur de l'éclair": "Lightning thickness", "Épaisseur des anneaux": "Ring thickness", "Épaisseur des brins": "Strand thickness", "Épaisseur des cercles": "Circle thickness", "Épaisseur des disques": "Disc thickness", "Épaisseur des joints noirs": "Black joint thickness", "Épaisseur des lames": "Blade thickness", "Épaisseur des ondes": "Wave thickness", "Allumer sur le sapin": "Turn on the tree", "● Allumé sur le sapin (toucher pour arrêter)": "● On the tree (tap to stop)", "Calques (effets superposés)": "Layers (stacked effects)", "Mélange": "Blend", "Retirer": "Remove", "Effet": "Effect", "Couleurs": "Colors", "Autre": "Other", "Supprimer": "Delete", "Supprimer cette couleur": "Delete this color", "Couleur sur mesure": "Custom color", "Plus ou moins de blanc": "More or less white", "Tout en arc-en-ciel": "Everything rainbow", "Réglages": "Settings", "🎲 Aléatoire pour cet effet": "🎲 Randomize this effect", "Point de départ": "Starting point", "Orientation": "Direction", "Fond (derrière l'effet)": "Background (behind the effect)", "Couleur des scintillements": "Sparkle color", "Garder cet effet": "Keep this effect", "⭐ Enregistrer": "⭐ Save", "Effets où le hasard pioche": "Effects the randomizer picks from", "Tous": "All", "Aucun": "None", "Choisir effet par effet": "Choose effect by effect", "Style": "Style", "Calques par effet": "Layers per effect", "🎲 Un effet au hasard": "🎲 One random effect", "⭐ Enregistrer l'effet affiché": "⭐ Save the displayed effect", "Créer un spectacle au hasard": "Create a random show", "Nombre d'effets": "Number of effects", "Durées automatiques": "Automatic durations", "Secondes par effet": "Seconds per effect", "Créer et lancer": "Create and play", "Remplace la liste de lecture actuelle. Avec des thèmes, la durée de chaque effet varie autour de la valeur choisie.": "Replaces the current playlist. Durations vary around the chosen value.", "💾 Enregistrer ce spectacle": "💾 Save this show", "Mode DJ automatique": "Automatic DJ mode", "Thèmes où le DJ pioche (aucun = tous les effets) :": "Groups the DJ picks from (none = all effects):", "Le sapin écoute la musique": "The tree listens to the music", "🎤 Écouter la musique": "🎤 Listen to the music", "■ Arrêter l’écoute": "■ Stop listening", "Le téléphone écoute avec son micro : pose-le près de l'enceinte. Garde cette page ouverte et l'écran allumé. Les effets de la famille « Musique » suivent le rythme ; sans micro ils jouent un rythme d'exemple.": "The phone listens with its microphone: put it near the speaker. Keep this page open and the screen on. Effects of the \"Music\" family follow the beat; without a microphone they play a demo beat.", "Sensibilité": "Sensitivity", "Tous les effets": "All effects", "« Tous les effets » : la lumière et/ou la vitesse de n'importe quel effet suit la musique.": "\"All effects\": the light and/or speed of any effect follows the music.", "Mes effets enregistrés": "My saved effects", "⭐ Favoris : effets généraux · 🎵 Favoris musique : effets réservés aux ambiances musicales. Les deux sélections sont disponibles dans Hasard et dans le mode DJ.": "⭐ Favorites: general effects · 🎵 Music favorites: effects reserved for music moods. Both selections are available in Random and in DJ mode.", "⏮ Précédent": "⏮ Previous", "▶ Lancer": "▶ Play", "Suivant ⏭": "Next ⏭", "En boucle": "Loop", "Stop": "Stop", "💾 Enregistrer l'effet en cours": "💾 Save the current effect", "Durée (secondes)": "Duration (seconds)", "Ajouter l'effet en cours": "Add the current effect", "Même durée pour tous": "Same duration for all", "Appliquer": "Apply", "🔀 Mélanger la liste": "🔀 Shuffle the list", "🎲 Transitions au hasard": "🎲 Random transitions", "💾 Enregistrer la liste": "💾 Save the list", "Mes listes enregistrées": "My saved lists", "Les effets de la liste": "Effects in the list", "Chercher mes guirlandes": "Search for my garlands", "Ajouter": "Add", "Luminosité": "Brightness", "Inverser haut et bas": "Flip top and bottom", "Inverser avant et arrière": "Flip front and back", "Diagnostic": "Diagnostics", "Effets": "Effects", "Hasard": "Random", "Mes effets": "My effects", "Liste": "List", "Guirlandes": "Garlands", "Nom de la liste": "List name", "ou adresse IP": "or IP address", "+ Calque": "+ Layer", "+ Liste": "+ List", "Accélérations sur les basses": "Speed-ups on the bass", "Ambiance : calme ← → dynamique": "Mood: calm ← → lively", "Aucun effet dans cette sélection.": "No effect in this selection.", "Aucune liste enregistrée.": "No saved list.", "Changements de couleurs sur les drops": "Color changes on drops", "Choisis au moins un effet.": "Pick at least one effect.", "Favoris musique": "Music favorites", "Mes favoris": "My favorites", "Flashs généraux sur les basses": "General flashes on the bass", "Luminosité du fond (0 = éteint)": "Background brightness (0 = off)", "Luminosité sur les temps forts": "Brightness on strong beats", "Marche arrière sur les gros drops": "Reverse on big drops", "Mouvement au tempo (à-coups sur chaque temps)": "Movement to the tempo (jerks on every beat)", "Probabilité de scintillement": "Sparkle probability", "Ralentis sur les gros drops": "Slow-motion on big drops", "Rien pour le moment. Dans Effets, touche « Enregistrer ».": "Nothing yet. In Effects, tap \"Save\".", "Scintillements ajoutés": "Added sparkles", "Scintillements dans … des effets": "Sparkles in … of the effects", "Transition quand la liste reboucle": "Transition when the list loops", "Transitions : douces ← → vives": "Transitions: soft ← → sharp", "Vitesse des effets": "Effect speed", "DJ arrêté.": "DJ stopped.", "en attente de musique (ambiance douce)": "waiting for music (soft mood)", "■ Arrêter le mode DJ": "■ Stop DJ mode", "🤖 Lancer le mode DJ": "🤖 Start DJ mode", "★ Favori": "★ Favorite", "☆ Favori": "☆ Favorite", "★ Favoris": "★ Favorites", "🎵 Ajouter aux favoris musique": "🎵 Add to music favorites", "🎵 Retirer des favoris musique": "🎵 Remove from music favorites", "⭐ Mes favoris": "⭐ My favorites", "🎵 Favoris musique": "🎵 Music favorites", "✓ Enregistré dans Mes effets": "✓ Saved in My effects", "Programme arrêté sur le téléphone.": "The program stopped on the phone.", "Le moteur est arrêté. Ferme et rouvre l'appli.": "The engine is stopped. Close and reopen the app.", "intense": "intense", "calme": "calm", "Calme": "Calm", "Dynamique": "Lively", "Spectacle au hasard": "Random show", "Ma liste": "My list", "Ma spirale": "My spiral", "Aide": "Help", "Langue": "Language", "Fermer": "Close", "Que fait cet effet ?": "What does this effect do?", "Appuie sur Chercher mes guirlandes.": "Tap Search for my garlands.", "Aucune guirlande connectée.": "No garland connected.", "Recherche en cours (jusqu'à 20 secondes)...": "Searching (up to 20 seconds)...", "Aucune guirlande trouvée. Vérifie le Wi-Fi.": "No garland found. Check the Wi-Fi.", "Connecte d'abord une guirlande.": "Connect a garland first.", "Réglages importés.": "Settings imported.", "Fréquence des changements d'effet": "How often effects change", "Vitesse": "Speed", "Arc-en-ciel": "Rainbow", "maximum": "maximum", "En cours": "Now playing", "Astuce : pour que l'écran reste allumé pendant la musique, active « Rester allumé » dans les options pour les développeurs d'Android (l'écran reste allumé tant que le téléphone charge), ou utilise une appli du Play Store qui garde l'écran allumé. Détails dans l'aide ❓.": "Tip: to keep the screen on during music, turn on “Stay awake” in Android's developer options (the screen stays on while the phone is charging), or use a Play Store app that keeps the screen on. More details in the help ❓.", "Plages horaires": "Schedule", "Activer les plages horaires": "Enable schedule", "Luminosité de nuit": "Night brightness", "Jour": "Day", "Nuit": "Night", "Éteint": "Off", "+ Ajouter une plage": "+ Add a slot", "à": "to", "Jour : luminosité normale. Nuit : luminosité réduite. Éteint : le sapin reste noir. En dehors des plages, c'est le mode jour. Les plages allument et éteignent le sapin toutes seules.": "Day: normal brightness. Night: reduced brightness. Off: the tree stays dark. Outside any slot, day mode applies. Slots turn the tree on and off by themselves.", "Le micro s'active tout seul avec le mode DJ et s'arrête avec lui.": "The microphone starts automatically with DJ mode and stops with it.", "Sur les basses : flashs généraux et accélérations. Sur les gros drops : ralentis, marche arrière, changements de couleurs et d'effet. Le scintillement ne dépend pas des basses : à 0 % il n'y en a jamais, sinon des salves de points flashy apparaissent au hasard. Sans micro, le DJ reste en ambiance douce.": "On the bass: general flashes and speed-ups. On big drops: slow-motion, reverse, color and effect changes. Sparkles do not depend on the bass: at 0% there are none, otherwise bursts of flashy dots appear at random. Without a microphone, the DJ stays in a soft mood.", "Neige qui s'accumule": "Piling snow", "Sablier liquide": "Liquid hourglass", "Sablier de sable": "Sand hourglass", "Tetris": "Tetris", "Nombre de filets": "Number of streams", "Épaisseur du filet": "Stream thickness", "Taille du sablier": "Hourglass size", "Épaisseur de la neige": "Snow thickness", "Nombre de gouttes": "Number of drops", "Largeur des ondulations": "Ripple width", "Taille des ondulations": "Ripple size", "Vague douce": "Soft wave", "Vers le centre": "Toward the center", "Persiennes": "Blinds", "Rideau qui s'ouvre": "Opening curtain", "Cascade de colonnes": "Column cascade", "Flash coloré": "Color flash", "Bandes alternées": "Alternating bands", "Anneau lumineux": "Glowing ring", "Durée moyenne d'un effet": "Average effect duration", "Jour : luminosité normale. Nuit : luminosité réduite. En dehors des plages, le sapin est éteint. Les plages allument et éteignent le sapin toutes seules.": "Day: normal brightness. Night: reduced brightness. Outside the slots, the tree is off. The slots turn the tree on and off by themselves.", "Thèmes où le DJ pioche (aucun = tous les effets)": "Groups the DJ picks from (none = all effects)", "Mode DJ : garde l'écran du téléphone allumé et l'appli ouverte, sinon la musique n'est plus écoutée et les guirlandes se figent. Lis l'aide (bouton ❓ Aide sur le sapin) ou le README pour les astuces.": "DJ mode: keep the phone screen on and the app open, otherwise the music is no longer heard and the lights freeze. Read the help (❓ Help button on the tree) or the README for tips.", "OK, lancer le mode DJ": "OK, start DJ mode", "Lire l'aide": "Read the help", "Télécommande": "Remote control", "Autoriser la commande depuis un autre appareil du même Wi-Fi": "Allow control from another device on the same Wi-Fi", "Code à 4 chiffres": "4-digit code", "Enregistrer le code": "Save code", "Adresse à ouvrir :": "Address to open:", "Sur l'autre appareil (iPhone, tablette, ordinateur), ouvre l'adresse dans le navigateur et tape le code. Ce téléphone doit rester allumé avec l'appli ouverte. N'active la télécommande que sur un Wi-Fi de confiance.": "On the other device (iPhone, tablet, computer), open the address in the browser and type the code. This phone must stay on with the app open. Only turn on remote control on a Wi-Fi you trust.", "Version": "Version", "Rechercher une mise à jour": "Check for updates", "Vérification en cours…": "Checking…", "Tu as la dernière version.": "You have the latest version.", "Impossible de vérifier (pas de connexion ?).": "Could not check (no connection?).", "Nouvelle version disponible :": "New version available:", "Ouvrir la page de téléchargement": "Open the download page", "secondes": "seconds", "Réduire": "Collapse", "Aperçu": "Preview", "Douceur des scintillements": "Sparkle softness", "Au hasard": "Random", "Balayage": "Sweep", "Vague": "Wave", "Mélangées": "Mixed", "L'une après l'autre": "One after another", "Liste de lecture": "Playlist", "Mode DJ": "DJ mode", "Sans changement": "No change", "Cette plage empiète sur une autre plage.": "This slot overlaps another slot.", "Le début et la fin sont identiques.": "Start and end are the same.", "Durée totale :": "Total duration:", "Code actuel :": "Current code:", "Code enregistré": "Code saved", "Effets et listes": "Effects and lists", "Exporte tes effets et tes listes dans un fichier pour les sauvegarder ou les partager, et importe-les sur un autre téléphone.": "Export your effects and lists to a file to back them up or share them, and import them on another phone.", "Exporter mes favoris": "Export my favorites", "Exporter la liste en cours": "Export the current list", "Exporter mes listes enregistrées": "Export my saved lists", "Importer un fichier": "Import a file", "Import terminé.": "Import done.", "Fichier non reconnu.": "File not recognized.", "Conçue par Claude, une IA, à la demande d'un humain têtu qui voulait un sapin qui clignote mieux que celui des voisins.": "Designed by Claude, an AI, at the request of a stubborn human who wanted a tree that blinks better than the neighbors'.", "Luminosité de l'effet": "Effect brightness", "Écoulement": "Flow", "Filet": "Stream", "Gouttes": "Drops", "Épaisseur du filet ou des gouttes": "Stream thickness or drop size", "Couleur fixe": "Solid color", "Fondu entre les couleurs": "Blend between colors", "Respiration (0 = parfaitement fixe)": "Breathing (0 = perfectly still)", "Allumer automatiquement au démarrage": "Turn on automatically at startup", "Au lancement de l'appli, le sapin se rallume tout seul avec ce qui jouait avant (liste ou mode DJ). Si les horaires sont activés, ce sont eux qui décident.": "When the app starts, the tree turns back on by itself with what was playing before (list or DJ mode). If the schedule is on, it decides instead.", "Sauvegarde complète": "Full backup", "Un seul fichier avec tes effets, favoris, listes, horaires, réglages du DJ et guirlandes, pour changer de téléphone ou tout retrouver après une réinstallation. Le code de la télécommande n'y est pas.": "One single file with your effects, favorites, lists, schedule, DJ settings and garlands, to switch phones or get everything back after a reinstall. The remote control code is not included.", "Sauvegarder tout": "Back up everything", "Restaurer une sauvegarde": "Restore a backup", "Ça remplace tout : touche encore pour confirmer": "This replaces everything: tap again to confirm", "Sauvegarde restaurée.": "Backup restored.", "Fichier de sauvegarde non reconnu.": "Backup file not recognized.", "Générateur de GIF": "GIF generator", "Crée un GIF animé à envoyer dans l'appli Twinkly.": "Create an animated GIF to send to the Twinkly app.", "Ouvrir le générateur de GIF": "Open the GIF generator", "Lun": "Mon", "Mar": "Tue", "Mer": "Wed", "Jeu": "Thu", "Ven": "Fri", "Sam": "Sat", "Dim": "Sun", "Dupliquer": "Duplicate", "Du centre vers les côtés": "From the center outwards", "Des côtés vers le centre": "From the sides to the center", "De haut en bas": "Top to bottom", "De bas en haut": "Bottom to top", "De gauche à droite": "Left to right", "De droite à gauche": "Right to left", "Ambiance rapide": "Quick mood", "Touche une ambiance : le sapin s'allume et la lumière tourne en boucle pendant des heures.": "Tap a mood: the tree turns on and the lights play in a loop for hours.", "Passer": "Skip", "Nouvel An": "New Year", "Halloween": "Halloween", "Fête": "Party", "Aléatoire": "Random", "Le mode DJ écoute la musique avec le micro du téléphone. Règle la sensibilité :": "DJ mode listens to the music with the phone's microphone. Set the sensitivity:", "Bienvenue dans Sapin Studio": "Welcome to Sapin Studio", "Je cherche tes guirlandes sur le réseau. Ce téléphone doit être connecté au même Wi-Fi que les guirlandes.": "I'm looking for your garlands on the network. This phone must be connected to the same Wi-Fi as the garlands.", "Attention : les effets de lumière (éclairs, stroboscope, clignotements rapides) peuvent gêner les personnes sensibles aux lumières clignotantes ou sujettes à l'épilepsie photosensible.": "Warning: light effects (lightning, strobe, fast blinking) can affect people who are sensitive to flashing lights or prone to photosensitive epilepsy.", "J'ai compris, on commence": "Understood, let's start", "Les effets de la famille Musique réagissent au son : ils utilisent le micro du téléphone. Autorise le micro quand il le demande, et laisse l'écran du téléphone allumé pendant que ça joue : si l'écran s'éteint, le micro s'arrête et ces effets ne bougent plus.": "Effects in the Music family react to sound: they use the phone's microphone. Allow the microphone when asked, and keep the phone screen on while it plays: if the screen turns off, the microphone stops and these effects stop moving.", "Journal de l'appli": "App log", "Les arrêts inattendus de l'appli et les pertes de connexion avec les guirlandes, pour comprendre ce qui s'est passé.": "Unexpected stops of the app and lost connections with the garlands, to understand what happened.", "Exporter": "Export", "Vider": "Clear", "Touche encore pour vider": "Tap again to clear", "Aucun événement pour l'instant.": "No events yet.", "Rechercher automatiquement les mises à jour": "Check for updates automatically", "Au lancement, au plus une fois par jour, l'appli lit sur GitHub le numéro de la dernière version. Rien n'est envoyé de toi. C'est la seule connexion à internet de l'appli.": "At launch, at most once a day, the app reads the latest version number on GitHub. Nothing about you is sent. This is the app's only internet connection.", "Au lancement, au plus une fois par jour, l'appli lit sur GitHub le numéro de la dernière version. Rien n'est envoyé de toi. Tu peux le décocher ici ou plus tard dans l'onglet Guirlandes.": "At launch, at most once a day, the app reads the latest version number on GitHub. Nothing about you is sent. You can untick it here or later in the Garlands tab.", "Télécharger": "Download", "Eau qui remplit": "Filling water", "Les plages horaires restent prioritaires : l'ambiance joue pendant une plage et s'arrête à la fin.": "Schedules take priority: the mood plays during a slot and stops when it ends.", "Images par seconde envoyées": "Frames per second sent", "Connexion": "Connection", "Automatismes": "Automation", "Sauvegardes": "Backups", "Outils et version": "Tools and version", "Scintillements dans": "Twinkles in", "des effets": "of effects", "Luminosité globale": "Global brightness", "La luminosité de nuit ne sert qu'avec les plages horaires (mode Nuit).": "Night brightness only applies with schedules (Night mode).", "Tester la fluidité (10 s)": "Test smoothness (10 s)", "Largeur des comètes": "Comet width", "Largeur de l'ondulation": "Ripple width", "Taille de l'explosion": "Explosion size", "Spéciaux": "Specials", "auto": "auto", "Mesure approximative.": "Approximate measurement.", "Allume d'abord le sapin, puis relance le test.": "Turn the tree on first, then run the test again.", "Mesure en cours :": "Measuring:", "Le téléphone et le réseau montrent tous les deux des à-coups.": "Both the phone and the network show hiccups.", "Le problème vient plutôt du téléphone : il envoie les images de façon irrégulière.": "The problem seems to come from the phone: it sends frames irregularly.", "Le problème vient plutôt du réseau : les guirlandes répondent mal ou lentement.": "The problem seems to come from the network: the garlands answer badly or slowly.", "Tout va bien : l'envoi est régulier.": "All good: sending is steady.", "Plus longue pause :": "Longest pause:", "cadence :": "rate:", "images par seconde (objectif": "frames per second (target", "réponse des guirlandes :": "garland response:", "aucune": "none", "erreurs réseau :": "network errors:", "15 par défaut, ce que les guirlandes annoncent en général. Plus haut, tu n'y gagnes souvent rien et le téléphone travaille plus ; plus bas, les mouvements rapides deviennent moins fluides. Si le sapin saccade, essaie plusieurs valeurs.": "15 by default, which is what the garlands usually announce. Higher usually gains nothing and makes the phone work harder; lower makes fast movements less smooth. If the tree stutters, try several values.", "Compte à rebours automatique le 31 décembre": "Automatic countdown on December 31", "Le 31 décembre à 23 h 59 min 50 s, le sapin affiche 10, 9, 8… et finit sur le feu d'artifice à minuit pile, même s'il était éteint. Ensuite il reprend comme avant. L'appli doit rester ouverte.": "On December 31 at 11:59:50 pm, the tree shows 10, 9, 8… and ends on the fireworks at exactly midnight, even if it was off. Then it goes back to what it was doing. The app must stay open.", "Effet précédent": "Previous effect", "Effet suivant": "Next effect", "Éteindre dans": "Turn off in", "Lancer": "Start", "Annuler": "Cancel", "Extinction dans": "Turning off in", "Télécommande avec cette application": "Use this app as a remote control", "À cocher sur le téléphone qui sert de télécommande, pas sur celui qui pilote le sapin. L'appli ne lance plus le moteur : elle ouvre la télécommande de l'autre téléphone (adresse et code visibles dans le bloc Télécommande de celui-ci), et les boutons de la notification pilotent ce même téléphone.": "Tick this on the phone that acts as the remote, not on the one driving the tree. The app no longer runs the engine: it opens the other phone's remote control (address and code are shown in that phone's Remote control block), and the notification buttons control that same phone.", "Adresse, ex. http://192.168.1.20:8170": "Address, e.g. http://192.168.1.20:8170", "Utiliser": "Use", "Disponible seulement dans l'appli Android.": "Only available in the Android app.", "Écris l'adresse et le code à 4 chiffres.": "Enter the address and the 4-digit code.", "Du centre vers le haut et le bas": "From the center to top and bottom", "Du haut et du bas vers le centre": "From top and bottom to the center"}, "it": {"Bandes de couleurs": "Fasce di colori", "Spirale": "Spirale", "Phare tournant": "Faro rotante", "Anneaux du centre": "Anelli dal centro", "Vague qui remplit": "Onda che riempie", "Grosse vague": "Grande onda", "Dégradé qui défile": "Sfumatura scorrevole", "Respiration": "Respiro", "Rideau de scène": "Sipario", "Guirlandes empilées": "Luci impilate", "Plasma": "Plasma", "Scintillements": "Scintillii", "Cascade scintillante": "Cascata scintillante", "Neige": "Neve", "Congère de neige": "Cumulo di neve", "Illumination du sapin": "Illuminazione dell'albero", "Bougies": "Candele", "Feu": "Fuoco", "Feux d'artifice": "Fuochi d'artificio", "Compte à rebours": "Conto alla rovescia", "Poussière de fée": "Polvere di fata", "Lucioles": "Lucciole", "Tornade enchantée": "Tornado incantato", "Double hélice": "Doppia elica", "Comètes magiques": "Comete magiche", "Papillon": "Farfalla", "Vitrail": "Vetrata", "Lampe à lave": "Lampada di lava", "Onde de choc": "Onda d'urto", "Aurore boréale": "Aurora boreale", "Galaxie": "Galassia", "Kaléidoscope": "Caleidoscopio", "Éclairs": "Fulmini", "Pluie de météores": "Pioggia di meteore", "Bulle voyageuse": "Bolla viaggiatrice", "Bulles qui éclatent": "Bolle che scoppiano", "Cœurs qui montent": "Cuori che salgono", "Cœur battant": "Cuore pulsante", "Citrouilles": "Zucche", "Chauves-souris": "Pipistrelli", "Fantômes": "Fantasmi", "Feuilles d'automne": "Foglie d'autunno", "Confettis": "Coriandoli", "Ballons": "Palloncini", "Gâteau d'anniversaire": "Torta di compleanno", "Fusées de fête": "Razzi di festa", "Boule disco": "Palla da discoteca", "Égaliseur": "Equalizzatore", "Ola du stade": "Ola da stadio", "Océan": "Oceano", "Fleurs qui éclosent": "Fiori che sbocciano", "Sucre d'orge": "Bastoncino di zucchero", "Cadeaux": "Regali", "Lames tournantes": "Lame rotanti", "Gyroscope fou": "Giroscopio impazzito", "Damier 3D": "Scacchiera 3D", "Culbuto": "Re-bello", "Balles rebondissantes": "Palline che rimbalzano", "Tremblement de terre": "Terremoto", "Machine à laver": "Lavatrice", "Big bang": "Big bang", "Trou noir": "Buco nero", "Glitch": "Glitch", "Ascenseurs fous": "Ascensori impazziti", "Gelée tremblotante": "Gelatina tremolante", "Laser éventail": "Laser a ventaglio", "Laser balayage": "Laser a scansione", "Lasers croisés": "Laser incrociati", "Laser show": "Spettacolo laser", "Pluie de lasers": "Pioggia di laser", "Projecteurs": "Fari", "Basses": "Bassi", "Bandes en sens inverse": "Fasce in senso opposto", "Spirales contraires": "Spirali opposte", "Petits serpents": "Serpentelli", "Pluie numérique": "Pioggia digitale", "Ping-pong de lumière": "Ping-pong di luce", "Boule à facettes": "Palla a specchi", "Stroboscope": "Stroboscopio", "Tunnel de lumière": "Tunnel di luce", "Spectre musical": "Spettro musicale", "Pulsations": "Pulsazioni", "Flash au rythme": "Flash a tempo", "Niveau de volume": "Livello del volume", "Formes": "Forme", "Noël": "Natale", "Magie": "Magia", "Fêtes & saisons": "Feste e stagioni", "Déjantés 3D": "Folli 3D", "Boîte de nuit": "Discoteca", "Musique": "Musica", "Bas vers haut": "Dal basso verso l'alto", "Haut vers bas": "Dall'alto verso il basso", "Gauche vers droite": "Da sinistra a destra", "Droite vers gauche": "Da destra a sinistra", "Arrière vers avant": "Da dietro in avanti", "Avant vers arrière": "Da davanti all'indietro", "Diagonale": "Diagonale", "Du centre vers l'extérieur": "Dal centro verso l'esterno", "Autour du sapin": "Intorno all'albero", "Fondu": "Dissolvenza", "Balayage vers le haut": "Scansione verso l'alto", "Balayage vers le bas": "Scansione verso il basso", "Balayage gauche-droite": "Scansione sinistra-destra", "Balayage arrière-avant": "Scansione dietro-davanti", "Spirale magique": "Spirale magica", "Depuis le centre": "Dal centro", "Étincelles magiques": "Scintille magiche", "Passage par le noir": "Passaggio per il nero", "Éclair blanc": "Lampo bianco", "Pixels aléatoires": "Pixel casuali", "Aucune": "Nessuna", "En bas": "In basso", "Au centre": "Al centro", "En haut": "In alto", "À gauche": "A sinistra", "À droite": "A destra", "En bas et en haut": "In basso e in alto", "Les deux coins du bas": "I due angoli in basso", "Ajouter la lumière": "Somma la luce", "Poser par-dessus": "Sovrapponi", "Luminosité au rythme": "Luminosità a tempo", "Vitesse selon le volume": "Velocità secondo il volume", "Luminosité et vitesse": "Luminosità e velocità", "Anneaux à chaque temps fort": "Anelli a ogni battuta forte", "Calme la torsion": "Calma la torsione", "Densité des boules": "Densità delle sfere", "Douceur du bord": "Morbidezza del bordo", "Durée de chaque éclair": "Durata di ogni fulmine", "Envergure": "Apertura", "Faisceaux par source": "Fasci per sorgente", "Fondu entre les bandes": "Dissolvenza tra le fasce", "Force des secousses": "Forza delle scosse", "Hauteur de la lumière": "Altezza della luce", "Hauteur des colonnes": "Altezza delle colonne", "Hauteur des flammes": "Altezza delle fiamme", "Hauteur du rideau": "Altezza del sipario", "Hauteur maximale": "Altezza massima", "Largeur de la ola": "Larghezza dell'ola", "Largeur de la vague": "Larghezza dell'onda", "Largeur des anneaux (100 = collés)": "Larghezza degli anelli (100 = affiancati)", "Largeur des bandes (100 = collées)": "Larghezza delle fasce (100 = affiancate)", "Largeur des bras": "Larghezza dei bracci", "Largeur des couleurs": "Larghezza dei colori", "Largeur des faisceaux": "Larghezza dei fasci", "Largeur des faisceaux (100 = collés)": "Larghezza dei fasci (100 = affiancati)", "Largeur des flammes": "Larghezza delle fiamme", "Largeur des pixels": "Larghezza dei pixel", "Largeurs qui changent au hasard": "Larghezze che cambiano a caso", "Longueur de la cascade": "Lunghezza della cascata", "Longueur de la traîne": "Lunghezza della scia", "Longueur de la traînée": "Lunghezza della scia", "Longueur des serpents": "Lunghezza dei serpenti", "Longueur des traits": "Lunghezza dei tratti", "Longueur des traînées": "Lunghezza delle scie", "Nombre d'anneaux": "Numero di anelli", "Nombre d'explosions": "Numero di esplosioni", "Nombre d'étages": "Numero di piani", "Nombre de balles": "Numero di palline", "Nombre de ballons": "Numero di palloncini", "Nombre de bandes": "Numero di fasce", "Nombre de bougies": "Numero di candele", "Nombre de branches": "Numero di rami", "Nombre de bras": "Numero di bracci", "Nombre de bulles": "Numero di bolle", "Nombre de cadeaux": "Numero di regali", "Nombre de cercles": "Numero di cerchi", "Nombre de chauves-souris": "Numero di pipistrelli", "Nombre de citrouilles": "Numero di zucche", "Nombre de colonnes": "Numero di colonne", "Nombre de comètes": "Numero di comete", "Nombre de couleurs en rond": "Numero di colori in cerchio", "Nombre de couloirs": "Numero di corsie", "Nombre de cœurs": "Numero di cuori", "Nombre de disques": "Numero di dischi", "Nombre de faisceaux": "Numero di fasci", "Nombre de fantômes": "Numero di fantasmi", "Nombre de feuilles": "Numero di foglie", "Nombre de fleurs": "Numero di fiori", "Nombre de flocons": "Numero di fiocchi", "Nombre de fusées": "Numero di razzi", "Nombre de fées": "Numero di fate", "Nombre de lames": "Numero di lame", "Nombre de lucioles": "Numero di lucciole", "Nombre de morceaux": "Numero di pezzi", "Nombre de météores": "Numero di meteore", "Nombre de projecteurs": "Numero di fari", "Nombre de quartiers": "Numero di spicchi", "Nombre de serpents": "Numero di serpenti", "Nombre de torsades": "Numero di torsioni", "Nombre de tours": "Numero di giri", "Nombre de tranches": "Numero di fette", "Part de facettes allumées": "Quota di sfaccettature accese", "Profondeur (100 = jusqu'au noir)": "Profondità (100 = fino al nero)", "Quantité d'éclats": "Quantità di scintille", "Quantité d'étoiles": "Quantità di stelle", "Quantité de confettis": "Quantità di coriandoli", "Quantité de traits": "Quantità di tratti", "Rythme des éclairs": "Ritmo dei fulmini", "Scintillement des boules": "Scintillio delle sfere", "Taille de la bulle": "Dimensione della bolla", "Taille de la galaxie": "Dimensione della galassia", "Taille des ailes": "Dimensione delle ali", "Taille des balles": "Dimensione delle palline", "Taille des ballons": "Dimensione dei palloncini", "Taille des boules": "Dimensione delle sfere", "Taille des bulles": "Dimensione delle bolle", "Taille des cadeaux": "Dimensione dei regali", "Taille des cases": "Dimensione delle caselle", "Taille des chiffres": "Dimensione delle cifre", "Taille des citrouilles": "Dimensione delle zucche", "Taille des confettis": "Dimensione dei coriandoli", "Taille des couches": "Dimensione degli strati", "Taille des cœurs": "Dimensione dei cuori", "Taille des explosions": "Dimensione delle esplosioni", "Taille des facettes": "Dimensione delle sfaccettature", "Taille des fantômes": "Dimensione dei fantasmi", "Taille des feuilles": "Dimensione delle foglie", "Taille des flammes": "Dimensione delle fiamme", "Taille des fleurs": "Dimensione dei fiori", "Taille des flocons": "Dimensione dei fiocchi", "Taille des gerbes": "Dimensione dei getti", "Taille des lucioles": "Dimensione delle lucciole", "Taille des motifs": "Dimensione dei motivi", "Taille des météores": "Dimensione delle meteore", "Taille des points": "Dimensione dei punti", "Taille des ronds": "Dimensione dei cerchietti", "Taille des taches": "Dimensione delle macchie", "Taille des vagues": "Dimensione delle onde", "Taille des zones qui flashent": "Dimensione delle zone che lampeggiano", "Taille des étoiles": "Dimensione delle stelle", "Taille du cœur": "Dimensione del cuore", "Taille du gâteau": "Dimensione della torta", "Torsion": "Torsione", "Écart des spirales": "Distanza delle spirali", "Écart entre les bandes": "Distanza tra le fasce", "Écart entre les tours": "Distanza tra i giri", "Épaisseur de l'onde": "Spessore dell'onda", "Épaisseur de l'éclair": "Spessore del fulmine", "Épaisseur des anneaux": "Spessore degli anelli", "Épaisseur des brins": "Spessore dei fili", "Épaisseur des cercles": "Spessore dei cerchi", "Épaisseur des disques": "Spessore dei dischi", "Épaisseur des joints noirs": "Spessore delle fughe nere", "Épaisseur des lames": "Spessore delle lame", "Épaisseur des ondes": "Spessore delle onde", "Allumer sur le sapin": "Accendi sull'albero", "● Allumé sur le sapin (toucher pour arrêter)": "● Acceso sull'albero (tocca per fermare)", "Calques (effets superposés)": "Livelli (effetti sovrapposti)", "Mélange": "Mescolanza", "Retirer": "Rimuovi", "Effet": "Effetto", "Couleurs": "Colori", "Autre": "Altro", "Supprimer": "Elimina", "Supprimer cette couleur": "Elimina questo colore", "Couleur sur mesure": "Colore personalizzato", "Plus ou moins de blanc": "Più o meno bianco", "Tout en arc-en-ciel": "Tutto arcobaleno", "Réglages": "Impostazioni", "🎲 Aléatoire pour cet effet": "🎲 Casuale per questo effetto", "Point de départ": "Punto di partenza", "Orientation": "Orientamento", "Fond (derrière l'effet)": "Sfondo (dietro l'effetto)", "Couleur des scintillements": "Colore delle scintille", "Garder cet effet": "Tieni questo effetto", "⭐ Enregistrer": "⭐ Salva", "Effets où le hasard pioche": "Effetti tra cui sceglie il caso", "Tous": "Tutti", "Aucun": "Nessuno", "Choisir effet par effet": "Scegli effetto per effetto", "Style": "Stile", "Calques par effet": "Livelli per effetto", "🎲 Un effet au hasard": "🎲 Un effetto a caso", "⭐ Enregistrer l'effet affiché": "⭐ Salva l'effetto mostrato", "Créer un spectacle au hasard": "Crea uno spettacolo a caso", "Nombre d'effets": "Numero di effetti", "Durées automatiques": "Durate automatiche", "Secondes par effet": "Secondi per effetto", "Créer et lancer": "Crea e avvia", "Remplace la liste de lecture actuelle. Avec des thèmes, la durée de chaque effet varie autour de la valeur choisie.": "Sostituisce la playlist attuale. Con i temi, la durata di ogni effetto varia attorno al valore scelto.", "💾 Enregistrer ce spectacle": "💾 Salva questo spettacolo", "Mode DJ automatique": "Modalità DJ automatica", "Thèmes où le DJ pioche (aucun = tous les effets) :": "Temi tra cui sceglie il DJ (nessuno = tutti gli effetti):", "Le sapin écoute la musique": "L'albero ascolta la musica", "🎤 Écouter la musique": "🎤 Ascolta la musica", "■ Arrêter l’écoute": "■ Interrompi l'ascolto", "Le téléphone écoute avec son micro : pose-le près de l'enceinte. Garde cette page ouverte et l'écran allumé. Les effets de la famille « Musique » suivent le rythme ; sans micro ils jouent un rythme d'exemple.": "Il telefono ascolta con il microfono: mettilo vicino alla cassa. Tieni aperta questa pagina e lo schermo acceso. Gli effetti della famiglia «Musica» seguono il ritmo; senza microfono suonano un ritmo di esempio.", "Sensibilité": "Sensibilità", "Tous les effets": "Tutti gli effetti", "« Tous les effets » : la lumière et/ou la vitesse de n'importe quel effet suit la musique.": "«Tutti gli effetti»: la luce e/o la velocità di qualsiasi effetto segue la musica.", "Mes effets enregistrés": "I miei effetti salvati", "⭐ Favoris : effets généraux · 🎵 Favoris musique : effets réservés aux ambiances musicales. Les deux sélections sont disponibles dans Hasard et dans le mode DJ.": "⭐ Preferiti: effetti generali · 🎵 Preferiti musica: effetti riservati alle atmosfere musicali. Entrambe le selezioni sono disponibili in Caso e nella modalità DJ.", "⏮ Précédent": "⏮ Precedente", "▶ Lancer": "▶ Avvia", "Suivant ⏭": "Successivo ⏭", "En boucle": "In ripetizione", "Stop": "Stop", "💾 Enregistrer l'effet en cours": "💾 Salva l'effetto in corso", "Durée (secondes)": "Durata (secondi)", "Ajouter l'effet en cours": "Aggiungi l'effetto in corso", "Même durée pour tous": "Stessa durata per tutti", "Appliquer": "Applica", "🔀 Mélanger la liste": "🔀 Mescola la lista", "🎲 Transitions au hasard": "🎲 Transizioni casuali", "💾 Enregistrer la liste": "💾 Salva la lista", "Mes listes enregistrées": "Le mie liste salvate", "Les effets de la liste": "Gli effetti della lista", "Chercher mes guirlandes": "Cerca le mie luci", "Ajouter": "Aggiungi", "Luminosité": "Luminosità", "Inverser haut et bas": "Inverti alto e basso", "Inverser avant et arrière": "Inverti davanti e dietro", "Diagnostic": "Diagnostica", "Effets": "Effetti", "Hasard": "Caso", "Mes effets": "I miei effetti", "Liste": "Lista", "Guirlandes": "Luci", "Nom de la liste": "Nome della lista", "ou adresse IP": "o indirizzo IP", "+ Calque": "+ Livello", "+ Liste": "+ Lista", "Accélérations sur les basses": "Accelerazioni sui bassi", "Ambiance : calme ← → dynamique": "Atmosfera: calma ← → dinamica", "Aucun effet dans cette sélection.": "Nessun effetto in questa selezione.", "Aucune liste enregistrée.": "Nessuna lista salvata.", "Changements de couleurs sur les drops": "Cambi di colore sui drop", "Choisis au moins un effet.": "Scegli almeno un effetto.", "Favoris musique": "Preferiti musica", "Mes favoris": "I miei preferiti", "Flashs généraux sur les basses": "Flash generali sui bassi", "Luminosité du fond (0 = éteint)": "Luminosità dello sfondo (0 = spento)", "Luminosité sur les temps forts": "Luminosità sulle battute forti", "Marche arrière sur les gros drops": "Marcia indietro sui grandi drop", "Mouvement au tempo (à-coups sur chaque temps)": "Movimento a tempo (scatti a ogni battuta)", "Probabilité de scintillement": "Probabilità di scintillio", "Ralentis sur les gros drops": "Rallentamenti sui grandi drop", "Rien pour le moment. Dans Effets, touche « Enregistrer ».": "Ancora niente. In Effetti, tocca «Salva».", "Scintillements ajoutés": "Scintille aggiunte", "Scintillements dans … des effets": "Scintille nel … degli effetti", "Transition quand la liste reboucle": "Transizione quando la lista ricomincia", "Transitions : douces ← → vives": "Transizioni: morbide ← → vivaci", "Vitesse des effets": "Velocità degli effetti", "DJ arrêté.": "DJ fermato.", "en attente de musique (ambiance douce)": "in attesa di musica (atmosfera soft)", "■ Arrêter le mode DJ": "■ Ferma la modalità DJ", "🤖 Lancer le mode DJ": "🤖 Avvia la modalità DJ", "★ Favori": "★ Preferito", "☆ Favori": "☆ Preferito", "★ Favoris": "★ Preferiti", "🎵 Ajouter aux favoris musique": "🎵 Aggiungi ai preferiti musica", "🎵 Retirer des favoris musique": "🎵 Rimuovi dai preferiti musica", "⭐ Mes favoris": "⭐ I miei preferiti", "🎵 Favoris musique": "🎵 Preferiti musica", "✓ Enregistré dans Mes effets": "✓ Salvato in I miei effetti", "Programme arrêté sur le téléphone.": "Il programma si è fermato sul telefono.", "Le moteur est arrêté. Ferme et rouvre l'appli.": "Il motore è fermo. Chiudi e riapri l'app.", "intense": "intensa", "calme": "calma", "Calme": "Calmo", "Dynamique": "Dinamico", "Spectacle au hasard": "Spettacolo a caso", "Ma liste": "La mia lista", "Ma spirale": "La mia spirale", "Aide": "Aiuto", "Langue": "Lingua", "Fermer": "Chiudi", "Que fait cet effet ?": "Cosa fa questo effetto?", "Appuie sur Chercher mes guirlandes.": "Tocca Cerca le mie luci.", "Aucune guirlande connectée.": "Nessuna luce collegata.", "Recherche en cours (jusqu'à 20 secondes)...": "Ricerca in corso (fino a 20 secondi)...", "Aucune guirlande trouvée. Vérifie le Wi-Fi.": "Nessuna luce trovata. Controlla il Wi-Fi.", "Connecte d'abord une guirlande.": "Collega prima una luce.", "Arc-en-ciel": "Arcobaleno", "Vitesse": "Velocità", "Fréquence des changements d'effet": "Frequenza dei cambi di effetto", "maximum": "massimo", "En cours": "In corso", "Astuce : pour que l'écran reste allumé pendant la musique, active « Rester allumé » dans les options pour les développeurs d'Android (l'écran reste allumé tant que le téléphone charge), ou utilise une appli du Play Store qui garde l'écran allumé. Détails dans l'aide ❓.": "Consiglio: per tenere lo schermo acceso durante la musica, attiva «Resta attivo» nelle opzioni sviluppatore di Android (lo schermo resta acceso mentre il telefono è in carica) oppure usa un'app del Play Store che tiene lo schermo acceso. Dettagli nella guida ❓.", "Plages horaires": "Fasce orarie", "Activer les plages horaires": "Attiva le fasce orarie", "Luminosité de nuit": "Luminosità notturna", "Jour": "Giorno", "Nuit": "Notte", "Éteint": "Spento", "+ Ajouter une plage": "+ Aggiungi una fascia", "à": "alle", "Jour : luminosité normale. Nuit : luminosité réduite. Éteint : le sapin reste noir. En dehors des plages, c'est le mode jour. Les plages allument et éteignent le sapin toutes seules.": "Giorno: luminosità normale. Notte: luminosità ridotta. Spento: l'albero resta buio. Fuori da ogni fascia vale la modalità giorno. Le fasce accendono e spengono l'albero da sole.", "Le micro s'active tout seul avec le mode DJ et s'arrête avec lui.": "Il microfono si attiva da solo con la modalità DJ e si ferma con essa.", "Sur les basses : flashs généraux et accélérations. Sur les gros drops : ralentis, marche arrière, changements de couleurs et d'effet. Le scintillement ne dépend pas des basses : à 0 % il n'y en a jamais, sinon des salves de points flashy apparaissent au hasard. Sans micro, le DJ reste en ambiance douce.": "Sui bassi: flash generali e accelerazioni. Sui grandi drop: rallentamenti, marcia indietro, cambi di colore e di effetto. Lo scintillio non dipende dai bassi: a 0 % non ce n'è mai, altrimenti compaiono a caso raffiche di punti vistosi. Senza microfono il DJ resta in atmosfera soft.", "Neige qui s'accumule": "Neve che si accumula", "Sablier liquide": "Clessidra liquida", "Sablier de sable": "Clessidra di sabbia", "Tetris": "Tetris", "Nombre de filets": "Numero di filetti", "Épaisseur du filet": "Spessore del filetto", "Taille du sablier": "Dimensione della clessidra", "Épaisseur de la neige": "Spessore della neve", "Nombre de gouttes": "Numero di gocce", "Largeur des ondulations": "Larghezza delle increspature", "Taille des ondulations": "Dimensione delle increspature", "Vague douce": "Onda morbida", "Vers le centre": "Verso il centro", "Persiennes": "Persiane", "Rideau qui s'ouvre": "Sipario che si apre", "Cascade de colonnes": "Cascata di colonne", "Flash coloré": "Flash colorato", "Bandes alternées": "Fasce alternate", "Anneau lumineux": "Anello luminoso", "Durée moyenne d'un effet": "Durata media di un effetto", "Jour : luminosité normale. Nuit : luminosité réduite. En dehors des plages, le sapin est éteint. Les plages allument et éteignent le sapin toutes seules.": "Giorno: luminosità normale. Notte: luminosità ridotta. Fuori dalle fasce l'albero è spento. Le fasce accendono e spengono l'albero da sole.", "Thèmes où le DJ pioche (aucun = tous les effets)": "Temi tra cui sceglie il DJ (nessuno = tutti gli effetti)", "Mode DJ : garde l'écran du téléphone allumé et l'appli ouverte, sinon la musique n'est plus écoutée et les guirlandes se figent. Lis l'aide (bouton ❓ Aide sur le sapin) ou le README pour les astuces.": "Modalità DJ: tieni lo schermo del telefono acceso e l'app aperta, altrimenti la musica non viene più ascoltata e le luci si bloccano. Leggi la guida (pulsante ❓ Aiuto sull'albero) o il README per i consigli.", "OK, lancer le mode DJ": "OK, avvia la modalità DJ", "Lire l'aide": "Leggi la guida", "Télécommande": "Telecomando", "Autoriser la commande depuis un autre appareil du même Wi-Fi": "Consenti il controllo da un altro dispositivo sullo stesso Wi-Fi", "Code à 4 chiffres": "Codice a 4 cifre", "Enregistrer le code": "Salva il codice", "Adresse à ouvrir :": "Indirizzo da aprire:", "Sur l'autre appareil (iPhone, tablette, ordinateur), ouvre l'adresse dans le navigateur et tape le code. Ce téléphone doit rester allumé avec l'appli ouverte. N'active la télécommande que sur un Wi-Fi de confiance.": "Sull'altro dispositivo (iPhone, tablet, computer) apri l'indirizzo nel browser e digita il codice. Questo telefono deve restare acceso con l'app aperta. Attiva il telecomando solo su un Wi-Fi fidato.", "Version": "Versione", "Rechercher une mise à jour": "Cerca aggiornamenti", "Vérification en cours…": "Controllo in corso…", "Tu as la dernière version.": "Hai l'ultima versione.", "Impossible de vérifier (pas de connexion ?).": "Impossibile controllare (nessuna connessione?).", "Nouvelle version disponible :": "Nuova versione disponibile:", "Ouvrir la page de téléchargement": "Apri la pagina di download", "secondes": "secondi", "Réduire": "Riduci", "Aperçu": "Anteprima", "Douceur des scintillements": "Morbidezza degli scintillii", "Au hasard": "Casuale", "Balayage": "Scansione", "Vague": "Onda", "Mélangées": "Mescolati", "L'une après l'autre": "Una dopo l'altra", "Liste de lecture": "Playlist", "Mode DJ": "Modalità DJ", "Sans changement": "Nessuna modifica", "Cette plage empiète sur une autre plage.": "Questa fascia si sovrappone a un'altra.", "Le début et la fin sont identiques.": "Inizio e fine sono uguali.", "Durée totale :": "Durata totale:", "Code actuel :": "Codice attuale:", "Code enregistré": "Codice salvato", "Effets et listes": "Effetti e liste", "Exporte tes effets et tes listes dans un fichier pour les sauvegarder ou les partager, et importe-les sur un autre téléphone.": "Esporta i tuoi effetti e le tue liste in un file per salvarli o condividerli, e importali su un altro telefono.", "Exporter mes favoris": "Esporta i miei preferiti", "Exporter la liste en cours": "Esporta la lista corrente", "Exporter mes listes enregistrées": "Esporta le mie liste salvate", "Importer un fichier": "Importa un file", "Import terminé.": "Importazione completata.", "Fichier non reconnu.": "File non riconosciuto.", "Conçue par Claude, une IA, à la demande d'un humain têtu qui voulait un sapin qui clignote mieux que celui des voisins.": "Creata da Claude, un'IA, su richiesta di un umano testardo che voleva un albero che lampeggiasse meglio di quello dei vicini.", "Luminosité de l'effet": "Luminosità dell'effetto", "Écoulement": "Flusso", "Filet": "Filo", "Gouttes": "Gocce", "Épaisseur du filet ou des gouttes": "Spessore del filo o dimensione delle gocce", "Couleur fixe": "Colore fisso", "Fondu entre les couleurs": "Sfumatura tra i colori", "Respiration (0 = parfaitement fixe)": "Respiro (0 = perfettamente fisso)", "Allumer automatiquement au démarrage": "Accendi automaticamente all'avvio", "Au lancement de l'appli, le sapin se rallume tout seul avec ce qui jouait avant (liste ou mode DJ). Si les horaires sont activés, ce sont eux qui décident.": "All'avvio dell'app l'albero si riaccende da solo con ciò che girava prima (lista o modalità DJ). Se gli orari sono attivi, decidono loro.", "Sauvegarde complète": "Backup completo", "Un seul fichier avec tes effets, favoris, listes, horaires, réglages du DJ et guirlandes, pour changer de téléphone ou tout retrouver après une réinstallation. Le code de la télécommande n'y est pas.": "Un solo file con effetti, preferiti, liste, orari, impostazioni DJ e luci, per cambiare telefono o ritrovare tutto dopo una reinstallazione. Il codice del telecomando non è incluso.", "Sauvegarder tout": "Salva tutto", "Restaurer une sauvegarde": "Ripristina un backup", "Ça remplace tout : touche encore pour confirmer": "Sostituisce tutto: tocca ancora per confermare", "Sauvegarde restaurée.": "Backup ripristinato.", "Fichier de sauvegarde non reconnu.": "File di backup non riconosciuto.", "Générateur de GIF": "Generatore di GIF", "Crée un GIF animé à envoyer dans l'appli Twinkly.": "Crea una GIF animata da inviare all'app Twinkly.", "Ouvrir le générateur de GIF": "Apri il generatore di GIF", "Lun": "Lun", "Mar": "Mar", "Mer": "Mer", "Jeu": "Gio", "Ven": "Ven", "Sam": "Sab", "Dim": "Dom", "Dupliquer": "Duplica", "Du centre vers les côtés": "Dal centro verso i lati", "Des côtés vers le centre": "Dai lati verso il centro", "De haut en bas": "Dall'alto in basso", "De bas en haut": "Dal basso in alto", "De gauche à droite": "Da sinistra a destra", "De droite à gauche": "Da destra a sinistra", "Ambiance rapide": "Atmosfera rapida", "Touche une ambiance : le sapin s'allume et la lumière tourne en boucle pendant des heures.": "Tocca un'atmosfera: l'albero si accende e la luce gira in ciclo per ore.", "Passer": "Salta", "Nouvel An": "Capodanno", "Halloween": "Halloween", "Fête": "Festa", "Aléatoire": "Casuale", "Le mode DJ écoute la musique avec le micro du téléphone. Règle la sensibilité :": "La modalità DJ ascolta la musica con il microfono del telefono. Regola la sensibilità:", "Bienvenue dans Sapin Studio": "Benvenuto in Sapin Studio", "Je cherche tes guirlandes sur le réseau. Ce téléphone doit être connecté au même Wi-Fi que les guirlandes.": "Sto cercando le tue luci in rete. Questo telefono deve essere connesso allo stesso Wi-Fi delle luci.", "Attention : les effets de lumière (éclairs, stroboscope, clignotements rapides) peuvent gêner les personnes sensibles aux lumières clignotantes ou sujettes à l'épilepsie photosensible.": "Attenzione: gli effetti di luce (lampi, stroboscopio, lampeggi rapidi) possono dare fastidio a chi è sensibile alle luci intermittenti o soffre di epilessia fotosensibile.", "J'ai compris, on commence": "Ho capito, iniziamo", "Les effets de la famille Musique réagissent au son : ils utilisent le micro du téléphone. Autorise le micro quand il le demande, et laisse l'écran du téléphone allumé pendant que ça joue : si l'écran s'éteint, le micro s'arrête et ces effets ne bougent plus.": "Gli effetti della famiglia Musica reagiscono al suono: usano il microfono del telefono. Consenti il microfono quando lo chiede e lascia lo schermo acceso mentre suona: se lo schermo si spegne, il microfono si ferma e questi effetti smettono di muoversi.", "Journal de l'appli": "Registro dell'app", "Les arrêts inattendus de l'appli et les pertes de connexion avec les guirlandes, pour comprendre ce qui s'est passé.": "Gli arresti imprevisti dell'app e le perdite di connessione con le luci, per capire cosa è successo.", "Exporter": "Esporta", "Vider": "Svuota", "Touche encore pour vider": "Tocca ancora per svuotare", "Aucun événement pour l'instant.": "Nessun evento per ora.", "Rechercher automatiquement les mises à jour": "Cerca aggiornamenti automaticamente", "Au lancement, au plus une fois par jour, l'appli lit sur GitHub le numéro de la dernière version. Rien n'est envoyé de toi. C'est la seule connexion à internet de l'appli.": "All'avvio, al massimo una volta al giorno, l'app legge su GitHub il numero dell'ultima versione. Non viene inviato nulla di te. È l'unica connessione a internet dell'app.", "Au lancement, au plus une fois par jour, l'appli lit sur GitHub le numéro de la dernière version. Rien n'est envoyé de toi. Tu peux le décocher ici ou plus tard dans l'onglet Guirlandes.": "All'avvio, al massimo una volta al giorno, l'app legge su GitHub il numero dell'ultima versione. Non viene inviato nulla di te. Puoi deselezionarlo qui o più tardi nella scheda Luci.", "Télécharger": "Scarica", "Eau qui remplit": "Acqua che riempie", "Les plages horaires restent prioritaires : l'ambiance joue pendant une plage et s'arrête à la fin.": "Gli orari hanno la priorità: l'atmosfera suona durante una fascia e si ferma alla fine.", "Images par seconde envoyées": "Fotogrammi al secondo inviati", "Connexion": "Connessione", "Automatismes": "Automazioni", "Sauvegardes": "Backup", "Outils et version": "Strumenti e versione", "Scintillements dans": "Scintillii in", "des effets": "degli effetti", "Luminosité globale": "Luminosità globale", "La luminosité de nuit ne sert qu'avec les plages horaires (mode Nuit).": "La luminosità notturna vale solo con le fasce orarie (modalità Notte).", "Tester la fluidité (10 s)": "Testa la fluidità (10 s)", "Largeur des comètes": "Larghezza delle comete", "Largeur de l'ondulation": "Larghezza dell'ondulazione", "Taille de l'explosion": "Dimensione dell'esplosione", "Spéciaux": "Speciali", "auto": "auto", "Mesure approximative.": "Misura approssimativa.", "Allume d'abord le sapin, puis relance le test.": "Accendi prima l'albero, poi ripeti il test.", "Mesure en cours :": "Misurazione in corso:", "Le téléphone et le réseau montrent tous les deux des à-coups.": "Sia il telefono sia la rete mostrano scatti.", "Le problème vient plutôt du téléphone : il envoie les images de façon irrégulière.": "Il problema sembra venire dal telefono: invia i fotogrammi in modo irregolare.", "Le problème vient plutôt du réseau : les guirlandes répondent mal ou lentement.": "Il problema sembra venire dalla rete: le ghirlande rispondono male o lentamente.", "Tout va bien : l'envoi est régulier.": "Tutto bene: l'invio è regolare.", "Plus longue pause :": "Pausa più lunga:", "cadence :": "frequenza:", "images par seconde (objectif": "fotogrammi al secondo (obiettivo", "réponse des guirlandes :": "risposta delle ghirlande:", "aucune": "nessuna", "erreurs réseau :": "errori di rete:", "15 par défaut, ce que les guirlandes annoncent en général. Plus haut, tu n'y gagnes souvent rien et le téléphone travaille plus ; plus bas, les mouvements rapides deviennent moins fluides. Si le sapin saccade, essaie plusieurs valeurs.": "15 di default, ciò che le ghirlande di solito annunciano. Più alto spesso non serve e il telefono lavora di più; più basso, i movimenti veloci sono meno fluidi. Se l'albero scatta, prova più valori.", "Compte à rebours automatique le 31 décembre": "Conto alla rovescia automatico il 31 dicembre", "Le 31 décembre à 23 h 59 min 50 s, le sapin affiche 10, 9, 8… et finit sur le feu d'artifice à minuit pile, même s'il était éteint. Ensuite il reprend comme avant. L'appli doit rester ouverte.": "Il 31 dicembre alle 23:59:50 l'albero mostra 10, 9, 8… e finisce con i fuochi d'artificio a mezzanotte in punto, anche se era spento. Poi torna a ciò che faceva. L'app deve restare aperta.", "Effet précédent": "Effetto precedente", "Effet suivant": "Effetto successivo", "Éteindre dans": "Spegni tra", "Lancer": "Avvia", "Annuler": "Annulla", "Extinction dans": "Spegnimento tra", "Télécommande avec cette application": "Usa questa app come telecomando", "À cocher sur le téléphone qui sert de télécommande, pas sur celui qui pilote le sapin. L'appli ne lance plus le moteur : elle ouvre la télécommande de l'autre téléphone (adresse et code visibles dans le bloc Télécommande de celui-ci), et les boutons de la notification pilotent ce même téléphone.": "Spunta sul telefono che fa da telecomando, non su quello che comanda l'albero. L'app non avvia più il motore: apre il telecomando dell'altro telefono (indirizzo e codice sono nel suo blocco Telecomando), e i pulsanti della notifica comandano lo stesso telefono.", "Adresse, ex. http://192.168.1.20:8170": "Indirizzo, es. http://192.168.1.20:8170", "Utiliser": "Usa", "Disponible seulement dans l'appli Android.": "Disponibile solo nell'app Android.", "Écris l'adresse et le code à 4 chiffres.": "Scrivi l'indirizzo e il codice a 4 cifre.", "Du centre vers le haut et le bas": "Dal centro verso l'alto e il basso", "Du haut et du bas vers le centre": "Dall'alto e dal basso verso il centro"}};
const TT={"schednow": {"en": "It is {1} · current mode: {2}", "es": "Hora: {1} · modo actual: {2}", "de": "Es ist {1} · aktueller Modus: {2}", "pt": "Hora: {1} · modo atual: {2}", "it": "Ora: {1} · modalità attuale: {2}"}, "schedto": {"en": " (until {1})", "es": " (hasta las {1})", "de": " (bis {1})", "pt": " (até {1})", "it": " (fino alle {1})"}, "sel": {"en": "{1} effect(s) selected", "es": "{1} efecto(s) seleccionado(s)", "de": "{1} Effekt(e) ausgewählt", "pt": "{1} efeito(s) selecionado(s)", "it": "{1} effetto/i selezionato/i"}, "selfav": {"en": "{1} effect(s) selected + favorites", "es": "{1} efecto(s) seleccionado(s) + favoritos", "de": "{1} Effekt(e) ausgewählt + Favoriten", "pt": "{1} efeito(s) selecionado(s) + favoritos", "it": "{1} effetto/i selezionato/i + preferiti"}, "trans": {"en": "Transition between {1} and {2}", "es": "Transición entre {1} y {2}", "de": "Übergang zwischen {1} und {2}", "pt": "Transição entre {1} e {2}", "it": "Transizione tra {1} e {2}"}, "gar": {"en": "{1} garland(s) combined: {2} LEDs.", "es": "{1} guirnalda(s) unida(s): {2} LED.", "de": "{1} Lichterkette(n) verbunden: {2} LEDs.", "pt": "{1} pisca-pisca(s) reunido(s): {2} LEDs.", "it": "{1} luce/i unita/e: {2} LED."}, "unreach": {"en": " {1} unreachable.", "es": " {1} inalcanzable(s).", "de": " {1} nicht erreichbar.", "pt": " {1} inacessível(is).", "it": " {1} non raggiungibile/i."}, "unr": {"en": "Garland unreachable: {1}", "es": "Guirnalda inalcanzable: {1}", "de": "Lichterkette nicht erreichbar: {1}", "pt": "Pisca-pisca inacessível: {1}", "it": "Luce non raggiungibile: {1}"}, "conn": {"en": "Cannot connect to {1}: {2}", "es": "No se puede conectar con {1}: {2}", "de": "Verbindung zu {1} nicht möglich: {2}", "pt": "Não foi possível conectar a {1}: {2}", "it": "Impossibile connettersi a {1}: {2}"}, "srch": {"en": "Search failed: {1}", "es": "Búsqueda imposible: {1}", "de": "Suche nicht möglich: {1}", "pt": "Busca impossível: {1}", "it": "Ricerca impossibile: {1}"}, "send": {"en": "Cannot send: {1}", "es": "No se puede enviar: {1}", "de": "Senden nicht möglich: {1}", "pt": "Não foi possível enviar: {1}", "it": "Impossibile inviare: {1}"}, "mic": {"en": "Microphone unavailable: {1}", "es": "Micrófono no disponible: {1}", "de": "Mikrofon nicht verfügbar: {1}", "pt": "Microfone indisponível: {1}", "it": "Microfono non disponibile: {1}"}, "nosave": {"en": "Settings not saved: {1}", "es": "Ajustes no guardados: {1}", "de": "Einstellungen nicht gespeichert: {1}", "pt": "Ajustes não salvos: {1}", "it": "Impostazioni non salvate: {1}"}, "oldset": {"en": "Old settings partly unreadable: {1}", "es": "Ajustes antiguos ilegibles en parte: {1}", "de": "Alte Einstellungen teilweise unlesbar: {1}", "pt": "Ajustes antigos parcialmente ilegíveis: {1}", "it": "Vecchie impostazioni in parte illeggibili: {1}"}, "dj": {"en": "DJ active · {1} · {2}", "es": "DJ activo · {1} · {2}", "de": "DJ aktiv · {1} · {2}", "pt": "DJ ativo · {1} · {2}", "it": "DJ attivo · {1} · {2}"}, "djm": {"en": "music {1} (intensity {2}%{3})", "es": "música {1} (intensidad {2} %{3})", "de": "Musik {1} (Intensität {2} %{3})", "pt": "música {1} (intensidade {2} %{3})", "it": "musica {1} (intensità {2} %{3})"}, "bpm": {"en": ", {1} beats/min", "es": ", {1} pulsaciones/min", "de": ", {1} Beats/min", "pt": ", {1} batidas/min", "it": ", {1} battiti/min"}, "off": {"en": "{1} - offline", "es": "{1} - sin conexión", "de": "{1} - offline", "pt": "{1} - offline", "it": "{1} - offline"}, "unfav": {"en": "{1} Remove “{2}” from favorites", "es": "{1} Quitar «{2}» de favoritos", "de": "{1} „{2}“ aus Favoriten entfernen", "pt": "{1} Remover «{2}» dos favoritos", "it": "{1} Rimuovi «{2}» dai preferiti"}, "fav": {"en": "{1} Make “{2}” a favorite", "es": "{1} Marcar «{2}» como favorito", "de": "{1} „{2}“ zum Favoriten machen", "pt": "{1} Marcar «{2}» como favorito", "it": "{1} Aggiungi «{2}» ai preferiti"}, "perf": {"en": "Frames per second: {1} (target {6}) · compute {2} ms per frame · longest pause {3} ms · pauses over half a second: {4} · network errors: {5}", "es": "Imágenes por segundo: {1} (objetivo {6}) · cálculo {2} ms por imagen · pausa más larga {3} ms · pausas de más de medio segundo: {4} · errores de red: {5}", "de": "Bilder pro Sekunde: {1} (Ziel {6}) · Berechnung {2} ms pro Bild · längste Pause {3} ms · Pausen über einer halben Sekunde: {4} · Netzwerkfehler: {5}", "pt": "Quadros por segundo: {1} (meta {6}) · cálculo {2} ms por quadro · maior pausa {3} ms · pausas de mais de meio segundo: {4} · erros de rede: {5}", "it": "Fotogrammi al secondo: {1} (obiettivo {6}) · calcolo {2} ms per fotogramma · pausa più lunga {3} ms · pause oltre mezzo secondo: {4} · errori di rete: {5}"}, "jlost": {"en": "Garland {1} unreachable: connection lost.", "es": "Guirnalda {1} inalcanzable: conexión perdida.", "de": "Lichterkette {1} nicht erreichbar: Verbindung verloren.", "pt": "Cordão {1} inacessível: conexão perdida.", "it": "Luci {1} non raggiungibili: connessione persa."}, "jback": {"en": "Garland {1} reconnected.", "es": "Guirnalda {1} reconectada.", "de": "Lichterkette {1} wieder verbunden.", "pt": "Cordão {1} reconectado.", "it": "Luci {1} riconnesse."}, "jstart": {"en": "App started (version {1}).", "es": "App iniciada (versión {1}).", "de": "App gestartet (Version {1}).", "pt": "App iniciado (versão {1}).", "it": "App avviata (versione {1})."}, "jstop": {"en": "App closed with the Stop button.", "es": "App cerrada con el botón Detener.", "de": "App mit der Schaltfläche Stopp beendet.", "pt": "App fechado com o botão Parar.", "it": "App chiusa con il pulsante Arresta."}, "jcrash": {"en": "The app stopped around {1} without being closed (killed by Android?).", "es": "La app se detuvo hacia las {1} sin haber sido cerrada (¿cortada por Android?).", "de": "Die App wurde gegen {1} gestoppt, ohne geschlossen worden zu sein (von Android beendet?).", "pt": "O app parou por volta de {1} sem ter sido fechado (encerrado pelo Android?).", "it": "L'app si è fermata verso le {1} senza essere stata chiusa (fermata da Android?)."}, "fpsdecl": {"en": "Frame rate announced by your garlands: {1} frames per second", "es": "Cadencia anunciada por tus guirnaldas: {1} imágenes por segundo", "de": "Von deinen Lichterketten gemeldete Bildrate: {1} Bilder pro Sekunde", "pt": "Cadência anunciada pelas suas guirlandas: {1} quadros por segundo", "it": "Frequenza dichiarata dalle tue ghirlande: {1} fotogrammi al secondo"}, "more": {"en": "Show more ({1} left)", "es": "Mostrar más ({1} restantes)", "de": "Mehr anzeigen ({1} übrig)", "pt": "Mostrar mais ({1} restantes)", "it": "Mostra altri ({1} rimanenti)"}};
const LANGS={fr:'Français',en:'English',es:'Español',de:'Deutsch',pt:'Português (Brasil)',it:'Italiano'};
let lang='fr';
try{lang=localStorage.getItem('sapin_lang')||'';}catch(e){}
if(!LANGS[lang]){const n=(navigator.language||'fr').slice(0,2);lang=LANGS[n]?n:'en';}
function T(k,...a){return TT[k][lang].replace(/\{(\d)\}/g,(_,i)=>a[i-1]===undefined?'':a[i-1]);}
const PAT=[
 [/^(\d+) effet\(s\) sélectionné\(s\)( \+ favoris)?$/,m=>T(m[2]?'selfav':'sel',m[1])],
[/^Il est (\d\d:\d\d) · mode actuel : (Jour|Nuit|Éteint)(?: \(jusqu'à (?:([^\d\s]+) )?(\d\d:\d\d)\))?$/,m=>T('schednow',m[1],trCore(m[2]))+(m[4]?T('schedto',(m[3]?trCore(m[3])+' ':'')+m[4]):'')],
[/^Guirlande (\S+) injoignable : connexion perdue\.$/,m=>T('jlost',m[1])],
[/^Guirlande (\S+) reconnectée\.$/,m=>T('jback',m[1])],
[/^Appli démarrée \(version ([\d.]+)\)\.$/,m=>T('jstart',m[1])],
[/^Appli fermée avec le bouton Arrêter\.$/,m=>T('jstop')],
[/^L'appli s'est arrêtée vers (.+) sans avoir été fermée \(coupée par Android \?\)\.$/,m=>T('jcrash',m[1])],
 [/^Transition entre (\d+) et (\d+)$/,m=>T('trans',m[1],m[2])],
 [/^(\d+) guirlandes? réunies? : (\d+) LED\.(?: (\d+) injoignable\(s\)\.)?$/,m=>T('gar',m[1],m[2])+(m[3]?T('unreach',m[3]):'')],
 [/^Guirlande injoignable : (.*)$/,m=>T('unr',m[1])],
 [/^Connexion impossible à (\S+) : (.*)$/,m=>T('conn',m[1],m[2])],
 [/^Recherche impossible : (.*)$/,m=>T('srch',m[1])],
 [/^Envoi impossible : (.*)$/,m=>T('send',m[1])],
 [/^Micro impossible : (.*)$/,m=>T('mic',m[1])],
 [/^Réglages non enregistrés : (.*)$/,m=>T('nosave',m[1])],
 [/^Anciens réglages en partie illisibles : (.*)$/,m=>T('oldset',m[1])],
 [/^DJ actif · (.*) · ([^·]*)$/,m=>T('dj',djtxt(m[1]),trCore(m[2]))],
 [/^(.*) - hors ligne$/,m=>T('off',m[1])],
 [/^([☆★]) Retirer « (.*) » des favoris$/,m=>T('unfav',m[1],trCore(m[2]))],
 [/^([☆★]) Mettre « (.*) » en favori$/,m=>T('fav',m[1],trCore(m[2]))],
 [/^Images par seconde : ([\d.]+) \(objectif (\d+)\) · calcul ([\d.]+) ms par image · plus longue pause (\d+) ms · pauses de plus d'une demi-seconde : (\d+) · erreurs réseau : (\d+)$/,
  m=>T('perf',m[1],m[3],m[4],m[5],m[6],m[2])],
  [/^Afficher la suite \((\d+) restants\)$/,m=>T('more',m[1])],
 [/^Cadence annoncée par tes guirlandes : (.*) images par seconde$/,m=>T('fpsdecl',m[1])],
];
function djtxt(t){
  const m=t.match(/^musique (intense|calme) \(intensité (\d+) %(?:, (\d+) battements\/min)?\)$/);
  if(m)return T('djm',trCore(m[1]),m[2],m[3]?T('bpm',m[3]):'');
  return trCore(t);
}
function trCore(c){
  const d=TR[lang];
  if(d&&d[c])return d[c];
  for(const [re,fn] of PAT){const m=c.match(re);if(m)return fn(m);}
  if(c.includes(' + ')){
    const parts=c.split(' + '),out=parts.map(trCore);
    if(out.some((p,i)=>p!==parts[i]))return out.join(' + ');}
  let m=c.match(/^(.*?) \((\d+\/\d+)\)$/);
  if(m){const t=trCore(m[1]);if(t!==m[1])return t+' ('+m[2]+')';}
  m=c.match(/^(\d+\. )(.+)$/);
  if(m){const t=trCore(m[2]);if(t!==m[2])return m[1]+t;}
  m=c.match(/^([^\p{L}\p{N}]+)(.+)$/u);
  if(m){const t=trCore(m[2]);if(t!==m[2])return m[1]+t;}
  return c;
}
function tr(str){
  if(lang==='fr')return str;
  const m=str.match(/^(\s*)([\s\S]*?)(\s*)$/),core=m[2].replace(/\s+/g,' ');
  if(!core)return str;
  const out=trCore(core);
  return out===core?str:m[1]+out+m[3];
}
let langBusy=false;
function applyLang(){
  langBusy=true;obs.disconnect();
  $('langbtn').textContent='🌐 '+lang.toUpperCase()+' ▾';
  const w=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT,{
    acceptNode:n=>{const p=n.parentElement;
      return !p||p.closest('script,style,textarea,[data-l]')?
        NodeFilter.FILTER_REJECT:NodeFilter.FILTER_ACCEPT;}});
  let n;
  while((n=w.nextNode())){
    if(n.__out===undefined||n.data!==n.__out)n.__src=n.data;
    const out=lang==='fr'?n.__src:tr(n.__src);
    if(out!==n.data)n.data=out;
    n.__out=n.data;}
  for(const e of document.querySelectorAll('[placeholder],[title]'))
    for(const a of ['placeholder','title']){
      if(!e.hasAttribute(a))continue;
      const k='__'+a;
      if(e[k]===undefined||e.getAttribute(a)!==e[k+'o'])e[k]=e.getAttribute(a);
      const out=lang==='fr'?e[k]:tr(e[k]);
      e.setAttribute(a,out);e[k+'o']=out;}
  document.documentElement.lang=lang==='pt'?'pt-BR':lang;
  for(const d of document.querySelectorAll('[data-l]'))d.hidden=d.dataset.l!==lang;
  obs.observe(document.body,{childList:true,subtree:true,characterData:true});
  langBusy=false;
}
let langQueued=false;
const obs=new MutationObserver(()=>{
  if(langBusy||langQueued)return;
  langQueued=true;requestAnimationFrame(()=>{langQueued=false;applyLang();});});
function setLang(l){
  lang=l;try{localStorage.setItem('sapin_lang',l);}catch(e){}
  $('langmenu').hidden=true;applyLang();}
$('langmenu').replaceChildren(...Object.entries(LANGS).map(([k,name])=>
  el('button',{textContent:name,onclick:()=>setLang(k)})));
$('langbtn').onclick=()=>{
  for(const b of $('langmenu').children)b.className=b.textContent===LANGS[lang]?'on':'';
  $('langmenu').hidden=!$('langmenu').hidden;};
$('helpbtn').onclick=()=>{$('help').hidden=false;$('help').scrollTop=0;applyLang();};
$('helpclose').onclick=$('helpclose2').onclick=()=>{$('help').hidden=true;};
applyLang();

</script></html>
"""


def main():
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    engine = server.engine = Engine()
    engine.check_last_stop()
    for work in (engine.run, engine.keepalive):
        threading.Thread(target=work, daemon=True).start()
    for ip in list(engine.wanted):
        threading.Thread(target=engine.add, args=(ip,), daemon=True).start()
    print("Sapin Studio est lancé.")
    try:  # empêche Android d'endormir le programme (Termux)
        subprocess.run(["termux-wake-lock"], timeout=15, check=True)
        print("Verrou de veille activé.")
    except (OSError, subprocess.SubprocessError):
        print("Verrou de veille non activé : tape termux-wake-lock")
    print("Sur ce téléphone : http://localhost:%d" % PORT)
    for ip in local_ips():
        print("Depuis un autre appareil : http://%s:%d" % (ip, PORT))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        if engine.live:
            engine.set_live(False)


APP_PORT = 8765
APP = None


def start(folder):
    """Appelé par l'application Android."""
    global SAVE, APP, SERVER_PORT
    SERVER_PORT = APP_PORT
    if APP:
        return
    SAVE = os.path.join(folder, "sapin_reglages.json")
    # le téléphone y accède toujours ; les autres appareils seulement si la télécommande est activée
    server = ThreadingHTTPServer(("0.0.0.0", APP_PORT), Handler)
    engine = server.engine = Engine()
    APP = server
    engine.check_last_stop()
    for work in (engine.run, engine.keepalive, server.serve_forever):
        threading.Thread(target=work, daemon=True).start()
    for ip in list(engine.wanted):
        threading.Thread(target=engine.add, args=(ip,), daemon=True).start()


def stop():
    if APP:
        APP.engine.log("Appli fermée avec le bouton Arrêter.")
        APP.engine.beat(True)
        if APP.engine.live:
            APP.engine.set_live(False)



if __name__ == "__main__":
    main()
