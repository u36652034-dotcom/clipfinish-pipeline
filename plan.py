"""plan.py — turn analysis + profile into plan.json (PRD sections 7-8).

No ffmpeg here. Reads styles.toml only. Refuses any zoom above the cap.
"""
from __future__ import annotations

import math
import os

ZOOM_CAP_FALLBACK = 1.08  # styles.toml [limits] zoom_cap is authoritative


class PlanError(Exception):
    pass


def _round_frame(t: float, fps: int = 30) -> float:
    return round(round(t * fps) / fps, 3)


def _is_emoji_char(ch: str) -> bool:
    """Same ranges as render._is_emoji_char (kept here so plan.py can
    measure title widths without importing render)."""
    o = ord(ch)
    return (
        0x1F300 <= o <= 0x1F5FF or 0x1F600 <= o <= 0x1F64F
        or 0x1F680 <= o <= 0x1F6FF or 0x1F700 <= o <= 0x1F77F
        or 0x1F780 <= o <= 0x1F7FF or 0x1F800 <= o <= 0x1F8FF
        or 0x1F900 <= o <= 0x1F9FF or 0x1FA00 <= o <= 0x1FA6F
        or 0x1FA70 <= o <= 0x1FAFF or 0x2600 <= o <= 0x26FF
        or 0x2700 <= o <= 0x27BF or 0x2300 <= o <= 0x23FF
        or 0x2B00 <= o <= 0x2BFF or 0x1F1E6 <= o <= 0x1F1FF
        or o in (0x200D, 0xFE0F) or 0x1F3FB <= o <= 0x1F3FF
        or o == 0x20E3)


def _bundled_title_font() -> str | None:
    """Bundled Poppins Bold (same file render.find_font prefers)."""
    cand = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "assets", "fonts", "Poppins-Bold.ttf")
    return cand if os.path.isfile(cand) else None


def _measure_title_width(line: str, fontsize: int,
                         font_path: str | None) -> float:
    """Pixel width of a title line at fontsize (Poppins for text, one
    fontsize-wide slot per emoji). Falls back to a char heuristic when
    Pillow or the font is unavailable."""
    path = font_path or _bundled_title_font()
    font = None
    if path:
        try:
            from PIL import ImageFont
            font = ImageFont.truetype(path, fontsize)
        except Exception:
            font = None
    if font is None:
        # heuristic: average glyph ~0.55x fontsize, emoji ~1.0x
        return sum(fontsize if _is_emoji_char(c) else fontsize * 0.55
                   for c in line)
    w = 0.0
    run = ""
    for ch in line:
        if _is_emoji_char(ch):
            if run:
                w += font.getlength(run)
                run = ""
            if ord(ch) in (0x200D, 0xFE0F) or 0x1F3FB <= ord(ch) <= 0x1F3FF \
                    or ord(ch) == 0x20E3:
                continue  # joiner/selector/skin tone: no width of its own
            w += fontsize  # one emoji slot
        else:
            run += ch
    if run:
        w += font.getlength(run)
    return w


def _wrap_words(words: list[str], max_lines: int, max_width: float,
                fontsize: int, font_path: str | None) -> list[str] | None:
    """Wrap words into at most max_lines lines, each <= max_width.
    For 2 lines the split is balanced (the wider line is as narrow as
    possible), so a lone emoji or word does not end up alone on line 2.
    Returns the lines, or None if the words do not fit in max_lines."""
    if not words:
        return []
    whole = " ".join(words)
    if _measure_title_width(whole, fontsize, font_path) <= max_width:
        return [whole]
    if max_lines < 2:
        return None
    best: list[str] | None = None
    best_max: float | None = None
    for i in range(1, len(words)):
        l1 = " ".join(words[:i])
        l2 = " ".join(words[i:])
        w1 = _measure_title_width(l1, fontsize, font_path)
        w2 = _measure_title_width(l2, fontsize, font_path)
        if w1 <= max_width and w2 <= max_width:
            m = max(w1, w2)
            if best_max is None or m < best_max:
                best = [l1, l2]
                best_max = m
    if best is not None:
        return best
    if max_lines > 2:
        # greedy fallback for >2 lines (not used: title_max_lines is 2)
        lines: list[str] = []
        cur = ""
        for word in words:
            cand = f"{cur} {word}".strip() if cur else word
            if _measure_title_width(cand, fontsize, font_path) <= max_width:
                cur = cand
            elif not cur:
                return None
            else:
                lines.append(cur)
                if len(lines) >= max_lines:
                    return None
                cur = word
        if cur:
            lines.append(cur)
        return lines if lines and len(lines) <= max_lines else None
    return None


