"""render.py — turn plan.json into one ffmpeg command, run it, verify output.

Rules (PRD sections 8-9):
- text always via textfile=, never inline
- segment times rounded to 30 fps frame boundaries (done in plan.py)
- crop sizes forced even
- output to <name>.finished.mp4.part, rename only when verified
- podcast: picture stream copied, never re-encoded
"""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import tempfile

from .probe import ffprobe

FFMPEG_ERR_LINES = 40

# Current ffmpeg process, for server cancel. Set by render(), cleared after.
CURRENT_PROC: dict = {"proc": None}


class RenderError(Exception):
    def __init__(self, message, exit_code=3):
        super().__init__(message)
        self.exit_code = exit_code


def _run(cmd, timeout=600):
    return subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout,
                          stdin=subprocess.DEVNULL)


def _filter_path(p: str) -> str:
    """Make a filesystem path safe to embed in an ffmpeg filter
    description, returned as a single-quoted token. In a filtergraph
    `:` separates options, so a bare `C:` drive letter breaks parsing
    ("No option name near ...") — and `\\:` does NOT protect it: the
    parser unescapes it and then still splits on the colon (verified
    2026-11-24: `fontfile=C\\:/Users/Paradise Computers/...` fails).
    The form that parses is a single-quoted value:
    `fontfile='C\\:/Users/Paradise Computers/.../Poppins-Bold.ttf'`
    (verified with ffmpeg on a path with a space AND a drive colon).
    Forward slashes work on Windows too, and a `'` in a path is
    escaped as `\\'`. Linux paths are quoted the same way, harmless."""
    if not p:
        return "''"
    esc = p.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    return f"'{esc}'"


def find_font(config_font: str = "") -> str | None:
    """Poppins Bold, else config path, else DejaVu Sans Bold.

    The bundled Poppins in clipfinish/assets/fonts/ comes first, so the
    tool uses it on any machine (including a Windows install from the
    zip) without the font being installed system-wide.
    """
    candidates = []
    if config_font:
        candidates.append(config_font)
    bundled = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "assets", "fonts", "Poppins-Bold.ttf")
    candidates.append(bundled)
    for p in ("/usr/share/fonts/truetype/poppins/Poppins-Bold.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf"):
        candidates.append(p)
    for p in candidates:
        if p and os.path.isfile(p):
            return p
    return None


_EMOJI_FONT_NAME = "NotoColorEmoji.ttf"
# Noto Color Emoji is bitmap-only, so Pillow only loads it at a strike
# size. The bundled 2.047 file's strike is 109 (128/136 fail with
# "invalid pixel size", verified 2026-11-24); other builds differ, so
# try the known strikes in order.
_EMOJI_STRIKES = (109, 128, 136, 96)


def _load_emoji_font(path: str):
    """(font, strike) for a bitmap-only emoji font, or (None, None)."""
    from PIL import ImageFont
    for size in _EMOJI_STRIKES:
        try:
            return ImageFont.truetype(path, size), size
        except OSError:
            continue
    return None, None


def _emoji_font_path(font_path: str | None) -> str | None:
    """Noto Color Emoji bundled next to the text font (assets/fonts/)."""
    if not font_path:
        return None
    cand = os.path.join(os.path.dirname(font_path), _EMOJI_FONT_NAME)
    return cand if os.path.isfile(cand) else None


def _is_emoji_char(ch: str) -> bool:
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


def _has_emoji(text: str) -> bool:
    return any(_is_emoji_char(c) for c in text)


def _split_emoji_runs(text: str) -> list[tuple[bool, str]]:
    """Split into (is_emoji, substring) runs. ZWJ / variation selectors /
    skin tones ride with the emoji run; a digit/#/* followed by a keycap
    (FE0F? + 20E3) counts as emoji too."""
    runs: list[list] = []

    def _push(is_emoji: bool, s: str) -> None:
        if runs and runs[-1][0] == is_emoji:
            runs[-1][1] += s
        else:
            runs.append([is_emoji, s])

    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch in "0123456789#*" and i + 2 < n and text[i + 1] == "\ufe0f" \
                and text[i + 2] == "\u20e3":
            _push(True, text[i:i + 3])
            i += 3
            continue
        if ch in "0123456789#*" and i + 1 < n and text[i + 1] == "\u20e3":
            _push(True, text[i:i + 2])
            i += 2
            continue
        _push(_is_emoji_char(ch), ch)
        i += 1
    return [(e, s) for e, s in runs]


