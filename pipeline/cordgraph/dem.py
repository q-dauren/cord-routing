"""DEM download and bilinear sampling.

Sources (per 1x1 degree tile, in order of preference from the config):

* ``copernicus30`` - Copernicus DEM GLO-30, public COG GeoTIFFs on AWS
  (https://registry.opendata.aws/copernicus-dem/), no account needed.
  File: ``<dem_dir>/copernicus30/Copernicus_DSM_COG_10_N43_00_E077_00_DEM.tif``
* ``srtm1_skadi`` - SRTM 1" (void-filled) in the "skadi" HGT layout of the
  public AWS Terrain Tiles bucket (https://registry.opendata.aws/terrain-tiles/).
  File: ``<dem_dir>/srtm1_skadi/N43E077.hgt``

Any GeoTIFF/HGT in EPSG:4326 works if you put it in those folders under those
names (e.g. SRTM downloaded by hand from USGS EarthExplorer).
"""

from __future__ import annotations

import gzip
import logging
import shutil
import urllib.error
import urllib.request
from collections import OrderedDict
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

COP_URL = "https://copernicus-dem-30m.s3.amazonaws.com/{name}/{name}.tif"
SKADI_URL = "https://elevation-tiles-prod.s3.amazonaws.com/skadi/{ns}/{ns}{ew}.hgt.gz"


def _ns(lat: int) -> str:
    return f"{'N' if lat >= 0 else 'S'}{abs(lat):02d}"


def _ew(lon: int) -> str:
    return f"{'E' if lon >= 0 else 'W'}{abs(lon):03d}"


def copernicus_name(lon: int, lat: int) -> str:
    return f"Copernicus_DSM_COG_10_{_ns(lat)}_00_{_ew(lon)}_00_DEM"


def dem_path(dem_dir: Path, source: str, lon: int, lat: int) -> Path:
    if source == "copernicus30":
        return dem_dir / "copernicus30" / f"{copernicus_name(lon, lat)}.tif"
    if source == "srtm1_skadi":
        return dem_dir / "srtm1_skadi" / f"{_ns(lat)}{_ew(lon)}.hgt"
    raise ValueError(f"unknown DEM source {source!r}")


def _download(url: str, dst: Path, gunzip: bool = False) -> bool:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".part")
    try:
        with urllib.request.urlopen(url, timeout=120) as r, open(tmp, "wb") as f:
            if gunzip:
                with gzip.GzipFile(fileobj=r) as g:
                    shutil.copyfileobj(g, f, 1 << 20)
            else:
                shutil.copyfileobj(r, f, 1 << 20)
    except urllib.error.HTTPError as e:
        tmp.unlink(missing_ok=True)
        if e.code in (403, 404):
            return False
        raise
    tmp.replace(dst)
    return True


def download_dem(dem_dir: Path, tiles: list[tuple[int, int]], sources: list[str], margin: int = 0) -> dict:
    """Download DEM tiles covering ``tiles`` plus ``margin`` degrees around them.

    The margin matters for bilinear interpolation at graph-tile borders.
    For every degree the first source that has data is downloaded; if the
    preferred source has no tile there (open water, gaps), the next one is
    tried. Returns {(lon, lat): source or None}.
    """
    need: set[tuple[int, int]] = set()
    for tx, ty in tiles:
        for dx in range(-margin, margin + 1):
            for dy in range(-margin, margin + 1):
                need.add((tx + dx, ty + dy))
    result: dict = {}
    for lon, lat in sorted(need):
        got = None
        for src in sources:
            dst = dem_path(dem_dir, src, lon, lat)
            if dst.exists() and dst.stat().st_size > 0:
                got = src
                break
            if src == "copernicus30":
                name = copernicus_name(lon, lat)
                ok = _download(COP_URL.format(name=name), dst)
            elif src == "srtm1_skadi":
                ok = _download(SKADI_URL.format(ns=_ns(lat), ew=_ew(lon)), dst, gunzip=True)
            else:
                raise ValueError(f"unknown DEM source {src!r}")
            if ok:
                log.info("DEM %s %s%s downloaded -> %s", src, _ns(lat), _ew(lon), dst)
                got = src
                break
            log.info("DEM %s has no tile %s%s", src, _ns(lat), _ew(lon))
        if got is None:
            log.warning("no DEM data for %s%s (all sources missing)", _ns(lat), _ew(lon))
        result[(lon, lat)] = got
    return result


