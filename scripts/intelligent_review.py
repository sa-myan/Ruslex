"""Foreground-only launcher. Docker stays on the host and AI stays in the worker."""

import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
UID = re.compile(r"[0-9a-f]{24}")
READ_ONLY = {"status", "show", "list"}
DEFAULT_MODEL = "openai/gpt-6.3-astra"


def parse(argv):
    name, *args = argv
    book = name == "book-import"
    parser = argparse.ArgumentParser(prog="./process.sh " + name, allow_abbrev=False)

    def flags(p):
        p.add_argument(
            "--json", action="store_true", help="Print machine-readable results"
        )

    def workers(p):
        p.add_argument("--workers", type=int, choices=(1, 2, 3), default=2)

    def model(p):
        workers(p)
        p.add_argument(
            "--all-queues", action="store_true", help="Include all eight inbox queues"
        )
        p.add_argument(
            "--ask",
            metavar="PROVIDER/MODEL",
            help="Authorize paid model review of unresolved items",
        )

    def revision(p):
        p.add_argument(
            "--revision",
            required=True,
            help="First 12 or more characters of the reviewed revision",
        )

    if book:
        flags(parser)
        model(parser)
        parser.add_argument(
            "source", type=Path, help="Host OCR file (ZIP, Markdown or JSON)"
        )
        parser.add_argument("--title", required=True)
        parser.add_argument(
            "--model",
            dest="book_model",
            required=True,
            help="Authorize this paid book model",
        )
        parser.add_argument("--verify-model", default="")
        parser.add_argument("--edition", default="")
        for field in ("first", "last", "shift", "offset"):
            parser.add_argument("--" + field, type=int)
        parser.set_defaults(action=name)
    else:
        if not args or args[0].startswith("-") and args[0] not in ("--help", "-h"):
            args.insert(0, "run")
        commands = parser.add_subparsers(dest="action", required=True)

        def add(action, help, uid=True):
            p = commands.add_parser(action, help=help, allow_abbrev=False)
            if uid:
                p.add_argument("uid", metavar="RUN")
            flags(p)
            return p

        model(add("run", "Prepare an inbox review. Offline by default", False))
        p = add(
            "batch", "Prepare one batch and offer a single terminal confirmation", False
        )
        workers(p)
        p.add_argument(
            "--ask",
            metavar="PROVIDER/MODEL",
            help="Authorize paid review of unresolved items",
        )
        add("list", "List saved runs", False)
        add("status", "Show progress, counts, approval details and backups")
        p = add("show", "Inspect the reviewed plan, selections or book preview")
        p.add_argument(
            "--tier", choices=("ready", "human", "uncertain", "grouped", "selected")
        )
        p.add_argument("--queue")
        p.add_argument("--key", help="Show full details for a key such as families:42")
        p.add_argument("--search")
        p.add_argument("--limit", type=int)
        p = add("ask", "Start a separate paid opinion using the same queues")
        p.add_argument("--model", dest="ask", required=True)
        workers(p)
        revision(
            add(
                "duplicates",
                "Rehearse only existing family placements, keeping stored notes",
            )
        )
        p = add("select", "Rehearse a changed selection without writing live data")
        revision(p)
        p.add_argument(
            "--base", choices=("selected", "ready", "none"), default="selected"
        )
        for field in ("include", "exclude", "approve", "reject"):
            p.add_argument(
                "--" + field, metavar="QUEUE:ID", action="append", default=[]
            )
        p.add_argument(
            "--file",
            type=Path,
            help="JSON object of include, exclude, approve or reject arrays",
        )
        add("resume", "Continue interrupted work from checkpoints")
        add("rebuild", "Recheck evidence offline and reset the selection")
        for action, desc in (
            ("apply", "Save the rehearsed selection"),
            ("promote", "Promote the reviewed book and run aftercare"),
        ):
            p = add(action, desc)
            revision(p)
            p.add_argument("--confirm", required=True)
        add("corrections", "Review source corrections and page evidence", False)
        p = add("correct", "Apply one verified source correction", False)
        p.add_argument("key", help="Correction kind and ID")
        revision(p)
        p.add_argument("--page", type=int)
        p.add_argument("--confirm", required=True)
    options = vars(parser.parse_args(args))
    machine = options.pop("json")
    source = options.pop("source", None)
    if options.get("uid") and not UID.fullmatch(options["uid"]):
        parser.error("Use the exact saved run ID")
    if options.get("limit") is not None and options["limit"] < 1:
        parser.error("--limit must be positive")
    if source:
        source = source.expanduser().resolve(strict=True)
        if (
            not source.is_file()
            or ":" in str(source)
            or source.suffix.lower() not in (".zip", ".md", ".json")
        ):
            parser.error("Use a regular OCR ZIP, Markdown or JSON file")
    file = options.pop("file", None)
    if file:
        changes = json.loads(file.read_text())
        if not isinstance(changes, dict) or set(changes) - {
            "include",
            "exclude",
            "approve",
            "reject",
        }:
            parser.error("Unexpected selection file format")
        for key, items in changes.items():
            if not isinstance(items, list) or any(
                not isinstance(item, str) for item in items
            ):
                parser.error("Use arrays of queue keys")
            options[key].extend(items)
    if "ask" in options:
        ask = options.pop("ask")
        if ask is not None and not ask.strip():
            parser.error("Provide a model name")
        config = {
            k: options.pop(k) for k in list(options) if k not in ("action", "uid")
        }
        options["config"] = dict(
            **config, model=ask or DEFAULT_MODEL, escalate=bool(ask)
        )
    return options, source, machine


