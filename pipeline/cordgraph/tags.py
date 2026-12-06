"""Compact encoding of OSM tags into fixed-size attribute records.

Every enum value here is part of the on-disk format (see FORMAT.md, section
"Attribute enums"). Never renumber existing values; only append new ones and
bump the format minor version.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass

# --------------------------------------------------------------------------
# Enums (value -> code). Code 0 always means "tag absent". Code 255 means
# "tag present, value not in the enum" (only where documented).
# --------------------------------------------------------------------------

OTHER = 255

HIGHWAY = {
    "path": 1,
    "footway": 2,
    "track": 3,
    "steps": 4,
    "bridleway": 5,
    "pedestrian": 6,
    "via_ferrata": 7,
    "cycleway": 8,
    "living_street": 9,
    "residential": 10,
    "unclassified": 11,
    "service": 12,
    "tertiary": 13,
    "secondary": 14,
    "primary": 15,
    "tertiary_link": 16,
    "secondary_link": 17,
    "primary_link": 18,
    "road": 19,
    "trunk": 20,
    "trunk_link": 21,
    "motorway": 22,
    "motorway_link": 23,
    "corridor": 24,
    "platform": 25,
}

SAC_SCALE = {
    "hiking": 1,
    "mountain_hiking": 2,
    "demanding_mountain_hiking": 3,
    "alpine_hiking": 4,
    "demanding_alpine_hiking": 5,
    "difficult_alpine_hiking": 6,
    # Frequently seen shorthand forms
    "t1": 1,
    "t2": 2,
    "t3": 3,
    "t4": 4,
    "t5": 5,
    "t6": 6,
}

TRAIL_VISIBILITY = {
    "excellent": 1,
    "good": 2,
    "intermediate": 3,
    "bad": 4,
    "horrible": 5,
    "no": 6,
}

SURFACE = {
    "paved": 1,
    "asphalt": 2,
    "concrete": 3,
    "concrete:plates": 4,
    "concrete:lanes": 5,
    "paving_stones": 6,
    "sett": 7,
    "cobblestone": 8,
    "unhewn_cobblestone": 9,
    "metal": 10,
    "wood": 11,
    "unpaved": 12,
    "compacted": 13,
    "fine_gravel": 14,
    "gravel": 15,
    "pebblestone": 16,
    "rock": 17,
    "stone": 18,
    "dirt": 19,
    "earth": 20,
    "ground": 21,
    "grass": 22,
    "grass_paver": 23,
    "mud": 24,
    "sand": 25,
    "scree": 26,
    "ice": 27,
    "snow": 28,
    "woodchips": 29,
    "clay": 30,
    "artificial_turf": 31,
    "tartan": 32,
    "rubber": 33,
    "bare_rock": 34,
    "shingle": 35,
    "boulders": 36,
}

TRACKTYPE = {"grade1": 1, "grade2": 2, "grade3": 3, "grade4": 4, "grade5": 5}

SMOOTHNESS = {
    "excellent": 1,
    "good": 2,
    "intermediate": 3,
    "bad": 4,
    "very_bad": 5,
    "horrible": 6,
    "very_horrible": 7,
    "impassable": 8,
}

# Shared by `foot` and `access`
ACCESS = {
    "yes": 1,
    "designated": 2,
    "permissive": 3,
    "destination": 4,
    "customers": 5,
    "private": 6,
    "no": 7,
    "use_sidepath": 8,
    "discouraged": 9,
    "permit": 10,
    "official": 11,
    "delivery": 12,
    "agricultural": 13,
    "forestry": 14,
}

# Attribute flag bits (byte 11 of the attribute record)
AF_BRIDGE = 1 << 0
AF_TUNNEL = 1 << 1
AF_FORD = 1 << 2
AF_ONEWAY_FOOT = 1 << 3          # foot may only travel a->b (way direction)
AF_ONEWAY_FOOT_REVERSE = 1 << 4  # foot may only travel b->a
AF_INFORMAL = 1 << 5
AF_AREA = 1 << 6
AF_SEASONAL = 1 << 7

# Hiking route membership bits (byte 9)
RT_IWN = 1 << 0
RT_NWN = 1 << 1
RT_RWN = 1 << 2
RT_LWN = 1 << 3
RT_OTHER = 1 << 4  # route=hiking/foot relation without a recognised network

INCLINE_NONE = 0
INCLINE_UP = 1
INCLINE_DOWN = 2

# Node barrier enum (high byte of node flags)
BARRIER = {
    "gate": 1,
    "lift_gate": 2,
    "stile": 3,
    "kissing_gate": 4,
    "turnstile": 5,
    "cattle_grid": 6,
    "swing_gate": 7,
    "block": 8,
    "bollard": 9,
    "chain": 10,
    "fence": 11,
    "wall": 12,
    "entrance": 13,
    "cycle_barrier": 14,
    "border_control": 15,
    "toll_booth": 16,
    "debris": 17,
    "hampshire_gate": 18,
    "sliding_gate": 19,
    "full-height_turnstile": 20,
    "log": 21,
    "rope": 22,
    "spikes": 23,
}

# Node flag bits (low byte of node flags)
NF_TILE_BOUNDARY = 1 << 0   # node has an edge whose other end is in another tile
NF_FORD = 1 << 1
NF_STEPPING_STONES = 1 << 2
NF_BARRIER_BLOCKS_FOOT = 1 << 3
NF_MOUNTAIN_PASS = 1 << 4
NF_NO_ELEVATION = 1 << 5
NF_SPLIT = 1 << 6           # node exists only because a long edge was split here
NF_COVERAGE_CUT = 1 << 7    # way was cut here because it leaves the built tile set

# Edge flag bits
EF_NO_ELEVATION = 1 << 0
EF_PARTIAL_ELEVATION = 1 << 1
EF_CROSSES_TILE = 1 << 2
EF_SPLIT_PART = 1 << 3

ATTR_RECORD = struct.Struct("<16B")
ATTR_SIZE = ATTR_RECORD.size  # 16

_NUM_RE = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*(%|°)?\s*$")


def _enum(table: dict[str, int], value: str | None, other: int = OTHER) -> int:
    if value is None:
        return 0
    v = value.strip().lower()
    if not v:
        return 0
    # take first value of a ;-list ("rock;scree")
    if ";" in v:
        v = v.split(";", 1)[0].strip()
    return table.get(v, other)


def encode_sac_scale(value: str | None) -> int:
    if value is None:
        return 0
    v = value.strip().lower()
    if ";" in v:
        # "mountain_hiking;demanding_mountain_hiking" -> take the hardest
        codes = [SAC_SCALE.get(p.strip(), 0) for p in v.split(";")]
        best = max(codes) if codes else 0
        return best if best else OTHER
    return SAC_SCALE.get(v, OTHER)


def encode_incline(value: str | None) -> int:
    if value is None:
        return INCLINE_NONE
    v = value.strip().lower()
    if v in ("up", "upward", "upwards"):
        return INCLINE_UP
    if v in ("down", "downward", "downwards"):
        return INCLINE_DOWN
    m = _NUM_RE.match(v)
    if m:
        x = float(m.group(1))
        if x > 0:
            return INCLINE_UP
        if x < 0:
            return INCLINE_DOWN
    return INCLINE_NONE


def encode_via_ferrata_scale(value: str | None) -> int:
    if value is None:
        return 0
    v = value.strip().lower()
    if v.isdigit() and 0 <= int(v) <= 6:
        return int(v) + 1
    return OTHER


def encode_oneway_foot(tags: dict[str, str]) -> int:
    v = tags.get("oneway:foot")
    if v is None:
        return 0
    v = v.strip().lower()
    if v in ("yes", "true", "1"):
        return AF_ONEWAY_FOOT
    if v == "-1":
        return AF_ONEWAY_FOOT_REVERSE
    return 0


@dataclass(frozen=True)
class WayAttr:
    highway: int = 0
    sac_scale: int = 0
    trail_visibility: int = 0
    surface: int = 0
    tracktype: int = 0
    smoothness: int = 0
    foot: int = 0
    access: int = 0
    via_ferrata_scale: int = 0
    hiking_routes: int = 0
    incline: int = 0
    flags: int = 0

    def pack(self) -> bytes:
        return ATTR_RECORD.pack(
            self.highway,
            self.sac_scale,
            self.trail_visibility,
            self.surface,
            self.tracktype,
            self.smoothness,
            self.foot,
            self.access,
            self.via_ferrata_scale,
            self.hiking_routes,
            self.incline,
            self.flags,
            0,
            0,
            0,
            0,
        )

    @classmethod
    def unpack(cls, raw: bytes) -> "WayAttr":
        b = ATTR_RECORD.unpack(raw)
        return cls(*b[:12])

    def with_routes(self, bits: int) -> "WayAttr":
        if not bits:
            return self
        d = self.__dict__.copy()
        d["hiking_routes"] = self.hiking_routes | bits
        return WayAttr(**d)


def _is_yes(v: str | None) -> bool:
    return v is not None and v.strip().lower() in ("yes", "true", "1")


def encode_way(tags: dict[str, str]) -> WayAttr:
    flags = 0
    bridge = tags.get("bridge")
    if bridge is not None and bridge.strip().lower() not in ("no", "false", "0"):
        flags |= AF_BRIDGE
    tunnel = tags.get("tunnel")
    if tunnel is not None and tunnel.strip().lower() not in ("no", "false", "0"):
        flags |= AF_TUNNEL
    ford = tags.get("ford")
    if ford is not None and ford.strip().lower() not in ("no", "false", "0"):
        flags |= AF_FORD
    flags |= encode_oneway_foot(tags)
    if _is_yes(tags.get("informal")):
        flags |= AF_INFORMAL
    if _is_yes(tags.get("area")):
        flags |= AF_AREA
    seasonal = tags.get("seasonal")
    if (seasonal is not None and seasonal.strip().lower() not in ("no", "false", "0")) or _is_yes(
        tags.get("winter_road")
    ):
        flags |= AF_SEASONAL

    return WayAttr(
        highway=_enum(HIGHWAY, tags.get("highway")),
        sac_scale=encode_sac_scale(tags.get("sac_scale")),
        trail_visibility=_enum(TRAIL_VISIBILITY, tags.get("trail_visibility")),
        surface=_enum(SURFACE, tags.get("surface")),
        tracktype=_enum(TRACKTYPE, tags.get("tracktype")),
        smoothness=_enum(SMOOTHNESS, tags.get("smoothness")),
        foot=_enum(ACCESS, tags.get("foot")),
        access=_enum(ACCESS, tags.get("access")),
        via_ferrata_scale=encode_via_ferrata_scale(tags.get("via_ferrata_scale")),
        hiking_routes=0,
        incline=encode_incline(tags.get("incline")),
        flags=flags,
    )


def route_bits(tags: dict[str, str]) -> int:
    """Hiking-route membership bits contributed by a relation, 0 if not a foot route."""
    if tags.get("type") not in ("route", "superroute"):
        return 0
    route = (tags.get("route") or "").strip().lower()
    if route not in ("hiking", "foot", "walking"):
        return 0
    net = (tags.get("network") or "").strip().lower()
    return {"iwn": RT_IWN, "nwn": RT_NWN, "rwn": RT_RWN, "lwn": RT_LWN}.get(net, RT_OTHER)


def encode_node(tags: dict[str, str], foot_ok_values: set[str]) -> int:
    """Return the 16-bit node flags for a tagged OSM node (0 if irrelevant)."""
    flags = 0
    ford = (tags.get("ford") or "").strip().lower()
    if ford == "stepping_stones":
        flags |= NF_STEPPING_STONES
    elif ford and ford not in ("no", "false", "0"):
        flags |= NF_FORD
    if tags.get("mountain_pass", "").strip().lower() == "yes" or tags.get("natural") == "saddle":
        flags |= NF_MOUNTAIN_PASS
    barrier = (tags.get("barrier") or "").strip().lower()
    if barrier:
        code = BARRIER.get(barrier, OTHER)
        flags |= code << 8
        foot = (tags.get("foot") or "").strip().lower()
        access = (tags.get("access") or "").strip().lower()
        blocked = False
        if foot == "no":
            blocked = True
        elif access in ("no", "private") and foot not in foot_ok_values:
            blocked = True
        elif barrier in ("wall", "fence") and foot not in foot_ok_values:
            # a wall/fence node on a way usually means an impassable mapping error
            # or a real obstacle; routers may still choose to pass it
            blocked = True
        if blocked:
            flags |= NF_BARRIER_BLOCKS_FOOT
    return flags


def reverse_lookup(table: dict[str, int]) -> dict[int, str]:
    out: dict[int, str] = {}
    for k, v in table.items():
        out.setdefault(v, k)  # first spelling wins (canonical names come first)
    return out
