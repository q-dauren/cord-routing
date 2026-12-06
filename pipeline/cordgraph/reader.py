"""Reference reader for CRDG tiles.

Written against FORMAT.md, independently of writer.py, and used by the tests,
the GeoJSON exporter and the stats command. It is also the executable
reference for the Swift reader.
"""

from __future__ import annotations

import math
import zlib
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import fmt
from .elevation import R_EARTH

E7 = 10_000_000


class FormatError(ValueError):
    pass


@dataclass(frozen=True)
class NodeRef:
    tile_id: int
    index: int


class Tile:
    def __init__(self, buf, path: str | None = None):
        self.path = path
        self.buf = buf
        mv = memoryview(buf)
        if len(mv) < fmt.HEADER_SIZE:
            raise FormatError("file shorter than header")
        vals = fmt.HEADER.unpack_from(mv, 0)
        h = dict(zip(fmt.HEADER_FIELDS, vals))
        if h["magic"] != fmt.MAGIC:
            raise FormatError(f"bad magic {h['magic']!r}")
        if h["version_major"] != fmt.VERSION_MAJOR:
            raise FormatError(f"unsupported major version {h['version_major']}")
        if h["file_size"] != len(mv):
            raise FormatError(f"file_size {h['file_size']} != actual {len(mv)}")
        self.header = h
        self.sections: dict[str, np.ndarray] = {}
        known = dict(fmt.SECTIONS)
        p = h["section_table_offset"]
        for _ in range(h["section_count"]):
            tag, es, off, count = fmt.SECTION.unpack_from(mv, p)
            p += fmt.SECTION.size
            tag = tag.decode("ascii")
            if off % fmt.ALIGN:
                raise FormatError(f"section {tag} not 8-byte aligned")
            if off + es * count > len(mv):
                raise FormatError(f"section {tag} out of bounds")
            if tag not in known:
                continue  # unknown sections are skipped (forward compatibility)
            dt = known[tag]
            if dt.itemsize != es:
                raise FormatError(f"section {tag}: element size {es}, expected {dt.itemsize}")
            self.sections[tag] = np.frombuffer(buf, dtype=dt, count=count, offset=off)
        s = self.sections
        for tag, _ in fmt.SECTIONS:
            if tag not in s and tag not in fmt.OPTIONAL_SECTIONS:
                raise FormatError(f"missing section {tag}")
        self.nlon, self.nlat, self.nele, self.nflg = s["NLON"], s["NLAT"], s["NELE"], s["NFLG"]
        self.nadj, self.adje = s["NADJ"], s["ADJE"]
        self.edges = s["EDGE"]
        self.plon, self.plat, self.pele = s["PLON"], s["PLAT"], s["PELE"]
        self.attrs = s["ATTR"]
        self.grdo, self.grde = s["GRDO"], s["GRDE"]
        self.noid = s.get("NOID")
        self.eway = s.get("EWAY")
        self._check_counts()

    # ------------------------------------------------------------------ io
    @classmethod
    def open(cls, path: str | Path) -> "Tile":
        path = Path(path)
        if path.name.endswith(".deflate"):
            return cls(zlib.decompress(path.read_bytes(), -15), str(path))  # raw DEFLATE
        mm = np.memmap(path, dtype=np.uint8, mode="r")
        return cls(mm, str(path))

    def _check_counts(self):
        h = self.header
        exp = {
            "NLON": h["node_count"], "NLAT": h["node_count"], "NELE": h["node_count"], "NFLG": h["node_count"],
            "NADJ": h["node_count"] + 1, "ADJE": h["adjacency_count"], "EDGE": h["edge_count"],
            "PLON": h["point_count"], "PLAT": h["point_count"], "PELE": h["point_count"],
            "ATTR": h["attr_count"], "GRDO": h["grid_cols"] * h["grid_rows"] + 1,
            "GRDE": h["cell_entry_count"], "NOID": h["node_count"], "EWAY": h["edge_count"],
        }
        for tag, arr in self.sections.items():
            if len(arr) != exp[tag]:
                raise FormatError(f"section {tag}: {len(arr)} elements, header says {exp[tag]}")

    # ------------------------------------------------------------- queries
    @property
    def tile_id(self) -> int:
        return self.header["tile_id"]

    @property
    def node_count(self) -> int:
        return self.header["node_count"]

    @property
    def edge_count(self) -> int:
        return self.header["edge_count"]

    def node_ref(self, i: int) -> NodeRef:
        return NodeRef(self.tile_id, int(i))

    def node_lonlat(self, i: int) -> tuple[float, float]:
        return self.nlon[i] / E7, self.nlat[i] / E7

    def node_elevation(self, i: int) -> float | None:
        v = int(self.nele[i])
        return None if v == fmt.ELE_MISSING else v / 2.0

    def outgoing(self, i: int):
        """Yield (edge_index, reverse, target NodeRef) for local node i."""
        for k in range(int(self.nadj[i]), int(self.nadj[i + 1])):
            ent = int(self.adje[k])
            e, rev = ent >> 1, ent & 1
            r = self.edges[e]
            if rev:
                yield e, True, NodeRef(int(r["a_tile"]), int(r["a_node"]))
            else:
                yield e, False, NodeRef(int(r["b_tile"]), int(r["b_node"]))

    def edge_cost_fields(self, e: int, reverse: bool) -> dict:
        """Length/gain/loss/grades as seen when travelling the edge in the given direction."""
        r = self.edges[e]
        if not reverse:
            return dict(length=float(r["length_m"]), gain=float(r["gain_m"]), loss=float(r["loss_m"]),
                        max_up=r["max_up_permille"] / 1000.0, max_down=r["max_down_permille"] / 1000.0)
        return dict(length=float(r["length_m"]), gain=float(r["loss_m"]), loss=float(r["gain_m"]),
                    max_up=r["max_down_permille"] / 1000.0, max_down=r["max_up_permille"] / 1000.0)

    def edge_geometry(self, e: int, reverse: bool = False):
        """(lon[], lat[], ele[] in m with NaN for missing) in travel direction."""
        r = self.edges[e]
        s, n = int(r["geom_start"]), int(r["geom_count"])
        lon = self.plon[s : s + n] / E7
        lat = self.plat[s : s + n] / E7
        ele = self.pele[s : s + n].astype(np.float64)
        ele[self.pele[s : s + n] == fmt.ELE_MISSING] = np.nan
        ele /= 2.0
        if reverse:
            return lon[::-1], lat[::-1], ele[::-1]
        return lon, lat, ele

    def attr(self, e: int) -> dict:
        a = self.attrs[int(self.edges[e]["attr_index"])]
        return {n: int(a[n]) for n in fmt.ATTR_FIELDS if not n.startswith("reserved")}

    def cell_of(self, lon_e7: int, lat_e7: int) -> tuple[int, int]:
        h = self.header
        cols, rows = h["grid_cols"], h["grid_rows"]
        c = (lon_e7 - h["min_lon_e7"]) * cols // (h["max_lon_e7"] - h["min_lon_e7"])
        r = (lat_e7 - h["min_lat_e7"]) * rows // (h["max_lat_e7"] - h["min_lat_e7"])
        return min(max(c, 0), cols - 1), min(max(r, 0), rows - 1)

    def cell_edges(self, c: int, r: int) -> np.ndarray:
        k = r * self.header["grid_cols"] + c
        return self.grde[int(self.grdo[k]) : int(self.grdo[k + 1])]

    def nearest_edge(self, lon: float, lat: float, max_dist_m: float = 1000.0):
        """Nearest edge to a point (algorithm from FORMAT.md "Nearest-edge query").

        Returns (edge_index, distance_m, segment_index, t, snapped_lon, snapped_lat)
        or None if nothing within max_dist_m.
        """
        h = self.header
        cols, rows = h["grid_cols"], h["grid_rows"]
        lon_e7, lat_e7 = int(round(lon * E7)), int(round(lat * E7))
        c0, r0 = self.cell_of(lon_e7, lat_e7)
        cos_lat = math.cos(math.radians(lat))
        m_per_deg = math.pi * R_EARTH / 180.0
        cell_w = (h["max_lon_e7"] - h["min_lon_e7"]) / E7 / cols * m_per_deg * cos_lat
        cell_h = (h["max_lat_e7"] - h["min_lat_e7"]) / E7 / rows * m_per_deg
        cell_min = min(cell_w, cell_h)
        best = None
        seen: set[int] = set()
        ring = 0
        while True:
            for r in range(r0 - ring, r0 + ring + 1):
                for c in range(c0 - ring, c0 + ring + 1):
                    if max(abs(r - r0), abs(c - c0)) != ring or not (0 <= r < rows and 0 <= c < cols):
                        continue
                    for e in self.cell_edges(c, r):
                        e = int(e)
                        if e in seen:
                            continue
                        seen.add(e)
                        res = self._point_edge_distance(e, lon, lat, cos_lat, m_per_deg)
                        if best is None or res[0] < best[1]:
                            best = (e,) + res
            # Anything in ring+1 or further is at least ring*cell_min away.
            bound = ring * cell_min
            if best is not None and best[1] <= bound:
                break
            if bound > max_dist_m or ring > max(cols, rows):
                break
            ring += 1
        if best is None or best[1] > max_dist_m:
            return None
        return best

    def _point_edge_distance(self, e, lon, lat, cos_lat, m_per_deg):
        r = self.edges[e]
        s, n = int(r["geom_start"]), int(r["geom_count"])
        # local equirectangular projection around the query point (metres)
        px = (self.plon[s : s + n] / E7 - lon) * m_per_deg * cos_lat
        py = (self.plat[s : s + n] / E7 - lat) * m_per_deg
        ax, ay, bx, by = px[:-1], py[:-1], px[1:], py[1:]
        dx, dy = bx - ax, by - ay
        L2 = dx * dx + dy * dy
        with np.errstate(invalid="ignore", divide="ignore"):
            t = np.where(L2 > 0, -(ax * dx + ay * dy) / L2, 0.0)
        t = np.clip(t, 0.0, 1.0)
        qx, qy = ax + t * dx, ay + t * dy
        d2 = qx * qx + qy * qy
        j = int(np.argmin(d2))
        tj = float(t[j])
        slon = self.plon[s + j] / E7 + tj * (self.plon[s + j + 1] - self.plon[s + j]) / E7
        slat = self.plat[s + j] / E7 + tj * (self.plat[s + j + 1] - self.plat[s + j]) / E7
        return float(math.sqrt(d2[j])), j, tj, slon, slat

    def validate(self) -> list[str]:
        """Structural invariants; returns a list of problems (empty = ok)."""
        p: list[str] = []
        h = self.header
        n, ne = h["node_count"], h["edge_count"]
        if len(self.nadj) and (self.nadj[0] != 0 or self.nadj[-1] != h["adjacency_count"]):
            p.append("NADJ does not start at 0 / end at adjacency_count")
        if np.any(np.diff(self.nadj.astype(np.int64)) < 0):
            p.append("NADJ not monotonic")
        if len(self.adje) and int((self.adje >> 1).max()) >= ne:
            p.append("ADJE edge index out of range")
        tid = h["tile_id"]
        E = self.edges
        if ne:
            if np.any((E["a_tile"] != tid) & (E["b_tile"] != tid)):
                p.append("edge with no endpoint in this tile")
            loc_a = E["a_tile"] == tid
            loc_b = E["b_tile"] == tid
            if np.any(E["a_node"][loc_a] >= n) or np.any(E["b_node"][loc_b] >= n):
                p.append("local node index out of range")
            end = E["geom_start"].astype(np.int64) + E["geom_count"]
            if end.max() > h["point_count"] or E["geom_count"].min() < 2:
                p.append("bad geometry range")
            if int(E["attr_index"].max()) >= h["attr_count"]:
                p.append("attr_index out of range")
            # endpoints of geometry coincide with nodes
            s = E["geom_start"].astype(np.int64)
            ia = np.flatnonzero(loc_a)
            if np.any(self.plon[s[ia]] != self.nlon[E["a_node"][ia]]) or np.any(self.plat[s[ia]] != self.nlat[E["a_node"][ia]]):
                p.append("first geometry point != node a")
            ib = np.flatnonzero(loc_b)
            last = s[ib] + E["geom_count"][ib].astype(np.int64) - 1
            if np.any(self.plon[last] != self.nlon[E["b_node"][ib]]) or np.any(self.plat[last] != self.nlat[E["b_node"][ib]]):
                p.append("last geometry point != node b")
        # every node coordinate lies in the tile bbox (half-open)
        if n:
            if (self.nlon.min() < h["min_lon_e7"] or self.nlon.max() >= h["max_lon_e7"]
                    or self.nlat.min() < h["min_lat_e7"] or self.nlat.max() >= h["max_lat_e7"]):
                p.append("node outside tile bbox")
        if self.grdo[-1] != h["cell_entry_count"]:
            p.append("GRDO last offset != cell_entry_count")
        return p
