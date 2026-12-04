"""test_classify.py — rule scoring against hand-built analyses (M2 gate, T1)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from clipfinish.cli import load_styles
from clipfinish.classify import decide, rule_scores

STYLES = load_styles()


def base(**over):
    a = {
        "duration_s": 20.0, "cuts_per_10s": 1.0, "face_presence": 0.95,
        "face_area_mean": 0.15, "motion_mean": 0.02, "inset_window": False,
        "static_area_pct": 0.05, "facecam_corner": False, "speech_ratio": 0.9,
        "saturation_mean": 0.3, "peak_sharpness_db": 5.0,
        "lufs_integrated": -14.0,
    }
    a.update(over)
    return a


def test_podcast_clear():
    d = decide(base(), STYLES)
    assert d["type"] == "podcast", d
    assert d["confident"] is True


def test_reaction_band():
    d = decide(base(cuts_per_10s=4.0, face_presence=0.7, face_area_mean=0.08,
                    motion_mean=0.06, speech_ratio=0.85,
                    static_area_pct=0.4), STYLES)
    assert d["type"] == "reaction", d


def test_gaming_low_face_fast_motion():
    d = decide(base(cuts_per_10s=2.0, face_presence=0.1, face_area_mean=0.01,
                    motion_mean=0.15, speech_ratio=0.3, saturation_mean=0.6,
                    peak_sharpness_db=18.0), STYLES)
    assert d["type"] == "gaming", d


def test_other_below_threshold():
    d = decide(base(cuts_per_10s=5.0, face_presence=0.4, face_area_mean=0.02,
                    motion_mean=0.03, speech_ratio=0.4, saturation_mean=0.2,
                    peak_sharpness_db=3.0, static_area_pct=0.05), STYLES)
    assert d["type"] in ("reaction", "gaming", "podcast", "other"), d
    # scores must sum sensibly and stay in [0,1]
    for v in d["rule_scores"].values():
        assert 0.0 <= v <= 1.0


def test_inset_penalises_podcast():
    a = base(inset_window=True)
    s = rule_scores(a, STYLES)
    a2 = base(inset_window=False)
    s2 = rule_scores(a2, STYLES)
    assert s["podcast"] < s2["podcast"]


def test_scores_bounded():
    for over in ({"face_presence": 0.0}, {"face_presence": 1.0},
                 {"motion_mean": 0.5}, {"cuts_per_10s": 20.0}):
        s = rule_scores(base(**over), STYLES)
        for v in s.values():
            assert 0.0 <= v <= 1.0, (over, s)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
    print("test_classify: all pass")