def _fit_title(title: str, styles: dict,
               font_path: str | None = None
               ) -> tuple[list[str], int, list[str]]:
    """Fit a title into at most title_max_lines lines of at most
    title_max_width_px. Wraps words and shrinks the font instead of
    cutting the title off. An explicit '|' still forces a line break.
    Returns (lines, fontsize, warnings). Only as a last resort (still
    too wide at title_min_fontsize) is a line truncated with '…'."""
    lim = styles["limits"]
    max_lines = int(lim["title_max_lines"])
    max_chars = int(lim.get("title_max_chars", 22))
    max_width = float(lim.get("title_max_width_px", 1000))
    base_size = int(styles["text"]["title_fontsize"])
    min_size = int(lim.get("title_min_fontsize", 36))
    warnings: list[str] = []
    if not title:
        return [], base_size, warnings
    parts = [p.strip() for p in title.split("|")][:max_lines]
    if len(title.split("|")) > max_lines:
        warnings.append(f"title truncated to {max_lines} lines")
    words: list[str] = []
    for p in parts:
        words.extend(p.split())
    # If the user gave explicit '|' breaks, keep them as the first
    # choice: try the parts as-is before falling back to word wrap.
    size = base_size
    while size >= min_size:
        lines: list[str] | None = None
        if len(parts) > 1 and all(
                _measure_title_width(p, size, font_path) <= max_width
                for p in parts):
            lines = parts
        else:
            lines = _wrap_words(words, max_lines, max_width, size,
                                font_path)
        if lines is not None:
            if size < base_size:
                warnings.append(
                    f"title font shrunk to {size}pt to fit")
            return lines, size, warnings
        size -= 4
    # Last resort at the minimum size: wrap, then truncate the final
    # line with an ellipsis rather than dropping words silently.
    lines = _wrap_words(words, max_lines, max_width, min_size, font_path)
    if lines is None:
        lines = [words[0]] if words else []
        # single over-wide word: hard-truncate it
        while lines and _measure_title_width(lines[0], min_size,
                                            font_path) > max_width:
            lines[0] = lines[0][:-1]
        if lines:
            lines[0] = lines[0] + "…"
    elif _measure_title_width(lines[-1], min_size, font_path) > max_width:
        while _measure_title_width(lines[-1], min_size,
                                   font_path) > max_width and len(lines[-1]) > 1:
            lines[-1] = lines[-1][:-1]
        lines[-1] = lines[-1] + "…"
    warnings.append(f"title truncated to fit at {min_size}pt")
    return lines, min_size, warnings


def _truncate_title(title: str, styles: dict) -> tuple[list[str], list[str]]:
    """Backwards-compatible wrapper: returns (lines, warnings) only."""
    lines, _size, warnings = _fit_title(title, styles)
    return lines, warnings


