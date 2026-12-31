"""Offline page diagnostics. Candidates are clues, never dictionary edits."""

from collections import Counter, defaultdict
import hashlib
import re
import sys

from lexicon_core import ocr_prose as prose, russian_text as ru
from .storage import atomic_json, read_database

# Russian text only. Technical codes, transliteration, bracketed phonetics,
# intentional gaps, URLs and Markdown media keys are not misspellings.
WORD = re.compile(r"(?<![\w‑-])[а-яёѣі́̀]+(?:[-‑][а-яёѣі́̀]+)*(?![\w‑-])", re.I)
GAP = re.compile(r"(?<![\ẃ̀])[\ẃ̀]{0,64}(?:\.{2,}|…|_{2,}|[ \t]*☐[ \t]*)[\ẃ̀]{0,64}")
BAD = re.compile(
    r"[\ufffd\x00-\x08\x0b\x0c\x0e-\x1f\u200b\ufeff]|[\ud800-\udfff]|\u00ad"
)
AGREEMENT = re.compile(r"(?<!\w)мой +(?:ста́?рые +)?друзья́?(?!\w)", re.I)


def page_checks(raw, *, contexts=False):
    changes = [
        dict(offset=m.start(), source=m[0], reading=value, kind=kind)
        for m, kind, value in prose.changes(raw)
    ]
    reading = ru.ocr_reading(ru.textbook_groups(raw))
    visible = GAP.sub(" ", prose.masked(reading))
    issues = []

    def flag(kind, token, match=None):
        issue = dict(kind=kind, token=token)
        if contexts and match is not None:
            issue["context"] = visible[max(0, match.start() - 90) : match.end() + 90]
        issues.append(issue)

    if not raw.strip():
        flag("empty_page", "")
    elif not ru.CYR.search(visible):
        flag("no_russian_prose", "")
    for m in BAD.finditer(reading):
        flag("encoding_or_invisible", f"U+{ord(m[0]):04X}")
    for m in prose.WRAP.finditer(visible):
        flag("uncertain_wrap", m[0], m)
    for m in AGREEMENT.finditer(visible):
        flag("possible_agreement", m[0], m)
    for m in ru.TOKEN.finditer(visible):
        if (
            ru.FOREIGN.search(m[0])
            and ru.CYR.search(m[0])
            and not ru.preserved_reason(m)
        ):
            flag("mixed_script", m[0], m)
    for m in WORD.finditer(visible):
        token = m[0]
        bare = prose.bare(token).replace("‑", "-")
        if re.search(r"[ѣі]|[а-яё]ъ$", bare):
            flag("older_orthography", token, m)
            continue
        if re.search(r"(?<![аеёиоуыэюя])[́̀]", token.lower()) or any(
            part.count("́") > 1 for part in token.split("-")
        ):
            flag("malformed_stress", token, m)
        if len(bare) < 4 or token.isupper() or not re.search("[аеёиоуыэюя]", bare):
            continue
        if prose.known(bare) is False:
            # Standard unmarked ё (e.g. ждет) and named entities are common.
            if "е" in bare and ru.analyzer().word_is_known(bare):
                continue
            if "-" in bare:
                flag("unrecognized_compound", token, m)
            elif token[0].isupper():
                flag("possible_name", token, m)
            elif "ё" in bare and prose.known(bare.replace("ё", "е")):
                flag("possible_false_yo", token, m)
            else:
                flag("unrecognized_form", token, m)
    return reading, changes, issues


def summarize(pages):
    changed = Counter()
    flagged = Counter()
    samples = defaultdict(Counter)
    for p in pages:
        changed.update(c["kind"] for c in p["changes"])
        for issue in p["issues"]:
            flagged[issue["kind"]] += 1
            if issue["token"]:
                samples[issue["kind"]][issue["token"]] += 1
    return dict(
        pages=len(pages),
        additional_readings=dict(changed),
        pages_with_flags=sum(bool(p["issues"]) for p in pages),
        flags=dict(flagged),
        frequent={k: dict(v.most_common(6)) for k, v in samples.items()},
    )


