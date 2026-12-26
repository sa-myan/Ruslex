"""Editor access to rehearsed inbox batches. No worker or import commands."""

from contextlib import contextmanager
import fcntl

from django.core import signing
from django.views.decorators.http import require_http_methods

from lexicon_core.intelligent import RUN, read
from . import intelligent_jobs as jobs
from .api import api_errors, data, require, respond
from .intelligent_cli import configuration, report_for

SALT = "ruslex.backlog.editor.v1"
DEFAULT_MODEL = "openai/gpt-6.3-astra"


@contextmanager
def writer():
    """Use the same installation lock as process.sh, then the per-run lock."""
    root = jobs.root()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / "runner.lock").open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError(
                "A review is already running. Refresh when it finishes."
            ) from exc
        yield


def visible(state, uid, user):
    # Only backlog batches belong to this interface. Installation batches
    # are shared with editors. Browser previews belong to their creator.
    return (
        state.get("id") == uid
        and state.get("owner") in (jobs.operator().pk, user.pk)
        and state.get("config", {}).get("backlog") is True
        and not state["config"].get("title")
        and (state.get("status"), state.get("phase"))
        in (("review", "plan"), ("complete", "saved"))
    )


def latest(user):
    newest = None
    for path in jobs.root().glob("*/state.json"):
        uid = path.parent.name
        if not RUN.fullmatch(uid) or path.parent.is_symlink() or path.is_symlink():
            continue
        state = read(path, {})
        if visible(state, uid, user) and (
            newest is None or state["updated"] > newest["updated"]
        ):
            newest = state
    return newest


def selection(folder, state):
    report = report_for(folder, state)
    rows = {row["key"]: row for row in report["rows"]}
    covered = set()
    changes = []
    for key in report["selected"]:
        row = rows[key]
        if not row.get("batch_kind") or row["tier"] != "ready" or not row["selectable"]:
            raise ValueError("This selection needs a new preview.")
        keys = jobs.ready_key(row)
        for member in keys:
            if member not in rows or member in covered:
                raise ValueError("The group changed. Prepare a new preview.")
            covered.add(member)
        proposal = row["proposal"]
        changes.append(
            dict(
                key=key,
                category=row["category"],
                label=row["label"],
                kind=row["batch_kind"],
                count=len(keys),
                words=row["words"],
                family=proposal.get("family"),
                parent=proposal.get("parent_label"),
                prefix=proposal.get("prefix"),
                branch=proposal.get("branch"),
                meanings=proposal.get("meanings") or [],
                explanation=(
                    proposal.get("reason")
                    if row["category"] == "paronyms" and row["operation"] == "approve"
                    else None
                ),
                reason=row.get("advice", {}).get("answer", {}).get("reason")
                or row["reason"],
                effect=row.get("effect", ""),
            )
        )
    if (
        len(covered) != state["count"]
        or state["confirmation"] != f"APPLY {len(covered)}"
    ):
        raise ValueError("Batch count changed. Prepare a new preview.")
    return changes


def describe(state, user):
    result = dict(
        id=state["id"],
        model=state["config"]["model"],
        updated=state["updated"],
        total=state["summary"]["total"],
        count=state["count"],
        status=state["status"],
    )
    if state["status"] == "complete":
        return dict(result, backup=state["backup"], applied=state["applied"])
    changes = selection(jobs.directory(state["id"]), state)
    ticket = signing.dumps(
        [user.pk, state["id"], state["revision"], state["count"]], salt=SALT
    )
    return dict(result, ticket=ticket, changes=changes)


def prepare(user):
    config = configuration(dict(backlog=True, model=DEFAULT_MODEL), None)
    uid = jobs.create(user, config)["id"]
    folder = jobs.directory(uid)
    with jobs.guarded(folder) as state:
        try:
            jobs.preview(folder, state, user)
        except Exception:
            jobs.update(
                folder, state, status="failed", error="Could not prepare the batch."
            )
            raise
        return describe(state, user)


def apply_saved(user, payload):
    if set(payload) != {"ticket", "count"} or not isinstance(payload["ticket"], str):
        raise ValueError("Review the batch first.")
    try:
        actor, uid, revision, count = signing.loads(
            payload["ticket"], salt=SALT, max_age=3600
        )
    except signing.BadSignature as exc:
        raise ValueError("Review expired. Reload the batch.") from exc
    if (
        actor != user.pk
        or not count
        or type(payload["count"]) is not int
        or payload["count"] != count
    ):
        raise ValueError("Confirm the displayed batch.")
    folder = jobs.directory(uid)
    with jobs.guarded(folder) as state:
        if (
            not visible(state, uid, user)
            or state["status"] != "review"
            or state["revision"] != revision
            or state["count"] != count
        ):
            raise ValueError("Batch changed or already saved. Reload the batch.")
        selection(folder, state)
        owner = user if state["owner"] == user.pk else jobs.operator()
        jobs.request_action(
            folder,
            state,
            owner,
            dict(action="approve", revision=revision, confirmation=f"APPLY {count}"),
        )
        try:
            # Record the actual signed-in editor on each decision and receipt.
            jobs.commit(folder, state, user)
        except Exception:
            jobs.update(
                folder,
                state,
                status="failed",
                error="Save interrupted. Check the dictionary before retrying.",
            )
            raise
        return describe(state, user)


@api_errors
@require_http_methods(["GET", "POST"])
def backlog(request):
    denied = require(request, "edit")
    if denied:
        return denied
    user = request.user
    if request.method == "GET":
        state = latest(user)
        return respond(dict(batch=describe(state, user) if state else None))
    payload = data(request)
    with writer():
        if payload == {"action": "preview"}:
            return respond(dict(batch=prepare(user)))
        if payload.pop("action", None) == "apply":
            return respond(dict(batch=apply_saved(user, payload)))
    raise ValueError("Unknown review action.")
