"""music.py — the user's background-music library.

The user keeps a Drive folder of songs/edits ("Music for Shorts"). The tool
downloads them once, describes each track the way vector data describes an
item — tempo, energy, brightness, mood, tags, a one-line description — and
auto-picks the best track for a clip after analysis. The user approves or
rejects the pick; on rejection they give a reason and the tool finds the
next best matching that reason.

Distribution: the tracks are ~500 MB, so the zip ships only index.json
(descriptions + Drive file ids). A picked track is downloaded on demand
from Drive (public folder, plain uc?export=download). `music download`
fetches the whole library for offline use.
"""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import urllib.request

TRACK_EXTS = (".mp3", ".m4a", ".wav", ".flac", ".ogg", ".aac")
DEFAULT_TARGET_DBFS = -27.0

# filename / folder keywords -> tags
_KEYWORD_TAGS = (
    ("christmas", "christmas"), ("xmas", "christmas"),
    ("phonk", "phonk"), ("slowed", "slowed"), ("reverb", "reverb"),
    ("dark", "dark"), ("sad", "sad"), ("love", "love"),
    ("hype", "hype"), ("badass", "hype"), ("best", "best"),
    ("instrumental", "instrumental"), ("mashup", "mashup"),
    ("sped", "sped-up"), ("nightcore", "sped-up"),
    ("edit", "edit"), ("lofi", "lofi"), ("trap", "trap"),
    ("rock", "rock"), ("pop", "pop"), ("rnb", "rnb"), ("r&b", "rnb"),
)


def scan_library(lib_dir: str) -> list[str]:
    """All audio files under lib_dir, sorted, deduped by (name, size)."""
    found: dict[tuple[str, int], str] = {}
    for root, _dirs, files in os.walk(lib_dir):
        if "index.json" in files:
            pass
        for f in sorted(files):
            if f.lower().endswith(TRACK_EXTS):
                p = os.path.join(root, f)
                try:
                    key = (os.path.basename(p).lower(), os.path.getsize(p))
                except OSError:
                    continue
                found.setdefault(key, p)
    return sorted(found.values())


def _ffprobe_duration(path: str) -> float:
    cmd = ["ffprobe", "-v", "error", "-show_entries", "format=duration",
           "-of", "csv=p=0", path]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    try:
        return float((r.stdout or "0").strip())
    except ValueError:
        return 0.0


def _decode_mono16k(path: str, tmp_wav: str) -> None:
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", path,
           "-vn", "-ac", "1", "-ar", "16000", "-f", "wav", tmp_wav]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if r.returncode != 0 or not os.path.isfile(tmp_wav):
        raise RuntimeError(f"decode failed for {path}: "
                           + (r.stderr or "")[-200:])


def _estimate_bpm(x, sr: int) -> float | None:
    """Onset-envelope autocorrelation, 60-180 BPM. None if no clear beat."""
    import numpy as np
    win = 1024  # 64 ms windows at 16 kHz
    n = len(x) // win
    if n < 30:
        return None
    env = np.array([float(np.sqrt(np.mean(x[i * win:(i + 1) * win] ** 2)))
                    for i in range(n)])
    onset = np.maximum(0.0, np.diff(env))
    onset = onset - onset.mean()
    if np.std(onset) < 1e-9:
        return None
    ac = np.correlate(onset, onset, mode="full")[len(onset) - 1:]
    ac = ac / (ac[0] + 1e-12)
    wps = sr / win  # windows per second
    lo = max(2, int(wps * 60 / 180))   # 180 BPM
    hi = min(len(ac) - 1, int(wps * 60 / 60))  # 60 BPM
    if hi <= lo:
        return None
    lag = int(np.argmax(ac[lo:hi + 1])) + lo
    if ac[lag] < 0.15:  # no periodic beat
        return None
    bpm = 60.0 * wps / lag
    # fold double/half tempos into 70-170
    while bpm < 70:
        bpm *= 2
    while bpm > 170:
        bpm /= 2
    return round(bpm, 1)


