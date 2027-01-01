"""Private, bounded run logs and exit metadata independent of Docker containers."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import signal
import sys
import threading
import traceback
import uuid

from .storage import atomic_json
from . import monitor

MAX_BYTES = 1_048_576
BACKUPS = 2
KEEP_RUNS = 10
TASKS = {
    ("dictionary-resolve", "run"): "Dictionary citation and homograph review",
    ("families", "run"): "Word-family / prefix audit",
    ("book-families-run",): "Book word families",
    ("book-paronyms-run",): "Book paronyms",
    ("identity-audit", "run"): "Lexical identity and rejection audit",
    ("context-meanings", "run"): "Missing meanings from textbook passages",
    ("book-reference-review", "run"): "Missing book membership review",
    ("quality", "run"): "Evidence / example quality audit",
    ("book-run",): "Book processing",
    ("book-stress-run",): "Book stress / yo review",
    ("enrich-run",): "Lexical enrichment",
    ("resolve",): "OCR word review",
    ("paronyms", "run"): "Paronym audit",
    ("stress", "ai-run"): "Stress / yo review",
    ("constructions", "scan"): "Construction extraction",
    ("sense-cleanup", "suggest"): "Meaning review",
    ("review-ai", "run"): "AI inbox second pass",
}


def option(args, name):
    for index, value in enumerate(args):
        if value.startswith(name + "="):
            return value.split("=", 1)[1]
        if value == name and index + 1 < len(args):
            return args[index + 1]
    return None


# Labels only. Recognition never depends on adding a task here.
MODULES = {
    "learner_senses": "Learner senses",
    "proofread": "OCR proofreading",
    "review_check": "Previous decisions",
    "ocr_cleanup": "OCR cleanup",
    "intelligent_worker": "Intelligent review",
}
STEPS = {
    "full": "full rebuild",
    "refresh": "book refresh",
    "corpus": "corpus pilot",
    "compare": "comparison",
    "pilot": "pilot",
    "publish": "publish",
    "disable": "disable",
    "preview": "preview",
    "activate": "activate",
    "apply": "apply",
    "inspect": "inspect",
    "advise": "advice",
    "stage": "book staging",
    "infer": "second pass",
    "rehearse": "rehearsal",
    "plan": "plan",
    "prepare": "prepare",
    "run": "run",
    "scan": "scan",
}


def task(command):
    """Describe a processing invocation without exposing arbitrary arguments."""
    if (
        not isinstance(command, list)
        or len(command) < 3
        or command[0] not in ("python", "python3")
        or command[1] != "-m"
        or not re.fullmatch(r"processing\.[a-zA-Z0-9_.]+", command[2])
    ):
        return None
    module = command[2].split(".", 1)[1]
    args = command[3:]
    if module in ("antigravity", "launch") or "--help" in args or "-h" in args:
        return None
    workspace = None
    if module == "cli":
        if not args or not re.fullmatch(r"[a-z][a-z0-9_-]*", args[0]):
            return None
        name, *tail = args
        if name in ("inventory", "status") or tail[:1] == ["status"]:
            return None
        label = name.replace("-", " ").capitalize()
        for prefix, title in TASKS.items():
            if args[: len(prefix)] == list(prefix):
                label = title
                rest = args[len(prefix) :]
                if rest and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]{0,119}", rest[0]):
                    workspace = rest[0]
                break
        else:
            if tail and tail[0] in STEPS:
                label += " · " + STEPS[tail[0]]
    else:
        name = module.replace("_", "-").replace(".", "-")
        label = MODULES.get(module, name.replace("-", " ").capitalize())
        if args and args[0] in STEPS:
            label += " · " + STEPS[args[0]]
            if module == "learner_senses":
                name = "senses-" + args[0]
    return dict(
        task=name,
        processing=label,
        workspace=workspace,
        book=option(args, "--book"),
        model=option(args, "--model"),
        verify_model=option(args, "--verify-model"),
        dry_run="--dry-run" in args,
    )


def log_root():
    return Path(os.environ.get("RUSLEX_JOB_LOG_DIR", "/work/logs"))


def active(path: Path) -> bool:
    try:
        with path.with_suffix(".lock").open("r") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
    except FileNotFoundError:
        pass
    return False


def records(root: Path, task_name=None, workspace=None):
    found = []
    for path in root.glob("*/*.json"):
        record = json.loads(path.read_text(encoding="utf-8"))
        if task_name is not None and record.get("task") != task_name:
            continue
        if workspace is not None and record.get("workspace") != workspace:
            continue
        record["active"] = active(path)
        if record["state"] == "running" and not record["active"]:
            record["state"] = "terminated_without_exit_status"
        record["path"] = str(path)
        found.append(record)
    return sorted(found, key=lambda r: r["id"], reverse=True)


def latest(root: Path, task_name, workspace):
    runs = records(root, task_name, workspace)
    return runs[0] if runs else None


def segments(path: Path):
    base = path.with_suffix(".log")
    return [
        candidate
        for candidate in [
            *[Path(str(base) + f".{i}") for i in range(BACKUPS, 0, -1)],
            base,
        ]
        if candidate.exists()
    ]


def tail(path: Path, lines: int):
    result = deque(maxlen=lines)
    for part in segments(path):
        with part.open(encoding="utf-8", errors="replace") as stream:
            result.extend(stream)
    return "".join(result)


def _prune(directory: Path):
    for path in sorted(directory.glob("*.json"), reverse=True)[KEEP_RUNS:]:
        if not active(path):
            for part in [*segments(path), path.with_suffix(".lock"), path]:
                part.unlink(missing_ok=True)


class _Tee:
    def __init__(self, original, handler, lock):
        self.original, self.handler, self.lock = original, handler, lock

    def write(self, text):
        if not text:
            return 0
        with self.lock:
            # Surface filesystem errors instead of silently losing diagnostics.
            for offset in range(0, len(text), 8192):
                self.handler.emit(
                    logging.LogRecord(
                        "processing",
                        logging.INFO,
                        "",
                        0,
                        text[offset : offset + 8192],
                        (),
                        None,
                    )
                )
            try:
                self.original.write(text)
            except BrokenPipeError:
                pass
        return len(text)

    def flush(self):
        with self.lock:
            self.handler.flush()
            try:
                self.original.flush()
            except BrokenPipeError:
                pass

    def __getattr__(self, name):
        return getattr(self.original, name)


class _FileHandler(RotatingFileHandler):
    def handleError(self, record):
        raise  # Logging failures must stop work rather than hide a missing log.


def run_logged(main, *, argv=None, root=None, info=None):
    args = sys.argv[1:] if argv is None else argv
    info = info or task(["python", "-m", "processing.cli", *args])
    if info is None:
        return main()
    root = log_root() if root is None else root
    label = info["task"] + "-" + (info["workspace"] or "general")
    key = (
        label
        if re.fullmatch(r"[a-zA-Z0-9_-]{1,120}", label)
        else re.sub(r"[^a-zA-Z0-9_-]", "_", label)[:80]
        + "-"
        + hashlib.sha256(label.encode()).hexdigest()[:12]
    )
    previous_umask = os.umask(0o077)
    original_out, original_err = sys.stdout, sys.stderr
    handler = None
    previous_term = None
    try:
        directory = root / key
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        run_id = (
            datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ-")
            + uuid.uuid4().hex[:8]
        )
        path = directory / (run_id + ".json")
        with path.with_suffix(".lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            record = {
                "id": run_id,
                **info,
                "container": os.environ.get("HOSTNAME"),
                "state": "running",
                "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "finished_at": None,
                "exit_code": None,
            }
            atomic_json(path, record)
            monitor.start(run_id, info)
            stop_heartbeat = threading.Event()
            heartbeat = threading.Thread(
                target=monitor.heartbeat, args=(stop_heartbeat,), daemon=True
            )
            heartbeat.start()
            handler = _FileHandler(
                path.with_suffix(".log"),
                maxBytes=MAX_BYTES,
                backupCount=BACKUPS,
                encoding="utf-8",
            )
            handler.terminator = ""
            output_lock = threading.RLock()
            sys.stdout = _Tee(original_out, handler, output_lock)
            sys.stderr = _Tee(original_err, handler, output_lock)
            if threading.current_thread() is threading.main_thread():
                previous_term = signal.getsignal(signal.SIGTERM)

                def terminated(signum, frame):
                    raise SystemExit(128 + signum)

                signal.signal(signal.SIGTERM, terminated)
            code = 0
            try:
                print(
                    f"[Processing run] {run_id}; persistent log: {path.with_suffix('.log')}",
                    file=sys.stderr,
                    flush=True,
                )
                main()
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else (1 if exc.code else 0)
                if exc.code and not isinstance(exc.code, int):
                    print(exc.code, file=sys.stderr)
            except KeyboardInterrupt:
                code = 130
                print(
                    "Interrupted. Saved batches are retained.",
                    file=sys.stderr,
                    flush=True,
                )
            except BaseException:
                code = 1
                traceback.print_exc()
            finally:
                record.update(
                    state=(
                        "completed"
                        if code == 0
                        else "interrupted" if code in (130, 143) else "failed"
                    ),
                    exit_code=code,
                    finished_at=datetime.now(timezone.utc).isoformat(
                        timespec="seconds"
                    ),
                )
                print(
                    f"[Processing run] finished: {record['state']}; exit code {code}",
                    file=sys.stderr,
                    flush=True,
                )
                atomic_json(path, record)
                stop_heartbeat.set()
                monitor.finish(code)
                try:
                    _prune(directory)
                except OSError:
                    print(
                        "[Processing run] Could not prune older logs; the current log is retained.",
                        file=sys.stderr,
                        flush=True,
                    )
            return code
    finally:
        if previous_term is not None:
            signal.signal(signal.SIGTERM, previous_term)
        sys.stdout, sys.stderr = original_out, original_err
        if handler is not None:
            handler.close()
        os.umask(previous_umask)
