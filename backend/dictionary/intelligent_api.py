"""Editor + operations only. Requests queue work, never start executables."""

import time
import zipfile
from pathlib import Path

from django.views.decorators.http import require_http_methods
from lexicon_core import exception_review
from lexicon_core.intelligent import read, MODEL, RUN
from . import intelligent_jobs as jobs, intelligent_plan
from .api import api_errors, data, respond

LIMIT = 256 * 1024 * 1024


def configuration(values, upload):
    if set(values) - {
        "action",
        "model",
        "workers",
        "escalate",
        "all_queues",
        "title",
        "edition",
        "book_model",
        "verify_model",
        "first",
        "last",
        "offset",
        "shift",
    }:
        raise ValueError("Unexpected processing option")

    def model(key, required=True):
        name = values.get(key, "")
        if (
            not isinstance(name, str)
            or (required or name)
            and not MODEL.fullmatch(name)
        ):
            raise ValueError("Enter a provider/model identifier")
        return name

    def number(name, minimum, maximum, default):
        n = values.get(name)
        if n in (None, ""):
            return default
        if type(n) is not int and not isinstance(n, str):
            raise ValueError("Expected a number")
        n = int(n)
        if not minimum <= n <= maximum:
            raise ValueError(f"Invalid {name}")
        return n

    config = dict(
        workers=number("workers", 1, 3, 1),
        model=model("model"),
        escalate=values.get("escalate") in (True, "true"),
        categories=list(
            exception_review.QUEUES
            if values.get("all_queues") in (True, "true")
            else intelligent_plan.CORE
        ),
    )
    if upload is None:
        if "title" in values:
            raise ValueError("Choose an OCR file")
        return config
    title = values.get("title", "").strip()
    edition = values.get("edition", "").strip()
    ext = Path(upload.name).suffix.lower()
    if (
        not title
        or len(title) > 180
        or len(edition) > 120
        or ext not in (".zip", ".md", ".json")
        or not 0 < upload.size <= LIMIT
    ):
        raise ValueError(
            "Provide a title and a nonempty OCR ZIP, JSON or Markdown file up to 256 MiB"
        )
    if ext == ".zip":
        try:
            with zipfile.ZipFile(upload) as archive:
                entries = archive.infolist()
                if (
                    len(entries) > 12000
                    or sum(x.file_size for x in entries) > 1024**3
                    or any(
                        x.file_size > LIMIT
                        or x.flag_bits & 1
                        or Path(x.filename).is_absolute()
                        or ".." in Path(x.filename).parts
                        for x in entries
                    )
                ):
                    raise ValueError("Invalid or oversized OCR archive")
        except zipfile.BadZipFile as exc:
            raise ValueError("Invalid OCR archive") from exc
        upload.seek(0)
    config.update(
        title=title,
        edition=edition,
        book_model=model("book_model"),
        verify_model=model("verify_model", False),
        first=number("first", 1, 99999, None),
        last=number("last", 1, 99999, None),
        extension=ext,
        offset=number("offset", -99999, 99999, 0),
        shift=number("shift", -99999, 99999, 0),
    )
    if config["verify_model"] == config["book_model"]:
        raise ValueError("Choose a different verification model or leave it blank")
    if config["first"] and config["last"] and config["last"] < config["first"]:
        raise ValueError("Last page must follow first page")
    return config


def public(state):
    return {
        k: v
        for k, v in state.items()
        if k not in ("owner", "approval", "selection", "digest", "overrides", "edits")
    }


@api_errors
@require_http_methods(["GET", "POST"])
def dashboard(request, uid=None):
    if not jobs.authorized(request.user):
        return respond(dict(detail="Editor and processing access required"), 403)
    if uid is None:
        if request.method == "POST":
            values = (
                request.POST
                if request.content_type == "multipart/form-data"
                else data(request)
            )
            upload = request.FILES.get("file")
            if values.get("action") != "start":
                raise ValueError("Start a review or book import")
            return respond(
                public(
                    jobs.create(request.user, configuration(values, upload), upload)
                ),
                202,
            )
        root = jobs.root()
        states = [
            read(path / "state.json")
            for path in root.glob("*")
            if RUN.fullmatch(path.name) and not path.is_symlink()
        ]
        states = [public(s) for s in states if s and s["owner"] == request.user.pk]
        heartbeat = root / "heartbeat"
        return respond(
            dict(
                online=heartbeat.is_file()
                and time.time() - heartbeat.stat().st_mtime < 90,
                jobs=sorted(states, key=lambda s: s["created"], reverse=True),
            )
        )
    folder = jobs.directory(uid)
    if request.method == "POST":
        with jobs.guarded(folder) as state:
            jobs.request_action(folder, state, request.user, data(request))
        return respond(public(state), 202)
    state = read(folder / "state.json")
    jobs.owner(state, request.user)
    result = public(state)
    if state["status"] in ("review", "complete") and request.GET.get("report") == "1":
        result["report"] = read(folder / "report.json")
    if state["phase"] == "infer":
        result["progress"] = read(jobs.output(folder) / "progress.json")
    return respond(result)
