"""End-to-end tests on the synthetic OSM fragment (see conftest.py)."""

from __future__ import annotations

import hashlib
import json
import math

import numpy as np
import pytest

from cordgraph import tags as T
from cordgraph.elevation import haversine_m
from cordgraph.reader import NodeRef, Tile
from cordgraph.tileid import tile_id
from cordgraph.writer import inflate_raw

from conftest import NODES, elevation_field

TID76, TID77, TID78 = tile_id(76, 43), tile_id(77, 43), tile_id(78, 43)


@pytest.fixture(scope="module")
def tiles(built):
    cfg, manifest = built
    return {t["tile_id"]: Tile.open(cfg.out_dir / t["file"]) for t in manifest["tiles"]}


def osm_ids(t: Tile) -> set[int]:
    return {int(x) for x in t.noid}


def local_of(t: Tile, osm_id: int) -> int:
    i = np.flatnonzero(t.noid == osm_id)
    assert len(i) == 1, f"node {osm_id} not in tile {t.tile_id}"
    return int(i[0])


def resolve(tiles, ref: NodeRef) -> int:
    """OSM id of a node reference (lazy 'load' of the target tile)."""
    return int(tiles[ref.tile_id].noid[ref.index])


def edges_between(tiles, a: int, b: int):
    """All (tile, edge, reverse) going from OSM node a to OSM node b."""
    out = []
    for tid, t in tiles.items():
        if a not in osm_ids(t):
            continue
        for e, rev, target in t.outgoing(local_of(t, a)):
            if resolve(tiles, target) == b:
                out.append((t, e, rev))
    return out


def path_length(ids):
    lon = np.array([NODES[i][0] for i in ids])
    lat = np.array([NODES[i][1] for i in ids])
    return float(haversine_m(lon[:-1], lat[:-1], lon[1:], lat[1:]).sum())


# --------------------------------------------------------------- topology
def test_tiles_and_nodes(tiles):
    assert set(tiles) == {TID76, TID77, TID78}
    # graph nodes: ends, junctions, gate, tile-border vertices, split vertices
    assert osm_ids(tiles[TID76]) == {1, 2, 3, 6, 7}
    assert osm_ids(tiles[TID77]) == {4, 5, 9, 10, 12, 20, 22, 24, 26}
    assert osm_ids(tiles[TID78]) == {40, 41}
    for t in tiles.values():
        assert t.validate() == []


def test_filter_excludes(tiles):
    all_ids = set().union(*(osm_ids(t) for t in tiles.values()))
    assert 8 not in all_ids            # way 103: access=private without foot
    assert {30, 31}.isdisjoint(all_ids)  # motorway
    ways = set().union(*({int(w) for w in t.eway} for t in tiles.values()))
    assert ways == {101, 102, 104, 106, 107, 108}


def test_junction_degree_and_symmetry(tiles):
    t = tiles[TID76]
    n3 = local_of(t, 3)
    targets = sorted(resolve(tiles, ref) for _, _, ref in t.outgoing(n3))
    assert targets == [2, 4, 6]
    # every directed edge has its reverse at the other end
    for tid, tt in tiles.items():
        for i in range(tt.node_count):
            a = int(tt.noid[i])
            for e, rev, ref in tt.outgoing(i):
                b = resolve(tiles, ref)
                back = edges_between(tiles, b, a)
                assert back, f"no reverse for {a}->{b}"


def test_cross_tile_edge(tiles):
    fw = edges_between(tiles, 3, 4)
    bw = edges_between(tiles, 4, 3)
    assert len(fw) == 1 and len(bw) == 1
    t76, e76, rev76 = fw[0]
    t77, e77, rev77 = bw[0]
    assert t76.tile_id == TID76 and t77.tile_id == TID77
    assert not rev76 and rev77  # way direction is 3 -> 4
    r76, r77 = t76.edges[e76], t77.edges[e77]
    # the duplicated record is identical in both tiles
    for f in ("a_node", "b_node", "a_tile", "b_tile", "length_m", "gain_m", "loss_m", "geom_count", "flags"):
        assert r76[f] == r77[f], f
    assert r76["flags"] & T.EF_CROSSES_TILE
    assert t76.nflg[local_of(t76, 3)] & T.NF_TILE_BOUNDARY
    assert t77.nflg[local_of(t77, 4)] & T.NF_TILE_BOUNDARY
    assert np.array_equal(t76.edge_geometry(e76)[0], t77.edge_geometry(e77)[0])
    # spatial index of both tiles contains the edge
    for t, e in ((t76, e76), (t77, e77)):
        assert any(e in set(int(x) for x in t.cell_edges(c, r))
                   for c in range(t.header["grid_cols"]) for r in range(t.header["grid_rows"]))


