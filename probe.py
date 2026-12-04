"""probe.py — ffprobe wrapper and 6-frame sampling."""
from __future__ import annotations

import json
import os
import subprocess

FFPROBE_MIN_MAJOR = 6


class ProbeError(Exception):
    pass


def ffmpeg_version() -> tuple[int, ...] | None:
    try:
        out = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True, timeout=10)
        first = out.stdout.splitlines()[0] if out.stdout else ""
        # "ffmpeg version 8.1.2 ..."
        parts = first.split()
        for tok in parts:
            if tok and tok[0].isdigit():
                return tuple(int(x) for x in tok.split(".") if x.isdigit())
    except Exception:
        return None
    return None


def ffprobe(path: str) -> dict:
    if not os.path.isfile(path):
        raise ProbeError(f"file not found: {path}")
    cmd = ["ffprobe", "-v", "error", "-show_format", "-show_streams",
           "-of", "json", path]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise ProbeError("ffprobe timed out")
    if r.returncode != 0:
        raise ProbeError(f"ffprobe failed: {r.stderr.strip()[:500]}")
    try:
        data = json.loads(r.stdout)
    except json.JSONDecodeError:
        raise ProbeError("ffprobe returned invalid JSON")
    fmt = data.get("format", {})
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if video is None:
        raise ProbeError("no video stream found")
    try:
        duration = float(fmt.get("duration") or video.get("duration") or 0)
    except ValueError:
        duration = 0.0
    fps_raw = video.get("r_frame_rate") or video.get("avg_frame_rate") or "0/1"
    try:
        num, den = fps_raw.split("/")
        fps = float(num) / float(den) if float(den) else 0.0
    except Exception:
        fps = 0.0
    return {
        "duration_s": duration,
        "width": int(video.get("width", 0)),
        "height": int(video.get("height", 0)),
        "fps": fps,
        "has_audio": audio is not None,
        "video_codec": video.get("codec_name"),
        "audio_codec": audio.get("codec_name") if audio else None,
        "format_name": fmt.get("format_name"),
    }


def sample_frames(path: str, out_dir: str, count: int = 6,
                  width: int = 512, quality: int = 70, bus=None) -> list[str]:
    """Extract `count` evenly spaced JPEG frames. Returns list of file paths."""
    os.makedirs(out_dir, exist_ok=True)
    info = ffprobe(path)
    dur = info["duration_s"]
    if dur <= 0:
        raise ProbeError("cannot sample frames: unknown duration")
    paths = []
    for i in range(count):
        t = dur * (i + 0.5) / count
        out = os.path.join(out_dir, f"frame-{i + 1}.jpg")
        cmd = ["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.3f}", "-i", path,
               "-frames:v", "1", "-vf", f"scale={width}:-2",
               "-q:v", str(max(2, min(31, int((100 - quality) * 31 / 100) or 2))),
               out]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60,
                           stdin=subprocess.DEVNULL)
        if r.returncode == 0 and os.path.isfile(out):
            paths.append(out)
        if bus:
            bus.emit("probe", "running", f"frame {i + 1}/{count}",
                     progress=(i + 1) / count)
    return paths
