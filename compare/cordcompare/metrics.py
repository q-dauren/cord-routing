"""Per-route comparison metrics, computed in a metric projection (UTM zone of the route)."""

from __future__ import annotations

import math
import threading

import numpy as np
import shapely
from pyproj import Transformer
from shapely.geometry import LineString

_tls = threading.local()


def utm_epsg(lon: float, lat: float) -> int:
    """WGS84 / UTM zone EPSG code for a point (326xx north, 327xx south). Almaty -> 32643."""
    zone = min(max(int(math.floor((lon + 180.0) / 6.0)) + 1, 1), 60)
    # Norway / Svalbard exceptions of the UTM grid.
    if 56 <= lat < 64 and 3 <= lon < 12:
        zone = 32
    if 72 <= lat < 84 and lon >= 0:
        if lon < 9:
            zone = 31
        elif lon < 21:
            zone = 33
        elif lon < 33:
            zone = 35
        elif lon < 42:
            zone = 37
    return (32600 if lat >= 0 else 32700) + zone


def _transformer(epsg: int) -> Transformer:
    """pyproj Transformers are not thread-safe: one per thread and EPSG."""
    cache = getattr(_tls, "tr", None)
    if cache is None:
        cache = _tls.tr = {}
    if epsg not in cache:
        cache[epsg] = Transformer.from_crs(4326, epsg, always_xy=True)
    return cache[epsg]


def project(coords, epsg: int) -> np.ndarray:
    a = np.asarray([[c[0], c[1]] for c in coords], dtype=np.float64)
    x, y = _transformer(epsg).transform(a[:, 0], a[:, 1])
    return np.column_stack([x, y])


def _line(xy: np.ndarray) -> LineString:
    # drop consecutive duplicates; a single point becomes a degenerate 2-point line
    if len(xy) > 1:
        keep = np.concatenate([[True], np.any(np.diff(xy, axis=0) != 0, axis=1)])
        xy = xy[keep]
    if len(xy) == 1:
        xy = np.vstack([xy, xy])
    return LineString(xy)


def resample(line: LineString, step: float, max_points: int) -> LineString:
    L = line.length
    if L == 0:
        return line
    step = max(step, L / max(max_points - 1, 1))
    d = np.append(np.arange(0.0, L, step), L)
    pts = shapely.line_interpolate_point(line, d)
    return LineString(shapely.get_coordinates(pts))


def discrete_frechet(P: np.ndarray, Q: np.ndarray) -> float:
    """Discrete Fréchet distance (Eiter & Mannila), DP over anti-diagonals: O(n*m) time, O(n) memory.

    Not shapely.frechet_distance: GEOS 3.14 becomes extremely slow on strongly diverging lines and
    returns values different from this definition on self-intersecting input (see tests).
    """
    n, m = len(P), len(Q)
    if n == 0 or m == 0:
        return float("nan")
    inf = np.inf
    prev2 = np.full(n, inf)  # diagonal k-2, indexed by row i
    prev1 = np.full(n, inf)  # diagonal k-1
    for k in range(n + m - 1):
        i = np.arange(max(0, k - m + 1), min(n - 1, k) + 1)
        d = np.hypot(P[i, 0] - Q[k - i, 0], P[i, 1] - Q[k - i, 1])
        if k == 0:
            best = np.zeros(1)
        else:
            up = np.where(i > 0, prev1[np.maximum(i - 1, 0)], inf)        # (i-1, j)
            left = prev1[i]                                               # (i, j-1)
            diag = np.where(i > 0, prev2[np.maximum(i - 1, 0)], inf)      # (i-1, j-1)
            best = np.minimum(np.minimum(up, left), diag)
        cur = np.full(n, inf)
        cur[i] = np.maximum(d, best)
        prev2, prev1 = prev1, cur
    return float(prev1[n - 1])


