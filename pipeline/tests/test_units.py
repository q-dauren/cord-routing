"""Unit tests: elevation filter, tile ids, tag encoding, DEM sampling."""

from __future__ import annotations

import math

import numpy as np
import pytest

from cordgraph import tags as T
from cordgraph.elevation import brouter_ascent, densify, max_grades
from cordgraph.tileid import parse_tile_name, tile_id, tile_name, tile_of_e7, tile_xy


def test_brouter_ascent_monotonic_and_noise():
    up = np.linspace(1000, 1100, 101)
    assert math.isclose(brouter_ascent(up, 5), 100.0)
    assert brouter_ascent(up[::-1], 5) == 0.0
    # +-2 m noise (4 m peak-to-peak) on a flat line: only the very first rise is counted
    noise = 1000 + 2 * np.array([0, 1, -1, 1, -1, 1, -1, 1, 0])
    assert brouter_ascent(noise, 5) == 2.0
    assert brouter_ascent(noise, 0) == pytest.approx(2 + 4 * 3)  # no filter: every rise counts
    # +-3 m noise (6 m peak-to-peak) exceeds a 5 m hysteresis by 1 m per oscillation
    noise3 = 1000 + 3 * np.array([0, 1, -1, 1, -1, 1, -1, 1, 0])
    assert brouter_ascent(noise3, 5) == pytest.approx(3 + 1 * 3)
    assert brouter_ascent(noise3, 10) == 3.0
    # a real 20 m dip is counted again
    dip = np.array([1000, 1050, 1030, 1060.0])
    assert brouter_ascent(dip, 5) == pytest.approx(50 + 30 - 5)  # buffer capped at -5 m
    assert brouter_ascent(dip, 10) == pytest.approx(50 + 30 - 10)


def test_brouter_reference_values():
    # hand-traced against BRouter RoutingEngine filtered-ascend loop (filter -10 m)
    h = np.array([100, 104, 101, 103, 90, 95, 120, 118, 125.0])
    # +4 (asc 4) | -3 ehb -3 | +2 ehb -1 | -13 ehb -10 (clamped) | +5 ehb -5 | +25 -> asc +20
    # | -2 ehb -2 | +7 -> asc +5
    assert brouter_ascent(h, 10) == pytest.approx(4 + 20 + 5)


def test_max_grades():
    d = np.array([0, 30, 60, 90, 120.0])
    h = np.array([0, 3, 6, 6, 0.0])
    up, down = max_grades(h, d, 60)
    assert up == pytest.approx(0.1) and down == pytest.approx(0.1)
    assert max_grades(np.array([0, 1.0]), np.array([0, 5.0]), 60) == (0.0, 0.0)


def test_densify_keeps_vertices():
    lon = np.array([77.0, 77.001, 77.01])
    lat = np.array([43.0, 43.0, 43.0])
    dl, dla, dd = densify(lon, lat, 15.0)
    for x in lon:
        assert np.any(np.isclose(dl, x, atol=1e-12, rtol=0))
    assert np.all(np.diff(dd) <= 15.0 + 1e-9)


def test_tile_ids():
    assert tile_name(76, 43) == "E076_N43"
    assert tile_name(-1, -1) == "W001_S01"
    assert parse_tile_name("W123_S45") == (-123, -45)
    assert tile_xy(tile_id(76, 43)) == (76, 43)
    assert tile_id(-180, -90) == 0 and tile_id(179, 89) == 64799
    assert tile_of_e7(770_000_000, 430_000_000) == (77, 43)  # border belongs to the east/north tile
    assert tile_of_e7(-1, -1) == (-1, -1)


