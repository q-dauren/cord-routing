"""1x1 degree tile grid: ids and names (see FORMAT.md "Tile grid")."""

from __future__ import annotations

E7 = 10_000_000


def tile_of_e7(lon_e7: int, lat_e7: int) -> tuple[int, int]:
    """(lon_floor, lat_floor) of the tile containing an integer 1e-7 deg coordinate.

    Uses floor division, so lon = 77.0 exactly belongs to tile 77 and
    lon = -0.5 belongs to tile -1.
    """
    return lon_e7 // E7, lat_e7 // E7


def tile_id(tx: int, ty: int) -> int:
    """tx = lon floor (-180..179), ty = lat floor (-90..89) -> 0..64799."""
    if not (-180 <= tx <= 179 and -90 <= ty <= 89):
        raise ValueError(f"tile out of range: {tx},{ty}")
    return (ty + 90) * 360 + (tx + 180)


def tile_xy(tid: int) -> tuple[int, int]:
    return tid % 360 - 180, tid // 360 - 90


def tile_name(tx: int, ty: int) -> str:
    ew = "E" if tx >= 0 else "W"
    ns = "N" if ty >= 0 else "S"
    return f"{ew}{abs(tx):03d}_{ns}{abs(ty):02d}"


def parse_tile_name(name: str) -> tuple[int, int]:
    ew, rest = name[0], name[1:]
    lon_s, lat_s = rest.split("_")
    tx = int(lon_s) * (1 if ew == "E" else -1)
    ty = int(lat_s[1:]) * (1 if lat_s[0] == "N" else -1)
    return tx, ty
