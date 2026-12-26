"""Host-only, reversible compaction of older Ruslex SQLite snapshots."""

import os
import re
import shutil
import sqlite3
import tempfile
import time
import zipfile
from contextlib import closing
from pathlib import Path

from lexicon_core.disk_space import MIB, require_space
from scripts.storage import STAMP, exists, fingerprint, regular, sqlite_file, verify

CORE = re.compile(rf"before-core-{STAMP}\.db")
DICTIONARY = {"lexemes", "senses", "books", "pages", "lexeme_pages"}


def owned(path):
    return not path.is_symlink() and path.lstat().st_uid == os.geteuid()


def pinned(path):
    return exists(path.with_name(path.name + ".keep")) or exists(
        path.with_suffix(".keep")
    )


def matches(path, required):
    if not owned(path) or not sqlite_file(path):
        return False
    try:
        with closing(
            sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
        ) as db:
            tables = {
                r[0]
                for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            return required <= tables
    except sqlite3.Error:
        return False


def candidate(path, group):
    if not owned(path) or pinned(path) or os.path.ismount(path):
        return None
    if group == "historical":
        if not (
            re.fullmatch(STAMP, path.name)
            and path.is_dir()
            and {p.name for p in path.iterdir()} == {"lexicon.db", "admin.sqlite3"}
        ):
            return None
        source = path / "lexicon.db"
        admin = path / "admin.sqlite3"
        if not matches(admin, {"django_migrations", "django_content_type"}) or pinned(
            source
        ):
            return None
        signature = [fingerprint(path), fingerprint(admin)]
    else:
        if not CORE.fullmatch(path.name):
            return None
        source = path
        signature = []
    if exists(Path(str(source) + ".zip")) or not matches(source, DICTIONARY):
        return None
    signature.append(fingerprint(source))
    return dict(
        group=group,
        path=str(path),
        source=str(source),
        signature=signature,
        size=source.stat().st_size,
        modified=max(f[3] for f in signature) / 1e9,
    )


def archive_plan(root, historical):
    folders = [("repair", root / "lexicon" / "repair-backups", 2)]
    if historical:
        folders.append(("historical", root / "backups", 3))
    result = []
    for group, folder, keep in folders:
        if folder.parent.is_symlink() or folder.is_symlink():
            raise RuntimeError(f"Unsafe backup folder {folder}")
        if not folder.is_dir():
            continue
        rows = [row for path in folder.iterdir() if (row := candidate(path, group))]
        rows.sort(key=lambda r: (r["modified"], r["path"]), reverse=True)
        result.extend(
            row for row in rows[keep:] if time.time() - row["modified"] >= 3600
        )
    return result


def sync_folder(folder):
    fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def check_copy(archive, source):
    with zipfile.ZipFile(archive) as saved, source.open("rb") as original:
        with saved.open(source.name) as copy:
            while chunk := original.read(MIB):
                if chunk != copy.read(len(chunk)):
                    raise RuntimeError("Archive verification failed")
            if copy.read(1):
                raise RuntimeError("Unexpected archive data")


def compact(row):
    path = Path(row["path"])
    source = Path(row["source"])
    folder = source.parent
    target = source.with_name(source.name + ".zip")
    if candidate(path, row["group"]) != row:
        raise RuntimeError("Changed backup. Preview again.")
    require_space("archive verification", [(folder, row["size"] + MIB)])
    verify(source, "lexemes")
    if row["group"] == "historical":
        verify(folder / "admin.sqlite3", "django_migrations")
    # An interruption may leave both copies. Never overwrite an existing archive.
    tmp = tempfile.NamedTemporaryFile(dir=folder, prefix=".pack-", delete=False)
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=3) as saved:
            with saved.open(source.name, "w", force_zip64=True) as output, source.open(
                "rb"
            ) as original:
                shutil.copyfileobj(original, output, MIB)
        tmp.flush()
        os.fsync(tmp.fileno())
        saved_bytes = row["size"] - tmp.tell()
        if saved_bytes <= 0:
            return 0
        check_copy(tmp.name, source)
        # Creating the temporary file changes the parent directory times.
        if (
            not owned(path)
            or pinned(path)
            or pinned(source)
            or not sqlite_file(source)
            or fingerprint(source) != row["signature"][-1]
        ):
            raise RuntimeError("Changed backup during compression")
        if row["group"] == "historical" and (
            set(p.name for p in folder.iterdir())
            != {"lexicon.db", "admin.sqlite3", Path(tmp.name).name}
            or fingerprint(folder / "admin.sqlite3") != row["signature"][1]
            or fingerprint(folder)[:2] != row["signature"][0][:2]
        ):
            raise RuntimeError("Changed historical backup directory")
        os.link(tmp.name, target)
        os.unlink(tmp.name)
        sync_folder(folder)
        if (
            not os.path.samestat(os.fstat(tmp.fileno()), target.lstat())
            or pinned(path)
            or pinned(source)
            or fingerprint(source) != row["signature"][-1]
        ):
            raise RuntimeError("Backup changed. Both copies preserved.")
        source.unlink()
        sync_folder(folder)
        return saved_bytes
    finally:
        tmp.close()
        Path(tmp.name).unlink(missing_ok=True)


def unpack(archive, destination):
    """Extract one expected member to a private temporary directory for restore."""
    if not regular(archive):
        raise RuntimeError("Unsafe archive")
    with zipfile.ZipFile(archive) as saved:
        if saved.namelist() != ["lexicon.db"]:
            raise RuntimeError("Expected exactly one lexicon.db")
        size = saved.getinfo("lexicon.db").file_size
        require_space("unpack lexicon", [(destination.parent, size)])
        with saved.open("lexicon.db") as source, destination.open("xb") as output:
            shutil.copyfileobj(source, output, MIB)
    if destination.stat().st_size != size or not matches(destination, DICTIONARY):
        raise RuntimeError("Archive does not contain a Ruslex dictionary")
    verify(destination, "lexemes")
