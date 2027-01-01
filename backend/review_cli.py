"""Single-shot controller in the offline processing image."""

import json
import os
from pathlib import Path
import secrets
import sys

import django
from django.core.files import File


def main():
    os.environ["DJANGO_SETTINGS_MODULE"] = "siteconf.settings"
    # Confirmation and validation take place within the same process. A
    # persisted interrupted approval cannot be replayed by another process.
    os.environ["DJANGO_SECRET_KEY"] = secrets.token_urlsafe(48)
    django.setup()
    from dictionary.intelligent_cli import execute

    request = json.load(sys.stdin)
    if request["action"] == "book-import":
        suffix = request.pop("extension")
        if suffix not in (".md", ".zip", ".json"):
            raise ValueError("Unsupported OCR input")
        with Path("/source" + suffix).open("rb") as stream:
            result = execute(request, File(stream))
    else:
        result = execute(request)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, LookupError, RuntimeError, OSError) as exc:
        sys.exit(str(exc))
