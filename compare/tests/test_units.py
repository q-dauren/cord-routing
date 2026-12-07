import json
import math
import os
from functools import lru_cache
from pathlib import Path

import numpy as np
import pytest
import shapely
from shapely.geometry import LineString

from cordcompare import brouter, config, diff, metrics, pairs, profiles, report

ROOT = Path(__file__).resolve().parents[1]
CFG = ROOT / "config" / "zailiysky_alatau.yaml"


# ------------------------------------------------------------------ geo
def test_utm_epsg():
    assert metrics.utm_epsg(76.95, 43.25) == 32643          # Almaty
    assert metrics.utm_epsg(-3.7, 40.4) == 32630            # Madrid
    assert metrics.utm_epsg(-70.6, -33.4) == 32719          # Santiago (south)
    assert metrics.utm_epsg(7.0, 60.0) == 32632             # Norway exception
    assert metrics.utm_epsg(180.0, 0.0) == 32660


def test_segment_names():
    assert brouter.segment_name(77.0, 43.2) == "E75_N40.rd5"
    assert brouter.segment_name(-3.2, 40.4) == "W5_N40.rd5"
    assert brouter.segment_name(-0.5, -0.5) == "W5_S5.rd5"
    assert brouter.segments_for_bbox([75.4, 42.6, 78.9, 43.6]) == ["E75_N40.rd5"]
    assert brouter.segments_for_bbox([79.0, 44.0, 81.0, 46.0]) == ["E75_N40.rd5", "E75_N45.rd5", "E80_N40.rd5",
                                                                     "E80_N45.rd5"]
    assert brouter.segments_for_bbox([75.0, 40.0, 80.0, 45.0]) == ["E75_N40.rd5"]


def _brute_frechet(P, Q):
    @lru_cache(None)
    def c(i, j):
        d = float(np.hypot(*(P[i] - Q[j])))
        if i == 0 and j == 0:
            return d
        if i == 0:
            return max(c(0, j - 1), d)
        if j == 0:
            return max(c(i - 1, 0), d)
        return max(min(c(i - 1, j), c(i - 1, j - 1), c(i, j - 1)), d)
    return c(len(P) - 1, len(Q) - 1)


def _full_dp_frechet(P, Q):
    D = np.hypot(P[:, None, 0] - Q[None, :, 0], P[:, None, 1] - Q[None, :, 1])
    C = np.zeros_like(D)
    for i in range(len(P)):
        for j in range(len(Q)):
            if i == 0 and j == 0:
                C[i, j] = D[i, j]
            elif i == 0:
                C[i, j] = max(C[i, j - 1], D[i, j])
            elif j == 0:
                C[i, j] = max(C[i - 1, j], D[i, j])
            else:
                C[i, j] = max(min(C[i - 1, j], C[i - 1, j - 1], C[i, j - 1]), D[i, j])
    return C[-1, -1]


def test_discrete_frechet_matches_definition():
    rng = np.random.default_rng(3)
    for _ in range(100):
        n, m = rng.integers(1, 10, 2)
        P, Q = rng.normal(size=(n, 2)), rng.normal(size=(m, 2))
        assert metrics.discrete_frechet(P, Q) == pytest.approx(_brute_frechet(P, Q), abs=1e-12)
    # Larger case against the full-matrix DP. (GEOS 3.14 frechet_distance returns a different value
    # on this self-intersecting input, and is very slow on diverging lines: not used.)
    P = np.cumsum(rng.normal(size=(200, 2)), axis=0)
    Q = np.cumsum(rng.normal(size=(150, 2)), axis=0)
    assert metrics.discrete_frechet(P, Q) == pytest.approx(_full_dp_frechet(P, Q), abs=1e-12)
    # simple, non-crossing lines: GEOS agrees
    P = np.column_stack([np.linspace(0, 100, 60), np.zeros(60)])
    Q = np.column_stack([np.linspace(0, 100, 45), 5 + np.sin(np.linspace(0, 6, 45))])
    assert metrics.discrete_frechet(P, Q) == pytest.approx(shapely.frechet_distance(LineString(P), LineString(Q)))


def _ll(xy, epsg=32643):
    """Metric xy in UTM 43N -> lon/lat coords with elevation."""
    from pyproj import Transformer
    t = Transformer.from_crs(epsg, 4326, always_xy=True)
    lon, lat = t.transform(np.asarray(xy)[:, 0], np.asarray(xy)[:, 1])
    return [[a, b, 1000.0] for a, b in zip(lon, lat)]


