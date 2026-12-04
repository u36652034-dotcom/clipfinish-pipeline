"""test_render.py — render a synthetic clip end to end (M3 gate, T5/T6/T7/T8).

Builds a tiny 9:16 test clip with ffmpeg (no fixtures checked in), renders
it under each profile, and checks format, duration, loudness and repeatability.
Slow (renders real video); run with: .venv/bin/python tests/test_render.py
"""
import json
import os
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from clipfinish.analyze import analyze
from clipfinish.classify import decide
from clipfinish.cli import load_styles
from clipfinish.plan import build_plan
from clipfinish.probe import ffprobe
from clipfinish.render import (find_font, render, verify_and_fix,
                               measure_loudnorm, _framemd5)

STYLES = load_styles()
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def make_clip(path: str, duration: float = 12.0):
    """9:16 test clip: animated gradient + 440 Hz tone, 30 fps."""
    cmd = ["ffmpeg", "-v", "error", "-y",
           "-f", "lavfi", "-i",
           f"testsrc2=size=540x960:rate=30:duration={duration}",
           "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
           "-map", "0:v", "-map", "1:a",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
           "-c:a", "aac", "-b:a", "128k", "-ar", "48000",
           "-shortest", path]
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_reaction_render(tmp: str):
    src = os.path.join(tmp, "synth.mp4")
    make_clip(src)
    analysis = analyze(src, STYLES)
    decision = decide(analysis, STYLES)
    plan, _ = build_plan(analysis, "reaction", STYLES,
                         title="Test Title|Second Line", credit="@testhandle")
    font = find_font()
    assert font, "no font found"
    out_part = os.path.join(tmp, "synth.finished.mp4.part")
    rendered = render(src, plan, out_part, STYLES, font)
    assert rendered["ffmpeg_args"]
    info = ffprobe(src)
    fails = verify_and_fix(out_part, info, STYLES, (1080, 1920))
    assert not fails, fails
    out = os.path.join(tmp, "synth.finished.mp4")
    os.replace(out_part, out)
    probe = ffprobe(out)
    assert (probe["width"], probe["height"]) == (1080, 1920)
    assert abs(probe["fps"] - 30) < 0.1
    assert abs(probe["duration_s"] - info["duration_s"]) <= 0.1
    loud = measure_loudnorm(out)
    assert abs(loud["input_i"] - (-14.0)) <= 1.0, loud
    assert loud["input_tp"] <= -1.0, loud
    # repeatability: render the same plan again, framemd5 must match
    plan["ffmpeg_args"] = None
    out2 = os.path.join(tmp, "synth2.finished.mp4.part")
    render(src, plan, out2, STYLES, font)
    assert _framemd5(out) == _framemd5(out2), "repeat render differs"
    print("PASS reaction render (T5/T6/T7/T8), decision was", decision["type"])
    return out


def test_podcast_passthrough(tmp: str):
    src = os.path.join(tmp, "pod.mp4")
    make_clip(src)
    analysis = analyze(src, STYLES)
    # pure passthrough = reference features off (with them on, the bed /
    # clicks route the clip through the filtergraph by design)
    import copy
    nofeat = copy.deepcopy(STYLES)
    nofeat["features"]["enabled"] = False
    plan, _ = build_plan(analysis, "podcast", nofeat)
    font = find_font()
    out_part = os.path.join(tmp, "pod.finished.mp4.part")
    render(src, plan, out_part, STYLES, font)
    assert _framemd5(src) == _framemd5(out_part), \
        "podcast video stream changed (T2)"
    print("PASS podcast passthrough framemd5 (T2)")


def test_push_in_off_grid_end(tmp: str):
    """Regression: payoff push-in whose end is off the 30 fps grid
    (e.g. 29.967 -> _round_frame 29.9667 < t1 - 1e-6) hung the chunking
    loop forever (2026-11-24, Osman's clip). build_ffmpeg_args must
    return promptly; the alarm turns a future hang into a fast failure."""
    import signal
    from clipfinish.render import build_ffmpeg_args
    src = os.path.join(tmp, "pushin.mp4")
    make_clip(src)
    analysis = analyze(src, STYLES)
    plan, _ = build_plan(analysis, "reaction", STYLES)
    plan["segments"] = [{"start": 2.0, "end": 4.967, "zoom": 1.0,
                         "push_in": True}]
    plan["hook"] = None
    plan["bed"] = None
    plan["edits"] = []
    plan["duration_s"] = 4.967
    font = find_font()
    out_part = os.path.join(tmp, "pushin.finished.mp4.part")

    def _timeout(_sig, _frm):
        raise AssertionError("build_ffmpeg_args hung on off-grid push-in end")
    old = signal.signal(signal.SIGALRM, _timeout)
    signal.alarm(15)
    try:
        with tempfile.TemporaryDirectory(prefix="clipfinish-pushin-") as td:
            argv, _temps = build_ffmpeg_args(src, plan, out_part, STYLES,
                                             font, td, None)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)
    assert argv, "no ffmpeg args built"
    assert any("crop=" in a for a in argv), "no push-in crop in filtergraph"
    print("PASS push-in off-grid end returns (no hang)")


