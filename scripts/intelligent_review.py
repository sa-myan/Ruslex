"""Foreground-only launcher. Docker stays on the host and AI stays in the worker."""

import argparse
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


def main(argv):
    options, source, machine = parse(argv)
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
