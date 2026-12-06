"""Read walkable ways, relevant node tags and hiking routes from .osm.pbf files."""

from __future__ import annotations

import logging
from array import array
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import osmium
import osmium.filter

from . import tags as T
from .config import Config, way_is_walkable
from .tileid import E7

log = logging.getLogger(__name__)


@dataclass
class OsmData:
    # Flat storage of kept ways: way i has vertices [offsets[i], offsets[i+1])
    way_ids: array = field(default_factory=lambda: array("q"))
    way_attr: list = field(default_factory=list)  # WayAttr per way (before routes)
    offsets: array = field(default_factory=lambda: array("q", [0]))
    node_ids: array = field(default_factory=lambda: array("q"))
    lon: array = field(default_factory=lambda: array("i"))
    lat: array = field(default_factory=lambda: array("i"))
    node_flags: dict = field(default_factory=dict)  # osm node id -> u16 flags
    route_bits: dict = field(default_factory=dict)  # osm way id -> hiking route bits
    timestamps: dict = field(default_factory=dict)  # file -> unix seconds or None
    counters: dict = field(default_factory=dict)

    @property
    def n_ways(self) -> int:
        return len(self.way_ids)


def pbf_timestamp(path: Path) -> int | None:
    """osmosis_replication_timestamp from the PBF header (unix seconds, UTC)."""
    try:
        reader = osmium.io.Reader(str(path), osmium.osm.osm_entity_bits.NOTHING)
        try:
            ts = reader.header().get("osmosis_replication_timestamp")
        finally:
            reader.close()
    except Exception:  # pragma: no cover - depends on file
        return None
    if not ts:
        return None
    ts = ts.replace("Z", "+00:00")
    try:
        return int(datetime.fromisoformat(ts).astimezone(timezone.utc).timestamp())
    except ValueError:
        return None


def read_osm(files: list[Path], cfg: Config, coverage: set[tuple[int, int]]) -> OsmData:
    """Read all files. A way is kept if it is walkable (config filter) and at
    least one of its vertices lies in a coverage tile. Ways present in several
    files (border overlap of extracts) are kept once, highest version wins."""
    data = OsmData()
    seen_way: dict[int, tuple[int, int]] = {}  # way id -> (version, index)
    foot_ok = set(cfg.foot_override)
    cnt = {"ways_highway": 0, "ways_rejected_filter": 0, "ways_outside": 0, "ways_kept": 0,
           "ways_duplicate": 0, "vertices_missing_location": 0}
    replaced: set[int] = set()

    for path in files:
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(f"OSM file not found: {path}")
        data.timestamps[str(path)] = pbf_timestamp(path)
        log.info("reading %s", path)
        fp = (
            osmium.FileProcessor(str(path))
            .with_locations()
            .with_filter(osmium.filter.KeyFilter("highway", "barrier", "ford", "mountain_pass", "natural", "route"))
        )
        for o in fp:
            if o.is_node():
                tg = o.tags
                if "barrier" in tg or "ford" in tg or "mountain_pass" in tg or tg.get("natural") == "saddle":
                    f = T.encode_node(dict(tg), foot_ok)
                    if f:
                        data.node_flags[o.id] = f
            elif o.is_way():
                hw = o.tags.get("highway")
                if hw is None:
                    continue
                cnt["ways_highway"] += 1
                tg = dict(o.tags)
                if not way_is_walkable(tg, cfg):
                    cnt["ways_rejected_filter"] += 1
                    continue
                ids = []
                xs = []
                ys = []
                inside = False
                for nr in o.nodes:
                    loc = nr.location
                    if not loc.valid():
                        cnt["vertices_missing_location"] += 1
                        continue
                    x, y = loc.x, loc.y
                    if not inside and (x // E7, y // E7) in coverage:
                        inside = True
                    ids.append(nr.ref)
                    xs.append(x)
                    ys.append(y)
                if not inside or len(ids) < 2:
                    cnt["ways_outside"] += 1
                    continue
                prev = seen_way.get(o.id)
                if prev is not None:
                    cnt["ways_duplicate"] += 1
                    if o.version <= prev[0]:
                        continue
                    replaced.add(prev[1])  # older copy is dropped later
                seen_way[o.id] = (o.version, len(data.way_ids))
                data.way_ids.append(o.id)
                data.way_attr.append(T.encode_way(tg))
                data.node_ids.extend(ids)
                data.lon.extend(xs)
                data.lat.extend(ys)
                data.offsets.append(len(data.node_ids))
            elif o.is_relation():
                bits = T.route_bits(o.tags)
                if bits:
                    for m in o.members:
                        if m.type == "w":
                            data.route_bits[m.ref] = data.route_bits.get(m.ref, 0) | bits

    if replaced:
        _drop_ways(data, replaced)
    cnt["ways_kept"] = len(data.way_ids)
    cnt["tagged_nodes"] = len(data.node_flags)
    cnt["hiking_route_ways"] = len(data.route_bits)
    data.counters = cnt
    log.info("OSM: %s", cnt)
    return data


def _drop_ways(data: OsmData, drop: set[int]) -> None:
    new = OsmData(node_flags=data.node_flags, route_bits=data.route_bits, timestamps=data.timestamps)
    for i in range(len(data.way_ids)):
        if i in drop:
            continue
        a, b = data.offsets[i], data.offsets[i + 1]
        new.way_ids.append(data.way_ids[i])
        new.way_attr.append(data.way_attr[i])
        new.node_ids.extend(data.node_ids[a:b])
        new.lon.extend(data.lon[a:b])
        new.lat.extend(data.lat[a:b])
        new.offsets.append(len(new.node_ids))
    data.way_ids, data.way_attr, data.offsets = new.way_ids, new.way_attr, new.offsets
    data.node_ids, data.lon, data.lat = new.node_ids, new.lon, new.lat
