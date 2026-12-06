"""Region / build configuration (YAML or JSON)."""

from __future__ import annotations

import copy
import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from . import tags as T

DEFAULTS: dict = {
    "osm": [],
    "dem": {"dir": "data/dem", "sources": ["copernicus30", "srtm1_skadi"]},
    "output": {"dir": "build"},
    "filter": {
        "highway": [
            "path",
            "footway",
            "track",
            "steps",
            "bridleway",
            "pedestrian",
            "via_ferrata",
            "cycleway",
            "living_street",
            "residential",
            "unclassified",
            "service",
            "tertiary",
            "secondary",
            "primary",
            "tertiary_link",
            "secondary_link",
            "primary_link",
            "road",
        ],
        # Excluded explicitly even if somebody adds them to `highway`.
        "exclude_highway": ["motorway", "motorway_link", "trunk", "trunk_link"],
        # access=<one of these> excludes the way ...
        "exclude_access": ["private", "no"],
        # ... unless foot=<one of these>
        "foot_override": ["yes", "designated", "permissive"],
        # foot=<one of these> always excludes the way
        "exclude_foot": ["no", "use_sidepath"],
    },
    "graph": {
        "max_edge_length_m": 400.0,
        "include_osm_ids": True,
        "grid_size": 128,
    },
    "elevation": {
        "hysteresis_m": 5.0,
        "sample_step_m": 15.0,
        "grade_window_m": 60.0,
    },
    "compression": {"level": 9},
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


@dataclass
class Config:
    name: str
    title: str
    bbox: tuple[float, float, float, float]
    osm_files: list[Path]
    osm_urls: dict  # Path -> download URL (optional per file)
    dem_dir: Path
    dem_sources: list[str]
    out_dir: Path
    highway: set[str]
    exclude_highway: set[str]
    exclude_access: set[str]
    foot_override: set[str]
    exclude_foot: set[str]
    max_edge_length_m: float
    include_osm_ids: bool
    grid_size: int
    hysteresis_m: float
    sample_step_m: float
    grade_window_m: float
    compression_level: int
    raw: dict = field(default_factory=dict)

    @property
    def tiles(self) -> list[tuple[int, int]]:
        """1x1 degree tiles (lon_floor, lat_floor) intersecting the bbox."""
        min_lon, min_lat, max_lon, max_lat = self.bbox
        x0, y0 = math.floor(min_lon), math.floor(min_lat)
        # a bbox edge lying exactly on a degree line does not pull in the next tile
        x1 = math.ceil(max_lon) - 1
        y1 = math.ceil(max_lat) - 1
        return [(x, y) for y in range(y0, y1 + 1) for x in range(x0, x1 + 1)]


def load_config(path: str | Path, base_dir: str | Path | None = None) -> Config:
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    data = json.loads(text) if path.suffix.lower() == ".json" else yaml.safe_load(text)
    return config_from_dict(data, base_dir=base_dir if base_dir is not None else Path.cwd())


def config_from_dict(data: dict, base_dir: str | Path = ".") -> Config:
    base_dir = Path(base_dir)
    d = _merge(DEFAULTS, data)
    region = d.get("region") or {}
    if "name" not in region or "bbox" not in region:
        raise ValueError("config: region.name and region.bbox are required")
    bbox = tuple(float(x) for x in region["bbox"])
    if len(bbox) != 4 or not (bbox[0] < bbox[2] and bbox[1] < bbox[3]):
        raise ValueError(f"config: bad bbox {bbox}, expected [min_lon, min_lat, max_lon, max_lat]")
    if not (-180 <= bbox[0] and bbox[2] <= 180 and -90 <= bbox[1] and bbox[3] <= 90):
        raise ValueError(f"config: bbox out of range {bbox}")

    f = d["filter"]
    highway = set(f["highway"])
    unknown = highway - set(T.HIGHWAY)
    if unknown:
        raise ValueError(
            f"config: highway values {sorted(unknown)} have no code in the format enum "
            f"(cordgraph/tags.py HIGHWAY); add them there and to FORMAT.md first"
        )

    def p(x: str) -> Path:
        q = Path(x)
        return q if q.is_absolute() else base_dir / q

    osm_files: list[Path] = []
    osm_urls: dict = {}
    for item in d["osm"]:
        if isinstance(item, dict):
            path_ = p(item["path"])
            if item.get("url"):
                osm_urls[path_] = str(item["url"])
        else:
            path_ = p(str(item))
        osm_files.append(path_)

    return Config(
        name=str(region["name"]),
        title=str(region.get("title", region["name"])),
        bbox=bbox,  # type: ignore[arg-type]
        osm_files=osm_files,
        osm_urls=osm_urls,
        dem_dir=p(d["dem"]["dir"]),
        dem_sources=list(d["dem"]["sources"]),
        out_dir=p(d["output"]["dir"]),
        highway=highway,
        exclude_highway=set(f["exclude_highway"]),
        exclude_access=set(f["exclude_access"]),
        foot_override=set(f["foot_override"]),
        exclude_foot=set(f["exclude_foot"]),
        max_edge_length_m=float(d["graph"]["max_edge_length_m"]),
        include_osm_ids=bool(d["graph"]["include_osm_ids"]),
        grid_size=int(d["graph"]["grid_size"]),
        hysteresis_m=float(d["elevation"]["hysteresis_m"]),
        sample_step_m=float(d["elevation"]["sample_step_m"]),
        grade_window_m=float(d["elevation"]["grade_window_m"]),
        compression_level=int(d["compression"]["level"]),
        raw=d,
    )


def way_is_walkable(tags: dict[str, str], cfg: Config) -> bool:
    hw = tags.get("highway")
    if hw is None or hw not in cfg.highway or hw in cfg.exclude_highway:
        return False
    foot = (tags.get("foot") or "").strip().lower()
    if foot in cfg.exclude_foot:
        return False
    access = (tags.get("access") or "").strip().lower()
    if access in cfg.exclude_access and foot not in cfg.foot_override:
        return False
    if (tags.get("area") or "").strip().lower() == "yes" and hw not in ("pedestrian", "footway", "path"):
        # area=yes on roads/service: a polygon, not a line to walk along
        return False
    return True