def analyze_track(path: str, tmpdir: str) -> dict:
    """Measured features of one track. Raises on failure (caller skips)."""
    import numpy as np
    import wave
    duration = _ffprobe_duration(path)
    wav = os.path.join(tmpdir, "track.wav")
    _decode_mono16k(path, wav)
    with wave.open(wav, "rb") as w:
        n = w.getnframes()
        sr = w.getframerate()
        x = np.frombuffer(w.readframes(n), dtype=np.int16).astype(float) / 32768.0
    if len(x) == 0:
        raise RuntimeError("empty audio")
    rms_full = float(np.sqrt(np.mean(x ** 2)))
    rms_db_full = 20 * math.log10(rms_full + 1e-12)
    peak = float(np.max(np.abs(x)))
    # Level that matters for a bed: the track's TYPICAL loud level, not the
    # whole-track average (a quiet 20 s intro would drag the gain down
    # and leave the bed inaudible at the start). Use the 75th percentile
    # of per-second RMS energy.
    # Bed start: the LOUDEST sustained stretch, not the first second
    # within 6 dB of typical. The old "first second within 6 dB" picked
    # the start of a quiet build (e.g. 7 Years slowed piano: bed_start
    # 5 s, but 5-25 s hovers at -28..-33 dB, so the bed was inaudible
    # for the whole first half of a short clip and only became audible
    # when the track finally got loud ~26 s in). Now the bed starts at
    # the loudest 30 s window, so the music is present at full strength
    # from the first frame, and the gain is levelled from THAT window's
    # RMS (bed_rms_db), not the whole-track percentile.
    sec = sr
    nsec = len(x) // sec
    if nsec >= 4:
        sec_rms = np.array([float(np.sqrt(np.mean(
            x[i * sec:(i + 1) * sec] ** 2))) for i in range(nsec)])
        sec_db = 20 * np.log10(sec_rms + 1e-12)
        rms = float(np.sqrt(np.percentile(sec_rms ** 2, 75)))
        rms_db = 20 * math.log10(rms + 1e-12)
        win = min(30, nsec)
        # Latest start that still leaves a usable loop: >= 15 s of
        # track after it when the track is long, else >= 5 s. The
        # window itself is allowed to run to the end of the track
        # (sec_rms[s:s+win] truncates), so a short track with a quiet
        # intro can still start at its loud part instead of 0 — with
        # win == nsec and last_start == 0 the window was the whole
        # track and a 5 s quiet intro could never be skipped.
        last_start = (nsec - 15) if duration > 15.0 else (nsec - 5)
        last_start = max(0, min(last_start, nsec - 5))
        # loudest window, but take the EARLIEST start within 0.5 dB of
        # the max: several starts inside one loud stretch measure the
        # same to within encoding noise, and a strict max drifts to the
        # last (shortest) window at the end of the loud section, which
        # would leave a 5 s loop and a late bed start.
        win_rms = [float(np.sqrt(np.mean(sec_rms[s:s + win] ** 2)))
                   for s in range(0, last_start + 1)]
        best_rms = max(win_rms)
        thresh = best_rms * 10 ** (-0.5 / 20.0)
        best_start = next(i for i, r in enumerate(win_rms) if r >= thresh)
        bed_rms_db = 20 * math.log10(win_rms[best_start] + 1e-12)
        # The window's average can hide a quiet first couple of seconds
        # (7 Years: window starts 83 s at -33 dB, loud from 85 s). Nudge
        # the start forward to the first second inside the window that is
        # already within 3 dB of the window level, so the bed is audible
        # from the very first frame, not after a 2 s ramp.
        bed_start = float(best_start)
        for j in range(best_start, min(best_start + 15, nsec)):
            if sec_db[j] >= bed_rms_db - 3.0:
                bed_start = float(j)
                break
    else:
        rms_db = rms_db_full
        bed_start = 0.0
        bed_rms_db = rms_db_full
    # spectral centroid (mean over a few frames)
    cents = []
    frame, hop = 2048, 1024
    for s in range(0, max(1, len(x) - frame), hop * 8):
        seg = x[s:s + frame] * np.hanning(frame)
        mag = np.abs(np.fft.rfft(seg))
        freqs = np.fft.rfftfreq(frame, 1 / sr)
        tot = mag.sum()
        if tot > 0:
            cents.append(float((freqs * mag).sum() / tot))
    centroid = float(np.mean(cents)) if cents else 0.0
    bpm = _estimate_bpm(x, sr)
    # energy 0-1: loud + dense. RMS -40 dB -> 0, -8 dB -> 1 (log scale).
    # For very short files (SFX, under 4 s) the per-second RMS is
    # meaningless as "energy", so use the whole-file level instead.
    if nsec < 4:
        energy = max(0.0, min(1.0, (rms_db_full + 40.0) / 32.0))
    else:
        energy = max(0.0, min(1.0, (rms_db + 40.0) / 32.0))
    return {"duration_s": round(duration, 1), "rms_db": round(rms_db, 1),
            "rms_db_full": round(rms_db_full, 1),
            "bed_start_s": round(bed_start, 1),
            "bed_rms_db": round(bed_rms_db, 1),
            "bed_start_v": 2,
            "peak_db": round(20 * math.log10(peak + 1e-12), 1),
            "centroid_hz": round(centroid),
            "bpm": bpm, "energy": round(energy, 2)}


