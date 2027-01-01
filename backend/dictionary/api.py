"""HTTP endpoints for searching and editing Ruslex entries.

Views handle requests, authorization, and response codes only. Read-only
queries live in ``queries.py`` and transactional writes in ``services.py``.
The existing URL paths and JSON response shapes are deliberately unchanged.
"""

import json
import logging
import sqlite3
from functools import wraps

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connections
from django.http import HttpResponse, JsonResponse
from django.views.decorators.http import require_http_methods

from accounts.api import has_edit, has_review, has_query
from accounts.models import SiteOptions
from django.conf import settings

from . import (
    queries,
    services,
    pronunciation,
    pronunciation_review,
    constructions,
    sense_cleanup,
    relationship_review,
    review_hub,
    ocr_review,
    source_pages,
    paronym_review,
)
from .catalog import ANIMACIES, ASPECTS, PARTS_OF_SPEECH, RELATIONS
from . import query_console

logger = logging.getLogger(__name__)


def data(request) -> dict:
    """Parse a JSON object; never allow a top-level array or JSON scalar."""
    try:
        value = json.loads(request.body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise services.BadRequest("Invalid JSON") from exc

    if not isinstance(value, dict):
        raise services.BadRequest("Expected a JSON object")
    return value


def respond(value, status: int = 200) -> JsonResponse:
    response = JsonResponse(value, safe=not isinstance(value, list), status=status)
    response["Cache-Control"] = "no-store"
    return response


def api_errors(view):
    """Map expected client/database conflicts to stable HTTP error shapes.

    Unexpected exceptions are intentionally left to Django's normal 500
    handler and error logging, rather than being hidden as successful saves.
    """

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        try:
            return view(request, *args, **kwargs)
        except (services.BadRequest, ValueError, ValidationError) as exc:
            return respond({"detail": str(exc)}, 400)
        except LookupError as exc:
            return respond({"detail": str(exc)}, 404)
        except (IntegrityError, sqlite3.IntegrityError):
            # Do not log request bodies: entry notes and user data may be private.
            logger.warning("Dictionary constraint conflict at %s", request.path)
            return respond({"detail": "Database constraint conflict"}, 409)

    return wrapper


def require(request, permission: str) -> JsonResponse | None:
    allowed = (
        has_review(request.user) if permission == "review" else has_edit(request.user)
    )
    if not allowed:
        return respond({"detail": "Sign in with the appropriate permission"}, 403)
    return None


def paging(request, limit: int = 100) -> tuple[int, int]:
    try:
        page = int(request.GET.get("page", 1))
        size = int(request.GET.get("page_size", 40))
        if page < 1 or not 1 <= size <= limit:
            raise ValueError
    except (ValueError, TypeError) as exc:
        raise services.BadRequest("Invalid pagination") from exc
    return page, size


def _validate_collection_url(request, record_id: int | None, label: str) -> None:
    """Require POST on collections and PUT on specific existing records."""
    if (request.method == "POST") != (record_id is None):
        raise services.BadRequest(f"Incorrect {label} URL")


@require_http_methods(["GET", "HEAD"])
def health(request):
    """Check connectivity to both databases; schema checks run at startup."""
    for alias in ("default", "lexicon"):
        with connections[alias].cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    return HttpResponse("ok\n", content_type="text/plain")


@api_errors
@require_http_methods(["GET", "POST"])
def lexemes(request):
    if request.method == "GET":
        return respond(
            queries.search(request.GET, allow_review=has_review(request.user))
        )

    denied = require(request, "edit")
    if denied is not None:
        return denied
    return respond(services.create_word(data(request)), 201)


@api_errors
@require_http_methods(["GET", "PATCH", "DELETE"])
def lexeme(request, word_id: int):
    if request.method == "GET":
        result = queries.detail(
            word_id,
            private_notes=request.user.is_authenticated,
        )
        if result["human_status"] == "hidden" and not has_review(request.user):
            return respond({"detail": "Entry not available"}, 404)
        from lexicon_core import learner
        from .query_helpers import LEXICON

        groups = learner.current(
            settings.DATA_DIR / "processing-status" / "learner",
            connections[LEXICON].connection,
            result["id"],
        )
        if groups is not None:
            result["learner_groups"] = groups
        return respond(result)

    if request.method == "DELETE":
        denied = require(request, "review")
        if denied is not None:
            return denied
        from .repair_api import delete_entry

        return respond(delete_entry(word_id, request.user.username))

    changes = data(request)
    if changes == {"human_status": "hidden"}:
        denied = require(request, "review")
        if denied is not None:
            return denied
        from .repair_api import delete_entry

        return respond(delete_entry(word_id, request.user.username))
    permission = "review" if changes and set(changes) == {"human_status"} else "edit"
    denied = require(request, permission)
    if denied is not None:
        return denied
    return respond(services.update_word(word_id, changes))


@api_errors
@require_http_methods(["GET"])
def meta(request):
    return respond(
        {
            "parts_of_speech": [
                {"code": code, "label": label}
                for code, label in PARTS_OF_SPEECH
                if code not in {"INFN", "PRON", "PRTF", "PRTS", "GRND", "UNKN"}
            ],
            "tag_categories": ["grammatical", "semantic", "usage"],
            "entry_types": ["word", "expression", "abbreviation"],
            "aspects": sorted(ASPECTS),
            "animacies": sorted(ANIMACIES),
            "relation_types": sorted(RELATIONS),
        }
    )


@api_errors
@require_http_methods(["GET"])
def books(request):
    return respond(queries.books())


@api_errors
@require_http_methods(["GET"])
def tags(request):
    return respond(queries.tags())


@api_errors
@require_http_methods(["GET"])
def stats(request):
    return respond(queries.stats())


@api_errors
@require_http_methods(["GET", "POST"])
def database_query(request):
    if not has_query(request.user):
        return respond({"detail": "Query permission is required"}, 403)
    if request.method == "GET":
        return respond(query_console.schema(settings.LEXICON_DB))
    body = data(request)
    result = query_console.execute(
        settings.LEXICON_DB,
        body.get("sql"),
        body.get("limit", query_console.DEFAULT_ROWS),
    )
    response = JsonResponse(
        result, json_dumps_params={"ensure_ascii": False, "allow_nan": False}
    )
    response["Cache-Control"] = "no-store"
    return response


@api_errors
@require_http_methods(["GET"])
def next_review(request):
    denied = require(request, "review")
    if denied is not None:
        return denied

    try:
        after = int(request.GET.get("after", 0))
    except (ValueError, TypeError) as exc:
        raise services.BadRequest("Invalid after cursor") from exc
    if after < 0:
        raise services.BadRequest("Invalid after cursor")
    return respond(queries.next_review(request.GET.get("filter", "unreviewed"), after))


def _public_entry_allowed(request, word_id: int) -> bool:
    """A hidden entry must not leak through its reference endpoints."""
    if has_review(request.user):
        return True
    return queries.detail(word_id)["human_status"] != "hidden"


def require_reader(request):
    if not has_review(request.user) and not SiteOptions.current().public_books:
        return respond({"detail": "Book reading requires reviewer access"}, 403)
    return None


@api_errors
@require_http_methods(["GET"])
def book_pages(request, book_id: int):
    denied = require_reader(request)
    if denied is not None:
        return denied
    return respond(source_pages.book(book_id))


@api_errors
@require_http_methods(["GET"])
def textbook_page(request, page_id: int):
    denied = require_reader(request)
    if denied is not None:
        return denied
    reviewer = has_review(request.user)
    result = source_pages.get(page_id, reviewer=reviewer)
    result["highlight"] = source_pages.highlight(page_id, request.GET, reviewer=reviewer)
    return respond(result)


@api_errors
@require_http_methods(["GET"])
def refs(request, word_id: int):
    if not _public_entry_allowed(request, word_id):
        return respond({"detail": "Entry not available"}, 404)

    page, size = paging(request)
    try:
        book = int(request.GET["book_id"]) if request.GET.get("book_id") else None
        pdf = int(request.GET["pdf_page"]) if request.GET.get("pdf_page") else None
    except (ValueError, TypeError) as exc:
        raise services.BadRequest("Invalid reference filter") from exc
    return respond(queries.references(word_id, page, size, book, pdf))


@api_errors
@require_http_methods(["GET"])
def ref_pages(request, word_id: int):
    if not _public_entry_allowed(request, word_id):
        return respond({"detail": "Entry not available"}, 404)
    page, size = paging(request)
    return respond(queries.reference_pages(word_id, page, size))


@api_errors
@require_http_methods(["POST", "PUT", "DELETE"])
def pronunciation_records(request, word_id: int, record_id: int | None = None):
    denied = require(request, "edit")
    if denied is not None:
        return denied
    if request.method == "DELETE":
        if record_id is None:
            raise services.BadRequest("Pronunciation ID required")
        return respond(pronunciation.remove(word_id, record_id))
    _validate_collection_url(request, record_id, "pronunciation")
    return respond(
        pronunciation.save(word_id, data(request), record_id),
        201 if record_id is None else 200,
    )


def edit_allowed(request):
    return require(request, "edit")


@api_errors
@require_http_methods(["POST", "PUT", "DELETE"])
def relations(request, word_id: int, record_id: int | None = None):
    denied = edit_allowed(request)
    if denied is not None:
        return denied

    if request.method == "DELETE":
        if record_id is None:
            raise services.BadRequest("Relationship ID required")
        return respond(services.remove_relation(word_id, record_id))

    _validate_collection_url(request, record_id, "relationship")
    return respond(
        services.save_relation(word_id, data(request), record_id),
        201 if record_id is None else 200,
    )


@api_errors
@require_http_methods(["POST", "PUT", "DELETE"])
def components(request, word_id: int, record_id: int | None = None):
    denied = edit_allowed(request)
    if denied is not None:
        return denied

    if request.method == "DELETE":
        if record_id is None:
            raise services.BadRequest("Constituent ID required")
        return respond(services.remove_component(word_id, record_id))

    _validate_collection_url(request, record_id, "constituent")
    return respond(
        services.save_component(word_id, data(request), record_id),
        201 if record_id is None else 200,
    )


@api_errors
@require_http_methods(["POST", "PUT", "DELETE"])
def external_links(request, word_id: int, record_id: int | None = None):
    denied = edit_allowed(request)
    if denied is not None:
        return denied

    if request.method == "DELETE":
        if record_id is None:
            raise services.BadRequest("Link ID required")
        return respond(services.remove_external_link(word_id, record_id))

    _validate_collection_url(request, record_id, "link")
    return respond(
        services.save_external_link(word_id, data(request), record_id),
        201 if record_id is None else 200,
    )


@api_errors
@require_http_methods(["POST", "PUT"])
def records(
    request,
    word_id: int,
    table: str,
    sense_id: int | None = None,
    record_id: int | None = None,
):
    denied = edit_allowed(request)
    if denied is not None:
        return denied

    _validate_collection_url(request, record_id, "record")
    return respond(
        services.save_record(
            word_id,
            table,
            data(request),
            record_id=record_id,
            sense_id=sense_id,
            actor=request.user.username,
        ),
        201 if record_id is None else 200,
    )


@api_errors
@require_http_methods(["PATCH"])
def activation(request, word_id: int, table: str, record_id: int):
    denied = edit_allowed(request)
    if denied is not None:
        return denied

    payload = data(request)
    services.fields(payload, {"active"})
    return respond(
        services.set_active(
            word_id,
            table,
            record_id,
            payload.get("active"),
            actor=request.user.username,
        )
    )


@api_errors
@require_http_methods(["POST", "DELETE"])
def sense_tags(request, word_id: int, sense_id: int, tag_id: int | None = None):
    denied = edit_allowed(request)
    if denied is not None:
        return denied

    if request.method == "POST":
        if tag_id is not None:
            raise services.BadRequest("Unexpected tag ID")
        return respond(services.attach_tag(word_id, sense_id, data(request)), 201)

    if tag_id is None:
        raise services.BadRequest("Tag ID required")
    return respond(services.detach_tag(word_id, sense_id, tag_id))


@api_errors
@require_http_methods(["GET"])
def pronunciation_review_next(request):
    denied = require(request, "edit")
    if denied is not None:
        return denied
    try:
        after = int(request.GET.get("after", "0"))
    except (ValueError, TypeError) as exc:
        raise services.BadRequest("Invalid pronunciation review cursor") from exc
    return respond(
        pronunciation_review.next_entry(
            request.GET.get("queue", "pending"), after, request.GET.get("find")
        )
    )


@api_errors
@require_http_methods(["PUT"])
def pronunciation_review_defer(request, word_id: int):
    denied = require(request, "edit")
    if denied is not None:
        return denied
    payload = data(request)
    if set(payload) != {"deferred", "note"}:
        raise services.BadRequest("Expected deferred and note fields")
    return respond(
        pronunciation_review.defer(word_id, payload["note"], payload["deferred"])
    )


@api_errors
@require_http_methods(["GET"])
def construction_list(request):
    return respond(
        constructions.list_records(request.GET, can_review=has_review(request.user))
    )


@api_errors
@require_http_methods(["GET"])
def construction_review_next(request):
    denied = require(request, "review")
    if denied is not None:
        return denied
    try:
        after = int(request.GET.get("after", "0"))
    except (TypeError, ValueError) as exc:
        raise services.BadRequest("Invalid construction review cursor") from exc
    return respond(
        constructions.next_review(request.GET.get("queue", "pending"), after)
    )


@api_errors
@require_http_methods(["PATCH"])
def construction_status(request, construction_id: int):
    denied = require(request, "review")
    if denied is not None:
        return denied
    payload = data(request)
    if set(payload) not in ({"human_status"}, {"human_status", "notes"}):
        raise services.BadRequest("Expected human_status and optional notes only")
    return respond(
        constructions.update_status(
            construction_id,
            payload["human_status"],
            payload.get("notes"),
            actor=request.user.username,
        )
    )


@api_errors
@require_http_methods(["GET"])
def sense_cleanup_next(request):
    denied = require(request, "edit")
    if denied is not None:
        return denied
    try:
        after = int(request.GET.get("after", "0"))
    except (ValueError, TypeError) as exc:
        raise services.BadRequest("Invalid semantic review cursor") from exc
    return respond(
        sense_cleanup.next_review(
            request.GET.get("queue", "pending"), after, request.GET.get("find", "")
        )
    )


@api_errors
@require_http_methods(["PATCH"])
def sense_cleanup_decision(request, sense_id: int):
    denied = require(request, "edit")
    if denied is not None:
        return denied
    payload = data(request)
    services.fields(payload, {"action", "target_sense_id", "notes"})
    if "action" not in payload:
        raise services.BadRequest("Action required")
    return respond(
        sense_cleanup.decide(
            sense_id,
            payload["action"],
            payload.get("target_sense_id"),
            payload.get("notes", ""),
        )
    )


@api_errors
@require_http_methods(["GET"])
def review_inbox(request):
    from accounts.api import has_review, has_edit

    can_review, can_edit = has_review(request.user), has_edit(request.user)
    if not (can_review or can_edit):
        return require(request, "review")
    return respond(review_hub.summary(can_review=can_review, can_edit=can_edit))


@api_errors
@require_http_methods(["GET"])
def relationship_review_next(request, paronyms=False, review_id=None, unified=False):
    denied = require(request, "edit")
    if denied is not None:
        return denied
    try:
        after = int(request.GET.get("after", "0"))
    except (TypeError, ValueError) as exc:
        raise services.BadRequest("Invalid relationship review cursor") from exc
    if unified:
        from . import unified_review
        return respond(unified_review.next_review(
            request.GET.get("queue", "pending"), after, request.GET.get("kind"), review_id
        ))
    review = paronym_review if paronyms else relationship_review
    if review_id is not None:
        return respond(review.next_review("done", review_id=review_id))
    return respond(review.next_review(request.GET.get("queue", "pending"), after))


@api_errors
@require_http_methods(["PATCH"])
def relationship_review_decide(request, review_id: int, paronyms=False, unified=False):
    denied = require(request, "edit")
    if denied is not None:
        return denied
    payload = data(request)
    allowed = {"action", "notes", "expected_status"}
    if unified:
        allowed.update(("scope", "revision"))
    services.fields(payload, allowed)
    if "action" not in payload:
        raise services.BadRequest("Action required")
    review = paronym_review if paronyms else relationship_review
    if unified:
        from . import unified_review as review
    return respond(
        review.decide(
            review_id,
            payload["action"],
            payload.get("notes", ""),
            actor=request.user.username,
            expected_status=payload.get("expected_status"),
            **({k: payload.get(k) for k in ("scope","revision")} if unified else {}),
        )
    )


@api_errors
@require_http_methods(["GET"])
def ocr_review_next(request):
    denied = require(request, "review")
    if denied is not None:
        return denied
    try:
        after = int(request.GET.get("after", "0"))
    except (ValueError, TypeError) as exc:
        raise services.BadRequest("Invalid OCR review cursor") from exc
    return respond(ocr_review.next_review(request.GET.get("queue", "pending"), after))


@api_errors
@require_http_methods(["PATCH"])
def ocr_review_decide(request, review_id: int):
    denied = require(request, "edit")
    if denied is not None:
        return denied
    payload = data(request)
    services.fields(payload, {"action", "analysis_index", "note", "manual_identity"})
    if "action" not in payload:
        raise services.BadRequest("Review action required")
    return respond(
        ocr_review.decide(
            review_id,
            payload["action"],
            payload.get("analysis_index"),
            payload.get("note", ""),
            payload.get("manual_identity"),
        )
    )


@api_errors
@require_http_methods(["GET", "POST"])
def recovery(request):
    from . import repair_api

    if not (has_review(request.user) or has_edit(request.user)):
        return require(request, "review")
    if request.method == "GET":
        return respond(
            repair_api.history(
                request.user.username,
                has_edit(request.user),
                int(request.GET.get("before", "0")),
            )
        )
    payload = data(request)
    event = payload.get("id")
    if type(event) is not int or event < 1:
        raise services.BadRequest("Invalid Undo ID")
    return respond(
        repair_api.undo(event, request.user.username, has_edit(request.user))
    )


@api_errors
@require_http_methods(["GET", "PATCH"])
def content_review(request):
    from . import repair_api

    denied = require(request, "review")
    if denied is not None:
        return denied
    if request.method == "GET":
        after = int(request.GET.get("after", "0"))
        if not 0 <= after < 10_000_000:
            raise services.BadRequest("Invalid cursor")
        return respond(repair_api.leisurely(after))
    payload = data(request)
    rid = payload.get("id")
    if type(rid) is not int or rid < 1:
        raise services.BadRequest("Invalid record")
    return respond(
        repair_api.reviewed(
            payload.get("table"),
            rid,
            request.user.username,
            payload.get("fingerprint"),
            payload.get("action") == "undo",
        )
    )


@api_errors
@require_http_methods(["GET"])
def relation_catalogue(request):
    from .query_helpers import legacy_rows, paginate
    from .catalog import RELATIONS

    kind = request.GET.get("type", "paronym")
    if kind not in RELATIONS:
        raise services.BadRequest("Invalid relationship type")
    records = legacy_rows(
        """SELECT r.id,r.relation_type,r.explanation,r.ai_explanation,a.id source_id,a.lemma source_lemma,
        b.id target_id,b.lemma target_lemma,sa.meaning source_meaning,sb.meaning target_meaning
        FROM lexeme_relations r JOIN lexemes a ON a.id=r.source_lexeme_id
        JOIN lexemes b ON b.id=r.target_lexeme_id
        LEFT JOIN senses sa ON sa.id=r.source_sense_id LEFT JOIN senses sb ON sb.id=r.target_sense_id
        WHERE r.relation_type=%s AND a.human_status!='hidden' AND b.human_status!='hidden'
        AND (sa.id IS NULL OR sa.active=1) AND (sb.id IS NULL OR sb.active=1)
        ORDER BY a.lemma,b.lemma,r.id""",
        [kind],
    )
    page, size = paging(request)
    return respond(paginate(records, page, size))


@api_errors
@require_http_methods(["GET"])
def processing_status(request):
    if not request.user.is_authenticated or not request.user.has_perm(
        "accounts.view_processing"
    ):
        return respond({"detail": "Processing status permission required"}, 403)
    from .operations import report

    return respond(report())


@api_errors
@require_http_methods(["GET", "HEAD"])
def source_media(request, media_id):
    denied = require_reader(request)
    if denied is not None:
        return denied
    from . import media

    return media.get(media_id, reviewer=has_review(request.user))
