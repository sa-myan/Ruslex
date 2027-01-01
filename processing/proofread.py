"""Reproducible visual proofreading plans and an offline reading-layer switch."""

import argparse
import hashlib
from collections import Counter
from contextlib import redirect_stdout
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import zipfile

from lexicon_core import proofreading, repair, book_refs
from . import ocr, visual_proof
from . import monitor
from .parallel import process_batches
from .quality import lock
from .review_models import model_id
from .storage import read_database, atomic_json

WORK = Path("/work/audits/proofread")
LIVE = Path("/live/lexicon.db")
DEFAULT = "openai/gpt-6.3-astra"


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def page(title, edition, number, physical, raw, pdf, sha):
    if physical <= 0 or number <= 0:
        raise ValueError("Invalid page number")
    return dict(
        key=proofreading.key(title, edition, number, raw),
        title=title,
        number=number,
        physical=physical,
        raw=raw,
        pdf=pdf,
        digest=sha,
    )


def corpus(live, bundle, tmp):
    jobs = []
    with read_database(live) as db, zipfile.ZipFile(bundle) as archive:
        db.execute("BEGIN")
        manifest = json.loads(archive.read("manifest.json"))
        if manifest["version"] != 1:
            raise ValueError("Unsupported source pack")
        for i, entry in enumerate(manifest["books"]):
            title = entry["title"]
            matches = db.execute(
                "SELECT id,edition FROM books WHERE title=?", (title,)
            ).fetchall()
            if len(matches) != 1:
                raise ValueError(f"Unexpected book or multiple editions: {title}")
            bid, edition = matches[0]
            info = archive.getinfo(entry["file"])
            if info.file_size > 500_000_000:
                raise ValueError("Oversized source")
            pdf = tmp / f"{i}.pdf"
            with archive.open(info) as src, pdf.open("wb") as out:
                shutil.copyfileobj(src, out)
            sha = digest(pdf)
            if sha != entry["sha256"]:
                raise ValueError("Original PDF checksum mismatch")
            rows = db.execute(
                "SELECT pdf_page,markdown FROM pages WHERE book_id=? ORDER BY pdf_page",
                (bid,),
            ).fetchall()
            if [r[0] for r in rows] != list(range(entry["first"], entry["last"] + 1)):
                raise ValueError(
                    f"Page range changed for {title}. Inspect the edition."
                )
            for number, raw in rows:
                physical = number + entry["shift"]
                if physical > entry["count"]:
                    raise ValueError("PDF page out of range")
                jobs.append(page(title, edition, number, physical, raw, pdf, sha))
    return jobs


def incoming(args):
    with read_database(LIVE) as db:
        if db.execute(
            "SELECT 1 FROM books WHERE title=? AND edition=?",
            (args.title, args.edition),
        ).fetchone():
            raise ValueError(
                "This edition already exists. Use a source pack for existing books."
            )
    sha = digest(args.pdf)
    return [
        page(
            args.title, args.edition, n + args.shift, n + args.shift, raw, args.pdf, sha
        )
        for n, raw in ocr.input_pages(args.source)
        if (args.first is None or n + args.shift >= args.first)
        and (args.last is None or n + args.shift <= args.last)
    ]


def preview(jobs, root, model, workers, offline=False):
    if not jobs or len({(j["title"], j["number"]) for j in jobs}) != len(jobs):
        raise ValueError("Empty or duplicate pages")
    result = {}
    monitor.stage("Verifying pages" if offline else "Proofreading pages", len(jobs))
    reused = failures = 0

    def produce(job):
        hits = 0

        def hit():
            nonlocal hits
            hits += 1

        row = visual_proof.inspect(job, root, model, offline=offline, on_reuse=hit)
        return row, hits

    def save(job, outcome):
        nonlocal reused, failures
        row, hits = outcome
        reused += hits
        result[job["key"]] = row
        monitor.publish(completed=len(result))
        # Avoid spending the rest of a book's quota on a systemic provider issue.
        failures = failures + 1 if row["status"] == "unverified" else 0
        if not offline and failures >= 3:
            raise RuntimeError(
                "Three consecutive pages failed validation. Paused to limit model calls. "
                "Valid passes are saved. Rerun proofreading to resume."
            )
        if not offline and (
            len(result) <= 3
            or len(result) % 10 == 0
            or len(result) == len(jobs)
            or failures
        ):
            print(
                f"{len(result)}/{len(jobs)} pages processed · {job['title']} {job['number']} · {row['status']} · {reused} passes reused",
                flush=True,
            )

    # Check one page before starting concurrent requests, including image support.
    save(jobs[0], produce(jobs[0]))
    process_batches(jobs[1:], workers=workers, produce=produce, save=save)
    counts = Counter()
    held = []
    for job in jobs:
        row = result[job["key"]]
        counts[row["status"]] += 1
        if (
            row["status"] not in ("match", "blank")
            or row["first"]["issues"]
            or row["second"]["issues"]
            or len(row["first"]["edits"]) != len(row["edits"])
        ):
            held.append([row["title"], row["number"]])
        proofreading.apply(job["raw"], row["edits"])
    return dict(
        pages=result,
        counts=dict(counts),
        held=held,
        changes=sum(len(r["edits"]) for r in result.values()),
        revision=repair.fingerprint(result),
    )


