"""Configuration: YAML file + defaults, with relative paths resolved against the file."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

DEFAULTS: dict[str, Any] = {
    "region": {"name": "region", "bbox": None},
    "cord": {
        "binary": None, "tiles": None, "profile": "hiking-mountain", "alt_profile": None,
        "snap_radius_m": 300, "concurrency": 6, "timeout_s": 60,
    },
    "brouter": {
        "mode": "local", "local_url": "http://127.0.0.1:17777", "public_url": "https://brouter.de",
        "profile": "hiking-mountain", "concurrency": 4, "public_delay_s": 3.0, "timeout_s": 120,
        "home": "brouter", "version": "1.7.10", "brf": None, "lookups": None,
        "java_heap": "1g", "server_threads": 4, "port": 17777,
    },
    "cache_dir": "cache",
    "runs_dir": "runs",
    "params": {},
    "pairs": {
        "seed": 42, "count": 200, "min_km": 1.0, "max_km": 15.0,
        "highways": ["path", "footway", "track", "bridleway", "steps"],
        "min_ele_m": None, "bbox": None, "same_component": True, "pool_size": 20000,
    },
    "reference_routes": None,
    "metrics": {"buffer_m": 20, "resample_m": 10, "max_points": 4000, "frechet": True, "frechet_max_points": 1500},
    "classify": {
        "match": {"overlap_min": 0.90, "length_diff_pct_max": 5, "hausdorff_m_max": 150},
        "close": {"overlap_min": 0.70, "length_diff_pct_max": 15, "hausdorff_m_max": 1000},
    },
    "report": {"worst_n": 30, "data_age_warn_days": 14},
}

_PATH_KEYS = [
    ("cord", "binary"), ("cord", "tiles"), ("brouter", "home"), ("brouter", "brf"),
    ("brouter", "lookups"), ("cache_dir",), ("runs_dir",), ("reference_routes",),
]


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
    data: dict
    path: Path | None

    def __getitem__(self, key):
        return self.data[key]

    def get(self, *keys, default=None):
        d = self.data
        for k in keys:
            if not isinstance(d, dict) or k not in d:
                return default
            d = d[k]
        return d

    @property
    def bbox(self) -> list[float]:
        return self.data["region"]["bbox"]


def load(path: str | Path) -> Config:
    path = Path(path).resolve()
    raw = yaml.safe_load(path.read_text()) or {}
    data = _merge(DEFAULTS, raw)
    base = path.parent
    for keys in _PATH_KEYS:
        d = data
        for k in keys[:-1]:
            d = d[k]
        v = d.get(keys[-1])
        if v:
            d[keys[-1]] = str((base / v).resolve())
    data["params"] = {str(k): v for k, v in (data.get("params") or {}).items()}
    if not data["region"].get("bbox"):
        raise ValueError(f"{path}: region.bbox is required")
    return Config(data, path)
