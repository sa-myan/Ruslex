"""An editor can inspect worker output here, never start an AI job or publish it."""

import json

from django.conf import settings
from django.views.decorators.http import require_http_methods

from .api import api_errors, require, respond


@api_errors
@require_http_methods(["GET"])
def preview(request):
    denied = require(request, "edit")
    if denied is not None:
        return denied
    root = settings.DATA_DIR / "processing-status" / "learner"
    latest = root / "latest.json"
    if not latest.is_file():
        return respond({"available": False})
    mode = request.GET.get("mode") or json.loads(latest.read_text())["mode"]
    if mode not in ("pilot", "full"):
        raise ValueError("Invalid comparison")
    path = root / (mode + ".json")
    if not path.is_file() or path.is_symlink():
        raise LookupError("Comparison unavailable")
    report = json.loads(path.read_text())
    rows = report.pop("rows")
    page = int(request.GET.get("page", "1"))
    if not 1 <= page <= 100000:
        raise ValueError("Invalid page")
    query = (
        request.GET.get("q", "").strip().lower().replace("ё", "е").replace("\u0301", "")
    )
    kind = request.GET.get("filter", "")

    def match(row):
        if (
            query
            and query not in row["lemma"].lower().replace("ё", "е")
            and query != str(row["id"])
        ):
            return False
        if kind == "ready":
            return bool(row["groups"] and not row["hold"])
        if kind == "held":
            return bool(row["hold"])
        if kind == "complex":
            return len(row["before"]) >= 3
        if kind == "simple":
            return len(row["before"]) == 1
        return not kind or kind == row["action"]

    filtered = [r for r in rows if match(r)]
    pointer = root / "active.json"
    return respond(
        dict(
            **report,
            available=True,
            total=len(rows),
            matches=len(filtered),
            has_full=(root / "full.json").is_file(),
            active=(
                json.loads(pointer.read_text())["revision"]
                if pointer.is_file()
                else None
            ),
            rows=filtered[(page - 1) * 24 : page * 24]
        )
    )