def test_tag_encoding():
    a = T.encode_way({"highway": "path", "sac_scale": "demanding_alpine_hiking", "surface": "rock;scree",
                      "incline": "-15%", "oneway:foot": "-1", "ford": "stepping_stones", "seasonal": "summer"})
    assert a.highway == T.HIGHWAY["path"] and a.sac_scale == 5 and a.surface == T.SURFACE["rock"]
    assert a.incline == T.INCLINE_DOWN
    assert a.flags & T.AF_ONEWAY_FOOT_REVERSE and a.flags & T.AF_FORD and a.flags & T.AF_SEASONAL
    assert T.encode_way({"highway": "path", "sac_scale": "strange"}).sac_scale == T.OTHER
    assert T.encode_way({"highway": "path", "via_ferrata_scale": "3"}).via_ferrata_scale == 4
    assert len(a.pack()) == 16 and T.WayAttr.unpack(a.pack()) == a
    assert T.route_bits({"type": "route", "route": "hiking", "network": "iwn"}) == T.RT_IWN
    assert T.route_bits({"type": "route", "route": "bicycle", "network": "iwn"}) == 0
    f = T.encode_node({"barrier": "gate", "access": "private"}, {"yes"})
    assert f >> 8 == T.BARRIER["gate"] and f & T.NF_BARRIER_BLOCKS_FOOT
    assert not T.encode_node({"barrier": "gate", "access": "private", "foot": "yes"}, {"yes"}) & T.NF_BARRIER_BLOCKS_FOOT


def test_walkable_filter():
    from cordgraph.config import config_from_dict, way_is_walkable

    cfg = config_from_dict({"region": {"name": "x", "bbox": [0, 0, 1, 1]}})
    assert way_is_walkable({"highway": "path"}, cfg)
    assert not way_is_walkable({"highway": "motorway"}, cfg)
    assert not way_is_walkable({"highway": "trunk", "foot": "yes"}, cfg)
    assert not way_is_walkable({"highway": "track", "access": "no"}, cfg)
    assert way_is_walkable({"highway": "track", "access": "no", "foot": "permissive"}, cfg)
    assert not way_is_walkable({"highway": "path", "foot": "no"}, cfg)
    assert not way_is_walkable({"highway": "construction"}, cfg)
    with pytest.raises(ValueError):
        config_from_dict({"region": {"name": "x", "bbox": [0, 0, 1, 1]}, "filter": {"highway": ["nonsense"]}})


def test_config_tiles():
    from cordgraph.config import config_from_dict

    cfg = config_from_dict({"region": {"name": "x", "bbox": [75.4, 42.6, 78.9, 43.6]}})
    assert len(cfg.tiles) == 8 and (75, 42) in cfg.tiles and (78, 43) in cfg.tiles
    cfg = config_from_dict({"region": {"name": "x", "bbox": [76, 43, 77, 44]}})
    assert cfg.tiles == [(76, 43)]


def test_dem_bilinear(tmp_path):
    from conftest import elevation_field, write_dem
    from cordgraph.dem import DEM

    write_dem(tmp_path, n=121)
    dem = DEM(tmp_path, ["copernicus30"])
    rng = np.random.default_rng(0)
    lon = rng.uniform(76.7, 77.9999, 500)  # spans the E076/E077 border
    lat = rng.uniform(43.0, 43.3, 500)  # keeps the field inside the sane range
    h = dem.sample(lon, lat)
    assert np.allclose(h, elevation_field(lon, lat), atol=0.01)
    assert np.isnan(dem.sample(np.array([80.5]), np.array([43.5])))[0]


def test_split_points_respect_max_length():
    from cordgraph.graph import _split_points

    rng = np.random.default_rng(3)
    for _ in range(200):
        seg = rng.uniform(1, 60, rng.integers(2, 200))
        cum = np.concatenate([[0.0], np.cumsum(seg)])
        cuts = _split_points(cum, 400.0)
        assert cuts[0] == 0 and cuts[-1] == len(cum) - 1 and cuts == sorted(set(cuts))
        parts = np.diff(cum[cuts])
        assert np.all(parts <= 400.0 + 1e-9)
        assert len(parts) <= np.ceil(cum[-1] / 400.0) + 1  # not much finer than needed
    # one segment longer than the limit stays whole
    assert _split_points(np.array([0.0, 50.0, 950.0, 1000.0]), 400.0) == [0, 1, 2, 3]