def _beat_splits(analysis: dict, beat_max_s: float, styles: dict) -> list[float]:
    """Split points so no segment exceeds beat_max_s. Prefers the middle of a
    silence gap within 0.4 s of the ideal point, else the exact point.
    A real cut within 0.3 s of the ideal point serves as the boundary itself
    (no extra split is added). Never within 0.3 s of a real cut; no segment
    under 1.0 s."""
    lim = styles["limits"]
    dur = analysis["duration_s"]
    cuts = sorted(analysis.get("cut_times", []))
    silences = analysis.get("silence_segments", [])
    min_seg = lim["min_segment_s"]
    window = lim["beat_split_silence_window_s"]
    min_gap = lim["beat_split_min_gap_to_cut_s"]
    splits: list[float] = []
    last = 0.0
    ideal = beat_max_s
    while ideal < dur - min_seg:
        near_cut = next((c for c in cuts if abs(c - ideal) < min_gap), None)
        if near_cut is not None and near_cut - last >= min_seg:
            # the real cut is the boundary; resume from it
            last = near_cut
            ideal = near_cut + beat_max_s
            continue
        t = ideal
        for s in silences:
            mid = (s["start"] + s["end"]) / 2
            if abs(mid - ideal) <= window and \
                    last + min_seg <= mid <= last + beat_max_s:
                t = mid
                break
        if all(abs(t - c) >= min_gap for c in cuts) and t - last >= min_seg \
                and dur - t >= min_seg:
            splits.append(_round_frame(t))
            last = t
            ideal = t + beat_max_s
        else:
            ideal += 0.5
            if ideal - last > beat_max_s + 1.0:
                ideal = last + beat_max_s + 0.5
    return splits


def _segments(analysis: dict, splits: list[float]) -> list[dict]:
    dur = analysis["duration_s"]
    # real cuts are natural boundaries too, so no segment spans a cut
    bounds = sorted({0.0, dur} | set(splits) |
                    {c for c in analysis.get("cut_times", []) if 0 < c < dur})
    segs = []
    for i in range(len(bounds) - 1):
        s, e = _round_frame(bounds[i]), _round_frame(bounds[i + 1])
        if e - s >= 0.2:
            segs.append({"start": s, "end": e})
    # merge segments shorter than 1.0 s (PRD: no segment under 1.0 s),
    # forward unless that would break the 3.0 s cap, then backward
    merged: list[dict] = []
    for seg in segs:
        if merged and (seg["end"] - seg["start"]) < 1.0:
            prev = merged[-1]
            if seg["end"] - prev["start"] <= 3.0 + 1e-6:
                prev["end"] = seg["end"]
                continue
        if merged and (merged[-1]["end"] - merged[-1]["start"]) < 1.0 \
                and seg["end"] - merged[-1]["start"] <= 3.0 + 1e-6:
            merged[-1]["end"] = seg["end"]
            continue
        merged.append(dict(seg))
    # a trailing short segment merges backward
    if len(merged) > 1 and (merged[-1]["end"] - merged[-1]["start"]) < 1.0:
        merged[-2]["end"] = merged[-1]["end"]
        merged.pop()
    return merged


