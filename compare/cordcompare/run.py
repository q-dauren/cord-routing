"""One comparison run: routes -> both engines in parallel -> metrics -> run directory."""

from __future__ import annotations

import gzip
import json
import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from . import __version__, brouter, diagnose, metrics, pairs, profiles
from .config import Config
from .cord import CordRunner


def _git(repo: Path, *args) -> str | None:
    try:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=10).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def _round_coords(coords):
    return [[round(c[0], 6), round(c[1], 6), None if c[2] is None else round(c[2], 1)] for c in coords]


def _slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", s).strip("-")[:40]


def cord_data_info(tiles_dir: str) -> dict:
    m = json.loads((Path(tiles_dir) / "manifest.json").read_text())
    return {"tiles": str(tiles_dir), "dataset_id": m.get("dataset_id"), "osm_timestamp": m.get("osm_timestamp"),
            "build_timestamp": m.get("build_timestamp"), "region": (m.get("region") or {}).get("name"),
            "osm_sources": m.get("osm_sources")}


class Progress:
    def __init__(self, total: int, out=sys.stderr):
        self.total, self.done, self.out = total, 0, out
        self.lock = threading.Lock()
        self.t0 = time.time()
        self.counts: dict[str, int] = {}

    def tick(self, cls: str):
        with self.lock:
            self.done += 1
            self.counts[cls] = self.counts.get(cls, 0) + 1
            if self.done == self.total or self.done % max(1, self.total // 20) == 0:
                el = time.time() - self.t0
                cs = " ".join(f"{k}={v}" for k, v in sorted(self.counts.items()))
                print(f"  [{self.done}/{self.total}] {el:.0f}s  {cs}", file=self.out, flush=True)


def build_routes(cfg: Config, tiles, args) -> list[dict]:
    routes = []
    if args.pairs:
        routes += pairs.load(args.pairs)
    elif not args.no_random and (args.count is None or args.count > 0):
        routes += pairs.random_pairs(tiles, cfg["pairs"], cfg.bbox, count=args.count, seed=args.seed)
    if not args.no_reference:
        routes += pairs.reference_routes(cfg["reference_routes"])
    if not routes:
        raise RuntimeError("no routes to run")
    return routes


_WORKER_INDEX: diagnose.GraphIndex | None = None


def _compute(r: dict, cr: dict, br: dict, ar: dict | None, cfg_data: dict, params_same: bool):
    """CPU-heavy part (metrics, diagnostics), run in a worker process: shapely/numpy work holds the GIL."""
    global _WORKER_INDEX
    c = cfg_data["cord"]
    row, plot = metrics.route_metrics(r, cr, br, cfg_data)
    if row["class"] != "match" and _WORKER_INDEX is None:
        _WORKER_INDEX = diagnose.GraphIndex(c["tiles"])
    diag, offpts = diagnose.diagnose(row, br, _WORKER_INDEX, float(c["snap_radius_m"]), params_same)
    row.update(diag)
    row["brouter_cached"] = br.get("cached")
    row["cord_wall_ms"] = cr.get("wall_ms")
    row["brouter_ms"] = br.get("elapsed_ms")
    t = {"cord": _round_coords(cr["coords"]) if cr["status"] == "ok" else None,
         "brouter": _round_coords(br["coords"]) if br["status"] == "ok" else None,
         "profiles": plot, "offgraph": offpts}
    if ar is not None:
        row.update(metrics.alt_metrics(r, ar, br, cfg_data))
        t["alt"] = _round_coords(ar["coords"]) if ar["status"] == "ok" else None
        if ar["status"] == "ok":
            xy = metrics.project(ar["coords"], row.get("epsg") or metrics.utm_epsg(*r["points"][0]))
            t["profiles"]["alt"] = metrics.elevation_profile(ar["coords"], xy)
    return row, t


def execute(cfg: Config, routes: list[dict], shared: dict, cord_only: dict, cord_profile: str,
            alt_profile: str | None, params_same: bool = True, log=print) -> tuple[list[dict], dict, dict]:
    """Run all routes. Returns (rows, tracks, stats).

    Engines run in thread pools with separate limits (cord-route processes, BRouter HTTP requests);
    metrics are computed in a process pool.
    """
    c = cfg["cord"]
    runner = CordRunner(c["binary"], c["tiles"], cord_profile, {**shared, **cord_only}, c["snap_radius_m"], c["timeout_s"])
    alt = CordRunner(c["binary"], c["tiles"], alt_profile, dict(shared), c["snap_radius_m"], c["timeout_s"]) \
        if alt_profile else None
    client = brouter.BRouterClient(cfg, cfg["cache_dir"])
    b_conc = 1 if client.mode == "public" else int(cfg["brouter"]["concurrency"])
    c_conc = int(c["concurrency"])
    ncpu = os.cpu_count() or 4
    tracks: dict[str, dict] = {}
    rows: list[dict | None] = [None] * len(routes)
    prog = Progress(len(routes))

    with ThreadPoolExecutor(c_conc, thread_name_prefix="cord") as cpool, \
            ThreadPoolExecutor(b_conc, thread_name_prefix="brouter") as bpool, \
            ProcessPoolExecutor(ncpu) as mpool, \
            ThreadPoolExecutor(c_conc + b_conc + ncpu, thread_name_prefix="route") as rpool:

        def one(i: int, r: dict):
            rp = r.get("params") or {}
            fb = bpool.submit(client.route, r["points"], {**shared, **rp})
            fc = cpool.submit(runner.route, r["points"], rp)
            fa = cpool.submit(alt.route, r["points"], rp) if alt else None
            cr, br = fc.result(), fb.result()
            ar = fa.result() if fa is not None else None
            row, t = mpool.submit(_compute, r, cr, br, ar, cfg.data, params_same).result()
            rows[i] = row
            tracks[r["id"]] = t
            prog.tick(row["class"])

        futs = [rpool.submit(one, i, r) for i, r in enumerate(routes)]
        for f in futs:
            f.result()  # re-raise worker exceptions
    stats = {"brouter_cache_hits": client.hits, "brouter_cache_misses": client.misses,
             "elapsed_s": round(time.time() - prog.t0, 1), "cord_concurrency": c_conc, "brouter_concurrency": b_conc}
    return rows, tracks, stats


def run(cfg: Config, args, log=print) -> Path:
    shared = {**cfg["params"], **dict(args.param or [])}
    cord_only = dict(args.cord_set or [])
    cord_profile = args.cord_profile or cfg["cord"]["profile"]
    alt_profile = args.alt_profile if args.alt_profile is not None else cfg["cord"].get("alt_profile")
    if args.brouter_mode:
        cfg.data["brouter"]["mode"] = args.brouter_mode

    started_server = False
    if cfg["brouter"]["mode"] == "local" and not brouter.status(cfg, log=lambda *_: None):
        log("local BRouter is not running: starting it for this run")
        brouter.start(cfg, log=log)
        started_server = True
    try:
        tiles, _ = pairs.load_tiles(cfg["cord"]["tiles"])
        routes = build_routes(cfg, tiles, args)
        eff = profiles.effective(cfg, shared, cord_only, cord_profile)
        ts = datetime.now()
        label = _slug(args.label) if args.label else None
        name = f"{ts:%Y%m%d-%H%M%S}_{_slug(eff['cord']['name'])}-{eff['cord']['hash']}" + (f"_{label}" if label else "")
        out = Path(args.out) if args.out else Path(cfg["runs_dir"]) / name
        out.mkdir(parents=True, exist_ok=True)
        log(f"run {out.name}: {len(routes)} routes, Cord profile {eff['cord']['name']} ({eff['cord']['hash']}), "
            f"BRouter {cfg['brouter']['mode']}, shared params {shared or '{}'}, Cord-only {cord_only or '{}'}")
        if eff["mismatches"]:
            log(f"NOTE: engines run with different values of {', '.join(eff['mismatches'])}")

        rows, tracks, stats = execute(cfg, routes, shared, cord_only, cord_profile, alt_profile,
                                      params_same=not eff["mismatches"], log=log)

        repo = Path(cfg.path).parent if cfg.path else Path.cwd()
        meta = {
            "name": out.name, "label": args.label, "created": ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "tool_version": __version__, "config_path": str(cfg.path), "config": cfg.data,
            "routes": {"count": len(routes), "random": sum(r["kind"] == "random" for r in routes),
                       "reference": sum(r["kind"] == "reference" for r in routes),
                       "seed": None if args.pairs else (args.seed if args.seed is not None else cfg["pairs"]["seed"]),
                       "pairs_file": args.pairs},
            "params": eff, "shared_params": shared, "cord_only_params": cord_only,
            "cord_profile": cord_profile, "alt_profile": alt_profile,
            "data": {"cord": cord_data_info(cfg["cord"]["tiles"]), "brouter": brouter.data_info(cfg)},
            "git": {"commit": _git(repo, "rev-parse", "--short", "HEAD"),
                    "dirty": bool(_git(repo, "status", "--porcelain"))},
            "cord_binary": {"path": cfg["cord"]["binary"],
                            "mtime": datetime.fromtimestamp(Path(cfg["cord"]["binary"]).stat().st_mtime, timezone.utc)
                            .strftime("%Y-%m-%dT%H:%M:%SZ")},
            "stats": stats,
        }
        (out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1, default=str))
        pairs.save(routes, out / "routes.json", {"seed": meta["routes"]["seed"]})
        with open(out / "results.jsonl", "w") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        with gzip.open(out / "tracks.json.gz", "wt") as f:
            json.dump(tracks, f, separators=(",", ":"))
        log(f"{len(rows)} routes in {stats['elapsed_s']}s (BRouter cache: {stats['brouter_cache_hits']} hits, "
            f"{stats['brouter_cache_misses']} requests)")
        return out
    finally:
        if started_server:
            brouter.stop(cfg, log=log)


def load_run(run_dir: str | Path, with_tracks: bool = False) -> dict:
    d = Path(run_dir)
    meta = json.loads((d / "meta.json").read_text())
    rows = [json.loads(line) for line in (d / "results.jsonl").read_text().splitlines() if line.strip()]
    out = {"dir": d, "meta": meta, "rows": rows}
    if with_tracks:
        with gzip.open(d / "tracks.json.gz", "rt") as f:
            out["tracks"] = json.load(f)
    return out
