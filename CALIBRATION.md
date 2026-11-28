# CALIBRATION.md — threshold changes and measurement notes

Rule 10 (PRD §14): every threshold change records before / after / reason.

## 2026-11-24 — no threshold changes yet
Starting values are exactly the PRD §6 table, stored in `clipfinish/styles.toml`.

## 2026-11-24 — face detection downscale, revised 160 px → 240 px
- Before: Haar on a 160 px downscale (`face_width_px = 160`,
  `haar_min_size_face_px = 16`).
- After: 240 px downscale, minSize 18 px.
- Reason: measured on the Sam stand-in (83 frames): 320 px →
  face_presence 0.373 in 9.5 s; 240 px → 0.337 in 5.7 s; 200 px → 0.289
  in 4.1 s; 160 px → 0.169 in 2.6 s. At 160 px small/angled faces fall
  below the detector — an accuracy loss that directly feeds the gaming
  "low face" signal. 240 px keeps accuracy (0.34 vs 0.37) at 40% less
  time. Motion/color/static still use 320 px.

## 2026-11-24 — single ffmpeg analysis pass (implementation, not a threshold)
- Before: 4 separate ffmpeg passes (scene, silence, loudnorm, frame
  sampling) + a wav decode.
- After: one filtergraph — video split into scene-detect + fps/scale
  branches, audio split into silencedetect + loudnorm + peaks-wav
  branches; frames arrive on the stdout rawvideo pipe, logs to a file.
- Reason: each full 1080x1920 decode costs ~6 s on this throttled VM
  (1.5 shared CPUs). Total analysis: 36 s → ~19 s for a 20 s clip.
- No measurement semantics changed.

## 2026-11-24 — loudness trim pass (audio-only correction after verify)
- Problem: on peaky material no static chain hits -14 LUFS ±1 LU *and*
  TP ≤ -1.0 dB post-AAC at once. Measured (post-AAC):
  - Mansplain: loudnorm+limiter 0.70 → -14.67 LUFS / TP -2.44 ✓✓.
    Without limiter → TP +0.27 ✗ (AAC overshoot +1.77 dB).
  - MAYDAY (crest ~15 dB): loudnorm+limiter 0.70 → -15.11 / TP -2.76 —
    TP ✓, LUFS 1.11 off ✗ by 0.11 LU. loudnorm dynamic, no limiter →
    -14.63 / TP -1.05 ✓✓ (barely); loudnorm TP=-3.0 → -15.51 ✗.
  - The limiter costs a systematic ~0.5 LU; AAC overshoot varies
    0.34–1.77 dB by material, so no fixed limiter/loudnorm pair passes
    every clip.
- Fix (stays inside the PRD: video is encoded once; the trim copies the
  video stream and re-encodes audio only): after render, `verify_output`
  measures LUFS/TP. If the ONLY failures are loudness and |error| > 1 LU,
  one audio-only trim applies `volume=<gain>` (gain = -14 - measured LUFS),
  capped so the expected post-encode TP stays ≤ -1.2 dB. The cap uses the
  clip's own measured AAC overshoot (post-AAC TP minus the -3.1 dB limiter
  cap). The file is re-verified; if it still fails, the job errors as
  before. Trim runs only on failure — passing files are never touched.
- The limiter stays 0.70 with `level=false` (previous entries).
- Before: `alimiter=limit=0.89:level=false` (PRD §8 template value 0.89).
- After: `limiter = 0.70` in `[loudness]` (-3.1 dB sample-peak cap).
- Reason: AAC 192k encoding raises true peak by ~+1.8 dB on real clips.
  Measured on the Mansplain stand-in: loudnorm output TP -1.50 dB in PCM
  became +0.27 dB after AAC encode, failing the T5 gate (TP ≤ -1.0 dB)
  and the §9 verification. With the limiter at 0.70, pre-encode TP is
  ≈ -3.1 dB and post-AAC TP lands ≈ -1.3 dB. Integrated loudness is
  unaffected (only brief peaks above -3.1 dB are touched). Loudnorm's
  own TP target stays -1.5 dB per the PRD; the limiter is the control
  that absorbs the codec overshoot.
- Also in this entry: `level=false` (see previous entry) — ffmpeg 8's
  alimiter defaults `level=true` (auto level), which raised TP to +1.48 dB.
- Before: `alimiter=limit=0.89` as in the PRD §8 template.
- After: `alimiter=limit=0.89:level=false` in both render paths.
- Reason: ffmpeg 8's alimiter defaults `level=true` (auto level), which
  raises the signal toward the limit instead of only capping it. Measured
  on the Mansplain stand-in: loudnorm-only output TP -1.50 dB, integrated
  -14.18 LUFS; with `level=true` TP rose to +1.48 dB and verification
  failed; with `level=false` TP is -1.50 dB. No PRD change — the intent
  ("added sounds cannot clip") is preserved; the default was wrong for it.
- Scene cuts and frame-difference spike cuts below 0.5 s / 0.3 s are
  ignored (fade-in / first-frame artifacts produced phantom cuts at
  0.1–0.17 s on both stand-ins).

## 2026-11-24 — classifier observation, NO change made
- Sam Altman 700 people (editor-v1 output, human label podcast) scores
  podcast 0.15 / reaction 0.41 / gaming 0.28 — rules say reaction,
  not confident. Causes: editor-v1's visual devices push cuts to
  9.2/10 s and motion to 0.08 (podcast cuts + motion signals both 0),
  and Haar face_presence is only 0.37 (Sam/Raj at angles, device
  overlays). The PRD test set is FuseClip output, not editor-v1 output,
  so retuning on these two stand-ins would be overfitting. No threshold
  changed. Revisit when the 30-clip FuseClip set arrives.
- Update, end of 2026-11-24: all three stand-ins (Mansplain, Sam, MAYDAY)
  are podcast-type content by human label, and rules call all three
  reaction (Mansplain 0.70 vs podcast 0.64, not confident; Sam 0.36, not
  confident; MAYDAY 0.71, confident). Rules-only accuracy on stand-ins:
  0/3. The common cause is confirmed: editor-v1 output is far more
  heavily edited than FuseClip output — punch-in zooms and device reveals
  trigger scene detection repeatedly (Sam: scene hits at 16.30/16.33/
  16.40 s from one zoom ramp; 19 combined cuts vs ~11 scene-only), and
  Osman's standing rule for his clips is NO punch-in zooms, so FuseClip
  output should not contain these. The spike check (4x median) also
  fires on punch-ins. No threshold changed: retuning on editor-v1
  stand-ins would mistune the tool for its actual FuseClip input. The
  real T1 verdict needs the 30-clip FuseClip set (§15).

## 2026-11-24 — static_area_pct reads 0.0 on both stand-ins
- No pixel stays within 3 brightness levels across the whole clip.
  Plausible: editor-v1 clips have word-by-word captions changing
  constantly and moving backgrounds. The reaction `inset_or_static`
  signal therefore reads 0 for these clips. Watch on FuseClip output.
