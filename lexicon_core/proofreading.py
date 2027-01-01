"""Read-only, exact-page overlays shared by the reader, imports and sense trials."""

import json
import os
from pathlib import Path
import re
from .repair import fingerprint


def key(title, edition, number, raw):
    return fingerprint([title, edition, number, raw])


def status_dir():
    if os.environ.get("DATA_DIR"):
        return Path(os.environ["DATA_DIR"]) / "processing-status" / "proofread"
    return Path(os.environ.get("RUSLEX_STATUS_DIR", "/work/status")) / "proofread"


def apply(raw, edits, start=0, end=None):
    """Apply exact spans within the requested raw window. Offsets never drift."""
    end = len(raw) if end is None else end
    cursor = start
    result = []
    for edit in edits:
        at, before, after = edit["at"], edit["before"], edit["after"]
        if at < start or at + len(before) > end:
            continue
        if at < cursor or raw[at : at + len(before)] != before:
            raise ValueError("Stale or overlapping OCR correction")
        result.extend([raw[cursor:at], after])
        cursor = at + len(before)
    return "".join(result) + raw[cursor:end]


class Readings:
    """Pin one activation index per operation. Missing pages use the raw source."""

    def __init__(self, root=None):
        self.root = root or status_dir()
        path = self.root / "active.json"
        self.index = json.loads(path.read_text()) if path.is_file() else {}

    def page(self, title, edition, number, raw):
        if not self.index:
            return None
        identity = key(title, edition, number, raw)
        revision = self.index.get(identity)
        if not revision or not re.fullmatch("[a-f0-9]{64}", revision):
            return None
        row = json.loads((self.root / "pages" / (revision + ".json")).read_text())
        if row["key"] != identity or fingerprint(row) != revision:
            raise ValueError("Invalid OCR overlay")
        return row
