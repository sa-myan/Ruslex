"""Persistent review state machine. Only the coordinator executes transitions."""

from collections import Counter
from contextlib import contextmanager
import fcntl
import secrets
import time
from django.conf import settings
from types import SimpleNamespace
import os
from django.core import signing
from django.db import transaction
from .query_helpers import LEXICON
from lexicon_core import repair
from lexicon_core.intelligent import read, save, RUN
from . import (
    intelligent_plan as plan,
    intelligent_actions as actions,
    review_snapshot,
    review_repairs,
)

SALT = "ruslex.automation.v1"


def root():
    return settings.DATA_DIR / "admin" / "intelligent"


def directory(uid):
    if not RUN.fullmatch(uid):
        raise ValueError("Invalid run")
    folder = root() / uid
    if folder.is_symlink() or not (folder / "state.json").is_file():
        raise LookupError("Unknown run")
    return folder


def output(folder):
    return settings.DATA_DIR / "processing-status" / "intelligent" / folder.name


def operator():
    # One private processing installation, authenticated by the deployment
    # account on the host. No website account or admin database is needed.
    name = f"cli:{os.getuid()}"
    return SimpleNamespace(pk=name, username=name)


@contextmanager
def guarded(folder):
    with (folder / "lock").open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("Another command is updating this review") from exc
        yield read(folder / "state.json")


def update(folder, state, **values):
    state.update(values, updated=time.time())
    save(folder / "state.json", state)


def create(user, config, upload=None):
    folder = root() / secrets.token_hex(12)
    folder.mkdir(parents=True, mode=0o700)
    incoming = folder / "input"
    incoming.mkdir(mode=0o700)
    if upload:
        import hashlib

        h = hashlib.sha256()
        with (incoming / ("source" + config["extension"])).open("xb") as f:
            for data in upload.chunks():
                h.update(data)
                f.write(data)
        config["sha"] = h.hexdigest()
        save(incoming / "book.json", config)
    state = dict(
        id=folder.name,
        owner=user.pk,
        config=config,
        created=time.time(),
        status="queued",
        phase="stage" if upload else "prepare",
        error="",
    )
    update(folder, state)
    return state


def owner(state, user):
    if state["owner"] != user.pk:
        raise LookupError("Unknown run")


def ready_key(row):
    return [row["key"]] + [p["key"] for p in row.get("combined", [])]


def preview(folder, state, user):
    cachepath = root() / "review-context.json"
    cache = read(cachepath, {})
    answers = read(output(folder) / "answers.json", {})
    with review_snapshot.rehearsal() as db:
        rows, requests = plan.build(
            db, state["config"], cache, answers, state.get("overrides")
        )
        save(cachepath, cache)
        # The CLI holds the installation writer lock. Legacy reports
        # stay read-only. Only the exact prior vote can acquire a peer proof.
        if state["phase"] == "prepare" and state["config"]["escalate"] and requests:
            config = state["config"]
            save(
                folder / "input" / "tasks.json",
                dict(tasks=requests, model=config["model"], workers=config["workers"]),
            )
            update(folder, state, phase="infer", status="running", tasks=len(requests))
            return
        digest = plan.signature(rows)
        selected = state.get("selection")
        if selected is not None and state["digest"] != digest:
            raise ValueError(
                "Evidence changed. Rebuild the review before selecting again."
            )
        edits = state.pop("edits", {})
        if edits:
            state.setdefault("overrides", {}).update(edits)
            rows, requests = plan.build(
                db, state["config"], cache, answers, state["overrides"]
            )
            digest = plan.signature(rows)
        ready = [r for r in rows if r["tier"] == "ready"]
        default = {r["key"] for r in ready}
        selected = set(selected) if selected is not None else default
        chosen = [r for r in rows if r["key"] in selected and r["selectable"]]
        if len(chosen) != len(selected):
            raise ValueError("A selected item is unavailable. Rebuild the review.")
        if selected != default and ready:
            # Classify the full default batch against the original copy. Do
            # not let its trial writes affect the requested selection.
            with transaction.atomic(using=LEXICON):
                actions.execute(db, ready, user, rehearsal=True)
                transaction.set_rollback(True, using=LEXICON)
        actions.execute(
            db, [r for r in chosen if r["selectable"]], user, rehearsal=True
        )
        failures = Counter(r["rehearsal_error"] for r in chosen if not r["selectable"])
        chosen = [r for r in chosen if r["selectable"]]
        selected = [r["key"] for r in chosen]
        count = sum(len(ready_key(r)) for r in chosen)
    # Corrections are a separate opt-in, always outside the bulk ticket.
    cases = review_repairs.preview({}, user)["items"]
    for case in cases:
        case.pop("ticket", None)
    report = dict(rows=rows, corrections=cases, selected=selected)
    if (folder / "report.json").exists():
        old = read(folder / "report.json")
        save(folder / "history" / (repair.fingerprint(old) + ".json"), old)
    save(folder / "report.json", report)
    update(
        folder,
        state,
        status="review",
        phase="plan",
        digest=digest,
        summary=plan.totals(rows),
        blocked=dict(failures),
        previous_blocks=state.pop("retry_reasons", {}),
        remaining=len(requests),
        selection=selected,
        count=count,
        revision=repair.fingerprint(report),
        confirmation=f"APPLY {count}",
        corrections=len(cases),
        error="",
    )


