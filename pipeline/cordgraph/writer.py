"""Split a Graph into 1x1 degree tiles and write CRDG files."""

from __future__ import annotations

import logging
import zlib
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import fmt
from .graph import Graph
from .tileid import E7, tile_id

log = logging.getLogger(__name__)


@dataclass
class TileArrays:
    tx: int
    ty: int
    sections: dict  # tag -> numpy array
    header: dict


def _ele_half_m(h: np.ndarray) -> np.ndarray:
    out = np.full(h.shape, fmt.ELE_MISSING, np.int16)
    ok = ~np.isnan(h)
    out[ok] = np.clip(np.rint(h[ok] * 2.0), -32767, 32767).astype(np.int16)
    return out


def grid_cell(lon_e7: np.ndarray, lat_e7: np.ndarray, min_lon: int, min_lat: int, span_lon: int, span_lat: int,
              cols: int, rows: int):
    """(col, row) of the spatial-index cell, clamped into the grid. Row 0 is south."""
    c = (lon_e7.astype(np.int64) - min_lon) * cols // span_lon
    r = (lat_e7.astype(np.int64) - min_lat) * rows // span_lat
    return np.clip(c, 0, cols - 1), np.clip(r, 0, rows - 1)


def build_tile_arrays(g: Graph, coverage: list[tuple[int, int]], grid_size: int, include_osm_ids: bool) -> list[TileArrays]:
    node_tx = (g.node_lon.astype(np.int64) // E7).astype(np.int64)
    node_ty = (g.node_lat.astype(np.int64) // E7).astype(np.int64)
    # same formula as tileid.tile_id(), vectorised
    node_tid = (node_ty + 90) * 360 + (node_tx + 180)

    # local index of every node within its tile, using the in-tile sort order
    cols = rows = grid_size
    local = np.full(g.n_nodes, -1, np.int64)
    tile_nodes: dict[int, np.ndarray] = {}
    for tx, ty in coverage:
        tid = tile_id(tx, ty)
        idx = np.flatnonzero(node_tid == tid)
        min_lon, min_lat = tx * E7, ty * E7
        c, r = grid_cell(g.node_lon[idx], g.node_lat[idx], min_lon, min_lat, E7, E7, cols, rows)
        order = np.lexsort((g.node_osm[idx], g.node_lon[idx], g.node_lat[idx], r * cols + c))
        idx = idx[order]
        local[idx] = np.arange(len(idx))
        tile_nodes[tid] = idx
    if np.any(local < 0):
        raise RuntimeError("graph contains nodes outside the coverage tiles")

    edge_ta = node_tid[g.edge_a]
    edge_tb = node_tid[g.edge_b]

    out: list[TileArrays] = []
    for tx, ty in coverage:
        tid = tile_id(tx, ty)
        min_lon, min_lat = tx * E7, ty * E7
        nodes = tile_nodes[tid]
        eidx = np.flatnonzero((edge_ta == tid) | (edge_tb == tid))
        # order edges by the spatial cell of their first geometry point (clamped)
        c, r = grid_cell(g.vtx_lon[g.edge_v0[eidx]], g.vtx_lat[g.edge_v0[eidx]], min_lon, min_lat, E7, E7, cols, rows)
        eidx = eidx[np.lexsort((eidx, r * cols + c))]
        ne = len(eidx)
        nn = len(nodes)

        # attributes (deduplicated per tile)
        attr_index: dict = {}
        attr_rows: list = []
        e_attr = np.zeros(ne, np.uint16)
        for i, e in enumerate(eidx):
            a = g.edge_attr[e]
            k = attr_index.get(a)
            if k is None:
                k = len(attr_rows)
                if k > 0xFFFF:
                    raise RuntimeError("more than 65536 distinct attribute records in one tile")
                attr_index[a] = k
                attr_rows.append(a)
            e_attr[i] = k
        attrs = np.zeros(len(attr_rows), fmt.ATTR_DTYPE)
        for k, a in enumerate(attr_rows):
            attrs[k] = tuple(np.frombuffer(a.pack(), np.uint8))

        # geometry
        counts = (g.edge_v1[eidx] - g.edge_v0[eidx] + 1).astype(np.int64)
        if ne and counts.max() > 0xFFFF:
            raise RuntimeError("edge with more than 65535 points; lower max_edge_length_m")
        geom_start = np.zeros(ne, np.int64)
        if ne:
            geom_start[1:] = np.cumsum(counts)[:-1]
        if ne:
            gidx = np.concatenate([np.arange(g.edge_v0[e], g.edge_v1[e] + 1) for e in eidx])
        else:
            gidx = np.zeros(0, np.int64)
        plon = g.vtx_lon[gidx].astype("<i4")
        plat = g.vtx_lat[gidx].astype("<i4")
        pele = _ele_half_m(g.vtx_ele[gidx]).astype("<i2")

        # edge records
        er = np.zeros(ne, fmt.EDGE_DTYPE)
        er["a_node"] = local[g.edge_a[eidx]]
        er["b_node"] = local[g.edge_b[eidx]]
        er["a_tile"] = edge_ta[eidx]
        er["b_tile"] = edge_tb[eidx]
        er["geom_start"] = geom_start
        er["geom_count"] = counts
        er["attr_index"] = e_attr
        er["length_m"] = g.edge_len[eidx]
        er["gain_m"] = g.edge_gain[eidx]
        er["loss_m"] = g.edge_loss[eidx]
        er["max_up_permille"] = np.clip(np.rint(g.edge_up[eidx] * 1000), 0, 65535)
        er["max_down_permille"] = np.clip(np.rint(g.edge_down[eidx] * 1000), 0, 65535)
        er["flags"] = g.edge_flags[eidx]

        # adjacency (CSR): for every local node the incident edges of this tile
        src_local = []
        src_entry = []
        ia = np.flatnonzero(edge_ta[eidx] == tid)
        src_local.append(local[g.edge_a[eidx[ia]]])
        src_entry.append(ia.astype(np.int64) << 1)
        ib = np.flatnonzero(edge_tb[eidx] == tid)
        src_local.append(local[g.edge_b[eidx[ib]]])
        src_entry.append((ib.astype(np.int64) << 1) | 1)
        sl = np.concatenate(src_local)
        se = np.concatenate(src_entry)
        o = np.lexsort((se, sl))
        sl, se = sl[o], se[o]
        nadj = np.zeros(nn + 1, np.int64)
        np.add.at(nadj, sl + 1, 1)
        nadj = np.cumsum(nadj)

        # spatial index: every cell touched by the bbox of any segment of the edge
        cell_lists: list[np.ndarray] = []
        cell_edges: list[np.ndarray] = []
        if ne:
            pc, pr = grid_cell(plon, plat, min_lon, min_lat, E7, E7, cols, rows)
            for i in range(ne):
                s, n = int(geom_start[i]), int(counts[i])
                cc, rr = pc[s : s + n], pr[s : s + n]
                cells = set()
                for j in range(n - 1):
                    c0, c1 = sorted((int(cc[j]), int(cc[j + 1])))
                    r0, r1 = sorted((int(rr[j]), int(rr[j + 1])))
                    for rq in range(r0, r1 + 1):
                        base = rq * cols
                        for cq in range(c0, c1 + 1):
                            cells.add(base + cq)
                arr = np.fromiter(cells, np.int64, len(cells))
                cell_lists.append(arr)
                cell_edges.append(np.full(len(arr), i, np.int64))
            ac = np.concatenate(cell_lists)
            ae = np.concatenate(cell_edges)
            o = np.lexsort((ae, ac))
            ac, ae = ac[o], ae[o]
        else:
            ac = ae = np.zeros(0, np.int64)
        grdo = np.zeros(cols * rows + 1, np.int64)
        np.add.at(grdo, ac + 1, 1)
        grdo = np.cumsum(grdo)

        nflags = g.node_flags[nodes].copy()

        sections = {
            "NLON": g.node_lon[nodes].astype("<i4"),
            "NLAT": g.node_lat[nodes].astype("<i4"),
            "NELE": _ele_half_m(g.node_ele[nodes]).astype("<i2"),
            "NFLG": nflags.astype("<u2"),
            "NADJ": nadj.astype("<u4"),
            "ADJE": se.astype("<u4"),
            "EDGE": er,
            "PLON": plon,
            "PLAT": plat,
            "PELE": pele,
            "ATTR": attrs,
            "GRDO": grdo.astype("<u4"),
            "GRDE": ae.astype("<u4"),
        }
        if include_osm_ids:
            sections["NOID"] = g.node_osm[nodes].astype("<u8")
            sections["EWAY"] = g.edge_way[eidx].astype("<u8")
        header = {
            "tile_id": tid,
            "tile_lon": tx,
            "tile_lat": ty,
            "min_lon_e7": min_lon,
            "min_lat_e7": min_lat,
            "max_lon_e7": min_lon + E7,
            "max_lat_e7": min_lat + E7,
            "node_count": nn,
            "edge_count": ne,
            "adjacency_count": len(se),
            "point_count": len(plon),
            "attr_count": len(attrs),
            "grid_cols": cols,
            "grid_rows": rows,
            "cell_entry_count": len(ae),
            "flags": fmt.HF_HAS_OSM_IDS if include_osm_ids else 0,
        }
        out.append(TileArrays(tx, ty, sections, header))
    return out


def serialize_tile(t: TileArrays, meta: dict) -> bytes:
    """meta: osm_timestamp, build_timestamp, dataset_id, hysteresis_cm,
    max_edge_length_m, sample_step_dm, grade_window_dm."""
    tags = [tag for tag, _ in fmt.SECTIONS if tag in t.sections]
    table_off = fmt.HEADER_SIZE
    off = fmt.align(table_off + fmt.SECTION.size * len(tags))
    entries = []
    blobs = []
    for tag in tags:
        arr = np.ascontiguousarray(t.sections[tag])
        expected = dict(fmt.SECTIONS)[tag]
        if arr.dtype != expected:
            arr = arr.astype(expected)
        raw = arr.tobytes()
        entries.append((tag, arr.dtype.itemsize, off, len(arr)))
        blobs.append((off, raw))
        off = fmt.align(off + len(raw))
    file_size = off
    h = dict(t.header)
    h.update(meta)
    header = fmt.HEADER.pack(
        fmt.MAGIC,
        fmt.VERSION_MAJOR,
        fmt.VERSION_MINOR,
        fmt.HEADER_SIZE,
        h["flags"],
        h["tile_id"],
        h["tile_lon"],
        h["tile_lat"],
        len(tags),
        h["min_lon_e7"],
        h["min_lat_e7"],
        h["max_lon_e7"],
        h["max_lat_e7"],
        h["osm_timestamp"],
        h["build_timestamp"],
        h["dataset_id"],
        h["node_count"],
        h["edge_count"],
        h["adjacency_count"],
        h["point_count"],
        h["attr_count"],
        h["grid_cols"],
        h["grid_rows"],
        h["cell_entry_count"],
        h["hysteresis_cm"],
        h["max_edge_length_m"],
        file_size,
        table_off,
        h["sample_step_dm"],
        h["grade_window_dm"],
    )
    buf = bytearray(file_size)
    buf[: len(header)] = header
    p = table_off
    for tag, es, o, n in entries:
        buf[p : p + fmt.SECTION.size] = fmt.SECTION.pack(tag.encode("ascii"), es, o, n)
        p += fmt.SECTION.size
    for o, raw in blobs:
        buf[o : o + len(raw)] = raw
    return bytes(buf)


def deflate_raw(data: bytes, level: int = 9) -> bytes:
    """Raw DEFLATE (RFC 1951, no zlib header/trailer) - the format Apple's
    Compression framework calls COMPRESSION_ZLIB."""
    c = zlib.compressobj(level, zlib.DEFLATED, -15, 9)
    return c.compress(data) + c.flush()


def inflate_raw(data: bytes) -> bytes:
    return zlib.decompress(data, -15)


def write_tile(path: Path, data: bytes, level: int) -> tuple[int, int, bytes]:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    comp = deflate_raw(data, level)
    Path(str(path) + ".deflate").write_bytes(comp)
    return len(data), len(comp), comp