def _tags_for(path: str) -> list[str]:
    hay = os.path.basename(path).lower() + " " + \
        os.path.dirname(path).lower().replace(os.sep, " ")
    tags = []
    if "sound effect" in hay or "sfx" in hay:
        tags.append("sfx")
    for kw, tag in _KEYWORD_TAGS:
        if kw in hay and tag not in tags:
            tags.append(tag)
    return tags


def describe_track(feat: dict, name: str, tags: list[str]) -> tuple[str, list[str]]:
    """One-line description + tags the picker reasons over."""
    bpm = feat.get("bpm")
    if bpm is None:
        tempo, tempo_txt = "unknown", "no clear beat"
    elif bpm < 90:
        tempo, tempo_txt = "slow", f"slow ({bpm:.0f} BPM)"
    elif bpm <= 120:
        tempo, tempo_txt = "mid", f"mid-tempo ({bpm:.0f} BPM)"
    else:
        tempo, tempo_txt = "fast", f"fast ({bpm:.0f} BPM)"
    energy = feat.get("energy", 0.5)
    energy_txt = "low-energy" if energy < 0.35 else \
        "high-energy" if energy > 0.65 else "mid-energy"
    cent = feat.get("centroid_hz", 0)
    bright = "dark" if cent < 900 else "bright" if cent > 2600 else "warm"
    mood = []
    if "christmas" in tags:
        mood.append("festive")
    if "phonk" in tags:
        mood.append("phonk, driving")
    if "slowed" in tags or "reverb" in tags:
        mood.append("dreamy, slowed")
    if "sad" in tags:
        mood.append("melancholic")
    if "love" in tags:
        mood.append("romantic")
    if "hype" in tags:
        mood.append("hype")
    if "lofi" in tags:
        mood.append("chill lofi")
    mood_txt = ", ".join(mood) if mood else "neutral"
    use = ("good for fast cuts and hype moments" if tempo == "fast" and energy > 0.6
           else "good under calm talking" if tempo == "slow" and energy < 0.4
           else "good as an all-round bed under speech")
    desc = (f"{tempo_txt}, {energy_txt}, {bright} ({mood_txt}) — "
            f"{feat.get('duration_s', 0):.0f}s, {use}.")
    all_tags = [tempo, energy_txt, bright] + [t for t in tags if t not in
                                              (tempo, energy_txt, bright)]
    return desc, all_tags


def parse_gdown_log(log_path: str) -> dict[str, str]:
    """Drive file id per downloaded path, from a gdown --folder log.
    Log lines come in From:/To: pairs."""
    ids: dict[str, str] = {}
    try:
        text = open(log_path, encoding="utf-8", errors="ignore").read()
    except OSError:
        return ids
    cur_id = None
    for line in text.splitlines():
        m = re.search(r"drive\.google\.com/uc\?id=([A-Za-z0-9_-]+)", line)
        if m:
            cur_id = m.group(1)
            continue
        m2 = re.search(r"To:\s+(.+?)\s*$", line)
        if m2 and cur_id:
            ids[os.path.basename(m2.group(1).strip())] = cur_id
            cur_id = None
    return ids


