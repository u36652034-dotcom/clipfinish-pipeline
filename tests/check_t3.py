"""check_t3.py — T3 cadence check on a rendered file.

For each planned boundary (beat split / real cut) in plan.json, the frame
difference across the boundary in the RENDERED file must be above the
clip's median frame difference. Also asserts no plan segment exceeds 3.0 s.
Usage: .venv/bin/python tests/check_t3.py <plan.json> <finished.mp4>
"""
import json
import os
import subprocess
import sys

import cv2
import numpy as np


def frame_diffs(path: str):
    cmd = ["ffmpeg", "-v", "error", "-i", path, "-vf", "fps=30,scale=160:284",
           "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                            stdin=subprocess.DEVNULL)
    fb = 160 * 284
    frames = []
    while True:
        b = proc.stdout.read(fb)
        if len(b) < fb:
            break
        frames.append(np.frombuffer(b, dtype=np.uint8).reshape(284, 160).copy())
    proc.wait()
    diffs = [float(np.mean(cv2.absdiff(frames[i], frames[i - 1])))
             for i in range(1, len(frames))]
    return diffs


def main():
    plan_path, video = sys.argv[1], sys.argv[2]
    plan = json.load(open(plan_path))
    for seg in plan["segments"]:
        assert seg["end"] - seg["start"] <= 3.0 + 1e-6, f"segment >3s: {seg}"
    diffs = frame_diffs(video)
    median = float(np.median(diffs))
    print(f"frames={len(diffs) + 1} median frame diff={median:.2f}")
    boundaries = sorted({round(e["at"], 3) for e in plan["edits"]
                         if e["op"] == "beat_split"})
    ok = True
    for t in boundaries:
        idx = int(round(t * 30))
        if 1 <= idx < len(diffs) + 1:
            d = diffs[idx - 1]
            flag = "OK " if d > median else "LOW"
            if d <= median:
                ok = False
            print(f"  {flag} boundary {t:6.2f}s diff={d:6.2f} (median {median:.2f})")
    print("T3:", "PASS" if ok else "FAIL — some boundaries at/below median")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
