"""Test routes: random start/finish pairs on the Cord graph + hand-made reference routes (YAML)."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import yaml

from cordgraph import tags as T
from cordgraph.reader import Tile

R_EARTH = 6371008.8


def haversine_m(lon1, lat1, lon2, lat2):
    lon1, lat1, lon2, lat2 = map(np.radians, (lon1, lat1, lon2, lat2))
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    return 2 * R_EARTH * np.arcsin(np.sqrt(np.minimum(a, 1.0)))


def load_tiles(tiles_dir: str | Path) -> tuple[list[Tile], dict]:
    tiles_dir = Path(tiles_dir)
    manifest = json.loads((tiles_dir / "manifest.json").read_text())
    tiles = [Tile.open(tiles_dir / t["file"]) for t in manifest["tiles"] if (tiles_dir / t["file"]).exists()]
    return tiles, manifest


class _DSU:
    def __init__(self, n: int):
        self.p = list(range(n))

    def find(self, x: int) -> int:
        p = self.p
        root = x
        while p[root] != root:
            root = p[root]
        while p[x] != root:
            p[x], x = root, p[x]
        return root

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)


def sample_pool(tiles: list[Tile], cfg_pairs: dict, region_bbox: list[float], rng: np.random.Generator):
    """Points along eligible edges, density proportional to length.

    Returns arrays lon, lat, ele, comp (connected component id in the whole graph).
    """
    hw_codes = {T.HIGHWAY[h] for h in cfg_pairs["highways"]}
    bbox = cfg_pairs.get("bbox") or region_bbox
    offsets, total = {}, 0
    for t in tiles:
        offsets[t.tile_id] = total
        total += t.node_count

    dsu = _DSU(total)
    cand = []  # (tile, edge_idx array, lengths)
    for t in tiles:
        E = t.edges
        own_idx = np.nonzero(E["a_tile"] == t.tile_id)[0]  # each edge stored in both tiles, owned by tile of a
        Eo = E[own_idx]
        ia = offsets[t.tile_id] + Eo["a_node"].astype(np.int64)
        for k in range(len(Eo)):
            bt = int(Eo["b_tile"][k])
            if bt in offsets:
                dsu.union(int(ia[k]), offsets[bt] + int(Eo["b_node"][k]))
        hw = t.attrs["highway"][Eo["attr_index"]]
        alon = t.nlon[Eo["a_node"]] / 1e7
        alat = t.nlat[Eo["a_node"]] / 1e7
        inside = (alon >= bbox[0]) & (alon <= bbox[2]) & (alat >= bbox[1]) & (alat <= bbox[3])
        ok = np.isin(hw, list(hw_codes)) & inside & (Eo["length_m"] > 1)
        idx = own_idx[ok]
        if len(idx):
            cand.append((t, idx, E["length_m"][idx].astype(np.float64)))
    if not cand:
        raise RuntimeError("no eligible edges for sampling (check pairs.highways / bbox)")

    lens = np.concatenate([c[2] for c in cand])
    owner = np.concatenate([np.full(len(c[1]), i) for i, c in enumerate(cand)])
    local = np.concatenate([c[1] for c in cand])
    n = int(cfg_pairs["pool_size"])
    pick = rng.choice(len(lens), size=n, replace=True, p=lens / lens.sum())
    frac = rng.random(n)
    lon = np.empty(n); lat = np.empty(n); ele = np.full(n, np.nan); comp = np.empty(n, dtype=np.int64)
    for j, (g, f) in enumerate(zip(pick, frac)):
        t = cand[owner[g]][0]
        e = int(local[g])
        glon, glat, gele = t.edge_geometry(e)
        seg = haversine_m(glon[:-1], glat[:-1], glon[1:], glat[1:])
        cum = np.concatenate([[0.0], np.cumsum(seg)])
        s = f * cum[-1]
        i = min(int(np.searchsorted(cum, s, side="right")) - 1, len(seg) - 1)
        u = 0.0 if seg[i] <= 0 else (s - cum[i]) / seg[i]
        lon[j] = glon[i] + u * (glon[i + 1] - glon[i])
        lat[j] = glat[i] + u * (glat[i + 1] - glat[i])
        ele[j] = gele[i] + u * (gele[i + 1] - gele[i])
        comp[j] = dsu.find(offsets[t.tile_id] + int(t.edges[e]["a_node"]))
    keep = np.ones(n, dtype=bool)
    if cfg_pairs.get("min_ele_m") is not None:
        keep &= ~np.isnan(ele) & (ele >= float(cfg_pairs["min_ele_m"]))
    return lon[keep], lat[keep], ele[keep], comp[keep]


def random_pairs(tiles: list[Tile], cfg_pairs: dict, region_bbox: list[float], count: int | None = None,
                 seed: int | None = None) -> list[dict]:
    """Pairs with straight-line distance uniform in [min_km, max_km].

    The pool is drawn first and pairs sequentially, so with the same seed and tiles the first N
    pairs do not change when count grows.
    """
    seed = int(cfg_pairs["seed"] if seed is None else seed)
    count = int(cfg_pairs["count"] if count is None else count)
    rng = np.random.default_rng(seed)
    lon, lat, ele, comp = sample_pool(tiles, cfg_pairs, region_bbox, rng)
    if len(lon) < 2:
        raise RuntimeError("sampling pool is empty (min_ele_m too high?)")
    lo, hi = float(cfg_pairs["min_km"]) * 1000, float(cfg_pairs["max_km"]) * 1000
    same = bool(cfg_pairs.get("same_component", True))
    out, seen = [], set()
    attempts = 0
    while len(out) < count:
        attempts += 1
        if attempts > count * 200:
            raise RuntimeError(f"could only build {len(out)} of {count} pairs; relax min/max_km or filters")
        a = int(rng.integers(len(lon)))
        target = rng.uniform(lo, hi)
        d = haversine_m(lon[a], lat[a], lon, lat)
        tol = max(0.1 * target, 250.0)
        ok = (np.abs(d - target) <= tol) & (d >= lo) & (d <= hi)
        if same:
            ok &= comp == comp[a]
        cands = np.nonzero(ok)[0]
        if len(cands) == 0:
            continue
        b = int(cands[rng.integers(len(cands))])
        if (a, b) in seen:
            continue
        seen.add((a, b))
        out.append({
            "id": f"r{len(out) + 1:04d}", "kind": "random", "name": None,
            "points": [[round(float(lon[a]), 7), round(float(lat[a]), 7)],
                       [round(float(lon[b]), 7), round(float(lat[b]), 7)]],
            "beeline_km": round(float(d[b]) / 1000, 3),
            "start_ele_m": round(float(ele[a]), 1), "finish_ele_m": round(float(ele[b]), 1),
            "params": {},
        })
    return out


def reference_routes(path: str | Path | None) -> list[dict]:
    if not path or not Path(path).exists():
        return []
    data = yaml.safe_load(Path(path).read_text()) or {}
    out, names = [], set()
    for i, r in enumerate(data.get("routes") or []):
        name = str(r.get("name") or f"ref{i + 1}")
        if name in names:
            raise ValueError(f"{path}: duplicate route name {name!r}")
        names.add(name)
        pts = [r["start"], *(r.get("via") or []), r["finish"]]
        for p in pts:
            if len(p) != 2 or not (-180 <= p[0] <= 180 and -90 <= p[1] <= 90):
                raise ValueError(f"{path}: route {name}: bad point {p} (expected [lon, lat])")
        beeline = sum(float(haversine_m(a[0], a[1], b[0], b[1])) for a, b in zip(pts, pts[1:])) / 1000
        out.append({"id": f"ref:{name}", "kind": "reference", "name": name, "note": r.get("note"),
                    "points": [[float(p[0]), float(p[1])] for p in pts], "beeline_km": round(beeline, 3),
                    "params": {str(k): v for k, v in (r.get("params") or {}).items()}})
    return out


def save(routes: list[dict], path: str | Path, meta: dict | None = None) -> None:
    Path(path).write_text(json.dumps({"meta": meta or {}, "routes": routes}, ensure_ascii=False, indent=1))


def load(path: str | Path) -> list[dict]:
    path = Path(path)
    if path.suffix == ".csv":  # lon1,lat1,lon2,lat2[,...] like cord-route bench --pairs
        out = []
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            v = [float(x) for x in line.split(",")]
            pts = [[v[i], v[i + 1]] for i in range(0, len(v) - 1, 2)]
            out.append({"id": f"r{len(out) + 1:04d}", "kind": "random", "name": None, "points": pts, "params": {},
                        "beeline_km": round(float(haversine_m(pts[0][0], pts[0][1], pts[-1][0], pts[-1][1])) / 1000, 3)})
        return out
    return json.loads(path.read_text())["routes"]