def _render_text_png(line: str, fontsize: int, color: str, font_path: str,
                     emoji_font: str, stroke_w: int,
                     out_path: str) -> str | None:
    """Render one title/credit line that contains emoji to a transparent
    PNG: Poppins for text, Noto Color Emoji for emoji. Returns out_path,
    or None if Pillow is unavailable (caller falls back to drawtext,
    where the emoji shows as a box). drawtext cannot do this itself:
    Noto Color Emoji is bitmap-only, so FreeType refuses every size
    inside ffmpeg ('Could not set font size ... invalid library handle',
    verified 2026-11-24). Emoji are rendered one base glyph at a time:
    joiners, variation selectors and skin-tone modifiers are skipped
    (no text shaper here, so a toned hand shows as the default hand
    rather than a stray coloured square)."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return None
    # ffmpeg drawtext takes 0xRRGGBB (styles title_line2_color); Pillow
    # needs #RRGGBB. Line 2 of a title with an emoji hits this path.
    if isinstance(color, str) and color.lower().startswith("0x"):
        color = "#" + color[2:]
    try:
        text_font = ImageFont.truetype(font_path, fontsize)
    except OSError:
        return None
    emoji_font_obj, strike = _load_emoji_font(emoji_font)
    if emoji_font_obj is None:
        return None
    ascent, descent = text_font.getmetrics()
    text_h = ascent + descent + 2 * stroke_w
    # Emoji glyphs are square; centre them on the text cap centre.
    # The glyph nearly fills its strike box (the skull's content spans
    # y 3..108 of 109), so render it at FULL fontsize and give it a
    # margin by making the slot bigger than the glyph — shrinking the
    # glyph to 0.85x (round 8) made it complete but visibly smaller and
    # thinner than the text. The slot is fontsize + 2*margin wide/tall.
    cap_half = int(round(fontsize * 0.35))
    margin = max(4, int(round(fontsize * 0.12)))
    slot_size = fontsize + 2 * margin
    emoji_top = stroke_w + ascent - cap_half - slot_size // 2
    shift = max(0, -emoji_top)
    emoji_top += shift
    pieces: list[tuple[object, int]] = []  # (PIL image, top offset)
    width = 0
    for is_emoji, s in _split_emoji_runs(line):
        if not s:
            continue
        if is_emoji:
            for ch in s:
                o = ord(ch)
                if o in (0x200D, 0xFE0F) or 0x1F3FB <= o <= 0x1F3FF \
                        or o == 0x20E3:
                    continue
                if ch in "0123456789#*":
                    # keycap base: a plain digit from the text font
                    w = int(round(text_font.getlength(ch)))
                    im = Image.new("RGBA", (w + 2 * stroke_w, text_h),
                                   (0, 0, 0, 0))
                    d = ImageDraw.Draw(im)
                    d.text((stroke_w, shift + stroke_w), ch, font=text_font,
                           fill=color, stroke_width=stroke_w,
                           stroke_fill="black", anchor="la")
                    pieces.append((im, 0))
                    width += im.width
                    continue
                # The Noto Color Emoji strike box is 109, but some glyphs'
                # ink OVERFLOWS it: the skull's crossed bones extend ~8px
                # past the right edge and ~15px past the bottom (measured
                # 2026-11-24: ink bbox 122x122 in a 109 box). Drawing into
                # a 109x109 image CLIPS those bone ends — that is why the
                # right-side bones looked cut off. Fix: draw into a big
                # padded canvas, crop to the real ink bbox, and scale so
                # the EM BOX (strike, 109) maps to fontsize — NOT the ink
                # bbox. Resizing the ink bbox (122) to fontsize made the
                # skull head only ~37px at 64pt while the text cap height
                # is ~45px, so it looked two-thirds size (browser test,
                # 2026-11-25). Scaling by fontsize/strike puts the head
                # at ~41px, near the text cap height, and the overflowing
                # bones still fit in the slot.
                pad = 40
                canvas_size = strike + 2 * pad
                big = Image.new("RGBA", (canvas_size, canvas_size),
                                (0, 0, 0, 0))
                db = ImageDraw.Draw(big)
                db.text((pad, pad), ch, font=emoji_font_obj,
                        embedded_color=True)
                import numpy as _np
                _alpha = _np.asarray(big)[:, :, 3]
                _ys, _xs = _np.where(_alpha > 10)
                if len(_xs) == 0:
                    continue
                _x0, _y0 = int(_xs.min()), int(_ys.min())
                _x1, _y1 = int(_xs.max()), int(_ys.max())
                _crop = big.crop((_x0, _y0, _x1 + 1, _y1 + 1))
                _scale = fontsize / strike
                _nw = max(1, int(round(_crop.width * _scale)))
                _nh = max(1, int(round(_crop.height * _scale)))
                im = _crop.resize((_nw, _nh), Image.LANCZOS)
                slot = Image.new("RGBA", (slot_size, slot_size),
                                 (0, 0, 0, 0))
                slot.paste(im, ((slot_size - _nw) // 2,
                                (slot_size - _nh) // 2), im)
                pieces.append((slot, emoji_top))
                width += slot_size
        else:
            w = int(round(text_font.getlength(s)))
            im = Image.new("RGBA", (w + 2 * stroke_w, text_h), (0, 0, 0, 0))
            d = ImageDraw.Draw(im)
            d.text((stroke_w, shift + stroke_w), s, font=text_font, fill=color,
                   stroke_width=stroke_w, stroke_fill="black", anchor="la")
            pieces.append((im, 0))
            width += im.width
    if not pieces:
        return None
    canvas_h = max(top + im.height for im, top in pieces)
    canvas = Image.new("RGBA", (max(1, width), max(1, canvas_h)),
                       (0, 0, 0, 0))
    x = 0
    for im, top in pieces:
        canvas.paste(im, (x, top), im)
        x += im.width
    canvas.save(out_path)
    return out_path


def _emoji_ready(font_path: str | None) -> tuple[bool, str]:
    """Can an emoji title be rendered? Returns (ok, reason). A missing
    Pillow or emoji font used to fail SILENTLY — _render_text_png
    returned None and the line fell back to drawtext, which shows a
    tofu box. That is how "Data Breach 💀" shipped as "Data Breach ☒"
    on a PC where `pip install -e.` had not been re-run after the
    update (2026-11-24). Now the render fails loudly instead (see
    _emoji_png_or_raise)."""
    efont = _emoji_font_path(font_path)
    if efont is None:
        return False, ("NotoColorEmoji.ttf is missing from this install — "
                       "re-download the latest zip (the font is bundled in "
                       "clipfinish/assets/fonts/)")
    try:
        import PIL  # noqa: F401
    except ImportError:
        return False, ("Pillow is not installed — the emoji renderer needs "
                       "it. Run: .venv\\Scripts\\python.exe -m pip install "
                       "-e. (Windows) or .venv/bin/python -m pip install -e. "
                       "(Mac/Linux), then re-run")
    return True, ""


def _emoji_png_or_raise(line: str, fontsize: int, color: str,
                        font_path: str | None, stroke_w: int,
                        out_path: str) -> str:
    """Render an emoji title/credit line to a PNG, or raise RenderError
    with the exact fix. Never silently fall back to drawtext (tofu)."""
    ok, why = _emoji_ready(font_path)
    if not ok:
        raise RenderError(f"emoji in title {line!r}: {why}")
    efont = _emoji_font_path(font_path)
    png = _render_text_png(line, fontsize, color, font_path, efont,
                           stroke_w, out_path)
    if png is None:
        raise RenderError(
            f"emoji in title {line!r}: the emoji renderer failed "
            "(Pillow or the emoji font could not be loaded)")
    return png


def measure_loudnorm(path: str) -> dict:
    cmd = ["ffmpeg", "-v", "info", "-i", path, "-vn",
           "-af", "loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json",
           "-f", "null", "-"]
    r = _run(cmd)
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", r.stderr or "", re.S)
    if not m:
        raise RenderError("loudnorm measurement failed")
    try:
        d = json.loads(m.group(0))
        return {k: float(d[k]) for k in
                ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")}
    except (ValueError, KeyError) as e:
        raise RenderError(f"loudnorm measurement parse failed: {e}")


def default_sfx_dir() -> str:
    """Bundled SFX (clipfinish/assets/sfx/): real Mixkit sounds, so the
    tool uses them on any machine without the operator supplying files.
    Returns "" when the folder is absent (render then synthesizes)."""
    d = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     "assets", "sfx")
    return d if os.path.isdir(d) else ""


def _sfx_input_args(sound: str, sfx_dir: str, tmpdir: str,
                    dur: float | None = None):
    """Return (input_args, filter_for_input, label) for one sound type.
    Prefers operator files whoosh/pop/boom/click/typing.{wav,mp3}; else
    synthesizes. dur (typing only) is how long the sound must last."""
    durations = {"whoosh": 0.35, "pop": 0.08, "boom": 0.6, "click": 0.05,
                 "typing": 1.5}
    d = dur if dur is not None else durations[sound]
    if not sfx_dir:
        sfx_dir = default_sfx_dir()
    for ext in ("wav", "mp3"):
        p = os.path.join(sfx_dir, f"{sound}.{ext}") if sfx_dir else ""
        if p and os.path.isfile(p):
            if sound == "typing":
                # loop the typing file so it covers the whole hold,
                # then trim to the hold length
                return (["-stream_loop", "-1", "-i", p],
                        f"atrim=0:{d},asetpts=PTS-STARTPTS,aresample=48000",
                        f"file:{sound}")
            return (["-i", p],
                    f"atrim=0:{d},asetpts=PTS-STARTPTS,aresample=48000",
                    f"file:{sound}")
    if sound == "typing":
        # synth fallback: soft pulsing noise at ~8 keystrokes/s
        return (["-f", "lavfi", "-i", f"anoisesrc=d={d}:c=white"],
                "highpass=f=1500,tremolo=f=8:d=0.5,aresample=48000",
                "synth:typing")
    if sound == "whoosh":
        src = ("anoisesrc=d=0.35:c=pink,bandpass=f=1200,"
               "afade=t=in:st=0:d=0.15,afade=t=out:st=0.15:d=0.2")
        return (["-f", "lavfi", "-i", "anoisesrc=d=0.35:c=pink"],
                "bandpass=f=1200,afade=t=in:st=0:d=0.15,"
                "afade=t=out:st=0.15:d=0.2,aresample=48000", "synth:whoosh")
    if sound == "pop":
        return (["-f", "lavfi", "-i", "sine=f=600:d=0.08"],
                "afade=t=out:st=0:d=0.08,aresample=48000", "synth:pop")
    if sound == "click":
        # short broadband tick for scene-change transitions (reference: a
        # <50 ms burst sitting in a near-silent gap just before the cut)
        return (["-f", "lavfi", "-i", "anoisesrc=d=0.05:c=white"],
                "highpass=f=2500,afade=t=out:st=0:d=0.05,aresample=48000",
                "synth:click")
    # boom
    return (["-f", "lavfi", "-i", "sine=f=55:d=0.6"],
            "lowpass=f=120,afade=t=out:st=0:d=0.6,aresample=48000",
            "synth:boom")


def _even(n: float) -> int:
    return max(2, int(n) // 2 * 2)


def _round_frame(t: float, fps: float = 30.0) -> float:
    return round(t * fps) / fps


def build_ffmpeg_args(inp: str, plan: dict, out_part: str, styles: dict,
                     font_path: str | None, tmpdir: str,
                     loud: dict | None) -> tuple[list[str], list[str]]:
    """Returns (argv, temp_files_to_keep). Raises RenderError."""
    lay = styles["layout"]
    txt = styles["text"]
    rnd = styles["render"]
    loud_cfg = styles["loudness"]
    W, H = lay["out_w"], lay["out_h"]
    profile = plan["profile"]
    segments = plan["segments"]
    fx, fy = plan["face_anchor"]["x"], plan["face_anchor"]["y"]
    need_crop = False
    info = ffprobe(inp)
    if info["width"] and info["height"]:
        need_crop = abs(info["width"] / info["height"] - 9 / 16) > 0.01

    inputs = ["-i", inp]
    filters: list[str] = []
    n_inputs = 1  # next free input index
    hook = plan.get("hook")
    assets = plan.get("hook_assets", {})
    freeze_idx = None
    if hook is not None and assets.get("freeze_png"):
        freeze_idx = n_inputs
        inputs += ["-loop", "1", "-t", f"{hook['hold_s']:.3f}",
                   "-i", assets["freeze_png"]]
        n_inputs += 1
    circ_idx = None
    if hook is not None and assets.get("circle_png"):
        circ_idx = n_inputs
        inputs += ["-i", assets["circle_png"]]
        n_inputs += 1
    bed_on = bool(plan.get("bed")) and info["has_audio"]
    bed_idx: list[int] = []
    music = plan.get("music_track") or {}
    if bed_on and music.get("path"):
        # real library track instead of the procedural sine pad: loop it
        # under the whole clip, levelled to the bed target by the caller.
        # Start at bed_start_s so a quiet intro never leaves the bed
        # inaudible at the start of the clip.
        bed_idx.append(n_inputs)
        start = float(music.get("bed_start_s", 0.0) or 0.0)
        if start > 0:
            inputs += ["-ss", f"{start:.1f}"]
        inputs += ["-stream_loop", "-1", "-i", music["path"]]
        n_inputs += 1
    elif bed_on:
        for f in styles.get("features", {}).get("bed_freqs_hz",
                                                [800, 1600, 2000]):
            bed_idx.append(n_inputs)
            inputs += ["-f", "lavfi", "-i",
                       f"sine=f={f}:d={plan['duration_s']:.3f}"]
            n_inputs += 1
    sfx_inputs: dict[str, int] = {}  # sound -> input index
    sfx_uses = [e for e in plan["edits"] if e["op"] == "sfx"]
    for e in sfx_uses:
        if e["sound"] not in sfx_inputs:
            # typing carries its own duration (the hook hold)
            dur = float(e["dur"]) if e.get("dur") else None
            args, _filt, _lbl = _sfx_input_args(
                e["sound"], plan.get("sfx_dir", ""), tmpdir, dur=dur)
            inputs += args
            sfx_inputs[e["sound"]] = n_inputs
            n_inputs += 1

    v_src = "0:v"
    if need_crop:
        # center-crop to 9:16 biased toward face centre
        cw = f"trunc(ih*9/16/2)*2"
        filters.append(
            f"[0:v]crop=w='{cw}':h='ih':x='(iw-ow)*{fx:.3f}':y=0,"
            f"fps={lay['out_fps']},setsar=1[vpre]")
        v_src = "vpre"
    else:
        filters.append(f"[0:v]fps={lay['out_fps']},setsar=1[vpre]")
        v_src = "vpre"

    # Freeze boundary in plan time: the freeze SEGMENT's end. The hook's
    # freeze_at can differ from the freeze segment's start by a
    # frame-rounding epsilon (clip 1: freeze_at 1.88 vs segment start
    # 1.867), so freeze_at + hold (3.38) sits 13 ms AFTER the first
    # post-freeze segment's start (3.367). Comparing against it left
    # that segment's start unshifted while its end was shifted, giving
    # an inverted trim (start 3.367 > end 3.233) -> zero frames and an
    # output 1.37 s short. The segment end is the exact boundary.
    fend = None
    if hook is not None:
        fend = hook["freeze_at"] + hook["hold_s"]
        for _s in segments:
            if _s.get("freeze"):
                fend = _s["end"]
                break

    seg_labels = []
    for n, seg in enumerate(segments):
        z = seg.get("zoom", 1.0)
        t0, t1 = seg["start"], seg["end"]
        # segments after the freeze are shifted +hold in the plan timeline,
        # but the source video is not: trim them from (t - hold)
        st0, st1 = t0, t1
        if hook is not None and not seg.get("freeze"):
            if t0 >= fend - 1e-6:
                st0 = t0 - hook["hold_s"]
            if t1 >= fend - 1e-6:
                st1 = t1 - hook["hold_s"]
            # never emit an inverted trim: a rounding edge must degrade to
            # a zero-length segment, never a negative one
            if st1 < st0:
                st1 = st0
        outs: list[str] = []
        if seg.get("freeze"):
            # frozen still: looped single frame + red circle + typed text
            filters.append(
                f"[{freeze_idx}:v]fps={lay['out_fps']},setsar=1,"
                f"scale={W}:{H}:flags=lanczos[fb{n}]")
            base = f"fb{n}"
            if circ_idx is not None:
                filters.append(
                    f"[{base}][{circ_idx}:v]overlay=0:0[fc{n}]")
                base = f"fc{n}"
            ass = assets.get("hook_ass")
            if ass:
                fdir = os.path.dirname(font_path) if font_path else ""
                filters.append(
                    f"[{base}]subtitles={_filter_path(ass)}"
                    f":fontsdir={_filter_path(fdir)}[s{n}]")
            else:
                filters.append(f"[{base}]null[s{n}]")
            outs.append(f"s{n}")
        elif seg.get("push_in"):
            # payoff: slow push-in. zoompan doubles frames when its input
            # is shared (measured: 64 in -> 128 out in the full graph),
            # so step the zoom in ~0.1 s chunks on the proven crop path.
            dz = float(styles.get("features", {}).get("payoff_zoom", 1.08)) - 1.0
            bounds = [t0]
            t = t0
            while t < t1 - 1e-6:
                nxt = _round_frame(min(t1, t + 0.1))
                if nxt <= t:
                    # frame rounding pinned t (segment end off the 30 fps
                    # grid, e.g. 29.967 -> 29.9667 < t1 - 1e-6): close the
                    # chunk at t1 instead of spinning forever
                    nxt = t1
                t = nxt
                if t > bounds[-1] + 1e-6:
                    bounds.append(t)
            for ci, (a2, b2) in enumerate(zip(bounds, bounds[1:])):
                zm = 1.0 + dz * ((a2 + b2) / 2 - t0) / max(1e-6, (t1 - t0))
                sa = st0 + (a2 - t0)
                sb = st0 + (b2 - t0)
                filters.append(
                    f"[{v_src}]trim=start={sa:.3f}:end={sb:.3f},"
                    f"setpts=PTS-STARTPTS,"
                    f"crop=w='trunc(iw/{zm:.4f}/2)*2':h='trunc(ih/{zm:.4f}/2)*2':"
                    f"x='(iw-ow)*{fx:.3f}':y='(ih-oh)*{fy:.3f}',"
                    f"scale={W}:{H}:flags=lanczos,setsar=1[s{n}_{ci}]")
                outs.append(f"s{n}_{ci}")
        elif seg.get("shake"):
            amp = max(2, int(W * styles["profile"]["gaming"]["shake_amp_pct"]))
            filters.append(
                f"[{v_src}]trim=start={st0:.3f}:end={st1:.3f},setpts=PTS-STARTPTS,"
                f"scale={_even(W * 1.04)}:{_even(H * 1.04)},"
                f"crop={W}:{H}:x='(iw-{W})/2+{amp}*sin(2*PI*12*t)':"
                f"y='(ih-{H})/2+{amp}*cos(2*PI*10*t)',setsar=1[s{n}]")
            outs.append(f"s{n}")
        elif z > 1.0:
            filters.append(
                f"[{v_src}]trim=start={st0:.3f}:end={st1:.3f},setpts=PTS-STARTPTS,"
                f"crop=w='trunc(iw/{z:.4f}/2)*2':h='trunc(ih/{z:.4f}/2)*2':"
                f"x='(iw-ow)*{fx:.3f}':y='(ih-oh)*{fy:.3f}',"
                f"scale={W}:{H}:flags=lanczos,setsar=1[s{n}]")
            outs.append(f"s{n}")
        else:
            filters.append(
                f"[{v_src}]trim=start={st0:.3f}:end={st1:.3f},setpts=PTS-STARTPTS,"
                f"scale={W}:{H}:flags=lanczos,setsar=1[s{n}]")
            outs.append(f"s{n}")
        if seg.get("dim") and not seg.get("freeze"):
            dim = float(styles.get("features", {}).get("closing_dim", -0.25))
            new_outs = []
            for j, lab in enumerate(outs):
                filters.append(f"[{lab}]eq=brightness={dim:.2f}[sd{n}_{j}]")
                new_outs.append(f"sd{n}_{j}")
            outs = new_outs
        seg_labels.extend(f"[{lab}]" for lab in outs)
    if len(seg_labels) > 1:
        filters.append(f"{''.join(seg_labels)}concat=n={len(seg_labels)}:v=1:a=0[vc]")
    else:
        filters.append(f"{seg_labels[0]}null[vc]")
    refs = [i for i, f in enumerate(filters) if f.startswith("[vpre]trim=")]
    if len(refs) > 1:
        for k, i in enumerate(refs):
            filters[i] = filters[i].replace("[vpre]", f"[vpre{k}]", 1)
        filters.append(f"[vpre]split={len(refs)}" + "".join(f"[vpre{k}]" for k in range(len(refs))))
    v_out = "vc"
    # layout: no black bars. The processed video itself, scaled down,
    # heavily blurred and darkened, fills the whole frame behind the
    # main video (live, so it always matches — including the freeze).
    # Blur at low res for speed, then scale back up.
    bg_sigma = float(lay.get("bg_blur_sigma", 18))
    bg_dark = float(lay.get("bg_darkness", 0.65))
    bg_sw = int(lay.get("bg_small_w", 270))
    bg_sh = int(lay.get("bg_small_h", 480))
    if plan["layout"] == "frame":
        filters.append(
            f"[vc]split[bg][fg];"
            f"[bg]scale={bg_sw}:{bg_sh},gblur=sigma={bg_sigma},"
            f"scale={W}:{H},"
            f"colorchannelmixer=rr={bg_dark}:gg={bg_dark}:bb={bg_dark}[bgblur];"
            f"[fg]scale={lay['frame_video_w']}:{lay['frame_video_h']}[fg2];"
            f"[bgblur][fg2]overlay={lay['frame_pad_x']}:{lay['frame_pad_y']}[vlay]")
        v_out = "vlay"
    elif plan["layout"] == "window":
        filters.append(
            f"[vc]split[bg][fg];"
            f"[bg]scale={bg_sw}:{bg_sh},gblur=sigma={bg_sigma},"
            f"scale={W}:{H},"
            f"colorchannelmixer=rr={bg_dark}:gg={bg_dark}:bb={bg_dark}[bgblur];"
            f"[fg]scale={W}:{lay['window_h']}[fg2];"
            f"[bgblur][fg2]overlay=0:{(H - lay['window_h']) // 2}[vlay]")
        v_out = "vlay"

    # text via textfile; lines with emoji go through a Pillow PNG instead
    # (drawtext cannot render Noto Color Emoji — bitmap-only font).
    # An emoji line that cannot be rendered FAILS here (RenderError with
    # the exact fix) instead of silently falling back to drawtext tofu.
    temp_files: list[str] = []
    emoji_overlays: list[tuple[int, int]] = []  # (input index, y)
    chain = f"[{v_out}]"
    # The plan carries the fitted title fontsize (auto-wrap/shrink in
    # plan._fit_title); fall back to the configured size for old plans.
    title_size = int(plan.get("title_fontsize") or txt["title_fontsize"])
    if plan.get("title_lines"):
        for li, line in enumerate(plan["title_lines"]):
            color = "white" if li == 0 else txt["title_line2_color"]
            y = txt["title_y1"] if li == 0 else txt["title_y2"]
            if _has_emoji(line):
                png = _emoji_png_or_raise(
                    line, title_size, color, font_path,
                    int(txt["title_border_w"]),
                    os.path.join(tmpdir, f"title{li + 1}.png"))
                temp_files.append(png)
                inputs += ["-i", png]
                emoji_overlays.append((n_inputs, y))
                n_inputs += 1
                continue
            tf = os.path.join(tmpdir, f"title{li + 1}.txt")
            with open(tf, "w", encoding="utf-8") as f:
                f.write(line)
            temp_files.append(tf)
            chain += (f"drawtext=fontfile={_filter_path(font_path)}:"
                      f"textfile={_filter_path(tf)}:"
                      f"fontsize={title_size}:fontcolor={color}:"
                      f"borderw={txt['title_border_w']}:bordercolor=black:"
                      f"x=(w-text_w)/2:y={y},")
        chain = chain.rstrip(",")
    if plan.get("credit"):
        if _has_emoji(plan["credit"]):
            png = _emoji_png_or_raise(
                plan["credit"], int(txt["credit_fontsize"]), "white",
                font_path, int(txt["credit_border_w"]),
                os.path.join(tmpdir, "credit.png"))
            temp_files.append(png)
            inputs += ["-i", png]
            emoji_overlays.append((n_inputs, int(txt["credit_y"])))
            n_inputs += 1
        else:
            tf = os.path.join(tmpdir, "credit.txt")
            with open(tf, "w", encoding="utf-8") as f:
                f.write(plan["credit"])
            temp_files.append(tf)
            if chain.endswith("]"):
                chain += (f"drawtext=fontfile={_filter_path(font_path)}:"
                          f"textfile={_filter_path(tf)}:"
                          f"fontsize={txt['credit_fontsize']}:fontcolor=white:"
                          f"borderw={txt['credit_border_w']}:bordercolor=black:"
                          f"x=(w-text_w)/2:y={txt['credit_y']}")
            else:
                chain += (f",drawtext=fontfile={_filter_path(font_path)}:"
                          f"textfile={_filter_path(tf)}:"
                          f"fontsize={txt['credit_fontsize']}:fontcolor=white:"
                          f"borderw={txt['credit_border_w']}:bordercolor=black:"
                          f"x=(w-text_w)/2:y={txt['credit_y']}")
    if chain.endswith("]"):
        chain += "null[v]"
    else:
        chain += "[v]"
    filters.append(chain)
    # emoji title/credit PNGs overlay on top of the finished video chain
    v_final = "v"
    for k, (pidx, py) in enumerate(emoji_overlays):
        filters.append(f"[{v_final}][{pidx}:v]overlay=(W-w)/2:{py}[vemoji{k}]")
        v_final = f"vemoji{k}"

    # --- audio ---
    a_out = None
    if info["has_audio"] and loud is not None:
        hook = plan.get("hook")
        if hook is not None:
            # voice pauses during the freeze: pre-freeze speech, hold of
            # silence, then the rest. After asetpts the post-freeze clip
            # starts at 0, so it must be delayed to freeze_at + hold.
            f = hook["freeze_at"]
            ms = int(round((hook["freeze_at"] + hook["hold_s"]) * 1000))
            filters.append(f"[0:a]atrim=0:{f:.3f},asetpts=PTS-STARTPTS[apre]")
            filters.append(
                f"[0:a]atrim={f:.3f},asetpts=PTS-STARTPTS,"
                f"adelay={ms}|{ms}[apost]")
            filters.append("[apre][apost]amix=inputs=2:normalize=0:"
                           "duration=longest[av]")
            vsrc = "av"
        else:
            vsrc = "0:a"
        ln = (f"[{vsrc}]loudnorm=I={loud_cfg['target_lufs']}:TP={loud_cfg['true_peak_db']}:"
              f"LRA={loud_cfg['lra']}:measured_I={loud['input_i']:.2f}:"
              f"measured_TP={loud['input_tp']:.2f}:measured_LRA={loud['input_lra']:.2f}:"
              f"measured_thresh={loud['input_thresh']:.2f}:"
              f"offset={loud['target_offset']:.2f}:linear=true,aresample=48000[a0]")
        filters.append(ln)
        mix_inputs = ["[a0]"]
        # sfx: one input per sound type, asplit per use
        uses_by_sound: dict[str, list[dict]] = {}
        for e in sfx_uses:
            uses_by_sound.setdefault(e["sound"], []).append(e)
        dlabels = []
        for sound, uses in uses_by_sound.items():
            si = sfx_inputs[sound]
            dur = float(uses[0]["dur"]) if uses[0].get("dur") else None
            _a, filt, _l = _sfx_input_args(
                sound, plan.get("sfx_dir", ""), tmpdir, dur=dur)
            k = len(uses)
            split_labels = "".join(f"[x{sound}{j}]" for j in range(k))
            filters.append(f"[{si}:a]{filt},asplit={k}{split_labels}")
            for j, u in enumerate(uses):
                ms = int(round(u["at"] * 1000))
                filters.append(
                    f"[x{sound}{j}]adelay={ms}|{ms},volume={u['db']}dB[d{sound}{j}]")
                dlabels.append(f"[d{sound}{j}]")
        # persistent music bed: shimmer pad, ~-27 dBFS under the voice
        if bed_on and music.get("path"):
            # library track: trim to the clip, level it, no tremolo
            # (tremolo would wobble a real song)
            gain = float(music.get("gain_db", 0.0))
            filters.append(
                f"[{bed_idx[0]}:a]atrim=0:{plan['duration_s']:.3f},"
                f"asetpts=PTS-STARTPTS,volume={gain:.1f}dB,"
                f"aresample=48000[bed]")
            mix_inputs.append("[bed]")
        elif bed_on:
            amp = float(styles.get("features", {}).get("bed_amp", 0.35))
            bed_labels = "".join(f"[b{j}]" for j in range(len(bed_idx)))
            for j, bi in enumerate(bed_idx):
                filters.append(f"[{bi}:a]volume={amp:.4f}[b{j}]")
            filters.append(f"{bed_labels}amix=inputs={len(bed_idx)}:"
                           f"normalize=0,tremolo=f=0.15:d=0.5[bed]")
            mix_inputs.append("[bed]")
        if dlabels or bed_on:
            all_in = "".join(mix_inputs + dlabels)
            filters.append(
                f"{all_in}amix=inputs={len(mix_inputs) + len(dlabels)}:normalize=0:"
                f"duration=first,alimiter=limit={loud_cfg["limiter"]}:level=false[a]")
        else:
            filters.append(f"[a0]alimiter=limit={loud_cfg["limiter"]}:level=false[a]")
        a_out = "a"
    filters.append(f"[{v_final}]tpad=stop_mode=clone:stop_duration=5[vend]")
    if a_out:
        filters.append(f"[a]apad=whole_dur={plan['duration_s']:.3f}[aend]")

    argv = ["ffmpeg", "-v", "error", "-y"] + inputs + [
        "-filter_complex", ";".join(filters),
        "-map", "[vend]",
    ]
    if a_out:
        argv += ["-map", "[aend]", "-c:a", "aac", "-b:a", rnd["audio_bitrate"],
                 "-ar", str(rnd["audio_rate"])]
    argv += ["-c:v", "libx264", "-preset", rnd["preset"], "-crf", str(rnd["crf"]),
             "-pix_fmt", "yuv420p", "-r", str(lay["out_fps"]),
             "-movflags", "+faststart",
             # -shortest: the loudnorm filter delays the audio ~0.1 s; the
             # video is built to exactly plan["duration_s"], so without it
             # the audio tail stretches the file past the plan length and
             # the duration check fails (Osman, 2026-11-25, ffmpeg 9.0:
             # 34.23 s vs input 34.13 s). Same fix trim_audio_loudness
             # already uses. Harmless with no audio (single stream).
             "-shortest", "-t", f"{plan['duration_s']:.3f}",
             "-progress", "pipe:1", "-nostats", "-f", "mp4", out_part]
    return argv, temp_files


def _framemd5(path: str, stream: str = "v") -> str:
    cmd = ["ffmpeg", "-v", "error", "-i", path, "-map", f"0:{stream}",
           "-f", "framemd5", "-"]
    r = _run(cmd)
    if r.returncode != 0:
        raise RenderError(f"framemd5 failed for {path}")
    return r.stdout


def verify_output(out_path: str, inp_info: dict, styles: dict,
                  expect_size: tuple[int, int], bus=None) -> tuple[list[str], dict]:
    """Returns (failed checks, measurements). Empty fails = pass."""
    fails = []
    meas: dict = {}
    try:
        info = ffprobe(out_path)
    except Exception as e:
        return [f"ffprobe on output failed: {e}"], meas
    # Duration tolerance is 0.5 s, not 0.1 s: the render uses -shortest
    # (so the loudnorm audio delay cannot stretch the file past the plan
    # length), and -shortest truncates the output to the shortest stream,
    # which can end a fraction of a second before the plan duration.
    # Nate e2e 2026-12-04: two clips came out 0.30 s and ~0.10 s short
    # and were deleted as failures, though the renders were fine.
    # 0.5 s still catches a real truncation; it only absorbs ffmpeg
    # stream-length rounding.
    if abs(info["duration_s"] - inp_info["duration_s"]) > 0.5:
        fails.append(f"duration {info['duration_s']:.2f}s vs input "
                     f"{inp_info['duration_s']:.2f}s")
    if (info["width"], info["height"]) != expect_size:
        fails.append(f"size {info['width']}x{info['height']} != "
                     f"{expect_size[0]}x{expect_size[1]}")
    if inp_info["has_audio"] and not info["has_audio"]:
        fails.append("audio stream missing")
    if info["has_audio"]:
        try:
            loud = (_measure_with_heartbeat(out_path, bus) if bus is not None
                    else measure_loudnorm(out_path))
            meas = {"lufs": loud["input_i"], "true_peak_db": loud["input_tp"]}
            if abs(loud["input_i"] - styles["loudness"]["target_lufs"]) > \
                    styles["loudness"]["verify_tolerance_lu"]:
                fails.append(f"loudness {loud['input_i']:.1f} LUFS off target")
            if loud["input_tp"] > styles["loudness"]["verify_true_peak_max_db"]:
                fails.append(f"true peak {loud['input_tp']:.1f} dB too high")
        except RenderError as e:
            fails.append(f"loudness check failed: {e}")
    return fails, meas


def trim_audio_loudness(out_path: str, styles: dict) -> None:
    """One audio-only trim: copy the video stream, re-normalize the
    audio with a DYNAMIC loudnorm pass (I=target, TP=-1.5) using the
    output's own measured values. Dynamic, not linear: the peaks get
    compressed to the TP cap while the level is re-normalized to the
    target, so it fixes a loudness failure, a true-peak failure, or
    both. Writes to a temp file and replaces the original."""
    loud_cfg = styles["loudness"]
    m = measure_loudnorm(out_path)
    ln = (f"loudnorm=I={loud_cfg['target_lufs']}:TP={loud_cfg['true_peak_db']}:"
          f"LRA={loud_cfg['lra']}:measured_I={m['input_i']:.2f}:"
          f"measured_TP={m['input_tp']:.2f}:measured_LRA={m['input_lra']:.2f}:"
          f"measured_thresh={m['input_thresh']:.2f}:"
          f"offset={m['target_offset']:.2f}")
    tmp = out_path + ".trim"
    # The loudnorm filter delays the audio ~0.1 s and the tail is
    # lost at EOF, so the re-encoded audio comes out ~0.1 s short;
    # with -shortest that cut the whole file (video included) to
    # 24.30 s on a 24.41 s clip (Osman, 2026-11-27, hook-off render
    # with a music bed: first verify failed on true peak -0.94 dB,
    # the trim fixed loudness/TP but broke the duration check).
    # Force the audio back to exactly the file's length so the trim
    # can never change the duration: pad with silence if short,
    # then trim to the target.
    target_dur = ffprobe(out_path)["duration_s"]
    af = f"{ln},apad,atrim=0:{target_dur:.3f},asetpts=PTS-STARTPTS"
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", out_path,
           "-map", "0:v", "-map", "0:a", "-c:v", "copy",
           "-af", af, "-c:a", "aac",
           "-b:a", styles["render"]["audio_bitrate"],
           "-ar", str(styles["render"]["audio_rate"]),
           "-movflags", "+faststart", "-shortest", "-f", "mp4", tmp]
    r = _run(cmd)
    if r.returncode != 0:
        raise RenderError("loudness trim failed: " +
                          "\n".join((r.stderr or "").splitlines()[-10:]))
    os.replace(tmp, out_path)


def verify_and_fix(out_path: str, inp_info: dict, styles: dict,
                   expect_size: tuple[int, int], bus=None) -> list[str]:
    """Verify; if the only failures are loudness and/or true peak, try
    one audio-only loudnorm trim and re-verify. Returns the final list
    of failures (empty = pass).

    The trim is a DYNAMIC loudnorm pass, not a plain volume gain. The
    old volume gain was wrong when the failure was true-peak only: the
    loudness gain (+0.9 dB) got capped by the TP constraint, which was
    NEGATIVE (-3.5 dB, the peak already 2.7 dB over the cap), so
    min(+0.9, -3.5) turned the whole mix DOWN 3.5 dB — "fixing" the
    peak by breaking the loudness (-14.87 became -18.4, Mansplain
    clip, 2026-11-24). A plain gain cannot fix a true-peak failure
    without breaking loudness when the crest factor is high; dynamic
    loudnorm compresses the peaks and re-normalizes to the target in
    one pass, so it handles loudness-only, peak-only, and both."""
    if bus:
        bus.emit("render", "running", "verifying output")
    fails, meas = verify_output(out_path, inp_info, styles, expect_size, bus)
    if not fails:
        return []
    if not meas or not all(("loudness" in f or "true peak" in f) for f in fails):
        return fails
    trim_audio_loudness(out_path, styles)
    fails2, _meas2 = verify_output(out_path, inp_info, styles, expect_size, bus)
    return fails2


def _measure_with_heartbeat(path: str, bus) -> dict:
    """loudnorm measure pass with a 1 s heartbeat event (T12: no render
    gap over 1.5 s even while the measure pass runs)."""
    import threading
    stop = threading.Event()

    def beat():
        while not stop.wait(1.0):
            if bus:
                bus.emit("render", "running", "measuring loudness")
    t = threading.Thread(target=beat, daemon=True)
    t.start()
    try:
        return measure_loudnorm(path)
    finally:
        stop.set()
        t.join(timeout=2.0)


def render_podcast(inp: str, plan: dict, out_part: str, styles: dict,
                   loud: dict | None, bus=None) -> list[str]:
    """Picture copied; audio loudnorm'd only if needed, else copied too."""
    loud_cfg = styles["loudness"]
    ops = [o["op"] for o in plan["ops"]]
    if "no_change_needed" in ops:
        cmd = ["ffmpeg", "-v", "error", "-y", "-i", inp,
               "-map", "0:v", "-map", "0:a?", "-c", "copy",
               "-movflags", "+faststart", "-progress", "pipe:1", "-nostats",
               "-f", "mp4", out_part]
    elif loud is not None:
        ln = (f"loudnorm=I={loud_cfg['target_lufs']}:TP={loud_cfg['true_peak_db']}:"
              f"LRA={loud_cfg['lra']}:measured_I={loud['input_i']:.2f}:"
              f"measured_TP={loud['input_tp']:.2f}:measured_LRA={loud['input_lra']:.2f}:"
              f"measured_thresh={loud['input_thresh']:.2f}:"
              f"offset={loud['target_offset']:.2f}:linear=true,"
              f"alimiter=limit={loud_cfg["limiter"]}:level=false,apad")
        cmd = ["ffmpeg", "-v", "error", "-y", "-i", inp,
               "-map", "0:v", "-map", "0:a", "-c:v", "copy",
               "-af", ln, "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
               # -shortest: loudnorm delays the audio ~0.1 s; without it
               # the audio tail stretches the file past the video and the
               # duration check fails (Osman, 2026-11-25, ffmpeg 9.0:
               # 34.23 s vs input 34.13 s). The video is copied, so
               # -shortest cuts at the video length.
               "-movflags", "+faststart", "-shortest",
               "-progress", "pipe:1", "-nostats",
               "-f", "mp4", out_part]
    else:
        cmd = ["ffmpeg", "-v", "error", "-y", "-i", inp,
               "-map", "0:v", "-c", "copy", "-movflags", "+faststart",
               "-progress", "pipe:1", "-nostats", "-f", "mp4", out_part]
    info = ffprobe(inp)
    if bus:
        bus.emit("render", "running", "encoding", progress=0.0)
    rc, lines = _run_ffmpeg_progress(cmd, bus, info["duration_s"])
    if rc != 0:
        raise RenderError("ffmpeg podcast pass failed: " +
                          "\n".join(lines[-FFMPEG_ERR_LINES:]))
    return cmd


