"""Why did a route not match? Cheap automatic hints for the report.

The strongest signal is geometric: parts of the BRouter track that are far from every edge of the
Cord graph mean that BRouter used a way Cord does not have (newer OSM data, or the pipeline filter
dropped it). Costs are compared only when both engines ran with the same profile values.
"""

from __future__ import annotations

import math
import threading
from pathlib import Path

import numpy as np

from cordgraph.reader import Tile

from .pairs import haversine_m

OFFGRAPH_TOL_M = 15.0     # BRouter point farther than this from any Cord edge = not on the Cord graph
OFFGRAPH_MIN_M = 50.0     # off-graph length that counts as a data gap
NEAR_TIE_PCT = 0.5        # |cost difference| below this = equivalent alternatives

REASONS_RU = {
    "data_gap": "путь BRouter идёт там, где в графе Cord нет рёбер (разные данные OSM или фильтр конвейера)",
    "near_tie": "равноценные альтернативы: стоимости почти равны",
    "cord_costlier": "путь BRouter есть в графе Cord, но Cord оценивает свой путь не дешевле; веса/теги/барьеры/высоты",
    "cord_cheaper": "Cord нашёл путь дешевле, чем BRouter: BRouter оценивает его иначе или его поиск неточен (буферы высот)",
    "params_differ": "движки запущены с разными параметрами: стоимости не сравнимы",
    "excluded_way": "рядом с точкой нет пути, доступного профилю (в обоих движках: точка вне троп или на запрещённом пути); BRouter привязывает её дальше радиуса привязки Cord",
    "cord_no_route": "Cord не нашёл маршрут, хотя путь BRouter лежит на графе Cord: запрет профиля, барьер или oneway",
    "cord_point_too_far": "Cord не привязал точку (дальше радиуса привязки)",
    "brouter_failed": "BRouter не нашёл маршрут",
    "both_failed": "оба движка не нашли маршрут",
}


class GraphIndex:
    """Lazy, thread-safe access to Cord tiles for nearest-edge queries."""

    def __init__(self, tiles_dir: str | Path):
        self.dir = Path(tiles_dir)
        self._tiles: dict[str, Tile | None] = {}
        self._lock = threading.Lock()

    def _tile(self, tx: int, ty: int) -> Tile | None:
        name = f"{'E' if tx >= 0 else 'W'}{abs(tx):03d}_{'N' if ty >= 0 else 'S'}{abs(ty):02d}"
        with self._lock:
            if name not in self._tiles:
                p = self.dir / f"{name}.crdg"
                self._tiles[name] = Tile.open(p) if p.exists() else None
            return self._tiles[name]

    def distance(self, lon: float, lat: float, max_m: float) -> float | None:
        """Distance to the nearest Cord edge (any edge, profile ignored), None if > max_m."""
        tx, ty = math.floor(lon), math.floor(lat)
        dlat = max_m / 111_000.0
        dlon = dlat / max(math.cos(math.radians(lat)), 0.1)
        xs = [tx] + ([tx - 1] if lon - tx < dlon else []) + ([tx + 1] if tx + 1 - lon < dlon else [])
        ys = [ty] + ([ty - 1] if lat - ty < dlat else []) + ([ty + 1] if ty + 1 - lat < dlat else [])
        cands = [(x, y) for x in xs for y in ys]
        best = None
        for c in cands:
            t = self._tile(*c)
            if t is None:
                continue
            ne = t.nearest_edge(lon, lat, max_m)
            if ne and (best is None or ne[1] < best):
                best = ne[1]
        return best


def offgraph(coords, index: GraphIndex, tol: float = OFFGRAPH_TOL_M) -> tuple[float, list[list[float]]]:
    """Length of a track (m) whose points are > tol from the Cord graph, and those points (max 200)."""
    co = np.asarray([[c[0], c[1]] for c in coords], dtype=float)
    if len(co) < 2:
        return 0.0, []
    far = np.array([index.distance(lon, lat, tol) is None for lon, lat in co])
    seg = haversine_m(co[:-1, 0], co[:-1, 1], co[1:, 0], co[1:, 1])
    length = float(np.sum(seg * (far[:-1] * 0.5 + far[1:] * 0.5)))
    pts = co[far]
    if len(pts) > 200:
        pts = pts[np.linspace(0, len(pts) - 1, 200).round().astype(int)]
    return round(length, 1), [[round(p[0], 6), round(p[1], 6)] for p in pts]


def diagnose(row: dict, br: dict, index: GraphIndex | None, snap_radius_m: float, params_same: bool) -> tuple[dict, list]:
    """Adds diag_reason / diag_text / brouter_offgraph_m. Returns (fields, offgraph points)."""
    cls = row["class"]
    out: dict = {"diag_reason": None, "diag_text": None, "brouter_offgraph_m": None}
    pts: list = []
    if cls == "match":
        return out, pts
    if br["status"] == "ok" and index is not None:
        out["brouter_offgraph_m"], pts = offgraph(br["coords"], index)
    off = out["brouter_offgraph_m"] or 0.0
    detail = ""
    if cls in ("close", "diverge"):
        cd = row.get("cost_diff_pct")
        if off >= OFFGRAPH_MIN_M:
            reason, detail = "data_gap", f"{off:.0f} м трека BRouter дальше {OFFGRAPH_TOL_M:.0f} м от рёбер Cord"
        elif not params_same:
            reason = "params_differ"
        elif cd is not None and abs(cd) <= NEAR_TIE_PCT:
            reason, detail = "near_tie", f"Δcost {cd:+.2f}%"
        elif cd is not None and cd > 0:
            reason, detail = "cord_costlier", f"Δcost {cd:+.2f}%"
        else:
            reason, detail = "cord_cheaper", f"Δcost {cd:+.2f}%" if cd is not None else ""
    elif cls == "brouter_only":
        code = row.get("cord_error")
        bsnap = row.get("brouter_snap_m") or [0, 0]
        if code == "point_too_far" and max(bsnap) > snap_radius_m:
            reason, detail = "excluded_way", f"BRouter привязал точку в {max(bsnap):.0f} м"
        elif off >= OFFGRAPH_MIN_M:
            reason, detail = "data_gap", f"{off:.0f} м трека BRouter вне графа Cord"
        elif code == "point_too_far":
            reason = "cord_point_too_far"
        else:
            reason = "cord_no_route"
            if max(bsnap) > 50:
                detail = f"BRouter привязал точку к другому пути в {max(bsnap):.0f} м: путь под точкой он тоже не использует"
    elif cls == "cord_only":
        reason, detail = "brouter_failed", row.get("brouter_error") or ""
    else:
        reason = "both_failed"
    out["diag_reason"] = reason
    out["diag_text"] = REASONS_RU[reason] + (f" ({detail})" if detail else "")
    return out, pts
