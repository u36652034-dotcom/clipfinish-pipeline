"""events.py — in-memory event log shared by CLI and server."""
from __future__ import annotations

import json
import os
import threading
import time


class EventBus:
    def __init__(self, ndjson_path: str | None = None):
        self._events: list[dict] = []
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._ndjson_path = ndjson_path
        self._t0 = time.time()
        self._next_id = 1

    def emit(self, stage: str, status: str, msg: str = "",
             progress: float | None = None, data: dict | None = None) -> dict:
        with self._lock:
            ev = {
                "id": self._next_id,
                "t": round(time.time() - self._t0, 3),
                "stage": stage,
                "status": status,
                "progress": progress,
                "msg": msg,
                "data": data or {},
            }
            self._next_id += 1
            self._events.append(ev)
            if self._ndjson_path:
                try:
                    with open(self._ndjson_path, "a", encoding="utf-8") as f:
                        f.write(json.dumps(ev) + "\n")
                except OSError:
                    pass
            self._cond.notify_all()
            return ev

    def all(self) -> list[dict]:
        with self._lock:
            return list(self._events)

    def wait_for(self, last_id: int, timeout: float = 1.0) -> list[dict]:
        """Return events with id > last_id, waiting up to timeout for new ones."""
        with self._cond:
            if not any(e["id"] > last_id for e in self._events):
                self._cond.wait(timeout=timeout)
            return [e for e in self._events if e["id"] > last_id]

    def load_ndjson(self, path: str) -> None:
        if not os.path.isfile(path):
            return
        with self._lock:
            try:
                with open(path, encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line:
                            ev = json.loads(line)
                            self._events.append(ev)
                            self._next_id = max(self._next_id, int(ev.get("id", 0)) + 1)
            except (OSError, ValueError):
                pass
