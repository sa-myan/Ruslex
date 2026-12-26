"""Attach local OCR companion images/original PDF without extracting archives."""

import hashlib
import posixpath
import re
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote
from lexicon_core import repair
from .storage import read_database, write_database, snapshot

MAX_FILE = 50_000_000
IMAGE = re.compile(r"!\[[^\]]*\]\(([^)]+)\)")


def mime(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    raise ValueError("Only PNG, JPEG, WebP and PDF sources are supported")


@contextmanager
def source_files(source):
    if source.is_dir():
        names = [
            p.relative_to(source).as_posix()
            for p in source.rglob("*")
            if p.is_file() and not p.is_symlink()
        ]

        def read(name):
            path = (source / name).resolve()
            if (
                not path.is_relative_to(source.resolve())
                or path.stat().st_size > MAX_FILE
            ):
                raise ValueError("Unsafe or oversized source file")
            return path.read_bytes()

        yield names, read
    elif source.suffix.lower() == ".zip":
        with zipfile.ZipFile(source) as archive:
            names = [info.filename for info in archive.infolist() if not info.is_dir()]
            if len(names) != len(set(names)):
                raise ValueError("Duplicate archive member names")

            def read(name):
                info = archive.getinfo(name)
                if info.file_size > MAX_FILE:
                    raise ValueError("Source media file is too large")
                return archive.read(name)

            yield names, read
    else:
        yield [], lambda name: b""


def plan(source, db_path, book, pdf=None):
    with read_database(db_path) as db:
        books = repair.rows(db, "SELECT id FROM books WHERE title=?", (book,))
        if len(books) != 1:
            raise ValueError("Book must identify one edition")
        bid = books[0]["id"]
        pages = repair.rows(db, "SELECT id,markdown FROM pages WHERE book_id=?", (bid,))
    page_hashes = {}
    for page in pages:
        page_hashes.setdefault(
            repair.fingerprint(page["markdown"].replace("\r\n", "\n")), []
        ).append(page["id"])
    assets = []
    missing = []
    with source_files(source) as (names, read):
        names = set(names)
        for name in sorted(names):
            if (
                name.startswith("__MACOSX/")
                or Path(name).name.startswith(".")
                or not name.lower().endswith((".md", ".markdown"))
            ):
                continue
            text = read(name).decode("utf-8-sig").replace("\r\n", "\n")
            matches = page_hashes.get(repair.fingerprint(text), [])
            if len(matches) != 1:
                if IMAGE.search(text):
                    missing.append(
                        {
                            "source": name,
                            "reason": "Page content does not match one stored page",
                        }
                    )
                continue
            for raw in IMAGE.findall(text):
                value = raw.strip()
                key = (
                    value[1 : value.index(">")]
                    if value.startswith("<") and ">" in value
                    else value.split()[0]
                )
                if re.match(r"^(?:https?:|data:|//)", key, re.I):
                    continue
                decoded = unquote(key)
                target = posixpath.normpath(
                    posixpath.join(posixpath.dirname(name), decoded)
                )
                if (
                    target.startswith(("../", "/"))
                    or "\\" in target
                    or target not in names
                ):
                    missing.append(
                        {
                            "source": key,
                            "reason": "Companion file missing or outside the source archive",
                        }
                    )
                    continue
                data = read(target)
                try:
                    kind = mime(data)
                except ValueError as exc:
                    missing.append({"source": key, "reason": str(exc)})
                    continue
                if not kind.startswith("image/"):
                    continue
                assets.append(
                    {
                        "book_id": bid,
                        "page_id": matches[0],
                        "source_key": key,
                        "mime": kind,
                        "digest": hashlib.sha256(data).hexdigest(),
                        "member": target,
                    }
                )
        if pdf is not None:
            if pdf.stat().st_size > MAX_FILE:
                raise ValueError("PDF is too large")
            data = pdf.read_bytes()
            if mime(data) != "application/pdf":
                raise ValueError("Original source is not a PDF")
            assets.append(
                {
                    "book_id": bid,
                    "page_id": None,
                    "source_key": "original",
                    "mime": "application/pdf",
                    "digest": hashlib.sha256(data).hexdigest(),
                    "pdf_path": str(pdf),
                }
            )
        else:
            originals = [n for n in names if n.lower().endswith(".pdf")]
            if len(originals) == 1:
                try:
                    data = read(originals[0])
                    if mime(data) == "application/pdf":
                        assets.append(
                            {
                                "book_id": bid,
                                "page_id": None,
                                "source_key": "original",
                                "mime": "application/pdf",
                                "digest": hashlib.sha256(data).hexdigest(),
                                "member": originals[0],
                            }
                        )
                except ValueError as exc:
                    missing.append({"source": originals[0], "reason": str(exc)})
    return assets, missing


def attach(db_path, source, media_root, backups, *, book, pdf=None, confirmed=False):
    assets, missing = plan(source, db_path, book, pdf)
    report = {"assets": len(assets), "unavailable": missing, "data_mutation": "none"}
    if not confirmed:
        return report
    with read_database(db_path) as db:
        if not repair.installed(db):
            raise ValueError("Apply the core upgrade first")
    if not assets:
        return report
    backups.mkdir(parents=True, exist_ok=True)
    backup = backups / ("before-source-media-" + repair.now().replace(":", "-") + ".db")
    snapshot(db_path, backup)
    backup.chmod(0o600)
    media_root.mkdir(parents=True, exist_ok=True)
    with source_files(source) as (_, read), write_database(db_path) as db:
        db.execute("BEGIN IMMEDIATE")
        for asset in assets:
            data = (
                Path(asset["pdf_path"]).read_bytes()
                if "pdf_path" in asset
                else read(asset["member"])
            )
            if hashlib.sha256(data).hexdigest() != asset["digest"]:
                raise ValueError("Source media changed during attachment")
            target = media_root / asset["digest"]
            if target.is_symlink():
                raise ValueError("Unsafe media destination")
            if target.exists():
                if hashlib.sha256(target.read_bytes()).hexdigest() != asset["digest"]:
                    raise ValueError("Existing media checksum mismatch")
            else:
                temporary = None
                try:
                    with tempfile.NamedTemporaryFile(
                        dir=media_root, prefix=".stage-", delete=False
                    ) as output:
                        temporary = Path(output.name)
                        output.write(data)
                    temporary.chmod(0o640)
                    temporary.replace(target)
                except PermissionError as exc:
                    raise PermissionError(
                        "Cannot write source media. Run ./process.sh repair-media, "
                        "then retry the same command."
                    ) from exc
                finally:
                    if temporary is not None:
                        temporary.unlink(missing_ok=True)
            # The page matching the source is rechecked after acquiring the write lock.
            if asset["page_id"] is not None:
                page = db.execute(
                    "SELECT markdown FROM pages WHERE id=? AND book_id=?",
                    (asset["page_id"], asset["book_id"]),
                ).fetchone()
                if not page or asset["source_key"] not in page[0]:
                    raise ValueError("Source page changed while attaching media")
            existing = db.execute(
                "SELECT id,digest FROM source_media WHERE book_id=? AND page_id IS ? AND source_key=?",
                (asset["book_id"], asset["page_id"], asset["source_key"]),
            ).fetchone()
            if existing:
                if existing[1] != asset["digest"]:
                    raise ValueError(
                        "A different attachment already exists; review it before replacing"
                    )
                continue
            db.execute(
                "INSERT INTO source_media(book_id,page_id,source_key,digest,mime) VALUES(?,?,?,?,?)",
                tuple(
                    asset[k]
                    for k in ("book_id", "page_id", "source_key", "digest", "mime")
                ),
            )
    return {**report, "data_mutation": "media_attached", "backup": str(backup)}
