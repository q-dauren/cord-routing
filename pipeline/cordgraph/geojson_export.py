"""Export a CRDG tile to GeoJSON for visual checks (geojson.io, QGIS)."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from . import tags as T
from .reader import Tile
from .tileid import tile_name, tile_xy

_HIGHWAY = T.reverse_lookup(T.HIGHWAY)
_SAC = {0: None, 1: "T1", 2: "T2", 3: "T3", 4: "T4", 5: "T5", 6: "T6", 255: "other"}
_SAC_NAME = T.reverse_lookup(T.SAC_SCALE)
_VIS = T.reverse_lookup(T.TRAIL_VISIBILITY)
_SURF = T.reverse_lookup(T.SURFACE)
_TRACK = T.reverse_lookup(T.TRACKTYPE)
_SMOOTH = T.reverse_lookup(T.SMOOTHNESS)
_ACCESS = T.reverse_lookup(T.ACCESS)
_BARRIER = T.reverse_lookup(T.BARRIER)


def _dec(table: dict, v: int):
    if v == 0:
        return None
    if v == T.OTHER:
        return "other"
    return table.get(v, f"#{v}")


def _bits(v: int, names: list[tuple[int, str]]) -> list[str]:
    return [n for b, n in names if v & b]


EDGE_FLAG_NAMES = [(T.EF_NO_ELEVATION, "no_elevation"), (T.EF_PARTIAL_ELEVATION, "partial_elevation"),
                   (T.EF_CROSSES_TILE, "crosses_tile"), (T.EF_SPLIT_PART, "split_part")]
ATTR_FLAG_NAMES = [(T.AF_BRIDGE, "bridge"), (T.AF_TUNNEL, "tunnel"), (T.AF_FORD, "ford"),
                   (T.AF_ONEWAY_FOOT, "oneway_foot"), (T.AF_ONEWAY_FOOT_REVERSE, "oneway_foot_reverse"),
                   (T.AF_INFORMAL, "informal"), (T.AF_AREA, "area"), (T.AF_SEASONAL, "seasonal")]
ROUTE_NAMES = [(T.RT_IWN, "iwn"), (T.RT_NWN, "nwn"), (T.RT_RWN, "rwn"), (T.RT_LWN, "lwn"), (T.RT_OTHER, "other")]
NODE_FLAG_NAMES = [(T.NF_TILE_BOUNDARY, "tile_boundary"), (T.NF_FORD, "ford"), (T.NF_STEPPING_STONES, "stepping_stones"),
                   (T.NF_BARRIER_BLOCKS_FOOT, "barrier_blocks_foot"), (T.NF_MOUNTAIN_PASS, "mountain_pass"),
                   (T.NF_NO_ELEVATION, "no_elevation"), (T.NF_SPLIT, "split"), (T.NF_COVERAGE_CUT, "coverage_cut")]


def ref_str(tile_id: int, idx: int) -> str:
    return f"{tile_name(*tile_xy(tile_id))}:{idx}"


def edge_properties(t: Tile, e: int) -> dict:
    r = t.edges[e]
    a = t.attr(e)
    props = {
        "edge": e,
        "a": ref_str(int(r["a_tile"]), int(r["a_node"])),
        "b": ref_str(int(r["b_tile"]), int(r["b_node"])),
        "highway": _dec(_HIGHWAY, a["highway"]),
        "sac_scale": _SAC.get(a["sac_scale"]),
        "sac_scale_name": _dec(_SAC_NAME, a["sac_scale"]),
        "trail_visibility": _dec(_VIS, a["trail_visibility"]),
        "surface": _dec(_SURF, a["surface"]),
        "tracktype": _dec(_TRACK, a["tracktype"]),
        "smoothness": _dec(_SMOOTH, a["smoothness"]),
        "foot": _dec(_ACCESS, a["foot"]),
        "access": _dec(_ACCESS, a["access"]),
        "via_ferrata_scale": None if a["via_ferrata_scale"] in (0, 255) else a["via_ferrata_scale"] - 1,
        "hiking_routes": _bits(a["hiking_routes"], ROUTE_NAMES),
        "incline": {0: None, 1: "up", 2: "down"}.get(a["incline"]),
        "attr_flags": _bits(a["flags"], ATTR_FLAG_NAMES),
        "length_m": round(float(r["length_m"]), 1),
        "gain_m": round(float(r["gain_m"]), 1),
        "loss_m": round(float(r["loss_m"]), 1),
        "max_up_pct": round(r["max_up_permille"] / 10.0, 1),
        "max_down_pct": round(r["max_down_permille"] / 10.0, 1),
        "edge_flags": _bits(int(r["flags"]), EDGE_FLAG_NAMES),
        "points": int(r["geom_count"]),
    }
    if t.eway is not None:
        props["osm_way"] = int(t.eway[e])
        props["osm_url"] = f"https://www.openstreetmap.org/way/{int(t.eway[e])}"
    return props


def tile_to_geojson(t: Tile, include_nodes: bool = False) -> dict:
    feats = []
    for e in range(t.edge_count):
        lon, lat, ele = t.edge_geometry(e)
        coords = [
            [round(float(x), 7), round(float(y), 7)] + ([] if np.isnan(z) else [round(float(z), 1)])
            for x, y, z in zip(lon, lat, ele)
        ]
        feats.append({"type": "Feature", "geometry": {"type": "LineString", "coordinates": coords},
                      "properties": edge_properties(t, e)})
    if include_nodes:
        for i in range(t.node_count):
            f = int(t.nflg[i])
            props = {
                "node": ref_str(t.tile_id, i),
                "elevation_m": t.node_elevation(i),
                "degree": int(t.nadj[i + 1] - t.nadj[i]),
                "flags": _bits(f, NODE_FLAG_NAMES),
                "barrier": _dec(_BARRIER, f >> 8),
            }
            if t.noid is not None:
                props["osm_node"] = int(t.noid[i])
            lon, lat = t.node_lonlat(i)
            feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]},
                          "properties": props})
    return {"type": "FeatureCollection", "features": feats}


def export(tile_path: str | Path, out_path: str | Path, include_nodes: bool = False) -> int:
    t = Tile.open(tile_path)
    gj = tile_to_geojson(t, include_nodes)
    Path(out_path).write_text(json.dumps(gj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return len(gj["features"])
