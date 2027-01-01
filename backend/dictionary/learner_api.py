"""An editor can inspect worker output here, never start an AI job or publish it."""

import json

from django.conf import settings
from django.views.decorators.http import require_http_methods

from django.db import connections
from .query_helpers import LEXICON
from .abbreviation_display import display
from lexicon_core import learner, learner_usage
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
    if mode not in ("pilot", "full", "previous"):
        raise ValueError("Invalid comparison")
    path = root / (mode + ".json")
    if not path.is_file() or path.is_symlink():
        raise LookupError("Comparison unavailable")
    report = json.loads(path.read_text())
    rows = report.pop("rows")
    if "expression_completion" in report:
        plan = report["expression_completion"]
        report["expression_completion"] = {
            k: plan[k] for k in ("candidates", "existing", "created", "updated", "links", "references", "held", "issues", "excluded")
        }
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
        if kind == "expressions":
            return bool(row.get("completion"))
        if kind == "queue":
            return row.get("queued", False)
        if kind == "unavailable":
            return not row.get("comparable")
        if kind.startswith("prefer-"):
            return (
                row.get("comparable")
                and (row.get("judgment") or {}).get("prefer") == kind[7:]
            )
        if kind == "technical":
            return any(
                t[0] == "semantic"
                and t[1]
                in (
                    "science",
                    "technology",
                    "engineering",
                    "energy",
                    "industry",
                    "mathematics",
                    "medicine",
                    "safety",
                    "materials",
                )
                for s in row["before"]
                for t in s.get("tags", [])
            )
        if kind == "graph":
            return bool((row.get("editorial") or {}).get("links"))
        if kind == "ready":
            if "selection" in row:
                return row["selection"] in ("B", "C")
            return bool(row["groups"] and not row["hold"])
        if kind == "held":
            return bool(row["hold"])
        if kind == "complex":
            return len(row["before"]) >= 3
        if kind == "simple":
            return len(row["before"]) == 1
        return not kind or kind == row["action"]

    filtered = [r for r in rows if match(r)]
    page_rows = filtered[(page - 1) * 24 : page * 24]
    names = {r["id"]: r["lemma"] for r in rows}
    for row in page_rows:
        if row.get("completion"):
            change = row["completion"]
            change["words"] = [names.get(i, "") for i in change["components"]]
            if change["action"] == "create":
                row.update(before=[], examples=0, links=0)
        if "entry_type" in row:
            kind = learner_usage.entry_type(row["lemma"], row["pos"], row["entry_type"])
            row["reading_type"] = kind
            row["display_lemma"] = display(row["lemma"], kind)
        card = row.get("fresh")
        if card and card.get("layout"):
            row["reading"] = learner.reading_groups(card)
            # Avoid sending a second copy of all examples on large cards.
            row["fresh"] = {
                k: v for k, v in card.items() if k not in ("layout", "senses")
            }
    organized = {row["id"]: row["reading"] for row in page_rows if "reading" in row}
    if organized:
        connections[LEXICON].ensure_connection()
        learner_usage.link_expressions(connections[LEXICON].connection, organized)
    pointer = root / "active.json"
    return respond(
        dict(
            **report,
            available=True,
            total=len(rows),
            matches=len(filtered),
            previous=mode == "previous",
            has_previous=(root / "previous.json").is_file(),
            has_full=(root / "full.json").is_file(),
            active=(
                json.loads(pointer.read_text())["revision"]
                if pointer.is_file()
                else None
            ),
            rows=page_rows
        )
    )