def _run_ffmpeg_progress(argv: list[str], bus, duration_s: float,
                         progress_cb=None) -> tuple[int, list[str]]:
    """Run ffmpeg with -progress pipe:1, emitting a render event at most
    once per second (T12: gaps during render <= 1.5 s). A watchdog thread
    keeps emitting while ffmpeg is starting up or between progress lines.
    Returns (rc, tail)."""
    import threading
    import time as _time
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, errors="replace",
                            stdin=subprocess.DEVNULL)
    CURRENT_PROC["proc"] = proc
    dur_us = max(1, int(duration_s * 1_000_000))
    state = {"last_emit": _time.time(), "prog": 0.0, "done": False}

    def watchdog():
        while not state["done"]:
            if _time.time() - state["last_emit"] >= 1.0:
                if bus:
                    bus.emit("render", "running",
                             f"encoding {state['prog'] * 100:.0f}%",
                             progress=state["prog"])
                state["last_emit"] = _time.time()
            _time.sleep(0.2)

    wd = threading.Thread(target=watchdog, daemon=True)
    wd.start()
    last_emit = state["last_emit"]
    lines: list[str] = []
    try:
        while True:
            line = proc.stdout.readline() if proc.stdout else ""
            if not line:
                if proc.poll() is not None:
                    break
                # stdout at EOF but ffmpeg still alive: do not busy-spin
                _time.sleep(0.05)
                continue
            lines.append(line)
            if line.startswith("out_time_us="):
                try:
                    us = int(line.split("=", 1)[1])
                except ValueError:
                    us = 0
                prog = min(1.0, us / dur_us)
                state["prog"] = prog
                now = _time.time()
                if now - last_emit >= 1.0 or prog >= 1.0:
                    last_emit = now
                    state["last_emit"] = now
                    if progress_cb:
                        progress_cb(prog)
                    if bus:
                        bus.emit("render", "running",
                                 f"encoding {prog * 100:.0f}%", progress=prog)
            if len(lines) > 200:
                lines = lines[-200:]
        rc = proc.wait()
    finally:
        state["done"] = True
        CURRENT_PROC["proc"] = None
        wd.join(timeout=2.0)
    return rc, lines


