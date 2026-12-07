"""Runs the cord-route CLI (schema_version 1) and normalises its output."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

from .profiles import set_value

EXIT_CODES = {0: "ok", 2: "no_route", 3: "point_too_far", 4: "missing_tiles", 64: "usage"}


class CordRunner:
    def __init__(self, binary: str, tiles: str, profile: str, sets: dict, snap_radius_m: float = 300,
                 timeout_s: float = 60):
        if not Path(binary).exists():
            raise RuntimeError(f"cord-route not found at {binary} (swift build -c release in CordRouting/)")
        self.binary, self.tiles, self.profile = binary, tiles, profile
        self.sets = dict(sets)
        self.snap_radius_m, self.timeout_s = snap_radius_m, timeout_s

    def command(self, points: list[list[float]], extra_sets: dict, out: str) -> list[str]:
        cmd = [self.binary, "route", "--tiles", self.tiles,
               "--from", f"{points[0][0]:.7f},{points[0][1]:.7f}", "--to", f"{points[-1][0]:.7f},{points[-1][1]:.7f}"]
        for p in points[1:-1]:
            cmd += ["--via", f"{p[0]:.7f},{p[1]:.7f}"]
        cmd += ["--profile", self.profile, "--snap-radius", str(self.snap_radius_m)]
        for k, v in {**self.sets, **extra_sets}.items():
            cmd += ["--set", f"{k}={set_value(v)}"]
        cmd += ["--out", out, "--format", "geojson", "--json"]
        return cmd

    def route(self, points: list[list[float]], extra_sets: dict | None = None) -> dict:
        fd, out = tempfile.mkstemp(suffix=".geojson", prefix="cordcmp-")
        os.close(fd)
        try:
            t0 = time.time()
            try:
                p = subprocess.run(self.command(points, extra_sets or {}, out), capture_output=True, text=True,
                                   timeout=self.timeout_s)
            except subprocess.TimeoutExpired:
                return {"status": "error", "error": {"code": "timeout", "message": f">{self.timeout_s}s"}}
            wall = (time.time() - t0) * 1000
            try:
                summary = json.loads(p.stdout.strip().splitlines()[-1]) if p.stdout.strip() else {}
            except json.JSONDecodeError:
                summary = {}
            if p.returncode != 0 or summary.get("status") != "ok":
                err = summary.get("error") or {}
                return {"status": "error", "error": {
                    "code": err.get("code") or EXIT_CODES.get(p.returncode, "error"),
                    "message": err.get("message") or (p.stderr.strip() or p.stdout.strip())[:500],
                    "exit": p.returncode, **{k: v for k, v in err.items() if k not in ("code", "message")}},
                    "wall_ms": round(wall, 1)}
            gj = json.loads(Path(out).read_text())
            line = gj["features"][0]["geometry"]["coordinates"]
            return {
                "status": "ok",
                "coords": [[c[0], c[1], c[2] if len(c) > 2 else None] for c in line],
                "length_m": summary.get("length_m"), "gain_m": summary.get("gain_m"),
                "loss_m": summary.get("loss_m"), "gain_edge_sum_m": summary.get("gain_edge_sum_m"),
                "duration_s": summary.get("duration_s"), "cost": summary.get("cost"),
                "warnings": sorted({w["kind"] for w in summary.get("warnings") or []}),
                "snap_m": [w.get("distance_m") for w in summary.get("waypoints") or []],
                "settled_nodes": (summary.get("search") or {}).get("settled_nodes"),
                "elapsed_ms": (summary.get("search") or {}).get("elapsed_ms"),
                "wall_ms": round(wall, 1),
            }
        finally:
            Path(out).unlink(missing_ok=True)