X0, Y0 = 650000.0, 4790000.0


def test_compare_identical_and_offset_tracks():
    cfg = config.load(CFG)
    a = [(X0, Y0), (X0 + 1000, Y0), (X0 + 2000, Y0)]
    pts = [[c[0], c[1]] for c in _ll([a[0], a[-1]])]
    g, _ = metrics.compare_tracks(_ll(a), _ll(a), pts, cfg["metrics"])
    assert g["epsg"] == 32643
    assert g["overlap"] == pytest.approx(1.0)
    assert g["hausdorff_m"] == pytest.approx(0, abs=0.5)
    assert g["frechet_m"] == pytest.approx(0, abs=0.5)
    # parallel at 15 m: inside the 20 m buffer; at 50 m: outside
    for off, expect in ((15, 1.0), (50, 0.0)):
        b = [(x, y + off) for x, y in a]
        g, _ = metrics.compare_tracks(_ll(a), _ll(b), pts, cfg["metrics"])
        assert g["overlap"] == pytest.approx(expect, abs=0.01)
        assert g["hausdorff_m"] == pytest.approx(off, abs=1)


def test_compare_detour():
    """B leaves A for a 1 km detour in the middle of a 4 km line."""
    cfg = config.load(CFG)
    a = [(X0, Y0), (X0 + 4000, Y0)]
    b = [(X0, Y0), (X0 + 1500, Y0), (X0 + 1500, Y0 + 1000), (X0 + 2500, Y0 + 1000), (X0 + 2500, Y0), (X0 + 4000, Y0)]
    pts = [[c[0], c[1]] for c in _ll([a[0], a[-1]])]
    g, _ = metrics.compare_tracks(_ll(a), _ll(b), pts, cfg["metrics"])
    assert g["overlap_cord_in_brouter"] == pytest.approx(3000 / 4000, abs=0.02)       # A outside B: 1000 m
    assert g["overlap_brouter_in_cord"] == pytest.approx(3000 / 6000, abs=0.02)       # B outside A: 3000 m
    assert g["hausdorff_m"] == pytest.approx(1000, abs=5)
    assert g["frechet_m"] >= g["hausdorff_m"] - 5


def test_classify_thresholds():
    t = {"match": {"overlap_min": 0.9, "length_diff_pct_max": 5, "hausdorff_m_max": 150},
         "close": {"overlap_min": 0.7, "length_diff_pct_max": 15, "hausdorff_m_max": 1000}}
    assert metrics.classify({"overlap": 0.95, "length_diff_pct": 1, "hausdorff_m": 50}, t) == "match"
    assert metrics.classify({"overlap": 0.95, "length_diff_pct": 1, "hausdorff_m": 400}, t) == "close"
    assert metrics.classify({"overlap": 0.95, "length_diff_pct": -10, "hausdorff_m": 50}, t) == "close"
    assert metrics.classify({"overlap": 0.6, "length_diff_pct": 0, "hausdorff_m": 50}, t) == "diverge"


def test_route_metrics_failures():
    cfg = config.load(CFG)
    route = {"id": "x", "kind": "random", "points": [[77.0, 43.1], [77.01, 43.11]]}
    ok = {"status": "ok", "coords": [[77.0, 43.1, 1000], [77.01, 43.11, 1100]], "length_m": 1, "gain_m": 1,
          "duration_s": 1, "cost": 1}
    err = {"status": "error", "error": {"code": "no_route", "message": "x"}}
    assert metrics.route_metrics(route, ok, err, cfg.data)[0]["class"] == "cord_only"
    assert metrics.route_metrics(route, err, ok, cfg.data)[0]["class"] == "brouter_only"
    assert metrics.route_metrics(route, err, err, cfg.data)[0]["class"] == "both_failed"


# ------------------------------------------------------------------ brouter
GEOJSON = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {
    "creator": "BRouter-1.7.10", "track-length": "5710", "filtered ascend": "657", "plain-ascend": "614",
    "total-time": "6276", "total-energy": "0", "cost": "11575", "messages": [["Longitude"], ["1"]]},
    "geometry": {"type": "LineString", "coordinates": [[77.05, 43.15, 1698.0], [77.06, 43.16, 1700.25]]}}]}


def test_parse_geojson():
    r = brouter.parse_geojson(json.dumps(GEOJSON))
    assert (r["length_m"], r["gain_m"], r["duration_s"], r["cost"]) == (5710, 657, 6276, 11575)
    assert r["coords"][1] == [77.06, 43.16, 1700.25]