@contextmanager
def installation(write):
    values = dict(
        line.split("=", 1)
        for line in (ROOT / ".env").read_text().splitlines()
        if "=" in line and not line.startswith("#")
    )
    data = Path(values["DATA_ROOT"])
    if not data.is_absolute() or os.getuid() != int(values["PUID"]) or not os.getuid():
        raise ValueError("Run this as the non-root RusLex deployment account")
    jobs = data / "admin" / "intelligent"
    jobs.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not write:
        yield
        return
    with (jobs / "runner.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError(
                "Another review is running. Check status or stop the old service when idle."
            ) from exc
        yield


def run(*args, **kwargs):
    return subprocess.run(args, cwd=ROOT, check=True, **kwargs)


def command(options, source=None):
    cmd = [
        "docker",
        "compose",
        "-f",
        "docker-compose.processing.yml",
        "run",
        "--rm",
        "--no-deps",
        "-T",
    ]
    if source:
        suffix = source.suffix.lower()
        cmd.extend(["-v", f"{source}:/source{suffix}:ro"])
        options = dict(options, extension=suffix)
    service = "review-apply" if options["action"] in ("apply", "correct") else "review"
    result = run(
        *cmd,
        service,
        "python",
        "backend/review_cli.py",
        input=json.dumps(options),
        text=True,
        stdout=subprocess.PIPE,
    )
    return json.loads(result.stdout)


def external(uid, phase):
    if not UID.fullmatch(uid):
        raise ValueError("Invalid run ID")
    name = phase["phase"]
    if name == "publish":
        workers = phase["workers"]
        stamp = phase["revision"]
        if workers not in (1, 2, 3) or not re.fullmatch("[a-f0-9]{64}", stamp):
            raise ValueError("Invalid approval")
        run(
            "./process.sh",
            "book-finish",
            "import_" + uid,
            "--confirm",
            "--workers",
            str(workers),
            env={**os.environ, "RUSLEX_REVIEWED_BOOK": stamp},
            stdout=sys.stderr,
        )
    elif name in ("stage", "infer", "rehearse"):
        run("./process.sh", "intelligent-worker", uid, name, stdout=sys.stderr)
    else:
        raise ValueError("Unknown processing phase")


