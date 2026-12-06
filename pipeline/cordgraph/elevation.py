"""Edge length and elevation statistics.

Distances: haversine on a sphere with R = 6371008.8 m (mean Earth radius).

Elevation filter: a port of BRouter's "filtered ascend" (RoutingEngine,
``ehb`` buffer, see FORMAT.md "Elevation statistics"). Walking along the
profile, a buffer ``ehb`` accumulates height differences; whenever it goes
positive the excess is counted as ascent and the buffer is reset to 0; it is
never allowed to go below ``-hysteresis``. Small dips (shallower than the
hysteresis) therefore do not lead to the following rise being counted again,
which removes most of the DEM noise. Descent is the same filter applied to the
reversed profile, so ``reverse(gain, loss) == (loss, gain)`` exactly.
"""

from __future__ import annotations

import math

import numpy as np

R_EARTH = 6371008.8


def haversine_m(lon1, lat1, lon2, lat2):
    """Vectorised haversine distance in metres (degrees in)."""
    lon1 = np.radians(lon1)
    lat1 = np.radians(lat1)
    lon2 = np.radians(lon2)
    lat2 = np.radians(lat2)
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = np.sin(dlat / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin(dlon / 2) ** 2
    return 2 * R_EARTH * np.arcsin(np.sqrt(np.minimum(a, 1.0)))


def segment_lengths(lon: np.ndarray, lat: np.ndarray) -> np.ndarray:
    if len(lon) < 2:
        return np.zeros(0)
    return haversine_m(lon[:-1], lat[:-1], lon[1:], lat[1:])


def densify(lon: np.ndarray, lat: np.ndarray, step_m: float):
    """Insert points so that consecutive samples are <= step_m apart.

    Returns (lon, lat, cumdist) of the densified polyline; original vertices
    are kept. Interpolation is linear in lon/lat, which is accurate enough for
    segments of a few km.
    """
    seg = segment_lengths(lon, lat)
    if len(seg) == 0:
        return lon.copy(), lat.copy(), np.zeros(len(lon))
    n = np.maximum(1, np.ceil(seg / step_m).astype(np.int64))
    total = int(n.sum()) + 1
    out_lon = np.empty(total)
    out_lat = np.empty(total)
    out_d = np.empty(total)
    k = 0
    cum = 0.0
    for i in range(len(seg)):
        t = np.arange(n[i]) / n[i]
        out_lon[k : k + n[i]] = lon[i] + (lon[i + 1] - lon[i]) * t
        out_lat[k : k + n[i]] = lat[i] + (lat[i + 1] - lat[i]) * t
        out_d[k : k + n[i]] = cum + seg[i] * t
        k += n[i]
        cum += seg[i]
    out_lon[k] = lon[-1]
    out_lat[k] = lat[-1]
    out_d[k] = cum
    return out_lon, out_lat, out_d


def brouter_ascent(h: np.ndarray, hysteresis: float) -> float:
    """BRouter filtered ascend of a profile (metres), buffer starting at 0."""
    ascend = 0.0
    ehb = 0.0
    filt = -abs(hysteresis)
    for i in range(1, len(h)):
        ehb += h[i] - h[i - 1]
        if ehb > 0:
            ascend += ehb
            ehb = 0.0
        elif ehb < filt:
            ehb = filt
    return ascend


def fill_missing(h: np.ndarray, d: np.ndarray) -> tuple[np.ndarray, int]:
    """Linear interpolation over NaNs (constant extrapolation at the ends).
    Returns (filled, number_of_valid_samples)."""
    valid = ~np.isnan(h)
    nv = int(valid.sum())
    if nv == len(h) or nv == 0:
        return h, nv
    return np.interp(d, d[valid], h[valid]), nv


def max_grades(h: np.ndarray, d: np.ndarray, window_m: float) -> tuple[float, float]:
    """Steepest uphill and downhill grade (fraction, both >= 0) in the forward
    direction, measured over a horizontal baseline of at least ``window_m``.

    Edges shorter than the window use their full length as the baseline;
    edges shorter than 10 m report 0 (DEM resolution makes them meaningless).
    """
    total = d[-1] - d[0] if len(d) else 0.0
    if total < 10.0:
        return 0.0, 0.0
    if total <= window_m:
        g = (h[-1] - h[0]) / total
        return max(g, 0.0), max(-g, 0.0)
    # for each i, first j with d[j] - d[i] >= window
    j = np.searchsorted(d, d + window_m, side="left")
    ok = j < len(d)
    i = np.nonzero(ok)[0]
    j = j[ok]
    g = (h[j] - h[i]) / (d[j] - d[i])
    return float(max(g.max(), 0.0)), float(max(-g.min(), 0.0))


class EdgeElevation:
    __slots__ = ("length", "gain", "loss", "up", "down", "n_valid", "n_total", "point_ele")

    def __init__(self, length, gain, loss, up, down, n_valid, n_total, point_ele):
        self.length = length
        self.gain = gain
        self.loss = loss
        self.up = up
        self.down = down
        self.n_valid = n_valid
        self.n_total = n_total
        self.point_ele = point_ele


def edge_stats(
    lon: np.ndarray,
    lat: np.ndarray,
    sampler,
    step_m: float,
    hysteresis: float,
    window_m: float,
) -> EdgeElevation:
    """Compute length, filtered gain/loss and max grades of one polyline.

    ``sampler(lon, lat) -> elevations`` (NaN = missing). Elevations at the
    original vertices are returned in ``point_ele`` (unfilled, NaN preserved).
    """
    dl, dla, dd = densify(lon, lat, step_m)
    h = sampler(dl, dla)
    return stats_from_profile(lon, lat, dl, dla, dd, h, hysteresis, window_m)


def stats_from_profile(lon, lat, dl, dla, dd, h, hysteresis, window_m) -> EdgeElevation:
    length = float(dd[-1]) if len(dd) else 0.0
    # vertex elevations: densify keeps original vertices; find them by distance
    seg = segment_lengths(lon, lat)
    vd = np.concatenate([[0.0], np.cumsum(seg)])
    idx = np.searchsorted(dd, vd - 1e-6)
    idx = np.clip(idx, 0, len(dd) - 1)
    point_ele = h[idx]
    hf, nv = fill_missing(h, dd)
    if nv == 0:
        return EdgeElevation(length, 0.0, 0.0, 0.0, 0.0, 0, len(h), point_ele)
    gain = brouter_ascent(hf, hysteresis)
    loss = brouter_ascent(hf[::-1], hysteresis)
    up, down = max_grades(hf, dd, window_m)
    return EdgeElevation(length, gain, loss, up, down, nv, len(h), point_ele)


def to_half_metres(h: float) -> int:
    """Encode elevation (m) as int16 half-metres; NaN -> -32768."""
    if h is None or (isinstance(h, float) and math.isnan(h)):
        return -32768
    v = int(round(h * 2.0))
    return max(-32767, min(32767, v))
