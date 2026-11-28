# NOTES.md — proposals only (PRD §14 rule 8: add nothing not in the PRD)

## Open decisions for Osman (PRD §15)
- Reaction layout default: `frame` used (PRD default). `window` available
  via `--layout window` but crops captions.
- Captions in v2: keep FuseClip burned captions (v1). No captioning added.
- Title coloring: one color per line (v1). Keyword highlighting is v2.
- Test clips: 30 labeled clips (10/type) from FuseClip output still needed.
- LLM provider: base URL / model / vision support still needed. LLM off.
- Hyperframes: see M8 note below.

## M8 — Hyperframes research note (PRD §9, research only, no code)
Read 2026-11-24 from https://github.com/heygen-com/hyperframes (README).
- What it is: open-source (Apache 2.0) framework by HeyGen that turns
  HTML/CSS/JS animations into MP4 using headless Chrome frame-seeking +
  FFmpeg encoding. Requires Node.js 22+ and FFmpeg.
- Install size: NOT stated in the README (Node 22 + headless Chrome +
  dependencies). Cannot confirm <300 MB without installing it; a
  headless-Chrome install alone is typically 150–400 MB, so the gate is
  doubtful. Not measured — installing it would exceed this task's scope
  and the default-install weight limits.
- Transparent overlay: README does NOT say whether it can render a
  transparent overlay (e.g. WebM VP9+alpha / ProRes 4444) or must take
  the clip as input. Unconfirmed — this is one of the two tests the PRD
  requires, and it cannot be answered from the README alone.
- Audio: README does NOT say whether audio survives; Hyperframes renders
  video frames from HTML/JS, so audio would have to be muxed back in by
  ffmpeg afterwards (the PRD's intended compositing flow). Unconfirmed.
- Render time for a 30 s overlay: NOT stated in the README. Unconfirmed.
- Verdict: **NOT ADOPTED.** None of the three PRD gates can be confirmed
  from the README (size <300 MB, no change to default install, render
  <60 s for 30 s), and two of the required facts (transparent overlay,
  audio) are simply not documented there. The overlays stay unbuilt.
  If Osman wants this pursued, the next step is a time-boxed install +
  measurement spike in a scratch environment — not in this repo's
  default install.

## Implementation notes (not PRD changes)
- `opencv-python-headless` pinned to ==4.11.0.86: 5.x removed
  `cv2.CascadeClassifier` and the Haar XML the PRD requires (see
  BUILD_LOG M1). Venv is 214 MB — T14 (<150 MB) FAILS on the letter of
  the check with current package sizes (opencv 4.11 ≈ 150 MB installed,
  numpy ≈ 65 MB); the PRD's "about 90 MB" estimate predates these
  versions. No way to meet it without dropping OpenCV, which the PRD
  mandates. Recorded honestly; needs Osman's call.
- This VM reports 4 cores but is throttled to 1.5 shared CPUs; all speed
  numbers are on that hardware, not the PRD's 8 cores.
- PRD reference samples ("Bro Is Already", "Bro vs Multimillionaires")
  were never supplied; stand-ins used instead (see labels.csv).
- No gaming stand-in clip exists anywhere in the workspace; gaming was
  tested only on a synthetic clip (test_render.py) and unit tests.

## Public URL via tunnl.gg (2026-11-24, Osman asked)
- server.py now accepts an opt-in `CLIPFINISH_PUBLIC_HOST` env var: only that
  exact hostname is accepted as Host/Origin in addition to localhost.
  Default (unset) behaviour is unchanged: local-only, T15 intact.
- UI server left running on 127.0.0.1:24512 (pid 16980, `work/ui.log`).
- Tunnel BLOCKED: outbound SSH is turned off for this assistant — the
  egress proxy resets the connection ("Outbound SSH is turned off ...
  Muse settings -> Permissions -> Direct network protocols ... switch
  ssh from Deny to Ask"). Retry after Osman enables it.
- Retry notes: ssh looks for keys in /root/.ssh, but the key lives at
  /home/hatch/.ssh/id_ed25519 — pass `-i /home/hatch/.ssh/id_ed25519`.
  Then: get the stable URL from the tunnel's JSON output, restart the UI
  with CLIPFINISH_PUBLIC_HOST=<tunnel hostname>, verify GET + POST with
  the tunnel Origin, and warn Osman the URL is open to anyone (no auth
  on tunnl.gg free tier; auth= is Pro-only).

## Public URL LIVE (2026-11-24 ~02:27 CST)
- https://gentle-flame-991dbbf3.tunnl.gg (random URL; max lifetime 24h,
  idle timeout 2h, 5 GB/day). Tunnel: ssh pid 17321, UI server pid 17384
  with CLIPFINISH_PUBLIC_HOST=gentle-flame-991dbbf3.tunnl.gg.
- Verified: GET / 200, GET/POST /api/settings with tunnel Origin 200,
  wrong Origin -> 403 (T15 intact).
- stable@ FAILED: "remote port forwarding failed for listen port 80" —
  the key is not registered to a tunnl.gg account. Fix: run
  `ssh -t link@proxy.tunnl.gg`, open the printed link, sign in with
  email; then stable@ gives the same URL every reconnect.
- The URL dies when the tunnel/VM stops; restart = new random URL
  unless stable@ is set up. Free tier has no password on the link.

## New tunnel URL (2026-11-24 ~02:44 CST, Osman asked)
- Old https://gentle-flame-991dbbf3.tunnl.gg stopped (tunnel killed, now 404).
- New: https://crisp-valley-2fa9ce18.tunnl.gg (random URL; max 24h, idle 2h,
  5 GB/day). UI server restarted with
  CLIPFINISH_PUBLIC_HOST=crisp-valley-2fa9ce18.tunnl.gg. Verified: GET /
  200, GET/POST /api/settings with tunnel Origin 200, wrong Origin 403.