def check_approval(state, kind):
    try:
        token = signing.loads(state.get("approval", ""), salt=SALT, max_age=3600)
    except signing.BadSignature as exc:
        raise ValueError("Approval expired. Recheck this plan.") from exc
    if token != [
        state["id"],
        state["owner"],
        kind,
        state["revision"],
        state.get("digest"),
    ]:
        raise ValueError("Approval no longer matches the reviewed plan")


def commit(folder, state, user):
    check_approval(state, "commit")
    report = read(folder / "report.json")
    if state["revision"] != repair.fingerprint(report) or not report["selected"]:
        raise ValueError("Plan changed. Rehearse again.")
    with review_snapshot.locked_database() as db:
        rows, _ = plan.build(
            db,
            state["config"],
            read(root() / "review-context.json", {}),
            read(output(folder) / "answers.json", {}),
            state.get("overrides"),
        )
        if plan.signature(rows) != state["digest"]:
            raise ValueError("Evidence changed. Nothing applied. Rebuild the review.")
        selected = set(report["selected"])
        chosen = [r for r in rows if r["key"] in selected and r["selectable"]]
        ids = [key for r in chosen for key in ready_key(r)]
        if (
            len(chosen) != len(selected)
            or len(set(ids)) != state["count"]
            or len(ids) != len(set(ids))
        ):
            raise ValueError("Review group changed")
        backup = review_snapshot.backup()
        save(
            folder / "intent.json",
            dict(
                backup=backup, keys=ids, actor=user.username, revision=state["revision"]
            ),
        )
        actions.execute(db, chosen, user, rehearsal=False)
    update(
        folder,
        state,
        status="complete",
        phase="saved",
        backup=backup,
        applied=len(ids),
        error="",
    )


