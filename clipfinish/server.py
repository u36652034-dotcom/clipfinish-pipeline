"""server.py — local web UI server (PRD section 10).

Binds 127.0.0.1 only. Rejects requests whose Host/Origin is not localhost.
One job at a time; a second job waits (queued). SSE replays events.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.parse
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__
from .cli import (load_config, load_styles, run_pipeline, get_api_key,
                  get_api_key_source,
                  PipelineError, EXIT_OK, default_music_dir)
from .events import EventBus
from .plan import build_plan
from .probe import ffprobe as _ffprobe, ProbeError
from . import render as render_mod

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_DIR = os.path.join(REPO_DIR, "clipfinish", "web")
MAX_UPLOAD = 200 * 1024 * 1024

_jobs: dict[str, dict] = {}
_jobs_lock = threading.Lock()
_uploads: dict[str, dict] = {}
_uploads_lock = threading.Lock()
CHUNK_SIZE = 512 * 1024  # chunked uploads: each request stays far under the ~30 s tunnel cutoff
_worker_lock = threading.Lock()
_worker_busy = threading.Event()


def _is_local_host(host: str | None) -> bool:
    if not host:
        return False
    h = host.split(":")[0].lower()
    return h in ("127.0.0.1", "localhost", "[::1]", "::1")


# Opt-in public exposure: when ClipFinish is shared through a tunnel
# (e.g. tunnl.gg), set CLIPFINISH_PUBLIC_HOST to the tunnel hostname
# (e.g. "happy-tiger-a1b2c3d4.tunnl.gg"). Only that exact host is then
# accepted as Host/Origin. Unset (default): local-only, T15 unchanged.
PUBLIC_HOST = os.environ.get("CLIPFINISH_PUBLIC_HOST", "").strip().lower()


def _is_allowed_host(host: str | None) -> bool:
    if _is_local_host(host):
        return True
    if PUBLIC_HOST and host:
        return host.split(":")[0].lower() == PUBLIC_HOST
    return False


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    # -- helpers --
    def _check_host(self) -> bool:
        if not _is_allowed_host(self.headers.get("Host")):
            self._send(403, b"forbidden: host not allowed", "text/plain")
            return False
        origin = self.headers.get("Origin")
        if origin:
            host = urllib.parse.urlparse(origin).hostname or ""
            if not _is_allowed_host(host):
                self._send(403, b"forbidden: origin not allowed", "text/plain")
                return False
        return True

    def _send(self, code: int, body: bytes, ctype: str,
              extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass  # client already gone; never traceback for that

    def _json(self, code: int, obj):
        self._send(code, json.dumps(obj).encode(), "application/json")

    def _read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        return json.loads(raw.decode() or "{}") if raw else {}

    # -- routes --
    def do_GET(self):
        if not self._check_host():
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path == "/":
            with open(os.path.join(WEB_DIR, "index.html"), "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8",
                           extra={"Cache-Control": "no-store"})
            return
        m = re.match(r"^/api/jobs/([^/]+)/events$", path)
        if m:
            self._sse(m.group(1))
            return
        m = re.match(r"^/api/jobs/([^/]+)/file/(.+)$", path)
        if m:
            self._serve_file(m.group(1), urllib.parse.unquote(m.group(2)))
            return
        m = re.match(r"^/api/jobs/([^/]+)$", path)
        if m:
            job = _jobs.get(m.group(1))
            if not job:
                self._json(404, {"error": "no such job"})
                return
            self._json(200, _job_state(job))
            return
        if path == "/api/settings":
            cfg = load_config()
            llm = cfg.get("llm", {})
            self._json(200, {"llm": {k: v for k, v in llm.items()
                                     if k != "api_key_env"},
                             "api_key_configured": bool(get_api_key(cfg)),
                             "api_key_source": get_api_key_source(cfg)})
            return
        if path == "/api/music":
            # the library catalog: every indexed track (no SFX files),
            # so the user can pick a specific song instead of auto-pick
            from . import music as music_mod
            config = load_config()
            lib_dir = os.path.abspath(default_music_dir(config))
            index = music_mod.load_index(lib_dir)
            tracks = []
            if index:
                for t in index.get("tracks", []):
                    if "sfx" in t.get("tags", []):
                        continue
                    tracks.append({"name": t["name"], "file": t["file"],
                                   "description": t.get("description", ""),
                                   "duration_s": t.get("duration_s"),
                                   "bpm": t.get("bpm"),
                                   "tags": t.get("tags", [])})
            self._json(200, {"tracks": tracks, "count": len(tracks)})
            return
        self._json(404, {"error": "not found"})

    def do_POST(self):
        if not self._check_host():
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path == "/api/jobs":
            self._create_job()
            return
        if path == "/api/uploads":
            self._upload_init()
            return
        m = re.match(r"^/api/uploads/([^/]+)/chunk$", path)
        if m:
            self._upload_chunk(m.group(1))
            return
        m = re.match(r"^/api/uploads/([^/]+)/finish$", path)
        if m:
            self._upload_finish(m.group(1))
            return
        m = re.match(r"^/api/jobs/([^/]+)/replan$", path)
        if m:
            self._replan(m.group(1))
            return
        m = re.match(r"^/api/jobs/([^/]+)/music$", path)
        if m:
            self._music(m.group(1))
            return
        m = re.match(r"^/api/jobs/([^/]+)/cancel$", path)
        if m:
            self._cancel(m.group(1))
            return
        if path == "/api/settings":
            self._save_settings()
            return
        self._json(404, {"error": "not found"})

    def do_PUT(self):
        if self.path == "/api/settings":
            if self._check_host():
                self._save_settings()
            return
        self._json(404, {"error": "not found"})

    # -- jobs --
    def _create_job(self):
        ctype = self.headers.get("Content-Type", "")
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_UPLOAD:
            self._json(413, {"error": "upload over 200 MB"})
            return
        body = self.rfile.read(length) if length else b""
        config = load_config()
        out_dir = os.path.abspath(config.get("paths", {}).get("out_dir", "./finished"))
        upload_dir = os.path.join(out_dir, ".uploads")
        os.makedirs(upload_dir, exist_ok=True)
        local_path = None
        uploaded = False
        title = credit = ""
        type_override = "auto"
        if ctype.startswith("multipart/form-data"):
            m = re.search(r"boundary=(.+)", ctype)
            if not m:
                self._json(400, {"error": "bad multipart"})
                return
            boundary = ("--" + m.group(1).strip()).encode()
            parts = body.split(boundary)
            fields: dict[str, str] = {}
            for part in parts:
                if b"Content-Disposition" not in part:
                    continue
                head, _, data = part.partition(b"\r\n\r\n")
                data = data.rstrip(b"\r\n")
                dm = re.search(rb'name="([^"]+)"(?:;\s*filename="([^"]+)")?', head)
                if not dm:
                    continue
                name = dm.group(1).decode()
                if dm.group(2):
                    fname = dm.group(2).decode()
                    local_path = os.path.join(upload_dir,
                                             f"{uuid.uuid4().hex[:8]}-{fname}")
                    uploaded = True
                    with open(local_path, "wb") as f:
                        f.write(data)
                else:
                    fields[name] = data.decode()
            title = fields.get("title", "")
            credit = fields.get("credit", "")
            type_override = fields.get("type", "auto")
            music = fields.get("music", "auto")
            features = fields.get("features", "1") not in ("0", "false", "False")
            hook = fields.get("hook", "1") not in ("0", "false", "False")
        else:
            try:
                data = json.loads(body.decode() or "{}")
            except ValueError:
                self._json(400, {"error": "bad JSON"})
                return
            local_path = data.get("path")
            title = data.get("title", "")
            credit = data.get("credit", "")
            type_override = data.get("type", "auto")
            music = data.get("music", "auto")
            features = bool(data.get("features", True))
            hook = bool(data.get("hook", True))
            if not local_path or not os.path.isfile(local_path):
                self._json(400, {"error": "path not found"})
                return
        if local_path:
            # Refuse a truncated/corrupt upload instead of starting a
            # doomed job on it (e.g. tunnel cut the upload short: the
            # file then has no moov atom and ffprobe fails).
            try:
                _info = _ffprobe(local_path)
                if float(_info.get("duration_s", 0) or 0) <= 0:
                    raise ProbeError("no playable duration")
            except ProbeError as e:
                if uploaded:
                    try:
                        os.remove(local_path)
                    except OSError:
                        pass
                self._json(400, {"error": "upload incomplete or not a valid "
                                          f"video ({e}). Please re-upload "
                                          "the clip."})
                return
        job_id = self._start_job(local_path, title, credit, type_override, out_dir,
                                 features=features, hook=hook, music=music)
        try:
            self._json(200, {"job_id": job_id})
        except (BrokenPipeError, ConnectionResetError):
            pass  # client already gone (e.g. tunnel timed out); job keeps running

    def _start_job(self, local_path, title, credit, type_override, out_dir,
                   features=True, hook=True, music="auto"):
        job_id = uuid.uuid4().hex[:12]
        bus = EventBus()
        job = {"id": job_id, "status": "queued", "input": local_path,
               "title": title, "credit": credit, "type": type_override,
               "features": bool(features), "hook": bool(hook),
               "music": music or "auto",
               "bus": bus, "report": None, "error": None,
               "out_dir": out_dir, "created": time.time()}
        with _jobs_lock:
            _jobs[job_id] = job
        threading.Thread(target=_run_job, args=(job,), daemon=True).start()
        return job_id

    # -- chunked uploads: many small fast requests instead of one big
    # slow one, so a slow uplink never hits the tunnel's ~30 s cutoff --
    def _upload_init(self):
        try:
            data = self._read_json()
        except ValueError:
            data = {}
        filename = os.path.basename(str(data.get("filename") or "clip.mp4")) or "clip.mp4"
        try:
            total = int(data.get("size") or 0)
        except (TypeError, ValueError):
            total = 0
        if total > MAX_UPLOAD:
            self._json(413, {"error": "upload over 200 MB"})
            return
        config = load_config()
        out_dir = os.path.abspath(config.get("paths", {}).get("out_dir", "./finished"))
        upload_dir = os.path.join(out_dir, ".uploads")
        os.makedirs(upload_dir, exist_ok=True)
        up_id = uuid.uuid4().hex[:12]
        path = os.path.join(upload_dir, f"{up_id}-{filename}")
        open(path, "wb").close()
        with _uploads_lock:
            _uploads[up_id] = {"path": path, "filename": filename,
                               "size": total, "received": 0, "out_dir": out_dir}
        self._json(200, {"upload_id": up_id, "chunk_size": CHUNK_SIZE})

    def _upload_chunk(self, up_id):
        with _uploads_lock:
            up = _uploads.get(up_id)
        if not up:
            self._json(404, {"error": "no such upload"})
            return
        try:
            offset = int(urllib.parse.parse_qs(
                urllib.parse.urlparse(self.path).query).get("offset", ["0"])[0])
        except (TypeError, ValueError):
            offset = 0
        if offset < 0 or offset > up["received"]:
            self._json(400, {"error": "bad chunk offset"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if offset + length > MAX_UPLOAD:
            self._json(413, {"error": "upload over 200 MB"})
            return
        body = self.rfile.read(length) if length else b""
        # Offset-based write: a retried chunk overwrites the same bytes,
        # so a failed-then-retried chunk can never duplicate data.
        with open(up["path"], "r+b") as f:
            f.seek(offset)
            f.write(body)
        with _uploads_lock:
            up["received"] = max(up["received"], offset + len(body))
        self._json(200, {"received": up["received"], "size": up["size"]})

    def _upload_finish(self, up_id):
        with _uploads_lock:
            up = _uploads.pop(up_id, None)
        if not up:
            self._json(404, {"error": "no such upload"})
            return
        try:
            data = self._read_json()
        except ValueError:
            data = {}
        path = up["path"]
        if up["size"] and up["received"] < up["size"]:
            self._json(400, {"error": "upload incomplete: received "
                                      f"{up['received']} of {up['size']} bytes. "
                                      "Please re-upload the clip."})
            return
        try:
            _info = _ffprobe(path)
            if float(_info.get("duration_s", 0) or 0) <= 0:
                raise ProbeError("no playable duration")
        except ProbeError as e:
            try:
                os.remove(path)
            except OSError:
                pass
            self._json(400, {"error": "upload incomplete or not a valid "
                                      f"video ({e}). Please re-upload "
                                      "the clip."})
            return
        job_id = self._start_job(path, data.get("title", ""),
                                 data.get("credit", ""),
                                 data.get("type", "auto"), up["out_dir"],
                                 features=bool(data.get("features", True)),
                                 hook=bool(data.get("hook", True)),
                                 music=data.get("music", "auto"))
        self._json(200, {"job_id": job_id})

    def _replan(self, job_id: str):
        job = _jobs.get(job_id)
        if not job:
            self._json(404, {"error": "no such job"})
            return
        if job["status"] == "running":
            self._json(409, {"error": "job running"})
            return
        try:
            data = self._read_json()
        except ValueError:
            data = {}
        analysis = job.get("analysis")
        if not analysis:
            self._json(400, {"error": "no analysis stored for this job"})
            return
        styles = load_styles()
        profile = data.get("type") or job.get("detected_type") or "other"
        if profile not in ("podcast", "reaction", "gaming"):
            profile = "other"
        try:
            rep = job.get("report") or {}
            transcript = ({"segments": rep["transcript"]}
                          if rep.get("transcript") else None)
            plan, warns = build_plan(analysis, profile, styles,
                                     title=data.get("title", job["title"]),
                                     credit=data.get("credit", job["credit"]),
                                     layout=data.get("layout", "frame"),
                                     transcript=transcript,
                                     story=rep.get("story"),
                                     features_enabled=bool(
                                         data.get("features",
                                                  job.get("features", True))),
                                     hook_enabled=bool(
                                         data.get("hook",
                                                  job.get("hook", True))),
                                     music_track=rep.get("music_pick"))
        except Exception as e:
            self._json(400, {"error": str(e)})
            return
        out_dir = job["out_dir"]
        stem = os.path.splitext(os.path.basename(job["input"]))[0]
        with open(os.path.join(out_dir, stem + ".plan.json"), "w") as f:
            json.dump(plan, f, indent=2)
        job["plan"] = plan
        self._json(200, {"plan": plan, "warnings": warns})

    def _music(self, job_id: str):
        """Approve / reject the auto-picked bed track.

        {action: "approve"} marks the current pick approved.
        {action: "next", reason} finds the next best track for this clip,
        honouring the rejection reason, and stores it as the candidate
        (no re-render yet).
        {action: "apply"} re-renders the job with the candidate track.
        """
        job = _jobs.get(job_id)
        if not job:
            self._json(404, {"error": "no such job"})
            return
        try:
            data = self._read_json()
        except ValueError:
            data = {}
        action = data.get("action", "")
        rep = job.get("report") or {}
        if action == "approve":
            # pre-render gate: approving releases the paused job to
            # render with the pending pick; post-render it just marks
            # the pick approved (no re-render).
            if job.get("status") == "waiting_music" and job.get("music_gate"):
                job["music_gate"].approve()
            job["music_approved"] = True
            job["music_candidate"] = None
            self._json(200, {"approved": True})
            return
        if action == "next":
            analysis = job.get("analysis")
            if not analysis:
                self._json(400, {"error": "no analysis stored for this job"})
                return
            from . import music as music_mod
            config = load_config()
            lib_dir = os.path.abspath(default_music_dir(config))
            index = music_mod.load_index(lib_dir)
            if not index or not index.get("tracks"):
                self._json(400, {"error": "music library has no index yet"})
                return
            clip = music_mod.clip_profile(analysis)
            exclude = set(job.get("music_excluded") or [])
            cur = job.get("music_pending") or rep.get("music_pick") or {}
            if cur.get("file"):
                exclude.add(cur["file"])
            cand = job.get("music_candidate") or {}
            if cand.get("file"):
                exclude.add(cand["file"])
            picks = music_mod.pick_tracks(index, clip, exclude,
                                          str(data.get("reason") or ""))
            if not picks:
                self._json(400, {"error": "no more tracks match"})
                return
            pick = picks[0]
            path = os.path.join(lib_dir, pick["file"])
            if not os.path.isfile(path):
                if pick.get("drive_id"):
                    try:
                        music_mod.download_track(pick["drive_id"], path)
                    except Exception as e:  # noqa: BLE001
                        self._json(400, {"error": f"download failed: {e}"})
                        return
                else:
                    self._json(400, {"error": "track file not downloaded"})
                    return
            styles = load_styles()
            target = float(styles.get("features", {}).get(
                "bed_target_dbfs", -27.0))
            track = {"path": path, "file": pick["file"],
                     "gain_db": round(target - float(
                         pick.get("bed_rms_db", pick["rms_db"])), 1),
                     "bed_start_s": float(pick.get("bed_start_s", 0.0) or 0.0),
                     "name": pick["name"],
                     "description": pick.get("description", ""),
                     "score": pick.get("score"),
                     "why": pick.get("why", "")}
            # pre-render gate: the candidate IS the new pending pick —
            # the paused job keeps waiting for approval of this one, so
            # it must NOT also become the post-render "candidate" (the
            # UI would offer "Use this track" for a render that has
            # not happened yet).
            if job.get("status") == "waiting_music" and job.get("music_gate"):
                job["music_gate"].next_pick(track)
            else:
                job["music_candidate"] = track
            job["music_excluded"] = sorted(exclude)
            self._json(200, {"candidate": track})
            return
        if action == "apply":
            if job["status"] in ("running", "waiting_music"):
                self._json(409, {"error": "job running"})
                return
            track = job.get("music_candidate")
            if not track:
                self._json(400, {"error": "no candidate track — reject the "
                                          "current pick first"})
                return
            job["music_candidate"] = None
            threading.Thread(target=_rerender_music,
                             args=(job, track), daemon=True).start()
            self._json(200, {"rendering": True})
            return
        self._json(400, {"error": "unknown action"})

    def _cancel(self, job_id: str):
        job = _jobs.get(job_id)
        if not job:
            self._json(404, {"error": "no such job"})
            return
        job["cancel"] = True
        proc = render_mod.CURRENT_PROC.get("proc")
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass
        self._json(200, {"cancelled": True})

    def _save_settings(self):
        try:
            data = self._read_json()
        except ValueError:
            self._json(400, {"error": "bad JSON"})
            return
        llm = data.get("llm", {})
        key = data.get("api_key")
        if key:
            kf = os.path.join(REPO_DIR, ".clipfinish.key")
            with open(kf, "w", encoding="utf-8") as f:
                f.write(key.strip())
            os.chmod(kf, 0o600)
        # Update clipfinish.toml [llm] keys in place (no extra dependency).
        cfg_path = os.path.join(REPO_DIR, "clipfinish.toml")
        text = ""
        if os.path.isfile(cfg_path):
            with open(cfg_path, encoding="utf-8") as f:
                text = f.read()
        allowed = {"mode": str, "base_url": str, "model": str,
                   "vision": bool, "timeout_s": int}
        for k, v in llm.items():
            if k not in allowed:
                continue
            val = (f'"{v}"' if isinstance(v, str) else
                   ("true" if v is True else "false" if v is False else str(v)))
            pat = re.compile(rf"(?m)^({k}\s*=\s*).*$")
            if pat.search(text):
                text = pat.sub(rf"\g<1>{val}", text, count=1)
            elif "[llm]" in text:
                text = text.replace("[llm]", f"[llm]\n{k} = {val}", 1)
            else:
                text += f"\n[llm]\n{k} = {val}\n"
        with open(cfg_path, "w", encoding="utf-8") as f:
            f.write(text)
        self._json(200, {"saved": True,
                         "key_saved": bool(key),
                         "api_key_configured": bool(get_api_key(load_config())),
                         "api_key_source": get_api_key_source(load_config())})

    def _disk_report(self, out_dir: str, job_id: str):
        """Path of a finished job's report.json on disk, or None."""
        import glob
        cands = sorted(glob.glob(
            os.path.join(out_dir, job_id + "-*.report.json")))
        return cands[0] if cands else None

    def _serve_file(self, job_id: str, kind: str):
        job = _jobs.get(job_id)
        if job:
            out_dir = job["out_dir"]
            stem = os.path.splitext(os.path.basename(job["input"]))[0]
            if kind == "original":
                path = job["input"]
            elif kind == "finished":
                rep = job.get("report") or {}
                out = (rep.get("output") or {}).get("file")
                path = os.path.join(out_dir, out) if out else None
            elif kind.startswith("frames/"):
                path = os.path.join(out_dir, stem + ".frames",
                                    os.path.basename(kind[7:]))
            elif kind == "contact":
                path = os.path.join(out_dir, stem + ".contact.jpg")
            else:
                self._json(404, {"error": "unknown file kind"})
                return
        else:
            # Disk fallback: jobs live only in server memory, so a
            # restart wipes the job list — but the finished files are
            # still on disk. Serve them by job id so a finished video
            # stays playable/downloadable after a restart.
            import glob
            config = load_config()
            out_dir = os.path.abspath(
                config.get("paths", {}).get("out_dir", "./finished"))
            if kind == "finished":
                cands = sorted(glob.glob(
                    os.path.join(out_dir, job_id + "-*.finished.mp4")))
                path = cands[0] if cands else None
            elif kind == "original":
                rep_path = self._disk_report(out_dir, job_id)
                path = None
                if rep_path:
                    try:
                        with open(rep_path) as f:
                            rep = json.load(f)
                        # report "input" is the uploaded file's basename
                        # (a string like "<up_id>-<original name>.mp4");
                        # tolerate a dict shape too.
                        inp = rep.get("input")
                        if isinstance(inp, dict):
                            inp = inp.get("file", "")
                        base = os.path.basename(str(inp)) if inp else ""
                        if base:
                            cand = os.path.join(out_dir, ".uploads", base)
                            path = cand if os.path.isfile(cand) else None
                    except (OSError, ValueError):
                        path = None
            elif kind.startswith("frames/"):
                cands = sorted(glob.glob(os.path.join(
                    out_dir, job_id + "-*.frames",
                    os.path.basename(kind[7:]))))
                path = cands[0] if cands else None
            elif kind == "contact":
                cands = sorted(glob.glob(os.path.join(
                    out_dir, job_id + "-*.contact.jpg")))
                path = cands[0] if cands else None
            else:
                self._json(404, {"error": "unknown file kind"})
                return
        if not path or not os.path.isfile(path):
            self._json(404, {"error": "file not ready"})
            return
        size = os.path.getsize(path)
        ctype = "video/mp4" if path.endswith(".mp4") else "image/jpeg"
        range_hdr = self.headers.get("Range")
        if range_hdr:
            m = re.match(r"bytes=(\d*)-(\d*)", range_hdr)
            if m:
                start = int(m.group(1)) if m.group(1) else 0
                end = int(m.group(2)) if m.group(2) else size - 1
                end = min(end, size - 1)
                with open(path, "rb") as f:
                    f.seek(start)
                    data = f.read(end - start + 1)
                self.send_response(206)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Range",
                                 f"bytes {start}-{end}/{size}")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                self.wfile.write(data)
                return
        with open(path, "rb") as f:
            data = f.read()
        self._send(200, data, ctype, {"Accept-Ranges": "bytes"})

    def _sse(self, job_id: str):
        job = _jobs.get(job_id)
        if not job:
            self._json(404, {"error": "no such job"})
            return
        bus: EventBus = job["bus"]
        last_id = 0
        if self.headers.get("Last-Event-ID"):
            try:
                last_id = int(self.headers["Last-Event-ID"])
            except ValueError:
                last_id = 0
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        try:
            while True:
                events = bus.wait_for(last_id, timeout=1.0)
                for ev in events:
                    last_id = max(last_id, ev["id"])
                    payload = f"id: {ev['id']}\ndata: {json.dumps(ev)}\n\n"
                    self.wfile.write(payload.encode())
                self.wfile.flush()
                if job["status"] in ("done", "error", "cancelled") and \
                        not any(e["id"] > last_id for e in bus.all()):
                    # one last flush, then close after a short grace
                    time.sleep(0.5)
                    events = bus.wait_for(last_id, timeout=0.5)
                    for ev in events:
                        last_id = max(last_id, ev["id"])
                        self.wfile.write(
                            f"id: {ev['id']}\ndata: {json.dumps(ev)}\n\n".encode())
                    self.wfile.flush()
                    return
        except (BrokenPipeError, ConnectionResetError):
            return


