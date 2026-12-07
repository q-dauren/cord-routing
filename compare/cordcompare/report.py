"""Summary statistics, CSV and the HTML report of a run."""

from __future__ import annotations

import csv
import json
from datetime import datetime
from importlib import resources
from pathlib import Path

import numpy as np

from .diagnose import REASONS_RU
from .metrics import CLASS_RU, CLASSES, classify

PCTS = [10, 25, 50, 75, 90]
METRIC_LABELS = {
    "overlap": "Совпадение min(A→B, B→A), доля",
    "overlap_cord_in_brouter": "Доля длины Cord в буфере BRouter",
    "overlap_brouter_in_cord": "Доля длины BRouter в буфере Cord",
    "hausdorff_m": "Хаусдорф, м",
    "frechet_m": "Фреше (дискретное), м",
    "length_diff_pct": "Δ длины Cord−BRouter, %",
    "abs_length_diff_pct": "|Δ длины|, %",
    "gain_diff_pct": "Δ набора, %",
    "gain_diff_m": "Δ набора, м",
    "time_diff_pct": "Δ времени, %",
    "cost_diff_pct": "Δ стоимости (cost), %",
}
SAME_GEOMETRY_OVERLAP = 0.98

CSV_COLUMNS = [
    "id", "kind", "name", "class", "beeline_km", "start_lon", "start_lat", "finish_lon", "finish_lat", "via_count",
    "cord_status", "brouter_status", "cord_error", "brouter_error",
    "cord_length_m", "brouter_length_m", "length_diff_pct",
    "cord_gain_m", "brouter_gain_m", "gain_diff_pct", "gain_diff_m",
    "cord_duration_s", "brouter_duration_s", "time_diff_pct",
    "cord_cost", "brouter_cost", "cost_diff_pct",
    "overlap", "overlap_cord_in_brouter", "overlap_brouter_in_cord", "hausdorff_m", "frechet_m",
    "start_gap_m", "finish_gap_m", "cord_snap_start_m", "cord_snap_finish_m", "brouter_snap_start_m",
    "brouter_snap_finish_m", "epsg", "cord_warnings",
    "alt_status", "alt_length_m", "alt_gain_m", "alt_duration_s", "alt_overlap", "alt_hausdorff_m",
    "alt_length_diff_pct", "diag_reason", "brouter_offgraph_m", "diag_text", "brouter_cached", "cord_wall_ms", "brouter_ms", "cord_error_msg", "brouter_error_msg",
]


def reclassify(rows: list[dict], thresholds: dict) -> None:
    for r in rows:
        if r["cord_status"] == "ok" and r["brouter_status"] == "ok":
            r["class"] = classify(r, thresholds)


def _vals(rows, key):
    out = []
    for r in rows:
        v = abs(r["length_diff_pct"]) if key == "abs_length_diff_pct" and r.get("length_diff_pct") is not None \
            else r.get(key)
        if v is not None:
            out.append(float(v))
    return np.asarray(out)


def pct_table(rows: list[dict], keys) -> dict:
    out = {}
    for k in keys:
        v = _vals(rows, k)
        if len(v) == 0:
            out[k] = {"n": 0}
            continue
        out[k] = {"n": int(len(v)), "mean": round(float(v.mean()), 3),
                  **{f"p{p}": round(float(np.percentile(v, p)), 3) for p in PCTS}}
    return out


def _days(a: str | None, b: str | None) -> float | None:
    if not a or not b:
        return None
    pa = datetime.fromisoformat(a.replace("Z", "+00:00"))
    pb = datetime.fromisoformat(b.replace("Z", "+00:00"))
    return round((pa - pb).total_seconds() / 86400, 1)


def data_freshness(meta: dict) -> dict:
    cord_ts = meta["data"]["cord"].get("osm_timestamp")
    segs = meta["data"]["brouter"].get("segments") or []
    br_dates = [s.get("last_modified") for s in segs if s.get("last_modified")]
    br_ts = min(br_dates) if br_dates else None
    diff = _days(br_ts, cord_ts)
    warn_days = meta["config"]["report"]["data_age_warn_days"]
    return {"cord_osm": cord_ts, "brouter_segments": br_ts, "diff_days": diff, "warn_days": warn_days,
            "warning": diff is None or abs(diff) > warn_days,
            "note": "дата BRouter — время сборки .rd5 (Last-Modified), OSM-данные в нём обычно на 1–3 дня старше"}