def test_error_classes():
    assert brouter.classify_error("datafile E80_N40.rd5 not found") == "missing_tiles"
    assert brouter.classify_error("from-position not mapped in existing datafile") == "point_too_far"
    assert brouter.classify_error("target island detected for section 0") == "no_route"


def test_params_and_cache_key(tmp_path):
    cfg = config.load(CFG)
    cfg.data["brouter"]["home"] = str(tmp_path)  # no local install needed for the key
    c = brouter.BRouterClient(cfg, tmp_path)
    url = c.url([[77.0, 43.0], [77.1, 43.1]], {"consider_elevation": True, "SAC_K1": 0.1})
    assert "profile:consider_elevation=1" in url and "profile:SAC_K1=0.1" in url   # booleans as 1/0
    k1 = c.cache_key([[77.0, 43.0], [77.1, 43.1]], {"consider_elevation": True})
    assert k1 == c.cache_key([[77.0, 43.0], [77.1, 43.1]], {"consider_elevation": 1})
    assert k1 != c.cache_key([[77.0, 43.0], [77.1, 43.1]], {})
    assert k1 != c.cache_key([[77.0, 43.0], [77.1, 43.2]], {"consider_elevation": 1})


def test_brf_defaults():
    d = profiles.brf_defaults(ROOT.parent / "hiking-mountain.brf")
    assert d["consider_elevation"] is False
    assert d["SAC_scale_limit"] == 3 and d["SAC_K2"] == 0.6 and d["uphillcostvalue"] == 7
    assert "downhillcost" not in d   # expressions are not literals


# ------------------------------------------------------------------ pairs
def test_reference_routes(tmp_path):
    p = tmp_path / "r.yaml"
    p.write_text("routes:\n  - name: a\n    start: [77.0, 43.1]\n    via: [[77.05, 43.12]]\n    finish: [77.1, 43.15]\n"
                 "    params: {consider_elevation: 1}\n")
    r = pairs.reference_routes(p)[0]
    assert r["id"] == "ref:a" and len(r["points"]) == 3 and r["params"] == {"consider_elevation": 1}
    p.write_text("routes:\n  - name: a\n    start: [43.1, 177.0]\n    finish: [77.1, 43.15]\n")
    with pytest.raises(ValueError):
        pairs.reference_routes(p)


TILES = Path(os.environ.get("CORD_TILES", ROOT.parent / "pipeline" / "build" / "zailiysky_alatau"))


@pytest.mark.skipif(not (TILES / "manifest.json").exists(), reason="real tiles not built")
def test_random_pairs_reproducible_and_in_range():
    cfg = config.load(CFG)
    tiles, _ = pairs.load_tiles(TILES)
    a = pairs.random_pairs(tiles, cfg["pairs"], cfg.bbox, count=20, seed=7)
    b = pairs.random_pairs(tiles, cfg["pairs"], cfg.bbox, count=25, seed=7)
    c = pairs.random_pairs(tiles, cfg["pairs"], cfg.bbox, count=20, seed=8)
    assert a == b[:20]                      # prefix-stable
    assert a != c
    for r in a:
        assert 1.0 <= r["beeline_km"] <= 15.0
        assert r["start_ele_m"] >= cfg["pairs"]["min_ele_m"]
        lon, lat = r["points"][0]
        assert cfg.bbox[0] <= lon <= cfg.bbox[2] and cfg.bbox[1] <= lat <= cfg.bbox[3]


# ------------------------------------------------------------------ summary / diff
def _row(i, cls, overlap, blen=1000.0):
    return {"id": f"r{i}", "kind": "random", "name": None, "points": [[77.0, 43.0], [77.1, 43.1]], "beeline_km": 5,
            "class": cls, "cord_status": "ok", "brouter_status": "ok", "overlap": overlap,
            "overlap_cord_in_brouter": overlap, "overlap_brouter_in_cord": overlap, "geom_len_cord_m": 1000.0,
            "geom_len_brouter_m": 1000.0, "hausdorff_m": 10.0, "frechet_m": 10.0, "length_diff_pct": 0.0,
            "gain_diff_pct": 0.0, "gain_diff_m": 0.0, "time_diff_pct": 0.0, "cost_diff_pct": 0.0,
            "brouter_length_m": blen, "cord_error": None}