MUSIC_GATE_TIMEOUT_S = 180  # pre-render approval wait: auto-approve after this


class _MusicGate:
    """Pre-render approval gate (UI only). run_pipeline calls wait()
    after auto-picking a bed track; the job pauses until the user
    approves the pick in the UI, picks "Try another" (the pending
    track is replaced and the wait restarts with a fresh window), or
    the timeout passes (the current pick is auto-approved and the
    render goes ahead, so a closed browser never stalls a job).
    The CLI never uses a gate — it prints the pick and renders."""

    def __init__(self, job: dict):
        self.job = job
        self.event = threading.Event()
        self.pending = None
        self.approved = None
        self.deadline = 0.0

    def wait(self, track: dict, analysis: dict) -> dict:
        self.pending = track
        # the "Try another" endpoint needs the analysis to score the
        # next pick; run_pipeline only stores it on the job after the
        # run finishes, so publish it here, while we wait.
        self.job["analysis"] = analysis
        self.job["music_pending"] = track
        self.job["status"] = "waiting_music"
        self.deadline = time.time() + MUSIC_GATE_TIMEOUT_S
        self.job["music_wait_deadline"] = self.deadline
        self.job["bus"].emit("music", "waiting",
                             f"waiting for approval: {track['name']}",
                             data={"track": track["name"]})
        try:
            while True:
                if self.event.wait(timeout=0.5):
                    break
                if self.job.get("cancel"):
                    raise PipelineError(130, "cancelled by user")
                if time.time() >= self.deadline:
                    break
        finally:
            self.job["music_pending"] = None
            if self.job.get("status") == "waiting_music":
                self.job["status"] = "running"
        chosen = self.approved or self.pending
        self.job["music_pick"] = chosen
        return chosen

    def approve(self):
        self.approved = self.pending
        self.event.set()

    def next_pick(self, track: dict):
        """Replace the pending pick (user hit "Try another") and keep
        waiting; the deadline restarts so the new pick gets its own
        full approval window."""
        self.pending = track
        self.job["music_pending"] = track
        self.job["music_pick"] = track
        self.deadline = time.time() + MUSIC_GATE_TIMEOUT_S
        self.job["music_wait_deadline"] = self.deadline
        self.job["bus"].emit("music", "waiting",
                             f"waiting for approval: {track['name']}",
                             data={"track": track["name"]})


