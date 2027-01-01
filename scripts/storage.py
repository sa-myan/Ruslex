"""Host-only backup retention. Never mount backups or Docker into the web app."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import stat
import sys
import tempfile
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lexicon_core.disk_space import MIB, preflight, volume
from scripts.backup import data_root

RECLAIM = ".ruslex-reclaim-v1"
ENABLED = ".ruslex-retention-v1"
DEPLOY = ".ruslex-deployment-v1"
PAIR = {DEPLOY, "lexicon.db", "admin.sqlite3"}
STAMP = r"[0-9]{8}-[0-9]{6}-[0-9]{6}"
PURPOSES = """
learner-expressions usage identity-cleanup identity-audit book-reference-review reference-reconciliation
book-references deterministic-book-references context-meanings form-stress
forms-backfill participles-backfill ai-headwords paronym-proposals relationship-proposals
book-stress-suggestions pronunciation-review-queue pronunciation-review-candidates
abbreviation-classification construction-approval pos-repair russian-spelling
sense-cleanup-stage backfill
""".split()
ROUTINE = re.compile(
    rf"before-stress-(?:{'|'.join(PURPOSES)})-{STAMP}\.db"
    r"|before-(?:families|quality|origin-backfill|source-media)-"
    r"\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d\.\d{6}\+00-00\.db"
)
KEEP = {"processing": 5, "deployment": 3}


def regular(path):
    s = path.lstat()
    return stat.S_ISREG(s.st_mode) and s.st_nlink == 1


def exists(path):
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def sqlite_file(path):
    if not regular(path) or any(
        exists(Path(str(path) + suffix)) for suffix in ("-wal", "-shm", "-journal")
    ):
        return False
    with path.open("rb") as file:
        header = file.read(100)
    if len(header) < 100 or header[:16] != b"SQLite format 3\x00":
        return False
    page = int.from_bytes(header[16:18], "big")
    return (65536 if page == 1 else page) * int.from_bytes(
        header[28:32], "big"
    ) == path.stat().st_size


def fingerprint(path):
    s = path.lstat()
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]


def inspect(path):
    if path.is_symlink() or os.path.ismount(path):
        return None
    files = [path]
    kind = "protected"
    if path.is_dir():
        files = sorted(f for f in path.iterdir() if stat.S_ISREG(f.lstat().st_mode))
        if (
            re.fullmatch(STAMP, path.name)
            and {f.name for f in path.iterdir()} == PAIR
            and regular(path / DEPLOY)
            and (path / DEPLOY).stat().st_size == 0
            and all(sqlite_file(path / n) for n in PAIR - {DEPLOY})
        ):
            kind = "deployment"
    elif path.is_file() and path.name.endswith((".db", ".sqlite3")):
        if ROUTINE.fullmatch(path.name) and sqlite_file(path):
            kind = "processing"
    else:
        return None
    if (
        exists(path.with_name(path.name + ".keep"))
        or exists(path.with_suffix(".keep"))
        or path.lstat().st_uid != os.geteuid()
    ):
        kind = "protected"
    sig = [fingerprint(path)] + [fingerprint(f) for f in files if f != path]
    return dict(
        name=path.name,
        kind=kind,
        size=sum(f.lstat().st_size for f in files),
        modified=max(s[3] for s in sig) / 1e9,
        sig=sig,
        remove=False,
    )


def inventory(folder):
    now = time.time()
    rows = [
        item
        for path in folder.iterdir()
        if not path.name.startswith(".") and (item := inspect(path))
    ]
    rows.sort(key=lambda r: (r["modified"], r["name"]), reverse=True)
    for kind, minimum in KEEP.items():
        days, weeks = set(), set()
        for index, row in enumerate(r for r in rows if r["kind"] == kind):
            age = now - row["modified"]
            stamp = datetime.fromtimestamp(row["modified"], timezone.utc)
            day, week = stamp.date(), stamp.isocalendar()[:2]
            if (
                index >= minimum
                and age >= 3600
                and not (age < 7 * 86400 and day not in days)
                and not (age < 28 * 86400 and week not in weeks)
            ):
                row["remove"] = True
            days.add(day)
            weeks.add(week)
    return rows


def digest(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()[:16]


def verify(path, table):
    with closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone() or db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise RuntimeError(f"Invalid retained backup {path}. Cleanup cancelled.")


def rotate(folder, rows):
    expired = [r for r in rows if r["remove"]]
    for kind in {r["kind"] for r in expired}:
        survivors = [r for r in rows if r["kind"] == kind and not r["remove"]]
        if len(survivors) < KEEP[kind]:
            raise RuntimeError("Too few recovery points")
        for row in survivors[:2]:
            path = folder / row["name"]
            if kind == "deployment":
                verify(path / "admin.sqlite3", "django_migrations")
                path = path / "lexicon.db"
            verify(path, "lexemes")
    if expired and inventory(folder) != rows:
        raise RuntimeError("Backup inventory changed. Preview again.")
    for row in expired:
        path = folder / row["name"]
        if inspect(path) != {**row, "remove": False}:
            raise RuntimeError("Backup changed. Preview again.")
        if row["kind"] == "deployment":
            # Move the whole pair out of the restore namespace before unlinking.
            retired = folder / (".retired-" + path.name)
            if exists(retired):
                raise RuntimeError(
                    "Incomplete previous rotation. Inspect " + str(retired)
                )
            path.rename(retired)
            for name in PAIR:
                (retired / name).unlink()
            retired.rmdir()
        else:
            path.unlink()
        print("Removed expired backup", path.name, file=sys.stderr)


def summary(folder, rows):
    return dict(
        updated_at=int(time.time()),
        enabled=enabled(folder),
        count=len(rows),
        size=sum(r["size"] for r in rows),
        eligible=sum(r["remove"] for r in rows),
        eligible_bytes=sum(r["size"] for r in rows if r["remove"]),
        free=volume(folder)[1]["free"],
    )


def publish(root, info):
    directory = root / "processing" / "status"
    if directory.is_symlink() or directory.parent.is_symlink():
        raise RuntimeError("Unsafe processing status directory")
    directory.mkdir(parents=True, exist_ok=True)
    file = tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False)
    try:
        with file:
            json.dump(info, file)
        Path(file.name).replace(directory / "storage-summary")
    finally:
        Path(file.name).unlink(missing_ok=True)


def reclaim_enabled(folder):
    marker = folder / RECLAIM
    return (
        exists(marker)
        and regular(marker)
        and marker.stat().st_size == 0
        and marker.stat().st_uid == os.geteuid()
    )


def enabled(folder):
    marker = folder / ENABLED
    return exists(marker) and regular(marker) and marker.stat().st_size == 0


@contextmanager
def locked(folder):
    if folder.is_symlink() or not folder.is_dir():
        raise RuntimeError("Expected a real backups directory")
    fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def operate(root, action, confirm=None):
    folder = root / "backups"
    with locked(folder):
        rows = inventory(folder)
        if action == "plan":
            for row in rows:
                if row["remove"]:
                    print(f"Would remove {row['size']/MIB:.1f} MiB  {row['name']}")
            print(
                "One-time cleanup: ./manage.sh storage cleanup --confirm", digest(rows)
            )
            print(
                "Clean and enable automatic rotation: ./manage.sh storage enable --confirm",
                digest(rows),
            )
        elif action == "disable":
            if reclaim_enabled(folder):
                (folder / RECLAIM).unlink()
            if enabled(folder):
                (folder / ENABLED).unlink()
        elif action in {"cleanup", "enable"} or (
            action == "maintain" and enabled(folder)
        ):
            if action != "maintain" and confirm != digest(rows):
                raise RuntimeError(
                    "Missing or stale confirmation. Run ./manage.sh storage plan again."
                )
            rotate(folder, rows)
            if action == "enable" and not enabled(folder):
                (folder / ENABLED).touch(mode=0o600, exist_ok=False)
            rows = inventory(folder)
        info = summary(folder, rows)
        if action not in {"status", "plan"}:
            publish(root, info)
        if action != "maintain":
            print(
                f"Backups: {info['count']} ({info['size']/MIB:.1f} MiB). Eligible: {info['eligible']} ({info['eligible_bytes']/MIB:.1f} MiB)."
            )
            repairs = root / "lexicon" / "repair-backups"
            if not repairs.is_symlink() and repairs.is_dir():
                sizes = [f.stat().st_size for f in repairs.iterdir() if regular(f)]
                print(
                    f"Repair backups (separate): {len(sizes)} files, {sum(sizes)/MIB:.1f} MiB"
                )
            print(
                "Automatic repair compression and image cleanup:",
                reclaim_enabled(folder),
            )
            for name, path in (
                ("Host", Path("/")),
                ("Dictionary", root / "lexicon"),
                ("Processing", root / "processing"),
            ):
                disk = volume(path)[1]
                print(
                    f"{name}: {disk['free']/MIB:.1f} MiB free of {disk['total']/MIB:.1f} MiB, free inodes {disk['inodes']}"
                )
            print(
                f"Free on backup volume: {info['free']/MIB:.1f} MiB. Automatic retention: {info['enabled']}"
            )
        return info


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "action",
        nargs="?",
        default="status",
        choices=(
            "status",
            "plan",
            "cleanup",
            "enable",
            "disable",
            "refresh",
            "maintain",
            "check",
        ),
    )
    cli.add_argument("operation", nargs="?")
    cli.add_argument("--confirm")
    args = cli.parse_args()
    try:
        root = data_root()
        if args.action == "check":
            preflight(root, args.operation)
        elif args.operation:
            cli.error("Unexpected operation")
        else:
            operate(root, args.action, args.confirm)
    except (RuntimeError, OSError, ValueError, sqlite3.Error) as exc:
        sys.exit(f"Storage error: {exc}")