def build_index(lib_dir: str, index_path: str | None = None,
                gdown_log: str | None = None) -> dict:
    """Analyze every track under lib_dir, write index.json. Returns it.
    Incremental: tracks already in the old index with the same file size
    are reused without re-analysis (adding songs is then fast)."""
    import tempfile
    index_path = index_path or os.path.join(lib_dir, "index.json")
    drive_ids = parse_gdown_log(gdown_log) if gdown_log else {}
    old = load_index(lib_dir) or {}
    old_by_file: dict[str, dict] = {}
    for t in old.get("tracks", []):
        try:
            size = os.path.getsize(os.path.join(lib_dir, t["file"]))
        except OSError:
            continue
        old_by_file[(t["file"], size)] = t
    tracks = []
    skipped = []
    files = scan_library(lib_dir)
    with tempfile.TemporaryDirectory(prefix="clipfinish-music-") as td:
        for p in files:
            rel = os.path.relpath(p, lib_dir)
            size = os.path.getsize(p)
            cached = old_by_file.get((rel, size))
            # only reuse entries measured with the current analysis
            # (bed_start_s / rms_db_full arrived after the first index;
            # bed_rms_db arrived with the loudest-window bed start)
            if cached is not None and "bed_start_s" in cached \
                    and "rms_db_full" in cached \
                    and "bed_rms_db" in cached \
                    and cached.get("bed_start_v") == 2:
                # refresh the Drive id (the log may have it now) and keep
                cached = dict(cached)
                cached["drive_id"] = drive_ids.get(
                    os.path.basename(p), cached.get("drive_id"))
                tracks.append(cached)
                continue
            try:
                feat = analyze_track(p, td)
            except Exception as e:  # noqa: BLE001 - one bad file skips
                skipped.append({"file": os.path.basename(p),
                                "error": str(e)[:120]})
                continue
            tags = _tags_for(p)
            desc, all_tags = describe_track(feat, os.path.basename(p), tags)
            tracks.append({
                "file": rel,
                "name": os.path.basename(p),
                "drive_id": drive_ids.get(os.path.basename(p)),
                **feat, "tags": all_tags, "description": desc})
    index = {"tracks": tracks, "skipped": skipped,
             "count": len(tracks)}
    with open(index_path, "w", encoding="utf-8") as f:
        json.dump(index, f, indent=1)
    return index


