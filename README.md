# ClipFinish

Auto-detect and final-edit tool for short vertical clips (PRD:
`~/workspace/user/files/ClipFinish_PRD_Auto-Detect_and_Final-Edit_Tool.md`).

## Run

```sh
cd ~/workspace/clipfinish
./clipfinish check
./clipfinish run <clip.mp4> --title "Line one|Line two" --credit "@handle"
./clipfinish run <clip.mp4> --no-hook   # plain render: no freeze frame, no hook text, no circle
./clipfinish run <folder-of-clips>
./clipfinish analyze <clip.mp4>
./clipfinish render <plan.json> --input <clip.mp4>
./clipfinish ui            # http://127.0.0.1:24512
```

Or with the venv directly:

```sh
.venv/bin/python -m clipfinish.cli run <clip.mp4>
```

Outputs go to `./finished/` by default: `<name>.finished.mp4`,
`<name>.analysis.json`, `<name>.plan.json`, `<name>.report.json`,
`<name>.frames/` (6 sampled frames), `<name>.contact.jpg`.

## Config

- `clipfinish.toml` — paths, LLM mode/base URL/model, UI port. The API key
  is never stored here; set env `CLIPFINISH_API_KEY` or enter it in the UI
  (saved to `.clipfinish.key`, mode 600).
- `clipfinish/styles.toml` — every threshold, weight and style number.

## Music library

`music_library/` holds the background-song library and its `index.json`
(one line per track: tempo, energy, brightness, mood tags, description).
The tool auto-picks the best track for a clip after analysis
(`--music auto`, the default; `--music off` uses the built-in pad,
`--music path/to/song.mp3` uses one track). Approve / reject in the UI
or interactively on the terminal; a rejection reason ("too slow",
"too loud", "too christmassy") re-ranks the rest. Commands:

```sh
./clipfinish music index     # describe every track, rebuild index.json
./clipfinish music list      # list tracks and descriptions
./clipfinish music download  # fetch every indexed track from Drive
```

The zip ships only `index.json` (descriptions + Drive file ids); a
picked track downloads from Drive on demand. See `DEPLOY.md`.

## Notes

- LLM is off by default (no key configured); rules decide.
- Podcast = passthrough: picture stream copied, loudness fixed only if more
  than 1 LU from -14 LUFS.
- Zoom capped at 1.08 (burned captions). `plan.py` rejects anything above.
- Hyperframes: research note only, see `NOTES.md` — no overlay code in v1.
- Open decisions and proposals: `NOTES.md`. Calibration log: `CALIBRATION.md`.
  Build log with per-milestone gate results: `BUILD_LOG.md`.