def elevation_profile(coords, xy: np.ndarray, max_points: int = 300) -> list[list[float]]:
    """[[distance_km, ele_m, lon, lat], ...] downsampled for the HTML report."""
    if len(xy) == 0:
        return []
    seg = np.hypot(*np.diff(xy, axis=0).T) if len(xy) > 1 else np.zeros(0)
    dist = np.concatenate([[0.0], np.cumsum(seg)])
    ele = np.array([c[2] if len(c) > 2 and c[2] is not None else np.nan for c in coords], dtype=float)
    if np.all(np.isnan(ele)):
        return []
    idx = np.unique(np.linspace(0, len(xy) - 1, min(max_points, len(xy))).round().astype(int))
    return [[round(float(dist[i]) / 1000, 4), None if np.isnan(ele[i]) else round(float(ele[i]), 1),
             round(coords[i][0], 6), round(coords[i][1], 6)] for i in idx]


def pct_diff(a, b):
    """(a - b) / b in percent; None if undefined."""
    if a is None or b is None or b == 0:
        return None
    return round((a - b) / b * 100.0, 2)


def compare_tracks(cord_coords, br_coords, route_points, cfg_metrics: dict, frechet_enabled: bool = True):
    mid = np.mean(np.asarray(route_points, dtype=float), axis=0)
    epsg = utm_epsg(float(mid[0]), float(mid[1]))
    a_xy, b_xy = project(cord_coords, epsg), project(br_coords, epsg)
    a, b = _line(a_xy), _line(b_xy)
    buf = float(cfg_metrics["buffer_m"])
    la, lb = a.length, b.length
    a_in_b = a.intersection(b.buffer(buf)).length / la if la > 0 else 1.0
    b_in_a = b.intersection(a.buffer(buf)).length / lb if lb > 0 else 1.0
    ra = resample(a, float(cfg_metrics["resample_m"]), int(cfg_metrics["max_points"]))
    rb = resample(b, float(cfg_metrics["resample_m"]), int(cfg_metrics["max_points"]))
    frechet = None
    if cfg_metrics.get("frechet", True) and frechet_enabled:
        # coarser spacing for Fréchet: error <= step/2, cost O(n*m)
        fmax = int(cfg_metrics.get("frechet_max_points", 1500))
        fa = resample(a, float(cfg_metrics["resample_m"]), fmax)
        fb = resample(b, float(cfg_metrics["resample_m"]), fmax)
        frechet = discrete_frechet(shapely.get_coordinates(fa), shapely.get_coordinates(fb))
    out = {
        "epsg": epsg,
        "geom_len_cord_m": round(la, 1), "geom_len_brouter_m": round(lb, 1),
        "overlap_cord_in_brouter": round(min(a_in_b, 1.0), 4),
        "overlap_brouter_in_cord": round(min(b_in_a, 1.0), 4),
        "hausdorff_m": round(float(shapely.hausdorff_distance(ra, rb)), 1),
        "frechet_m": None if frechet is None else round(frechet, 1),
        "start_gap_m": round(float(np.hypot(*(a_xy[0] - b_xy[0]))), 1),
        "finish_gap_m": round(float(np.hypot(*(a_xy[-1] - b_xy[-1]))), 1),
    }
    out["overlap"] = min(out["overlap_cord_in_brouter"], out["overlap_brouter_in_cord"])
    return out, (a_xy, b_xy)


def snap_distances(xy: np.ndarray, route_points, epsg: int) -> list[float]:
    """Distance from the requested start/finish to the ends of a track."""
    p = project(route_points, epsg)
    return [round(float(np.hypot(*(xy[0] - p[0]))), 1), round(float(np.hypot(*(xy[-1] - p[-1]))), 1)]


def classify(m: dict, thresholds: dict) -> str:
    def ok(t):
        if m.get("overlap") is None or m["overlap"] < t["overlap_min"]:
            return False
        ld = m.get("length_diff_pct")
        if t.get("length_diff_pct_max") is not None and ld is not None and abs(ld) > t["length_diff_pct_max"]:
            return False
        h = m.get("hausdorff_m")
        if t.get("hausdorff_m_max") is not None and h is not None and h > t["hausdorff_m_max"]:
            return False
        return True

    if ok(thresholds["match"]):
        return "match"
    if ok(thresholds["close"]):
        return "close"
    return "diverge"