class DEM:
    """Bilinear elevation sampler over a directory of 1x1 degree DEM tiles.

    Each DEM file is used on its native pixel grid (no resampling). The array
    is padded with a 1-pixel frame taken from the neighbouring files of the
    same source, so interpolation is seamless across degree borders. Points
    for which the preferred source yields no value (file missing, void) are
    sampled from the next source in the list. Arrays are kept in a small LRU
    cache, so memory stays bounded for big regions.
    """

    def __init__(self, dem_dir: Path, sources: list[str], cache_size: int = 6):
        self.dem_dir = Path(dem_dir)
        self.sources = list(sources)
        self.cache_size = cache_size
        self._cache: OrderedDict = OrderedDict()
        self.points_by_source: dict[str, int] = {s: 0 for s in self.sources}

    @staticmethod
    def _clean(a: np.ndarray, nodata) -> np.ndarray:
        a = a.astype(np.float32, copy=False)
        if nodata is not None and not np.isnan(nodata):
            a[a == nodata] = np.nan
        a[(a < -1000) | (a > 9000)] = np.nan  # HGT voids (-32768) etc.
        return a

    def _read_points(self, src: str, lon: np.ndarray, lat: np.ndarray) -> np.ndarray:
        """Nearest-pixel values of `src` at the given coordinates (NaN if no file)."""
        import rasterio
        from rasterio.transform import rowcol
        from rasterio.windows import Window

        out = np.full(lon.shape, np.nan, np.float32)
        tx = np.floor(lon).astype(np.int64)
        ty = np.floor(lat).astype(np.int64)
        for kx, ky in set(zip(tx.tolist(), ty.tolist())):
            p = dem_path(self.dem_dir, src, kx, ky)
            if not p.exists():
                continue
            m = (tx == kx) & (ty == ky)
            with rasterio.open(p) as ds:
                r, c = rowcol(ds.transform, lon[m], lat[m])
                r = np.clip(np.asarray(r), 0, ds.height - 1)
                c = np.clip(np.asarray(c), 0, ds.width - 1)
                r0, c0 = int(r.min()), int(c.min())
                win = Window(c0, r0, int(c.max()) - c0 + 1, int(r.max()) - r0 + 1)
                a = self._clean(ds.read(1, window=win), ds.nodata)
                out[m] = a[r - r0, c - c0]
        return out

    def _window(self, src: str, tx: int, ty: int):
        key = (src, tx, ty)
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        import rasterio
        from rasterio.transform import Affine

        p = dem_path(self.dem_dir, src, tx, ty)
        if not p.exists():
            win = None
        else:
            with rasterio.open(p) as ds:
                core = self._clean(ds.read(1), ds.nodata)
                t = ds.transform
            h, w = core.shape
            a = np.full((h + 2, w + 2), np.nan, np.float32)
            a[1:-1, 1:-1] = core
            pt = t @ Affine.translation(-1, -1)  # transform of the padded array
            # centres of the frame pixels
            rr = np.concatenate([np.zeros(w + 2), np.full(w + 2, h + 1), np.arange(1, h + 1), np.arange(1, h + 1)])
            cc = np.concatenate([np.arange(w + 2), np.arange(w + 2), np.zeros(h), np.full(h, w + 1)])
            xs = pt.c + (cc + 0.5) * pt.a
            ys = pt.f + (rr + 0.5) * pt.e
            a[rr.astype(np.int64), cc.astype(np.int64)] = self._read_points(src, xs, ys)
            win = (a, pt)
        self._cache[key] = win
        if len(self._cache) > self.cache_size:
            self._cache.popitem(last=False)
        return win

    def sample(self, lon: np.ndarray, lat: np.ndarray) -> np.ndarray:
        """Elevation (m, float64) at lon/lat degrees; NaN where no source has data."""
        lon = np.asarray(lon, dtype=np.float64)
        lat = np.asarray(lat, dtype=np.float64)
        out = np.full(lon.shape, np.nan)
        todo = np.ones(lon.shape, bool)
        for src in self.sources:
            if not todo.any():
                break
            idx = np.flatnonzero(todo)
            tx = np.floor(lon[idx]).astype(np.int64)
            ty = np.floor(lat[idx]).astype(np.int64)
            for kx, ky in set(zip(tx.tolist(), ty.tolist())):
                win = self._window(src, kx, ky)
                if win is None:
                    continue
                sel = idx[(tx == kx) & (ty == ky)]
                out[sel] = _bilinear(win[0], win[1], lon[sel], lat[sel])
            got = todo & ~np.isnan(out)
            self.points_by_source[src] += int(got.sum())
            todo &= np.isnan(out)
        return out


def _bilinear(a: np.ndarray, transform, lon: np.ndarray, lat: np.ndarray) -> np.ndarray:
    """Bilinear interpolation between pixel centres. NaN-aware: missing
    neighbours are dropped and the remaining weights renormalised."""
    x0, dx, y0, dy = transform.c, transform.a, transform.f, transform.e
    col = (lon - x0) / dx - 0.5
    row = (lat - y0) / dy - 0.5
    h, w = a.shape
    c0 = np.floor(col).astype(np.int64)
    r0 = np.floor(row).astype(np.int64)
    fc = col - c0
    fr = row - r0
    c0 = np.clip(c0, 0, w - 1)
    r0 = np.clip(r0, 0, h - 1)
    c1 = np.clip(c0 + 1, 0, w - 1)
    r1 = np.clip(r0 + 1, 0, h - 1)
    v = np.stack([a[r0, c0], a[r0, c1], a[r1, c0], a[r1, c1]]).astype(np.float64)
    wts = np.stack([(1 - fr) * (1 - fc), (1 - fr) * fc, fr * (1 - fc), fr * fc])
    valid = ~np.isnan(v)
    wsum = np.where(valid, wts, 0).sum(axis=0)
    vsum = np.where(valid, v * wts, 0).sum(axis=0)
    with np.errstate(invalid="ignore", divide="ignore"):
        res = vsum / wsum
    res[wsum < 1e-9] = np.nan
    return res