def request_action(folder, state, user, payload):
    owner(state, user)
    verb = payload.get("action")
    if (
        verb == "resume"
        and state["status"] == "failed"
        and state["phase"] not in ("commit", "publish", "plan")
    ):
        state.pop("selection", None)
        update(folder, state, status="queued", error="")
        return
    if (
        verb == "rebuild"
        and state["status"] in ("failed", "review")
        and state["phase"] in ("commit", "prepare", "plan", "infer")
    ):
        state.pop("selection", None)
        state.pop("overrides", None)
        state.pop("retry_reasons", None)
        state.pop("edits", None)
        state.pop("approval", None)
        update(folder, state, status="queued", phase="plan", error="")
        return
    if state["status"] not in (
        "review",
        "import_review",
        "import_paused",
    ) or payload.get("revision") != state.get("revision"):
        raise ValueError("Reload the current review")
    if verb == "duplicates" and state["status"] == "review":
        report = read(folder / "report.json")
        if not report or repair.fingerprint(report) != state["revision"]:
            raise ValueError("Plan changed. Rebuild the review.")
        # Earlier releases marked failed duplicates unselectable. Retry
        # only status-only proposals after revalidating the plan digest.
        matches = [
            r
            for r in report["rows"]
            if r["category"] == "families"
            and r["operation"] == "preserve"
            and r["action"] == "approve"
            and r["proposal"].get("existing")
            and not r.get("combined")
        ]
        if not matches:
            raise ValueError("No duplicate placements to rehearse")
        reasons = Counter(r["issue"] for r in matches if not r["selectable"])
        update(
            folder,
            state,
            status="queued",
            phase="plan",
            selection=[r["key"] for r in matches],
            retry_reasons=dict(reasons),
            edits={},
        )
        return
    if verb == "select" and state["status"] == "review":
        keys = payload.get("keys")
        rows = read(folder / "report.json")["rows"]
        manual = {r["key"]: r.get("manual", []) for r in rows}
        edits = payload.get("edits", {})
        if (
            not isinstance(edits, dict)
            or not isinstance(keys, list)
            or any(
                k not in keys or v not in manual.get(k, []) for k, v in edits.items()
            )
        ):
            raise ValueError("Choose only available editor actions")
        available = {r["key"] for r in rows if r["selectable"]} | set(edits)
        if (
            not isinstance(keys, list)
            or not keys
            or any(not isinstance(k, str) or k not in available for k in keys)
            or len(keys) != len(set(keys))
        ):
            raise ValueError("Choose distinct available items")
        update(
            folder, state, status="queued", phase="plan", selection=keys, edits=edits
        )
        return
    if verb != "approve" or payload.get("confirmation") != state["confirmation"]:
        raise ValueError("Confirm the exact reviewed count or title")
    kind = "commit" if state["status"] == "review" else "publish"
    if kind == "commit" and not state["count"]:
        raise ValueError("No reviewed actions")
    proof = signing.dumps(
        [state["id"], user.pk, kind, state["revision"], state.get("digest")], salt=SALT
    )
    update(folder, state, status="queued", phase=kind, approval=proof, error="")


def step(uid, event):
    folder = directory(uid)
    with guarded(folder) as state:
        phase = state["phase"]
        if event == "start" and state["status"] != "queued":
            return {}
        if event != "start" and state["status"] != "running":
            return {}
        user = operator()
        owner(state, user)
        if event == "failed":
            if phase == "commit" and (folder / "intent.json").exists():
                raise ValueError(
                    "Interrupted during application. Check the dictionary and backup before rebuilding."
                )
            raise ValueError(
                "Processing stopped. Check terminal output and resume from checkpoints."
            )
        if event == "done":
            if phase == "stage":
                phase = "rehearse"
            elif phase == "rehearse":
                result = read(output(folder) / "book.json")
                if (
                    not result
                    or not result["append_only"]
                    or not result["live_matches_baseline"]
                ):
                    raise ValueError("Missing import rehearsal")
                update(
                    folder,
                    state,
                    status="import_review",
                    book=result,
                    revision=repair.fingerprint(result),
                    confirmation="IMPORT " + state["config"]["title"],
                )
                return {}
            elif phase == "publish":
                state["promoted"] = True
                phase = "prepare"
            elif phase == "infer":
                phase = "plan"
            else:
                raise ValueError("Unexpected runner transition")
        update(folder, state, status="running", phase=phase)
        if phase == "publish":
            check_approval(state, "publish")
            if repair.fingerprint(state["book"]) != state["revision"]:
                raise ValueError("Book plan changed")
        if phase in ("prepare", "plan"):
            preview(folder, state, user)
            if state["status"] == "review":
                return {}
            phase = state["phase"]
        if phase == "commit":
            commit(folder, state, user)
            return {}
        if phase not in ("publish", "stage", "infer", "rehearse"):
            raise ValueError("Unknown processing phase")
        return dict(
            phase=phase,
            workers=state["config"]["workers"],
            revision=state.get("book", {}).get("revision"),
        )


def failure(uid, detail):
    folder = directory(uid)
    with guarded(folder) as state:
        if state["status"] in ("queued", "running"):
            if state["phase"] == "publish":
                update(folder, state, status="import_paused", error=detail)
            else:
                update(folder, state, status="failed", error=detail)