def _extract_freeze_frame(inp: str, t: float, out_png: str) -> None:
    cmd = ["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.3f}", "-i", inp,
           "-frames:v", "1", out_png]
    r = _run(cmd)
    if r.returncode != 0 or not os.path.isfile(out_png):
        raise RenderError("freeze frame extract failed: " +
                          "\n".join((r.stderr or "").splitlines()[-5:]))


def _freeze_face_circle(freeze_png: str) -> dict | None:
    """Circle from the face IN THE FREEZE FRAME itself — not the clip-wide
    face mean, which points at the wrong person/place on multi-speaker
    clips (Osman's clip: mean was (558, 839), the freeze-frame face is
    (590, 580)). Haar at full res, largest face; ellipse sized to it.
    Returns {x, y, rx, ry} in 1080x1920 px, or None if no face found."""
    import cv2
    import os
    cascade = cv2.CascadeClassifier(
        os.path.join(cv2.data.haarcascades,
                     "haarcascade_frontalface_default.xml"))
    gray = cv2.imread(freeze_png, cv2.IMREAD_GRAYSCALE)
    if gray is None:
        return None
    found = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5,
                                     minSize=(60, 60))
    if len(found) == 0:
        return None
    x, y, w, h = max(found, key=lambda b: b[2] * b[3])
    return {"x": int(x + w / 2), "y": int(y + h / 2),
            "rx": int(w * 0.55), "ry": int(h * 0.60)}


