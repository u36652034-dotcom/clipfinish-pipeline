"""analyze.py — measure a clip into analysis.json (PRD section 5).

One ffmpeg pass for cuts/audio, one OpenCV pass over small sampled frames.
Never decodes the full video in Python.
"""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import wave

import cv2
import numpy as np

from .probe import ffprobe

SCENE_RE = re.compile(r"n:\s*(\d+).*?pts_time:([0-9.]+).*?mean.*?(?:scene_score:\s*([0-9.]+)|lavfi\.scene_score=([0-9.]+))")
SHOWINFO_RE = re.compile(r"pts_time:([0-9.]+)")


def _run(cmd, timeout=300):
    return subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout,
                          stdin=subprocess.DEVNULL)


def _single_pass(path: str, a: dict, info: dict, bus=None):
    """One ffmpeg invocation does everything that needs a full decode:
    scene cuts, silence, loudnorm measurement, 4 fps small frames (stdout
    rawvideo pipe) and a 16 kHz mono wav for peak RMS. Returns
    (stderr_text, wav_path, frames_iter)."""
    w_small = a["frame_width_px"]
    h_small = max(2, int(round(info["height"] * w_small / max(1, info["width"]))))
    if h_small % 2:
        h_small += 1
    wav_path = path + ".clipfinish-peaks.wav"
    fc = []
    if info["has_audio"]:
        fc = [
            "[0:v]split=2[vscene][vframes]",
            f"[vscene]select='gt(scene,{a['scene_threshold']})+eq(n\\,0)',showinfo[vnull]",
            f"[vframes]fps={a['sample_fps']},scale={w_small}:{h_small}[vraw]",
            "[0:a]asplit=3[asil][aloud][apeak]",
            f"[asil]silencedetect=noise={a['silence_db']}dB:d={a['silence_min_s']}[anull]",
            "[aloud]loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json[anull2]",
            "[apeak]aresample=16000,pan=mono|c0=c0[apeakout]",
        ]
        outputs = [
            "-map", "[vraw]", "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1",
            "-map", "[vnull]", "-f", "null", "-",
            "-map", "[anull]", "-f", "null", "-",
            "-map", "[anull2]", "-f", "null", "-",
            "-map", "[apeakout]", "-ac", "1", "-ar", "16000", "-f", "wav", wav_path,
        ]
    else:
        fc = [
            "[0:v]split=2[vscene][vframes]",
            f"[vscene]select='gt(scene,{a['scene_threshold']})+eq(n\\,0)',showinfo[vnull]",
            f"[vframes]fps={a['sample_fps']},scale={w_small}:{h_small}[vraw]",
        ]
        outputs = [
            "-map", "[vraw]", "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1",
            "-map", "[vnull]", "-f", "null", "-",
        ]
    cmd = ["ffmpeg", "-y", "-v", "info", "-i", path,
           "-filter_complex", ";".join(fc)] + outputs
    err_path = path + ".clipfinish-err.log"
    frame_bytes = w_small * h_small * 3
    frames = []
    with open(err_path, "w") as errf:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errf,
                                stdin=subprocess.DEVNULL)
        while True:
            buf = proc.stdout.read(frame_bytes) if proc.stdout else b""
            if len(buf) < frame_bytes:
                break
            frames.append(np.frombuffer(buf, dtype=np.uint8)
                          .reshape(h_small, w_small, 3).copy())
            if bus and len(frames) % 5 == 0:
                bus.emit("analyze", "running", f"frames {len(frames)}",
                         progress=min(0.85, 0.1 + 0.7 * len(frames) /
                                      max(1, int(info["duration_s"] * a["sample_fps"]))))
        proc.wait()
    with open(err_path, errors="replace") as f:
        stderr = f.read()
    try:
        os.remove(err_path)
    except OSError:
        pass
    if proc.returncode != 0:
        raise ValueError(f"analysis ffmpeg pass failed: {stderr[-500:]}")
    return stderr, wav_path if info["has_audio"] else None, frames, (w_small, h_small)


