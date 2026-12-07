"""Effective profile parameters of both engines, for the report and for run versioning."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path

_ASSIGN = re.compile(r"^\s*assign\s+([A-Za-z_][A-Za-z0-9_]*)\s*=?\s*([^#\s]+)\s*(#.*)?$")


def parse_value(s: str):
    s = str(s).strip()
    low = s.lower()
    if low in ("true", "false"):
        return low == "true"
    try:
        f = float(s)
        return int(f) if f.is_integer() and "." not in s else f
    except ValueError:
        return s


def brf_defaults(brf_path: str | Path) -> dict:
    """Literal `assign NAME [=] VALUE` statements of the global context of a .brf file."""
    out = {}
    ctx = None
    for line in Path(brf_path).read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("---context:"):
            ctx = line.split(":", 1)[1].strip()
            continue
        if ctx != "global":
            continue
        m = _ASSIGN.match(line)
        if not m:
            continue
        val = parse_value(m.group(2))
        if isinstance(val, (int, float, bool)):
            out[m.group(1)] = val
    return out


def cord_dump(binary: str, profile: str, sets: dict) -> dict:
    cmd = [binary, "profile", "--dump", profile]
    for k, v in sets.items():
        cmd += ["--set", f"{k}={set_value(v)}"]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if p.returncode != 0:
        raise RuntimeError(f"cord-route profile --dump failed: {p.stderr.strip() or p.stdout.strip()}")
    return json.loads(p.stdout)


def set_value(v) -> str:
    """Value as passed to both engines: booleans as 1/0 (BRouter parses numbers only)."""
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, str) and v.lower() in ("true", "false"):
        return "1" if v.lower() == "true" else "0"
    return str(v)


def _norm(v):
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        pv = parse_value(v)
        return _norm(pv) if not isinstance(pv, str) else pv
    return v


def _flatten(d: dict, prefix: str = "") -> dict:
    out = {}
    for k, v in d.items():
        if isinstance(v, dict):
            out.update(_flatten(v, f"{prefix}{k}."))
        else:
            out[f"{prefix}{k}"] = v
    return out


def effective(cfg, shared: dict, cord_only: dict, profile: str | None = None) -> dict:
    """Parameters each engine actually runs with.

    shared: passed to both engines (keys "cord.*" only to Cord); cord_only: Cord tuning (--cord-set).
    """
    b = cfg["brouter"]
    brf = Path(b["home"]) / "profiles" / f"{b['profile']}.brf"
    if not brf.exists() and b.get("brf"):
        brf = Path(b["brf"])
    br_defaults = brf_defaults(brf)
    br_over = {k: v for k, v in shared.items() if not k.startswith("cord.")}
    br_eff = {**br_defaults, **{k: parse_value(set_value(v)) for k, v in br_over.items()}}

    cord_profile = profile or cfg["cord"]["profile"]
    cord_sets = {**shared, **cord_only}
    cord_eff = _flatten(cord_dump(cfg["cord"]["binary"], cord_profile, cord_sets))
    cord_name = cord_eff.pop("name", cord_profile)

    rows = []
    keys = [k for k in cord_eff if not k.startswith("cord.")]
    keys += [k for k in br_over if k not in cord_eff]
    for k in sorted(set(keys), key=str.lower):
        bv, cv = br_eff.get(k), cord_eff.get(k)
        rows.append({"key": k, "brouter": bv, "cord": cv,
                     "same": bv is not None and cv is not None and _norm(bv) == _norm(cv),
                     "brouter_default": br_defaults.get(k), "overridden_shared": k in shared,
                     "overridden_cord": k in cord_only})
    cord_ext = [{"key": k, "cord": v, "overridden": k in cord_sets} for k, v in cord_eff.items() if k.startswith("cord.")]
    canon = json.dumps({"cord": cord_eff, "cord_profile": cord_profile}, sort_keys=True, default=str)
    return {
        "brouter": {"profile": b["profile"], "brf": str(brf),
                    "brf_sha256": hashlib.sha256(brf.read_bytes()).hexdigest()[:12],
                    "overrides": {k: set_value(v) for k, v in br_over.items()}},
        "cord": {"profile": cord_profile, "name": cord_name,
                 "overrides": {k: set_value(v) for k, v in cord_sets.items()},
                 "hash": hashlib.sha256(canon.encode()).hexdigest()[:8]},
        "rows": rows,
        "cord_extensions": cord_ext,
        "mismatches": [r["key"] for r in rows if not r["same"] and r["brouter"] is not None and r["cord"] is not None],
    }
