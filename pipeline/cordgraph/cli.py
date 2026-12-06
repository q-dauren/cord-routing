"""Command line interface: `cordgraph <command> ...` (or `python -m cordgraph`)."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path


def _cfg(args):
    from .config import load_config

    return load_config(args.config)


def cmd_build(args) -> int:
    from .build import run_build
    from .stats import collect, format_report

    cfg = _cfg(args)
    run_build(cfg, download=not args.offline)
    s = collect(cfg.out_dir)
    (cfg.out_dir / "stats.json").write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
    print(format_report(s))
    bad = [t["name"] for t in s["tiles"] if t["validation_problems"]]
    if bad:
        print(f"VALIDATION FAILED for tiles: {bad}", file=sys.stderr)
        return 1
    return 0


def cmd_download_dem(args) -> int:
    from .dem import download_dem

    cfg = _cfg(args)
    res = download_dem(cfg.dem_dir, cfg.tiles, cfg.dem_sources, margin=args.margin)
    missing = [k for k, v in res.items() if v is None]
    print(f"{len(res) - len(missing)} DEM tiles present, {len(missing)} without any source: {missing}")
    return 0


def cmd_download_osm(args) -> int:
    from .build import download_osm

    download_osm(_cfg(args))
    return 0


def cmd_geojson(args) -> int:
    from .geojson_export import export

    out = args.out or (Path(args.tile).name.split(".")[0] + ".geojson")
    n = export(args.tile, out, include_nodes=args.nodes)
    print(f"wrote {n} features to {out}")
    return 0


def cmd_stats(args) -> int:
    from .stats import collect, format_report

    s = collect(args.dir)
    if args.json:
        print(json.dumps(s, ensure_ascii=False, indent=2))
    else:
        print(format_report(s))
    return 0


def cmd_inspect(args) -> int:
    from .reader import Tile

    t = Tile.open(args.tile)
    for k, v in t.header.items():
        print(f"{k:22} {v}")
    print("sections:")
    for tag, arr in t.sections.items():
        print(f"  {tag} {arr.dtype.itemsize:3d} B x {len(arr)}")
    probs = t.validate()
    print("validation:", "ok" if not probs else probs)
    if args.near:
        lon, lat = (float(x) for x in args.near.split(","))
        print("nearest edge:", t.nearest_edge(lon, lat))
    return 1 if probs else 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="cordgraph", description=__doc__)
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build", help="download missing inputs, build tiles, manifest and stats")
    b.add_argument("--config", "-c", required=True)
    b.add_argument("--offline", action="store_true", help="do not download anything")
    b.set_defaults(func=cmd_build)

    d = sub.add_parser("download-dem", help="download DEM tiles for the region")
    d.add_argument("--config", "-c", required=True)
    d.add_argument("--margin", type=int, default=0, help="extra degrees around the region")
    d.set_defaults(func=cmd_download_dem)

    o = sub.add_parser("download-osm", help="download OSM extracts listed with a url in the config")
    o.add_argument("--config", "-c", required=True)
    o.set_defaults(func=cmd_download_osm)

    g = sub.add_parser("geojson", help="export a tile (.crdg or .crdg.deflate) to GeoJSON")
    g.add_argument("tile")
    g.add_argument("--out", "-o")
    g.add_argument("--nodes", action="store_true", help="also export graph nodes as points")
    g.set_defaults(func=cmd_geojson)

    s = sub.add_parser("stats", help="statistics of a built output directory")
    s.add_argument("dir")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_stats)

    i = sub.add_parser("inspect", help="print header/sections of a tile and validate it")
    i.add_argument("tile")
    i.add_argument("--near", help="lon,lat: run a nearest-edge query")
    i.set_defaults(func=cmd_inspect)

    args = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
