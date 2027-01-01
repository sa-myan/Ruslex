"""Wire format for the review coordinator and the unprivileged model worker."""

import json
import os
import re
import tempfile
from pathlib import Path

from .repair import fingerprint

RUN = re.compile(r"[0-9a-f]{24}")
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,47}/[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}")
VERSION = 1


def read(path, default=None):
    if not path.is_file():
        return default
    if path.is_symlink():
        raise ValueError("Invalid review file")
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def material(category, record):
    # Existing examples, senses, parent, membership, source proposal and
    # previous peers must all still match. Only added peer context can vary.
    evidence = dict(record["evidence"])
    peers = evidence.pop("established_members", []) if category == "families" else []
    return dict(
        key=fingerprint(
            [category, record["id"], evidence, record["options"], record["allow_apply"]]
        ),
        peers=peers,
    )


def compatible(old, current):
    return (
        old["key"] == current["key"]
        and current["peers"][: len(old["peers"])] == old["peers"]
    )


def validate_answer(task, value):
    if not isinstance(value, dict) or set(value) != {
        "action",
        "reason",
        "confidence",
        "choice",
        "text",
    }:
        raise ValueError("Invalid answer schema")
    action = value["action"]
    if not isinstance(action, str) or action not in task["actions"]:
        raise ValueError("Choose an offered action")
    if value["confidence"] not in ("high", "medium", "low"):
        raise ValueError("Invalid confidence")
    if (
        not isinstance(value["reason"], str)
        or not value["reason"].strip()
        or len(value["reason"]) > 600
    ):
        raise ValueError("Explain the decision")
    text = value["text"]
    if not isinstance(text, str) or len(text) > 600:
        raise ValueError("Invalid explanation")
    if action == "correct" and task["category"] == "paronyms":
        if not all(w["lemma"].casefold() in text.casefold() for w in task["words"]):
            raise ValueError("Name both Russian words in the correction")
    elif text:
        raise ValueError("Unexpected correction")
    if action in ("admit", "select", "merge"):
        if (
            type(value["choice"]) is not int
            or str(value["choice"]) not in task["options"]
        ):
            raise ValueError("Invalid option")
    elif value["choice"] is not None:
        raise ValueError("Unexpected choice")
    return value