def build_plan(analysis: dict, profile: str, styles: dict,
               title: str = "", credit: str = "",
               layout: str | None = None, sfx_dir: str = "",
               engine: str = "ffmpeg",
               transcript: dict | None = None,
               story: dict | None = None,
               features_enabled: bool = True,
               hook_enabled: bool = True,
               music_track: dict | None = None,
               font_path: str | None = None) -> tuple[dict, list[str]]:
    """Returns (plan, warnings). Raises PlanError on invalid input.

    transcript/story drive the reference-style finish (hook freeze, payoff,
    closing); see styles.toml [features]. Video-changing features need a
    transcript; audio-only ones (clicks, bed, sting) apply whenever enabled.
    hook_enabled is the freeze-frame hook's own toggle (UI checkbox /
    --no-hook), independent of features_enabled: when False there is no
    freeze, no hook text, no circle and no payoff/closing, and the plan
    duration is the input duration — the video renders plainly.
    music_track = {"path": ..., "gain_db": ...} replaces the procedural
    sine bed with a real library track (see music.py).
    """
    lim = styles["limits"]
    zoom_cap = lim["zoom_cap"]
    profiles = styles["profile"]
    if profile not in profiles:
        raise PlanError(f"unknown profile {profile!r}")
    prof = dict(profiles[profile])
    if layout is None:
        layout = prof.get("layout", "none")
    if layout not in ("frame", "window", "none"):
        raise PlanError(f"unknown layout {layout!r}")
    zoom = float(prof.get("zoom", 1.0))
    if zoom > zoom_cap:
        raise PlanError(f"zoom {zoom} exceeds cap {zoom_cap}")
    if zoom < 1.0:
        raise PlanError(f"zoom {zoom} below 1.0")

    warnings: list[str] = []
    title_lines, title_fontsize, tw = _fit_title(title, styles, font_path)
    warnings += tw
    if credit and len(credit) > 40:
        credit = credit[:39] + "…"
        warnings.append("credit truncated to 40 chars")

    dur = analysis["duration_s"]
    cuts = analysis.get("cut_times", [])
    peaks = analysis.get("peaks", [])[: int(prof.get("shake_peaks", 0))]
    edits: list[dict] = []
    ops: list[dict] = []

    # --- beat splits + segments (reaction / gaming only) ---
    segments: list[dict] = []
    if profile in ("reaction", "gaming"):
        beat_max = float(prof["beat_max_s"])
        splits = _beat_splits(analysis, beat_max, styles)
        for t in splits:
            edits.append({"op": "beat_split", "at": t})
        segments = _segments(analysis, splits)
        # gaming shake segments: split around each peak (0.5 s centred)
        shake_s = float(prof.get("shake_s", 0.5))
        shake_bounds: list[float] = []
        if profile == "gaming":
            for p in peaks:
                s0 = max(0.0, p["time"] - shake_s / 2)
                s1 = min(dur, p["time"] + shake_s / 2)
                shake_bounds.append((s0, s1))
            if shake_bounds:
                bounds = sorted({0.0, dur} |
                                {b for pair in shake_bounds for b in pair} |
                                {s["start"] for s in segments} |
                                {s["end"] for s in segments})
                # rebuild segments from all bounds, marking shake ones
                segs2 = []
                for i in range(len(bounds) - 1):
                    s, e = _round_frame(bounds[i]), _round_frame(bounds[i + 1])
                    if e - s < 0.5:
                        continue
                    mid = (s + e) / 2
                    is_shake = any(abs(mid - p["time"]) <= shake_s / 2 + 0.01
                                   for p in peaks)
                    segs2.append({"start": s, "end": e, "shake": is_shake})
                segments = segs2
        # punch zoom on alternate segments
        for i, seg in enumerate(segments):
            seg["zoom"] = 1.0
            if seg.get("shake"):
                continue
            if i % 2 == 1:
                seg["zoom"] = zoom
                edits.append({"op": "punch_zoom", "start": seg["start"],
                              "end": seg["end"], "scale": zoom})
            if seg.get("shake"):
                edits.append({"op": "hit_shake", "start": seg["start"],
                              "end": seg["end"]})
        for seg in segments:
            if seg.get("shake"):
                edits.append({"op": "hit_shake", "start": seg["start"],
                              "end": seg["end"]})
    else:
        segments = [{"start": 0.0, "end": _round_frame(dur), "zoom": 1.0}]

    # --- sound effects ---
    sfx: list[dict] = []
    gap = float(prof.get("sfx_gap_s", lim["sfx_min_gap_s"]))
    if profile == "reaction" and analysis.get("has_audio"):
        last = -1e9
        every_second = cuts[1::2]  # every second cut
        for t in every_second:
            if t - last >= gap:
                sfx.append({"op": "sfx", "at": round(t, 3), "sound": "whoosh",
                            "db": float(prof["whoosh_db"])})
                last = t
    if profile == "gaming" and analysis.get("has_audio"):
        for p in peaks:
            sfx.append({"op": "sfx", "at": p["time"], "sound": "boom",
                        "db": float(prof["boom_db"])})
        last = -1e9
        for e in edits:
            if e["op"] == "beat_split" and e["at"] - last >= gap:
                sfx.append({"op": "sfx", "at": e["at"], "sound": "whoosh",
                            "db": float(prof["whoosh_db"])})
                last = e["at"]
        sfx.sort(key=lambda s: s["at"])
        # enforce min gap across all sfx
        kept: list[dict] = []
        for s in sfx:
            if not kept or s["at"] - kept[-1]["at"] >= lim["sfx_min_gap_s"]:
                kept.append(s)
        sfx = kept
    edits.extend(sfx)

    # --- reference-style finish (styles.toml [features]) ---
    feat = styles.get("features", {})
    feat_on = bool(features_enabled and feat.get("enabled", True))
    hook = None
    hold = 0.0
    moral_s = closing_s = None
    bed = bool(feat_on and analysis.get("has_audio"))
    # The freeze-frame hook is its own toggle (hook_enabled), independent
    # of the other reference features: it runs whenever the user ticked it,
    # whether or not features are on. The bed / clicks / sting below stay
    # gated on feat_on.
    if feat_on or hook_enabled:
        hold_s = float(feat.get("hook_hold_s", 1.5))
        segs_in = (transcript or {}).get("segments", []) if transcript else []
        if hook_enabled and segs_in and story is not None:
            # hook segment: chosen by the LLM / heuristic (best early line),
            # not always segment 0 — freeze at ITS end
            hi = int(story.get("hook_segment", 0) or 0)
            hi = max(0, min(hi, len(segs_in) - 1))
            first = segs_in[hi]
            freeze_at = min(float(first["end"]),
                            float(feat.get("hook_max_freeze_at_s", 2.5)))
            if freeze_at >= 0.3:
                hold = hold_s
                l1 = (story.get("thought_line1") or "In His Mind:").strip()
                l2 = (story.get("thought_line2") or "").strip()
                area = float(analysis.get("face_area_mean", 0.0))
                side = (area ** 0.5) * 1080 if area > 0 else 130.0
                rx = int(min(340, max(140, side * 1.6)))
                fc0 = analysis.get("face_center", {"x": 0.5, "y": 0.40})
                # fallback circle only: render() re-detects the face on the
                # freeze frame itself and overwrites this before drawing
                hook = {
                    "freeze_at": round(freeze_at, 3),
                    "hold_s": hold,
                    "lines": [l1, l2] if l2 else [l1],
                    "circle": {"x": int(fc0["x"] * 1080),
                               "y": int(fc0["y"] * 1920),
                               "rx": rx, "ry": int(rx * 1.15)},
                    "source": story.get("source", "heuristic"),
                }
                moral_s = float(story.get("moral_start", dur * 0.75))
                closing_s = float(story.get("closing_start", dur - 1.5))
        # shift helper: original timeline -> output timeline
        def _sh(t: float) -> float:
            return t + hold if hook is not None and t >= hook["freeze_at"] else t
        if hook is not None:
            moral_s = _sh(moral_s)
            closing_s = _sh(closing_s)
            # frame-boundary rounding must match the segment bounds, or the
            # payoff/closing marking below misses by one frame
            moral_s = _round_frame(moral_s)
            closing_s = _round_frame(closing_s)
            out_dur = _round_frame(dur + hold)
            # shift pre-existing edits (whoosh/boom sfx, beat splits, zooms)
            # into the output timeline: everything at/after the freeze moves
            for e in edits:
                if "at" in e:
                    e["at"] = round(_sh(e["at"]), 3)
                if "start" in e and "end" in e:
                    e["start"] = _round_frame(_sh(e["start"]))
                    e["end"] = _round_frame(_sh(e["end"]))
            # split segments at the freeze, insert the frozen still
            fa = hook["freeze_at"]
            new_segs: list[dict] = []
            for seg in segments:
                s, e = seg["start"], seg["end"]
                if e <= fa:
                    new_segs.append(seg)
                elif s >= fa:
                    new_segs.append({**seg, "start": _round_frame(_sh(s)),
                                     "end": _round_frame(_sh(e))})
                else:
                    new_segs.append({**seg, "end": _round_frame(fa)})
                    new_segs.append({**seg, "start": _round_frame(fa + hold),
                                     "end": _round_frame(_sh(e))})
            new_segs.append({"start": _round_frame(fa),
                             "end": _round_frame(fa + hold),
                             "zoom": 1.0, "freeze": True, "frame_at": fa})
            new_segs.sort(key=lambda g: g["start"])
            segments = new_segs
            # payoff + closing boundaries: split, then mark
            pz = float(feat.get("payoff_zoom", 1.08))
            if pz > zoom_cap:
                raise PlanError(f"payoff zoom {pz} exceeds cap {zoom_cap}")
            if moral_s is not None and closing_s is not None \
                    and closing_s - moral_s >= 1.0:
                split_at = []
                for b in (moral_s, closing_s):
                    if 0 < b < out_dur:
                        split_at.append(_round_frame(b))
                cut_segs: list[dict] = []
                for seg in segments:
                    if seg.get("freeze"):
                        cut_segs.append(seg)
                        continue
                    bounds = [seg["start"], seg["end"]]
                    for b in split_at:
                        if seg["start"] < b < seg["end"]:
                            bounds.append(b)
                    bounds = sorted(set(bounds))
                    for a2, b2 in zip(bounds, bounds[1:]):
                        cut_segs.append({**seg, "start": a2, "end": b2})
                segments = cut_segs
                # merge slivers (<0.5 s, no special flags) into the previous
                # segment — frame rounding at split points creates them
                merged_segs: list[dict] = []
                for seg in segments:
                    if (not seg.get("freeze") and not seg.get("push_in")
                            and not seg.get("dim") and merged_segs
                            and seg["end"] - seg["start"] < 0.5):
                        merged_segs[-1]["end"] = seg["end"]
                        continue
                    merged_segs.append(seg)
                segments = merged_segs
                for seg in segments:
                    if seg.get("freeze"):
                        continue
                    if seg["start"] >= moral_s - 1e-6 and \
                            seg["end"] <= closing_s + 1e-6:
                        seg["push_in"] = True
                        seg["zoom"] = 1.0
                    elif seg["start"] >= closing_s - 1e-6:
                        seg["dim"] = True
            dur = out_dur
            ops.append({"op": "hook", "at": hook["freeze_at"],
                        "hold_s": hold})
            if moral_s is not None:
                ops.append({"op": "payoff", "at": round(moral_s, 3)})
            if closing_s is not None:
                ops.append({"op": "closing", "at": round(closing_s, 3)})
        if bed:
            ops.append({"op": "bed"})
        # clicks at detected cuts, placed in the quietest nearby spot
        # (reference rule); a cut with no silent gap still gets a soft
        # click — the user asked for a transition sound at every scene move.
        # Audio-only: gated on feat_on, not on the hook toggle.
        if feat_on and analysis.get("has_audio"):
            click_db = float(feat.get("click_db", -18))
            lead = float(feat.get("click_lead_s", 0.10))
            clicks: list[dict] = []
            for t in analysis.get("cut_times", []):
                clicks.append({"op": "sfx", "at": round(_sh(t) - lead, 3),
                               "sound": "click", "db": click_db})
            if hook is not None:
                clicks.append({"op": "sfx",
                               "at": round(hook["freeze_at"] + hold - lead, 3),
                               "sound": "click", "db": click_db})
            # enforce min gap across clicks and against other sfx
            other_at = [e["at"] for e in edits if e["op"] == "sfx"]
            kept_c: list[dict] = []
            for c in sorted(clicks, key=lambda e: e["at"]):
                if c["at"] < 0.05:
                    continue
                if all(abs(c["at"] - k["at"]) >= lim["sfx_min_gap_s"]
                       for k in kept_c) and \
                   all(abs(c["at"] - o) >= 0.25 for o in other_at):
                    kept_c.append(c)
            edits.extend(kept_c)
        # Freeze-start click + keyboard typing SFX (Osman, 2026-11-27):
        # tied to the HOOK, not to Reference style — they play on every
        # video where the freeze-frame hook is used, even with Reference
        # style off. Both soft, background level, not loud. The freeze
        # click always lands; a cut click within the min gap of it is
        # dropped so they never double up.
        if hook is not None and analysis.get("has_audio"):
            lead = float(feat.get("click_lead_s", 0.10))
            freeze_at = round(hook["freeze_at"] - lead, 3)
            if freeze_at >= 0.05:
                edits[:] = [e for e in edits
                            if not (e["op"] == "sfx"
                                    and e["sound"] == "click"
                                    and abs(e["at"] - freeze_at)
                                    < lim["sfx_min_gap_s"])]
                edits.append({"op": "sfx", "at": freeze_at,
                              "sound": "click",
                              "db": float(feat.get("freeze_click_db", -24))})
            # soft keyboard typing beat under the hook text while it
            # types, for the whole hold
            edits.append({"op": "sfx",
                          "at": round(hook["freeze_at"], 3),
                          "sound": "typing",
                          "db": float(feat.get("typing_db", -28)),
                          "dur": round(hold, 3)})
        # Closing sting: audio-only, gated on feat_on like the clicks.
        if feat_on and closing_s is not None:
            edits.append({"op": "sfx", "at": round(closing_s, 3),
                          "sound": "boom",
                          "db": float(feat.get("sting_db", -6))})
        # keep sfx time-ordered (clicks/sting were appended after the
        # profile sfx); non-sfx edits keep their original order
        non_sfx = [e for e in edits if e["op"] != "sfx"]
        sfx_all = sorted([e for e in edits if e["op"] == "sfx"],
                         key=lambda e: e["at"])
        edits = non_sfx + sfx_all

    # --- layout / title / credit ops ---
    if music_track:
        ops.append({"op": "music", "track": os.path.basename(
            music_track.get("path", ""))})
    # The frame/window layout (blurred background) applies whenever the
    # plan carries that layout — NOT only for reaction. It used to be
    # gated on profile == "reaction", so a podcast clip never got a
    # background even when the plan said layout=frame (Osman, 2026-11-25:
    # his podcast-classified clip came out full-frame with no background).
    # The pure podcast passthrough (no title/credit/hook/bed/sfx) never
    # reaches the filtergraph anyway, so this does not break it.
    if layout == "frame":
        ops.append({"op": "layout_frame"})
    elif layout == "window":
        ops.append({"op": "layout_window"})
        warnings.append("layout=window crops the picture to 1080x1000; "
                        "captions near the top/bottom may be cut off")
    if title_lines:
        ops.append({"op": "title", "lines": title_lines})
    if credit:
        ops.append({"op": "credit", "text": credit})

    # loudness op (podcast: only if > tolerance off)
    lufs = analysis.get("lufs_integrated", -14.0)
    target = styles["loudness"]["target_lufs"]
    if profile == "podcast":
        if abs(lufs - target) > float(prof.get("loudness_tolerance_lu", 1.0)):
            ops.append({"op": "loudnorm"})
        else:
            ops.append({"op": "no_change_needed"})
    else:
        if analysis.get("has_audio"):
            ops.append({"op": "loudnorm"})
    if not analysis.get("has_audio"):
        warnings.append("no audio track: sfx and loudnorm skipped")

    # face-centre clamp for zoom anchoring (PRD section 8)
    fc = analysis.get("face_center", {"x": 0.5, "y": 0.40})
    fx = min(0.7, max(0.3, fc["x"]))
    fy = min(0.55, max(0.25, fc["y"]))

    plan = {
        "input": analysis.get("input", ""),
        "profile": profile,
        "layout": layout,
        "engine": engine,
        "duration_s": dur,
        "segments": segments,
        "edits": edits,
        "ops": ops,
        "title_lines": title_lines,
        "title_fontsize": title_fontsize,
        "credit": credit,
        "hook": hook,
        "bed": bed,
        "music_track": music_track,
        "face_anchor": {"x": round(fx, 3), "y": round(fy, 3)},
        "sfx_dir": sfx_dir,
        "overlays": [],  # Hyperframes (v2) only; empty in v1
        "ffmpeg_args": None,
    }
    # hard validation: no zoom above cap anywhere in the plan
    for seg in segments:
        if seg.get("zoom", 1.0) > zoom_cap:
            raise PlanError(f"segment zoom {seg['zoom']} exceeds cap {zoom_cap}")
    return plan, warnings