def _circle_png(path: str, circle: dict) -> None:
    """Transparent 1080x1920 PNG with a thick red ellipse around the face."""
    import cv2
    import numpy as np
    img = np.zeros((1920, 1080, 4), dtype=np.uint8)
    cv2.ellipse(img, (int(circle["x"]), int(circle["y"])),
                (int(circle["rx"]), int(circle["ry"])),
                0, 0, 360, (0, 0, 255, 255), 20)
    cv2.imwrite(path, img)


def _ass_time(t: float) -> str:
    cs = int(round(t * 100))
    return f"{cs // 360000}:{(cs // 6000) % 60:02d}:{(cs // 100) % 60:02d}.{cs % 100:02d}"


def _hook_ass(path: str, lines: list[str], hold_s: float,
              typing_ms: float, font_path: str | None) -> None:
    """Typewriter ASS for the freeze: each line types char by char
    (~typing_ms/char), a '_' cursor rides the end for 0.3 s after typing,
    then the full line stays until the hold ends.

    Both lines type IN PARALLEL (same start time). They used to type
    sequentially, which meant the second line's typing ran past the end
    of a 1.5 s hold and never completed on screen (browser test,
    2026-11-25: line 2 stuck at "Wait... she h…" when the freeze ended).
    The speed is fitted to the LONGEST line so both finish together with
    the full text readable before the hold ends.
    The karaoke \\K reveal only works if SecondaryColour is
    TRANSPARENT: each char starts invisible and flips to Primary at
    its \\K time. With Secondary == Primary (the old styles) the
    colour never changes, so the whole line pops in at once instead
    of typing (browser test, 2026-11-25). Secondary is &HFF000000
    (fully transparent) in both Hook styles above.
    Timing uses the ROUNDED centisecond value (cs*10 ms), not the raw
    ms: the old code timed events with ms but rendered \\K in whole
    centiseconds, so the karaoke ran slower than the events assumed
    and the last chars were cut off."""
    fname = "Poppins" if font_path and "Poppins" in font_path else "DejaVu Sans"
    # typing speed: fit the LONGEST line + 0.3 s cursor + 0.3 s of
    # full-text visibility inside the hold. Both lines start together.
    lines = lines[:2]
    longest = max((len(ln) for ln in lines), default=0)
    budget_ms = max(300.0, (hold_s - 0.13 - 0.3 - 0.3) * 1000)
    ms = min(float(typing_ms), budget_ms / max(1, longest))
    # cs is what \\K actually renders (whole centiseconds); derive the
    # real per-char time from it and shrink it until the timeline fits.
    cs = max(1, int(ms / 10))
    while cs > 1:
        total_s = 0.13 + (longest * cs * 10) / 1000.0 + 0.3 + 0.3
        if total_s <= hold_s:
            break
        cs -= 1
    ms_eff = cs * 10.0
    header = (
        "[Script Info]\nTitle: hook\nScriptType: v4.00+\n"
        "PlayResX: 1080\nPlayResY: 1920\nWrapStyle: 0\n"
        "ScaledBorderAndShadow: yes\n\n[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
        "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Hook1,{fname},56,&H00FFFFFF,&HFF000000,&H00000000,"
        f"&H80000000,-1,0,0,0,100,100,0,0,3,8,0,8,20,20,0,1\n"
        f"Style: Hook2,{fname},56,&H0000FFFF,&HFF000000,&H00000000,"
        f"&H80000000,-1,0,0,0,100,100,0,0,3,8,0,8,20,20,0,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, "
        "MarginR, MarginV, Effect, Text\n")
    events = []
    # Both lines start at the same time and type in parallel; each
    # line's durations use ms_eff (the real cs-rounded per-char time).
    ys = [1150, 1250]
    for li, line in enumerate(lines):
        style = f"Hook{li + 1}"
        y = ys[li] if li < len(ys) else 1250
        n = len(line)
        type_dur = n * ms_eff / 1000.0
        t0 = 0.13
        # karaoke chain: one \K per char, cursor '_' as the last element
        chain = "".join(f"{{\\K{cs}}}{ch}" for ch in line)
        chain += f"{{\\K30}}_"
        events.append(
            f"Dialogue: 0,{_ass_time(t0)},{_ass_time(t0 + type_dur + 0.3)},"
            f"{style},,0,0,0,,{{\\pos(540,{y})}}{chain}")
        # static full line from cursor-off until the hold ends
        events.append(
            f"Dialogue: 0,{_ass_time(t0 + type_dur + 0.3)},{_ass_time(hold_s)},"
            f"{style},,0,0,0,,{{\\pos(540,{y})}}{line}")
    with open(path, "w", encoding="utf-8") as f:
        f.write(header + "\n".join(events) + "\n")