def _meta(name, sap=1):
    return {"name": name, "label": None, "config": {"report": {"data_age_warn_days": 14}},
            "data": {"cord": {"osm_timestamp": "2026-12-05T00:00:00Z"},
                     "brouter": {"segments": [{"last_modified": "2026-12-07T00:00:00Z"}]}},
            "params": {"rows": [{"key": "SAC_scale_preferred", "cord": sap, "brouter": 1}], "cord_extensions": []},
            "cord_profile": "hiking-mountain"}


def _write_run(d: Path, rows, meta):
    import gzip
    d.mkdir()
    (d / "meta.json").write_text(json.dumps(meta))
    (d / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    with gzip.open(d / "tracks.json.gz", "wt") as f:
        json.dump({}, f)


def test_summary_and_diff(tmp_path):
    a_rows = [_row(1, "match", 1.0), _row(2, "match", 1.0), _row(3, "close", 0.8), _row(4, "diverge", 0.3)]
    b_rows = [_row(1, "match", 1.0), _row(2, "diverge", 0.2), _row(3, "match", 0.99), _row(4, "diverge", 0.36)]
    s = report.summarize(a_rows, _meta("a"))
    assert s["counts"]["match"] == 2 and s["shares"]["match"] == 0.5
    assert s["weighted_overlap"] == pytest.approx((1 + 1 + 0.8 + 0.3) / 4)
    assert not s["freshness"]["warning"] and s["freshness"]["diff_days"] == 2.0
    _write_run(tmp_path / "a", a_rows, _meta("a", 1))
    _write_run(tmp_path / "b", b_rows, _meta("b", 2))
    res = diff.compare(tmp_path / "a", tmp_path / "b", html=False, log=lambda *_: None)
    assert [d["id"] for d in res["worse"]] == ["r2"]
    assert [d["id"] for d in res["better"]] == ["r4", "r3"] or {d["id"] for d in res["better"]} == {"r3", "r4"}
    assert res["params_changes"] == [{"key": "cord:SAC_scale_preferred", "a": 1, "b": 2}]
    assert res["transitions"]["match"]["diverge"] == 1 and res["brouter_changed"] == 0


def test_freshness_warning():
    m = _meta("a")
    m["data"]["brouter"]["segments"][0]["last_modified"] = "2026-11-01T00:00:00Z"
    f = report.data_freshness(m)
    assert f["warning"] and f["diff_days"] == pytest.approx(-34.0)


# ------------------------------------------------------------------ diagnose
class _FakeIndex:
    """Graph = the line lat 43.0; anything farther than tol is off-graph."""
    def distance(self, lon, lat, max_m):
        d = abs(lat - 43.0) * 111_000
        return d if d <= max_m else None


def _diag_row(cls, **kw):
    r = {"class": cls, "cost_diff_pct": None, "cord_error": None, "brouter_error": None, "brouter_snap_m": [0, 0]}
    r.update(kw)
    return r


def test_diagnose_reasons():
    from cordcompare import diagnose as dg
    on = {"status": "ok", "coords": [[77.0 + i * 0.001, 43.0, 0] for i in range(20)]}
    off = {"status": "ok", "coords": [[77.0 + i * 0.001, 43.0 + (0.002 if 5 <= i < 15 else 0), 0] for i in range(20)]}
    idx = _FakeIndex()
    f, pts = dg.diagnose(_diag_row("diverge", cost_diff_pct=3.0), off, idx, 300, True)
    assert f["diag_reason"] == "data_gap" and f["brouter_offgraph_m"] > 700 and len(pts) == 10
    assert dg.diagnose(_diag_row("close", cost_diff_pct=0.2), on, idx, 300, True)[0]["diag_reason"] == "near_tie"
    assert dg.diagnose(_diag_row("close", cost_diff_pct=2.0), on, idx, 300, True)[0]["diag_reason"] == "cord_costlier"
    assert dg.diagnose(_diag_row("close", cost_diff_pct=-2.0), on, idx, 300, True)[0]["diag_reason"] == "cord_cheaper"
    assert dg.diagnose(_diag_row("close", cost_diff_pct=2.0), on, idx, 300, False)[0]["diag_reason"] == "params_differ"
    r = _diag_row("brouter_only", cord_error="point_too_far", brouter_snap_m=[865, 0])
    assert dg.diagnose(r, on, idx, 300, True)[0]["diag_reason"] == "excluded_way"
    r = _diag_row("brouter_only", cord_error="no_route")
    assert dg.diagnose(r, on, idx, 300, True)[0]["diag_reason"] == "cord_no_route"
    assert dg.diagnose(_diag_row("match"), on, idx, 300, True)[0]["diag_reason"] is None
