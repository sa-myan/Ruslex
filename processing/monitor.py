"""Sanitized, read-only-to-web progress snapshots; never publish prompts/log files."""

from contextlib import contextmanager
from datetime import datetime, timezone
import os
import uuid
import threading
import time
from pathlib import Path
from .storage import atomic_json
from .throughput import HostLoad, StageRate

_lock = threading.RLock()
_record = None
_rate = StageRate()
_load = HostLoad(Path("/proc"))


def publish(*, checkpoints=None, reset_rate=False, **changes):
    global _rate
    root = os.environ.get("RUSLEX_STATUS_DIR")
    if not root:
        return
    with _lock:
        if _record is None:
            return
        now = time.time()
        _record.update(changes, updated_at=now)
        snapshot = _record.copy()
        total, done = snapshot["total"], snapshot["completed"]
        if snapshot["state"] != "running" or not total or done >= total:
            _rate = StageRate()
        else:
            stage = snapshot.get("stage")
            if reset_rate:
                _rate = StageRate()
            if checkpoints:
                # Older workers emit timestamped Docker logs. Reconstruct once
                # per poll from the bounded tail, never count a repeated poll.
                _rate = StageRate()
                for timestamp, count in checkpoints:
                    _rate.observe(stage, total, count, timestamp)
            else:
                _rate.observe(stage, total, done, now)
            # Use the existing dashboard message slot without persisting the
            # estimate as an instruction or replacing an operator warning.
            if not snapshot.get("next"):
                snapshot["next"] = (
                    _rate.message(now) or "Estimating time left from completed work…"
                )
        workers = snapshot.get("workers")
        if workers and snapshot["state"] in {"running", "waiting"}:
            count = f"{workers} worker" + ("s" if workers != 1 else "")
            snapshot["next"] = " · ".join(
                filter(None, [snapshot.get("next"), count, _load.read(now)])
            )
        atomic_json(Path(root) / (_record["id"] + ".json"), snapshot)


def identity():
    with _lock:
        return (
            {k: _record.get(k) for k in ("id", "task", "workspace", "stage")}
            if _record
            else {}
        )


def start(run_id, info):
    global _record, _load
    if not os.environ.get("RUSLEX_STATUS_DIR"):
        return
    _load = HostLoad(Path("/proc"))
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


def stage(name, total=None, completed=0):
    """Start a new stage without carrying counts from the previous one."""
    publish(stage=name, total=total, completed=completed)
    event(name)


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
    if state == "completed" and _record.get("stage") == "Preparing comparison":
        publish(
            state=state, retry_at=None, next="Open Review inbox → Sense comparison."
        )
        return
    publish(
        state=state,
        retry_at=None,
        next=(
            "Resume the same command; completed batches are retained."
            if state in {"paused", "interrupted", "failed"}
            else "Inspect saved results / stage proposals."
        ),
    )


@contextmanager
def controller(root, title):
    """Track host orchestration without recording prompts, stdin or confirmations."""
    global _record
    previous = os.environ.get("RUSLEX_STATUS_DIR")
    os.environ["RUSLEX_STATUS_DIR"] = str(root)
    run_id = (
        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ-") + uuid.uuid4().hex[:8]
    )
    stop = threading.Event()
    pulse = threading.Thread(target=heartbeat, args=(stop,), daemon=True)
    try:
        start(run_id, {"processing": title})
        pulse.start()
        code = 1
        try:
            yield
            code = 0
        except KeyboardInterrupt:
            code = 130
            raise
        finally:
            stop.set()
            pulse.join()
            finish(code)
    finally:
        _record = None
        if previous is None:
            os.environ.pop("RUSLEX_STATUS_DIR", None)
        else:
            os.environ["RUSLEX_STATUS_DIR"] = previous
