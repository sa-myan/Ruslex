"""Only editors may see unresolved passages and decide membership."""

from django.db import connections, transaction
from django.views.decorators.http import require_http_methods

from lexicon_core import reference_review as review
from lexicon_core.russian_text import ocr_spellings
from .api import api_errors, data, require, respond
from .query_helpers import LEXICON


def db():
    conn = connections[LEXICON]
    conn.ensure_connection()
    return conn.connection


@api_errors
@require_http_methods(["GET"])
def next_item(request):
    denied = require(request, "edit")
    if denied is not None:
        return denied
    queue = request.GET.get("queue", "pending")
    after = int(request.GET.get("after", "0"))
    offset = int(request.GET.get("offset", "0"))
    item = review.next_item(db(), queue, after, offset)
    if item:
        item["ocr_spellings"] = ocr_spellings("\n".join(item["passages"]))
    return respond(
        {
            "item": item,
            "counts": review.counts(db()),
        }
    )


@api_errors
@require_http_methods(["PATCH"])
def decide(request, review_id):
    denied = require(request, "edit")
    if denied is not None:
        return denied
    payload = data(request)
    if set(payload) - {"action", "snapshot", "status", "passage"}:
        raise ValueError("Unknown reference decision fields")
    with transaction.atomic(using=LEXICON):
        return respond(review.decide(db(), review_id, payload, request.user.username))