def _job_state(job: dict) -> dict:
    return {"id": job["id"], "status": job["status"],
            "input": os.path.basename(job["input"]),
            "report": job.get("report"), "error": job.get("error"),
            "analysis": job.get("analysis"), "plan": job.get("plan"),
            "music_candidate": job.get("music_candidate"),
            "music_pending": job.get("music_pending"),
            "music_pick": job.get("music_pick"),
            "music_wait_deadline": job.get("music_wait_deadline"),
            "music_approved": bool(job.get("music_approved")),
            "events": job["bus"].all()}


def _rerender_music(job: dict, track: dict):
    """Re-render a finished job with a different bed track (approve/reject
    flow). Overwrites the job's finished file and report."""
    with _worker_lock:
        job["status"] = "running"
        bus = job["bus"]
        try:
            styles = load_styles()
            config = load_config()
            rep = job.get("report") or {}
            analysis = job.get("analysis")
            if not analysis:
                raise RuntimeError("no analysis stored for this job")
            profile = job.get("detected_type") or "other"
            transcript = ({"segments": rep["transcript"]}
                          if rep.get("transcript") else None)
            plan, _warns = build_plan(
                analysis, profile, styles,
                title=job["title"], credit=job["credit"], layout="frame",
                transcript=transcript, story=rep.get("story"),
                features_enabled=job.get("features", True),
                hook_enabled=job.get("hook", True),
                music_track=track)
            out_dir = job["out_dir"]
            stem = os.path.splitext(os.path.basename(job["input"]))[0]
            out_name = stem + ".finished.mp4"
            out_part = os.path.join(out_dir, out_name + ".part")
            final_path = os.path.join(out_dir, out_name)
            font_path = render_mod.find_font(
                config.get("paths", {}).get("font_path", ""))
            rendered = render_mod.render(job["input"], plan, out_part,
                                         styles, font_path, bus)
            plan["ffmpeg_args"] = rendered["ffmpeg_args"]
            with open(os.path.join(out_dir, stem + ".plan.json"), "w") as f:
                json.dump(plan, f, indent=2)
            info = _ffprobe(job["input"])
            expect = ((styles["layout"]["out_w"], styles["layout"]["out_h"])
                      if profile != "podcast"
                      else (info["width"], info["height"]))
            info_out = dict(info)
            info_out["duration_s"] = plan["duration_s"]
            fails = render_mod.verify_and_fix(out_part, info_out, styles,
                                              expect, bus)
            if fails:
                os.remove(out_part)
                raise RuntimeError("output verification failed: "
                                   + "; ".join(fails))
            os.replace(out_part, final_path)
            rep["music_pick"] = {k: track[k] for k in
                                 ("path", "file", "gain_db", "bed_start_s",
                                  "name", "description", "score", "why")
                                 if k in track}
            rep["output"] = {"file": out_name}
            job["plan"] = plan
            job["status"] = "done"
            bus.emit("job", "done",
                     f"re-rendered with {track.get('name')}")
        except Exception as e:  # noqa: BLE001
            job["status"] = "error"
            job["error"] = str(e)
            bus.emit("job", "error", str(e))