CLASSES = ["match", "close", "diverge", "cord_only", "brouter_only", "both_failed"]
CLASS_RU = {"match": "совпадает", "close": "близко", "diverge": "расходится",
            "cord_only": "только Cord", "brouter_only": "только BRouter", "both_failed": "оба не нашли"}


def route_metrics(route: dict, cord: dict, br: dict, cfg: dict) -> tuple[dict, dict]:
    """Flat metrics row + per-engine plot data ({engine: {xy?, profile}})."""
    row = {"id": route["id"], "kind": route["kind"], "name": route.get("name"),
           "beeline_km": route.get("beeline_km"),
           "points": route["points"],
           "cord_status": cord["status"], "brouter_status": br["status"],
           "cord_error": None if cord["status"] == "ok" else cord["error"].get("code"),
           "brouter_error": None if br["status"] == "ok" else (br.get("error") or {}).get("code"),
           "cord_error_msg": None if cord["status"] == "ok" else cord["error"].get("message"),
           "brouter_error_msg": None if br["status"] == "ok" else (br.get("error") or {}).get("message")}
    for eng, r in (("cord", cord), ("brouter", br)):
        for k in ("length_m", "gain_m", "duration_s", "cost"):
            row[f"{eng}_{k}"] = r.get(k) if r["status"] == "ok" else None
    row["cord_warnings"] = ",".join(cord.get("warnings") or [])
    plot = {}
    mid = np.mean(np.asarray(route["points"], dtype=float), axis=0)
    epsg = utm_epsg(float(mid[0]), float(mid[1]))
    if cord["status"] == "ok" and br["status"] == "ok":
        g, (a_xy, b_xy) = compare_tracks(cord["coords"], br["coords"], route["points"], cfg["metrics"])
        row.update(g)
        row["length_diff_pct"] = pct_diff(cord["length_m"], br["length_m"])
        row["gain_diff_pct"] = pct_diff(cord["gain_m"], br["gain_m"])
        row["gain_diff_m"] = (round(cord["gain_m"] - br["gain_m"], 1)
                              if cord.get("gain_m") is not None and br.get("gain_m") is not None else None)
        row["time_diff_pct"] = pct_diff(cord["duration_s"], br["duration_s"])
        row["cost_diff_pct"] = pct_diff(cord["cost"], br["cost"])
        row["class"] = classify(row, cfg["classify"])
        xys = {"cord": a_xy, "brouter": b_xy}
    else:
        row["class"] = {("ok", "error"): "cord_only", ("error", "ok"): "brouter_only"}.get(
            (cord["status"], br["status"]), "both_failed")
        xys = {}
        for eng, r in (("cord", cord), ("brouter", br)):
            if r["status"] == "ok":
                xys[eng] = project(r["coords"], epsg)
    for eng, r in (("cord", cord), ("brouter", br)):
        if eng in xys:
            row[f"{eng}_snap_m"] = snap_distances(xys[eng], route["points"], epsg)
            plot[eng] = elevation_profile(r["coords"], xys[eng])
    return row, plot


def alt_metrics(route: dict, alt: dict, br: dict, cfg: dict) -> dict:
    """Secondary Cord profile vs BRouter: a few columns, no classification."""
    row = {"alt_status": alt["status"], "alt_length_m": alt.get("length_m"), "alt_gain_m": alt.get("gain_m"),
           "alt_duration_s": alt.get("duration_s")}
    if alt["status"] == "ok" and br["status"] == "ok":
        g, _ = compare_tracks(alt["coords"], br["coords"], route["points"], cfg["metrics"], frechet_enabled=False)
        row.update({"alt_overlap": g["overlap"], "alt_hausdorff_m": g["hausdorff_m"],
                    "alt_length_diff_pct": pct_diff(alt["length_m"], br["length_m"])})
    return row