def test_windows_filter_paths(tmp: str):
    """Regression: Windows paths in ffmpeg filters (Osman, 2026-11-24).
    First fix (`C\\:` escaping, unquoted) still failed on his PC:
    `fontfile=C\\:/Users/Paradise Computers/...` -> "No option name
    near '/Poppins-Bold.ttf'". The form that parses is a single-quoted
    value. This test puts the bundled font + a title textfile at
    Windows-like paths (space in the folder, `C:` drive dir) and runs
    the exact drawtext chain the tool builds — ffmpeg must render a
    frame instead of failing to parse the filtergraph."""
    import shutil
    from clipfinish.render import _filter_path
    win_dir = os.path.join(tmp, "Paradise Computers", "C:")
    os.makedirs(win_dir, exist_ok=True)
    font_src = os.path.join(REPO, "clipfinish", "assets", "fonts",
                            "Poppins-Bold.ttf")
    font_win = os.path.join(win_dir, "Poppins-Bold.ttf")
    shutil.copy(font_src, font_win)
    assert _filter_path(font_win) == \
        "'" + font_win.replace("\\", "/").replace(":", "\\:") + "'", \
        _filter_path(font_win)
    tf = os.path.join(win_dir, "title1.txt")
    with open(tf, "w", encoding="utf-8") as f:
        f.write("Data Breaching")
    src = os.path.join(tmp, "winpath.mp4")
    make_clip(src, duration=2.0)
    vf = (f"drawtext=fontfile={_filter_path(font_win)}:"
          f"textfile={_filter_path(tf)}:fontsize=64:fontcolor=white:"
          f"borderw=6:bordercolor=black:x=(w-text_w)/2:y=90")
    out = os.path.join(tmp, "winpath-frame.jpg")
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", src,
                        "-vf", vf, "-frames:v", "1", out],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert os.path.isfile(out) and os.path.getsize(out) > 1000, \
        "no frame rendered with Windows-style filter paths"
    print("PASS Windows filter paths (quoted fontfile/textfile)")


