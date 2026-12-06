"""Full build: OSM + DEM -> CRDG tiles + manifest.json + stats.json."""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from . import __version__, fmt
from .config import Config
from .dem import DEM, download_dem
from .graph import build_graph
from .osm_reader import read_osm
from .tileid import tile_id, tile_name
from .writer import build_tile_arrays, serialize_tile, write_tile

log = logging.getLogger(__name__)


def iso(ts: int | None) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def download_osm(cfg: Config) -> None:
    for path in cfg.osm_files:
        if path.exists():
            continue
        url = cfg.osm_urls.get(path)
        if not url:
            raise FileNotFoundError(f"{path} does not exist and no url is configured for it")
        log.info("downloading %s -> %s", url, path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".part")
        with urllib.request.urlopen(url, timeout=300) as r, open(tmp, "wb") as f:
            shutil.copyfileobj(r, f, 1 << 20)
        tmp.replace(path)


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def run_build(cfg: Config, download: bool = True, build_time: int | None = None) -> dict:
    t0 = time.time()
    coverage = cfg.tiles
    if download:
        download_osm(cfg)
        download_dem(cfg.dem_dir, coverage, cfg.dem_sources)
    cov_set = set(coverage)
    log.info("region %s, tiles: %s", cfg.name, ", ".join(tile_name(*t) for t in coverage))

    osm = read_osm(cfg.osm_files, cfg, cov_set)
    t_osm = time.time()
    dem = DEM(cfg.dem_dir, cfg.dem_sources)
    g = build_graph(osm, cfg, cov_set, dem.sample)
    t_graph = time.time()

    stamps = [v for v in osm.timestamps.values() if v]
    osm_ts = min(stamps) if stamps else 0
    build_ts = int(build_time if build_time is not None else time.time())
    ident = json.dumps(
        {"fmt": [fmt.VERSION_MAJOR, fmt.VERSION_MINOR], "region": cfg.name, "osm": sorted((Path(k).name, v) for k, v in osm.timestamps.items()),
         "build": build_ts, "params": {k: cfg.raw[k] for k in ("filter", "graph", "elevation")}},
        sort_keys=True, default=str,
    )
    dataset_id = int.from_bytes(hashlib.sha256(ident.encode()).digest()[:8], "big")
    meta = {
        "osm_timestamp": osm_ts,
        "build_timestamp": build_ts,
        "dataset_id": dataset_id,
        "hysteresis_cm": int(round(cfg.hysteresis_m * 100)),
        "max_edge_length_m": int(round(min(cfg.max_edge_length_m, 65535))),
        "sample_step_dm": int(round(cfg.sample_step_m * 10)),
        "grade_window_dm": int(round(cfg.grade_window_m * 10)),
    }

    out = cfg.out_dir
    out.mkdir(parents=True, exist_ok=True)
    for old in list(out.glob("*.crdg")) + list(out.glob("*.crdg.deflate")):
        old.unlink()
    tiles_info = []
    for ta in build_tile_arrays(g, coverage, cfg.grid_size, cfg.include_osm_ids):
        data = serialize_tile(ta, meta)
        name = tile_name(ta.tx, ta.ty)
        path = out / f"{name}.crdg"
        size, csize, comp = write_tile(path, data, cfg.compression_level)
        tiles_info.append({
            "name": name,
            "tile_id": tile_id(ta.tx, ta.ty),
            "lon": ta.tx,
            "lat": ta.ty,
            "bbox": [ta.tx, ta.ty, ta.tx + 1, ta.ty + 1],
            "file": path.name,
            "size": size,
            "sha256": sha256_bytes(data),
            "compressed": {"file": path.name + ".deflate", "encoding": "deflate-raw", "size": csize,
                           "sha256": sha256_bytes(comp)},
            "nodes": ta.header["node_count"],
            "edges": ta.header["edge_count"],
        })
        log.info("%s: %d nodes, %d edges, %.2f MB (%.2f MB deflated)", name, ta.header["node_count"],
                 ta.header["edge_count"], size / 1e6, csize / 1e6)
    t_write = time.time()

    build_stats = dict(osm.counters)
    build_stats.update(g.counters)
    build_stats["seconds"] = {"osm": round(t_osm - t0, 1), "graph_and_elevation": round(t_graph - t_osm, 1),
                              "write": round(t_write - t_graph, 1)}
    manifest = {
        "format": "CRDG",
        "format_version": f"{fmt.VERSION_MAJOR}.{fmt.VERSION_MINOR}",
        "generator": f"cordgraph {__version__}",
        "region": {"name": cfg.name, "title": cfg.title, "bbox": list(cfg.bbox)},
        "dataset_id": f"{dataset_id:016x}",
        "osm_timestamp": iso(osm_ts),
        "build_timestamp": iso(build_ts),
        "osm_sources": [{"file": Path(k).name, "timestamp": iso(v)} for k, v in osm.timestamps.items()],
        "dem_sources": cfg.dem_sources,
        "params": {
            "max_edge_length_m": cfg.max_edge_length_m,
            "hysteresis_m": cfg.hysteresis_m,
            "sample_step_m": cfg.sample_step_m,
            "grade_window_m": cfg.grade_window_m,
            "grid_size": cfg.grid_size,
            "highway": sorted(cfg.highway),
        },
        "tiles": tiles_info,
        "build_stats": build_stats,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest
