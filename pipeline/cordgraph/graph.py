"""Turn OSM ways into a routing graph with per-edge elevation statistics.

Graph nodes are OSM nodes that are
  * shared by two or more ways (or appear twice in one way),
  * first/last vertex of a way (or of the part of a way inside the coverage),
  * tagged barrier / ford / mountain pass (so routers can attach node costs),
  * on either side of a 1-degree tile border crossing (keeps cross-tile edges
    to one segment, so each tile's spatial index sees all geometry in it),
  * chosen to split long edges (max_edge_length_m) or closed loops.
All other vertices become edge geometry. Graph nodes are always real OSM
vertices; no coordinates are invented.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field

import numpy as np

from . import tags as T
from .config import Config
from .elevation import brouter_ascent, haversine_m, max_grades
from .osm_reader import OsmData
from .tileid import E7

log = logging.getLogger(__name__)


@dataclass
class Graph:
    # nodes (global numbering 0..N-1)
    node_osm: np.ndarray       # int64
    node_lon: np.ndarray       # int32 e7
    node_lat: np.ndarray       # int32 e7
    node_ele: np.ndarray       # float64 m (NaN = missing)
    node_flags: np.ndarray     # uint16
    # edges (global numbering 0..E-1); geometry in vertex arrays [v0, v1] inclusive
    edge_a: np.ndarray         # int64 global node index
    edge_b: np.ndarray
    edge_v0: np.ndarray        # index into vtx_* arrays
    edge_v1: np.ndarray
    edge_way: np.ndarray       # int64 osm way id
    edge_attr: list            # WayAttr
    edge_flags: np.ndarray     # uint16
    edge_len: np.ndarray       # float64 m
    edge_gain: np.ndarray
    edge_loss: np.ndarray
    edge_up: np.ndarray        # fraction
    edge_down: np.ndarray
    vtx_lon: np.ndarray        # int32 e7
    vtx_lat: np.ndarray
    vtx_ele: np.ndarray        # float64 m (NaN = missing)
    counters: dict = field(default_factory=dict)

    @property
    def n_nodes(self) -> int:
        return len(self.node_osm)

    @property
    def n_edges(self) -> int:
        return len(self.edge_a)


def _tile_key(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    return (x.astype(np.int64) // E7 + 180) * 1000 + (y.astype(np.int64) // E7 + 90)


def build_graph(osm: OsmData, cfg: Config, coverage: set[tuple[int, int]], sampler) -> Graph:
    nid = np.frombuffer(osm.node_ids, dtype=np.int64) if len(osm.node_ids) else np.zeros(0, np.int64)
    x = np.frombuffer(osm.lon, dtype=np.int32) if len(osm.lon) else np.zeros(0, np.int32)
    y = np.frombuffer(osm.lat, dtype=np.int32) if len(osm.lat) else np.zeros(0, np.int32)
    off = np.frombuffer(osm.offsets, dtype=np.int64)
    cnt: dict = {}

    tkey = _tile_key(x, y)
    cov_keys = np.array(sorted((tx + 180) * 1000 + (ty + 90) for tx, ty in coverage), dtype=np.int64)
    in_cov = np.isin(tkey, cov_keys)

    # ---- 1. pieces: maximal runs of in-coverage vertices, consecutive dups removed
    piece_way: list[int] = []
    piece_idx: list[np.ndarray] = []  # vertex indices into nid/x/y
    cut_nodes: set[int] = set()
    for w in range(len(osm.way_ids)):
        a, b = int(off[w]), int(off[w + 1])
        idx = np.arange(a, b)
        ids = nid[a:b]
        keep = np.ones(b - a, bool)
        keep[1:] = ids[1:] != ids[:-1]
        idx = idx[keep]
        cov = in_cov[idx]
        if cov.all():
            runs = [idx]
        else:
            runs = []
            edges_ = np.flatnonzero(np.diff(np.concatenate([[0], cov.view(np.int8), [0]])))
            for s, e in zip(edges_[::2], edges_[1::2]):
                run = idx[s:e]
                if s > 0:
                    cut_nodes.add(int(nid[run[0]]))
                if e < len(idx):
                    cut_nodes.add(int(nid[run[-1]]))
                runs.append(run)
        for run in runs:
            if len(run) >= 2:
                piece_way.append(w)
                piece_idx.append(run)
    cnt["way_pieces"] = len(piece_idx)
    if not piece_idx:
        raise RuntimeError("no walkable ways inside the region - check bbox and OSM files")

    allv = np.concatenate(piece_idx)
    all_ids = nid[allv]

    # ---- 2. graph node ids
    uniq, counts = np.unique(all_ids, return_counts=True)
    gn = [uniq[counts >= 2]]
    gn.append(np.array([nid[p[0]] for p in piece_idx] + [nid[p[-1]] for p in piece_idx], dtype=np.int64))
    special = np.array(
        [k for k, f in osm.node_flags.items() if f & (T.NF_FORD | T.NF_STEPPING_STONES | T.NF_MOUNTAIN_PASS) or f >> 8],
        dtype=np.int64,
    )
    gn.append(special[np.isin(special, uniq)])
    # tile border crossings inside pieces
    cross = []
    for p in piece_idx:
        k = tkey[p]
        ch = np.flatnonzero(k[1:] != k[:-1])
        if len(ch):
            cross.append(nid[p[ch]])
            cross.append(nid[p[ch + 1]])
    if cross:
        gn.append(np.concatenate(cross))
    graph_ids = np.unique(np.concatenate(gn))
    cnt["tile_border_crossings"] = int(sum(len(c) for c in cross) // 2)

    # segment lengths for every raw vertex pair (v, v+1)
    seg_len = np.zeros(len(nid))
    if len(nid) > 1:
        seg_len[:-1] = haversine_m(x[:-1] / E7, y[:-1] / E7, x[1:] / E7, y[1:] / E7)

    # ---- 3. split pieces into edges; vertices are copied into a new compact array
    split_ids: set[int] = set()
    is_gn_all = np.isin(all_ids, graph_ids)
    e_way: list[int] = []
    e_vidx: list[np.ndarray] = []
    e_split: list[bool] = []
    max_len = cfg.max_edge_length_m
    pos = 0
    n_loops = 0
    for w, p in zip(piece_way, piece_idx):
        isg = is_gn_all[pos : pos + len(p)]
        pos += len(p)
        brk = np.flatnonzero(isg)  # always contains 0 and len-1
        for s, e in zip(brk[:-1], brk[1:]):
            vi = p[s : e + 1]
            # segment lengths along this edge (vertices are consecutive in way order,
            # except where duplicates were removed - recompute in that case)
            if np.all(np.diff(vi) == 1):
                sl = seg_len[vi[:-1]]
            else:
                sl = haversine_m(x[vi[:-1]] / E7, y[vi[:-1]] / E7, x[vi[1:]] / E7, y[vi[1:]] / E7)
            parts = [(0, len(vi) - 1)]
            if nid[vi[0]] == nid[vi[-1]]:
                n_loops += 1
                if len(vi) < 4:
                    # degenerate loop (A,B,A): keep as two parallel edges via B
                    mid = 1
                else:
                    mid = len(vi) // 2
                parts = [(0, mid), (mid, len(vi) - 1)]
                split_ids.add(int(nid[vi[mid]]))
            for ps, pe in parts:
                sub = sl[ps:pe]
                total = float(sub.sum())
                did_split = False
                if total > max_len and pe - ps >= 2:
                    cuts = _split_points(np.concatenate([[0.0], np.cumsum(sub)]), max_len)
                    cuts = [ps + c for c in cuts]
                    if len(cuts) > 2:
                        did_split = True
                        for c in cuts[1:-1]:
                            split_ids.add(int(nid[vi[c]]))
                    segs = list(zip(cuts[:-1], cuts[1:]))
                else:
                    segs = [(ps, pe)]
                for a_, b_ in segs:
                    e_way.append(w)
                    e_vidx.append(vi[a_ : b_ + 1])
                    e_split.append(did_split)
    cnt["closed_loops_split"] = n_loops
    cnt["long_edge_split_nodes"] = len(split_ids)

    graph_ids = np.unique(np.concatenate([graph_ids, np.fromiter(split_ids, np.int64, len(split_ids))]))
    n_nodes = len(graph_ids)
    # first occurrence coordinates of each graph node
    order = np.argsort(all_ids, kind="stable")
    first_pos = order[np.searchsorted(all_ids[order], graph_ids)]
    node_lon = x[allv[first_pos]].astype(np.int32)
    node_lat = y[allv[first_pos]].astype(np.int32)

    node_flags = np.zeros(n_nodes, np.uint16)
    for k, f in osm.node_flags.items():
        i = np.searchsorted(graph_ids, k)
        if i < n_nodes and graph_ids[i] == k:
            node_flags[i] |= f
    for k in split_ids:
        node_flags[np.searchsorted(graph_ids, k)] |= T.NF_SPLIT
    for k in cut_nodes:
        i = np.searchsorted(graph_ids, k)
        if i < n_nodes and graph_ids[i] == k:
            node_flags[i] |= T.NF_COVERAGE_CUT

    # ---- 4. compact edge geometry
    n_edges = len(e_vidx)
    lens = np.array([len(v) for v in e_vidx], dtype=np.int64)
    edge_v0 = np.zeros(n_edges, np.int64)
    edge_v0[1:] = np.cumsum(lens)[:-1]
    edge_v1 = edge_v0 + lens - 1
    gv = np.concatenate(e_vidx)
    vtx_lon = x[gv].astype(np.int32)
    vtx_lat = y[gv].astype(np.int32)
    vtx_id = nid[gv]
    edge_a = np.searchsorted(graph_ids, vtx_id[edge_v0])
    edge_b = np.searchsorted(graph_ids, vtx_id[edge_v1])
    assert np.all(graph_ids[edge_a] == vtx_id[edge_v0]) and np.all(graph_ids[edge_b] == vtx_id[edge_v1])
    edge_way = np.frombuffer(osm.way_ids, dtype=np.int64)[np.array(e_way, dtype=np.int64)]
    edge_attr = [osm.way_attr[w].with_routes(osm.route_bits.get(int(osm.way_ids[w]), 0)) for w in e_way]
    edge_flags = np.zeros(n_edges, np.uint16)
    edge_flags[np.array(e_split, bool)] |= T.EF_SPLIT_PART
    ta = _tile_key(node_lon[edge_a], node_lat[edge_a])
    tb = _tile_key(node_lon[edge_b], node_lat[edge_b])
    crosses = ta != tb
    edge_flags[crosses] |= T.EF_CROSSES_TILE
    node_flags[edge_a[crosses]] |= T.NF_TILE_BOUNDARY
    node_flags[edge_b[crosses]] |= T.NF_TILE_BOUNDARY

    cnt["nodes"] = n_nodes
    cnt["edges"] = n_edges
    cnt["vertices"] = len(vtx_lon)
    cnt["edges_crossing_tiles"] = int(crosses.sum())
    log.info("graph: %d nodes, %d edges, %d geometry points", n_nodes, n_edges, len(vtx_lon))

    # ---- 5. elevation
    el = compute_elevation(vtx_lon, vtx_lat, edge_v0, edge_v1, sampler, cfg)
    vtx_ele, e_len, gain, loss, up, down, n_valid, n_total = el
    edge_flags[n_valid == 0] |= T.EF_NO_ELEVATION
    edge_flags[(n_valid > 0) & (n_valid < n_total)] |= T.EF_PARTIAL_ELEVATION
    node_ele = sampler(node_lon / E7, node_lat / E7)
    node_flags[np.isnan(node_ele)] |= T.NF_NO_ELEVATION

    return Graph(
        node_osm=graph_ids,
        node_lon=node_lon,
        node_lat=node_lat,
        node_ele=node_ele,
        node_flags=node_flags,
        edge_a=edge_a,
        edge_b=edge_b,
        edge_v0=edge_v0,
        edge_v1=edge_v1,
        edge_way=edge_way,
        edge_attr=edge_attr,
        edge_flags=edge_flags,
        edge_len=e_len,
        edge_gain=gain,
        edge_loss=loss,
        edge_up=up,
        edge_down=down,
        vtx_lon=vtx_lon,
        vtx_lat=vtx_lat,
        vtx_ele=vtx_ele,
        counters=cnt,
    )


def _split_points(cum: np.ndarray, max_len: float) -> list[int]:
    """Vertex indices (including first and last) splitting a polyline with
    cumulative lengths `cum` into parts of at most `max_len` metres, as equal
    as the vertices allow. A single segment longer than max_len stays whole."""
    last = len(cum) - 1
    cuts = [0]
    prev = 0
    while cum[last] - cum[prev] > max_len:
        remaining = cum[last] - cum[prev]
        k = math.ceil(remaining / max_len)
        target = cum[prev] + remaining / k
        # candidates: vertices after prev that keep this part <= max_len
        hi = int(np.searchsorted(cum, cum[prev] + max_len, side="right")) - 1
        if hi <= prev:
            c = prev + 1  # next segment alone is longer than max_len
        else:
            cand = np.arange(prev + 1, hi + 1)
            c = int(cand[np.argmin(np.abs(cum[cand] - target))])
        if c >= last:
            break
        cuts.append(c)
        prev = c
    cuts.append(last)
    return cuts


def compute_elevation(vtx_lon, vtx_lat, edge_v0, edge_v1, sampler, cfg: Config):
    """Densify every edge to <= sample_step_m, sample the DEM once for all
    samples, then compute length, BRouter-filtered gain/loss and max grades
    per edge. Returns per-vertex elevations too."""
    n_edges = len(edge_v0)
    lon = vtx_lon.astype(np.float64) / E7
    lat = vtx_lat.astype(np.float64) / E7
    nv = len(lon)
    # segment i = (i, i+1) is valid if i is not the last vertex of an edge
    seg_ok = np.ones(nv, bool)
    seg_ok[edge_v1] = False
    seg_len = np.zeros(nv)
    seg_len[:-1] = haversine_m(lon[:-1], lat[:-1], lon[1:], lat[1:])
    seg_len[~seg_ok] = 0.0
    nsub = np.where(seg_ok, np.maximum(1, np.ceil(seg_len / cfg.sample_step_m)), 1).astype(np.int64)
    # each vertex contributes nsub samples if it starts a segment, else 1 (edge end)
    start = np.zeros(nv + 1, np.int64)
    start[1:] = np.cumsum(nsub)
    total = int(start[-1])
    owner = np.repeat(np.arange(nv), nsub)
    k = np.arange(total) - start[owner]
    t = np.where(seg_ok[owner], k / nsub[owner], 0.0)
    nxt = np.minimum(owner + 1, nv - 1)
    s_lon = lon[owner] + (lon[nxt] - lon[owner]) * t
    s_lat = lat[owner] + (lat[nxt] - lat[owner]) * t
    s_d_in_seg = seg_len[owner] * t
    log.info("elevation: sampling %d DEM points", total)
    h = sampler(s_lon, s_lat)
    vtx_ele = h[start[:-1]]  # sample at t=0 of each vertex

    e_len = np.zeros(n_edges)
    gain = np.zeros(n_edges)
    loss = np.zeros(n_edges)
    up = np.zeros(n_edges)
    down = np.zeros(n_edges)
    n_valid = np.zeros(n_edges, np.int64)
    n_total = np.zeros(n_edges, np.int64)
    hyst = cfg.hysteresis_m
    win = cfg.grade_window_m
    for e in range(n_edges):
        v0, v1 = int(edge_v0[e]), int(edge_v1[e])
        s0, s1 = int(start[v0]), int(start[v1]) + 1  # samples of this edge
        sl = seg_len[v0:v1]
        el = float(sl.sum())
        e_len[e] = el
        hh = h[s0:s1]
        # cumulative distance of samples
        cs = np.concatenate([[0.0], np.cumsum(sl)])
        dd = cs[owner[s0:s1] - v0] + s_d_in_seg[s0:s1]
        valid = ~np.isnan(hh)
        nvld = int(valid.sum())
        n_valid[e] = nvld
        n_total[e] = len(hh)
        if nvld == 0:
            continue
        if nvld < len(hh):
            hh = np.interp(dd, dd[valid], hh[valid])
        gain[e] = brouter_ascent(hh, hyst)
        loss[e] = brouter_ascent(hh[::-1], hyst)
        up[e], down[e] = max_grades(hh, dd, win)
    return vtx_ele, e_len, gain, loss, up, down, n_valid, n_total
