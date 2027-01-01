"""Independent, local comparison against rendered physical pages, never PDF text layers."""

from collections import Counter
from difflib import SequenceMatcher
from hashlib import sha256
import json
import os
import re
import subprocess
import tempfile

from lexicon_core import book_refs
from .storage import atomic_json


def original(db, bid, root):
    if not book_refs.has_table(db, "source_media"):
        return
    row = db.execute(
        """SELECT digest FROM source_media WHERE book_id=? AND page_id IS NULL
        AND source_key='original' AND mime='application/pdf'""",
        (bid,),
    ).fetchone()
    if not row or not re.fullmatch("[0-9a-f]{64}", row[0]):
        return
    path = root / row[0]
    if path.is_symlink() or not path.is_file():
        return
    digest = sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return path if digest.hexdigest() == row[0] else None


def recognize(pdf, page):
    with tempfile.TemporaryDirectory() as tmp:
        image = os.path.join(tmp, "page")

        def call(*args):
            return subprocess.run(
                args,
                cwd=tmp,
                timeout=90,
                check=True,
                env={**os.environ, "OMP_THREAD_LIMIT": "1"},
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            ).stdout

        call(
            "pdftoppm",
            "-f",
            str(page),
            "-l",
            str(page),
            "-singlefile",
            "-scale-to",
            "2400",
            "-gray",
            str(pdf.resolve()),
            image,
        )
        return call("tesseract", image + ".pgm", "stdout", "-l", "rus").decode("utf8")


def tokens(text):
    import unicodedata

    text = (
        unicodedata.normalize("NFC", text).casefold().replace("́", "").replace("̀", "")
    )
    text = re.sub(r"(?<=[а-яё])-\s*\n\s*(?=[а-яё])", "", text)
    return re.findall("[а-яёѣі]+|[0-9]+", text)


def differences(reading, second):
    # Markdown media filenames contain numbers unrelated to printed prose.
    reading = re.sub(r"!\[[^]\n]*\]\([^)\n]*\)|https?://\S+", " ", reading)
    a, b = tokens(reading), tokens(second)
    if min(len(a), len(b)) < 6:
        return dict(status="insufficient_text")
    # Compare bags first. Columns and exercise tables often change reading order.
    shared = sum((Counter(a) & Counter(b)).values())
    overlap = round(2 * shared / (len(a) + len(b)), 3)
    if overlap < 0.6 or max(len(a), len(b)) > 2500:
        return dict(status="check_page_alignment", overlap=overlap)
    pairs = []
    for kind, i, j, k, l in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if kind != "equal":
            anchored = (
                j - i == l - k == 1
                and min(i, k) >= 2
                and j + 2 <= len(a)
                and l + 2 <= len(b)
                and a[i - 2 : i] == b[k - 2 : k]
                and a[j : j + 2] == b[l : l + 2]
            )
            pairs.append(dict(at=i, reading=a[i:j], second=b[k:l], anchored=anchored))
    return dict(
        status="differences" if pairs else "same_words", overlap=overlap, spans=pairs
    )


def compare(pdf, page, reading, root):
    if type(page) is not int or page < 1:
        return dict(status="invalid_pdf_page")
    path = root / "rus-2400-v1" / pdf.name / f"{page}.json"
    try:
        if path.is_file():
            text = json.loads(path.read_text(encoding="utf8"))
            if not isinstance(text, str):
                raise ValueError("Invalid OCR cache entry")
        else:
            text = recognize(pdf, page)
            atomic_json(path, text)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return dict(status="comparison_failed", error=type(exc).__name__)
    return differences(reading, text)
