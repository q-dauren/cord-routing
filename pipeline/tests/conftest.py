"""Synthetic OSM fragment + synthetic DEM used by the tests.

Elevation field (exactly reproduced by bilinear interpolation because it is
linear):  h(lon, lat) = 1000 + 10000 * (lat - 43) + 5000 * (lon - 77)

Layout (tiles E076_N43, E077_N43, E078_N43; DEM only for E076/E077):

    n7 (76.998,43.108)
     |  way 2 footway                     loop: way 6 (n10..n13,n10)
    n6 gate (76.998,43.104)               long: way 7 n20..n26 (lat 43.115)
     |
 n1--n2--n3===|===n4--n5      way 1 path T2, member of an rwn hiking route
              lon 77     \\
                          n9  way 4 track access=private foot=yes
 excluded: way 3 (n7-n8, access=private), way 5 (motorway n30-n31)
 tile E078: way 8 (n40-n41-n42) crosses lon 79 -> cut at n41 (no DEM there)
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from cordgraph.config import config_from_dict

NODES = {
    1: (76.990, 43.100),
    2: (76.994, 43.100),
    3: (76.998, 43.100),
    4: (77.002, 43.100),
    5: (77.006, 43.100),
    6: (76.998, 43.104),
    7: (76.998, 43.108),
    8: (76.998, 43.112),
    9: (77.006, 43.104),
    10: (77.020, 43.110),
    11: (77.021, 43.110),
    12: (77.021, 43.111),
    13: (77.020, 43.111),
    # long way along lat 43.115, ~81 m per 0.001 deg lon
    20: (77.003, 43.115),
    21: (77.004, 43.115),
    22: (77.005, 43.115),
    23: (77.006, 43.115),
    24: (77.007, 43.115),
    25: (77.008, 43.115),
    26: (77.009, 43.115),
    30: (77.030, 43.120),
    31: (77.040, 43.120),
    40: (78.980, 43.200),
    41: (78.990, 43.200),
    42: (79.010, 43.200),
}
NODE_TAGS = {6: {"barrier": "gate"}}
WAYS = [
    (101, [1, 2, 3, 4, 5], {"highway": "path", "sac_scale": "mountain_hiking", "trail_visibility": "good",
                             "surface": "ground"}),
    (102, [3, 6, 7], {"highway": "footway", "surface": "asphalt", "bridge": "yes"}),
    (103, [7, 8], {"highway": "track", "access": "private"}),
    (104, [5, 9], {"highway": "track", "access": "private", "foot": "yes", "tracktype": "grade3"}),
    (105, [30, 31], {"highway": "motorway"}),
    (106, [10, 11, 12, 13, 10], {"highway": "path"}),
    (107, [20, 21, 22, 23, 24, 25, 26], {"highway": "path", "sac_scale": "T5"}),
    (108, [40, 41, 42], {"highway": "track"}),
]
RELATIONS = [(201, [101], {"type": "route", "route": "hiking", "network": "rwn"})]

DEM_TILES = [(76, 43), (77, 43)]


def elevation_field(lon, lat):
    return 1000.0 + 10000.0 * (np.asarray(lat) - 43.0) + 5000.0 * (np.asarray(lon) - 77.0)


def write_osm_xml(path: Path) -> None:
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<osm version="0.6" generator="cordgraph-tests" timestamp="2026-11-30T12:00:00Z">']
    for nid, (lon, lat) in sorted(NODES.items()):
        tags = NODE_TAGS.get(nid)
        attrs = f'id="{nid}" version="1" lat="{lat:.7f}" lon="{lon:.7f}"'
        if tags:
            out.append(f"  <node {attrs}>")
            out += [f'    <tag k="{k}" v="{v}"/>' for k, v in tags.items()]
            out.append("  </node>")
        else:
            out.append(f"  <node {attrs}/>")
    for wid, nds, tags in WAYS:
        out.append(f'  <way id="{wid}" version="1">')
        out += [f'    <nd ref="{n}"/>' for n in nds]
        out += [f'    <tag k="{k}" v="{v}"/>' for k, v in tags.items()]
        out.append("  </way>")
    for rid, members, tags in RELATIONS:
        out.append(f'  <relation id="{rid}" version="1">')
        out += [f'    <member type="way" ref="{m}" role=""/>' for m in members]
        out += [f'    <tag k="{k}" v="{v}"/>' for k, v in tags.items()]
        out.append("  </relation>")
    out.append("</osm>")
    path.write_text("\n".join(out), encoding="utf-8")


def write_dem(dem_dir: Path, n: int = 361) -> None:
    import rasterio
    from rasterio.transform import from_origin

    from cordgraph.dem import dem_path

    for lon0, lat0 in DEM_TILES:
        res = 1.0 / (n - 1)
        # pixel-is-area grid whose pixel centres cover [lon0, lon0+1] x [lat0, lat0+1]
        tr = from_origin(lon0 - res / 2, lat0 + 1 + res / 2, res, res)
        cols = lon0 + (np.arange(n)) * res
        rows = lat0 + 1 - (np.arange(n)) * res
        L, B = np.meshgrid(cols, rows)
        a = elevation_field(L, B).astype("float32")
        p = dem_path(dem_dir, "copernicus30", lon0, lat0)
        p.parent.mkdir(parents=True, exist_ok=True)
        with rasterio.open(p, "w", driver="GTiff", width=n, height=n, count=1, dtype="float32",
                           crs="EPSG:4326", transform=tr) as ds:
            ds.write(a, 1)


def make_config(tmp: Path, **graph) -> object:
    g = {"max_edge_length_m": 200.0, "include_osm_ids": True, "grid_size": 32}
    g.update(graph)
    return config_from_dict(
        {
            "region": {"name": "test", "bbox": [76.5, 43.0, 78.5, 43.5]},
            "osm": [str(tmp / "test.osm")],
            "dem": {"dir": str(tmp / "dem"), "sources": ["copernicus30"]},
            "output": {"dir": str(tmp / "out")},
            "graph": g,
            "elevation": {"hysteresis_m": 5.0, "sample_step_m": 15.0, "grade_window_m": 60.0},
        },
        base_dir=tmp,
    )


@pytest.fixture(scope="session")
def built(tmp_path_factory):
    """Run the whole pipeline on the synthetic data once."""
    from cordgraph.build import run_build

    tmp = tmp_path_factory.mktemp("synthetic")
    write_osm_xml(tmp / "test.osm")
    write_dem(tmp / "dem")
    cfg = make_config(tmp)
    manifest = run_build(cfg, download=False, build_time=1_780_000_000)
    return cfg, manifest
