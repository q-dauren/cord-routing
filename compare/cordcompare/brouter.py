"""Local BRouter server (setup/start/stop/status) and HTTP client with an on-disk cache."""

from __future__ import annotations

import email.utils
import hashlib
import json
import math
import os
import shutil
import signal
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .config import Config

RELEASE_URL = "https://github.com/abrensch/brouter/releases/download/v{v}/brouter-{v}.zip"
SEGMENTS_URL = "https://brouter.de/brouter/segments4/{name}"
USER_AGENT = "cordcompare/0.1 (route comparison tool)"


# ---------------------------------------------------------------- segments
def segment_name(lon: float, lat: float) -> str:
    """BRouter rd5 segment covering a point: 5x5 degree squares named by their SW corner."""
    x = int(math.floor(lon / 5.0)) * 5
    y = int(math.floor(lat / 5.0)) * 5
    ew = f"E{x}" if x >= 0 else f"W{-x}"
    ns = f"N{y}" if y >= 0 else f"S{-y}"
    return f"{ew}_{ns}.rd5"


def segments_for_bbox(bbox: list[float]) -> list[str]:
    min_lon, min_lat, max_lon, max_lat = bbox
    names = []
    x0, x1 = int(math.floor(min_lon / 5)), int(math.floor((max_lon - 1e-9) / 5))
    y0, y1 = int(math.floor(min_lat / 5)), int(math.floor((max_lat - 1e-9) / 5))
    for x in range(x0, x1 + 1):
        for y in range(y0, y1 + 1):
            names.append(segment_name(x * 5 + 0.5, y * 5 + 0.5))
    return sorted(set(names))


def _http_date(s: str | None) -> str | None:
    if not s:
        return None
    try:
        return email.utils.parsedate_to_datetime(s).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return None


