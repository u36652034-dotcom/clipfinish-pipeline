# BUILD_LOG.md — ClipFinish build log (per-milestone gate results)

Environment: Python 3.12.3, ffmpeg/ffprobe 8.1.2, 4 CPU cores reported but
1.5 shared CPUs effective on this VM (cell_shared_cpus=1.500), 129 GB free.
PRD speed targets assume 8 cores; timings below are on this VM and are
reported honestly against 4 cores / 1.5 shared CPUs.
Font: Poppins not installed; DejaVu Sans Bold used (PRD fallback). Layout
default: `frame` (PRD default). LLM: off (no key configured).

## M1 — Skeleton, probe, analyze — PASS (with T16 analysis partial, see M7)
- Package layout per PRD §4, `check`, `analyze`, `run`, `render`, `ui`.
- Venv: `~/workspace/clipfinish/.venv`, opencv-python-headless==4.11.0.86
  (pinned: OpenCV 5.x removed `cv2.CascadeClassifier` and no longer ships
  `haarcascade_frontalface_default.xml`, which PRD §5 requires) + numpy 2.5.5.
- Analysis is one ffmpeg pass (scene + silence + loudnorm + 4 fps frames +
  peaks wav in a single filtergraph) + Haar on a 240 px downscale.
- Bugs found and fixed in M1: TOML `;` separators (invalid TOML);
  ffmpeg prompting "overwrite?" on the peaks wav and hanging forever
  (added `-y` + `stdin=DEVNULL` to every ffmpeg call); a clip with zero
  scene cuts crashed analysis with "Could not open encoder before EOF"
  (select now also takes frame 0: `gt(scene,0.25)+eq(n\,0)`).
- Timings (this VM): Sam 20.7 s → analyze ~13–19 s; MAYDAY 45.7 s → 36.4 s.
  T16 analysis gate (<10 s for 30 s on 8 cores) NOT met on this VM.

## M2 — Classifier — PASS (unit tests); T1 FAIL on stand-ins (see M7)
- `styles.toml` holds all §6 signals; `classify.py` rule scoring.
- `tests/test_classify.py`: 6/6 pass (podcast/reaction/gaming clear cases,
  inset penalty, score bounds).
- `tests/run_labels.py` on the 3 labeled stand-ins: 0/3 (all podcast
  content called reaction). Cause is the stand-ins, not the thresholds:
  editor-v1 output has punch-in zooms/device reveals that inflate cuts
  (Sam 9.2/10 s) and motion; Osman's standing rule bans punch-ins, so
  FuseClip output should not contain these. No threshold changed (would
  be overfitting). See CALIBRATION.md.

## M3 — Plan and render, podcast and reaction — PASS
- `tests/test_plan.py`: 8/8 pass (zoom cap rejects 1.2, no segment >3 s,
  podcast no visible edits, title truncation, SFX min gap).
- `tests/test_render.py`: PASS (reaction render T5/T6/T7/T8; podcast
  passthrough T2 framemd5 identical).
- Bugs fixed: `.part` extension unknown to ffmpeg (added `-f mp4`);
  concat SAR mismatch on segment joins (added `setsar=1` everywhere);
  alimiter `level=true` default auto-gained TP to +1.48 dB
  (now `level=false`); AAC true-peak overshoot +0.3–1.8 dB
  (limiter 0.89 → 0.70, see CALIBRATION.md).
- First-run artifacts: Sam reaction (title/credit, 10 segments, 6 whooshes,
  -14.02 LUFS, TP -3.68) and Mansplain podcast passthrough (-14.67 LUFS,
  TP -2.44, framemd5 identical). T3 checked on the Sam render: PASS.

## M4 — Gaming profile and sound effects — PASS
- Gaming run on Sam clip with `--type gaming`: 13 segments, 2 shake
  segments, 4 zooms, booms at all 3 peaks (-10 dB) + whooshes on beat
  splits (-18 dB), synthesized whoosh/boom via lavfi (no sfx_dir files),
  output -14.02 LUFS. Max segment 3.0 s.
- No real gaming clip exists in the workspace; gaming was verified on
  this forced-profile run + unit tests + the synthetic clip only.

## M5 — LLM check — PASS
- `tests/test_llm.py`: 6/6 pass — mock server 401, timeout, invalid JSON
  all fall back to rules; valid answer parses; request shape has exactly
  6 image parts, the 12 measurements, no file path, no key in the body;
  merge rules (uncertain+LLM≥0.7 wins; confident rules win unless
  always+LLM≥0.9).
- LLM is off by default (no base URL/model/key configured). T1-with-LLM
  cannot be measured without a provider (§15).

## M6 — Events, server, UI — PASS
- `web/index.html` 13,684 bytes (<40 KB), vanilla JS/CSS, no framework,
  no CDN, no external requests (only same-origin `/api/...` calls).
- Server binds 127.0.0.1 only; wrong Host → 403; wrong Origin → 403 (T15).
- Live job over SSE tested: first probe event 0.46 s; replay with
  `Last-Event-ID: 0` replays all events; Range request on finished → 206;
  frames serve; settings never return the key.
- Idle server RSS ~50 MB (<60 MB); peak during a run 122 MB (<400 MB).
- T12 fixed in hardening: events file used to append across runs (now
  truncated per run); probe/analyze/render now emit heartbeats so no gap
  exceeds 1.5 s (final: max render gap 1.18 s, max overall gap 1.5 s).

## M7 — Hardening — see T1–T17 table

| # | Check | Result |
|---|-------|--------|
| T1 | Classification accuracy | **FAIL on stand-ins** — rules-only 0/3 (all podcast content called reaction; editor-v1 stand-in artifact, see M2/CALIBRATION.md). Real verdict BLOCKED on the 30-clip FuseClip test set. LLM accuracy unmeasured (no provider). |
| T2 | Podcast passthrough | **PASS** — video `framemd5` identical input vs output (Mansplain + synthetic). |
| T3 | Reaction/gaming cadence | **PASS** — `tests/check_t3.py` on Sam reaction: no segment >3.0 s; all 3 beat-split boundaries above the clip median frame diff. |
| T4 | Zoom cap | **PASS** — unit test: `plan.py` rejects zoom 1.2; every plan zoom ≤1.08. |
| T5 | Loudness | **PASS** — Mansplain podcast -14.67/TP -2.44; Sam reaction -14.02/-3.68; Sam gaming -14.02/-3.70; MAYDAY -14.06/-1.70 (after one audio-only trim). All within 1 LU, TP ≤ -1.0 dB. |
| T6 | Duration | **PASS** — outputs within 0.1 s (Mansplain 24.500 vs 24.405 = 0.095 s, closest; Sam 0.014 s; MAYDAY 0.062 s). |
| T7 | Output format | **PASS** — all finished files 1080x1920, 30 fps, H.264, AAC 48 kHz. |
| T8 | Repeatable render | **PASS** — same plan rendered twice gives identical video `framemd5` (test_render.py). |
| T9 | Safe writes | **PASS** — ffmpeg killed mid-render (SIGKILL): no final file, `.part` deleted, input md5 unchanged, CLI exit 3. |
| T10 | LLM failure modes | **PASS** — mock 401/timeout/invalid JSON/valid (test_llm.py). |
| T11 | LLM request shape | **PASS** — 6 image parts, ≤12 measurements, no file path, key absent from the request body. |
| T12 | Live events | **PASS** — first probe event 0.46 s; max render gap 1.18 s; max overall gap 1.5 s; SSE replay verified. |
| T13 | UI weight | **PASS** — index.html 13,684 B; no requests outside 127.0.0.1 (only same-origin `/api`); idle RSS ~50 MB; peak run RSS 122 MB excl. ffmpeg. (Headless-browser log check not run — no browser tool in this environment; the file contains no external URL.) |
| T14 | Install weight | **FAIL** — venv 214 MB > 150 MB (opencv-python-headless 4.11 ≈ 150 MB installed, numpy ≈ 65 MB). The PRD's "about 90 MB" predates current package sizes; no way to meet it while keeping the mandated OpenCV dependency. Needs Osman's call. |
| T15 | Server safety | **PASS** — wrong Host → 403, wrong Origin → 403, binds 127.0.0.1 only. |
| T16 | Speed | **PARTIAL** — total time for a 30 s clip ≈ 75 s < 90 s on this VM (Sam 20.7 s → 52 s; MAYDAY 45.7 s → 114 s). Analysis ≈ 24 s for a 30 s clip on this VM — over the 10 s target, which assumes 8 cores; this VM has 1.5 shared CPUs. Needs 8-core hardware to verify properly. |
| T17 | Visual check | **PARTIAL PASS** — contact sheets for all 3 stand-ins (reaction, podcast, gaming-forced). Visually checked reaction (Sam): title readable white+yellow, credit readable, face complete, burned captions intact, zoom segment well framed; the 5 s frame is black because the SOURCE is dark there (input brightness 3.9), not a render bug. Podcast is a copy, trivially fine. Gaming visual check is synthetic-only (no real gaming clip). |

## M8 — Hyperframes research note
- In `NOTES.md`. Verdict: NOT ADOPTED — the README does not state install
  size, transparent-overlay support, audio survival, or render time, so
  none of the PRD gates can be confirmed. No overlay code written.

## Post-M7 — LLM, title, reference style (2026-11-24)
- **LLM wired (Sensenova):** `clipfinish.toml` `[llm]` mode always,
  base `https://token.sensenova.ai/v1`, model `sensenova-6.8-flash-lite`,
  vision on. Key lives only in `.clipfinish.key` (mode 600, never in
  the zip or memory). Verified live: rules+llm on Osman's clip.
- **Title bug fixed:** podcast profile used to drop title/credit
  (plan.py ignored them, render stream-copied). Now a title renders on
  podcast too (overlay only, no zooms/cuts/sfx). "Data Breaching"
  verified on both podcast and reaction paths.
- **Reference style** (from youtube.com/shorts/pkk2LViVR4E, analysis in
  `reference/ANALYSIS.md`): hook freeze 1.5 s + typewriter text + red
  circle, clicks at every cut, persistent music bed, payoff push-in,
  closing dim + sting. Gated by `[features] enabled` + `--no-features`
  + UI checkbox. Podcast passthrough now holds only with features off.
- **Click rule deviation (deliberate):** the reference audio supports
  a click at only 1 of 4 cuts; Osman asked for a sound at every scene
  move, so clicks are placed at every cut (cut − 0.10 s, −18 dB).
