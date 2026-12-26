"""Sanitized, read-only-to-web progress snapshots; never publish prompts/log files."""

import os
import threading
import time
from pathlib import Path
from .storage import atomic_json

_lock = threading.RLock()
_record = None


def publish(**changes):
    root = os.environ.get("RUSLEX_STATUS_DIR")
    if not root:
        return
    with _lock:
        if _record is None:
            return
        _record.update(changes, updated_at=time.time())
        atomic_json(Path(root) / (_record["id"] + ".json"), _record)


def identity():
    with _lock:
        return {k: _record.get(k) for k in ("id", "task", "workspace", "stage")} if _record else {}


def start(run_id, info):
    global _record
    if not os.environ.get("RUSLEX_STATUS_DIR"):
        return
    _record = {
        "id": run_id,
        "task": info["processing"],
        "workspace": info.get("workspace"),
        "model": info.get("model"),
        "active_model": None,
        "state": "running",
        "completed": 0,
        "total": None,
        "events": [],
    }
    publish()


def event(message):
    if _record is None:
        return
    with _lock:
        _record["events"] = (
            _record["events"] + [{"at": time.time(), "message": message[:250]}]
        )[-30:]
        publish()


def heartbeat(stop):
    while not stop.wait(10):
        publish()


def finish(code):
    """An orderly exit after --max-batches still means unfinished work."""
    if _record is None:
        return
    unfinished = (
        _record.get("total") is not None
        and _record.get("completed", 0) < _record["total"]
    )
    state = (
        ("interrupted" if code in (130, 143) else "failed")
        if code
        else ("paused" if unfinished else "completed")
    )
    publish(
        state=state,
        retry_at=None,
        next=(
            "Resume the same command; completed batches are retained."
            if state in {"paused", "interrupted", "failed"}
            else "Inspect saved results / stage proposals."
        ),
    )
