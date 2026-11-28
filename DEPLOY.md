# ClipFinish — Local Deploy

Version 0.1.0. CPU-only, no GPU, no accounts, no cloud. Everything runs
on your own machine.

## What you need

- **Python 3.11 or newer** (`python3 --version`)
- **ffmpeg and ffprobe 6 or newer** (`ffmpeg -version`) — must be on your
  PATH. On macOS: `brew install ffmpeg`. On Ubuntu/Debian:
  `sudo apt install ffmpeg`. On Windows: `winget install Gyan.FFmpeg`
  (then close and reopen the terminal), or install from
  https://ffmpeg.org/download.html and add it to PATH.
- **About 250 MB free disk** for the Python environment
  (opencv-python-headless + numpy), plus room for your clips and outputs.
- Internet for the one-time `pip install` only. After that the tool
  works fully offline, except the LLM second opinion, which needs
  internet and a key. The shipped `clipfinish.toml` already has the
  Sensenova base URL, model and `mode = "always"` filled in — you only
  add your own API key (see Config below). Without a key the tool runs
  on its built-in rules alone.

## Install (one time, ~2 minutes)

```sh
# 1. Unzip and enter the folder
unzip clipfinish-v1.0.zip
cd clipfinish

# 2. Create a virtual environment
# macOS / Linux:
python3 -m venv .venv
# Windows (Command Prompt or PowerShell):
python -m venv .venv

# 3. Activate it
# macOS / Linux:
source .venv/bin/activate
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Windows Command Prompt (CMD) — use the .bat, NOT the .ps1:
.venv\Scripts\activate.bat
```

If the prompt now starts with `(.venv)`, the environment is active.
You can also skip activation entirely and call the venv's Python
directly (works in CMD and PowerShell):

```sh
# macOS / Linux:
.venv/bin/python -m pip install -e .
.venv/bin/clipfinish check
# Windows:
.venv\Scripts\python.exe -m pip install -e .
.venv\Scripts\clipfinish.exe check
```

Then install and check (with the venv active, or using the direct
commands above):

```sh
# 4. Install ClipFinish and its two dependencies
pip install -e .

# 5. Check everything is ready
clipfinish check
```

You should see `OK` for ffmpeg, opencv, numpy, the font and the work
folder. `check` also reports the LLM setup: with the shipped
Sensenova settings it shows the base URL and model, and whether a key
is configured.

**Optional — transcription (needed for the reference-style hook):**
the hook freeze needs word timings, which need the `faster-whisper`
model. Install it as an extra (about 350 MB more in the venv, and the
first run downloads the tiny model, ~75 MB):

```sh
pip install "clipfinish[transcribe]"
```

Without it the tool still works — it just skips the hook/typed-text
part and applies the audio-only features (clicks, music bed, sting).

Do **not** install `opencv-python` 5.x: OpenCV 5 removed the
`CascadeClassifier` and the Haar face file this tool needs. The pinned
version in `pyproject.toml` (4.11.0.86) is the correct one.

Do **not** install `opencv-python` 5.x: OpenCV 5 removed the
`CascadeClassifier` and the Haar face file this tool needs. The pinned
version in `pyproject.toml` (4.11.0.86) is the correct one.

## Use it

```sh
# Web UI (easiest) — open http://127.0.0.1:24512 in your browser
clipfinish ui

# Or from the command line:
clipfinish run <clip.mp4> --title "Line one|Line two" --credit "@handle"
clipfinish run <folder-of-clips>          # batch, in name order
clipfinish run <clip.mp4> --no-features  # skip the reference style
clipfinish run <clip.mp4> --music off    # no library track, built-in pad
clipfinish run <clip.mp4> --music path/to/song.mp3  # use that track as bed
clipfinish analyze <clip.mp4>             # analysis.json only, no render
clipfinish render <plan.json> --input <clip.mp4>   # re-render from a plan
clipfinish music index                    # describe every track, build index.json
clipfinish music list                     # list tracks and descriptions
```

**Reference style (on by default):** modeled on the "Bro Sold 500M
Cans" short — the first spoken line freezes the video for 1.5 s while
the thought types out over the speaker's face (red circle), a click
sound lands at every scene change, a quiet music bed runs underneath,
the payoff line gets a slow push-in, and the closing line is dimmed
with a sting. Turn it off with `--no-features` (CLI) or the
"Reference style" checkbox (UI). The hook needs the transcription
extra (above); without it the hook is skipped but the clicks, bed and
sting still apply.

- Input: one mp4/mov/mkv clip, 5–90 seconds, with audio. 9:16 expected;
  anything else is center-cropped to 9:16 with a warning in the report.
