"""Permission checked by the API before any filesystem access."""

import re
from django.conf import settings
from django.http import FileResponse
from .query_helpers import legacy_rows


def get(media_id):
    if not 0 < media_id < 2**63:
        raise LookupError("Source media not found")
    found = legacy_rows("SELECT digest,mime FROM source_media WHERE id=%s", [media_id])
    if not found:
        raise LookupError("Source media not found")
    item = found[0]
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
