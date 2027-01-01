"""One explicit URL table. The SPA fallback never intercepts API or admin."""

from django.contrib import admin
from django.urls import path, re_path
from django.http import FileResponse, HttpResponse
from django.conf import settings
from accounts import api as accounts
from dictionary import api as dictionary
from dictionary import decision_history, learner_api
from dictionary import backlog_api, exception_review_api, family_api, reference_review_api


def spa(request):
    index = settings.BASE_DIR / "frontend_static" / "index.html"
    if not index.is_file():
        return HttpResponse("Frontend has not been built", status=503)
    return FileResponse(index.open("rb"), content_type="text/html")


urlpatterns = [
    path("api/families", family_api.catalogue),
    path("api/families/<int:family_id>", family_api.detail),
    path("api/families/<int:family_id>/members", family_api.member),
    path("api/families/<int:family_id>/members/<int:member_id>", family_api.member),
    path("api/reference-review/next", reference_review_api.next_item),
    path("api/reference-review/gaps", reference_review_api.gaps),
    path("api/reference-review/gaps/<int:word_id>", reference_review_api.gap),
    path("api/reference-review/<int:review_id>/decision", reference_review_api.decide),
    path("api/family-review/history", decision_history.index, {"category": "family"}),
    path("api/family-review/history/<int:review_id>", family_api.review_next),
    path("api/family-review/next", family_api.review_next),
    path("api/family-review/<int:review_id>/decision", family_api.review_decide),
    path("api/source-media/<int:media_id>", dictionary.source_media),
    path("admin/", admin.site.urls),
    path("healthz", dictionary.health),
    path("api/auth/me", accounts.me),
    path("api/auth/login", accounts.sign_in),
    path("api/auth/logout", accounts.sign_out),
    path("api/auth/signup", accounts.sign_up),
    path("api/lexemes", dictionary.lexemes),
    path("api/lexemes/<int:word_id>", dictionary.lexeme),
    path("api/lexemes/<int:word_id>/pronunciations", dictionary.pronunciation_records),
    path(
        "api/lexemes/<int:word_id>/pronunciations/<int:record_id>",
        dictionary.pronunciation_records,
    ),
    path("api/lexemes/<int:word_id>/relations", dictionary.relations),
    path("api/lexemes/<int:word_id>/relations/<int:record_id>", dictionary.relations),
    path("api/lexemes/<int:word_id>/external-links", dictionary.external_links),
    path(
        "api/lexemes/<int:word_id>/external-links/<int:record_id>",
        dictionary.external_links,
    ),
    path("api/lexemes/<int:word_id>/components", dictionary.components),
    path("api/lexemes/<int:word_id>/components/<int:record_id>", dictionary.components),
    path("api/lexemes/<int:word_id>/senses", dictionary.records, {"table": "senses"}),
    path(
        "api/lexemes/<int:word_id>/senses/<int:record_id>",
        dictionary.records,
        {"table": "senses"},
    ),
    path(
        "api/lexemes/<int:word_id>/senses/<int:sense_id>/examples",
        dictionary.records,
        {"table": "examples"},
    ),
    path(
        "api/lexemes/<int:word_id>/senses/<int:sense_id>/examples/<int:record_id>",
        dictionary.records,
        {"table": "examples"},
    ),
    path(
        "api/lexemes/<int:word_id>/senses/<int:sense_id>/patterns",
        dictionary.records,
        {"table": "patterns"},
    ),
    path(
        "api/lexemes/<int:word_id>/senses/<int:sense_id>/patterns/<int:record_id>",
        dictionary.records,
        {"table": "patterns"},
    ),
    path("api/lexemes/<int:word_id>/senses/<int:sense_id>/tags", dictionary.sense_tags),
    path(
        "api/lexemes/<int:word_id>/senses/<int:sense_id>/tags/<int:tag_id>",
        dictionary.sense_tags,
    ),
    path(
        "api/lexemes/<int:word_id>/records/<str:table>/<int:record_id>/active",
        dictionary.activation,
    ),
    path("api/lexemes/<int:word_id>/references", dictionary.refs),
    path("api/lexemes/<int:word_id>/reference-pages", dictionary.ref_pages),
    path("api/textbook-pages/<int:page_id>", dictionary.textbook_page),
    path("api/review/next", dictionary.next_review),
    path("api/review/senses", learner_api.preview),
    path("api/review/checks", decision_history.checks),
    path("api/review/inbox", dictionary.review_inbox),
    path("api/review/backlog", backlog_api.backlog),
    path("api/review/ai-batch", exception_review_api.batch),
    path("api/review/ai-batch/<slug:step>", exception_review_api.batch),
    path("api/review/ai/<slug:name>", exception_review_api.audit),
    path("api/ocr-review/next", dictionary.ocr_review_next),
    path("api/ocr-review/<int:review_id>/decision", dictionary.ocr_review_decide),
    path("api/link-review/history", decision_history.index, {"category": "unified"}),
    path("api/link-review/history/<int:review_id>", dictionary.relationship_review_next, {"unified": True}),
    path("api/link-review/next", dictionary.relationship_review_next, {"unified": True}),
    path("api/link-review/<int:review_id>/decision", dictionary.relationship_review_decide, {"unified": True}),
    path("api/relationship-review/history", decision_history.index, {"category": "relationship"}),
    path("api/relationship-review/history/<int:review_id>", dictionary.relationship_review_next),
    path("api/relationship-review/next", dictionary.relationship_review_next),
    path("api/paronym-review/history", decision_history.index, {"category": "paronym"}),
    path("api/paronym-review/history/<int:review_id>", dictionary.relationship_review_next, {"paronyms": True}),
    path(
        "api/paronym-review/next",
        dictionary.relationship_review_next,
        {"paronyms": True},
    ),
    path(
        "api/paronym-review/<int:review_id>/decision",
        dictionary.relationship_review_decide,
        {"paronyms": True},
    ),
    path(
        "api/relationship-review/<int:review_id>/decision",
        dictionary.relationship_review_decide,
    ),
    path("api/pronunciation-review/next", dictionary.pronunciation_review_next),
    path(
        "api/pronunciation-review/<int:word_id>/defer",
        dictionary.pronunciation_review_defer,
    ),
    path("api/stats", dictionary.stats),
    path("api/books", dictionary.books),
    path("api/books/<int:book_id>/pages", dictionary.book_pages),
    path("api/constructions", dictionary.construction_list),
    path("api/construction-review/next", dictionary.construction_review_next),
    path(
        "api/constructions/<int:construction_id>/status", dictionary.construction_status
    ),
    path("api/sense-cleanup/next", dictionary.sense_cleanup_next),
    path(
        "api/sense-cleanup/<int:sense_id>/decision", dictionary.sense_cleanup_decision
    ),
    path("api/tags", dictionary.tags),
    path("api/meta", dictionary.meta),
    path("api/recovery", dictionary.recovery),
    path("api/content-review", dictionary.content_review),
    path("api/relationships", dictionary.relation_catalogue),
    path("api/processing-status", dictionary.processing_status),
    path("api/query-console", dictionary.database_query),
    re_path(r"^(?!api(?:/|$)|admin(?:/|$)|static(?:/|$)).*$", spa),
]
