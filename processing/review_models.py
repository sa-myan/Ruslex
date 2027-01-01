"""Reference reviews keep one decision per evidence revision, across model changes."""

import json
import re

from .storage import atomic_json


def model_id(value):
    """Allow full provider IDs, including nested catalogs and tagged variants."""
    if not isinstance(value, str) or not re.fullmatch(
        r"[^\s/\x00-\x1f-][^\s/\x00-\x1f]*(?:/[^\s/\x00-\x1f]+)+", value
    ):
        raise ValueError("Specify a full provider/model ID from the available models")
    return value


def sources(settings):
    return (settings["model"], *settings.get("previous_models", []))


def resume(work, settings):
    """Change only the requested model. Never relax version, mode or scope."""
    path = work / "manifest.json"
    if path.is_file():
        old = json.loads(path.read_text())
        other = {k: v for k, v in old.items() if k not in {"model", "previous_models"}}
        if other != {k: v for k, v in settings.items() if k != "model"}:
            raise ValueError("Review settings changed; use a new review name")
        if old["model"] == settings["model"]:
            return
        previous = [m for m in sources(old) if m != settings["model"]]
        settings = dict(settings, previous_models=previous)
    atomic_json(path, settings)


def registered(work, current, saved):
    if saved == current:
        return True
    manifest = work / "manifest.json"
    if not manifest.is_file():
        return False
    settings = json.loads(manifest.read_text())
    return current == settings.get("model") and saved in sources(settings)