## Chunked upload — the real fix for "stuck at Starting" (2026-11-24 ~02:50 CST)
- Second attempt died the same way: POST /api/jobs 502 at exactly 30 s,
  truncated file again (no moov atom). New evidence: a steady 80 KB/s
  single-POST upload of the same 3.2 MB file took 40 s and SUCCEEDED, so
  there is no hard 30 s request limit — the tunnel kills the request when
  the visitor's connection stalls / goes quiet ("canceled: the visitor
  left, or no data for 2m"). Likely his uplink stalls or the mobile
  browser throttles the background tab.
- Fix: chunked upload end to end. New endpoints POST /api/uploads (init),
  POST /api/uploads/<id>/chunk?offset=N (512 KiB, offset-based writes so
  a retried chunk overwrites the same bytes, never duplicates),
  POST /api/uploads/<id>/finish (validates bytes + ffprobe, then starts
  the job). UI uploads chunk by chunk with live % progress and log lines,
  retries each chunk up to 3x. Finish refuses a short upload (400).
  Single-POST /api/jobs kept for API clients.
- Also: GET / now sends Cache-Control: no-store (a stale cached page was
  a suspect for the second "Starting" hang); _send swallows
  BrokenPipeError everywhere (the 400 path still tracebacked); UI polls
  GET /api/jobs/<id> every 2 s as a backup to SSE so the log/progress
  keep moving even if the event stream drops.
- Verified: python client mimicking the UI over the public URL at
  ~100 KB/s with chunk 2 killed mid-send — retry recovered, reassembled
  file md5-identical to the original, job done, reaction 0.94, -14.02 LUFS.
- Known gap (pre-existing, not fixed here): jobs live only in server
  memory — a server restart wipes the job list, so /api/jobs/<id> 404s
  for jobs from before the restart (events .ndjson files on disk survive).

## Zip verify gotcha (2026-11-24 ~02:54 CST)
- Installing the zip must be `pip install -e .` from INSIDE clipfinish/
  (as DEPLOY.md says). Installing from the parent folder
  (`pip install -e clipfinish`) makes the editable finder map the package
  wrong and `python -m clipfinish.cli` fails with a namespace-package
  ImportError. Not a product bug — wrong invocation. The DEPLOY.md flow
  was verified end to end from the rebuilt zip: install OK, check all OK,
  full run of the 5 s test clip, reaction 0.94, -14.01 LUFS.