def import_summary(selected):
    pages = []
    for pdf, raw in selected:
        _, changes, issues = page_checks(raw)
        pages.append(dict(pdf=pdf, changes=changes, issues=issues))
    return summarize(pages)


def lexical_hits(db, pages):
    """Correlate suspicious tokens without inferring that OCR caused a match."""
    from .russian_cleanup import FIELDS

    suspects = defaultdict(set)
    for page in pages:
        for item in page["changes"]:
            if item["kind"] == "reviewed_spelling":
                key = prose.bare(ru.corrected(item["source"]))
                if key != prose.bare(item["reading"]):
                    suspects[key].add(page["id"])
        for item in page["issues"]:
            if item["kind"] in {
                "unrecognized_form",
                "older_orthography",
                "possible_false_yo",
                "malformed_stress",
            }:
                suspects[prose.bare(item["token"])].add(page["id"])
    if not suspects:
        return []
    hits = []
    for table, col in FIELDS.items():
        columns = {row[1] for row in db.execute(f'PRAGMA table_info("{table}")')}
        if col not in columns:
            continue
        key = (
            "id" if "id" in columns else ("form_id" if "form_id" in columns else "NULL")
        )
        for pk, value in db.execute(f'SELECT {key},"{col}" FROM "{table}"'):
            for token in set(WORD.findall(value or "")):
                matches = suspects.get(prose.bare(token))
                if matches:
                    hits.append(
                        dict(
                            field=table + "." + col,
                            id=pk,
                            token=token,
                            pages=sorted(matches),
                        )
                    )
    return hits


def run(live, root, media, *, text_only=False):
    from .pdf_check import compare, original

    pages = []
    books = {}
    seen = {}
    with read_database(live) as db:
        db.execute("BEGIN")
        for row in db.execute(
            "SELECT id,book_id,pdf_page,printed_page,markdown FROM pages ORDER BY book_id,pdf_page"
        ):
            pid, bid, pdf, printed, raw = row
            reading, changes, issues = page_checks(raw)
            if len(raw.strip()) >= 100:
                key = (bid, hashlib.sha256(raw.strip().encode()).digest())
                if key in seen:
                    issues.append(dict(kind="repeated_page", token=str(seen[key])))
                seen.setdefault(key, pid)
            pages.append(
                dict(
                    id=pid,
                    book=bid,
                    pdf=pdf,
                    printed=printed,
                    changes=changes,
                    issues=issues,
                )
            )
            books.setdefault(bid, []).append((pages[-1], reading))
        hits = lexical_hits(db, pages)
        files = (
            {bid: original(db, bid, media) for bid in books} if not text_only else {}
        )
    verification = {}
    conflicts = Counter()
    for bid, rows in books.items():
        file = files.get(bid)
        state = Counter()
        for i, (page, reading) in enumerate(rows, 1):
            if text_only:
                result = {"status": "text_only"}
            elif not file:
                result = {"status": "original_unavailable"}
            else:
                if i == 1 or i % 10 == 0:
                    print(
                        f"Checking book {bid}, page {i}/{len(rows)}",
                        file=sys.stderr,
                        flush=True,
                    )
                result = compare(file, page["pdf"], reading, root / "pdf-cache")
            for span in result.get("spans", []):
                if span["anchored"]:
                    conflicts[(span["reading"][0], span["second"][0])] += 1
            page["comparison"] = result
            state[result["status"]] += 1
        gaps = [
            (a[0]["pdf"] + 1, b[0]["pdf"] - 1)
            for a, b in zip(rows, rows[1:])
            if b[0]["pdf"] > a[0]["pdf"] + 1
        ]
        verification[bid] = dict(coverage=dict(state), numbering_gaps=gaps)
    summary = dict(
        **summarize(pages),
        books=verification,
        repeated_pdf_differences=[
            dict(reading=a, second=b, occurrences=n)
            for (a, b), n in conflicts.most_common(12)
            if n > 1
        ],
        lexical_matches=len(hits),
        lexical_sample=hits[:8],
        ai_calls=0,
        live_mutation="none",
    )
    path = root / ("latest-text.json" if text_only else "latest.json")
    atomic_json(path, dict(summary=summary, pages=pages, lexical_matches=hits))
    return dict(summary, report=str(path))