def test_geometry_kept_as_intermediate_points(tiles):
    # node 2 is a split vertex (way 101 longer than 200 m between 1 and 3)
    t = tiles[TID76]
    assert t.nflg[local_of(t, 2)] & T.NF_SPLIT
    # long way 107 (6 x ~81 m) split into <=200 m parts at existing vertices
    t = tiles[TID77]
    lens = [float(t.edges[e]["length_m"]) for e in range(t.edge_count) if int(t.eway[e]) == 107]
    assert len(lens) == 3 and all(x <= 200.0 for x in lens)
    assert math.isclose(sum(lens), path_length([20, 21, 22, 23, 24, 25, 26]), rel_tol=1e-6)
    e = next(e for e in range(t.edge_count) if int(t.eway[e]) == 107)
    assert t.edges[e]["geom_count"] == 3  # 20,21,22
    assert t.edges[e]["flags"] & T.EF_SPLIT_PART


def test_closed_loop_split(tiles):
    t = tiles[TID77]
    loop = [e for e in range(t.edge_count) if int(t.eway[e]) == 106]
    assert len(loop) == 2
    for e in loop:
        r = t.edges[e]
        assert r["a_node"] != r["b_node"]
    assert math.isclose(sum(float(t.edges[e]["length_m"]) for e in loop), path_length([10, 11, 12, 13, 10]),
                        rel_tol=1e-6)


def test_lengths(tiles):
    (t, e, _), = edges_between(tiles, 3, 6)
    assert math.isclose(float(t.edges[e]["length_m"]), path_length([3, 6]), rel_tol=1e-6)
    (t, e, _), = edges_between(tiles, 1, 2)
    assert math.isclose(float(t.edges[e]["length_m"]), path_length([1, 2]), rel_tol=1e-6)


# --------------------------------------------------------------- elevation
def test_node_and_point_elevations(tiles):
    for tid in (TID76, TID77):
        t = tiles[tid]
        for i in range(t.node_count):
            lon, lat = t.node_lonlat(i)
            assert abs(t.node_elevation(i) - float(elevation_field(lon, lat))) <= 0.26
        for e in range(t.edge_count):
            lon, lat, ele = t.edge_geometry(e)
            assert np.all(np.abs(ele - elevation_field(lon, lat)) <= 0.26)


def test_gain_loss_and_grades(tiles):
    # east along lat: +5000 m per degree lon
    (t, e, rev), = edges_between(tiles, 3, 4)
    f = t.edge_cost_fields(e, rev)
    assert math.isclose(f["gain"], 5000 * 0.004, abs_tol=0.01) and f["loss"] == 0
    dist_deg_lon = haversine_m(77.0, 43.1, 77.001, 43.1) * 1000
    assert abs(f["max_up"] - 5000 / dist_deg_lon) < 0.002 and f["max_down"] == 0
    # reverse direction swaps gain/loss and grades
    (t, e, rev), = edges_between(tiles, 4, 3)
    f = t.edge_cost_fields(e, rev)
    assert math.isclose(f["loss"], 20.0, abs_tol=0.01) and f["gain"] == 0 and f["max_up"] == 0
    # north: +10000 m per degree lat
    (t, e, rev), = edges_between(tiles, 6, 7)
    f = t.edge_cost_fields(e, rev)
    assert math.isclose(f["gain"], 40.0, abs_tol=0.01)


def test_missing_elevation_flags(tiles):
    t = tiles[TID78]
    assert t.edge_count == 1
    assert t.edges[0]["flags"] & T.EF_NO_ELEVATION
    assert t.edges[0]["gain_m"] == 0 and t.edges[0]["loss_m"] == 0
    assert all(t.node_elevation(i) is None for i in range(t.node_count))
    assert all(t.nflg[i] & T.NF_NO_ELEVATION for i in range(t.node_count))
    # way 108 leaves the coverage between n41 and n42 -> cut at n41
    assert t.nflg[local_of(t, 41)] & T.NF_COVERAGE_CUT


# --------------------------------------------------------------- attributes
def test_attributes(tiles):
    (t, e, _), = edges_between(tiles, 1, 2)
    a = t.attr(e)
    assert a["highway"] == T.HIGHWAY["path"]
    assert a["sac_scale"] == 2
    assert a["trail_visibility"] == T.TRAIL_VISIBILITY["good"]
    assert a["surface"] == T.SURFACE["ground"]
    assert a["hiking_routes"] == T.RT_RWN
    (t, e, _), = edges_between(tiles, 3, 6)
    a = t.attr(e)
    assert a["highway"] == T.HIGHWAY["footway"] and a["flags"] & T.AF_BRIDGE and a["hiking_routes"] == 0
    (t, e, _), = edges_between(tiles, 5, 9)
    a = t.attr(e)
    assert a["access"] == T.ACCESS["private"] and a["foot"] == T.ACCESS["yes"] and a["tracktype"] == 3
    t = tiles[TID77]
    e = next(e for e in range(t.edge_count) if int(t.eway[e]) == 107)
    assert t.attr(e)["sac_scale"] == 5  # "T5" shorthand
    t = tiles[TID76]
    f = int(t.nflg[local_of(t, 6)])
    assert f >> 8 == T.BARRIER["gate"] and not f & T.NF_BARRIER_BLOCKS_FOOT


