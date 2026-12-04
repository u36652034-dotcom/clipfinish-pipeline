"""cli.py — commands run / analyze / render / ui / check (PRD section 11).

run_pipeline() is the single pipeline the CLI and the web server both call.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time

import cv2
import numpy as np

from . import __version__
from .analyze import analyze
from .classify import decide
from .events import EventBus
from .llm import call_llm, merge, LLMError
from .plan import build_plan, PlanError
from .probe import ffprobe, ffmpeg_version, sample_frames, ProbeError
from .render import (find_font, render, verify_and_fix, RenderError,
                     measure_loudnorm, _emoji_ready)

EXIT_OK = 0
EXIT_INPUT = 2
EXIT_FFMPEG = 3
EXIT_VERIFY = 4
EXIT_CANCEL = 130

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_styles(path: str | None = None) -> dict:
    import tomllib
    p = path or os.path.join(REPO_DIR, "clipfinish", "styles.toml")
    with open(p, "rb") as f:
        return tomllib.load(f)


def load_config(path: str | None = None) -> dict:
    import tomllib
    p = path or os.path.join(REPO_DIR, "clipfinish.toml")
    if not os.path.isfile(p):
        return {"paths": {}, "llm": {}, "ui": {}}
    with open(p, "rb") as f:
        return tomllib.load(f)


def get_api_key(config: dict) -> str | None:
    """The API key, in this order:
    1. .clipfinish.key next to the tool (written by the UI settings
       panel) — this is the authority. A key saved in the UI wins over
       everything else and stays until changed in the UI.
    2. The env var named in [llm] api_key_env (fallback only, for
       headless/CI use).
    """
    keyfile = os.path.join(REPO_DIR, ".clipfinish.key")
    if os.path.isfile(keyfile):
        with open(keyfile, encoding="utf-8") as f:
            key = f.read().strip()
            if key:
                return key
    env_name = config.get("llm", {}).get("api_key_env", "CLIPFINISH_API_KEY")
    if env_name and os.environ.get(env_name):
        return os.environ[env_name]
    return None


def get_api_key_source(config: dict) -> str:
    """Where the active key comes from: "file" (saved in the UI),
    "env" (environment variable) or "none"."""
    keyfile = os.path.join(REPO_DIR, ".clipfinish.key")
    if os.path.isfile(keyfile):
        with open(keyfile, encoding="utf-8") as f:
            if f.read().strip():
                return "file"
    env_name = config.get("llm", {}).get("api_key_env", "CLIPFINISH_API_KEY")
    if env_name and os.environ.get(env_name):
        return "env"
    return "none"


def _unique_stem(out_dir: str, stem: str) -> str:
    """<stem> or <stem>-2, <stem>-3 ... if the finished file already exists."""
    cand = stem
    n = 2
    while os.path.exists(os.path.join(out_dir, cand + ".finished.mp4")):
        cand = f"{stem}-{n}"
        n += 1
    return cand


def contact_sheet(frames_dir: str, out_path: str) -> str | None:
    """6-frame contact sheet, 3x2, via OpenCV. Returns path or None."""
    import glob
    files = sorted(glob.glob(os.path.join(frames_dir, "frame-*.jpg")))
    if not files:
        return None
    imgs = []
    for p in files[:6]:
        im = cv2.imread(p)
        if im is not None:
            imgs.append(cv2.resize(im, (360, 640)))
    if not imgs:
        return None
    while len(imgs) < 6:
        imgs.append(np.zeros_like(imgs[0]))
    top = np.hstack(imgs[:3])
    bot = np.hstack(imgs[3:6])
    sheet = np.vstack([top, bot])
    cv2.imwrite(out_path, sheet)
    return out_path


def default_music_dir(config: dict) -> str:
    """Library location: config [paths] music_dir, else <repo>/music_library."""
    p = config.get("paths", {}).get("music_dir", "")
    if p:
        return os.path.abspath(os.path.expanduser(p))
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(repo, "music_library")


def _pick_music_track(analysis: dict, styles: dict, config: dict,
                      music: str, music_dir: str | None, work_dir: str,
                      warnings: list, report: dict, bus,
                      on_pick=None) -> dict | None:
    """Choose the bed track. music: 'off' | 'auto' | path to a track file.
    'auto' picks the best library track for this clip. Approvals happen
    in the UI, never on the terminal: the CLI prints the pick and the UI
    shows Approve / "Try another" + reason / "Use this track".
    `on_pick` (server only) is called with the chosen track dict so the
    server can publish the pick on the job even if the render later
    fails. Returns {"path", "gain_db", ...} or None (built-in pad).
    Never raises: on any failure it warns and returns None."""
    from . import music as music_mod
    target = float(styles.get("features", {}).get("bed_target_dbfs", -27.0))
    try:
        if not music or music == "off":
            return None
        if music != "auto":
            # explicit choice: a file path, or a track from the library
            # by its file path or name (exact, then name fragment)
            lib_dir = os.path.abspath(os.path.expanduser(
                music_dir or default_music_dir(config)))
            clip = music_mod.clip_profile(analysis)
            track = _resolve_named_track(music, lib_dir, clip, target)
            if track is None:
                warnings.append(f"music track not found: {music}; using pad")
                return None
            report["music_pick"] = track
            bus.emit("music", "done", f"picked {track['name']}",
                     data={"track": track["name"]})
            if on_pick is not None:
                on_pick(track)
            return track
        lib_dir = os.path.abspath(os.path.expanduser(
            music_dir or default_music_dir(config)))
        index = music_mod.load_index(lib_dir)
        if not index or not index.get("tracks"):
            warnings.append("music library has no index yet "
                            "(run `clipfinish music index`); using the "
                            "built-in pad")
            return None
        clip = music_mod.clip_profile(analysis)
        # Approvals happen in the UI, never on the terminal: the CLI
        # always takes the best pick and prints it. To change it, use
        # the UI (Approve / "Try another" + reason / "Use this track")
        # or re-run with --music "<name>".
        picks = music_mod.pick_tracks(index, clip)
        if not picks:
            warnings.append("music library: no tracks match")
            return None
        pick = picks[0]
        path = os.path.join(lib_dir, pick["file"])
        if not os.path.isfile(path):
            if pick.get("drive_id"):
                try:
                    bus.emit("music", "running",
                             f"downloading {pick['name']}")
                    music_mod.download_track(pick["drive_id"], path)
                except Exception as e:  # noqa: BLE001
                    warnings.append(f"music download failed for "
                                    f"{pick['name']}: {e}")
                    return None
            else:
                warnings.append(f"music track not on disk: {pick['name']}")
                return None
        track = {"path": path, "file": pick["file"],
                 # level from the bed window's own RMS (bed_rms_db), not
                 # the whole-track percentile: the bed loops from the
                 # loudest window, so that window is what must hit -27.
                 "gain_db": round(target - float(
                     pick.get("bed_rms_db", pick["rms_db"])), 1),
                 "bed_start_s": float(pick.get("bed_start_s", 0.0) or 0.0),
                 "name": pick["name"],
                 "description": pick.get("description", ""),
                 "score": pick.get("score"),
                 "why": pick.get("why", "")}
        print(f"Music pick: {pick['name']} (score {pick.get('score')})")
        print(f"  {pick.get('description', '')}")
        print("  To approve or change it, use the UI — or re-run with "
              "--music \"<name>\".")
        report["music_pick"] = track
        bus.emit("music", "done", f"picked {pick['name']}",
                 data={"track": pick["name"]})
        if on_pick is not None:
            on_pick(track)
        return track
    except Exception as e:  # noqa: BLE001 - music must never kill a run
        warnings.append(f"music pick failed ({e}); using the built-in pad")
        return None


def _resolve_named_track(music: str, lib_dir: str, clip: dict,
                         target: float) -> dict | None:
    """Resolve an explicit music choice to a track dict: a file path, a
    library file path, or a track name (exact, then name fragment — if
    several match, the best-scoring one for this clip wins). Downloads
    the track from Drive when it is indexed but not on disk. None when
    nothing matches."""
    from . import music as music_mod
    if os.path.isfile(music):
        return _music_track_for_file(music, target, ".")
    index = music_mod.load_index(lib_dir)
    if not index or not index.get("tracks"):
        return None
    key = music.strip().lower()
    cands = [t for t in index["tracks"]
             if t.get("file", "").lower() == key
             or t.get("name", "").lower() == key]
    if not cands:
        cands = [t for t in index["tracks"]
                 if key in t.get("name", "").lower()]
    if not cands:
        return None
    if len(cands) > 1:
        pick = sorted(cands,
                      key=lambda t: music_mod.score_track(t, clip)[0])[-1]
    else:
        pick = cands[0]
    path = os.path.join(lib_dir, pick["file"])
    if not os.path.isfile(path):
        if pick.get("drive_id"):
            try:
                music_mod.download_track(pick["drive_id"], path)
            except Exception:  # noqa: BLE001
                return None
        else:
            return None
    return {"path": path, "file": pick["file"],
            "gain_db": round(target - float(
                pick.get("bed_rms_db", pick["rms_db"])), 1),
            "bed_start_s": float(pick.get("bed_start_s", 0.0) or 0.0),
            "name": pick["name"],
            "description": pick.get("description", ""),
            "score": pick.get("score"),
            "why": "chosen by name"}


def _music_track_for_file(path: str, target_dbfs: float,
                         work_dir: str) -> dict | None:
    """Gain for an explicit track file, from a quick on-the-fly analysis."""
    from . import music as music_mod
    import tempfile
    try:
        with tempfile.TemporaryDirectory(prefix="clipfinish-music-") as td:
            feat = music_mod.analyze_track(path, td)
    except Exception:  # noqa: BLE001
        return {"path": path, "gain_db": -13.0,
                "name": os.path.basename(path), "description": "",
                "score": None, "why": "explicit track, level estimated"}
    return {"path": path,
            "gain_db": round(target_dbfs - feat.get(
                "bed_rms_db", feat["rms_db"]), 1),
            "bed_start_s": float(feat.get("bed_start_s", 0.0) or 0.0),
            "name": os.path.basename(path),
            "description": music_mod.describe_track(
                feat, os.path.basename(path),
                music_mod._tags_for(path))[0],
            "score": None, "why": "explicit track"}


def run_pipeline(inp: str, out_dir: str, styles: dict, config: dict,
                 bus: EventBus | None = None,
                 type_override: str = "auto", title: str = "",
                 credit: str = "", llm_mode: str | None = None,
                 layout: str = "frame", engine: str = "ffmpeg",
                 dry_run: bool = False, sfx_dir: str = "",
                 work_dir: str | None = None,
                 features_enabled: bool = True,
                 hook_enabled: bool = True,
                 music: str = "auto", music_dir: str | None = None,
                 on_music_pick=None, music_gate=None) -> dict:
    """Full pipeline. Returns the report dict. Raises SystemExit-style
    errors as (exit_code, message) via PipelineError.
    `music_gate` (server only) is called with the auto-picked track and
    the analysis after the pick and before the plan/render: it waits
    for the user's Approve / "Try another" decision and returns the
    track to render with. Only used when music == "auto" (an explicit
    track is the user's own choice — no approval needed). The CLI
    passes no gate and renders with the pick straight away."""
    bus = bus or EventBus()
    t_start = time.time()
    timings: dict[str, float] = {}
    warnings: list[str] = []
    report: dict = {"input": os.path.basename(inp), "warnings": warnings,
                    "timings_s": timings}
    stem = os.path.splitext(os.path.basename(inp))[0]
    os.makedirs(out_dir, exist_ok=True)
    frames_dir = os.path.join(out_dir, stem + ".frames")
    events_path = os.path.join(out_dir, stem + ".events.ndjson")
    bus._ndjson_path = events_path
    # one file per run: truncate stale events from earlier runs of this clip
    try:
        open(events_path, "w").close()
    except OSError:
        pass

    # ---- validation ----
    ver = ffmpeg_version()
    if ver is None or ver[0] < 6:
        raise PipelineError(EXIT_INPUT, "ffmpeg 6+ is required and was not found")
    if not os.path.isfile(inp):
        raise PipelineError(EXIT_INPUT, f"file not found: {inp}")
    try:
        info = ffprobe(inp)
    except ProbeError as e:
        raise PipelineError(EXIT_INPUT, str(e))
    lim = styles["limits"]
    if info["duration_s"] < lim["min_duration_s"]:
        raise PipelineError(EXIT_INPUT,
                            f"clip is {info['duration_s']:.1f}s, under the "
                            f"{lim['min_duration_s']}s minimum")
    if info["duration_s"] > lim["max_duration_s"]:
        raise PipelineError(EXIT_INPUT,
                            f"clip is {info['duration_s']:.1f}s, over the "
                            f"{lim['max_duration_s']}s maximum")
    free = shutil.disk_usage(out_dir).free
    if free < lim["min_disk_multiple"] * os.path.getsize(inp):
        raise PipelineError(EXIT_INPUT, "less than 3x input size free on disk")
    if abs(info["width"] / max(1, info["height"]) - 9 / 16) > 0.01:
        warnings.append(
            f"not 9:16 ({info['width']}x{info['height']}): center-cropped "
            f"to 9:16 biased toward face position")
    if not info["has_audio"]:
        warnings.append("no audio track: sfx and loudnorm skipped")

    # ---- probe ----
    t0 = time.time()
    bus.emit("probe", "running", "probing clip")
    frames = sample_frames(inp, frames_dir, bus=bus)
    bus.emit("probe", "done",
             f"{info['duration_s']:.1f}s {info['width']}x{info['height']} "
             f"{info['fps']:.0f}fps",
             progress=1.0,
             data={"duration_s": info["duration_s"], "width": info["width"],
                   "height": info["height"], "fps": info["fps"]})
    timings["probe"] = round(time.time() - t0, 2)

    # ---- analyze ----
    t0 = time.time()
    bus.emit("analyze", "running", "analyzing")
    analysis = analyze(inp, styles, bus)
    timings["analyze"] = round(time.time() - t0, 2)

    # ---- transcribe (the hook/story beats need speech timings) ----
    t0 = time.time()
    transcript = None
    story = None
    # The transcript exists only for the hook/story beats — the bed and
    # clicks don't use it. So transcribe runs when the hook is on,
    # whether or not the other features are on; when the hook is off
    # the plain render skips this slow step entirely.
    if hook_enabled and info["has_audio"]:
        bus.emit("transcribe", "running", "transcribing speech")
        try:
            from .transcribe import (extract_wav, transcribe,
                                     transcript_text, TranscribeUnavailable,
                                     TranscribeError)
            wd = work_dir or config.get("paths", {}).get("work_dir", "./work")
            os.makedirs(wd, exist_ok=True)
            wav_path = os.path.join(wd, stem + "-16k.wav")
            extract_wav(inp, wav_path)
            try:
                transcript = transcribe(wav_path)
            finally:
                try:
                    os.remove(wav_path)
                except OSError:
                    pass
            bus.emit("transcribe", "done",
                     f"{len(transcript['segments'])} lines", progress=1.0)
        except TranscribeUnavailable as e:
            warnings.append(f"transcription unavailable: {e}")
            bus.emit("transcribe", "skipped", str(e)[:120], progress=1.0)
        except TranscribeError as e:
            warnings.append(f"transcription failed: {e}")
            bus.emit("transcribe", "error", str(e)[:120], progress=1.0)
    timings["transcribe"] = round(time.time() - t0, 2)

    # ---- classify ----
    t0 = time.time()
    bus.emit("classify", "running", "scoring types")
    decision = decide(analysis, styles)
    if type_override != "auto":
        decision = {"type": type_override, "confidence": 1.0,
                    "confident": True, "source": "override",
                    "rule_scores": decision["rule_scores"]}
    bus.emit("classify", "done",
             f"{decision['type']} ({decision['confidence']:.2f})",
             progress=1.0,
             data={"type": decision["type"],
                   "confidence": decision["confidence"],
                   "rule_scores": decision["rule_scores"],
                   "confident": decision["confident"]})
    timings["classify"] = round(time.time() - t0, 2)

    # ---- llm ----
    t0 = time.time()
    mode = llm_mode if llm_mode is not None else config.get("llm", {}).get("mode", "auto")
    llm_answer = None
    llm_used = False
    if type_override == "auto" and mode != "off":
        need = (mode == "always") or (not decision["confident"])
        if need:
            key = get_api_key(config)
            llm_cfg = config.get("llm", {})
            if not llm_cfg.get("base_url") or not llm_cfg.get("model") or not key:
                bus.emit("llm", "skipped", "no api configured", progress=1.0,
                         data={"reason": "no api"})
            else:
                bus.emit("llm", "running", "asking LLM")
                try:
                    llm_answer = call_llm(analysis, decision["rule_scores"],
                                          frames, llm_cfg, key)
                    llm_used = True
                    bus.emit("llm", "done",
                             f"LLM: {llm_answer['type']} "
                             f"({llm_answer['confidence']:.2f})",
                             progress=1.0, data=llm_answer)
                except LLMError as e:
                    warnings.append(f"LLM check failed: {e}")
                    bus.emit("llm", "error", str(e), progress=1.0,
                             data={"error": str(e)})
        else:
            bus.emit("llm", "skipped", "rules confident", progress=1.0,
                     data={"reason": "rules confident"})
    else:
        bus.emit("llm", "skipped",
                 "off" if mode == "off" else "override", progress=1.0,
                 data={"reason": mode if mode == "off" else "override"})
    if llm_answer is not None:
        decision = merge(decision, llm_answer, mode)
    timings["llm"] = round(time.time() - t0, 2)

    # ---- story beats (hook thought lines + payoff/closing times) ----
    if transcript and transcript.get("segments"):
        from .llm import call_story_beats, heuristic_story_beats
        from .transcribe import transcript_text
        hook_max_s = float(styles.get("features", {})
                           .get("hook_max_freeze_at_s", 2.5))
        # heuristic first: it picks the hook segment, so the photo sent
        # to the LLM is the ACTUAL freeze frame (the speaker at the hook
        # moment) — the sampled classify frames showed a different
        # speaker and the LLM labelled a woman "In His Mind" (2026-11-24)
        heur = heuristic_story_beats(transcript["segments"],
                                     analysis["duration_s"], hook_max_s)
        try:
            llm_cfg = config.get("llm", {})
            skey = get_api_key(config)
            if llm_cfg.get("base_url") and llm_cfg.get("model") and skey:
                hook_frame = None
                try:
                    from .render import _extract_freeze_frame
                    wd = work_dir or config.get("paths", {}).get(
                        "work_dir", "./work")
                    os.makedirs(wd, exist_ok=True)
                    segs = transcript["segments"]
                    hi = max(0, min(heur.get("hook_segment", 0), len(segs) - 1))
                    ft = min(float(segs[hi]["end"]), hook_max_s)
                    hook_frame = os.path.join(wd, stem + "-hook.jpg")
                    _extract_freeze_frame(inp, ft, hook_frame)
                    story = call_story_beats(
                        transcript_text(transcript), analysis["duration_s"],
                        llm_cfg, skey, frame_paths=[hook_frame],
                        segments=transcript["segments"],
                        hook_max_s=hook_max_s)
                finally:
                    if hook_frame:
                        try:
                            os.remove(hook_frame)
                        except OSError:
                            pass
            else:
                story = heur
        except LLMError as e:
            warnings.append(f"story beats fell back to heuristics: {e}")
            story = heur
        report["transcript"] = transcript["segments"]
        report["story"] = story

    # ---- music bed (library track, else the built-in pad) ----
    music_track = None
    if features_enabled and info["has_audio"]:
        music_track = _pick_music_track(
            analysis, styles, config, music, music_dir,
            work_dir or config.get("paths", {}).get("work_dir", "./work"),
            warnings, report, bus, on_pick=on_music_pick)
        if (music_track is not None and music_gate is not None
                and music == "auto"):
            # server UI: pause here for the user's Approve / "Try
            # another" decision; the gate returns the track to render
            # with (possibly a different one, if he rejected the pick).
            music_track = music_gate(music_track, analysis)
            report["music_pick"] = music_track

    # ---- plan ----
    t0 = time.time()
    bus.emit("plan", "running", "building plan")
    profile = decision["type"] if decision["type"] in ("podcast", "reaction", "gaming") else "other"
    font_path = find_font(config.get("paths", {}).get("font_path", ""))
    if (title or credit) and profile in ("podcast", "reaction", "gaming", "other") and not font_path:
        raise PipelineError(EXIT_INPUT,
                            "no font found but a title/credit was set")
    try:
        plan, plan_warnings = build_plan(
            analysis, profile, styles, title=title, credit=credit,
            layout=layout, sfx_dir=sfx_dir or config.get("paths", {}).get("sfx_dir", ""),
            engine=engine, transcript=transcript, story=story,
            features_enabled=features_enabled, hook_enabled=hook_enabled,
            music_track=music_track,
            font_path=font_path)
    except PlanError as e:
        raise PipelineError(EXIT_INPUT, f"plan failed: {e}")
    warnings.extend(plan_warnings)
    bus.emit("plan", "done", f"profile {profile}, {len(plan['edits'])} edits",
             progress=1.0, data={"profile": profile, "edits": plan["edits"]})
    timings["plan"] = round(time.time() - t0, 2)

    # ---- write analysis + plan ----
    out_stem = _unique_stem(out_dir, stem)
    analysis_path = os.path.join(out_dir, out_stem + ".analysis.json")
    plan_path = os.path.join(out_dir, out_stem + ".plan.json")
    with open(analysis_path, "w", encoding="utf-8") as f:
        json.dump(analysis, f, indent=2)
    if dry_run:
        with open(plan_path, "w", encoding="utf-8") as f:
            json.dump(plan, f, indent=2)
        report.update({
            "duration_s": analysis["duration_s"],
            "detected": decision,
            "profile": profile,
            "edits": plan["edits"],
            "output": None,
            "timings_s": timings,
        })
        bus.emit("job", "done", "dry run complete", progress=1.0)
        _write_report(out_dir, out_stem, report)
        return report

    # ---- render ----
    t0 = time.time()
    bus.emit("render", "running", "rendering")
    out_name = out_stem + ".finished.mp4"
    out_part = os.path.join(out_dir, out_name + ".part")
    final_path = os.path.join(out_dir, out_name)
    try:
        rendered = render(inp, plan, out_part, styles, font_path, bus)
    except RenderError as e:
        if os.path.exists(out_part):
            os.remove(out_part)
        bus.emit("render", "error", str(e)[:300])
        bus.emit("job", "error", str(e)[:300])
        raise PipelineError(e.exit_code, str(e))
    plan["ffmpeg_args"] = rendered["ffmpeg_args"]
    with open(plan_path, "w", encoding="utf-8") as f:
        json.dump(plan, f, indent=2)
    timings["render"] = round(time.time() - t0, 2)

    # ---- verify ----
    # output duration is the plan duration (input + hook hold, if any)
    expect = (styles["layout"]["out_w"], styles["layout"]["out_h"]) \
        if profile != "podcast" else (info["width"], info["height"])
    info_out = dict(info)
    info_out["duration_s"] = plan["duration_s"]
    fails = verify_and_fix(out_part, info_out, styles, expect, bus)
    if fails:
        os.remove(out_part)
        msg = "output verification failed: " + "; ".join(fails)
        bus.emit("job", "error", msg)
        raise PipelineError(EXIT_VERIFY, msg)
    os.replace(out_part, final_path)
    bus.emit("render", "done", f"wrote {out_name}", progress=1.0,
             data={"file": out_name})

    # loudness of output for the report
    out_lufs = None
    try:
        out_info = ffprobe(final_path)
        if out_info["has_audio"]:
            out_lufs = round(measure_loudnorm(final_path)["input_i"], 2)
    except Exception:
        pass

    # contact sheet
    sheet = contact_sheet(frames_dir,
                          os.path.join(out_dir, out_stem + ".contact.jpg"))

    report.update({
        "duration_s": plan["duration_s"],
        "input_duration_s": analysis["duration_s"],
        "detected": decision,
        "profile": profile,
        "edits": plan["edits"],
        "output": {"file": out_name, "width": expect[0], "height": expect[1],
                   "fps": 30, "lufs": out_lufs},
        "timings_s": timings,
        "total_s": round(time.time() - t_start, 2),
        "contact_sheet": os.path.basename(sheet) if sheet else None,
    })
    _write_report(out_dir, out_stem, report)
    bus.emit("job", "done", f"finished {out_name}", progress=1.0,
             data={"file": out_name})
    return report


def _write_report(out_dir: str, stem: str, report: dict) -> str:
    p = os.path.join(out_dir, stem + ".report.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    return p


class PipelineError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _iter_inputs(target: str) -> list[str]:
    if os.path.isdir(target):
        exts = (".mp4", ".mov", ".mkv")
        return sorted(os.path.join(target, f) for f in os.listdir(target)
                      if f.lower().endswith(exts))
    return [target]


def cmd_run(args) -> int:
    styles = load_styles()
    config = load_config(args.config) if args.config else load_config()
    out_dir = args.out or config.get("paths", {}).get("out_dir") or "./finished"
    out_dir = os.path.abspath(os.path.expanduser(out_dir))
    inputs = _iter_inputs(args.input)
    if not inputs:
        print(f"error: no clips found in {args.input}", file=sys.stderr)
        return EXIT_INPUT
    rows = []
    code = EXIT_OK
    for inp in inputs:
        bus = EventBus()
        try:
            rep = run_pipeline(
                inp, out_dir, styles, config, bus,
                type_override=args.type, title=args.title or "",
                credit=args.credit or "", llm_mode=args.llm,
                layout=args.layout, engine=args.engine,
                dry_run=args.dry_run, music=args.music,
                music_dir=args.music_dir,
                features_enabled=not args.no_features,
                hook_enabled=not args.no_hook)
            for ev in bus.all():
                print(f"[{ev['stage']}/{ev['status']}] {ev['msg']}")
            det = rep["detected"]
            rows.append((os.path.basename(inp), det["type"],
                         f"{det['confidence']:.2f}",
                         (rep["output"] or {}).get("file", "-")))
        except PipelineError as e:
            print(f"error: {e.message}", file=sys.stderr)
            rows.append((os.path.basename(inp), "ERROR", "", e.message))
            code = e.code
    if len(inputs) > 1:
        print("\nclip | type | confidence | output")
        for r in rows:
            print(" | ".join(r))
    return code


def cmd_analyze(args) -> int:
    styles = load_styles()
    out_dir = args.out or "./finished"
    os.makedirs(out_dir, exist_ok=True)
    try:
        info = ffprobe(args.input)
    except ProbeError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_INPUT
    analysis = analyze(args.input, styles)
    stem = os.path.splitext(os.path.basename(args.input))[0]
    p = os.path.join(out_dir, stem + ".analysis.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(analysis, f, indent=2)
    print(p)
    print(json.dumps({k: analysis[k] for k in
                      ("duration_s", "cuts_per_10s", "face_presence",
                       "face_area_mean", "motion_mean", "inset_window",
                       "static_area_pct", "facecam_corner", "speech_ratio",
                       "saturation_mean", "lufs_integrated")}, indent=2))
    return EXIT_OK


def cmd_render(args) -> int:
    styles = load_styles()
    config = load_config()
    with open(args.plan, encoding="utf-8") as f:
        plan = json.load(f)
    inp = args.input or plan.get("input")
    if not inp or not os.path.isfile(inp):
        print("error: render needs --input or an existing plan input path",
              file=sys.stderr)
        return EXIT_INPUT
    out_dir = args.out or "./finished"
    os.makedirs(out_dir, exist_ok=True)
    stem = os.path.splitext(os.path.basename(inp))[0]
    out_stem = _unique_stem(out_dir, stem)
    out_part = os.path.join(out_dir, out_stem + ".finished.mp4.part")
    font_path = find_font(config.get("paths", {}).get("font_path", ""))
    bus = EventBus()
    try:
        rendered = render(inp, plan, out_part, styles, font_path, bus)
    except RenderError as e:
        if os.path.exists(out_part):
            os.remove(out_part)
        print(f"error: {e}", file=sys.stderr)
        return e.exit_code
    plan["ffmpeg_args"] = rendered["ffmpeg_args"]
    with open(os.path.join(out_dir, out_stem + ".plan.json"), "w") as f:
        json.dump(plan, f, indent=2)
    info = ffprobe(inp)
    expect = (styles["layout"]["out_w"], styles["layout"]["out_h"]) \
        if plan["profile"] != "podcast" else (info["width"], info["height"])
    fails = verify_and_fix(out_part, info, styles, expect, bus)
    if fails:
        os.remove(out_part)
        print("error: verification failed: " + "; ".join(fails), file=sys.stderr)
        return EXIT_VERIFY
    os.replace(out_part, os.path.join(out_dir, out_stem + ".finished.mp4"))
    print(os.path.join(out_dir, out_stem + ".finished.mp4"))
    return EXIT_OK


def cmd_check(args) -> int:
    ok = True

    def line(name, good, detail=""):
        nonlocal ok
        print(f"{'OK  ' if good else 'FAIL'} {name} {detail}")
        ok = ok and good

    ver = ffmpeg_version()
    line("ffmpeg", bool(ver) and ver[0] >= 6,
         ".".join(map(str, ver)) if ver else "not found")
    try:
        import cv2 as _cv2
        import numpy as _np
        line("opencv", True, _cv2.__version__)
        line("numpy", True, _np.__version__)
    except ImportError as e:
        line("opencv/numpy", False, str(e))
    font = find_font()
    line("font", bool(font), font or "none found (Poppins Bold or DejaVu Sans Bold)")
    # emoji titles need Pillow + the bundled Noto Color Emoji font; a
    # missing one used to render a tofu box with no explanation
    ok_e, why_e = _emoji_ready(font)
    line("emoji titles", ok_e,
         "Pillow + Noto Color Emoji ready" if ok_e else why_e)
    # Transcription (faster-whisper) is REQUIRED for the reference-style
    # finish: without it there is no transcript, so no hook freeze and
    # no LLM story text — the clip comes out with no hook at all and
    # the user gets no error, just a silent downgrade (Osman, 2026-11-25:
    # his PC had no faster-whisper, so his output had no hook). Report
    # it here so a missing install is impossible to miss.
    try:
        import faster_whisper as _fw  # noqa: F401
        line("transcribe", True,
             "faster-whisper ready (hook freeze + LLM story work)")
    except ImportError:
        line("transcribe", False,
             "faster-whisper NOT installed — hook freeze and LLM story "
             "will NOT work. Install it: "
             ".venv\\Scripts\\python.exe -m pip install \"clipfinish[transcribe]\" "
             "(Windows) or .venv/bin/python -m pip install "
             "\"clipfinish[transcribe]\" (Mac/Linux)")
    work = load_config().get("paths", {}).get("work_dir", "./work")
    try:
        os.makedirs(work, exist_ok=True)
        line("work folder", True, os.path.abspath(work))
    except OSError as e:
        line("work folder", False, str(e))
    config = load_config()
    key = get_api_key(config)
    llm_cfg = config.get("llm", {})
    if llm_cfg.get("base_url") and llm_cfg.get("model") and key:
        line("llm configured", True, f"{llm_cfg['base_url']} / {llm_cfg['model']}")
    else:
        print("SKIP llm: not configured (off by default)")
    print("OK" if ok else "FAIL")
    return EXIT_OK if ok else EXIT_INPUT


def cmd_music_index(args) -> int:
    from . import music as music_mod
    config = load_config(args.config) if args.config else load_config()
    lib_dir = os.path.abspath(os.path.expanduser(
        args.dir or default_music_dir(config)))
    if not os.path.isdir(lib_dir):
        print(f"error: no library folder at {lib_dir}", file=sys.stderr)
        return EXIT_INPUT
    index = music_mod.build_index(lib_dir, gdown_log=args.log)
    print(f"indexed {index['count']} tracks -> "
          f"{os.path.join(lib_dir, 'index.json')}")
    for s in index.get("skipped", [])[:10]:
        print(f"  skipped {s['file']}: {s['error']}")
    return EXIT_OK


def cmd_music_list(args) -> int:
    from . import music as music_mod
    config = load_config(args.config) if args.config else load_config()
    lib_dir = os.path.abspath(os.path.expanduser(
        args.dir or default_music_dir(config)))
    index = music_mod.load_index(lib_dir)
    if not index:
        print("no index yet — run `clipfinish music index` first",
              file=sys.stderr)
        return EXIT_INPUT
    for t in index["tracks"]:
        print(f"{t['name']} | {t.get('description', '')}")
    return EXIT_OK


def cmd_music_download(args) -> int:
    """Fetch every indexed track (by Drive id) into the library folder.
    Skips tracks already on disk."""
    from . import music as music_mod
    config = load_config(args.config) if args.config else load_config()
    lib_dir = os.path.abspath(os.path.expanduser(
        args.dir or default_music_dir(config)))
    index = music_mod.load_index(lib_dir)
    if not index:
        print("no index yet — the zip ships index.json; if it is missing, "
              "ask for a fresh one", file=sys.stderr)
        return EXIT_INPUT
    done = skipped = failed = 0
    for t in index["tracks"]:
        path = os.path.join(lib_dir, t["file"])
        if os.path.isfile(path) and os.path.getsize(path) > 0:
            skipped += 1
            continue
        if not t.get("drive_id"):
            print(f"  no Drive id for {t['name']}, skipping")
            failed += 1
            continue
        try:
            music_mod.download_track(t["drive_id"], path)
            done += 1
            print(f"  downloaded {t['name']}")
        except Exception as e:  # noqa: BLE001
            print(f"  failed {t['name']}: {e}")
            failed += 1
    print(f"downloaded {done}, already there {skipped}, failed {failed}")
    return EXIT_OK if failed == 0 else EXIT_INPUT


def cmd_ui(args) -> int:
    from .server import serve
    ver = ffmpeg_version()
    if ver is None or ver[0] < 6:
        print("error: ffmpeg 6+ is required", file=sys.stderr)
        return EXIT_INPUT
    return serve(args)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="clipfinish",
                                description="Auto-detect and final-edit tool")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("--config", default=None, help="path to clipfinish.toml")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="full pipeline")
    r.add_argument("input", help="clip file or folder")
    r.add_argument("--type", default="auto",
                   choices=["auto", "podcast", "reaction", "gaming"])
    r.add_argument("--title", default="")
    r.add_argument("--credit", default="")
    r.add_argument("--llm", default=None, choices=["off", "auto", "always"])
    r.add_argument("--layout", default="frame", choices=["frame", "window"])
    r.add_argument("--engine", default="ffmpeg", choices=["ffmpeg", "hyperframes"])
    r.add_argument("--out", default=None)
    r.add_argument("--dry-run", action="store_true")
    r.add_argument("--no-features", action="store_true",
                   help="disable the reference-style finish "
                        "(hook, clicks, bed, payoff, closing)")
    r.add_argument("--no-hook", action="store_true",
                   help="disable the freeze-frame hook only: no freeze, "
                        "no hook text, no circle — the video renders "
                        "plainly. The other reference features (music "
                        "bed, clicks) still apply unless --no-features.")
    r.add_argument("--music", default="auto",
                   help="music bed: auto (pick from the library), off "
                        "(built-in pad), a path to a track file, or a "
                        "library track name (exact or part of the name)")
    r.add_argument("--music-dir", default=None,
                   help="music library folder (default: music_library/)")
    r.set_defaults(func=cmd_run)

    a = sub.add_parser("analyze", help="write analysis.json only")
    a.add_argument("input")
    a.add_argument("--out", default=None)
    a.set_defaults(func=cmd_analyze)

    rr = sub.add_parser("render", help="render from an existing plan.json")
    rr.add_argument("plan")
    rr.add_argument("--input", default=None)
    rr.add_argument("--out", default=None)
    rr.set_defaults(func=cmd_render)

    u = sub.add_parser("ui", help="start the local web UI")
    u.add_argument("--port", type=int, default=None)
    u.add_argument("--no-browser", action="store_true")
    u.set_defaults(func=cmd_ui)

    c = sub.add_parser("check", help="environment checks")
    c.set_defaults(func=cmd_check)

    m = sub.add_parser("music", help="background-music library")
    ms = m.add_subparsers(dest="music_cmd", required=True)
    mi = ms.add_parser("index", help="describe every track and build index.json")
    mi.add_argument("--dir", default=None,
                    help="library folder (default: music_library/)")
    mi.add_argument("--log", default=None,
                    help="gdown log to read Drive file ids from")
    mi.set_defaults(func=cmd_music_index)
    ml = ms.add_parser("list", help="list indexed tracks and descriptions")
    ml.add_argument("--dir", default=None)
    ml.set_defaults(func=cmd_music_list)
    md = ms.add_parser("download", help="download every indexed track from Drive")
    md.add_argument("--dir", default=None)
    md.set_defaults(func=cmd_music_download)

    args = p.parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        print("cancelled", file=sys.stderr)
        return EXIT_CANCEL


if __name__ == "__main__":
    sys.exit(main())
