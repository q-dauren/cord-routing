"""Command line: cordcompare [-c CONFIG] {brouter,pairs,run,report,diff,runs}."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import brouter, config

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config" / "zailiysky_alatau.yaml"


def _kv(s: str):
    if "=" not in s:
        raise argparse.ArgumentTypeError(f"expected KEY=VALUE, got {s!r}")
    k, v = s.split("=", 1)
    from .profiles import parse_value
    return k.strip(), parse_value(v)


def _resolve_run(cfg: config.Config, name: str) -> Path:
    p = Path(name)
    if p.is_dir():
        return p
    runs = Path(cfg["runs_dir"])
    if (runs / name).is_dir():
        return runs / name
    if name in ("last", "latest", "prev", "previous"):
        all_runs = sorted(d for d in runs.iterdir() if (d / "meta.json").exists()) if runs.exists() else []
        idx = -1 if name in ("last", "latest") else -2
        if len(all_runs) >= -idx:
            return all_runs[idx]
    matches = sorted(d for d in runs.glob(f"*{name}*") if d.is_dir()) if runs.exists() else []
    if len(matches) == 1:
        return matches[0]
    raise SystemExit(f"run not found: {name}" + (f" (ambiguous: {[m.name for m in matches]})" if matches else ""))


def _probe(cfg: config.Config):
    from .pairs import reference_routes
    refs = reference_routes(cfg["reference_routes"])
    if refs:
        return refs[0]["points"][0], refs[0]["points"][-1]
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="cordcompare", description="Compare Cord routes with BRouter")
    ap.add_argument("-c", "--config", default=str(DEFAULT_CONFIG), help="region config YAML")
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("brouter", help="local BRouter server")
    b.add_argument("action", choices=["setup", "start", "stop", "status"])
    b.add_argument("--refresh", action="store_true", help="setup: download the .rd5 segments again")

    p = sub.add_parser("pairs", help="generate random route pairs on trails")
    p.add_argument("--count", type=int)
    p.add_argument("--seed", type=int)
    p.add_argument("--min-km", type=float)
    p.add_argument("--max-km", type=float)
    p.add_argument("-o", "--out", required=True, help="pairs.json (or .csv: lon1,lat1,lon2,lat2)")

    r = sub.add_parser("run", help="generate pairs, run both engines, build the report (one command)")
    r.add_argument("--count", type=int, help="random pairs (default pairs.count); 0 = reference routes only")
    r.add_argument("--seed", type=int)
    r.add_argument("--min-km", type=float)
    r.add_argument("--max-km", type=float)
    r.add_argument("--pairs", help="use routes from a file (pairs.json from `pairs` or a run's routes.json, or CSV)")
    r.add_argument("--no-random", action="store_true", help="reference routes only")
    r.add_argument("--no-reference", action="store_true", help="skip reference_routes.yaml")
    r.add_argument("--param", type=_kv, action="append", metavar="K=V",
                   help="profile parameter for BOTH engines (cord.* keys: Cord only); repeatable")
    r.add_argument("--cord-set", type=_kv, action="append", metavar="K=V",
                   help="Cord-only profile tweak (what you are tuning); repeatable")
    r.add_argument("--cord-profile", help="Cord profile name or JSON file (default cord.profile)")
    r.add_argument("--alt-profile", help="extra Cord profile shown as a second column, e.g. cord-mountain ('' = none)")
    r.add_argument("--brouter-mode", choices=["local", "public"], help="public = brouter.de, 1 request at a time with pauses")
    r.add_argument("--jobs", type=int, help="parallel cord-route processes")
    r.add_argument("--brouter-jobs", type=int, help="parallel BRouter requests (local mode)")
    r.add_argument("--label", help="free text stored with the run, e.g. 'sac-k2-0.8'")
    r.add_argument("--worst", type=int, help="routes on the map (default report.worst_n)")
    r.add_argument("--out", help="run directory (default runs/<timestamp>_<profile>-<hash>[_label])")

    rp = sub.add_parser("report", help="rebuild report/CSV of a run (e.g. with new thresholds from -c)")
    rp.add_argument("run", help="run directory, name, unique substring, or 'last'")
    rp.add_argument("--worst", type=int)
    rp.add_argument("--keep-thresholds", action="store_true", help="use the thresholds stored in the run")

    d = sub.add_parser("diff", help="compare two runs (A = before, B = after)")
    d.add_argument("run_a")
    d.add_argument("run_b")
    d.add_argument("--min-delta", type=float, default=0.05, help="overlap change counted as better/worse")
    d.add_argument("--json", action="store_true", help="print the full result as JSON")

    sub.add_parser("runs", help="list runs")

    a = ap.parse_args(argv)
    sys.stdout.reconfigure(line_buffering=True)
    cfg = config.load(a.config)

    try:
        if a.cmd == "brouter":
            if a.action == "setup":
                brouter.setup(cfg, refresh_segments=a.refresh)
            elif a.action == "start":
                brouter.start(cfg)
                brouter.status(cfg, probe=_probe(cfg))
            elif a.action == "stop":
                brouter.stop(cfg)
            else:
                return 0 if brouter.status(cfg, probe=_probe(cfg)) else 1
            return 0

        if a.cmd == "pairs":
            from . import pairs
            for k in ("min_km", "max_km"):
                if getattr(a, k) is not None:
                    cfg.data["pairs"][k] = getattr(a, k)
            tiles, manifest = pairs.load_tiles(cfg["cord"]["tiles"])
            routes = pairs.random_pairs(tiles, cfg["pairs"], cfg.bbox, count=a.count, seed=a.seed)
            if a.out.endswith(".csv"):
                Path(a.out).write_text("# lon1,lat1,lon2,lat2\n" + "".join(
                    f"{r['points'][0][0]},{r['points'][0][1]},{r['points'][1][0]},{r['points'][1][1]}\n" for r in routes))
            else:
                pairs.save(routes, a.out, {"seed": a.seed if a.seed is not None else cfg["pairs"]["seed"],
                                           "dataset_id": manifest.get("dataset_id"), "pairs": cfg["pairs"]})
            print(f"{len(routes)} pairs -> {a.out}")
            return 0

        if a.cmd == "run":
            from . import report, run
            for k in ("min_km", "max_km"):
                if getattr(a, k) is not None:
                    cfg.data["pairs"][k] = getattr(a, k)
            if a.jobs:
                cfg.data["cord"]["concurrency"] = a.jobs
            if a.brouter_jobs:
                cfg.data["brouter"]["concurrency"] = a.brouter_jobs
            if a.no_random:
                a.count = 0
            if a.alt_profile == "":
                a.alt_profile = None
                cfg.data["cord"]["alt_profile"] = None
            out = run.run(cfg, a)
            report.build(out, worst_n=a.worst)
            return 0

        if a.cmd == "report":
            from . import report
            d = _resolve_run(cfg, a.run)
            report.build(d, cfg_override=None if a.keep_thresholds else cfg.data, worst_n=a.worst)
            return 0

        if a.cmd == "diff":
            from . import diff
            res = diff.compare(_resolve_run(cfg, a.run_a), _resolve_run(cfg, a.run_b), a.min_delta,
                               log=(lambda *_: None) if a.json else print)
            if a.json:
                print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
            return 0

        if a.cmd == "runs":
            runs = Path(cfg["runs_dir"])
            for dd in sorted(runs.iterdir()) if runs.exists() else []:
                sp = dd / "summary.json"
                if not sp.exists():
                    continue
                s = json.loads(sp.read_text())
                m = json.loads((dd / "meta.json").read_text())
                print(f"{dd.name:60} {s['routes']:5d} routes  match {100 * (s['shares']['match'] or 0):5.1f}%  "
                      f"overlap {100 * (s['weighted_overlap'] or 0):5.1f}%  {m.get('label') or ''}")
            return 0
    except (RuntimeError, ValueError, FileNotFoundError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
