"""On-disk layout constants for CRDG tiles (keep in sync with FORMAT.md)."""

from __future__ import annotations

import struct

import numpy as np

MAGIC = b"CRDG"
VERSION_MAJOR = 1
VERSION_MINOR = 0
HEADER_SIZE = 128
ALIGN = 8

# header flags
HF_HAS_OSM_IDS = 1 << 0

HEADER = struct.Struct(
    "<"
    "4s"   # 0   magic
    "H"    # 4   version_major
    "H"    # 6   version_minor
    "I"    # 8   header_size
    "I"    # 12  flags
    "H"    # 16  tile_id
    "h"    # 18  tile_lon
    "h"    # 20  tile_lat
    "H"    # 22  section_count
    "i"    # 24  min_lon_e7
    "i"    # 28  min_lat_e7
    "i"    # 32  max_lon_e7
    "i"    # 36  max_lat_e7
    "q"    # 40  osm_timestamp
    "q"    # 48  build_timestamp
    "Q"    # 56  dataset_id
    "I"    # 64  node_count
    "I"    # 68  edge_count
    "I"    # 72  adjacency_count
    "I"    # 76  point_count
    "I"    # 80  attr_count
    "H"    # 84  grid_cols
    "H"    # 86  grid_rows
    "I"    # 88  cell_entry_count
    "H"    # 92  hysteresis_cm
    "H"    # 94  max_edge_length_m
    "Q"    # 96  file_size
    "I"    # 104 section_table_offset
    "H"    # 108 sample_step_dm
    "H"    # 110 grade_window_dm
    "16x"  # 112 reserved
)
assert HEADER.size == HEADER_SIZE

HEADER_FIELDS = [
    "magic", "version_major", "version_minor", "header_size", "flags", "tile_id", "tile_lon", "tile_lat",
    "section_count", "min_lon_e7", "min_lat_e7", "max_lon_e7", "max_lat_e7", "osm_timestamp",
    "build_timestamp", "dataset_id", "node_count", "edge_count", "adjacency_count", "point_count",
    "attr_count", "grid_cols", "grid_rows", "cell_entry_count", "hysteresis_cm", "max_edge_length_m",
    "file_size", "section_table_offset", "sample_step_dm", "grade_window_dm",
]

SECTION = struct.Struct("<4sIQQ")  # tag, element_size, offset, count
assert SECTION.size == 24

EDGE_DTYPE = np.dtype(
    [
        ("a_node", "<u4"),
        ("b_node", "<u4"),
        ("a_tile", "<u2"),
        ("b_tile", "<u2"),
        ("geom_start", "<u4"),
        ("geom_count", "<u2"),
        ("attr_index", "<u2"),
        ("length_m", "<f4"),
        ("gain_m", "<f4"),
        ("loss_m", "<f4"),
        ("max_up_permille", "<u2"),
        ("max_down_permille", "<u2"),
        ("flags", "<u2"),
        ("reserved", "<u2"),
    ]
)
assert EDGE_DTYPE.itemsize == 40

ATTR_FIELDS = [
    "highway", "sac_scale", "trail_visibility", "surface", "tracktype", "smoothness", "foot", "access",
    "via_ferrata_scale", "hiking_routes", "incline", "flags", "reserved0", "reserved1", "reserved2", "reserved3",
]
ATTR_DTYPE = np.dtype([(n, "u1") for n in ATTR_FIELDS])
assert ATTR_DTYPE.itemsize == 16

# tag -> (numpy dtype, element size). Order here is the order in the file.
SECTIONS: list[tuple[str, np.dtype]] = [
    ("NLON", np.dtype("<i4")),
    ("NLAT", np.dtype("<i4")),
    ("NELE", np.dtype("<i2")),
    ("NFLG", np.dtype("<u2")),
    ("NADJ", np.dtype("<u4")),
    ("ADJE", np.dtype("<u4")),
    ("NOID", np.dtype("<u8")),
    ("EDGE", EDGE_DTYPE),
    ("EWAY", np.dtype("<u8")),
    ("PLON", np.dtype("<i4")),
    ("PLAT", np.dtype("<i4")),
    ("PELE", np.dtype("<i2")),
    ("ATTR", ATTR_DTYPE),
    ("GRDO", np.dtype("<u4")),
    ("GRDE", np.dtype("<u4")),
]
OPTIONAL_SECTIONS = {"NOID", "EWAY"}

ELE_MISSING = -32768


def align(n: int, a: int = ALIGN) -> int:
    return (n + a - 1) // a * a
