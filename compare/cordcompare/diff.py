"""Compare two runs: what changed after re-tuning the Cord profile."""

from __future__ import annotations

from pathlib import Path

from .metrics import CLASS_RU, CLASSES
from .report import _template, render_html, summarize
from .run import load_run

RANK = {"match": 0, "close": 1, "diverge": 2, "cord_only": 2, "both_failed": 2, "brouter_only": 3}


def _key(r: dict):
    return r["id"], tuple(tuple(round(c, 6) for c in p) for p in r["points"])


def _params_changes(ma: dict, mb: dict) -> list[dict]:
    def flat(m):
        p = m["params"]
        d = {f"cord:{r['key']}": r["cord"] for r in p["rows"]}
        d.update({f"cord:{r['key']}": r["cord"] for r in p["cord_extensions"]})
        d.update({f"brouter:{r['key']}": r["brouter"] for r in p["rows"]})
        d["cord:profile"] = m.get("cord_profile")
        return d
    a, b = flat(ma), flat(mb)
    return [{"key": k, "a": a.get(k), "b": b.get(k)} for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)]


def _delta(ra: dict, rb: dict) -> dict:
    oa, ob = ra.get("overlap"), rb.get("overlap")
    return {"id": ra["id"], "name": ra.get("name"), "kind": ra["kind"], "points": ra["points"],
            "beeline_km": ra.get("beeline_km"),
            "class_a": ra["class"], "class_b": rb["class"], "overlap_a": oa, "overlap_b": ob,
            "overlap_delta": None if oa is None or ob is None else round(ob - oa, 4),
            "hausdorff_a": ra.get("hausdorff_m"), "hausdorff_b": rb.get("hausdorff_m"),
            "length_diff_a": ra.get("length_diff_pct"), "length_diff_b": rb.get("length_diff_pct"),
            "cord_length_a": ra.get("cord_length_m"), "cord_length_b": rb.get("cord_length_m"),
            "brouter_length_m": rb.get("brouter_length_m"),
            "cord_error_a": ra.get("cord_error"), "cord_error_b": rb.get("cord_error"),
            "rank_delta": RANK[rb["class"]] - RANK[ra["class"]]}


def compare(run_a: str | Path, run_b: str | Path, min_delta: float = 0.05, html: bool = True, log=print) -> dict:
    A, B = load_run(run_a, with_tracks=html), load_run(run_b, with_tracks=html)
    ia = {_key(r): r for r in A["rows"]}
    ib = {_key(r): r for r in B["rows"]}
    common = [k for k in ia if k in ib]
    if not common:
        raise RuntimeError("runs have no routes in common (different seed/pairs?)")
    ra = [ia[k] for k in common]
    rb = [ib[k] for k in common]
    sa, sb = summarize(ra, A["meta"]), summarize(rb, B["meta"])

    deltas = [_delta(x, y) for x, y in zip(ra, rb)]
    # A class change decides; within the same class the overlap change does.
    od = lambda d: d["overlap_delta"] if d["overlap_delta"] is not None else 0.0  # noqa: E731
    worse = [d for d in deltas if d["rank_delta"] > 0 or (d["rank_delta"] == 0 and od(d) <= -min_delta)]
    better = [d for d in deltas if d["rank_delta"] < 0 or (d["rank_delta"] == 0 and od(d) >= min_delta)]
    worse.sort(key=lambda d: (-d["rank_delta"], d["overlap_delta"] if d["overlap_delta"] is not None else 0))
    better.sort(key=lambda d: (d["rank_delta"], -(d["overlap_delta"] or 0)))
    trans = {a: {b: 0 for b in CLASSES} for a in CLASSES}
    for d in deltas:
        trans[d["class_a"]][d["class_b"]] += 1
    br_changed = sum(1 for x, y in zip(ra, rb)
                     if x["brouter_status"] != y["brouter_status"] or x.get("brouter_length_m") != y.get("brouter_length_m"))
    res = {
        "a": {"name": A["meta"]["name"], "label": A["meta"].get("label"), "summary": sa},
        "b": {"name": B["meta"]["name"], "label": B["meta"].get("label"), "summary": sb},
        "common": len(common), "only_a": len(ia) - len(common), "only_b": len(ib) - len(common),
        "transitions": trans, "worse": worse, "better": better, "min_delta": min_delta,
        "brouter_changed": br_changed, "params_changes": _params_changes(A["meta"], B["meta"]),
    }
    log(text(res))
    if html:
        tracks = {}
        for d in worse + better:
            ta, tb = A["tracks"].get(d["id"], {}), B["tracks"].get(d["id"], {})
            tracks[d["id"]] = {"brouter": tb.get("brouter") or ta.get("brouter"), "cord_a": ta.get("cord"),
                               "cord_b": tb.get("cord")}
        out = Path(run_b) / f"diff_vs_{A['meta']['name']}.html"
        out.write_text(render_html(_template("diff.html"), {**res, "tracks": tracks, "class_ru": CLASS_RU}),
                       encoding="utf-8")
        res["html"] = str(out)
        log(f"html: {out}")
    return res


