"""Compact editor-only indexes. Fetch evidence only for the selected decision."""

import json

from django.conf import settings
from django.db import transaction
from lexicon_core import relationship_audit
from django.views.decorators.http import require_http_methods

from . import family_api, paronym_review, relationship_review
from .api import api_errors, require, respond
from .query_helpers import LEXICON, legacy_rows


@api_errors
@require_http_methods(["GET"])
@transaction.atomic(using=LEXICON)
def checks(request):
    denied = require(request, "edit")
    if denied is not None:
        return denied
    from . import unified_review
    report, _ = relationship_audit.audit(unified_review.database())
    path = settings.DATA_DIR / "processing-status" / "decision-checks.json"
    saved = {}
    if path.is_file() and not path.is_symlink():
        saved = json.loads(path.read_text())
    result = relationship_audit.summarize(report, saved.get("opinions", {}))
    return respond(dict(result, model=saved.get("model"), created=saved.get("created")))


@api_errors
@require_http_methods(["GET"])
def index(request, category):
    denied = require(request, "edit")
    if denied is not None:
        return denied
    if category == "unified":
        from . import unified_review
        return respond(unified_review.history(request.GET.get("kind")))
    if category == "family":
        family_api.db()  # Check the family schema before using it.
        sql = """SELECT r.id, l.lemma AS source, r.status,
                  coalesce(r.reviewed_at, r.created_at) AS decided_at
                 FROM family_review_items r JOIN lexemes l ON l.id=r.lexeme_id
                 WHERE l.human_status!='hidden'
                   AND r.status IN ('approved','rejected','auto_applied')"""
    elif category == "paronym":
        if not paronym_review.installed():
            return respond([])
        sql = """SELECT r.id, s.lemma AS source, t.lemma AS target,
                        r.review_status AS status, r.reviewed_at AS decided_at
                 FROM paronym_review_items r
                 JOIN lexemes s ON s.id=r.source_lexeme_id
                 JOIN lexemes t ON t.id=r.target_lexeme_id
                 WHERE s.human_status!='hidden' AND t.human_status!='hidden'
                   AND r.review_status IN ('approved','rejected')"""
    else:
        if not relationship_review.installed():
            return respond([])
        sql = (
            """SELECT r.id, s.lemma AS source, t.lemma AS target,
                      r.relation_type AS kind, r.review_status AS status,
                      r.reviewed_at AS decided_at """
            + relationship_review.REVIEWABLE
            + " AND r.review_status IN ('approved','rejected')"
        )
    # Automatic assignments and manual decisions use different ISO formats.
    return respond(legacy_rows(sql + " ORDER BY julianday(decided_at) DESC, r.id DESC"))
