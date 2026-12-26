"""Offline command handlers. All model and promotion phases run separately."""

from pathlib import Path
import zipfile
from lexicon_core import exception_review, repair
from lexicon_core.intelligent import read, MODEL, RUN
from . import intelligent_jobs as jobs, intelligent_plan, review_repairs

LIMIT = 256 * 1024 * 1024


def configuration(values, upload):
    if set(values) - {
        "action",
        "model",
        "workers",
        "escalate",
        "backlog",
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
    if values.get("backlog"):
        if upload or values.get("all_queues") or values["backlog"] is not True:
            raise ValueError("Backlog review is for the three relationship queues")
        config["backlog"] = True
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


def state_for(uid):
    folder = jobs.directory(uid)
    state = read(folder / "state.json")
    jobs.owner(state, jobs.operator())
    return folder, state


def report_for(folder, state):
    report = read(folder / "report.json")
    if not report or state.get("revision") != repair.fingerprint(report):
        raise ValueError("Plan changed. Rebuild the review.")
    return report


def check_revision(expected, provided):
    if (
        not provided
        or len(provided) < 12
        or not expected
        or not expected.startswith(provided)
    ):
        raise ValueError("Use at least 12 characters of the reviewed revision")


def selection(report, options):
    rows = {r["key"]: r for r in report["rows"]}
    base = options["base"]
    chosen = (
        set(report["selected"])
        if base == "selected"
        else (
            {k for k, r in rows.items() if r["tier"] == "ready"}
            if base == "ready"
            else set()
        )
    )
    edits = {}
    seen = set()
    for group in ("include", "exclude", "approve", "reject"):
        for key in options.get(group, []):
            if key in seen or key not in rows:
                raise ValueError("Duplicate or unknown review key " + str(key))
            seen.add(key)
            if group == "exclude":
                if key not in chosen:
                    raise ValueError("Cannot exclude an unselected item")
                chosen.remove(key)
            else:
                chosen.add(key)
                if group != "include":
                    edits[key] = group
    return dict(keys=sorted(chosen), edits=edits)


def corrections(options, user):
    items = []
    for case in review_repairs.preview({}, user)["items"]:
        ticket = case.pop("ticket", None)
        case["revision"] = repair.fingerprint(case)
        if (
            options["action"] == "correct"
            and options["key"] == f"{case['kind']}:{case['id']}"
        ):
            check_revision(case["revision"], options["revision"])
            if not ticket:
                raise ValueError(case["issue"] or "Correction unavailable")
            return review_repairs.apply(
                dict(
                    ticket=ticket,
                    page=options.get("page"),
                    confirmation=options["confirm"],
                ),
                user,
            )
        items.append(case)
    if options["action"] == "correct":
        raise ValueError("Unknown correction. Recheck the source.")
    return dict(items=items)


def transition(uid, event):
    try:
        phase = jobs.step(uid, event)
    except Exception as exc:
        jobs.failure(uid, str(exc)[:300])
        raise
    return dict(state=public(state_for(uid)[1]), next=phase)


def execute(options, upload=None):
    """Run one command under the host lock. No queue or polling service."""
    action = options["action"]
    user = jobs.operator()
    if action == "list":
        records = []
        for path in jobs.root().glob("*/state.json"):
            if RUN.fullmatch(path.parent.name) and not path.parent.is_symlink():
                state = read(path)
                if state["owner"] == user.pk:
                    records.append(public(state))
        return dict(runs=sorted(records, key=lambda s: s["created"], reverse=True))
    if action in ("corrections", "correct"):
        return corrections(options, user)
    if action in ("run", "book-import", "ask"):
        values = options["config"].copy()
        if action == "ask":
            _, old = state_for(options["uid"])
            values["all_queues"] = len(old["config"]["categories"]) > len(
                intelligent_plan.CORE
            )
            if not values.get("escalate"):
                raise ValueError("Specify a model for a second opinion")
        if (action == "book-import") != (upload is not None):
            raise ValueError("Provide a source only for book-import")
        return dict(
            state=public(jobs.create(user, configuration(values, upload), upload))
        )
    uid = options["uid"]
    folder, state = state_for(uid)
    if action in ("status", "show"):
        result = dict(state=public(state))
        if state["phase"] == "infer":
            result["state"]["progress"] = read(jobs.output(folder) / "progress.json")
        if action == "show" and state["status"] in ("review", "complete"):
            result["report"] = report_for(folder, state)
        return result
    if action == "done":
        if state["status"] != "running" or state["phase"] not in (
            "publish",
            "rehearse",
            "infer",
            "stage",
        ):
            raise ValueError("No active external stage")
        return transition(uid, "done")
    if action == "failed":
        jobs.failure(
            uid, "Stage interrupted. Inspect the terminal output before resuming."
        )
        return dict(state=public(state_for(uid)[1]))
    if (
        action == "resume"
        and state["status"] == "queued"
        and state["phase"] in ("prepare", "stage")
    ):
        return transition(uid, "start")
    with jobs.guarded(folder) as state:
        jobs.owner(state, user)
        if action in ("resume", "rebuild") and state["status"] in ("running", "queued"):
            if state["phase"] == "publish":
                jobs.update(
                    folder,
                    state,
                    status="import_paused",
                    error="Interrupted import. Check the workspace before confirming again.",
                )
                raise ValueError(
                    "Inspect status and explicitly confirm the interrupted import again"
                )
            jobs.update(
                folder,
                state,
                status="failed",
                error="Interrupted. Check the saved state.",
            )
        if action in ("select", "apply", "promote"):
            check_revision(state.get("revision"), options["revision"])
            payload = dict(revision=state["revision"])
            if action == "select":
                payload.update(
                    action="select", **selection(report_for(folder, state), options)
                )
            else:
                allowed = (
                    ("review",)
                    if action == "apply"
                    else ("import_review", "import_paused")
                )
                if state["status"] not in allowed:
                    raise ValueError("This approval does not match the current phase")
                payload.update(action="approve", confirmation=options["confirm"])
        elif action in ("resume", "rebuild"):
            payload = dict(action=action)
        else:
            raise ValueError("Unknown review command")
        jobs.request_action(folder, state, user, payload)
    return transition(uid, "start")