def test_emoji_title_renders(tmp: str):
    """Regression: emoji in the title (Osman, 2026-11-24). He typed
    "Data Breach 💀" and the video showed "Data Breach ☒" — Poppins has
    no emoji glyphs, so drawtext renders a tofu box. drawtext cannot use
    Noto Color Emoji either: it is bitmap-only, so FreeType refuses
    every size inside ffmpeg ("Could not set font size ... invalid
    library handle", verified 2026-11-24). Emoji lines are therefore
    drawn to a transparent PNG (Pillow: Poppins for text, Noto Color
    Emoji for emoji) and overlaid. This test proves (a) a colour emoji
    really renders (orange pixels from 🔥 — tofu would be white/black
    only), (b) the tool's own filtergraph takes the overlay path for an
    emoji title, and (c) a plain title still uses drawtext (no overlay).
    """
    import numpy as np
    from PIL import Image
    from clipfinish.render import (_emoji_font_path, _render_text_png,
                                   build_ffmpeg_args)
    font = find_font()
    assert font, "no font found"
    efont = _emoji_font_path(font)
    assert efont, "Noto Color Emoji not bundled next to the font"
    png = _render_text_png("Test \U0001f525", 64, "white", font, efont, 6,
                           os.path.join(tmp, "fire.png"))
    assert png, "emoji title PNG did not render"
    im = np.array(Image.open(png))
    orange = (im[:, :, 0] > 150) & (im[:, :, 1] > 50) & \
             (im[:, :, 1] < 180) & (im[:, :, 2] < 100) & (im[:, :, 3] > 0)
    assert int(orange.sum()) > 500, \
        "no colour emoji pixels in title PNG (tofu?)"
    # (d) the emoji glyph must not touch the PNG edges: the skull's
    # content spans y 3..108 of the 109 strike box, so resizing to
    # exactly fontsize put the bones' tips on the box edge and they
    # looked cut off in the video (Osman, 2026-11-24). Round 8 shrank
    # the glyph to 0.85x to fix the cut — but that made it visibly
    # smaller and thinner than the text, so it still looked
    # "unfinished". Round 9 renders it at FULL fontsize and gives it
    # a margin by making the slot bigger than the glyph. So it must
    # clear the top and bottom by a few pixels AND be (nearly) as
    # tall as the text.
    alpha = im[:, :, 3]
    cols = np.where(alpha[:, -70:].max(axis=0) > 0)[0]
    assert len(cols), "no emoji pixels in title PNG"
    emoji_alpha = alpha[:, -70:]
    ys = np.where(emoji_alpha.max(axis=1) > 0)[0]
    assert ys.min() >= 3 and ys.max() <= im.shape[0] - 4, \
        f"emoji glyph touches PNG edge (y {ys.min()}..{ys.max()} of {im.shape[0]})"
    glyph_h = ys.max() - ys.min() + 1
    assert glyph_h >= 0.9 * 64, \
        f"emoji glyph shrunk: height {glyph_h}px at 64pt (want >= 58)"
    # (e) the SKULL's crossed bones must be complete in all four
    # corners (Osman, 2026-11-24 — "this is still same"). The title
    # uses U+2620 + FE0F (☠️), whose ink OVERFLOWS the 109 strike box
    # (~8px past the right edge, ~15px past the bottom), so drawing
    # into a 109x109 image clipped the right-side bone ends. The fix
    # draws into a padded canvas and crops to the real ink bbox.
    # NOTE: U+2620 and U+1F480 are DIFFERENT glyphs in Noto Color
    # Emoji — test the one the title actually uses (U+2620).
    png2 = _render_text_png("Faminism \u2620\ufe0f", 64, "white", font,
                            efont, 6, os.path.join(tmp, "skull.png"))
    assert png2, "skull title PNG did not render"
    im2 = np.array(Image.open(png2))
    # The emoji is the last ~80px (the slot). Bones are light blue:
    # B clearly above R. Split that region into four quadrants; each
    # must contain bone pixels, or a bone end is cut off.
    region = im2[:, -80:, :]
    bone = (region[:, :, 2].astype(int) - region[:, :, 0].astype(int) > 15) \
        & (region[:, :, 3] > 50)
    h, w = bone.shape
    quads = {
        "top-left": bone[:h // 2, :w // 2],
        "top-right": bone[:h // 2, w // 2:],
        "bottom-left": bone[h // 2:, :w // 2],
        "bottom-right": bone[h // 2:, w // 2:],
    }
    for name, q in quads.items():
        assert int(q.sum()) > 20, \
            f"skull bone missing in {name} quadrant (cut off?)"
    src = os.path.join(tmp, "emoji.mp4")
    make_clip(src, duration=2.0)
    analysis = analyze(src, STYLES)
    plan, _ = build_plan(analysis, "reaction", STYLES,
                         title="Data Breach \U0001f480")
    out_part = os.path.join(tmp, "emoji.finished.mp4.part")
    with tempfile.TemporaryDirectory(prefix="clipfinish-emoji-") as td:
        argv, _temps = build_ffmpeg_args(src, plan, out_part, STYLES,
                                         font, td, None)
    fc = argv[argv.index("-filter_complex") + 1]
    assert "overlay=(W-w)/2:" in fc, "emoji title did not take the PNG overlay path"
    assert "title1.png" in " ".join(argv), "title PNG not an ffmpeg input"
    rendered = render(src, plan, out_part, STYLES, font)
    assert rendered["ffmpeg_args"]
    info = ffprobe(src)
    fails = verify_and_fix(out_part, info, STYLES, (1080, 1920))
    assert not fails, fails
    # plain title: unchanged drawtext path, no overlay
    plan2, _ = build_plan(analysis, "reaction", STYLES,
                          title="Data Breaching")
    out2 = os.path.join(tmp, "plain.finished.mp4.part")
    with tempfile.TemporaryDirectory(prefix="clipfinish-plain-") as td:
        argv2, _t = build_ffmpeg_args(src, plan2, out2, STYLES, font, td, None)
    fc2 = argv2[argv2.index("-filter_complex") + 1]
    assert "overlay=(W-w)/2:" not in fc2, "plain title wrongly took the overlay path"
    assert "drawtext=" in fc2, "plain title lost its drawtext"
    print("PASS emoji title renders (colour emoji, PNG overlay path)")


def test_emoji_title_missing_font_fails_loud(tmp: str):
    """Regression: the tofu box on Osman's PC (2026-11-24). He typed
    "Faminism ☠️" and the video showed "Faminism ☒" — his install was
    either the old zip or Pillow had not been installed, and the tool
    silently fell back to drawtext. An emoji title that cannot be
    rendered must now FAIL with the exact fix (RenderError), never
    silently ship a tofu box."""
    import shutil
    from clipfinish.render import RenderError, build_ffmpeg_args
    # a fonts dir with Poppins only — no NotoColorEmoji.ttf next to it
    fonts_dir = os.path.join(tmp, "fonts-noemoji")
    os.makedirs(fonts_dir, exist_ok=True)
    shutil.copy(os.path.join(REPO, "clipfinish", "assets", "fonts",
                             "Poppins-Bold.ttf"),
                os.path.join(fonts_dir, "Poppins-Bold.ttf"))
    font = os.path.join(fonts_dir, "Poppins-Bold.ttf")
    src = os.path.join(tmp, "noemoji.mp4")
    make_clip(src, duration=2.0)
    analysis = analyze(src, STYLES)
    plan, _ = build_plan(analysis, "reaction", STYLES,
                         title="Faminism \u2620\ufe0f")
    out_part = os.path.join(tmp, "noemoji.finished.mp4.part")
    with tempfile.TemporaryDirectory(prefix="clipfinish-noemoji-") as td:
        try:
            build_ffmpeg_args(src, plan, out_part, STYLES, font, td, None)
        except RenderError as e:
            assert "emoji in title" in str(e), e
            assert "NotoColorEmoji" in str(e) or "Pillow" in str(e), e
        else:
            raise AssertionError(
                "emoji title with no emoji font must raise, not render tofu")
    print("PASS emoji title fails loud when the emoji font is missing")


def test_hook_typing_reveals_char_by_char(tmp: str):
    """Regression: hook text must TYPE letter by letter (Osman,
    2026-11-24 — "it must apeared slowly like typing"). The ASS
    karaoke \K reveal only works if SecondaryColour is TRANSPARENT:
    each char starts invisible and flips to Primary at its \K time.
    With Secondary == Primary (the old styles) the colour never
    changes, so the whole line pops in at once — the browser test
    (2026-11-25) caught the sentence appearing whole between 2.89s
    and 2.98s. This test proves both Hook styles carry a transparent
    secondary colour.
    """
    from clipfinish.render import _hook_ass
    ass_path = os.path.join(tmp, "hook.ass")
    _hook_ass(ass_path, ["In Her Mind:", "Wait... did she really say that?"],
              1.5, 60.0, None)
    text = open(ass_path, encoding="utf-8").read()
    assert "&HFF000000" in text,         "Hook styles lack transparent SecondaryColour — typing will pop in whole"
    # Both lines must have karaoke chains (one \K per char)
    assert text.count("\\K") >= 12 + 32,         "hook ASS missing per-character karaoke chain"


def test_hook_both_lines_complete_within_hold(tmp: str):
    """Round 11: the hook's second line never completed on screen
    (browser test 2026-11-25: line 2 stuck at "Wait... she h…" when
    the 1.5 s freeze ended). The old code typed lines SEQUENTIALLY
    and timed events with raw ms while \\K renders whole
    centiseconds, so the typing overran the hold. Both lines now type
    in parallel and the timing uses the rounded cs value, so the full
    text must be on screen with time to read before the hold ends.
    """
    from clipfinish.render import _hook_ass, _ass_time
    ass_path = os.path.join(tmp, "hook2.ass")
    lines = ["In Her Mind:", "Wait... she has a point."]
    _hook_ass(ass_path, lines, 1.5, 60.0, None)
    text = open(ass_path, encoding="utf-8").read()
    # Parse the static full-line events: each must start (typing +
    # cursor done) at least 0.2 s before the hold ends, so the
    # completed line is actually readable.
    import re
    starts = []
    for m in re.finditer(r"Dialogue: 0,(\d+:\d\d:\d\d\.\d\d),"
                         r"(\d+:\d\d:\d\d\.\d\d),Hook\d,,0,0,0,,\{\\pos\(540,\d+\)\}([^{]+)$",
                         text, re.M):
        start, end, body = m.groups()
        # static events carry the plain line (no \K); typing events
        # carry the karaoke chain
        if "\\K" not in body and body.strip() in lines:
            starts.append(start)
    assert len(starts) == 2, f"expected 2 static full-line events, got {starts}"
    def to_s(t):
        h, m_, s = t.split(":")
        return int(h) * 3600 + int(m_) * 60 + float(s)
    for s in starts:
        assert to_s(s) <= 1.5 - 0.2, (
            f"full hook line only appears at {s} — less than 0.2 s "
            f"before the 1.5 s hold ends, so it is unreadable")


def test_blurred_background_replaces_black(tmp: str):
    """Round 9: the frame layout padded with black (Osman, 2026-11-24:
    the title sat on a black bar). The layout now fills the whole
    frame with the video itself, heavily blurred and darkened, and the
    main video sits on top of it. The top bar must be a blurred,
    non-black version of the video — never uniform black."""
    import numpy as np
    from PIL import Image
    from clipfinish.render import build_ffmpeg_args
    src = os.path.join(tmp, "bg.mp4")
    make_clip(src, duration=3.0)
    analysis = analyze(src, STYLES)
    plan, _ = build_plan(analysis, "reaction", STYLES,
                         title="Test Title", credit="@testhandle")
    font = find_font()
    assert font, "no font found"
    out_part = os.path.join(tmp, "bg.finished.mp4.part")
    with tempfile.TemporaryDirectory(prefix="clipfinish-bg-") as td:
        argv, _t = build_ffmpeg_args(src, plan, out_part, STYLES, font, td, None)
    fc = argv[argv.index("-filter_complex") + 1]
    assert "gblur=sigma=" in fc, "no blur in the background filtergraph"
    assert "split[bg][fg]" in fc, "background is not split from the video"
    assert "pad=" not in fc, "black pad still in the filtergraph"
    rendered = render(src, plan, out_part, STYLES, font)
    assert rendered["ffmpeg_args"]
    frame = os.path.join(tmp, "bg-frame.png")
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "1.0",
                        "-i", out_part, "-frames:v", "1", frame],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    im = np.asarray(Image.open(frame).convert("RGB"), dtype=float)
    # top bar, above the title (y 10-60): blurred video, not black
    top = im[10:60, :, :]
    assert top.mean() > 8, f"top bar is black (mean {top.mean():.1f})"
    assert top.std() > 1, "top bar is a flat colour, not a blurred video"
    # bottom bar, below the credit (y 1850-1910): also blurred, not black
    bot = im[1850:1910, :, :]
    assert bot.mean() > 8, f"bottom bar is black (mean {bot.mean():.1f})"
    print(f"PASS blurred background (top bar mean {top.mean():.1f}, "
          f"bottom bar mean {bot.mean():.1f})")


def test_verify_fix_peak_only(tmp: str):
    """Regression: verify_and_fix turned a good mix DOWN (Osman,
    2026-11-24). The Mansplain render measured -14.87 LUFS (loudness
    OK) but true peak -0.4 dB (over the -1.0 gate). The old fix took
    the loudness gain (+0.9 dB) and capped it by the TP constraint,
    which was NEGATIVE (-3.5 dB), so min(+0.9, -3.5) applied -3.5 dB
    — "fixing" the peak by breaking the loudness to -18.4 and the job
    failed. A plain volume gain cannot fix a true-peak failure without
    breaking loudness when the crest factor is high. The fix is a
    dynamic loudnorm trim instead. This test builds a file that is
    loudness-OK but peak-hot (a 440 Hz tone at -14 LUFS with a 0.01 s
    full-scale click; calibrated: -14.14 LUFS, TP +0.35 dB) and
    asserts verify_and_fix returns no failures AND the loudness stays
    within tolerance."""
    import numpy as np
    import wave
    from clipfinish.render import verify_and_fix
    sr = 48000
    dur = 3.0
    n = int(sr * dur)
    t = np.arange(n) / sr
    sig = 0.20 * np.sin(2 * np.pi * 440 * t)
    i0 = int(1.0 * sr)
    i1 = i0 + int(0.01 * sr)
    sig[i0:i1] += 0.95 * np.sin(2 * np.pi * 2000 * t[i0:i1])
    sig = np.clip(sig, -1.0, 1.0)
    stereo = np.stack([sig, sig], axis=1)
    wav = os.path.join(tmp, "peakhot.wav")
    with wave.open(wav, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((stereo * 32767).astype("<i2").tobytes())
    src = os.path.join(tmp, "peakhot.mp4")
    cmd = ["ffmpeg", "-v", "error", "-y",
           "-f", "lavfi", "-i", "testsrc2=size=1080x1920:rate=30:duration=3",
           "-i", wav,
           "-map", "0:v", "-map", "1:a",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
           "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
           "-shortest", src]
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    before = measure_loudnorm(src)
    assert abs(before["input_i"] - (-14.0)) <= 1.0, \
        f"test file loudness not in tolerance: {before}"
    assert before["input_tp"] > -1.0, \
        f"test file peak not hot enough: {before}"
    info = ffprobe(src)
    fails = verify_and_fix(src, info, STYLES, (1080, 1920))
    assert not fails, fails
    after = measure_loudnorm(src)
    assert abs(after["input_i"] - (-14.0)) <= 1.0, \
        f"fix broke the loudness: {after}"
    assert after["input_tp"] <= -1.0, f"fix did not tame the peak: {after}"
    print(f"PASS verify_and_fix peak-only (was {before['input_i']:.1f} LUFS / "
          f"TP {before['input_tp']:.1f} dB, now {after['input_i']:.1f} / "
          f"{after['input_tp']:.1f})")


def test_trim_preserves_duration(tmp: str):
    """Regression: the loudnorm trim in verify_and_fix fixed loudness
    and true peak but shortened the file ~0.1 s, failing the duration
    check (Osman, 2026-11-27: hook-off render with a music bed, first
    verify failed on true peak -0.94 dB, the trim fixed it to -1.54
    but the file came out 24.30 s vs input 24.41 s). The dynamic
    loudnorm delays the audio ~0.1 s and the tail is lost at EOF, so
    with -shortest the whole file (video included) was cut to the
    audio length. The trim now pads/trims the audio back to exactly
    the file's length. This test builds a 10 s peak-hot file, runs
    trim_audio_loudness on it directly, and asserts the duration
    stays within 0.05 s AND loudness/TP are fixed."""
    import numpy as np
    import wave
    from clipfinish.render import trim_audio_loudness
    sr = 48000
    dur = 10.0
    n = int(sr * dur)
    t = np.arange(n) / sr
    sig = 0.20 * np.sin(2 * np.pi * 440 * t)
    i0 = int(1.0 * sr)
    i1 = i0 + int(0.01 * sr)
    sig[i0:i1] += 0.95 * np.sin(2 * np.pi * 2000 * t[i0:i1])
    sig = np.clip(sig, -1.0, 1.0)
    stereo = np.stack([sig, sig], axis=1)
    wav = os.path.join(tmp, "trimdur.wav")
    with wave.open(wav, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((stereo * 32767).astype("<i2").tobytes())
    src = os.path.join(tmp, "trimdur.mp4")
    cmd = ["ffmpeg", "-v", "error", "-y",
           "-f", "lavfi", "-i", "testsrc2=size=1080x1920:rate=30:duration=10",
           "-i", wav,
           "-map", "0:v", "-map", "1:a",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
           "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
           "-shortest", src]
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    before_dur = ffprobe(src)["duration_s"]
    before = measure_loudnorm(src)
    assert before["input_tp"] > -1.0, \
        f"test file peak not hot enough: {before}"
    trim_audio_loudness(src, STYLES)
    after_dur = ffprobe(src)["duration_s"]
    assert abs(after_dur - before_dur) <= 0.05, \
        (f"trim changed the duration: {after_dur:.3f} vs "
         f"before {before_dur:.3f}")
    after = measure_loudnorm(src)
    assert abs(after["input_i"] - (-14.0)) <= 1.0, \
        f"trim broke the loudness: {after}"
    assert after["input_tp"] <= -1.0, f"trim did not tame the peak: {after}"
    print(f"PASS trim preserves duration ({before_dur:.2f}s -> "
          f"{after_dur:.2f}s, {before['input_i']:.1f} LUFS / "
          f"TP {before['input_tp']:.1f} dB -> {after['input_i']:.1f} / "
          f"{after['input_tp']:.1f})")


def test_loudnorm_render_keeps_duration(tmp: str):
    """Regression: loudnorm delays the audio ~0.1 s and neither render
    path capped the output, so the file came out past the plan length
    and the duration check failed (Osman, 2026-11-25, ffmpeg 9.0 on
    his PC, tried twice: 34.23 s vs input 34.13 s). On this server
    (ffmpeg 8.1.2) the same render measured 24.500 s vs input 24.405 s
    — 0.095 s over, inside the 0.1 s tolerance by 5 ms, so it passed
    here and failed there. Only trim_audio_loudness had -shortest;
    render_podcast (loudnorm branch) and build_ffmpeg_args (filtergraph)
    did not. Both now have it. This test asserts the output stays
    within 0.05 s of the input on BOTH paths, so a 0.095 s delay
    fails it."""
    # --- filtergraph path (reaction: loudnorm inside the filter chain) ---
    src = os.path.join(tmp, "dur.mp4")
    make_clip(src)
    analysis = analyze(src, STYLES)
    plan, _ = build_plan(analysis, "reaction", STYLES, title="Dur Test")
    font = find_font()
    out_part = os.path.join(tmp, "dur.finished.mp4.part")
    render(src, plan, out_part, STYLES, font)
    info = ffprobe(src)
    out = ffprobe(out_part)
    assert abs(out["duration_s"] - info["duration_s"]) <= 0.05, \
        (f"filtergraph render stretched: {out['duration_s']:.3f} vs "
         f"input {info['duration_s']:.3f}")
    # --- podcast loudnorm path (quiet clip forces the loudnorm op) ---
    import copy
    qsrc = os.path.join(tmp, "dur-quiet.mp4")
    cmd = ["ffmpeg", "-v", "error", "-y",
           "-f", "lavfi", "-i", "testsrc2=size=540x960:rate=30:duration=6",
           "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
           "-map", "0:v", "-map", "1:a",
           "-af", "volume=0.2",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
           "-c:a", "aac", "-b:a", "128k", "-ar", "48000",
           "-shortest", qsrc]
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    qanalysis = analyze(qsrc, STYLES)
    nofeat = copy.deepcopy(STYLES)
    nofeat["features"]["enabled"] = False
    qplan, _ = build_plan(qanalysis, "podcast", nofeat)
    assert "loudnorm" in [o["op"] for o in qplan["ops"]], \
        "test setup: quiet clip did not get a loudnorm op"
    qout = os.path.join(tmp, "dur-quiet.finished.mp4.part")
    render(qsrc, qplan, qout, STYLES, font)
    qinfo = ffprobe(qsrc)
    qprobe = ffprobe(qout)
    assert abs(qprobe["duration_s"] - qinfo["duration_s"]) <= 0.05, \
        (f"podcast loudnorm render stretched: {qprobe['duration_s']:.3f} "
         f"vs input {qinfo['duration_s']:.3f}")
    print("PASS loudnorm render keeps duration (both paths)")


def test_bundled_sfx_not_silent(tmp: str):
    # Bundled SFX must have audible content inside the window the tool
    # actually trims (Osman, 2026-11-27): the Mixkit "Classic Click"
    # had 0.05 s of leading silence, so atrim=0:0.05 kept only silence
    # and EVERY click in the tool (cut clicks, unfreeze click, the new
    # freeze-start click) was inaudible. The file was re-trimmed; this
    # test catches a re-introduced leading silence on any bundled SFX.
    from clipfinish.render import default_sfx_dir, _sfx_input_args
    sfx_dir = default_sfx_dir()
    assert sfx_dir, "bundled sfx dir missing"
    # duration the tool trims each sound to (must match render.py)
    durations = {"whoosh": 0.35, "pop": 0.08, "boom": 0.6,
                 "click": 0.05, "typing": 1.5}
    for sound, dur in durations.items():
        args, _filt, _lbl = _sfx_input_args(sound, sfx_dir, tmp)
        # find the real file the tool would use
        src = None
        for a in args:
            if a.endswith((".wav", ".mp3")) and os.path.isfile(a):
                src = a
        assert src, f"no bundled file for {sound}"
        cmd = ["ffmpeg", "-v", "info", "-i", src,
               "-af", f"atrim=0:{dur},volumedetect",
               "-f", "null", "-"]
        r = subprocess.run(cmd, capture_output=True, text=True)
        maxv = None
        for line in r.stderr.splitlines():
            if "max_volume" in line:
                maxv = float(line.split("max_volume:")[1].split("dB")[0])
        assert maxv is not None, f"no volumedetect for {sound}"
        assert maxv > -60.0, \
            (f"bundled {sound} is silent in its {dur}s trim window "
             f"(max {maxv} dB) — leading silence?")
    print("PASS bundled sfx not silent in their trim windows")


def test_freeze_boundary_no_inverted_trim(tmp: str):
    """Regression (Osman, 2026-11-27): Kids clip 1 (first phone) failed
    twice with 'output verification failed: duration 26.90s vs input
    28.27s'. The freeze frame is fine and the freeze segment itself
    renders full-length; the loss was the FIRST post-freeze segment.
    Its plan range was 3.367-4.733 but the hook freeze_at was 1.88,
    so freeze_at + hold = 3.38 sat 13 ms AFTER the segment start
    (3.367 = 1.867 + 1.5). The shift logic compared segment starts
    against freeze_at + hold, so the start went unshifted while the
    end was shifted to 3.233, giving an inverted trim
    (start 3.367 > end 3.233) -> zero frames -> output 1.37 s short.
    The boundary must come from the freeze SEGMENT's end, not from
    freeze_at + hold. This test builds the arg graph for that exact
    boundary case and asserts no inverted trim and the correct source
    range for the first post-freeze segment."""
    from clipfinish.render import build_ffmpeg_args
    src = os.path.join(tmp, "freeze-boundary.mp4")
    make_clip(src, duration=12.0)
    plan = {
        "profile": "reaction",
        "layout": "frame",
        "duration_s": 13.5,
        "face_anchor": {"x": 0.483, "y": 0.335},
        "title_lines": [],
        "credit": "",
        "edits": [],
        "bed": False,
        "hook": {"freeze_at": 1.88, "hold_s": 1.5,
                 "lines": ["In Her Mind:", "Wait... test?"]},
        "hook_assets": {"freeze_png": os.path.join(tmp, "freeze.png"),
                        "circle_png": os.path.join(tmp, "circle.png"),
                        "hook_ass": os.path.join(tmp, "hook.ass")},
        "segments": [
            {"start": 0.0, "end": 1.233, "zoom": 1.0},
            {"start": 1.233, "end": 1.867, "zoom": 1.08},
            {"start": 1.867, "end": 3.367, "zoom": 1.0, "freeze": True},
            {"start": 3.367, "end": 4.733, "zoom": 1.08},
            {"start": 4.733, "end": 13.5, "zoom": 1.0},
        ],
    }
    font = find_font()
    assert font, "no font found"
    loud = {"input_i": -16.9, "input_tp": -3.49, "input_lra": 5.0,
            "input_thresh": -27.09, "target_offset": 0.12}
    argv, _ = build_ffmpeg_args(src, plan, os.path.join(tmp, "out.mp4"),
                               STYLES, font, tmp, loud)
    fc = argv[argv.index("-filter_complex") + 1]
    trims = re.findall(r"trim=start=([\d.]+):end=([\d.]+)", fc)
    assert trims, "no trims in filtergraph"
    for a, b in trims:
        assert float(a) < float(b), f"inverted trim {a}..{b} in {fc[:400]}"
    # first post-freeze segment must trim the source range 1.867-3.233
    assert "trim=start=1.867:end=3.233" in fc, \
        f"post-freeze segment not shifted to source time: {fc[:600]}"
    # video content preserved: source trims sum to the 12 s input
    total = sum(float(b) - float(a) for a, b in trims)
    assert abs(total - 12.0) < 0.05, f"source trims sum to {total}, not 12.0"
    print("PASS freeze boundary: no inverted trim, post-freeze source "
          "range 1.867-3.233, content preserved")


def main():
    with tempfile.TemporaryDirectory(prefix="clipfinish-test-") as tmp:
        test_reaction_render(tmp)
        test_podcast_passthrough(tmp)
        test_push_in_off_grid_end(tmp)
        test_windows_filter_paths(tmp)
        test_emoji_title_renders(tmp)
        test_emoji_title_missing_font_fails_loud(tmp)
        test_hook_typing_reveals_char_by_char(tmp)
        test_hook_both_lines_complete_within_hold(tmp)
        test_blurred_background_replaces_black(tmp)
        test_verify_fix_peak_only(tmp)
        test_trim_preserves_duration(tmp)
        test_loudnorm_render_keeps_duration(tmp)
        test_bundled_sfx_not_silent(tmp)
        test_freeze_boundary_no_inverted_trim(tmp)
    print("test_render: all pass")


if __name__ == "__main__":
    main()
