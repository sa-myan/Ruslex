"""Private, disposable rehearsals and verified pre-apply SQLite snapshots."""

from contextlib import closing, contextmanager
from pathlib import Path
import os
import sqlite3
import tempfile

from django.db import connections, transaction
from lexicon_core.disk_space import database_bytes, require_space
from .query_helpers import LEXICON


def _space(path, size):
    try:
        require_space("AI review", [(path, size)])
    except RuntimeError as exc:
        raise ValueError(
            "Insufficient space for AI review. Check server storage."
        ) from exc


def _copy(source, target):
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
        with closing(sqlite3.connect(target)) as copy:
            db.backup(copy)


@contextmanager
def rehearsal():
    """Swap only this request's connection. Never change shared database settings."""
    live = connections[LEXICON]
    source = Path(live.settings_dict["NAME"]).resolve()
    with tempfile.TemporaryDirectory(prefix="ruslex-review-") as folder:
        path = Path(folder) / "preview.db"
        _space(path, 2 * database_bytes(source))
        _copy(source, path)
        local = live.copy()
        local.settings_dict["NAME"] = path
        connections[LEXICON] = local
        try:
            with transaction.atomic(using=LEXICON):
                yield local.connection
                transaction.set_rollback(True, using=LEXICON)
        finally:
            connections[LEXICON] = live
            local.close()


@contextmanager
def locked_database():
    """Reserve SQLite's writer slot before checking and backing up the same state."""
    live = connections[LEXICON]
    live.ensure_connection()
    previous = live.transaction_mode
    live.transaction_mode = "IMMEDIATE"
    try:
        with transaction.atomic(using=LEXICON, durable=True):
            yield live.connection
    finally:
        live.transaction_mode = previous


def backup():
    # Called before the first write under BEGIN IMMEDIATE. Use a separate reader:
    # SQLite cannot back up a connection inside its own write transaction.
    source = Path(connections[LEXICON].settings_dict["NAME"]).resolve()
    folder = source.parent / "review-backups"
    if folder.is_symlink():
        raise ValueError("Unsafe review backup directory")
    _space(folder, 2 * database_bytes(source))
    folder.mkdir(mode=0o700, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix="before-ai-", suffix=".db", dir=folder)
    os.close(fd)
    path = Path(name)
    try:
        _copy(source, path)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as copy:
            if copy.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise ValueError("Review backup failed its integrity check")
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return path.name
