"""Permission checked by the API before any filesystem access."""

import re
from django.conf import settings
from django.http import FileResponse
from .query_helpers import legacy_rows

PAGE_IMAGES = ("image/png", "image/jpeg", "image/webp")


def get(media_id, *, reviewer: bool):
    if not 0 < media_id < 2**63:
        raise LookupError("Source media not found")
    found = legacy_rows(
        """SELECT m.digest,m.mime,p.id AS page_id FROM source_media m
           LEFT JOIN pages p ON p.id=m.page_id AND p.book_id=m.book_id
           WHERE m.id=%s""",
        [media_id],
    )
    if not found:
        raise LookupError("Source media not found")
    item = found[0]
    if not reviewer and (item["page_id"] is None or item["mime"] not in PAGE_IMAGES):
        raise LookupError("Source media not found")
    if not re.fullmatch("[0-9a-f]{64}", item["digest"]):
        raise LookupError("Invalid media reference")
    path = settings.DATA_DIR / "source-media" / item["digest"]
    if path.is_symlink() or not path.is_file():
        raise LookupError("Source attachment is unavailable")
    result = FileResponse(path.open("rb"), content_type=item["mime"])
    result["Cache-Control"] = "private, no-store"
    result["X-Content-Type-Options"] = "nosniff"
    result["Content-Security-Policy"] = "sandbox; default-src 'none'"
    return result
