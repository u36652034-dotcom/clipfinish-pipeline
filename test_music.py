"""test_music.py — music library: analysis, picker, rejection reasons.
Run as a script: .venv/bin/python tests/test_music.py (NOT pytest).
"""
import json
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipfinish import music  # noqa: E402


SINE_BASE_DB = -21.1  # lavfi sine source is not full-scale (measured)


def _make_track(path: str, freq: float = 440.0, dur: float = 12.0,
                quiet_s: float = 0.0, level_db: float = -12.0):
    """Sine track; first `quiet_s` seconds at -40 dB, rest at level_db."""
    amp = 10 ** ((level_db - SINE_BASE_DB) / 20.0)
    quiet = 10 ** ((-40.0 - SINE_BASE_DB) / 20.0)
    parts = []
    if quiet_s > 0:
        parts.append(f"sine=f={freq}:d={quiet_s}")
    parts.append(f"sine=f={freq}:d={dur - quiet_s}")
    # concatenate the segments in time (not amix: they must not overlap)
    filt = ";".join(
        f"[{i}:a]volume={quiet if i == 0 and quiet_s > 0 else amp}[a{i}]"
        for i in range(len(parts)))
    filt += ";" + "".join(f"[a{i}]" for i in range(len(parts))) + \
        f"concat=n={len(parts)}:v=0:a=1[aout]"
    cmd = ["ffmpeg", "-v", "error", "-y"]
    for p in parts:
        cmd += ["-f", "lavfi", "-i", p]
    cmd += ["-filter_complex", filt, "-map", "[aout]", "-t", str(dur), path]
    subprocess.run(cmd, check=True)


def test_bed_start_skips_quiet_intro():
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "t.mp3")
        _make_track(p, quiet_s=5.0)
        f = music.analyze_track(p, td)
        # loud part is -12 dB; typical level must be near it, not the
        # whole-track average dragged down by the quiet intro
        assert f["rms_db"] > -16, f"rms_db {f['rms_db']}"
        assert 4.0 <= f["bed_start_s"] <= 6.0, \
            f"bed_start_s {f['bed_start_s']}"
        print("PASS bed start skips quiet intro "
              f"(rms {f['rms_db']} dB, start {f['bed_start_s']}s)")


def test_bed_start_zero_without_intro():
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "t.mp3")
        _make_track(p, quiet_s=0.0)
        f = music.analyze_track(p, td)
        assert f["bed_start_s"] == 0.0, f"bed_start_s {f['bed_start_s']}"
        print("PASS bed start 0 without intro")


def _make_levels_track(path: str, levels: list[tuple[float, float]]):
    """Track of concatenated sine segments; levels = [(dur_s, level_db)]."""
    parts = []
    filt = ""
    for i, (dur, db) in enumerate(levels):
        amp = 10 ** ((db - SINE_BASE_DB) / 20.0)
        parts += ["-f", "lavfi", "-i", f"sine=f=440:d={dur}"]
        filt += f"[{i}:a]volume={amp}[a{i}];"
    filt += "".join(f"[a{i}]" for i in range(len(levels)))
    filt += f"concat=n={len(levels)}:v=0:a=1[aout]"
    cmd = ["ffmpeg", "-v", "error", "-y"] + parts + \
        ["-filter_complex", filt, "-map", "[aout]",
         "-t", str(sum(d for d, _ in levels)), path]
    subprocess.run(cmd, check=True)


def test_bed_start_picks_loudest_window():
    """Round 12: the bed must start at the LOUDEST stretch, not the
    first second within 6 dB of typical. A slowed piano track with a
    quiet build had bed_start 5 s while 5-25 s hovered at -28..-33 dB,
    so the bed was inaudible for the first half of a short clip. Here
    the track is quiet (5 s), medium (15 s), then loud (20 s): the old
    rule would start at 5 s (first medium second); the loudest 30 s
    window starts at 10 s, where the loud part dominates."""
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "t.mp3")
        _make_levels_track(p, [(5.0, -40.0), (15.0, -20.0), (20.0, -8.0)])
        f = music.analyze_track(p, td)
        assert f["bed_start_s"] >= 9.0, \
            f"bed_start_s {f['bed_start_s']} — bed starts in the quiet/medium build, not the loudest stretch"
        assert "bed_rms_db" in f, "analyze_track must report bed_rms_db"
        assert f["bed_rms_db"] > -12.0, \
            f"bed_rms_db {f['bed_rms_db']} — the bed window is not the loud part"
        print("PASS bed start picks loudest window "
              f"(start {f['bed_start_s']}s, bed_rms {f['bed_rms_db']} dB)")


def test_reason_parsing():
    assert music.apply_reason("too slow, boring") == ["faster"], \
        music.apply_reason("too slow, boring")
    assert music.apply_reason("too loud, headache") == ["softer"]
    assert music.apply_reason("slower please") == ["slower"]
    assert music.apply_reason("too christmassy") == ["no-christmas"]
    assert music.apply_reason("want phonk") == ["phonk"]
    assert music.apply_reason("no phonk") == ["no-phonk"]
    assert music.apply_reason("too quiet") == ["louder"]
    print("PASS reason parsing (too X means the opposite)")


def test_pick_excludes_sfx_and_christmas():
    idx = {"tracks": [
        {"file": "a.mp3", "name": "a.mp3", "rms_db": -18, "energy": 0.6,
         "bpm": 100, "centroid_hz": 1500, "duration_s": 120, "tags": ["mid"]},
        {"file": "sfx.mp3", "name": "20 Sound Effect.mp3", "rms_db": -10,
         "energy": 0.9, "bpm": 140, "centroid_hz": 2000, "duration_s": 120,
         "tags": ["sfx"]},
        {"file": "xmas.mp3", "name": "xmas.mp3", "rms_db": -18,
         "energy": 0.6, "bpm": 100, "centroid_hz": 1500, "duration_s": 120,
         "tags": ["christmas"]},
    ]}
    clip = {"energy": 0.6, "pace": 0.3, "speech_ratio": 1.0,
            "duration_s": 30.0}
    picks = music.pick_tracks(idx, clip)
    assert picks[0]["file"] == "a.mp3", picks[0]["file"]
    assert all("sfx" not in p["tags"] for p in picks)
    picks2 = music.pick_tracks(idx, clip, reason="too christmassy")
    assert all("christmas" not in p["tags"] for p in picks2), picks2
    print("PASS pick excludes SFX compilations and Christmas on request")


def test_describe():
    desc, tags = music.describe_track(
        {"bpm": 130, "energy": 0.8, "centroid_hz": 3000, "duration_s": 90},
        "x.mp3", ["phonk"])
    assert "fast" in desc and "phonk" in desc, desc
    assert "phonk" in tags
    print("PASS describe_track:", desc)


if __name__ == "__main__":
    test_bed_start_skips_quiet_intro()
    test_bed_start_zero_without_intro()
    test_bed_start_picks_loudest_window()
    test_reason_parsing()
    test_pick_excludes_sfx_and_christmas()
    test_describe()
    print("test_music: all pass")