def _p(v, d=1):
    return "—" if v is None else f"{100 * v:.{d}f}%"


def text(res: dict) -> str:
    sa, sb = res["a"]["summary"], res["b"]["summary"]
    L = [f"A = {res['a']['name']}" + (f" ({res['a']['label']})" if res["a"]["label"] else ""),
         f"B = {res['b']['name']}" + (f" ({res['b']['label']})" if res["b"]["label"] else ""),
         f"общих маршрутов: {res['common']}" + (f" (только в A: {res['only_a']}, только в B: {res['only_b']})"
                                               if res["only_a"] or res["only_b"] else "")]
    if res["params_changes"]:
        L.append("изменения параметров: " + ", ".join(f"{c['key']}: {c['a']} → {c['b']}" for c in res["params_changes"]))
    else:
        L.append("параметры профиля не менялись (изменился код или данные?)")
    if res["brouter_changed"]:
        L.append(f"ВНИМАНИЕ: у {res['brouter_changed']} маршрутов изменился результат BRouter (другие данные/параметры): "
                 "разница не только из-за Cord")

    def arrow(a, b, fmt):
        if a is None or b is None:
            return f"{fmt(a)} → {fmt(b)}"
        word = "выросло" if b > a else "упало" if b < a else "не изменилось"
        return f"{word} с {fmt(a)} до {fmt(b)}"
    L.append(f"совпадение («совпадает»): {arrow(sa['shares']['match'], sb['shares']['match'], lambda v: _p(v, 0))}")
    L.append(f"совпадение по длине (взвешенное): {arrow(sa['weighted_overlap'], sb['weighted_overlap'], _p)}")
    ha, hb = sa["metrics"].get("hausdorff_m", {}).get("p50"), sb["metrics"].get("hausdorff_m", {}).get("p50")
    L.append(f"медиана Хаусдорфа: {ha} → {hb} м")
    L.append("классы: " + ", ".join(f"{CLASS_RU[c]} {sa['counts'][c]}→{sb['counts'][c]}" for c in CLASSES
                                    if sa["counts"][c] or sb["counts"][c]))
    L.append(f"стали хуже: {len(res['worse'])}, стали лучше: {len(res['better'])} (порог Δoverlap {res['min_delta']:.2f} или смена класса)")
    for d in res["worse"][:25]:
        L.append(f"  - {d['name'] or d['id']}: {CLASS_RU[d['class_a']]} → {CLASS_RU[d['class_b']]}, "
                 f"overlap {_p(d['overlap_a'], 0)} → {_p(d['overlap_b'], 0)}")
    if len(res["worse"]) > 25:
        L.append(f"  … и ещё {len(res['worse']) - 25}")
    return "\n".join(L)