def advance(options, source=None):
    result = command(options, source)
    if options["action"] in ("run", "ask", "book-import"):
        uid = result["state"]["id"]
        print("Run", uid, file=sys.stderr, flush=True)
        result = command(dict(action="resume", uid=uid))
    while result.get("next"):
        uid = result["state"]["id"]
        try:
            external(uid, result["next"])
        except (
            ValueError,
            OSError,
            KeyError,
            subprocess.SubprocessError,
            KeyboardInterrupt,
        ):
            command(dict(action="failed", uid=uid))
            raise
        result = command(dict(action="done", uid=uid))
    return result


def display(result, opts, machine):
    state = result.get("state", {})
    report = result.get("report")
    if report:
        selected = set(report["selected"])
        tier = opts.get("tier")
        rows = [
            r
            for r in report["rows"]
            if (
                not tier
                or (r["key"] in selected if tier == "selected" else r["tier"] == tier)
            )
            and (not opts.get("queue") or r["category"] == opts["queue"])
            and (not opts.get("key") or r["key"] == opts["key"])
            and (
                not opts.get("search")
                or opts["search"].casefold() in r["label"].casefold()
            )
        ]
        report["matches"] = len(rows)
        report["rows"] = rows[: opts.get("limit")]
    if machine or not ("state" in result or "runs" in result):
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if "runs" in result:
        for item in result["runs"]:
            print(
                item["id"],
                item["status"],
                item["phase"],
                item["config"].get("title", "Inbox"),
            )
        return
    print("Run", state["id"], "·", state["status"], "·", state["phase"])
    if state.get("error"):
        print(state["error"])
    if state.get("progress"):
        print(state["progress"])
    if state.get("book"):
        print(json.dumps(state["book"], ensure_ascii=False, indent=2))
    if state.get("summary"):
        print(" · ".join(f"{k} {v}" for k, v in state["summary"].items()))
        print(
            state["count"],
            "decisions rehearsed ·",
            state["remaining"],
            "unanswered model tasks",
        )
    for field, label in (
        ("previous_blocks", "Previously blocked duplicates"),
        ("blocked", "Blocked in this selection"),
    ):
        for reason, count in state.get(field, {}).items():
            print(label, count, "·", reason)
    if report:
        print(report["matches"], "matching rows. * marks the rehearsed selection.")
        for row in report["rows"]:
            if opts.get("key"):
                print(json.dumps(row, ensure_ascii=False, indent=2))
            else:
                print(
                    "*" if row["key"] in selected else "-",
                    row["key"],
                    row["tier"],
                    row["operation"],
                    row["label"],
                    "·",
                    row.get("rehearsal_error")
                    or row.get("effect")
                    or row.get("issue")
                    or row.get("reason", ""),
                )
    if state.get("backup"):
        print(state["applied"], "decisions saved · backup", state["backup"])
    if state["status"] in ("review", "import_review", "import_paused"):
        print("Revision", state["revision"])
        if state["status"] != "review" or state["count"]:
            print(
                "Required confirmation",
                json.dumps(state["confirmation"], ensure_ascii=False),
            )


def batch_kind(row):
    """Offer only normal ready approvals and narrowly defined family actions."""
    if not row["selectable"] or row.get("combined") or row["action"] != "approve":
        return None
    advice = (row.get("advice") or {}).get("answer")
    operation = row["operation"]
    if advice and (advice["confidence"] != "high" or advice["action"] != operation):
        return None
    proposal = row.get("proposal") or {}
    if not proposal.get("verified") or not row["eligible"]:
        return None
    if operation == "approve" and not row["issue"] and row["tier"] == "ready":
        return (
            "family memberships"
            if proposal["kind"] == "family"
            else proposal["kind"] + " links"
        )
    if row["category"] != "families" or not row.get("previous"):
        return None
    if any(v["action"] != "approve" for v in row["previous"]):
        return None
    if operation == "preserve" and proposal.get("existing"):
        return "families · close duplicate, keep membership and note"
    if (
        operation == "approve"
        and advice
        and not row["issue"]
        and proposal.get("parent")
        and not proposal.get("existing")
    ):
        return "families · membership with direct parent"
    return None


