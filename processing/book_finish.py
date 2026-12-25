"""Versioned post-promotion requirements, without rewriting legacy checkpoints."""
from pathlib import Path
import json

from .storage import atomic_json

REQUIREMENTS = "book_finish_requirements.json"
STRESS_SUGGESTIONS = "stress_suggestions_completion.json"
REFERENCES = "book_references_completion.json"
ATTRIBUTION = "book_attribution_completion.json"
PARONYMS = "book_paronyms_completion.json"


def receipt(work: Path, filename: str, book: str) -> dict | None:
    path = work / filename
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("book") != book or data.get("completed") is not True:
        raise RuntimeError(f"Invalid book checkpoint: {filename}")
    return data


def required(work: Path, book: str) -> bool:
    path = work / REQUIREMENTS
    if not path.is_file():
        return False
    if json.loads(path.read_text(encoding="utf-8")) not in ({"book": book, "version": 1}, {"book": book, "version": 2}):
        raise RuntimeError("Invalid book-finish requirements")
    return True


def references_required(work: Path, book: str) -> bool:
    return required(work, book) and json.loads((work / REQUIREMENTS).read_text())["version"] == 2


def enroll(work: Path, book: str, *, references=False) -> None:
    if not required(work, book):
        atomic_json(work / REQUIREMENTS, {"book": book, "version": 2 if references else 1})


def enroll_unfinished(work: Path, book: str) -> None:
    """Do not reopen a historically finished book or redo its paid audits."""
    if required(work, book):
        return
    headwords = work / "headword_ai_completion.json"
    if (headwords.is_file()
            and json.loads(headwords.read_text(encoding="utf-8")).get("book") == book
            and receipt(work, "family_completion.json", book)):
        return
    enroll(work, book)