def worst_order(rows: list[dict]) -> list[dict]:
    both = [r for r in rows if r["cord_status"] == "ok" and r["brouter_status"] == "ok"]
    return sorted(both, key=lambda r: (r["overlap"], -(r.get("hausdorff_m") or 0)))


def summarize(rows: list[dict], meta: dict) -> dict:
    n = len(rows)
    counts = {c: sum(r["class"] == c for r in rows) for c in CLASSES}
    both = [r for r in rows if r["cord_status"] == "ok" and r["brouter_status"] == "ok"]
    la = sum(r["geom_len_cord_m"] for r in both)
    lb = sum(r["geom_len_brouter_m"] for r in both)
    weighted = ((sum(r["overlap_cord_in_brouter"] * r["geom_len_cord_m"] for r in both) +
                 sum(r["overlap_brouter_in_cord"] * r["geom_len_brouter_m"] for r in both)) / (la + lb)
                if la + lb > 0 else None)
    same = [r for r in both if r["overlap"] >= SAME_GEOMETRY_OVERLAP]
    failures = {}
    for r in rows:
        for eng in ("cord", "brouter"):
            if r[f"{eng}_status"] != "ok":
                k = f"{eng}:{r.get(f'{eng}_error')}"
                failures[k] = failures.get(k, 0) + 1
    keys = list(METRIC_LABELS)
    return {
        "routes": n, "counts": counts,
        "shares": {c: round(v / n, 4) if n else None for c, v in counts.items()},
        "both_ok": len(both),
        "match_share_of_both_ok": round(counts["match"] / len(both), 4) if both else None,
        "weighted_overlap": round(weighted, 4) if weighted is not None else None,
        "median_overlap": round(float(np.median(_vals(both, "overlap"))), 4) if both else None,
        "metrics": pct_table(both, keys),
        "same_geometry": {"threshold": SAME_GEOMETRY_OVERLAP, "n": len(same),
                          "metrics": pct_table(same, ["length_diff_pct", "gain_diff_pct", "gain_diff_m",
                                                      "time_diff_pct", "cost_diff_pct"])},
        "by_kind": {k: {c: sum(r["class"] == c for r in rows if r["kind"] == k) for c in CLASSES}
                    for k in sorted({r["kind"] for r in rows})},
        "failures": failures,
        "reasons": {k: sum(r.get("diag_reason") == k for r in rows) for k in REASONS_RU
                    if any(r.get("diag_reason") == k for r in rows)},
        "freshness": data_freshness(meta),
    }


def _csv_row(r: dict) -> dict:
    out = {k: r.get(k) for k in CSV_COLUMNS}
    pts = r["points"]
    out.update(start_lon=pts[0][0], start_lat=pts[0][1], finish_lon=pts[-1][0], finish_lat=pts[-1][1],
               via_count=len(pts) - 2)
    for eng in ("cord", "brouter"):
        s = r.get(f"{eng}_snap_m") or [None, None]
        out[f"{eng}_snap_start_m"], out[f"{eng}_snap_finish_m"] = s[0], s[1]
    return out


def write_csv(rows: list[dict], path: Path) -> None:
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow(_csv_row(r))


def _template(name: str) -> str:
    return resources.files("cordcompare").joinpath("templates", name).read_text(encoding="utf-8")


def render_html(template: str, data: dict) -> str:
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str)
    blob = blob.replace("</", "<\\/")  # cannot close the <script> element
    return template.replace("/*__DATA__*/null", blob)