def impact(live, report):
    """Flag witnesses whose raw surface disappears. Do not migrate any decisions."""
    with read_database(live) as db:
        db.execute("BEGIN")
        pages = {}
        for pid, title, edition, num, raw in db.execute(
            "SELECT p.id,b.title,b.edition,p.pdf_page,p.markdown FROM pages p JOIN books b ON b.id=p.book_id"
        ):
            row = report["pages"].get(proofreading.key(title, edition, num, raw))
            if row and row["edits"]:
                pages[pid] = (
                    book_refs.surface_tokens(raw),
                    book_refs.surface_tokens(proofreading.apply(raw, row["edits"])),
                )
        result = []
        for wid, pid, surface in db.execute(
            f"SELECT DISTINCT lexeme_id,page_id,surface FROM {book_refs.occurrence_table(db)}"
        ):
            if pid not in pages:
                continue
            before, after = pages[pid]
            tokens = book_refs.surface_tokens(surface)
            if (
                tokens
                and book_refs.contains_surface(before, tokens)
                and not book_refs.contains_surface(after, tokens)
            ):
                result.append(dict(word=wid, page=pid, surface=surface))
        return result


def activate(report, status, expected, base):
    if (
        report["revision"] != expected
        or repair.fingerprint(report["pages"]) != expected
    ):
        raise ValueError("The proof or source changed. Repeat the preview.")
    prior = proofreading.Readings(status).index
    if repair.fingerprint(prior) != base:
        raise ValueError("Another reading was published. Preview again.")
    index = prior.copy()
    for key, row in report["pages"].items():
        if row["status"] != "match":
            continue
        if not row["edits"]:
            continue
        revision = repair.fingerprint(row)
        if key in prior and prior[key] != revision:
            # An existing reviewed reading must never silently lose a correction.
            previous = json.loads(
                (status / "pages" / (prior[key] + ".json")).read_text()
            )
            added = {(e["at"], e["before"], e["after"]) for e in row["edits"]}
            if any(
                (e["at"], e["before"], e["after"]) not in added
                for e in previous["edits"]
            ):
                raise ValueError(
                    "A previous correction would be lost. Keep the current reading."
                )
        atomic_json(status / "pages" / (revision + ".json"), row)
        index[key] = revision
    if prior != index:
        atomic_json(status / "history" / (base + ".json"), prior)
        atomic_json(status / "active.json", index)
    return sum(prior.get(k) != v for k, v in index.items())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("preview", "activate"))
    parser.add_argument("--model", type=model_id, default=DEFAULT)
    parser.add_argument("--workers", type=int, choices=(1, 2), default=1)
    parser.add_argument("--receipt")
    parser.add_argument("--sample", action="store_true")
    parser.add_argument("--details", action="store_true")
    parser.add_argument("--source", type=Path)
    parser.add_argument("--pdf", type=Path)
    parser.add_argument("--title")
    parser.add_argument("--edition", default="")
    parser.add_argument("--shift", type=int, default=0)
    parser.add_argument("--first", type=int)
    parser.add_argument("--last", type=int)
    args = parser.parse_args()
    offline = args.step == "activate"
    status = proofreading.status_dir()
    with lock(WORK), TemporaryDirectory(dir=WORK) as temp, redirect_stdout(sys.stderr):
        jobs = (
            incoming(args)
            if args.source
            else corpus(LIVE, Path("/originals.zip"), Path(temp))
        )
        if args.sample:
            if offline:
                raise ValueError("Samples cannot be published")
            picks = {}
            for j in jobs:
                picks.setdefault(j["title"], j)
            jobs = list(picks.values()) + [
                j
                for j in jobs
                if j["number"] in (60, 202, 210) and j not in picks.values()
            ]
        base = repair.fingerprint(proofreading.Readings(status).index)
        report = preview(jobs, WORK, args.model, args.workers, offline)
        rev = report["revision"]
        receipt = repair.fingerprint([rev, base])
        if offline:
            if receipt != args.receipt:
                raise ValueError("Evidence or readings changed. Rerun proofreading.")
            changed = activate(report, status, rev, base)
            print(
                f"{changed} corrected pages activated. Raw pages and dictionary unchanged."
            )
            return
        if not args.source:
            report["reference_checks"] = impact(LIVE, report)
            print(
                f"{len(report['reference_checks'])} surface references to check during rebuilding. No decisions changed."
            )
        atomic_json(WORK / "plans" / (rev + ".json"), report)
        print(
            f"{len(jobs)} pages · {report['counts']} · {report['changes']} verified edits"
        )
        print(
            f"{len(report['held'])} pages with other findings. Report {WORK}/plans/{rev}.json"
        )
        examples = [
            (r["title"], r["number"], e)
            for r in report["pages"].values()
            for e in r["edits"]
        ]
        for title, num, e in examples[: None if args.details else 12]:
            print(f"{title} {num} · {e['before']!r} → {e['after']!r}")
        if report["counts"].get("unverified"):
            print(
                "Unverified pages have no new edits. Rerun to retry incomplete passes."
            )
        for status_name in ("mismatch", "missing_text", "uncertain", "unverified"):
            flagged = [
                f"{r['title']} {r['number']}"
                for r in report["pages"].values()
                if r["status"] == status_name
            ]
            if flagged:
                print(f"Skipped ({status_name}): " + ", ".join(flagged[:15]))
        if args.details:
            for r in report["pages"].values():
                if [r["title"], r["number"]] in report["held"]:
                    print(
                        r["title"],
                        r["number"],
                        r["status"],
                        r["first"]["issues"],
                        r["second"]["issues"],
                    )
        if args.source and report["counts"].get("unverified"):
            raise ValueError(
                "Rerun this import to retry unverified pages before extraction."
            )
        if args.source and any(
            k in report["counts"] for k in ("mismatch", "missing_text", "uncertain")
        ):
            raise ValueError(
                "Check incoming PDF alignment or missing text before import."
            )
        current = proofreading.Readings(status).index
        changed = any(
            r["edits"] and current.get(k) != repair.fingerprint(r)
            for k, r in report["pages"].items()
        )
    print(receipt if changed and not args.sample else "-")


if __name__ == "__main__":
    main()