- Output goes to `./finished/` by default: `<name>.finished.mp4`,
  `<name>.analysis.json`, `<name>.plan.json`, `<name>.report.json`,
  `<name>.frames/` (6 sampled frames) and `<name>.contact.jpg`.
- The input file is never modified or overwritten. Outputs are written
  to a temp file and renamed only when complete.
- Podcast clips are a passthrough: the picture is copied untouched,
  only loudness is corrected (and skipped if already within 1 LU
  of -14 LUFS). That pure passthrough applies when reference features
  are off; with features on (the default), a podcast clip with a
  title, hook, bed or clicks goes through the filtergraph instead —
  the picture is re-encoded but kept visually identical, so the title
  and the reference style can appear on it. Reaction clips get title/credit, beat splits every
  3 s max, punch zooms (capped at 1.08x) and whooshes. Gaming clips get
  zoom, shake on loud peaks and boom/whoosh sounds.

## Music library (background songs)

The tool picks a real song from your music library as the bed instead
of the built-in pad. The zip ships the library's `index.json` only
(track descriptions + Drive file ids) — the audio files themselves are
too big (~1 GB) to bundle.

- **First time on a new PC:** the tool downloads the picked track from
  your Drive folder automatically when it runs (the folder is public).
  To download the whole library for offline use, run
  `clipfinish music download`.
- **Approve / reject:** after a run, the UI shows the picked track and
  its description under the finished video. **Approve** keeps it.
  **Try another** asks for the next best track — type a reason first
  (e.g. "too slow", "too loud", "too christmassy") and the next pick
  follows that reason; then **Use this track** re-renders the video
  with it. On the command line, `run --music auto` picks the best
  track and prints it — approvals are done in the UI only, never on
  the terminal. To use a specific song from the CLI, re-run with
  `--music "<name>"`.
- **Pick your own song (Osman, 2026-11-24):** no full library is
  bundled and nothing auto-downloads everything — the zip ships only
  `index.json` (descriptions + Drive file ids, 350 tracks), and a
  picked track downloads from Drive on demand. The UI now has a
  **Music dropdown** listing all 349 songs (auto pick, built-in pad,
  or any specific song); the CLI takes `--music "Bloody Mary"` (name
  or part of a name) or a file path. Approve / reject after a run
  still works ("Try another" + reason → next best, "Use this track"
  re-renders). The full-library download was stopped once the index
  was complete. Verified: `--music "Bloody Mary"` renders with Lady
  Gaga "Bloody Mary" instrumental, bed −28.3 dBFS in the freeze
  window, no sine peaks; `/api/music` serves 349 tracks.
- **Adding songs:** drop mp3/m4a/wav files into `music_library/` and
  run `clipfinish music index` — it measures each track (tempo, energy,
  brightness, mood) and rebuilds `index.json`. Sound-effect files are
  tagged and never picked as music.
- **No library / no index:** the tool falls back to the built-in warm
  pad (A-major chord) and says so in the report warnings.
- `--music off` always uses the pad; `--music path/to/song.mp3` uses
  that one track (levelled to the same −27 dBFS bed target).

## Config (optional)