def text_summary(s: dict, meta: dict) -> str:
    c = s["counts"]
    L = [f"Прогон {meta['name']}: {s['routes']} маршрутов, профиль Cord {meta['params']['cord']['name']} "
         f"({meta['params']['cord']['hash']}), BRouter {meta['params']['brouter']['profile']}"]
    L.append("  " + ", ".join(f"{CLASS_RU[k]} {c[k]} ({100 * s['shares'][k]:.0f}%)" for k in CLASSES if c[k]))
    if s["both_ok"]:
        m = s["metrics"]
        L.append(f"  совпадение по длине (взвешенное) {100 * s['weighted_overlap']:.1f}%, медиана overlap "
                 f"{100 * s['median_overlap']:.1f}%, медиана Хаусдорфа {m['hausdorff_m']['p50']:.0f} м, "
                 f"медиана |Δдлины| {m['abs_length_diff_pct']['p50']:.1f}%")
    sg = s["same_geometry"]
    if sg["n"]:
        sm = sg["metrics"]
        L.append(f"  при одинаковой геометрии (overlap ≥ {100 * sg['threshold']:.0f}%, n={sg['n']}): медианы "
                 f"Δвремени {sm['time_diff_pct']['p50']:+.1f}%, Δнабора {sm['gain_diff_pct']['p50']:+.1f}%, "
                 f"Δcost {sm['cost_diff_pct']['p50']:+.2f}%")
    f = s["freshness"]
    if f["warning"]:
        L.append(f"  ВНИМАНИЕ: данные движков различаются на {f['diff_days']} дн. (Cord OSM {f['cord_osm']}, "
                 f"BRouter rd5 {f['brouter_segments']})")
    if s.get("reasons"):
        L.append("  причины несовпадений: " + ", ".join(f"{k} {v}" for k, v in s["reasons"].items()))
    mm = meta["params"].get("mismatches") or []
    if mm:
        L.append(f"  параметры профиля различаются: {', '.join(mm)}")
    return "\n".join(L)


def build(run_dir: str | Path, cfg_override: dict | None = None, worst_n: int | None = None, log=print) -> Path:
    """(Re)build summary.json, results.csv and report.html of a run directory."""
    from .run import load_run
    run = load_run(run_dir, with_tracks=True)
    meta, rows, tracks = run["meta"], run["rows"], run["tracks"]
    cfg = meta["config"]
    if cfg_override:
        cfg["classify"] = cfg_override.get("classify", cfg["classify"])
        cfg["report"] = cfg_override.get("report", cfg["report"])
        reclassify(rows, cfg["classify"])
    n_worst = int(worst_n if worst_n is not None else cfg["report"]["worst_n"])
    s = summarize(rows, meta)
    d = Path(run_dir)
    (d / "summary.json").write_text(json.dumps(s, ensure_ascii=False, indent=1))
    write_csv(rows, d / "results.csv")

    worst = worst_order(rows)[:n_worst]
    fails = [r for r in rows if r["class"] in ("cord_only", "brouter_only", "both_failed")]
    refs = [r for r in rows if r["kind"] == "reference"]
    shown_ids = []
    for r in worst + fails + refs:
        if r["id"] not in shown_ids:
            shown_ids.append(r["id"])
    by_id = {r["id"]: r for r in rows}
    data = {
        "meta": {k: meta[k] for k in ("name", "label", "created", "routes", "params", "data", "git", "cord_binary",
                                       "stats", "shared_params", "cord_only_params", "alt_profile", "cord_profile")},
        "classify": cfg["classify"], "metrics_cfg": cfg["metrics"], "summary": s, "labels": METRIC_LABELS,
        "class_ru": CLASS_RU, "reasons_ru": REASONS_RU, "worst_ids": [r["id"] for r in worst], "fail_ids": [r["id"] for r in fails],
        "ref_ids": [r["id"] for r in refs],
        "routes": [{**by_id[i], **{"tracks": tracks.get(i, {})}} for i in shown_ids],
        "all_rows": [{k: r.get(k) for k in ("id", "kind", "name", "class", "overlap", "hausdorff_m",
                                             "length_diff_pct", "beeline_km", "diag_reason")} for r in rows],
    }
    (d / "report.html").write_text(render_html(_template("report.html"), data), encoding="utf-8")
    log(text_summary(s, meta))
    log(f"report: {d / 'report.html'}\ncsv:    {d / 'results.csv'}")
    return d / "report.html"
