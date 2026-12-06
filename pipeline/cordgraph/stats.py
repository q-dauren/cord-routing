"""Build statistics computed from the written tiles (via the reference reader)."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import numpy as np

from . import fmt
from . import tags as T
from .reader import Tile

_HW = T.reverse_lookup(T.HIGHWAY)
_SURF = T.reverse_lookup(T.SURFACE)
_VIS = T.reverse_lookup(T.TRAIL_VISIBILITY)
SAC_LABEL = {0: "none", 1: "T1", 2: "T2", 3: "T3", 4: "T4", 5: "T5", 6: "T6", 255: "unrecognised"}


def _name(table, v):
    return "none" if v == 0 else ("other" if v == 255 else table.get(v, f"#{v}"))


def collect(out_dir: str | Path) -> dict:
    out_dir = Path(out_dir)
    manifest = json.loads((out_dir / "manifest.json").read_text())
    tiles = []
    tot = Counter()
    sac_n, sac_km = Counter(), Counter()
    hw_km, surf_km, vis_km = Counter(), Counter(), Counter()
    route_km = 0.0
    edge_len_hist = Counter()
    max_gain = (0.0, None)
    for ti in manifest["tiles"]:
        t = Tile.open(out_dir / ti["file"])
        h = t.header
        E = t.edges
        own = E["a_tile"] == h["tile_id"]  # each edge is owned by the tile of its node a
        Eo = E[own]
        problems = t.validate()
        attrs = t.attrs[Eo["attr_index"]] if len(Eo) else t.attrs[:0]
        lens = Eo["length_m"].astype(np.float64)
        for v in np.unique(attrs["sac_scale"]) if len(Eo) else []:
            m = attrs["sac_scale"] == v
            sac_n[SAC_LABEL.get(int(v), str(v))] += int(m.sum())
            sac_km[SAC_LABEL.get(int(v), str(v))] += float(lens[m].sum()) / 1000
        for field_, table, ctr in (("highway", _HW, hw_km), ("surface", _SURF, surf_km),
                                   ("trail_visibility", _VIS, vis_km)):
            if len(Eo):
                for v in np.unique(attrs[field_]):
                    ctr[_name(table, int(v))] += float(lens[attrs[field_] == v].sum()) / 1000
        if len(Eo):
            route_km += float(lens[attrs["hiking_routes"] > 0].sum()) / 1000
            bins = np.digitize(lens, [10, 50, 100, 200, 400, 1000])
            labels = ["<10m", "10-50m", "50-100m", "100-200m", "200-400m", "400-1000m", ">=1000m"]
            for k, c in zip(*np.unique(bins, return_counts=True)):
                edge_len_hist[labels[k]] += int(c)
            i = int(np.argmax(np.maximum(Eo["gain_m"], Eo["loss_m"])))
            g = float(max(Eo["gain_m"][i], Eo["loss_m"][i]))
            if g > max_gain[0]:
                max_gain = (g, f"{ti['name']} edge {int(np.flatnonzero(own)[i])}")
        no_ele = int(((Eo["flags"] & T.EF_NO_ELEVATION) != 0).sum())
        part_ele = int(((Eo["flags"] & T.EF_PARTIAL_ELEVATION) != 0).sum())
        nodes_no_ele = int((t.nele == fmt.ELE_MISSING).sum())
        deg = np.diff(t.nadj.astype(np.int64))
        row = {
            "name": ti["name"],
            "nodes": h["node_count"],
            "edges_stored": h["edge_count"],
            "edges_owned": int(own.sum()),
            "edges_cross_tile": int(((E["flags"] & T.EF_CROSSES_TILE) != 0).sum()),
            "points": h["point_count"],
            "attr_records": h["attr_count"],
            "length_km": round(float(lens.sum()) / 1000, 1),
            "size_bytes": ti["size"],
            "deflate_bytes": ti["compressed"]["size"],
            "edges_no_elevation": no_ele,
            "edges_partial_elevation": part_ele,
            "nodes_no_elevation": nodes_no_ele,
            "isolated_nodes": int((deg == 0).sum()),
            "max_cell_entries": int(np.diff(t.grdo.astype(np.int64)).max()) if len(t.grdo) > 1 else 0,
            "validation_problems": problems,
        }
        tiles.append(row)
        for k in ("nodes", "edges_owned", "points", "size_bytes", "deflate_bytes", "edges_no_elevation",
                  "edges_partial_elevation", "nodes_no_elevation", "edges_cross_tile"):
            tot[k] += row[k]
        tot["length_km"] += row["length_km"]
    return {
        "region": manifest["region"],
        "dataset_id": manifest["dataset_id"],
        "osm_timestamp": manifest["osm_timestamp"],
        "totals": {k: (round(v, 1) if isinstance(v, float) else v) for k, v in tot.items()},
        "tiles": tiles,
        "sac_scale_edges": dict(sac_n),
        "sac_scale_km": {k: round(v, 1) for k, v in sac_km.items()},
        "highway_km": {k: round(v, 1) for k, v in sorted(hw_km.items(), key=lambda kv: -kv[1])},
        "surface_km": {k: round(v, 1) for k, v in sorted(surf_km.items(), key=lambda kv: -kv[1])},
        "trail_visibility_km": {k: round(v, 1) for k, v in sorted(vis_km.items(), key=lambda kv: -kv[1])},
        "hiking_route_km": round(route_km, 1),
        "edge_length_histogram": dict(edge_len_hist),
        "max_edge_gain_or_loss_m": {"value": round(max_gain[0], 1), "where": max_gain[1]},
        "build": manifest.get("build_stats", {}),
    }


def format_report(s: dict) -> str:
    L = []
    L.append(f"Region {s['region']['name']}  dataset {s['dataset_id']}  OSM {s['osm_timestamp']}")
    L.append("")
    L.append(f"{'tile':10} {'nodes':>9} {'edges':>9} {'x-tile':>7} {'points':>10} {'km':>9} "
             f"{'size MB':>8} {'defl MB':>8} {'noEle':>6} {'part':>5}")
    for r in s["tiles"]:
        L.append(f"{r['name']:10} {r['nodes']:9d} {r['edges_owned']:9d} {r['edges_cross_tile']:7d} "
                 f"{r['points']:10d} {r['length_km']:9.1f} {r['size_bytes'] / 1e6:8.2f} "
                 f"{r['deflate_bytes'] / 1e6:8.2f} {r['edges_no_elevation']:6d} {r['edges_partial_elevation']:5d}")
        if r["validation_problems"]:
            L.append(f"   !! {r['validation_problems']}")
    t = s["totals"]
    L.append(f"{'TOTAL':10} {t.get('nodes', 0):9d} {t.get('edges_owned', 0):9d} {t.get('edges_cross_tile', 0):7d} "
             f"{t.get('points', 0):10d} {t.get('length_km', 0):9.1f} {t.get('size_bytes', 0) / 1e6:8.2f} "
             f"{t.get('deflate_bytes', 0) / 1e6:8.2f} {t.get('edges_no_elevation', 0):6d} "
             f"{t.get('edges_partial_elevation', 0):5d}")
    L.append("")
    L.append("sac_scale (edges / km):")
    for k in ["none", "T1", "T2", "T3", "T4", "T5", "T6", "unrecognised"]:
        if k in s["sac_scale_edges"]:
            L.append(f"  {k:13} {s['sac_scale_edges'][k]:8d} {s['sac_scale_km'][k]:10.1f}")
    L.append("highway (km): " + ", ".join(f"{k} {v}" for k, v in s["highway_km"].items()))
    L.append("surface (km, top 10): " + ", ".join(f"{k} {v}" for k, v in list(s["surface_km"].items())[:10]))
    L.append("trail_visibility (km): " + ", ".join(f"{k} {v}" for k, v in s["trail_visibility_km"].items()))
    L.append(f"in hiking route relations: {s['hiking_route_km']} km")
    L.append("edge length histogram: " + ", ".join(f"{k} {v}" for k, v in s["edge_length_histogram"].items()))
    L.append(f"largest per-edge gain/loss: {s['max_edge_gain_or_loss_m']}")
    if s.get("build"):
        L.append("build counters: " + json.dumps(s["build"], ensure_ascii=False))
    return "\n".join(L)