def prepare_batch(config):
    # A fresh run leaves every earlier plan, including manual edits, untouched.
    uid = advance(dict(action="run", config=config))["state"]["id"]
    show = dict(action="show", uid=uid)
    result = command(show)
    report = result["report"]
    wanted = {r["key"] for r in report["rows"] if batch_kind(r)}
    if wanted and wanted != set(report["selected"]):
        command(
            dict(
                action="select",
                uid=uid,
                revision=result["state"]["revision"],
                base="none",
                include=sorted(wanted),
            )
        )
        result = command(show)
    selected = set(result["report"]["selected"])
    if not selected <= wanted:
        raise ValueError("Selection changed. Review the saved run.")
    return result


def batch_summary(result):
    state, report = result["state"], result["report"]
    selected = set(report["selected"])
    groups = defaultdict(list)
    for row in report["rows"]:
        if row["key"] in selected:
            kind = batch_kind(row)
            if not kind:
                raise ValueError("Unexpected decision in batch")
            groups[kind].append(row)
    count = state["count"]
    if (
        state["status"] != "review"
        or count != len(selected)
        or count != sum(map(len, groups.values()))
        or state["confirmation"] != f"APPLY {count}"
    ):
        raise ValueError("Batch no longer matches the rehearsal")
    return groups


def batch_label(row):
    p = row["proposal"]
    label = row["label"]
    if p.get("parent_label"):
        label = p["parent_label"] + " → " + label
    if p.get("family"):
        label += " (" + p["family"] + ")"
    return terminal_text(label)


def terminal_text(value):
    return "".join(c if c.isprintable() else " " for c in value)


def confirm_batch(result, groups):
    state = result["state"]
    count = state["count"]
    total = state["summary"]["total"]
    print(
        "Reused",
        state["summary"]["reused"],
        "prior decisions ·",
        state["remaining"],
        "unanswered model tasks",
    )
    print(f"Rehearsed {count} of {total} · leaving {total - count} pending")
    for name, rows in sorted(groups.items()):
        print(len(rows), name, "·", ", ".join(batch_label(r) for r in rows[:2]))
    failures = Counter(
        r["rehearsal_error"]
        for r in result["report"]["rows"]
        if r.get("rehearsal_error")
    )
    for issue, n in failures.items():
        print("Held", n, "·", terminal_text(issue))
    if not count or not (sys.stdin.isatty() and sys.stdout.isatty()):
        return False
    while True:
        try:
            reply = input(
                f"Type APPLY {count} to save, details to inspect, or Enter to stop > "
            )
        except (EOFError, KeyboardInterrupt):
            return False
        if reply != "details":
            return reply == state["confirmation"]
        for name, rows in sorted(groups.items()):
            print(name)
            for r in rows:
                print(
                    r["key"],
                    batch_label(r),
                    "·",
                    terminal_text(r.get("effect") or r["reason"]),
                )


def batch(config, machine):
    with installation(True):
        result = prepare_batch(config)
    state = result["state"]
    groups = batch_summary(result)
    if machine:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if not confirm_batch(result, groups):
        print("No changes saved. Review run", state["id"])
        return
    # Never hold the installation lock waiting for a person. The writer
    # checks the displayed revision and live evidence again under lock.
    with installation(True):
        saved = command(
            dict(
                action="apply",
                uid=state["id"],
                revision=state["revision"],
                confirm=state["confirmation"],
            )
        )["state"]
        print(saved["applied"], "saved · backup", saved["backup"], flush=True)
        fresh = advance(dict(action="run", config=dict(config, escalate=False)))
        print("Still pending", fresh["state"]["summary"]["total"], "· offline check")


def main(argv):
    options, source, machine = parse(argv)
    if options["action"] == "batch":
        return batch(options["config"], machine)
    with installation(options["action"] not in READ_ONLY):
        result = advance(options, source)
    display(result, options, machine)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except KeyboardInterrupt:
        sys.exit(130)
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