def head_segment(name: str, timeout: float = 30) -> dict:
    req = urllib.request.Request(SEGMENTS_URL.format(name=name), method="HEAD", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return {"last_modified": _http_date(r.headers.get("Last-Modified")),
                "size": int(r.headers.get("Content-Length") or 0), "etag": r.headers.get("ETag")}


@dataclass
class Layout:
    home: Path
    version: str

    @property
    def dist(self) -> Path:
        return self.home / "dist"

    @property
    def jar(self) -> Path:
        return self.dist / f"brouter-{self.version}" / f"brouter-{self.version}-all.jar"

    @property
    def segments(self) -> Path:
        return self.home / "segments4"

    @property
    def profiles(self) -> Path:
        return self.home / "profiles"

    @property
    def custom(self) -> Path:
        return self.home / "customprofiles"

    @property
    def pidfile(self) -> Path:
        return self.home / "server.pid"

    @property
    def logfile(self) -> Path:
        return self.home / "server.log"


def layout(cfg: Config) -> Layout:
    return Layout(Path(cfg["brouter"]["home"]), str(cfg["brouter"]["version"]))


def _download(url: str, dest: Path, log=print) -> dict:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    log(f"  downloading {url}")
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
        shutil.copyfileobj(r, f, 1 << 20)
        headers = dict(r.headers)
    tmp.replace(dest)
    return headers


def setup(cfg: Config, refresh_segments: bool = False, log=print) -> None:
    """Download the BRouter release and the rd5 segments for the region; install the profile."""
    lay = layout(cfg)
    b = cfg["brouter"]
    if not lay.jar.exists():
        zpath = lay.dist / f"brouter-{lay.version}.zip"
        _download(RELEASE_URL.format(v=lay.version), zpath, log)
        with zipfile.ZipFile(zpath) as z:
            for m in z.namelist():  # zip-slip guard
                if m.startswith("/") or ".." in Path(m).parts:
                    raise RuntimeError(f"unsafe path in zip: {m}")
            z.extractall(lay.dist)
        zpath.unlink()
    log(f"jar: {lay.jar}")
    if not lay.jar.exists():
        raise RuntimeError(f"jar not found after extraction: {lay.jar}")

    lay.profiles.mkdir(parents=True, exist_ok=True)
    lay.custom.mkdir(parents=True, exist_ok=True)
    brf = Path(b["brf"]) if b.get("brf") else lay.jar.parent / "profiles2" / f"{b['profile']}.brf"
    lookups = Path(b["lookups"]) if b.get("lookups") else lay.jar.parent / "profiles2" / "lookups.dat"
    shutil.copy2(brf, lay.profiles / f"{b['profile']}.brf")
    shutil.copy2(lookups, lay.profiles / "lookups.dat")
    bundled = lay.jar.parent / "profiles2" / "lookups.dat"
    if bundled.exists() and bundled.read_bytes() != lookups.read_bytes():
        log(f"WARNING: {lookups} differs from lookups.dat bundled with BRouter {lay.version}; "
            "a lookup version mismatch with the rd5 files makes BRouter fail")
    log(f"profile: {lay.profiles / (b['profile'] + '.brf')} (from {brf})")

    lay.segments.mkdir(parents=True, exist_ok=True)
    for name in segments_for_bbox(cfg.bbox):
        dest = lay.segments / name
        meta_path = dest.with_name(name + ".meta.json")
        if dest.exists() and not refresh_segments:
            log(f"segment {name}: present ({_segment_meta(lay, name).get('last_modified')})")
            continue
        h = _download(SEGMENTS_URL.format(name=name), dest, log)
        meta = {"name": name, "url": SEGMENTS_URL.format(name=name),
                "last_modified": _http_date(h.get("Last-Modified")), "etag": h.get("ETag"),
                "size": dest.stat().st_size,
                "downloaded_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        meta_path.write_text(json.dumps(meta, indent=2))
        log(f"segment {name}: {meta['size'] / 1e6:.1f} MB, built {meta['last_modified']}")


def _segment_meta(lay: Layout, name: str) -> dict:
    p = lay.segments / (name + ".meta.json")
    if p.exists():
        return json.loads(p.read_text())
    f = lay.segments / name
    if f.exists():  # copied in by hand: fall back to mtime
        st = f.stat()
        return {"name": name, "size": st.st_size, "last_modified":
                datetime.fromtimestamp(st.st_mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "note": "file mtime (no download metadata)"}
    return {"name": name, "missing": True}


def data_info(cfg: Config) -> dict:
    """What BRouter routes on: segment files and their build dates (≈ OSM data date)."""
    names = segments_for_bbox(cfg.bbox)
    if cfg["brouter"]["mode"] == "public":
        segs = []
        for n in names:
            try:
                segs.append({"name": n, **head_segment(n)})
            except (urllib.error.URLError, OSError) as e:
                segs.append({"name": n, "error": str(e)})
        return {"mode": "public", "url": cfg["brouter"]["public_url"], "segments": segs,
                "note": "public server: segment dates from brouter.de/segments4 (server may lag)"}
    lay = layout(cfg)
    return {"mode": "local", "url": cfg["brouter"]["local_url"], "version": lay.version,
            "segments": [_segment_meta(lay, n) for n in names]}


# ------------------------------------------------------------------ server
def _port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def _pid(lay: Layout) -> int | None:
    try:
        pid = int(lay.pidfile.read_text().strip())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return None


def start(cfg: Config, log=print, wait_s: float = 60) -> None:
    lay = layout(cfg)
    b = cfg["brouter"]
    port = int(b["port"])
    if _port_open(port):
        log(f"port {port} already in use (server running? pid {_pid(lay)})")
        return
    if not lay.jar.exists():
        raise RuntimeError("BRouter is not installed: run `cordcompare brouter setup` first")
    if shutil.which("java") is None:
        raise RuntimeError("java not found (BRouter needs Java 8+; `brew install openjdk`)")
    cmd = ["java", f"-Xmx{b['java_heap']}", f"-Xms{b['java_heap']}", "-Xmn16m",
           "-DmaxRunningTime=300", "-DuseRFCMimeType=false",
           "-cp", str(lay.jar), "btools.server.RouteServer",
           str(lay.segments), str(lay.profiles), str(lay.custom), str(port), str(b["server_threads"]), "127.0.0.1"]
    log("$ " + " ".join(cmd))
    with open(lay.logfile, "ab") as logf:
        p = subprocess.Popen(cmd, stdout=logf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             start_new_session=True)
    lay.pidfile.write_text(str(p.pid))
    t0 = time.time()
    while time.time() - t0 < wait_s:
        if p.poll() is not None:
            raise RuntimeError(f"BRouter exited with {p.returncode}; see {lay.logfile}")
        if _port_open(port):
            log(f"BRouter listening on 127.0.0.1:{port} (pid {p.pid}, log {lay.logfile})")
            return
        time.sleep(0.3)
    raise RuntimeError(f"BRouter did not open port {port} in {wait_s}s; see {lay.logfile}")


def stop(cfg: Config, log=print) -> None:
    lay = layout(cfg)
    pid = _pid(lay)
    if pid is None:
        log("no running server (pid file)")
        return
    os.kill(pid, signal.SIGTERM)
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except OSError:
            break
        time.sleep(0.1)
    lay.pidfile.unlink(missing_ok=True)
    log(f"stopped pid {pid}")


def status(cfg: Config, probe: tuple[list[float], list[float]] | None = None, log=print) -> bool:
    """Port check plus a probe route; prints the parsed metrics."""
    lay = layout(cfg)
    b = cfg["brouter"]
    mode = b["mode"]
    if mode == "local":
        log(f"jar: {lay.jar} ({'ok' if lay.jar.exists() else 'MISSING'})")
        for s in data_info(cfg)["segments"]:
            log(f"segment {s['name']}: " + ("MISSING" if s.get("missing") else
                                              f"{s.get('size', 0) / 1e6:.1f} MB, built {s.get('last_modified')}"))
        up = _port_open(int(b["port"]))
        log(f"server: {'listening' if up else 'NOT running'} on port {b['port']} (pid {_pid(lay)})")
        if not up:
            return False
    if probe is None:
        return True
    client = BRouterClient(cfg, cache_dir=None)
    t0 = time.time()
    res = client.route([probe[0], probe[1]], {})
    dt = time.time() - t0
    if res["status"] != "ok":
        log(f"probe route FAILED: {res['error']}")
        return False
    log(f"probe route ok in {dt:.2f}s: length {res['length_m']:.0f} m, filtered ascend {res['gain_m']:.0f} m, "
        f"time {res['duration_s'] / 60:.0f} min, cost {res['cost']}, {len(res['coords'])} points")
    return True


# ------------------------------------------------------------------ client
def _fmt_value(v) -> str:
    """BRouter's profile:KEY=VALUE only parses numbers: booleans must be sent as 1/0."""
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, str) and v.lower() in ("true", "false"):
        return "1" if v.lower() == "true" else "0"
    return str(v)


def classify_error(text: str) -> str:
    t = text.lower()
    if "not mapped" in t or "no track found at pass=0" in t and "position" in t:
        return "point_too_far"
    if "datafile" in t and "not found" in t:
        return "missing_tiles"
    if "island" in t or "no track found" in t or "no path" in t or "not reachable" in t:
        return "no_route"
    if "killed" in t or "timeout" in t or "operation timed out" in t:
        return "timeout"
    return "error"


DETERMINISTIC_ERRORS = {"point_too_far", "missing_tiles", "no_route"}


class BRouterClient:
    """Thread-safe client. Results are dicts: status, coords [[lon,lat,ele]], length_m, gain_m, ..."""

    def __init__(self, cfg: Config, cache_dir: str | Path | None):
        b = cfg["brouter"]
        self.mode = b["mode"]
        self.base = (b["public_url"] if self.mode == "public" else b["local_url"]).rstrip("/")
        self.profile = b["profile"]
        self.timeout = float(b["timeout_s"])
        self.delay = float(b["public_delay_s"]) if self.mode == "public" else 0.0
        self.cache_dir = Path(cache_dir) / "brouter" if cache_dir else None
        self._lock = threading.Lock()
        self._last = 0.0
        # Cache identity: profile text + data files, so a new .brf or new rd5 invalidates the cache.
        ident = {"mode": self.mode, "profile": self.profile}
        if self.mode == "local":
            lay = layout(cfg)
            brf = lay.profiles / f"{self.profile}.brf"
            ident["brf_sha256"] = hashlib.sha256(brf.read_bytes()).hexdigest() if brf.exists() else None
            ident["version"] = lay.version
            ident["segments"] = [(s["name"], s.get("size"), s.get("last_modified"))
                                 for s in data_info(cfg)["segments"]]
        else:
            ident["url"] = self.base
            ident["week"] = datetime.now(timezone.utc).strftime("%G-W%V")  # public data changes weekly
        self.identity = ident
        self.hits = 0
        self.misses = 0

    def cache_key(self, points: list[list[float]], params: dict) -> str:
        key = {"id": self.identity, "points": [[round(p[0], 7), round(p[1], 7)] for p in points],
               "params": {k: _fmt_value(v) for k, v in sorted(params.items())}}
        return hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()

    def url(self, points: list[list[float]], params: dict) -> str:
        q = [("lonlats", "|".join(f"{p[0]:.7f},{p[1]:.7f}" for p in points)),
             ("profile", self.profile), ("alternativeidx", "0"), ("format", "geojson")]
        q += [(f"profile:{k}", _fmt_value(v)) for k, v in sorted(params.items())]
        return f"{self.base}/brouter?" + urllib.parse.urlencode(q, safe=",|:")

    def route(self, points: list[list[float]], params: dict) -> dict:
        params = {k: v for k, v in params.items() if not k.startswith("cord.")}
        key = self.cache_key(points, params)
        path = self.cache_dir / key[:2] / f"{key}.json" if self.cache_dir else None
        if path and path.exists():
            self.hits += 1
            res = json.loads(path.read_text())
            res["cached"] = True
            return res
        self.misses += 1
        res = self._fetch(points, params)
        if path and (res["status"] == "ok" or res["error"]["code"] in DETERMINISTIC_ERRORS):
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(res))
            tmp.replace(path)
        res["cached"] = False
        return res

    def _throttle(self):
        if not self.delay:
            return
        with self._lock:
            wait = self._last + self.delay - time.time()
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()

    def _fetch(self, points, params) -> dict:
        url = self.url(points, params)
        last_err = None
        for attempt in range(3):
            self._throttle()
            t0 = time.time()
            try:
                req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    body = r.read().decode("utf-8", "replace")
                res = parse_geojson(body)
                res["elapsed_ms"] = round((time.time() - t0) * 1000, 1)
                return res
            except urllib.error.HTTPError as e:
                text = e.read().decode("utf-8", "replace").strip()
                code = classify_error(text)
                if code in DETERMINISTIC_ERRORS or e.code < 500:
                    return {"status": "error", "error": {"code": code, "message": text[:500], "http": e.code},
                            "elapsed_ms": round((time.time() - t0) * 1000, 1)}
                last_err = {"code": code, "message": text[:500], "http": e.code}
            except (urllib.error.URLError, OSError, ValueError) as e:
                last_err = {"code": "transport", "message": str(e)}
            time.sleep(1.0 + attempt * 2)
        return {"status": "error", "error": last_err}


def parse_geojson(body: str) -> dict:
    """Extract track + summary from a BRouter GeoJSON response."""
    d = json.loads(body)
    f = d["features"][0]
    p = f["properties"]
    coords = f["geometry"]["coordinates"]

    def num(k):
        v = p.get(k)
        return float(v) if v not in (None, "") else None

    msgs = p.get("messages") or []
    return {
        "status": "ok",
        "coords": [[c[0], c[1], c[2] if len(c) > 2 else None] for c in coords],
        "length_m": num("track-length"),
        "gain_m": num("filtered ascend"),
        "plain_ascend_m": num("plain-ascend"),
        "duration_s": num("total-time"),
        "energy": num("total-energy"),
        "cost": num("cost"),
        "creator": p.get("creator"),
        "message_count": max(0, len(msgs) - 1),
    }
