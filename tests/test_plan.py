"""test_plan.py — zoom cap, beat splits, segment rules (M3 gate, T3/T4)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from clipfinish.cli import load_styles
from clipfinish.plan import build_plan, PlanError

STYLES = load_styles()


def base_analysis(**over):
    a = {
        "input": "clip01.mp4", "duration_s": 24.0,
        "cut_times": [3.0, 7.5, 12.0, 18.0], "face_center": {"x": 0.5, "y": 0.4},
        "face_presence": 0.7, "has_audio": True, "lufs_integrated": -9.0,
        "peaks": [{"time": 5.0, "rms_db": -10.0},
                  {"time": 12.0, "rms_db": -9.0},
                  {"time": 20.0, "rms_db": -11.0}],
        "silence_segments": [{"start": 6.0, "end": 6.5}],
    }
    a.update(over)
    return a


def test_zoom_cap_rejected():
    styles = load_styles()
    styles["profile"]["reaction"]["zoom"] = 1.2
    try:
        build_plan(base_analysis(), "reaction", styles)
    except PlanError:
        return
    raise AssertionError("plan.py accepted zoom 1.2")


def test_zoom_cap_ok():
    plan, _ = build_plan(base_analysis(), "reaction", STYLES)
    for seg in plan["segments"]:
        assert seg.get("zoom", 1.0) <= 1.08, seg


def test_no_segment_over_3s():
    plan, _ = build_plan(base_analysis(), "reaction", STYLES)
    for seg in plan["segments"]:
        assert seg["end"] - seg["start"] <= 3.0 + 1e-6, seg
        assert seg["end"] - seg["start"] >= 1.0 - 1e-6 or seg["start"] == 0.0, seg


def test_podcast_no_visible_edits():
    plan, _ = build_plan(base_analysis(), "podcast", STYLES)
    assert plan["segments"] == [{"start": 0.0, "end": 24.0, "zoom": 1.0}]
    assert not [e for e in plan["edits"] if e["op"] == "punch_zoom"]
    # only loudness (+ the audio-only bed) — no visible edits without a
    # transcript to drive the hook/payoff/closing
    assert set(o["op"] for o in plan["ops"]) <= \
        {"loudnorm", "no_change_needed", "bed"}


def test_podcast_within_tolerance_no_change():
    plan, _ = build_plan(base_analysis(lufs_integrated=-14.2), "podcast", STYLES)
    assert {"op": "no_change_needed"} in plan["ops"]


def test_title_wrap_and_shrink():
    # round 9: long titles wrap and shrink instead of being cut off.
    # The old behaviour truncated every line at 22 chars with "…",
    # so "Bro Sold 500M Cans In 2 Years 💀" lost "2 Years 💀" and
    # "First Day at Work ... Bro Is Already Cooked" lost its 2nd half.
    plan, warns = build_plan(base_analysis(), "reaction", STYLES,
                             title="Bro Sold 500M Cans In 2 Years 💀")
    assert "💀" in " ".join(plan["title_lines"]), plan["title_lines"]
    assert len(plan["title_lines"]) == 2, plan["title_lines"]
    assert plan["title_fontsize"] == 64, plan["title_fontsize"]
    assert not any("truncated" in w for w in warns), warns
    # explicit '|' break is kept, and the emoji on line 2 survives
    plan2, _ = build_plan(
        base_analysis(), "reaction", STYLES,
        title="First Day at Work ...|Bro Is Already Cooked 😭")
    assert plan2["title_lines"] == ["First Day at Work ...",
                                    "Bro Is Already Cooked 😭"], \
        plan2["title_lines"]
    # a very long title shrinks the font instead of being cut
    plan3, warns3 = build_plan(
        base_analysis(), "reaction", STYLES,
        title="A very very very very very very very very very very long title here")
    assert plan3["title_fontsize"] < 64, plan3["title_fontsize"]
    assert len(plan3["title_lines"]) == 2
    assert "here" in plan3["title_lines"][-1], plan3["title_lines"]
    assert any("shrunk" in w for w in warns3), warns3


def test_gaming_shake_segments():
    plan, _ = build_plan(base_analysis(), "gaming", STYLES)
    shakes = [s for s in plan["segments"] if s.get("shake")]
    assert shakes, "expected shake segments at peaks"
    for s in shakes:
        assert abs((s["end"] - s["start"]) - 0.5) < 0.05, s


def test_sfx_min_gap():
    plan, _ = build_plan(base_analysis(), "reaction", STYLES)
    times = [e["at"] for e in plan["edits"] if e["op"] == "sfx"]
    for a, b in zip(times, times[1:]):
        assert b - a >= 1.2 - 1e-6, (a, b)


def test_podcast_title_honored():
    # user-supplied title/credit must survive on podcast (was dropped pre-fix)
    plan, warnings = build_plan(base_analysis(), "podcast", STYLES,
                                title="Data Breaching", credit="@handle")
    assert plan["title_lines"] == ["Data Breaching"], plan["title_lines"]
    assert plan["credit"] == "@handle", plan["credit"]
    assert "title" in [o["op"] for o in plan["ops"]], plan["ops"]
    assert "credit" in [o["op"] for o in plan["ops"]], plan["ops"]
    assert not any("ignored" in w for w in warnings), warnings
    # no visual edits: only feature audio (clicks) may appear
    assert not [e for e in plan["edits"]
                if e["op"] in ("punch_zoom", "beat_split", "hit_shake")]
    assert not [e for e in plan["edits"]
                if e["op"] == "sfx" and e.get("sound") != "click"]
    assert len(plan["segments"]) == 1 and plan["segments"][0]["zoom"] == 1.0


def test_hook_features():
    # reference-style finish: hook freeze + payoff + closing + clicks + bed
    a = base_analysis()
    a["cut_gaps"] = [{"time": 3.0, "gap_db": -45.0},
                     {"time": 7.5, "gap_db": -20.0},
                     {"time": 12.0, "gap_db": -50.0},
                     {"time": 18.0, "gap_db": -45.0}]
    transcript = {"segments": [
        {"start": 0.0, "end": 1.0, "text": "Good job, ladies.", "words": []},
        {"start": 1.5, "end": 8.0, "text": "The first thing that comes to mind is,", "words": []},
        {"start": 20.0, "end": 24.0, "text": "So you are just taking the public data.", "words": []},
    ]}
    story = {"thought_line1": "In His Mind:",
             "thought_line2": "How did this happen so fast?!",
             "moral_start": 20.0, "closing_start": 23.0, "source": "llm"}
    plan, _ = build_plan(a, "podcast", STYLES,
                         transcript=transcript, story=story)
    assert plan["hook"] is not None, "hook missing"
    assert plan["hook"]["freeze_at"] == 1.0, plan["hook"]
    hold = STYLES["features"]["hook_hold_s"]
    assert plan["hook"]["hold_s"] == hold
    assert plan["duration_s"] == 24 + hold, plan["duration_s"]
    frz = [s for s in plan["segments"] if s.get("freeze")]
    assert len(frz) == 1 and frz[0]["start"] == 1.0 \
        and frz[0]["end"] == 1.0 + hold
    assert any(s.get("push_in") for s in plan["segments"]), "no payoff segment"
    assert any(s.get("dim") for s in plan["segments"]), "no closing segment"
    assert plan["bed"] is True
    clicks = [e for e in plan["edits"] if e.get("sound") == "click"]
    # every detected cut gets a click (output timeline: +hold,
    # -0.1 s lead), plus the unfreeze click at freeze_at + hold - 0.1,
    # plus the freeze-start click at freeze_at - 0.1 (Osman, 2026-11-27).
    # Cut times in the fixture are [3.0, 7.5, 12.0, 18.0]; derive the
    # expected times from hold so a styles change stays green.
    assert len(clicks) == 6, clicks
    assert sorted(round(e["at"], 1) for e in clicks) == \
        sorted([round(1.0 - 0.1, 1)] +
               [round(t + hold - 0.1, 1)
                for t in [1.0, 3.0, 7.5, 12.0, 18.0]]), clicks
    assert any(e["sound"] == "boom" for e in plan["edits"]), "no closing sting"
    # no-features mode: the audio features go off, but the hook is its
    # own toggle now (hook_enabled defaults True) — it still runs.
    plan2, _ = build_plan(a, "podcast", STYLES, transcript=transcript,
                          story=story, features_enabled=False)
    assert plan2["hook"] is not None, "hook should be independent of features"
    assert plan2["duration_s"] == 24 + hold, plan2["duration_s"]
    assert plan2["bed"] is False
    # both off: fully plain
    plan3, _ = build_plan(a, "podcast", STYLES, transcript=transcript,
                          story=story, features_enabled=False,
                          hook_enabled=False)
    assert plan3["hook"] is None and plan3["duration_s"] == 24.0
    assert plan3["bed"] is False


def test_hook_toggle():
    # Freeze-frame hook is its own toggle (Osman, 2026-11-27): a checkbox
    # near RUN in the UI and --no-hook in the CLI. When off there is no
    # freeze, no hook text, no circle and no payoff/closing, and the plan
    # duration is the input duration — the video renders plainly.
    a = base_analysis()
    a["cut_gaps"] = [{"time": 3.0, "gap_db": -45.0},
                     {"time": 7.5, "gap_db": -20.0},
                     {"time": 12.0, "gap_db": -50.0},
                     {"time": 18.0, "gap_db": -45.0}]
    transcript = {"segments": [
        {"start": 0.0, "end": 1.0, "text": "Good job, ladies.", "words": []},
        {"start": 1.5, "end": 8.0, "text": "The first thing that comes to mind is,", "words": []},
        {"start": 20.0, "end": 24.0, "text": "So you are just taking the public data.", "words": []},
    ]}
    story = {"thought_line1": "In His Mind:",
             "thought_line2": "How did this happen so fast?!",
             "moral_start": 20.0, "closing_start": 23.0, "source": "llm"}
    hold = STYLES["features"]["hook_hold_s"]
    # hook OFF, features ON: no hook at all, but the bed and clicks stay
    # (they are the audio features, not the hook)
    plan, _ = build_plan(a, "podcast", STYLES, transcript=transcript,
                         story=story, hook_enabled=False)
    assert plan["hook"] is None, "hook present with hook_enabled=False"
    assert plan["duration_s"] == 24.0, plan["duration_s"]
    assert not any(s.get("freeze") for s in plan["segments"]), "freeze segment present"
    assert "hook" not in [o["op"] for o in plan["ops"]], "hook op present"
    assert "payoff" not in [o["op"] for o in plan["ops"]], "payoff op present"
    assert "closing" not in [o["op"] for o in plan["ops"]], "closing op present"
    assert plan["bed"] is True, "bed should stay on when features are on"
    assert any(e.get("sound") == "click" for e in plan["edits"]), "clicks gone with hook off"
    # hook ON, features OFF: the hook is independent — it still runs,
    # but the audio features (bed, clicks, sting) stay off
    plan2, _ = build_plan(a, "podcast", STYLES, transcript=transcript,
                          story=story, features_enabled=False,
                          hook_enabled=True)
    assert plan2["hook"] is not None, "hook missing with features off"
    assert plan2["duration_s"] == 24 + hold, plan2["duration_s"]
    assert plan2["bed"] is False, "bed on with features off"
    # the freeze-start click + typing are hook sounds, so they stay on
    # even with features off; only the cut clicks are off — exactly one
    # click (the freeze-start click) should remain
    clicks2 = [e for e in plan2["edits"]
               if e["op"] == "sfx" and e["sound"] == "click"]
    assert len(clicks2) == 1, \
        f"expected only the freeze-start click, got {clicks2}"
    assert any(e["op"] == "sfx" and e["sound"] == "typing"
               for e in plan2["edits"]), "typing gone with features off"
    # hook OFF, features OFF: fully plain
    plan3, _ = build_plan(a, "podcast", STYLES, transcript=transcript,
                          story=story, features_enabled=False,
                          hook_enabled=False)
    assert plan3["hook"] is None and plan3["duration_s"] == 24.0
    assert plan3["bed"] is False



def test_hook_sfx():
    # Freeze-start click + keyboard typing SFX (Osman, 2026-11-27):
    # both tied to the hook, soft background level, on every hook video.
    # The freeze click is softer than the cut clicks; the typing beat
    # runs for the whole hold while the hook text types.
    a = base_analysis()
    a["cut_gaps"] = [{"time": 3.0, "gap_db": -45.0},
                     {"time": 7.5, "gap_db": -20.0},
                     {"time": 12.0, "gap_db": -50.0},
                     {"time": 18.0, "gap_db": -45.0}]
    transcript = {"segments": [
        {"start": 0.0, "end": 1.0, "text": "Good job, ladies.", "words": []},
        {"start": 1.5, "end": 8.0, "text": "The first thing that comes to mind is,", "words": []},
        {"start": 20.0, "end": 24.0, "text": "So you are just taking the public data.", "words": []},
    ]}
    story = {"thought_line1": "In His Mind:",
             "thought_line2": "How did this happen so fast?!",
             "moral_start": 20.0, "closing_start": 23.0, "source": "llm"}
    feat = STYLES["features"]
    lead = float(feat["click_lead_s"])
    # hook ON, features ON
    plan, _ = build_plan(a, "podcast", STYLES, transcript=transcript,
                         story=story, hook_enabled=True)
    hook = plan["hook"]
    assert hook is not None, "hook missing"
    # freeze-start click: at freeze_at - lead, softer than cut clicks
    fc = [e for e in plan["edits"]
          if e["op"] == "sfx" and e["sound"] == "click"
          and abs(e["at"] - (hook["freeze_at"] - lead)) < 0.01]
    assert len(fc) == 1, f"freeze-start click missing: {plan['edits']}"
    assert fc[0]["db"] == float(feat["freeze_click_db"]), \
        f"freeze click level wrong: {fc[0]['db']}"
    assert fc[0]["db"] < float(feat["click_db"]), \
        "freeze click not softer than cut clicks"
    # typing SFX: starts at the freeze, lasts the whole hold, soft
    ty = [e for e in plan["edits"]
          if e["op"] == "sfx" and e["sound"] == "typing"]
    assert len(ty) == 1, f"typing SFX missing: {plan['edits']}"
    assert ty[0]["at"] == hook["freeze_at"], \
        f"typing does not start at the freeze: {ty[0]['at']}"
    assert ty[0]["dur"] == hook["hold_s"], \
        f"typing duration is not the hold: {ty[0]['dur']}"
    assert ty[0]["db"] == float(feat["typing_db"]), \
        f"typing level wrong: {ty[0]['db']}"
    # hook ON, features OFF: freeze click + typing still on (hook-gated)
    plan2, _ = build_plan(a, "podcast", STYLES, transcript=transcript,
                          story=story, features_enabled=False,
                          hook_enabled=True)
    assert plan2["hook"] is not None
    assert any(e["op"] == "sfx" and e["sound"] == "click"
               and abs(e["at"] - (plan2["hook"]["freeze_at"] - lead)) < 0.01
               for e in plan2["edits"]), "freeze click gone with features off"
    assert any(e["op"] == "sfx" and e["sound"] == "typing"
               for e in plan2["edits"]), "typing gone with features off"
    # hook OFF: no freeze click, no typing
    plan3, _ = build_plan(a, "podcast", STYLES, transcript=transcript,
                          story=story, hook_enabled=False)
    assert plan3["hook"] is None
    assert not any(e["op"] == "sfx" and e["sound"] == "typing"
                   for e in plan3["edits"]), "typing present with hook off"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
    print("test_plan: all pass")