def render(inp: str, plan: dict, out_part: str, styles: dict,
           font_path: str | None, bus=None,
           progress_cb=None) -> dict:
    """Render per plan. Returns {"ffmpeg_args": [...], "cmdline": str}.
    Raises RenderError; caller deletes .part on failure."""
    info = ffprobe(inp)
    profile = plan["profile"]
    with tempfile.TemporaryDirectory(prefix="clipfinish-") as tmpdir:
        pure = (profile == "podcast" and not plan.get("title_lines")
                and not plan.get("credit") and plan.get("hook") is None
                and not plan.get("bed")
                and not [e for e in plan["edits"] if e["op"] == "sfx"])
        if pure:
            loud = None
            if "loudnorm" in [o["op"] for o in plan["ops"]] and info["has_audio"]:
                if bus:
                    bus.emit("render", "running", "measuring loudness")
                loud = _measure_with_heartbeat(inp, bus)
            cmd = render_podcast(inp, plan, out_part, styles, loud, bus)
            return {"ffmpeg_args": cmd,
                    "cmdline": " ".join(cmd)}
        # hook assets (freeze frame, red circle, typewriter captions)
        hook = plan.get("hook")
        if hook is not None:
            freeze_png = os.path.join(tmpdir, "freeze.png")
            _extract_freeze_frame(inp, hook["freeze_at"], freeze_png)
            # circle from the face in THIS frame (plan's circle is only
            # a fallback from the clip-wide face mean)
            fc = _freeze_face_circle(freeze_png)
            if fc is not None:
                plan["hook"]["circle"] = fc
            circle_png = os.path.join(tmpdir, "circle.png")
            _circle_png(circle_png, plan["hook"]["circle"])
            ass_path = os.path.join(tmpdir, "hook.ass")
            _hook_ass(ass_path, hook["lines"], hook["hold_s"],
                      float(styles.get("features", {}).get(
                          "typing_ms_per_char", 27)),
                      font_path)
            plan["hook_assets"] = {"freeze_png": freeze_png,
                                   "circle_png": circle_png,
                                   "hook_ass": ass_path}
        if bus:
            bus.emit("render", "running", "measuring loudness")
        loud = _measure_with_heartbeat(inp, bus) if info["has_audio"] else None
        argv, _temps = build_ffmpeg_args(inp, plan, out_part, styles,
                                         font_path, tmpdir, loud)
        if bus:
            bus.emit("render", "running", "encoding", progress=0.0)
        rc, lines = _run_ffmpeg_progress(argv, bus, plan["duration_s"],
                                         progress_cb)
        if rc != 0:
            tail = "".join(lines[-FFMPEG_ERR_LINES:])
            raise RenderError(f"ffmpeg failed (exit {rc}):\n{tail}", exit_code=3)
        return {"ffmpeg_args": argv, "cmdline": " ".join(argv)}