# --------------------------------------------------------------- spatial index
def test_nearest_edge_matches_brute_force(tiles):
    rng = np.random.default_rng(1)
    for tid in (TID76, TID77):
        t = tiles[tid]
        allpts = np.concatenate([np.stack(t.edge_geometry(e)[:2], 1) for e in range(t.edge_count)])
        lo, hi = allpts.min(0) - 0.003, allpts.max(0) + 0.003
        for _ in range(200):
            lon, lat = rng.uniform(lo, hi)
            got = t.nearest_edge(lon, lat, max_dist_m=50_000)
            cos_lat = math.cos(math.radians(lat))
            m = math.pi * 6371008.8 / 180
            best = min(t._point_edge_distance(e, lon, lat, cos_lat, m)[0] for e in range(t.edge_count))
            assert got is not None and math.isclose(got[1], best, rel_tol=1e-9, abs_tol=1e-6)


# --------------------------------------------------------------- write -> read
def test_roundtrip_against_writer_arrays(built):
    """Serialise TileArrays, parse with the reader, compare every section."""
    from cordgraph.dem import DEM
    from cordgraph.graph import build_graph
    from cordgraph.osm_reader import read_osm
    from cordgraph.writer import build_tile_arrays, serialize_tile

    cfg, manifest = built
    cov = cfg.tiles
    osm = read_osm(cfg.osm_files, cfg, set(cov))
    g = build_graph(osm, cfg, set(cov), DEM(cfg.dem_dir, cfg.dem_sources).sample)
    meta = dict(osm_timestamp=1_770_000_000, build_timestamp=1_780_000_000, dataset_id=0x0123456789ABCDEF,
                hysteresis_cm=500, max_edge_length_m=200, sample_step_dm=150, grade_window_dm=600)
    for ta in build_tile_arrays(g, cov, cfg.grid_size, True):
        data = serialize_tile(ta, meta)
        t = Tile(data)
        assert t.validate() == []
        for k, v in ta.header.items():
            assert t.header[k] == v, k
        for k, v in meta.items():
            assert t.header[k] == v, k
        assert t.header["magic"] == b"CRDG" and t.header["file_size"] == len(data)
        assert set(t.sections) == set(ta.sections)
        for tag, arr in ta.sections.items():
            got = t.sections[tag]
            assert got.dtype.itemsize == arr.dtype.itemsize
            assert got.tobytes() == np.ascontiguousarray(arr).astype(got.dtype).tobytes(), tag
            assert t.sections[tag].ctypes.data % 8 == 0 or len(got) == 0  # aligned in memory too
        # deflate transport round-trip
        from cordgraph.writer import deflate_raw
        assert inflate_raw(deflate_raw(data)) == data


def test_manifest_matches_files(built):
    cfg, manifest = built
    m2 = json.loads((cfg.out_dir / "manifest.json").read_text())
    assert m2 == json.loads(json.dumps(manifest))
    assert m2["format"] == "CRDG" and m2["format_version"] == "1.0"
    assert len(m2["dataset_id"]) == 16
    for ti in m2["tiles"]:
        raw = (cfg.out_dir / ti["file"]).read_bytes()
        comp = (cfg.out_dir / ti["compressed"]["file"]).read_bytes()
        assert len(raw) == ti["size"] and hashlib.sha256(raw).hexdigest() == ti["sha256"]
        assert len(comp) == ti["compressed"]["size"] and hashlib.sha256(comp).hexdigest() == ti["compressed"]["sha256"]
        assert inflate_raw(comp) == raw
        t = Tile(raw)
        assert f"{t.header['dataset_id']:016x}" == m2["dataset_id"]
        assert t.header["build_timestamp"] == 1_780_000_000
        # .deflate opens directly too
        assert Tile.open(cfg.out_dir / ti["compressed"]["file"]).header == t.header


def test_geojson_and_stats(built, tmp_path):
    from cordgraph.geojson_export import export
    from cordgraph.stats import collect, format_report

    cfg, manifest = built
    out = tmp_path / "t.geojson"
    n = export(cfg.out_dir / "E076_N43.crdg", out, include_nodes=True)
    gj = json.loads(out.read_text())
    assert n == len(gj["features"]) == 5 + 5
    line = next(f for f in gj["features"] if f["geometry"]["type"] == "LineString"
                and f["properties"]["osm_way"] == 102)
    assert line["properties"]["highway"] == "footway"
    assert "bridge" in line["properties"]["attr_flags"]
    assert len(line["geometry"]["coordinates"][0]) == 3  # lon, lat, ele
    s = collect(cfg.out_dir)
    assert s["totals"]["nodes"] == 16
    assert s["totals"]["edges_owned"] == 13
    assert s["totals"]["edges_no_elevation"] == 1
    assert s["sac_scale_edges"]["T2"] == 4 and s["sac_scale_edges"]["T5"] == 3
    assert "TOTAL" in format_report(s)