- `clipfinish.toml` — output folder, LLM mode/base URL/model, UI port.
  The shipped file already has the Sensenova base URL, model
  (`sensenova-6.8-flash-lite`) and `mode = "always"` filled in.
  The API key is **never** stored here — it is not in the zip. Set the
  env var named in `api_key_env` (default `CLIPFINISH_API_KEY`), or
  enter the key in the UI settings (saved to `.clipfinish.key`, mode 600).
  **A key saved in the UI is the authority and stays saved in the
  backend until you change it in the UI** — it beats any environment
  variable, survives server restarts, and survives unzipping a newer
  version over the folder. The settings panel shows where the active
  key comes from ("saved in this app" vs "from an environment
  variable"). **Each install has its own key file**: a key saved in
  the public-link UI lives on that server, not on your PC — enter it
  in the settings of the UI on your own PC. Always unzip a new
  version over the same folder; unzipping into a new folder leaves
  the key behind in the old one.

  **Music approval flow (UI):** when the music is on auto pick, the
  job pauses after picking a track and waits for you — Approve
  renders with it, "Try another" + a reason finds the next best
  track and waits again, and after 3 minutes with no answer the
  current pick is auto-approved so the job never stalls. Picking a
  specific song from the dropdown skips the wait (your choice needs
  no approval).
- `clipfinish/styles.toml` — every detection threshold, weight and
  style number. Edit this to tune the classifier; never edit code
  to change a number.

## Sharing the UI on a public link (optional)

The UI binds to 127.0.0.1 only. To share it, e.g. with
[tunnl.gg](https://tunnl.gg) (free, nothing to install — uses SSH):

```sh
# 1. Start the UI with the tunnel hostname allowed (replace the name):
CLIPFINISH_PUBLIC_HOST=<name>.tunnl.gg clipfinish ui --no-browser

# 2. In another terminal, open the tunnel (same URL stays up while it runs):
ssh -n -T -R 80:localhost:24512 proxy.tunnl.gg host=127.0.0.1:24512 output=json
```

tunnl prints a public `https://<name>.tunnl.gg` URL. Keep it private:
on the free tier there is no password on the link, and anyone with it
can run jobs. The link lasts at most 24 hours (2 hours idle) unless
you register the SSH key for a stable URL
(`ssh -t link@proxy.tunnl.gg`, then use `stable@proxy.tunnl.gg`).

## Updating

To update to a newer zip, stop the UI, unzip over the old folder
(keep your `clipfinish.toml` if you changed it), then re-run
`pip install -e .` in the same venv.

## Troubleshooting

| Problem | Fix |
| --- | --- |
| `clipfinish: command not found` | Activate the venv first (`source .venv/bin/activate`, or on Windows `.venv\Scripts\activate.bat` in CMD / `Activate.ps1` in PowerShell), or use the venv's clipfinish directly (`.venv\Scripts\clipfinish.exe` on Windows). |
| `Python was not found` / `python3` not found (Windows) | Windows has no `python3` command — use `python` instead. |
| `Activate.ps1` opens in Notepad | You typed it in Command Prompt, which can't run `.ps1` files — it opens them in the editor instead. In CMD use `.venv\Scripts\activate.bat`; the `.ps1` only works in PowerShell. Or skip activation and use `.venv\Scripts\python.exe -m pip install -e .` directly. |
| PowerShell blocks `Activate.ps1` ("running scripts is disabled") | Run `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` first, then activate again. Or skip activation (see above). |
| `pip install` put things in the system Python, not the venv | The venv wasn't active when you ran pip (your prompt had no `(.venv)` prefix). Activate it first, or use `.venv\Scripts\python.exe -m pip install -e .`. |
| `ffmpeg 6+ is required` | Install/upgrade ffmpeg and make sure `ffmpeg -version` works in the same terminal. |
| `check` fails on opencv | Re-run `pip install -e .` in the venv. Do not install opencv 5.x. |
| UI page won't load | Check the UI is running (`clipfinish ui`) and open http://127.0.0.1:24512 (not the tunnel URL when testing locally). |
| Upload stuck on "Starting…" | The upload was cut off (e.g. tunnel dropped it). The page now shows an error instead of hanging; re-upload the clip, or run it with the CLI instead. |
| `moov atom not found` / "upload incomplete" | The file arrived truncated — re-upload it. The original on your phone is fine. |
| Job error `clip under 5 s or over 90 s` | ClipFinish only takes 5–90 s clips. Trim the source first. |
| Port 24512 already in use | Stop the other UI, or run `clipfinish ui --port 24513`. |

## What's in the zip

- `clipfinish/` — the tool itself (`cli.py`, `probe.py`, `analyze.py`,
  `classify.py`, `llm.py`, `plan.py`, `render.py`, `events.py`,
  `music.py`, `server.py`, `styles.toml`, `web/index.html`,
  `assets/fonts/` — Poppins Regular/Medium/SemiBold/Bold, bundled so
  titles render in Poppins without installing the font,
  `assets/sfx/` — whoosh/pop/boom/click, real Mixkit sounds, used by
  the tool in place of the synthesized noises)
- `music_library/index.json` — the music library's descriptions (377
  tracks) + Drive file ids. The big "Music for Shorts" audio is NOT
  in the zip (~1.6 GB); a picked track downloads from Drive on
  demand, or run `clipfinish music download` for the whole library.
  **Included in the zip:** the 12 royalty-free Mixkit beds
  (`music_library/Royalty Free/`), all 12 Mixkit SFX
  (`music_library/SFX/`), and Osman's 3 My Picks mp3s — these need
  no download, they are in the folder already.
- `tests/` — unit tests and the labeling harness (`labels.csv`)
- `clipfinish.toml`, `pyproject.toml`, `clipfinish-run` (launcher)
- `README.md`, `DEPLOY.md` (this file), `BUILD_LOG.md` (per-milestone
  gate results, incl. known fails: T1 classifier accuracy unproven
  without the 30-clip test set, T14 venv 214 MB vs the 150 MB budget,
  T16 analysis slower than target on fewer than 8 cores),
  `CALIBRATION.md`, `NOTES.md`

Known limitations are listed in `BUILD_LOG.md` — read the T1/T14/T16
rows before judging the tool on real clips.