def _run_job(job: dict):
    with _worker_lock:
        job["status"] = "running"
        bus = job["bus"]
        try:
            styles = load_styles()
            config = load_config()
            gate = _MusicGate(job)
            job["music_gate"] = gate
            rep = run_pipeline(
                job["input"], job["out_dir"], styles, config, bus,
                type_override=job["type"], title=job["title"],
                credit=job["credit"], music=job.get("music", "auto"),
                features_enabled=job.get("features", True),
                hook_enabled=job.get("hook", True),
                on_music_pick=lambda t: job.__setitem__("music_pick", t),
                music_gate=gate.wait)
            job["report"] = rep
            job["status"] = "done"
            # keep analysis/plan in memory for replan
            stem = os.path.splitext(os.path.basename(job["input"]))[0]
            for suffix, key in ((".analysis.json", "analysis"),
                                (".plan.json", "plan")):
                p = os.path.join(job["out_dir"], stem + suffix)
                if os.path.isfile(p):
                    with open(p, encoding="utf-8") as f:
                        job[key] = json.load(f)
            job["detected_type"] = rep["detected"]["type"]
        except PipelineError as e:
            job["status"] = "cancelled" if e.code == 130 else "error"
            job["error"] = e.message
            bus.emit("job", "error", e.message)
        except Exception as e:  # never crash the worker thread silently
            job["status"] = "error"
            job["error"] = str(e)
            bus.emit("job", "error", str(e))
        finally:
            job["music_gate"] = None
            job["music_pending"] = None
            # The music pick is chosen before the render, so publish it
            # on the job even when the render fails: the Approve / "Try
            # another" card must appear so the user can see the pick and
            # change it, instead of the whole result staying hidden.
            # (run_pipeline only writes its report JSON on success, so a
            # failed run has no report file to recover from — the pick
            # survives on the job itself, via the music bus event.)
            if job.get("report") is None and job.get("music_pick"):
                job["report"] = {"music_pick": job["music_pick"],
                                 "detected": {"source": "partial"}}


def serve(args) -> int:
    config = load_config()
    host = config.get("ui", {}).get("host", "127.0.0.1")
    port = args.port or config.get("ui", {}).get("port", 24512)
    srv = ThreadingHTTPServer((host, port), Handler)
    url = f"http://{host}:{port}/"
    print(f"ClipFinish {__version__} — {url} (local only)")
    if not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("stopped")
    return EXIT_OK