def load_index(lib_dir: str) -> dict | None:
    p = os.path.join(lib_dir, "index.json")
    if not os.path.isfile(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return None


def clip_profile(analysis: dict) -> dict:
    """Clip energy/pace 0-1 from the analysis the picker matches against."""
    motion = float(analysis.get("motion_mean", 0.0))
    cuts = float(analysis.get("cuts_per_10s", 0.0))
    energy = max(0.0, min(1.0, motion * 8.0 + cuts / 25.0))
    pace = max(0.0, min(1.0, cuts / 12.0))
    return {"energy": round(energy, 2), "pace": round(pace, 2),
            "speech_ratio": float(analysis.get("speech_ratio", 0.8)),
            "duration_s": float(analysis.get("duration_s", 0.0))}


def score_track(track: dict, clip: dict) -> tuple[float, str]:
    """Score 0-10 + a human reason. Energy match matters most, then pace,
    then length (track should cover the clip; short tracks loop, -0.5)."""
    score = 10.0
    de = abs(track.get("energy", 0.5) - clip["energy"])
    score -= 4.0 * de
    tbpm = track.get("bpm")
    if tbpm is not None:
        tnorm = max(0.0, min(1.0, (tbpm - 70) / 100.0))
        score -= 2.0 * abs(tnorm - clip["pace"])
    else:
        score -= 0.5
    if track.get("duration_s", 0) < clip["duration_s"]:
        score -= 0.5
    if clip["speech_ratio"] > 0.6 and track.get("centroid_hz", 0) > 3500:
        score -= 1.0  # very bright beds fight speech
    why = (f"energy {track.get('energy', 0):.2f} vs clip "
           f"{clip['energy']:.2f}"
           + (f", {tbpm:.0f} BPM" if tbpm else ", no beat"))
    return round(max(0.0, score), 2), why


# rejection reasons -> picker constraints (plain keywords, transparent).
# "too X" is a complaint about the last pick, so it means the OPPOSITE
# of X (too slow -> faster); a plain "slower"/"faster" is a preference.
_REASON_RULES = (
    ("slower", "prefer slower / calmer tracks"),
    ("faster", "prefer faster / higher-energy tracks"),
    ("softer", "prefer softer, lower-energy tracks"),
    ("louder", "prefer more present / higher-energy tracks"),
    ("brighter", "prefer brighter, more upbeat tracks"),
    ("darker", "prefer darker tracks"),
    ("no-christmas", "exclude Christmas tracks"),
    ("phonk", "prefer phonk"),
    ("no-phonk", "exclude phonk"),
)


def apply_reason(reason: str) -> list[str]:
    """Constraints the rejection reason implies, as rule names."""
    r = reason.lower()
    rules: list[str] = []

    def add(rule: str):
        if rule not in rules:
            rules.append(rule)

    # complaints first: "too X" wants the opposite of X
    if any(k in r for k in ("too slow", "too calm", "too chill", "boring",
                            "sleepy")):
        add("faster")
    if any(k in r for k in ("too fast", "too hype", "too much energy")):
        add("slower")
    if any(k in r for k in ("too loud", "annoying", "beep", "headache",
                            "harsh", "too much")):
        add("softer")
    if "too quiet" in r or "can't hear" in r or "cant hear" in r:
        add("louder")
    if any(k in r for k in ("too sad", "depressing", "too dark", "heavy")):
        add("brighter")
    if any(k in r for k in ("too bright", "sharp", "piercing")):
        add("darker")
    if any(k in r for k in ("christmas", "xmas", "festive")):
        add("no-christmas")
    if "no phonk" in r or "not phonk" in r:
        add("no-phonk")
    elif "phonk" in r:
        add("phonk")
    # plain preferences (only if the opposite was not already chosen)
    if "faster" not in rules and any(
            k in r for k in ("faster", "more energy", "hype", "energetic")):
        add("faster")
    if "slower" not in rules and any(
            k in r for k in ("slower", "calmer", "chill", "relax", "calm")):
        add("slower")
    return rules


def _rule_label(rule: str) -> str:
    for r, label in _REASON_RULES:
        if r == rule:
            return label
    return rule


def pick_tracks(index: dict, clip: dict, exclude: set[str] | None = None,
                reason: str = "") -> list[dict]:
    """Ranked picks. `exclude` = track files already rejected.
    `reason` = why the last pick was rejected — it re-ranks the rest."""
    exclude = exclude or set()
    rules = apply_reason(reason)
    ranked = []
    for t in index.get("tracks", []):
        if t["file"] in exclude:
            continue
        if "sfx" in t.get("tags", []):
            continue  # sound-effect compilations are not music beds
        if "no-christmas" in rules and "christmas" in t.get("tags", []):
            continue
        if "no-phonk" in rules and "phonk" in t.get("tags", []):
            continue
        score, why = score_track(t, clip)
        if "slower" in rules:
            score += 1.0 if (t.get("bpm") or 200) < 110 else -1.0
            score -= 1.0 * t.get("energy", 0.5)
        if "faster" in rules:
            score += 1.0 if (t.get("bpm") or 0) > 120 else -1.0
            score += 1.0 * t.get("energy", 0.5)
        if "softer" in rules:
            score -= 2.0 * t.get("energy", 0.5)
            if t.get("centroid_hz", 0) > 3000:
                score -= 1.0
        if "louder" in rules:
            score += 1.0 * t.get("energy", 0.5)
        if "brighter" in rules:
            score += 1.0 if t.get("centroid_hz", 0) > 2000 else -0.5
            score += 0.5 * t.get("energy", 0.5)
        if "darker" in rules:
            score += 1.0 if t.get("centroid_hz", 0) < 1500 else -0.5
        if "phonk" in rules and "phonk" in t.get("tags", []):
            score += 1.5
        ranked.append({**t, "score": round(max(0.0, score), 2),
                       "why": why,
                       "rules": [_rule_label(r) for r in rules]})
    ranked.sort(key=lambda t: t["score"], reverse=True)
    return ranked


def download_track(file_id: str, dest: str) -> str:
    """Download one public Drive file by id. Returns dest. Raises on failure."""
    url = f"https://drive.google.com/uc?export=download&id={file_id}"
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = resp.read()
    if len(data) < 1024 or data[:5] == b"<html":
        raise RuntimeError("Drive download returned a web page, not audio "
                           "(file may need a confirm step)")
    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
    with open(dest, "wb") as f:
        f.write(data)
    return dest
