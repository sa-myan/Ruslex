"""Editor-only second-pass reports and explicit application via existing reviews."""

import json
import sqlite3

from django.conf import settings
from django.db import IntegrityError, connections, transaction
from django.views.decorators.http import require_http_methods

from lexicon_core import exception_review, repair

from . import constructions, ocr_review, sense_cleanup, services
from .api import api_errors, data, require, respond
from .query_helpers import LEXICON
from . import review_batch, review_repairs


def load_report(name):
    if not exception_review.valid_name(name):
        raise ValueError("Invalid audit name")
    path = settings.DATA_DIR / "processing-status" / "ai-reviews" / f"{name}.json"
    if not path.is_file() or path.is_symlink():
        raise LookupError("No completed AI second pass under that audit name")
    report = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(report, dict)
        or not isinstance(report.get("category"), str)
        or not isinstance(report.get("rows"), list)
        or report.get("version") != exception_review.VERSION
        or report.get("name") != name
        or report.get("category") not in exception_review.QUEUES
    ):
        raise ValueError("Unrecognized AI second-pass report")
    return report


@transaction.atomic(using=LEXICON)
def apply_one(category, result, username):
    connection = connections[LEXICON]
    connection.ensure_connection()
    current = exception_review.item(connection.connection, category, result["id"])
    if not current or current["revision"] != result["revision"]:
        raise ValueError("Already decided or evidence changed since this pass")
    value = exception_review.decision(
        category,
        current,
        {
            key: result[key]
            for key in ("id", "action", "choice", "confidence", "reason")
        },
    )
    if not exception_review.can_apply(category, current, value):
        raise ValueError("This recommendation requires individual human review")
    review_id, action = value["id"], value["action"]
    actor = f"{username} (AI second pass: {result['model']})"
    note = f"AI second pass ({result['model']}): {value['reason']}"[:1000]
    if category == "lexemes":
        services.update_word(review_id, {"human_status": "kept"})
    elif category == "constructions":
        constructions.update_status(review_id, "kept", actor=actor)
    elif category == "ocr":
        ocr_review.decide(review_id, "admit", value["choice"], note)
    elif category == "meanings":
        sense_cleanup.decide(review_id, "keep", notes=note)
    else:
        raise ValueError("Apply this recommendation in the original review")


@api_errors
@require_http_methods(["GET", "POST"])
def audit(request, name):
    denied = require(request, "edit")
    if denied is not None:
        return denied
    report = load_report(name)
    revision = repair.fingerprint(report)
    if request.method == "GET":
        return respond({**report, "revision": revision})
    if report["category"] in review_batch.CATEGORIES:
        raise ValueError("Review these decisions in the combined preflight first")
    payload = data(request)
    ids = payload.get("ids")
    if (
        set(payload) != {"ids", "revision"}
        or not isinstance(ids, list)
        or not 1 <= len(ids) <= exception_review.MAX_ITEMS
    ):
        raise ValueError("Select at least one saved recommendation")
    if any(type(i) is not int or i < 1 for i in ids) or len(set(ids)) != len(ids):
        raise ValueError("Select distinct valid review IDs")
    if payload["revision"] != revision:
        raise ValueError("The report changed. Reload it before applying decisions.")
    rows = {row["id"]: row for row in report["rows"]}
    if any(i not in rows or not rows[i]["eligible"] for i in ids):
        raise ValueError("Only eligible saved recommendations can be applied")
    applied, skipped = [], []
    for i in ids:
        try:
            apply_one(report["category"], rows[i], request.user.username)
        except (IntegrityError, sqlite3.IntegrityError):
            skipped.append(
                {"id": i, "reason": "The existing data conflicts with this decision"}
            )
        except (ValueError, LookupError, services.BadRequest) as exc:
            skipped.append({"id": i, "reason": str(exc)})
        else:
            applied.append(i)
    return respond({"applied": applied, "skipped": skipped})


@api_errors
@require_http_methods(["GET", "POST"])
def batch(request, step=None):
    denied = require(request, "edit")
    if denied is not None:
        return denied
    if request.method == "GET" and step is None:
        available = []
        root = settings.DATA_DIR / "processing-status" / "ai-reviews"
        for path in sorted(root.glob("*.json")):
            try:
                report = load_report(path.stem)
                if report["category"] in review_batch.CATEGORIES:
                    available.append(
                        dict(
                            name=path.stem,
                            category=report["category"],
                            model=report["model"],
                            count=len(report["rows"]),
                        )
                    )
            except (LookupError, ValueError, TypeError, AttributeError):
                continue
        return respond(available)
    if request.method != "POST" or step not in ("preview", "apply", "corrections", "correct"):
        return respond({"detail": "Unsupported request"}, 405)
    try:
        if step in ("corrections", "correct"):
            method = review_repairs.preview if step == "corrections" else review_repairs.apply
            return respond(method(data(request), request.user))
        operation = review_batch.preview if step == "preview" else review_batch.apply
        return respond(operation(data(request), request.user, load_report))
    except (sqlite3.OperationalError, OSError) as exc:
        raise ValueError(
            "Could not complete the database operation. Check disk space and active jobs."
        ) from exc
