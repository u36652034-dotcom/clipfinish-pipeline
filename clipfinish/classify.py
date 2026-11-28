"""classify.py — fixed rule scoring (PRD section 6). All numbers from styles.toml."""
from __future__ import annotations


def _up(v: float, full: float, zero: float) -> float:
    if v >= full:
        return 1.0
    if v <= zero:
        return 0.0
    return (v - zero) / (full - zero)


def _down(v: float, full: float, zero: float) -> float:
    # 1 at the low value `full`, 0 at the high value `zero`
    if v <= full:
        return 1.0
    if v >= zero:
        return 0.0
    return (zero - v) / (zero - full)


def _band(v: float, lo: float, hi: float, zlo: float, zhi: float,
          at_high: float = 0.0) -> float:
    if lo <= v <= hi:
        return 1.0
    if v <= zlo:
        return 0.0
    if v >= zhi:
        return at_high
    if v < lo:
        return (v - zlo) / (lo - zlo) if lo != zlo else 0.0
    return at_high + (1.0 - at_high) * (zhi - v) / (zhi - hi) if zhi != hi else at_high


def _signal(name: str, spec: dict, a: dict) -> float:
    t = spec.get("type")
    if t == "up":
        return _up(a[name], spec["full"], spec["zero"])
    if t == "down":
        return _down(a[name], spec["full"], spec["zero"])
    if t == "band":
        return _band(a[name], spec["band_low"], spec["band_high"],
                     spec["zero_low"], spec["zero_high"],
                     spec.get("at_high", 0.0))
    if t == "special_inset_static":
        if a.get("inset_window"):
            return 1.0
        p = spec["params"]
        return _up(a.get("static_area_pct", 0.0), p["static_full"], p["static_zero"])
    if t == "special_low_face":
        if a.get("facecam_corner"):
            return 1.0
        p = spec["params"]
        return _down(a.get("face_presence", 0.0), p["face_full"], p["face_zero"])
    raise ValueError(f"unknown signal type {t!r}")


def rule_scores(analysis: dict, styles: dict) -> dict[str, float]:
    cfg = styles["classify"]
    scores: dict[str, float] = {}
    for ctype in ("podcast", "reaction", "gaming"):
        total = 0.0
        wsum = 0.0
        for sig, spec in cfg[ctype].items():
            if sig == "params":
                continue
            name = sig
            if sig == "inset_or_static":
                val = _signal("inset_or_static", spec, analysis)
            elif sig == "low_face_or_facecam":
                val = _signal("low_face_or_facecam", spec, analysis)
            elif sig == "peak_sharpness":
                val = _up(analysis.get("peak_sharpness_db", 0.0),
                          spec["full"], spec["zero"])
            else:
                val = _signal(name, spec, analysis)
            w = spec["weight"]
            total += w * val
            wsum += w
        scores[ctype] = round(total / wsum if wsum else 0.0, 4)
    if analysis.get("inset_window"):
        scores["podcast"] = round(scores["podcast"] * cfg["podcast_inset_penalty"], 4)
    return scores


def decide(analysis: dict, styles: dict) -> dict:
    """Returns {type, confidence, confident, source, rule_scores}."""
    cfg = styles["classify"]
    scores = rule_scores(analysis, styles)
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    (t1, s1), (_, s2) = ranked[0], ranked[1]
    confident = s1 >= cfg["confident_min"] and (s1 - s2) >= cfg["margin_min"]
    if s1 < cfg["other_below"]:
        typ, conf, confident = "other", min(1.0, 0.5 + (s1 - s2)), False
    else:
        typ = t1
        conf = min(1.0, 0.5 + (s1 - s2))
    return {
        "type": typ,
        "confidence": round(conf, 4),
        "confident": bool(confident),
        "source": "rules",
        "rule_scores": scores,
    }