def _parse_silence(stderr: str) -> list[dict]:
    starts, ends = [], []
    for line in stderr.splitlines():
        m = re.search(r"silence_start:\s*([0-9.]+)", line)
        if m:
            starts.append(float(m.group(1)))
        m = re.search(r"silence_end:\s*([0-9.]+)", line)
        if m:
            ends.append(float(m.group(1)))
    segs = []
    for i, s in enumerate(starts):
        e = ends[i] if i < len(ends) else None
        if e is not None and e > s:
            segs.append({"start": round(s, 3), "end": round(e, 3)})
    return segs


def _parse_loudnorm(stderr: str) -> dict:
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr, re.S)
    if m:
        try:
            d = json.loads(m.group(0))
            return {
                "lufs_integrated": float(d.get("input_i", -70.0)),
                "lra": float(d.get("input_lra", 0.0)),
                "true_peak_db": float(d.get("input_tp", -70.0)),
            }
        except (ValueError, TypeError):
            pass
    return {"lufs_integrated": -70.0, "lra": 0.0, "true_peak_db": -70.0}


def _peaks_from_wav(wav_path: str, window_s: float, count: int,
                    min_gap_s: float) -> tuple[list[dict], float, list[float]]:
    """RMS per window from the decoded mono 16 kHz wav; top peaks.
    Also returns the fine 0.1 s RMS curve (dBFS) for cut-gap checks."""
    if not wav_path or not os.path.isfile(wav_path):
        return [], -70.0, []
    try:
        with wave.open(wav_path, "rb") as w:
            n = w.getnframes()
            raw = w.readframes(n)
        x = np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32768.0
        if x.size == 0:
            return [], -70.0, []
        sr = 16000

        def _rms_curve(win_s: float) -> list[float]:
            win = max(1, int(win_s * sr))
            nwin = max(1, x.size // win)
            out = []
            for i in range(nwin):
                seg = x[i * win:(i + 1) * win]
                rms = float(np.sqrt(np.mean(seg ** 2))) if seg.size else 0.0
                out.append(20 * math.log10(rms) if rms > 1e-6 else -70.0)
            return out

        rms_db = _rms_curve(window_s)
        fine_db = _rms_curve(0.1)
        median = float(np.median(rms_db)) if rms_db else -70.0
        order = sorted(range(len(rms_db)), key=lambda i: rms_db[i], reverse=True)
        peaks = []
        for i in order:
            t = round((i + 0.5) * window_s, 3)
            if all(abs(t - p["time"]) >= min_gap_s for p in peaks):
                peaks.append({"time": t, "rms_db": round(rms_db[i], 2)})
            if len(peaks) >= count:
                break
        return sorted(peaks, key=lambda p: p["time"]), median, fine_db
    except (wave.Error, OSError, ValueError):
        return [], -70.0, []


def analyze(path: str, styles: dict, bus=None) -> dict:
    """Full analysis. `styles` is the parsed styles.toml dict."""
    a = styles["analyze"]
    lim = styles["limits"]
    info = ffprobe(path)
    dur = info["duration_s"]
    if dur <= 0:
        raise ValueError("could not determine clip duration")

    if bus:
        bus.emit("analyze", "running", "single decode pass", progress=0.05)

    stderr, wav_path, frames_bgr, _size = _single_pass(path, a, info, bus)

    # parse scene cuts + silence + loudness from the single stderr log
    scene_cuts = []
    for line in stderr.splitlines():
        if "showinfo" in line and "pts_time" in line:
            m = SHOWINFO_RE.search(line)
            if m:
                t = float(m.group(1))
                if t > 0.3:
                    scene_cuts.append(round(t, 3))
    scene_cuts = sorted(set(scene_cuts))
    silence = _parse_silence(stderr)
    loud = _parse_loudnorm(stderr) if info["has_audio"] else {
        "lufs_integrated": -70.0, "lra": 0.0, "true_peak_db": -70.0}
    peaks, median_rms, fine_db = _peaks_from_wav(
        wav_path, a["peak_window_s"], a["peak_count"], a["peak_min_gap_s"]) \
        if wav_path else ([], -70.0, [])
    if wav_path:
        try:
            os.remove(wav_path)
        except OSError:
            pass

    # --- OpenCV pass over the sampled frames ---
    cascade = cv2.CascadeClassifier(
        os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml"))
    frames_gray, frames_hsv = [], []
    faces = []  # per sampled frame: list of (x,y,w,h) in fractions
    for fi, frame in enumerate(frames_bgr):
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        frames_gray.append(gray)
        frames_hsv.append(hsv)
        # face detection on the 160 px downscale (see styles.toml note)
        fw = a["face_width_px"]
        small_gray = cv2.resize(gray, (fw, int(gray.shape[0] * fw / gray.shape[1])))
        found = cascade.detectMultiScale(
            small_gray, scaleFactor=a["haar_scale_factor"],
            minNeighbors=a["haar_min_neighbors"],
            minSize=(a["haar_min_size_face_px"], a["haar_min_size_face_px"]))
        h, w = gray.shape
        faces.append([(float(x) / fw, float(y) / small_gray.shape[0],
                       float(fw_) / fw, float(fh) / small_gray.shape[0])
                      for (x, y, fw_, fh) in found])
        if bus and fi % 5 == 0:
            bus.emit("analyze", "running", f"faces {fi + 1}/{len(frames_bgr)}",
                     progress=min(0.9, 0.85 + 0.1 * (fi + 1) /
                                  max(1, len(frames_bgr))))
    n = len(frames_gray)
    if n == 0:
        raise ValueError("no frames could be read")

    # frame-difference spikes (cut finder #2)
    diffs = []
    for i in range(1, n):
        d = float(np.mean(cv2.absdiff(frames_gray[i], frames_gray[i - 1])))
        diffs.append(d)
    median_diff = float(np.median(diffs)) if diffs else 0.0
    dt = dur / max(1, n)
    spike_cuts = []
    for i, d in enumerate(diffs):
        if median_diff > 0 and d > a["diff_spike_multiple"] * median_diff:
            t = round((i + 1) * dt, 3)
            if t >= 0.5:  # ignore fade-in / first-frame artifacts
                spike_cuts.append(t)
    all_cuts = sorted(set(scene_cuts + spike_cuts))
    merged: list[float] = []
    for t in all_cuts:
        if merged and t - merged[-1] < a["cut_merge_s"]:
            continue
        merged.append(t)
    # per-cut gap loudness (0.1 s RMS curve): the quietest 0.1 s window in
    # the 0.3 s before the cut — a click only lands in a near-silent gap.
    cut_gaps = []
    for t in merged:
        lo = max(0, int((t - 0.3) / 0.1))
        hi = max(lo + 1, int(t / 0.1))
        vals = fine_db[lo:hi] if fine_db else []
        cut_gaps.append({"time": t,
                         "gap_db": round(min(vals), 2) if vals else -70.0})
    shots = []
    prev = 0.0
    for t in merged + [dur]:
        shots.append({"start": round(prev, 3), "end": round(t, 3)})
        prev = t

    # motion
    motion = [d / 255.0 for d in diffs]
    motion_mean = float(np.mean(motion)) if motion else 0.0
    motion_p90 = float(np.percentile(motion, 90)) if motion else 0.0

    # faces
    frames_with_face = sum(1 for f in faces if f)
    face_presence = frames_with_face / n
    areas, centers = [], []
    face_count_max = 0
    facecam = False
    for f in faces:
        face_count_max = max(face_count_max, len(f))
        for (x, y, w, h) in f:
            areas.append(w * h)
            centers.append((x + w / 2, y + h / 2))
            if w * h < a["facecam_area_max"]:
                cx, cy = x + w / 2, y + h / 2
                if (cx < a["facecam_outer"] or cx > 1 - a["facecam_outer"]) and \
                   (cy < a["facecam_outer"] or cy > 1 - a["facecam_outer"]):
                    facecam = True
    face_area_mean = float(np.mean(areas)) if areas else 0.0
    face_center = {"x": round(float(np.mean([c[0] for c in centers])), 3),
                   "y": round(float(np.mean([c[1] for c in centers])), 3)} \
        if centers else {"x": 0.5, "y": 0.40}

    # letterbox bars: rows whose mean brightness stays under threshold
    # across the whole clip (mean over sampled frames).
    mean_gray = np.mean(np.stack(frames_gray).astype(np.float32), axis=0)
    row_mean = mean_gray.mean(axis=1)
    h_rows = row_mean.shape[0]
    top = 0
    while top < h_rows and row_mean[top] < a["bar_brightness"]:
        top += 1
    bottom = 0
    while bottom < h_rows and row_mean[h_rows - 1 - bottom] < a["bar_brightness"]:
        bottom += 1
    bar_top_pct = top / h_rows
    bar_bottom_pct = bottom / h_rows
    inset_window = (bar_top_pct + bar_bottom_pct) >= 0.30

    # static overlay area: pixels varying < delta over the whole clip
    stack = np.stack(frames_gray).astype(np.float32)
    pix_std = stack.std(axis=0)
    static_area_pct = float(np.mean(pix_std < a["static_brightness_delta"]))

    # color
    hsv_stack = np.stack(frames_hsv).astype(np.float32)
    saturation_mean = float(np.mean(hsv_stack[:, :, :, 1]) / 255.0)
    brightness_mean = float(np.mean(hsv_stack[:, :, :, 2]) / 255.0)

    # speech
    total_silence = sum(s["end"] - s["start"] for s in silence)
    speech_ratio = max(0.0, min(1.0, 1.0 - total_silence / dur)) if info["has_audio"] else 0.0

    cuts_per_10s = len(merged) / dur * 10.0 if dur else 0.0
    peak_sharpness = (peaks[0]["rms_db"] - median_rms) if peaks else 0.0

    analysis = {
        "input": os.path.basename(path),
        "duration_s": round(dur, 3),
        "width": info["width"],
        "height": info["height"],
        "fps": round(info["fps"], 3),
        "has_audio": info["has_audio"],
        "cut_times": merged,
        "cut_gaps": cut_gaps,
        "shots": shots,
        "cuts_per_10s": round(cuts_per_10s, 3),
        "face_presence": round(face_presence, 4),
        "face_area_mean": round(face_area_mean, 4),
        "face_center": face_center,
        "face_count_max": face_count_max,
        "motion_mean": round(motion_mean, 4),
        "motion_p90": round(motion_p90, 4),
        "bar_top_pct": round(bar_top_pct, 4),
        "bar_bottom_pct": round(bar_bottom_pct, 4),
        "inset_window": bool(inset_window),
        "static_area_pct": round(static_area_pct, 4),
        "facecam_corner": bool(facecam),
        "speech_ratio": round(speech_ratio, 4),
        "silence_segments": silence,
        "lufs_integrated": round(loud["lufs_integrated"], 2),
        "lra": round(loud["lra"], 2),
        "true_peak_db": round(loud["true_peak_db"], 2),
        "peaks": peaks,
        "peak_sharpness_db": round(peak_sharpness, 2),
        "saturation_mean": round(saturation_mean, 4),
        "brightness_mean": round(brightness_mean, 4),
    }
    if bus:
        bus.emit("analyze", "done",
                 f"{len(merged)} cuts, faces {face_presence:.2f}, "
                 f"motion {motion_mean:.3f}, {loud['lufs_integrated']:.1f} LUFS",
                 progress=1.0,
                 data={"cuts": len(merged), "face_presence": face_presence,
                       "motion_mean": motion_mean,
                       "lufs_integrated": loud["lufs_integrated"]})
    return analysis