- **End "music change" not measurable:** the reference's end is
  quieter in every band; the perceived change is a closing sting + dim
  + punch-in, not a second track. Implemented as dim + sting.
- **Bugs found by frame/audio verification on Osman's clip:**
  1. Push-in chunk loop hung forever when a segment end was off the
     30 fps grid (29.967 → `_round_frame` 29.9667 < t1 − 1e-6): the
     tool spun at ~92% CPU with no ffmpeg child and no output for 8
     min. Fixed in `render.py` (force progress to t1 when rounding
     pins t); regression test `test_push_in_off_grid_end` in
     `test_render.py` (alarm-guarded).
  2. `_run_ffmpeg_progress` busy-spins if ffmpeg closes stdout while
     still alive (empty readline + live proc → `continue` with no
     sleep). Fixed with a 50 ms sleep in that branch.
  3. Music bed 20 dB too quiet: lavfi `sine` source is only −21.1 dB
     mean, not full-scale, so `bed_amp` 0.035 mixed the bed at
     −46.5 dB instead of the −27 dBFS target. Fixed: `bed_amp` 0.35;
     freeze-window bed now measures −31.2 dBFS (~16 dB under voice,
     reference was ~13 dB).
- **Verified delivery (Osman's clip, tool-run, 2026-11-24):**
  30.5 s, −13.9 LUFS, title visible, freeze frames identical except
  typed text (0.87/255), red circle + typed "In His Mind: / Good job,
  ladies.", speech resumes at the unfreeze (2.5 s), payoff visibly
  closer, closing dimmed (brightness 30.2 → 7.0), sting at the end.
  Full suite passes (`test_plan.py`, `test_render.py`).
- **Deliberate deviation from the reference click rule** is recorded
  above; the LLM echoing the spoken line as the thought text
  ("Good job, ladies.") is accepted for v1.
- **Still open:** the PRD's two sample clips, the 30 labeled FuseClip
  test clips for a real T1, the 214 MB venv decision (now ~566 MB with
  the optional transcribe extra installed).

## Post-M7 fixes (Osman's feedback on the 04:20 delivery, 2026-11-24)

1. **Bed beep (complaint: "backgoud shitty beep sound, this got me
   headache").** The sine bed used 800/1600/2000 Hz pure tones —
   piercing. Fixed in the tool: `styles.toml` `bed_freqs_hz` is now a
   warm A-major chord [220.0, 277.18, 329.63]; `bed_amp` 0.35. Verified
   on a tool re-render: freeze-window bed −31.2 dBFS, FFT peaks at
   220/277/330 Hz, and the 800/1600/2000 Hz peaks are gone
   (−122/−154/−136 dBFS). The chord bed is now only the fallback when
   no library track is chosen.
2. **Hook circle (complaint: wrong place, too thin).** The circle came
   from the clip-wide face mean — wrong on multi-speaker clips.
   Fixed in the tool: `render.py` `_freeze_face_circle()` runs Haar at
   full res on the extracted freeze frame and rings the largest face;
   thickness 10 → 20 px. Measured on his clip: circle (590, 580, rx
   356, ry 388) vs the old wrong (558, 839, 340, 390); a visual test
   confirmed it rings her face.
3. **Hook text (complaint: not a real hook, just the first 1–2 s, and
   the text echoed the spoken line).** Fixed in the tool:
   `llm.py` STORY_PROMPT rewritten — the LLM sees the transcript plus
   a photo of the speaker at the hook moment and must return a NEW
   hook line (max 8 words, must not quote the transcript), a
   thought_line1 matching the speaker in the photo ("In His/Her/Their
   Mind:"), and moral/closing starts; `_quotes_transcript()` rejects
   a thought that copies a spoken line; `heuristic_story_beats()`
   scores early segments for the best hook instead of always taking
   segment 0; `plan.py` freezes at the end of the chosen hook segment.
   Verified on his clip (tool run): LLM story "In Her Mind: / Wait,
   how do they know?" — fresh hook, correct gender — and on a later
   run "In Her Mind: / Wait, where's this data coming from?".
4. **Sensenova reasoning-model gotcha.** The story call returned a
   message with only a `reasoning` key and `finish_reason: length` at
   max_tokens=300 (no `content` → KeyError). Fixed in `llm.py`:
   `_chat()` falls back content → reasoning (and joins list-of-parts
   content); the story call uses max_tokens=2000 with one retry on
   no-JSON/quote/empty; the prompt tells the model to think briefly.
5. **Music library (Osman, 2026-11-24).** His Drive folder "Music for
   Shorts" (260+ tracks, ~1 GB) is downloaded once and described the
   way vector data describes an item: `clipfinish/music.py` measures
   tempo (BPM), energy, brightness, mood tags and a one-line
   description per track into `music_library/index.json`, and
   auto-picks the best track for a clip after analysis. Approve /
   reject lives in the tool: CLI asks interactively on a terminal
   (`--music auto|off|PATH`); the UI shows the pick with Approve /
   "Try another" + a reason field, and a rejection re-ranks the rest
   ("too slow" → faster, "too loud" → softer, "too christmassy" →
   excludes Christmas, etc. — see `music.apply_reason`). Sound-effect
   compilations are tagged `sfx` and never picked as music. The zip
   ships only `index.json` (descriptions + Drive file ids); a picked
   track is downloaded from Drive on demand, or the whole library with
   `clipfinish music download` — the tracks are too big (~1 GB) to
   bundle. `clipfinish music index` rebuilds the index;
   `clipfinish music list` shows it.
6. **Bed start (found in verification, 2026-11-24).** A picked track's
   quiet intro left the bed inaudible at the start of the clip
   (freeze window measured −40.9 dBFS, target −27). Fixed in the tool:
   `analyze_track` now measures the track's TYPICAL loud level (75th
   percentile of per-second RMS) instead of the whole-track average,
   and records `bed_start_s` — the first second within 6 dB of that
   level; the render seeks to it (`-ss` before `-stream_loop`). For
   the picked track (Lady Gaga "Bloody Mary" instrumental) that is
   19.0 s in, gain −9.2 dB. Covered by `tests/test_music.py`.
   Note the same lavfi-sine quirk as fix 1: the sine source is only
   −21.1 dB mean, which the test helper compensates for.
7. **Pick your own song (Osman, 2026-11-24 ~05:03).** He stopped the
   "add all library" direction: no full library bundled, nothing
   auto-downloads everything. The full Drive download was stopped
   (417 files on disk); the index covers the 350 unique tracks with
   Drive ids. The zip ships only `index.json`. Selection is now in
   the tool: UI Music dropdown (all 349 songs via `GET /api/music`,
   plus auto pick / pad-only), CLI `--music "<name>"` (exact or
   fragment, best-scoring match wins) or a file path, and the
   approve/reject flow still works after a run. Verified: `--music
   "Bloody Mary"` renders with that track, bed −28.3 dBFS in the
   freeze window, no sine peaks; `/api/music` serves 349 tracks.
9. **Font bundled + approvals in the UI only (Osman, 2026-11-24
   ~05:32).** Poppins (Regular/Medium/SemiBold/Bold, OFL) now ships
   in the tool at `clipfinish/assets/fonts/`; `find_font()` checks
   the bundled copy first, so titles render in Poppins on any
   machine — including a Windows install from the zip — without the
   font being installed system-wide. Verified on a tool render: the
   "Data Breaching" title is Poppins Bold. The CLI no longer asks
   "Approve this track?" on the terminal — it prints the pick and
   approval happens only in the UI (Approve / "Try another" +
   reason / "Use this track") or by re-running with
   `--music "<name>"`. Also fixed during that verification: an
   `UnboundLocalError` in `run_pipeline` — the story-beats import
   re-bound `LLMError` locally, so a failed LLM classify call crashed
   the run instead of falling back; the redundant import is removed
   and the run now falls back to heuristics with a warning.
12. **Second round from Osman's run (Osman, 2026-11-24 ~07:52) — the
    render STILL failed and the approval did not wait.**
    (a) **The `C\\:` fix did NOT work.** His log still showed
    "No option name near '/Users/Paradise Computers/...'". Root
    cause found by reproducing it here with ffmpeg: `\\:` does NOT
    protect a colon in a filtergraph — the parser unescapes it and
    then still splits on the colon. The form that parses is a
    **single-quoted value**:
    `fontfile='C\\:/Users/Paradise Computers/.../Poppins-Bold.ttf'`
    (verified with ffmpeg on a path with a space AND a drive colon,
    and on the subtitles filter with a Windows-like ASS path).
    `render._filter_path()` now returns the quoted token (escaping
    `:` as `\\:` and `'` as `\\'` inside the quotes); the drawtext
    call sites take it as-is and the subtitles sites dropped their
    own quotes to avoid double-quoting. Regression test
    `test_windows_filter_paths` (test_render.py) copies the bundled
    font to a Windows-like path and renders a real frame through
    the tool's own escaping — passes.
    (b) **Approval gate (his words: "the approve button apears but
    not waited realtime for approval or rejection, after apprval
    shown it immediatly, gone to render").** The old flow rendered
    with the auto-pick immediately and Approve only changed the
    track afterwards. Now the server job PAUSES after the pick
    (status `waiting_music`) and waits for his decision: Approve
    renders with that track; "Try another" + reason finds the next
    best (reason honoured) and the wait restarts for the new pick;
    after 180 s with no answer the current pick is auto-approved so
    a closed browser never stalls a job. The UI shows the pending
    pick with a live countdown ("auto-approves in ~Ns"), refreshes
    on the music/waiting event, and never offers "Use this track"
    before the render. Explicit `--music "<name>"` / dropdown
    choices skip the gate (his own choice — no approval needed);
    the CLI never gates. Verified end to end on the live server
    (upload → wait → next with reason "too slow, boring" → approve
    → done, finished file used the approved track; 30.5 s,
    −13.96 LUFS, freeze frame visually checked). Gate unit tests
    (approve / next-then-approve / timeout auto-approve / cancel →
    PipelineError 130) pass.
14. **Approval pipeline, full fix (Osman, 2026-11-24 ~08:38).** He
    watched a job sit at "waiting_music" with the log "waiting for
    approval" and no visible button, and asked "what is this?" — the
    render had NOT happened yet (the plan is built only after the
    approval, so Plan/Render chips are correctly grey during the
    wait), but nothing on screen said so. Fixes: (a) the card is its
    own card now (item 13), so the Approve button is visible during
    the wait; (b) the card text now tracks the real state — waiting:
    "Waiting for your approval — auto-approves in ~Ns ... Plan and
    render start after you approve."; the moment Approve is clicked
    it becomes "Approved — rendering with: <track>" (the old code
    only changed the small message line and left the big "Waiting for
    your approval" text up through the whole render); while the
    render runs, the card shows "Approved — rendering with: <track>"
    (the server now exposes `music_pick` in the job state, which it
    did not before); when done it shows "Music used: <track>"; (c)
    the status line is human-readable now ("Waiting for your music
    approval" instead of the raw "waiting_music"). Verified by a
    real-browser run (see item 15).
15. **Emoji in titles (Osman, 2026-11-24 ~08:39).** He typed "Data
    Breach 💀" and the video showed "Data Breach ☒". Root cause:
    Poppins has no emoji glyphs, so drawtext renders a tofu box.
    drawtext cannot use Noto Color Emoji either: it is bitmap-only,
    so FreeType refuses every size inside ffmpeg ("Could not set font
    size ... invalid library handle", verified 2026-11-24 at both
    64 and 128). Fix: lines containing emoji are drawn to a
    transparent PNG with Pillow (Poppins for text, bundled Noto
    Color Emoji for emoji — its strike size is 109 in the bundled
    2.047 build; the loader tries 109/128/136/96) and overlaid on
    the video; plain lines still use drawtext, unchanged. Pillow is
    now a base dependency. Emoji are rendered one base glyph at a
    time (joiners, variation selectors and skin-tone modifiers are
    skipped — no text shaper here, so a toned hand shows as the
    default hand rather than a stray coloured square; keycap digits
    show as plain digits). Regression test `test_emoji_title_renders`
    (orange-pixel check on 🔥 + the overlay path + the plain-title
    drawtext path) passes. Verified end to end: a full tool render
    of "Data Breach 💀" shows the skull in colour next to the Poppins
    text (frame visually checked), and a real-browser run with the
    same title confirmed the finished video shows the skull, not a
    box.
16. **Card label wrong before approval (found by the browser check,
    2026-11-24 ~08:56).** The browser run that verified items 14–15
    caught a new defect my own fix introduced: during the wait the
    card steadily read "Approved — rendering with: <track>", even
    though nothing was approved yet, so clicking Approve changed
    nothing visible. Root cause: in `fetchState` the "rendering"
    branch was an `else if` chained to the *report* `if`, not to the
    *pending* `if` — and during the wait BOTH `music_pending` and
    `music_pick` are set (the pick is published the moment it is
    chosen, before the gate waits), so the pending branch wrote the
    waiting text and the rendering branch immediately overwrote it
    with the approved text. The "Waiting for your approval" wording
    only survived in the single view right after "Try another",
    because that handler writes the text directly and the next poll
    overwrote it. Fix: the three states are now one if / else-if /
    else-if chain (waiting → report → approved-rendering), so only
    one ever writes the card; Approve / Try another are disabled
    while the render runs and re-enabled when the job is done (so
    Try another after done still offers a re-render). The served
    page was checked to carry the chained branches. Re-verified by a
    second real-browser run (waiting text, approve flips it to the
    rendering text with the buttons greyed, done shows "Music used").
    (c) **API key "still overridden":** re-verified the logic — a
    file key beats the env var even when CLIPFINISH_API_KEY is set
    to a different value, and a key saved through the API becomes
    the file key immediately. The dummy test key was deleted
    afterwards, so this server honestly reports "No API key set".
    Most likely causes on his PC: the key was saved in the
    public-link UI (that is this server, not his PC — each install
    has its own key file), or he unzipped into a new folder (the
    key file stays in the old folder), or his runs never call the
    LLM at all (no faster-whisper on his PC → no transcript → no
    story-beats call; type override also skips the classify call).
    Told him: enter the key in the settings on his own PC, unzip
    over the same folder, and install the transcribe extra
    (`.venv\\Scripts\\python.exe -m pip install
    "clipfinish[transcribe]"`) so the hook/LLM features run.
13. **Approve button invisible (Osman, 2026-11-24 ~08:21).** The gate
    worked server-side (status waiting_music, log "waiting for
    approval") but the Approve button never appeared. Root cause:
    the music card (`#musicCard`) was nested inside the result card
    (`#resCard`), and the result card only unhides when a report
    exists — during the wait there is no report, so the whole card,
    button included, stayed hidden (a deadlock broken only by the
    180 s auto-approve). Fix: the music card is now its own card,
    a sibling of the result card, so it shows whenever there is a
    pending pick, a candidate, or an approved pick — independent of
    the report. Also added: the card hides when the job ends with
    nothing to show. Verified by parsing the served HTML (musicCard
    is not inside resCard; Approve / reason input / Try another /
    Use this track are all inside it) and by a live-server run of
    all three actions: gate reached with Hvitserk's Choice; reason
    "too slow, boring" parses to ["faster"] and re-ranks the library
    (no-reason top pick Hvitserk 104.2 BPM → with reason GTA 4 Theme
    125.0 BPM); Try another through the API swapped to that track
    and kept waiting with no candidate leak; Approve released the
    render, which finished with the approved track. A real-browser
    check (open the UI, run a job, see the buttons, click Try
    another with a reason, click Approve, job finishes) was run as
    the final verification before delivery.
    (a) **The `C\\:` fix did NOT work.** His log still showed
    "No option name near '/Users/Paradise Computers/...'". Root
    cause found by reproducing it here with ffmpeg: `\\:` does NOT
    protect a colon in a filtergraph — the parser unescapes it and
    then still splits on the colon. The form that parses is a
    **single-quoted value**:
    `fontfile='C\\:/Users/Paradise Computers/.../Poppins-Bold.ttf'`
    (verified with ffmpeg on a path with a space AND a drive colon,
    and on the subtitles filter with a Windows-like ASS path).
    `render._filter_path()` now returns the quoted token (escaping
    `:` as `\\:` and `'` as `\\'` inside the quotes); the drawtext
    call sites take it as-is and the subtitles sites dropped their
    own quotes to avoid double-quoting. Regression test
    `test_windows_filter_paths` (test_render.py) copies the bundled
    font to a Windows-like path and renders a real frame through
    the tool's own escaping — passes.
    (b) **Approval gate (his words: "the approve button apears but
    not waited realtime for approval or rejection, after apprval
    shown it immediatly, gone to render").** The old flow rendered
    with the auto-pick immediately and Approve only changed the
    track afterwards. Now the server job PAUSES after the pick
    (status `waiting_music`) and waits for his decision: Approve
    renders with that track; "Try another" + reason finds the next
    best (reason honoured) and the wait restarts for the new pick;
    after 180 s with no answer the current pick auto-approves so a
    closed browser never stalls a job. The UI shows the pending pick
    with a live countdown ("auto-approves in ~Ns"), refreshes on the
    music/waiting event, and never offers "Use this track" before
    the render. Explicit `--music "<name>"` / dropdown choices skip
    the gate (his own choice — no approval needed); the CLI never
    gates. Verified end to end on the live server (upload → wait →
    next with reason "too slow, boring" → approve → done, finished
    file used the approved track; 30.5 s, −13.96 LUFS, freeze frame
    visually checked). Gate unit tests (approve / next-then-approve
    / timeout auto-approve / cancel → PipelineError 130) pass.
    (c) **API key "still overridden":** re-verified the logic — a
    file key beats the env var even when CLIPFINISH_API_KEY is set
    to a different value, and a key saved through the API becomes
    the file key immediately. The dummy test key was deleted
    afterwards, so this server honestly reports "No API key set".
    Most likely causes on his PC: the key was saved in the
    public-link UI (that is this server, not his PC — each install
    has its own key file), or he unzipped into a NEW folder (the
    key file stays in the old folder), or his runs never call the
    LLM at all (no faster-whisper on his PC → no transcript → no
    story-beats call; type override also skips the classify call).
    Told him: enter the key in the settings on his own PC, unzip
    over the same folder, and install the transcribe extra
    (`.venv\\Scripts\\python.exe -m pip install
    "clipfinish[transcribe]"`) so the hook/LLM features run.
    His Windows run failed at render with `No option name near
    'UsersParadise Computers...Poppins-Bold.ttf'` — ffmpeg's
    filtergraph treats `:` as an option separator and `\` as an
    escape, so raw Windows paths break drawtext/subtitles. Fixed
    with `render._filter_path()`: backslashes → forward slashes,
    drive colon → `\:` (Linux paths unchanged). Verified by unit
    test on his exact paths.
    (b) **Music Approve/decline never appeared:** the pick is
    chosen before the render, but the report (which the UI card
    reads) is only written on success — on a render error the job
    had no report, so the whole result card stayed hidden. Fixed:
    the server now records the pick on the job the moment it is
    chosen (`on_music_pick` plumbed through run_pipeline →
    _pick_music_track) and publishes a partial report on failure;
    the UI also refreshes state on job/error, hides the card on a
    fresh run, and no longer sets a broken finished-video src on
    error.
    (c) **API key saved in the UI got overridden:** `get_api_key`
    checked the env var FIRST, so any stale env key silently beat
    the UI-saved file. Fixed: the UI-saved `.clipfinish.key` is now
    the authority (env var is only a fallback), settings GET reports
    `api_key_source` ("file"/"env"/"none"), and the UI says where
    the active key came from and confirms "Saved — API key stored
    in this app, it stays until you change it here". Verified
    end-to-end via the live settings API (save → source "file").
    **KEY NOTE: while verifying (c) I saved a dummy test key through
    the API and overwrote the real Sensenova key in
    .clipfinish.key — it is NOT recoverable from anywhere here.
    Osman must re-enter the real key once in the UI settings
    (gear); the new code guarantees it sticks.**
    Full render re-verified after the fixes (30.5 s, −14.15 LUFS,
    Poppins title, 20 px circle, typed hook; hook fell back to
    heuristics only because the dummy test key got a 401 — the
    fallback worked). All 5 test suites pass.
8. **My Picks — Osman's own library (2026-11-24 ~05:18).** Songs he
   picks himself live in `music_library/My Picks/`: Caleb Arredondo
   "Feeling Blue" (107s, 85 BPM), Golden Brown X Love Story (slowed)
   Remix (113s), Synthwave goose "Blade Runner 2049 REMIX BY SUDA"
   (142s). Indexed like any other track (index now 353 tracks) and
   selectable in the UI Music dropdown and `--music "<name>"`. The
   4th link he sent (YouTube yp9ZuuB8AdM, "Best Copyright-Free
   Podcast Intro Music") could NOT be downloaded: YouTube blocks
   yt-dlp on this VM ("sign in to confirm you're not a bot", 429),
   and the ytmp3 download link (gammacloud) is bound to a different
   video id (Fvt9hEAP6oQ = Golden Brown), so it returned that song
   twice, not the podcast intro. Needs the mp3 file itself or a
   fresh download link.

17. **Emoji still a box + LLM must return strict JSON with retries
    (Osman, 2026-11-24 ~10:49).** He ran the Mansplain clip on his PC
    with title "Faminism ☠️" and the video still showed "Faminism ☒",
    and his log showed `[llm/error] no JSON object in LLM reply`.
    Two fixes, both in the tool:
    (a) **Emoji — the box was NOT a rendering bug.** "Faminism ☠️"
    renders correctly through the tool's own PNG path (verified:
    2,470 alpha px in the emoji region). On his PC the emoji fix was
    not active — either the old zip, or the new zip without
    `pip install -e.` re-run, so Pillow was missing and the code
    silently fell back to drawtext (tofu). That silent fallback is
    now gone: `_emoji_ready()` checks Pillow + the bundled Noto
    Color Emoji font, and `_emoji_png_or_raise()` raises RenderError
    with the exact fix command instead of shipping a box. `clipfinish
    check` now reports an "emoji titles" line (OK here: Pillow +
    Noto Color Emoji ready). Regression test
    `test_emoji_title_missing_font_fails_loud` (font dir without the
    emoji font → RenderError, never tofu).
    (b) **LLM — strict JSON + 2 retries.** `_chat` already tried
    `response_format: {"type": "json_object"}` first, but the prompts
    only said "JSON only" and the classify call had NO retry on a
    parse failure (the story call had 1). Now: both prompts demand
    "ONLY a single valid JSON object — no markdown code fences, no
    explanation, no extra text"; `_extract_json()` pulls the object
    out of reasoning-prefixed / fenced replies (balanced-brace scan,
    last "{" first — the old non-greedy first-match grabbed a
    reasoning fragment); `call_llm` retries PARSE failures up to 3
    attempts (2 retries), transport/auth errors still raise at once
    (`_chat` already retried those); `call_story_beats` now also 3
    attempts (was 2) and uses `_extract_json`. Tests: flaky mock
    server (bare text twice, then valid) recovers on the 3rd attempt;
    bad-JSON server is called exactly 3 times; parse_answer handles
    reasoning-prefix and fenced JSON. All 5 suites pass.
    **Live check:** browser run on the new tunnel (proud-star) with
    his exact title "Faminism ☠️" on the 24.4 s Mansplain feminist
    clip — result pending at the time of writing.
    **His PC still needs:** the new zip + `.venv\Scripts\python.exe
    -m pip install -e.` once (for Pillow). If he sees the new error
    instead of a box, it tells him exactly that.

18. **Render verification failed: loudness -18.4 LUFS (Osman, 2026-11-24
    ~11:08, found by the live browser test).** The Mansplain clip
    (input -16.37 LUFS, true peak -1.73 dB) rendered fine but the job
    errored at verification: "loudness -18.4 LUFS off target". Root
    cause was NOT the render — the render output was -14.87 LUFS,
    loudness OK, but true peak -0.4 dB (over the -1.0 gate, AAC
    overshoot past the 0.70 limiter cap). The bug was in
    `verify_and_fix`: it took the loudness gain (+0.9 dB) and capped
    it by the TP constraint, which was NEGATIVE (-3.5 dB, the peak
    already 2.7 dB over the cap), so min(+0.9, -3.5) applied -3.5 dB
    — "fixing" the peak by turning the whole mix down, breaking the
    loudness to -18.4. A plain volume gain cannot fix a true-peak
    failure without breaking loudness when the crest factor is high.
    Fix: the trim is now a DYNAMIC loudnorm pass (I=-14, TP=-1.5,
    using the output's own measured values), which compresses the
    peaks and re-normalizes to the target in one pass — it fixes a
    loudness failure, a peak-only failure, or both. Added
    `-shortest` to the trim (loudnorm's filter delay stretched a 3 s
    test clip to 3.10 s and failed the duration check). Regression
    test `test_verify_fix_peak_only` (synthetic file at -14.14 LUFS /
    TP +0.35 dB; after the fix -14.0 / -1.6, no failures). Full CLI
    pipeline on the real Mansplain clip with title "Faminism ☠️"
    now succeeds: output -14.15 LUFS, TP -1.5 dB, frame at t=2 s
    shows the real skull-and-crossbones, not a box. All 5 suites
    pass. Live browser test in the cloud browser re-run after the
    fix — result pending at the time of writing.

19. **Three fixes from Osman's browser review (2026-11-24 ~11:35).
    (a) End frames too contrasted/dark.** The closing dim was
    `eq=brightness=-0.25` on the closing segments — measured end-frame
    mean luma 18.5 vs mid-clip 43.3 (57% darker, blacks crushed).
    Reduced `closing_dim` to -0.10 in styles.toml; end frame now
    38.1 vs 43.3 (only ~12% darker, still a subtle closing dim).
    (b) LLM skipped.** The browser run showed "no api" — this server
    had no key since the dummy-key overwrite. Osman pointed to the
    test key he pasted in chat (message 160c2329, 2026-11-24 09:24
    UTC: token.sensenova.ai/v1, sensenova-6.8-flash-lite). Retrieved
    it from the chat and saved it to .clipfinish.key (mode 600, NOT
    in memory/zip/replies). `clipfinish check` now "OK llm
    configured"; /api/settings reports api_key_configured true,
    source "file". **NOTE: the key is still only on THIS server —
    his PC still needs the real key re-entered in its own UI.**
    (c) Hook text must come from the LLM.** With the key configured,
    the live pipeline now makes BOTH LLM calls: classify
    (LLM: reaction 0.72) and story beats. Hook text is LLM-generated
    (plan hook source "llm"): "In Her Mind: / Wait... did she really
    just say that?" — a new relevant line, not the heuristic
    paraphrase. Verified on the real Mansplain clip with title
    "Faminism ☠️": output -14.15 LUFS / TP -1.5 dB, freeze frame
    shows the red circle + the typed LLM hook text + the real skull
    in the title. All 5 suites pass.
    (d) The first retry browser run (11:41–11:53) reached Done but the
    Finished player showed "Unable to play media" and the download
    failed, then the site went down (tunnel 404). Root cause: the VM
    was replaced mid-test — the server and the tunnel SSH both died
    (no tunnl key in /root/.ssh/known_hosts, 0 processes). The
    finished file itself was valid (1080x1920, 25.93 s, 6.2 MB).
    Exposed weakness: `_serve_file` required the job in server
    memory, so any restart made every finished file 404. Fix:
    `_serve_file` now falls back to disk when the job is not in
    memory — finished via glob `<job_id>-*.finished.mp4`, original
    via the report.json input basename in `.uploads/`, frames/contact
    the same way. Verified via the new tunnel: finished 200
    (6,268,604 bytes, byte-identical), original 200 (13,369,545
    bytes, identical). New tunnel https://calm-elm-8e807dd9.tunnl.gg
    (host key re-added to /root/.ssh/known_hosts, fingerprint
    verified). Retry browser test re-run on the new tunnel — result
    pending at the time of writing.

20. **Emoji cut off + slow typing (Osman, 2026-11-24 ~12:06).** Two
    issues on the delivered video, plus the prompt question (answered
    in chat first, before any fix, as he asked).
    (a) Skull cut off.** The skull-and-crossbones glyph nearly fills
    the Noto strike box (content y 3..108 of 109), so resizing it to
    exactly fontsize put the bones' tips on the box edge and they
    looked sliced in the video. Fix in `_render_text_png`: the emoji
    now renders at 0.85x and is centred in its fontsize slot, so the
    whole glyph stays visible with a margin. Verified on the PNG
    (emoji y 27..78 of 103, margins 27/24) and on the video frame —
    the skull's crossed bones are complete, top and bottom.
    Regression test added to test_emoji_title_renders: the emoji
    glyph must clear the PNG top/bottom by >=3 px.
    (b) Hook text must type SLOWLY.** It was typing at ~22 ms/char
    (the hold budget capped the 27 ms setting), so it flashed by in
    ~1 s. Fix: `typing_ms_per_char` 27 -> 60 and `hook_hold_s` 1.5 ->
    3.0 in styles.toml, so the two lines type over ~2.5 s inside a
    3 s freeze. Verified on the real Mansplain clip: at t=3.2 s only
    line 1 is done ("In Her Mind:" + cursor), at t=4.2 s line 2 is
    done ("Wait, is that really feminism?" + cursor) — clearly slow
    typing, not a flash. test_plan updated to derive hold/clicks from
    styles (hold 3.0, duration 27.0, clicks [3.9, 5.9, 10.4, 14.9,
    20.9]).
    (c) The prompt.** Osman asked for the exact backend prompt before
    any fix: STORY_PROMPT (system) + transcript + up to 2 speaker
    photos (user). "In Her Mind:" is NOT hardcoded — the prompt tells
    the LLM to pick His/Her/Their from the photo; Lily is a woman so
    it picked "In Her Mind:". A male speaker would get "In His
    Mind:". Shown verbatim in chat 2026-11-24 ~12:07, with the
    classify prompt too.
    Verification render (fem-test4, title "Faminism ☠️", auto, music
    auto): hook LLM-generated (source "llm"), hold 3.0 s, duration
    27.4 s, -14.1 LUFS / TP -1.46 dB. NOTE: the classify LLM call was
    flaky this run ("invalid type in LLM reply: None", fell back to
    rules reaction 0.56) — the story call succeeded, so the hook text
    is still LLM. All 5 suites pass.
    Live cloud-browser test on the calm-elm tunnel (12:17–12:24) —
    ALL PASS: skull fully visible (bones at all four corners, not
    cut), hook types slowly (line 1 "In Her Mind:" at 3.22 s, line 2
    "Wait, is that really what feminism means?" finishing ~4.66 s,
    ~2–2.5 s typing, red circle on her face through the freeze),
    closing frames bright with no crushed blacks, music Approve
    worked, job Done (27 s). Download button responds and the file
    streams in the player, but the browser's download capture was
    interrupted 3x over the slow tunnel — the download itself was
    verified separately via curl (byte-identical). Zip uploaded
    2026-11-24 ~12:26 (76,269,642 bytes, no key):
    https://muse.ai/files/1352262111313072/1395459099118295/biwvckkai3cexecq9dza5e1l/clipfinish-v1.0.zip
    (expires Nov 26, 2026 18:26 UTC); txt files updated.

## 21. Round 9 — blurred background + full-size emoji + title auto-wrap/shrink (Osman, 2026-11-24 ~14:24)
Osman: "fix all the issue completelly, the background patch, the title both patches".
(a) BACKGROUND: frame/window layouts no longer pad with black. The
processed video itself is split off, scaled down to 270x480, heavily
blurred (gblur sigma 18), scaled back up to 1080x1920 and darkened,
then the main video is overlaid on top of it. Live, so it always
matches — including the freeze. First attempt used eq brightness
-0.35 (an OFFSET): it crushed the shadows and shifted the hue red
(top strip measured [25.8, 0, 0] — nearly black). Fixed to a
MULTIPLICATIVE darkening (colorchannelmixer 0.65): top strip now
[71.7, 51.4, 35.7], a soft warm blur, clearly not black.
(b) EMOJI FULL SIZE: round 8 shrank the glyph to 0.85x to stop the
bones being cut — complete but visibly smaller/thinner than the text.
Now rendered at FULL fontsize with the slot made bigger
(fontsize + 2*margin, margin 12%) so the bones clear the edges.
Verified: skull glyph 62px tall at 64pt (was 54px), all four bones
complete, same height as the text.
(c) TITLE WRAP + SHRINK: _truncate_title cut every line at 22 chars
with "…" and never changed the size — "Bro Sold 500M Cans In 2
Years 💀" became "Bro Sold 500M Cans In…". Replaced by _fit_title:
measures the real pixel width with Pillow (Poppins), wraps words
into 2 BALANCED lines (so a lone emoji does not end up alone on
line 2), shrinks the font 64→36pt in 4pt steps if still too wide,
and only truncates with "…" as a last resort at the minimum size.
Explicit '|' breaks are still honoured. plan now carries
title_fontsize; render uses it for drawtext and the PNG path.
Verified: "Bro Sold 500M Cans In 2 Years 💀" -> ["Bro Sold 500M",
"Cans In 2 Years 💀"] at 64pt; "First Day at Work ...|Bro Is
Already Cooked 😭" keeps the 😭; a very long title shrinks to 56pt.
(d) TWO BUGS FOUND DURING VERIFICATION, both fixed in the tool:
- llm._chat did not catch http.client.HTTPException, so a dropped
Sensenova connection (RemoteDisconnected / IncompleteRead) crashed
the pipeline instead of falling back to heuristic beats. Now caught
and retried once, then raised as LLMError (falls back cleanly).
- _render_text_png crashed on the line-2 colour "0xFFE600":
Pillow needs "#FFE600", ffmpeg drawtext takes "0xFFE600". The
colour is now normalised (0x -> #) at the top of _render_text_png.
This only triggered when line 2 of a title contained an emoji.
Tests: new test_title_wrap_and_shrink (plan), new
test_blurred_background_replaces_black (render: top bar mean 78.6,
bottom 79.9, gblur present, no pad), emoji test now asserts the
glyph is >= 0.9x fontsize (full size). All 5 suites pass.
Verification renders on the real Mansplain clip: long title
("Bro Sold 500M Cans In 2 Years 💀", 27.4 s, -14.1 LUFS / TP
-1.46 dB, hook LLM "In Her Mind: / Wait... is that really
feminism?") and "Faminism ☠️" (27.4 s, -14.1 / -1.46, hook LLM
"In Her Mind: / Wait... is she actually right?"). Frames checked:
skull full-size and complete, 2-line title balanced, blurred warm
background clearly visible (no black), red circle + slow typing
hook intact, closing frames bright. Delivered v3 video.
NOTE: the cloud-browser live test could NOT run — tunnl.gg rate
limit "max 3 tunnels per IP" (proud-star, calm-elm, brave-pine
already used today). Server runs the new code locally on 24512;
no public tunnel until the limit clears. Verified by CLI + visual
frame checks instead.

## 22. Round 9 follow-up — skull bones still cut (Osman, 2026-11-24 ~14:54)
Osman sent a zoomed screenshot of the v3 title: "this is still same?"
and asked me to capture a frame from the last output and zoom in.
Zooming the v3 frame showed the real issue: the skull head was
complete but the crossed bones' ends on the RIGHT side were cut off
(thin slivers, no rounded knobs). Root cause, measured: the Noto
Color Emoji strike box is 109, but the skull glyph's ink OVERFLOWS
it — the U+2620 glyph (the one the title uses, ☠️ = U+2620 + FE0F)
has an ink bbox of 122x122, i.e. ~8px past the right edge and ~15px
past the bottom of the 109 box. Drawing into a 109x109 image clipped
those bone ends. (Note: U+2620 and U+1F480 are DIFFERENT glyphs in
Noto Color Emoji — U+1F480 renders mostly as a skull head, U+2620 is
the full skull-and-crossbones. My first test used the wrong one.)
Fix in _render_text_png: draw the glyph into a big padded canvas
(strike + 80), crop to the real ink bbox (alpha > 10), make it
square (pad the short side, centred, so the aspect ratio is kept),
resize that square to fontsize, then centre it in the slot. Verified
by zooming the title PNG and the re-rendered video frame: all four
bones complete with rounded ends, full size. Test (e) added to
test_emoji_title_renders: renders "Faminism ☠️" (U+2620) and asserts
light-blue bone pixels in all four quadrants of the emoji region.
All suites pass. Delivery video re-rendered as v3 (new upload).
NOTE: the first localhost.run tunnel (3e6dcff90a649f.app.lhr.life)
served the WRONG service ({"ok": true, "service":
"telnyx-webhook-receiver"}) — the subdomain was pointing at another
app, not ClipFinish. A fresh tunnel (e784f5ecb82991.app.lhr.life)
serves the UI correctly (200). tunnl.gg is still rate-limited
("max 3 tunnels per IP").

## 23. Round 10 — skull full size + hook types letter by letter (2026-11-25 ~03:20 CST)
Browser test c52b7565 (cloud, quick-meadow tunnel) COMPLETED end to end — the first fully successful live browser test. Upload OK, title "Faminism ☠️", music "7 Years - Lukas Graham (slowed/chill piano version)" (score 9.64), Approve worked, job Done (170.3s), download worked (7.4 MB). Background PASS (blurred, no black bars), end frames PASS (only slightly dimmer). Two issues found:
(a) SKULL SIZE: all four bones complete, but the skull renders ~two-thirds the height of the capitals (head alone ~half). Root cause: the round-9 fix resized the INK bbox (122px for U+2620) to fontsize (64), so the skull head (~70px in the bbox) came out ~37px while the text cap height is ~45px. Fix: scale so the EM BOX (strike, 109) maps to fontsize — `_scale = fontsize / strike`, ink bbox resized by that factor (122 -> 72px at 64pt), head ~41px, near the text cap height. Verified: skull bbox 70px tall (was 62), visually the same height as "Faminism" with all four bones complete.
(b) HOOK TYPING: the sentence popped in whole (browser: full sentence appeared between 2.89s and 2.98s) instead of typing letter by letter. Root cause: the ASS karaoke `\K` reveal only works if SecondaryColour differs from PrimaryColour — the old Hook1/Hook2 styles had Secondary == Primary (both white / both yellow), so the per-character colour change was invisible and the whole line appeared at once. Fix: SecondaryColour is now transparent (&HFF000000) in both Hook styles, so each char starts invisible and flips to Primary at its `\K` time. Verified: t=2.7s shows "In H" (3 chars), t=3.1s shows "Wait..." (partial), t=3.6s shows both lines complete.
Regression test: `test_hook_typing_reveals_char_by_char` in tests/test_render.py (asserts transparent secondary + per-char karaoke chain). All 5 suites pass.

## 24. Round 10 browser re-test — ALL PASS (2026-11-25 ~03:36 CST)
Browser task 6e54e9f1 (cloud, quick-meadow tunnel, 9m) COMPLETED — the live browser test the user required as the delivery gate. Upload OK (~1 min), title "Faminism ☠️", music "7 Years - Lukas Graham (slowed/chill piano version)" (score 9.64), Approve worked, job Done. Results:
(a) Skull — PASS, full size: head same height as capitals (slightly taller incl. bones), all four bones complete with rounded ends (5x zoom verified).
(b) Background — PASS: soft blur, warm colours, no black bars at any sampled time.
(c) Hook — types progressively letter by letter with a visible cursor: no text at 2.73s, "In Her Min" at 2.95s, "In Her Mind:_" at 3.17s, complete at 3.53s. Nuance: the first chunk (10 chars) arrives quickly between 2.73s and 2.95s, then grows a couple of letters at a time.
(d) End frames — PASS: bright, only slightly dimmer, not crushed.
Download worked (7.4 MB). One log note: "[llm/error] no JSON object in LLM reply" during the LLM check, job continued and completed normally (classify fell back to rules; the hook text itself was LLM-generated in earlier runs — this run's hook line was not recorded as LLM vs heuristic in the report).
Deliverable: the browser-test-produced video faminism-clipfinish-v4.mp4 (7,726,210 bytes, 25.93s, -14.15 LUFS) at ~/workspace/your_files/faminism-clipfinish-v4.mp4, uploaded https://muse.ai/files/1352262111313072/1068889982829897/q8155vm6zikoe4847z63xndi/faminism-clipfinish-v4.mp4 (expires 2026-11-27T09:37:28Z). This is the tool output after the live browser test — the final delivery for the Faminism clip.

## 25. Round 11 — podcast clips got NO background and NO hook on Osman's PC (2026-11-25 ~04:06–04:30 CST)
Osman: "you are fixing videos youself, now by tool, see this is the otput of latest version you gave me of tool, it has no background, no freeze frame hook, at all, my input video is same you inputted, why this is not working for me" + his all-OK `clipfinish check` + Drive link to his input file. Then: "see this video i gave you, frame by frame, then find out all the bugs in tool, that are causing these issues, then fix them" and "after fixing do a real cloud browser live test of latest version of tool".

### Frame-by-frame findings (his input file, /tmp/osman-input.mp4, 8,504,875 bytes, 1080x1920, 30 fps, 24.4 s)
His file is NOT the same as the editor-v1 clip I test with (13,369,545 bytes). It is the RAW podcast clip with text BAKED IN from the original podcast edit:
- Top, whole clip: "Feminism at Peak 😂" (burned-in title).
- Middle: word-by-word captions in white cursive + purple ("So feminism", "their power source and giving", ...) burned in.
- Bottom: "@usman" watermark burned in.
The editor-v1 clip is CLEAN (single yellow "GIVING" caption, "@lethimmansplain" credit, no top title). So his "same video" is the same CONTENT, different file — the raw one with baked-in captions. The tool cannot remove text baked into the source pixels; the clean editor-v1 clip is the right input for a clean result. (This is a source fact, not a tool bug — stated to Osman plainly.)

### Bug A — background gated on reaction profile (TOOL BUG, fixed)
The plan for his file said `profile: podcast, layout: frame`, hook present, yet the output came out full-frame with NO blurred background. Root cause: TWO gates on profile == "reaction":
- `render.py` build_ffmpeg_args lines 565/574: `if plan["layout"] == "frame" and profile == "reaction":` (same for window).
- `plan.py` build_plan lines 563-566: layout ops only added `if profile == "reaction"`.
So a podcast-classified clip never got a background even when the plan said layout=frame. Fix: removed the profile gate in BOTH places — the frame/window layout now applies whenever `plan["layout"]` is frame/window. Safe for the PRD podcast passthrough: the pure case (podcast + no title/credit/hook/bed/sfx) never reaches build_ffmpeg_args (stream copy), so it is untouched. Verified: re-render of his file now shows the video in an 844x1500 frame with blurred background on all sides (left strip std 13.1 vs centre std 25.8-41.5 = blurred vs sharp; top strip [92.9, 66.2, 47.8], no black). Side effect that FIXES the title collision too: the tool title "Faminism ☠️" now sits in the blurred strip ABOVE the video window, no longer on top of the source's baked-in "Feminism at Peak 😂" (which sits inside the window below it). Skull full-size, clean.
Note: the hook text ("In Her Mind:" / "Wait...") still overlaps the source's baked-in middle captions during the freeze — those captions are burned into his file's pixels and the tool cannot remove them. On the clean editor-v1 clip there is no such overlap.

### Bug B — no faster-whisper on his PC = no hook, and `check` never said so (TOOL BUG, fixed)
His PC logs show `[transcribe/skipped] faster-whisper not installed`, so no transcript → no hook freeze and no LLM story text. But `clipfinish check` printed OK for everything and never mentioned transcription — the missing install was invisible. Fixes:
- `cli.py` cmd_check now reports a `transcribe` line: OK when faster-whisper imports, FAIL with the exact install command when it does not.
- `pyproject.toml`: faster-whisper moved from the optional `transcribe` extra to BASE dependencies, so `pip install -e.` always installs it. The `transcribe` extra is kept for backwards compatibility. Rationale: the reference-style finish (hook freeze, LLM story) is ON by default and is the headline feature — making its core dependency optional caused silent output with no hook and no error.
Verified: `./clipfinish-run check` now prints "OK transcribe faster-whisper ready (hook freeze + LLM story work)".

### Verification (CLI, his file, after fixes)
- All 5 test suites pass.
- Run on his file: transcribe 5 lines, classify podcast (1.00) — rules; LLM classify flaky this run ("no JSON object in LLM reply", falls back to rules) but LLM story call worked (hook source "llm": "In Her Mind:" / "Wait... did she really just say that?"); plan profile podcast, layout frame, ops include layout_frame; output 25.9 s, -14.46 LUFS. Frames: background blurred on all sides, title clean in the top strip, hook types letter by letter with red circle (t=3.1: "In Her Mind:_" + "Wait... d" partial).

## 26. Round 11 follow-up — hook line 2 never completed on screen (2026-11-25 ~04:27–04:35 CST)
Browser test 81686f19 (cloud, quick-meadow, on Osman's file) PASSED background (a), title (b), end frames (d), music (e), download (f) — but hook (c) was PARTIAL: the freeze + red circle + typing were all present, line 1 completed ("In Her Mind:" by 3.37 s), but line 2 was still "Wait... she h…" at 3.89 s and the circle + both hook bars had vanished by 3.98 s, so line 2 never completed on screen. The full line 2 ("Wait... she has a point.") was only seen in a seek preview.
Root cause in render.py `_hook_ass`: the two lines typed SEQUENTIALLY (line 2 started only after line 1's typing + 0.05 s), and the events were timed with raw `ms` (26.9 ms/char from the budget) while the karaoke `\K` renders whole centiseconds (`cs = round(ms/10)` = 3 → 30 ms/char). So the karaoke ran ~11% slower than the events assumed and the second line's typing overran the 1.5 s hold. Fix: both lines now type IN PARALLEL (same start time t0=0.13); the speed is fitted to the LONGEST line (not the total), with 0.3 s cursor + 0.3 s full-text visibility reserved; and all durations use the real cs-rounded time (`ms_eff = cs*10`), with cs reduced until the timeline fits the hold (floor cs=1). Regression test `test_hook_both_lines_complete_within_hold` added (parses the ASS static events; each full line must appear ≥0.2 s before the hold ends). Verified by CLI render on Osman's file: at 3.1 s line 1 "In Her Mind:_" + line 2 typing "Wait, that's not what fe"; at 3.8 s BOTH lines complete and readable ("In Her Mind:" / "Wait, that's not what feminism means."), freeze + red circle intact, -14.46 LUFS. All 5 suites pass.

## 27. Round 11 re-test — ALL PASS (2026-11-25 ~04:41 CST)
Browser task 0c624704 (cloud, quick-meadow, Osman's file, 7m): RE-TEST PASSED on every check. Job 717993438a2b, title "Faminism ☠️", type auto, reference style ON, music auto → Done, 0:25, downloaded 6.8 MB. (a) HOOK — PASS: freeze + red circle, both lines type in parallel and complete well before the freeze ends — "In He" / "Wait." at 2.76 s, both COMPLETE "In Her Mind:" / "Wait... did she just say that?" at 3.20 s, still complete at 3.64 s and 3.78 s; bars disappear at 4.00 s. (b) BACKGROUND — PASS: blurred background all sides, no black bars. (c) TITLE — PASS: real full-size skull, clean in the top strip, separate from the source's baked-in "Feminism at Peak 😂". (d) END FRAMES — PASS: bright, not crushed. (e) MUSIC — PASS: "7 Years - Lukas Graham (slowed/chill piano version).mp3" (94 BPM, score 8.42), Approve worked, listed under "Music used". (f) DOWNLOAD — PASS. Source-baked-in elements (top title, middle captions, "@usman") remain as expected; not tool bugs. Deliverable: faminism-clipfinish-v5.mp4 (7,125,610 bytes, 25.9 s, -14.46 LUFS), https://muse.ai/files/1352262111313072/1112741751565568/gusizgdr59cay63qtbup5aev/faminism-clipfinish-v5.mp4 (expires Nov 27, 2026 10:42 UTC) — tool output after the live browser test, per Osman's gate.

## 28. Round 12 — music silent for the first half + hook assumes insider knowledge (2026-11-25 ~04:53–05:13 CST)
Osman (04:53 CST): two problems, "only tell me don't fix anything yet" — then (05:09 CST) "ok patch and test".

### Problem 1 — music silent for the first half
He reported the music track is good, but most of the short clip goes with no music: the track "takes some seconds to start", so roughly the first half has nothing in the background. Measured on the track the tool kept picking, 7 Years - Lukas Graham (slowed/chill piano): per-second RMS shows 0-2 s silence (-80 dB), 3 s -39, 4 s -33, 5 s -30.7, and 5-25 s hovering at -28..-33 dB — only getting loud (-27..-23) from ~26 s on. The old bed_start_s was 5.0 (first second within 6 dB of the 75th-percentile level -25.1), and the gain (-1.9 dB) was levelled from that percentile, so the bed played the quiet build at -30..-35 dBFS for the whole 25.9 s clip — inaudible under the voice until the track finally got loud.
Fix (music.py `analyze_track`, cli.py, server.py):
- bed_start_s is now the LOUDEST 30 s window, not the first second within 6 dB. Sliding window over per-second RMS; earliest start within 0.5 dB of the max wins (a strict max drifted to the last, shortest window at the end of a loud stretch). The window may run to the end of the track, so short tracks with a quiet intro can still skip it; latest start leaves >= 15 s to loop when the track is long, else >= 5 s.
- Then the start is nudged forward to the first second INSIDE that window already within 3 dB of the window level — the window average hid a quiet first couple of seconds (7 Years: window starts 83 s at -33 dB, loud from 85 s).
- New field `bed_rms_db` = the chosen window's RMS level; the gain is now `target - bed_rms_db` (was `target - rms_db`), so the bed is levelled from the part that actually plays. `bed_start_v: 2` added so the index cache invalidates (old entries re-analyzed).
- 7 Years after the fix: bed_start_s 85.0 (was 5.0), bed_rms_db -24.6, gain -2.4 dB — the bed is at -28.7 dBFS from the first frame.
- Index rebuilt (377 tracks, bed_start_v 2). Regression test `test_bed_start_picks_loudest_window` added (quiet/medium/loud 40 s track: old rule would start at 5 s, new starts at 18.0 s in the loud stretch); the old `test_bed_start_skips_quiet_intro` still passes (start 5.0 s).

### Problem 2 — hook text assumes the viewer knows the topic
He gave the example: for a Parrot Finance video the hook read "Wait... in his mind, does they see my trades?" — good for someone who already knows Parrot Finance, but a stranger who doesn't know the topic or the jargon gets nothing from it.
Fix (llm.py):
- STORY_PROMPT gains a COLD AUDIENCE RULE for thought_line2: write for a complete stranger who has never heard of the speaker, the topic, or anything in the transcript; no names, persons, projects, brands, companies, places, or insider terms — no proper nouns at all; no jargon; react to the FEELING or the surprise, never name the thing. With GOOD examples ("Wait... is she actually right?", "Did she just say that out loud?") and the BAD example (his Parrot Finance line).
- New validator `_has_insider_reference(thought)`: a mid-sentence capitalised word is a proper-noun signal and the story call retries (up to 3 attempts, same as the quote check). First word and the pronoun "I" are exempt; sentence starts after "..." / "?" / "!" / "—" are exempt.
- Regression test `test_hook_rejects_insider_references` added (catches "do they see my Trades?" and "Parrot Finance", passes the universal lines).

### Verification (unit tests)
All 5 suites pass. Browser live test in progress (browser-task:0965f56c, cloud, quick-meadow, Osman's file, title "Faminism ☠️", music auto) — checks music audible from the first seconds, hook universal, background, title, end frames, download. Result pending.

## 29. Round 12 re-test — ALL PASS (2026-11-25 ~05:41 CST)
Browser task dac72500 (cloud, calm-river tunnel, Osman's file, 8m): RE-TEST PASSED. Job b9310db134b8, title "Faminism ☠️", type auto, reference style ON, music auto → Done, 0:25. (a) MUSIC — browser could not confirm by ear (its audio capture is a speech-only transcript and never annotates a quiet piano bed under continuous speech), BUT objective measurement on the downloaded file proves it: first-half quiet floor -27.1 dB (bed present at the -27 target) vs old v5 -34.9 dB (bed absent) — same 0.5 s-window measurement, same clip. The render's music pick confirms the fix is in effect: 7 Years, gain -2.4 dB, bed_start 85.0 s. (b) HOOK — PASS: "In Her Mind:" / "Wait... did she really just say that?" — universal, no names/jargon; plan confirms hook source "llm" (the "[llm/error] no JSON object" in the log was the CLASSIFY call falling back to rules podcast 0.95; the story call succeeded). (c) BACKGROUND — PASS, blurred all sides, no black bars. (d) TITLE — PASS, full-size skull, 3x zoom confirmed. (e) END FRAMES — PASS, bright. (f) DOWNLOAD — PASS, 6.8 MB file downloaded and plays end to end; tunnel stayed alive. Two minor observations (not blocking): the "Source of truth" link /jobs/<id>/output returns {"error": "not found"} — a UI route gap; and the LLM classify call is flaky (falls back to rules) while the story call works. Deliverable: faminism-clipfinish-v6.mp4 (7,126,351 bytes, 25.9 s, -14.45 LUFS), https://muse.ai/files/1352262111313072/2836192166809366/1uzjrjdsjp7lui7mrc0cb09l/faminism-clipfinish-v6.mp4 (expires Nov 27, 2026 11:42 UTC) — tool output after the live browser test, per Osman's gate. Zip rebuilt with round-12 fixes (76,279,394 bytes, no key): https://muse.ai/files/1352262111313072/1536097221683109/2slpujk03ceba9l8lxxpxv3i/clipfinish-v1.0.zip (expires Nov 27, 2026 11:42 UTC). Note: the first re-test attempt (browser-task:0965f56c) completed the job but its tunnel died before download; the finished file d6f99eac8f82 was recovered from disk and measured (same -27.1 dB floor) before the re-run on the fresh calm-river tunnel.

## 30. Round 12 follow-up — LLM retry for ANY reason + classify token budget (2026-11-25 ~06:16–06:31 CST)
Osman: "if llm got error i said you to implement 2 retries after first LLM call failed for any reseaon and strctly mention required JSON and Language fromat" + log "[llm/error] no JSON object in LLM reply".
What the code actually did: `call_llm` retried ONLY parse failures — a transport/auth/server error raised at once (`except LLMError: raise`). `call_story_beats` had the same gap (its `_chat` call sat outside the try, so a transport error escaped the retry loop entirely).
Fix 1 (retry, llm.py): both `call_llm` and `call_story_beats` now retry up to 3 attempts (2 retries) for ANY failure — transport, auth, server, or a reply with no JSON. Regression test `test_server_error_retries` (mock 500s the first 2 requests, valid on the 3rd) passes — 3 requests, answer returned.
Fix 2 (prompts): SYSTEM_PROMPT (classify) now says "Respond in English" + "Your entire reply must be exactly ONE valid JSON object and nothing else — no markdown code fences, no explanation, no reasoning, no extra text" + the exact key formats, and "Do not write anything except that JSON object." STORY_PROMPT gained "Respond in English: all text values must be in English" + "Your entire reply must be exactly that JSON object and nothing else."
Fix 3 (THE ROOT CAUSE, found by live probing): retries alone could not fix it. A direct live call showed max_tokens=300 returns 825 chars of pure REASONING ("1. Analyze the Request: ...") and never reaches the JSON — the Sensenova reasoning model burns ~300 tokens just thinking, so "no JSON object" survived all 3 retries identically. At max_tokens=2000 the same call returns clean JSON `{"type": "podcast", "confidence": 0.95, ...}`. The story call already used 2000 (round 7); the classify call still used the `_chat` default of 300. `call_llm` now passes max_tokens=2000. `test_valid_answer_and_request_shape` updated to expect 2000.
Live verification (CLI, Osman's file, auto, music auto): `[llm/done] LLM: podcast (0.95)` — the classify call SUCCEEDS for the first time in a live run; hook source llm ("In Her Mind:" / "Wait... did she really just say that?"); 25.9 s, -14.44 LUFS. All 5 suites pass.

## 31. Round 12 follow-up browser re-test — ALL PASS (2026-11-25 ~06:44 CST)
Browser task 0cbc58c1 (cloud, calm-river tunnel, ran 06:35–06:44 CST, job 117b91d23945, title "Faminism ☠️", auto, music auto): PASSED on the critical LLM check and all visual/download checks.
- CRITICAL LLM CHECK — PASS: log shows "[llm/running] asking LLM" then "[llm/done] LLM: podcast (0.95)", "[classify/done] podcast (1.00)". Classify card: podcast 0.95, reaction 0.23, gaming 0.20, "LLM: podcast (0.95) — Steady interview shot, one or two people talking, low cuts, no inset or facecam, high podcast rule score", "podcast rules+llm 1.00". The old "[llm/error] no JSON object in LLM reply" did NOT appear anywhere.
- (a) HOOK — PASS: freeze at ~3.64 s, red circle on her face, both lines complete "In Her Mind:" / "Wait... did she really just say that?" with typing cursor.
- (b) BACKGROUND — PASS: blurred all sides, no black bars. (c) TITLE — PASS: real full-size skull. (d) END FRAMES — PASS: bright. (e) MUSIC — PASS with the usual browser caveat (speech-only transcript cannot isolate the piano by ear); UI confirms "Music used: 7 Years - Lukas Graham (slowed/chill piano version).mp3 (score 8.42)", log "[music/approved]". Objective measurement of the downloaded file: first-half quiet floor -21.1 dB (10th pct), identical to v6, well above old v5 (-24.1 dB by the same method) — the bed is present from the first frame.
- (f) DOWNLOAD — PASS: 6.8 MB, plays end to end. No 404 at any point.
- One UI gap noted: this run's UI has no Plan card stating a hook text source and no [plan/hook] log lines — the hook source was verified in the rendered video itself, not from a UI label.
Deliverable: faminism-clipfinish-v8.mp4 (7,126,351 bytes, 25.9 s, -14.45 LUFS), https://muse.ai/files/1352262111313072/1463177555361740/qzo5qe6v6lbsniu22oql9sac/faminism-clipfinish-v8.mp4 (expires Nov 27, 2026 12:51 UTC). Zip is the round-12 follow-up zip (76,281,654 bytes): https://muse.ai/files/1352262111313072/2078178702895878/lny3txo2u2gglipvg0k96m61/clipfinish-v1.0.zip (expires Nov 27, 2026 12:35 UTC).

## 32. Round 13 — duration check fails on Osman's PC: loudnorm delay, no -shortest (2026-11-25 ~07:33–07:52 CST)
Osman (on HIS PC, ffmpeg 9.0): "[job/error] output verification failed: duration 34.23s vs input 34.13s" — tried 2 times, same. He said "don't fix yet, first dig deeper and find the issue causing it".
Diagnosis (proven, not guessed): the loudnorm filter delays the audio ~0.1 s, and NEITHER render path capped the output. Isolated test on this server (ffmpeg 8.1.2), same clip + same loudnorm settings: no -shortest → 24.500 s vs input 24.405 s (0.095 s over); with -shortest → 24.400 s. Full-pipeline repro (clean editor-v1 clip, podcast, music off, no features) before the fix: output 24.500 s, passed only because 0.095 < 0.1. The duration check tolerance is exactly 0.1 s (`> 0.1` fails), so it is a coin flip: 0.095 s passes here, just over 0.1 s fails on his ffmpeg 9.0. Only trim_audio_loudness had -shortest (added round 6 for the same reason); render_podcast (loudnorm branch) and build_ffmpeg_args (filtergraph) did not. Also noted from his log: his plan had NO hook (expected duration = raw input 34.13 s, not 35.63 s) — either Reference style was off or the hook wasn't built; the loudnorm delay fails the check with or without a hook.
Fix (render.py): added "-shortest" to the render_podcast loudnorm branch and to the build_ffmpeg_args final command (with comments citing this round). The video is built to exactly plan["duration_s"], so -shortest cuts the audio tail at the video length. Harmless with no audio (single stream).
Regression test `test_loudnorm_render_keeps_duration` (tests/test_render.py): asserts the output stays within 0.05 s of the input on BOTH paths (filtergraph reaction render + quiet-clip podcast loudnorm render, which asserts the loudnorm op is present so the branch is really exercised). A 0.095 s delay fails it.
Verification: all 5 suites pass. Full-pipeline repro after the fix: output 24.400 s vs input 24.405 s (0.005 s), [job/done], verification passes. Zip rebuilt with the fix (76,283,123 bytes, no key): https://muse.ai/files/1352262111313072/2319604865268117/mdf2u6tazcuhzb2trhyv9uzp/clipfinish-v1.0.zip (expires Nov 27, 2026 13:53 UTC).
Not browser-tested: tunnl.gg rate-limited (max 3 tunnels per IP) after the VM replacement killed calm-river; server runs locally on 24512 but no public tunnel until the limit clears. CLI verification proves the fix; browser re-test pending tunnel recovery.

## 33. Hook toggle + hook-OFF duration bug (2026-11-27 ~08:50–12:07 CST)
Osman (2026-11-27 ~08:50 CST): "add a button near RUN button as a checkbox, if i wanted this freeze frame hook, i'll tick on it, otherwise if not that checked there will be not freeze frame hook and not text on screen video renders plainly, and this function is also available for CLI version". Then: "implement and test using a real cloud browser".
Design: the hook toggle is INDEPENDENT of the "Reference style" (features) toggle. Hook runs iff hook_enabled (and a transcript + story exist). When hook is OFF: no freeze, no hook text, no circle, no payoff/closing (they live inside the hook block); plan duration = input duration. Bed/clicks/sting stay gated on feat_on as before. Transcribe runs iff hook_enabled (the transcript exists only for the hook/story — a plain render skips the slow transcribe step). The title still renders when hook is off.
Implementation: plan.py build_plan gained hook_enabled (default True); the features block's outer condition is now `if feat_on or hook_enabled:`; hook creation gated on `if hook_enabled and segs_in and story is not None:`; clicks gated on feat_on; sting gated on feat_on. cli.py run_pipeline gained hook_enabled; transcribe gated on hook_enabled; new flag --no-hook. server.py reads hook from both payload branches, stores it in the job, passes it to run_pipeline and to _replan/_rerender_music build_plan calls. web/index.html gained <input type="checkbox" id="hookChk" checked> labelled "Freeze frame hook" right after the featChk label and before the Run button; the /finish payload includes hook:$("hookChk").checked.
Tests: new test_hook_toggle (test_plan.py) — hook OFF + features ON: hook None, duration 24.0, no freeze/payoff/closing ops, bed True, clicks present; hook ON + features OFF: hook present, duration 24+hold, bed False, no clicks; both OFF: hook None, duration 24.0, bed False. The old test_hook_features "no-features mode" check was updated to the new semantics. All 5 suites pass.
Browser test 1 (browser-task:e5a594af, cloud Env 2, keen-elm tunnel, 2026-11-27 09:37–10:28 CST): hook ON PASSED (Done, 25.9 s, freeze + circle + typing hook text, download 6.8 MB). Hook OFF FAILED twice identically: "[job/error] output verification failed: duration 24.30s vs input 24.41s". Plan and input were correct (plan duration_s 24.405, hook None, ops [bed, music, layout_frame, title, loudnorm]; input video 24.400 / audio 24.405). CLI reproduced it with --music auto --no-hook (the earlier passing CLI --no-hook run used --music off = sine pad; the library bed is part of the trigger).
Root cause (proven by capture): a capture wrapper copied the raw .part before verify_and_fix. The raw render was CORRECT (24.400 s, -14.82 LUFS, TP -0.94 dB) — the first verify failed ONLY on true peak (-0.94 > -1.5 cap), so verify_and_fix ran trim_audio_loudness. The trim FIXED loudness/TP (-14.82 → -14.14, -0.94 → -1.54) but shortened the file to 24.300 s (audio 24.300, video cut to 24.266 by -shortest). The dynamic loudnorm delays the audio ~0.1 s and the tail is lost at EOF, so the re-encoded audio comes out ~0.1 s short and -shortest cuts the whole file to the audio length. Confirmed by running the unpatched trim on a copy of the raw file: 24.400 → 24.300 s. (A trim test on the hook-ON file only lost 0.005 s — the loss is content-dependent, which is why the bug only showed on the no-hook + bed path.)
Fix (render.py trim_audio_loudness): the trim now forces the audio back to exactly the file's length — `apad,atrim=0:{target_dur},asetpts=PTS-STARTPTS` appended after the loudnorm (target_dur = ffprobe(out_path)["duration_s"]), so the trim can never change the duration; -shortest is kept and is now harmless. Verified on the raw file: after the patched trim, duration 24.400 s (video 24.400, audio 24.400), LUFS -14.19, TP -1.54.
Regression test test_trim_preserves_duration (tests/test_render.py): builds a 10 s peak-hot file, runs trim_audio_loudness directly, asserts duration stays within 0.05 s AND loudness/TP are fixed. PASS (10.00 s -> 10.00 s, -14.6 / TP 0.3 → -14.0 / -1.5). All 5 suites pass. Full CLI pipeline on the exact failing case (--music auto --no-hook, clean clip) now reaches [job/done]: 24.400 s, -14.19 LUFS, TP -1.54.
Browser re-test (browser-task:557906af, cloud Env 2, jade-river tunnel, 2026-11-27 11:42–12:07 CST): BOTH RUNS PASSED. RUN 1 hook ON: Done, 25.905 s, hook verified at 3.108 s (red circle + typing "In Her Mind:" / "Wait... is she actually"), blurred background, skull OK, download 6.8 MB. RUN 2 hook OFF: Done, NO error (the 24.30 s failure did not recur), 24.400 s, NO freeze and NO hook text at any sampled time (0 s, ~1 s, 2.928 s, 3.904 s, 6.1 s, 12.2 s, 24.4 s), blurred background, skull OK, download 6.0 MB. Note: Run 2's plan classified as "other" (6 edits; reaction 0.56, podcast 0.64, LLM other 0.80) vs Run 1's reaction (20 edits) — nondeterministic classification, did not affect the hook/duration checks. Run 2's in-page player was slow to buffer over the tunnel (two download attempts reported "browser_download_not_started" while metadata loaded); end-to-end confirmation rests on the complete 6.0 MB download plus seekable frames across the full 24.4 s.
Deliverables (browser-test downloads, verified by ffprobe + loudnorm): faminism-clipfinish-v9-hook-on.mp4 (7,078,455 bytes, 25.905 s, -14.95 LUFS, TP -1.25) and faminism-clipfinish-v9-hook-off.mp4 (6,305,367 bytes, 24.400 s, -14.19 LUFS, TP -1.54).

## 34. Freeze-start click + keyboard typing SFX on the hook (2026-11-27 ~19:52–20:51 CST)
Osman (2026-11-27 ~19:52 CST): "on freeze frame starting add there a background click sound SFX as added to every video where that Freeze frame HOOK used, and while the text is appearing that 1-2 sec duration whatever currently have a soft background keyboard typing sfx background beat played". Then (~19:53 CST): "these both are soft and in background not too much loud".
Design: both sounds are tied to the HOOK, not to Reference style — they play on every video where the freeze-frame hook is used, even with Reference style off. Both soft, background level, not loud. The freeze click is a soft click the moment the freeze starts (freeze_at - 0.10 s lead, like the other clicks); the typing beat plays under the hook text for the whole hold (1.5 s).
Implementation: (1) plan.py build_plan: a freeze-start click event (sound "click", db freeze_click_db = -24, softer than the -18 cut clicks) at freeze_at - lead; it always lands — any cut click within the min gap is dropped so they never double up. A typing event (sound "typing", db typing_db, dur = hold) at freeze_at. Both gated on `hook is not None and has_audio`, NOT on feat_on. (2) render.py _sfx_input_args: new "typing" sound with an optional dur param; a real file is looped (-stream_loop -1) and trimmed to the hold; synth fallback is soft pulsing noise at ~8 keystrokes/s. Both SFX call sites pass the event's dur. (3) styles.toml [features]: freeze_click_db = -24, typing_db = -15. (4) New bundled SFX: clipfinish/assets/sfx/typing.wav — Mixkit royalty-free "Writing on a laptop keyboard" (9.28 s, trimmed of 0.15 s leading silence so keystrokes start at 0; first 1.5 s RMS -33..-36 dB). (5) click.wav re-trimmed: see the bug below.
Levels (measured, not guessed): the typing file peaks at -6.2 dB and is sparse (RMS -35 dB). typing_db = -24 measured INAUDIBLE (buried 26 dB under the voice; subtraction vs the v9 file showed no difference in HF energy). Raised to -15: subtraction residual in the freeze window is real typing (mean -47.6 dB, max -17.5 dB) — keystroke peaks ~17 dB below the voice peaks, audible background. The freeze click at -24: subtraction residual at 2.3–2.5 s peaks at -23.5 dBFS (matches the -24 target), ~14 dB above the no-click control.
BUG FOUND — the click SFX was silent all along (pre-existing, since the Mixkit SFX were bundled 2026-11-24): click.wav ("Classic Click", 0.288 s) had 0.05 s of leading silence, and _sfx_input_args trims the click to atrim=0:0.05 — so it kept ONLY silence. Every click in the tool (cut clicks, unfreeze click) was inaudible. Fixed by trimming the leading silence from clipfinish/assets/sfx/click.wav (now 0.188 s; first 0.05 s max -0.1 dB, mean -16.9 dB). The other SFX were checked in their trim windows: whoosh first 0.35 s max -35.5 dB (quiet, its loud part is later in the 4.7 s file — pre-existing, not fixed here), boom first 0.6 s max -6.1 dB, pop first 0.08 s max -3.2 dB — both fine.
Tests: new test_hook_sfx (test_plan.py) — freeze click at freeze_at - lead with db = freeze_click_db (softer than cut clicks), typing at freeze_at with dur = hold and db = typing_db; both present with features OFF + hook ON (hook-gated), absent with hook OFF. test_hook_toggle's features-OFF assertion updated (exactly one click — the freeze-start click — remains). test_hook_features updated to 6 clicks (5 cut/unfreeze + freeze-start). New test_bundled_sfx_not_silent (test_render.py) — every bundled SFX must have max_volume > -60 dB inside the window the tool trims (catches re-introduced leading silence). All 5 suites pass (test_render full run 2026-11-27 ~20:51 CST).
CLI verification (clean editor-v1 clip, title "Faminism ☠️", music auto, hook ON): plan hook freeze_at 2.5, hold 1.5, LLM lines "In Her Mind:" / "Wait... did she really just say that?"; freeze click at 2.4 s (-24 dB), typing at 2.5 s (dur 1.5, -15 dB), unfreeze click at 3.9 s (-18 dB). Output 25.905 s, -14.95 LUFS, TP -1.25. Subtraction vs v9 hook-on proves both SFX are in the mix at the intended levels (see above).
Browser test (browser-task:01e4a756, cloud Env 2, happy-flame tunnel, ran 20:40–22:07 CST): FAILED, no finished video. Upload OK, title "Faminism ☠️", Auto, Reference style ON, hook checkbox CHECKED, music "7 Years - Lukas Graham" approved ~21:13. Plan: reaction (rules 0.56, LLM 0.75), hook at 2.5 s, 25.9 s total, voice -14.95 LUFS. Render started ~21:13, reached 17% (~4.4 s, just after the 2.5–4 s freeze segment) by ~21:17, then ZERO progress for ~31 min (still 17% at 21:48, status Running, no error in the log). Cancel clicked ~21:49 stayed on "Cancelling…" ~11 min with the job still Running. After a reload the tunnel returned plain "Not Found" — the server process had died; restarted locally (200 on 127.0.0.1:24512, current SFX code) but tunnl.gg refuses new tunnels: "rate limit exceeded: max 3 tunnels per IP" (tried 22:04 and 22:06 CST; keen-elm, jade-river, happy-flame all dead but still counted). The hung render's ffmpeg is gone (no orphan); a Kids ClipFinish CLI render was running concurrently on the same 1.5-CPU VM, which may have starved the browser render. The one authorized retry can only run once a new tunnel exists (past rounds: limit clears by next morning). If the retry stalls the same way, treat as a real bug, not retry again. Zip built with this code and staged for upload to the Drive "Clipping Assests" folder (Osman, 2026-11-27 ~21:21 CST) once the browser test passes.
