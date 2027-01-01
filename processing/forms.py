"""AI review of OCR surface forms in an isolated candidate database.

Adapted from Ruslex v3 legacy_cli/core.py and legacy_cli/ai.py.
Every complete AI batch is validated before changing its review decisions.
"""

from __future__ import annotations
from lexicon_core import repair, lexical, word_usage

import json
import re
from collections import Counter
from pathlib import Path
from uuid import uuid4

from .ocr import normalize
from lexicon_core.russian_text import FOREIGN
from .lexical_pos import suspicious_identity, unverified_form_headword
from .provider import opencode, response_model, ModelResponseError, ContextLimit
from .parallel import process_batches, MAX_WORKERS
from .progress import AIProgress
from .storage import atomic_json

FORM_PROMPT = """You are a Russian lexicographer reviewing OCR of a textbook.
For each supplied surface form, choose a genuine Russian word interpretation
from the exact given morphological analyses, using the supplied contexts.
This textbook may contain rare nuclear-engineering, radiological-safety,
and other specialized Russian vocabulary. A rare or unfamiliar token is
NOT automatically an OCR error. Recognize real technical terminology in
context even if the supplied morphological analysis says known=false.
If a real term or abbreviation is present but its CORRECT lemma/POS/type
is absent from the supplied morphological analyses, choose review; never
invent an analysis, and never exclude it merely because it is unfamiliar.
Admit geographical names including cities, countries and rivers when context
establishes a place. Use usage="geography" and the canonical nominative lemma.
A facility may bear the name of a locality. A plant name alone does not
prove a town reference. Keep it for review if there is no independent use.
Exclude only purely personal names. For shop or organization labels like магазин
«Зенит» choose review with usage="organization" at the decision level.
For names of products, brands, publications and programs used only as labels,
choose review with usage="title". Do not discard an independent ordinary
reading on another page. Do not attach a title-only page to that reading. Never
label planets as geographical places. Compare ALL contexts. A city, personal name
and ordinary word may share the spelling. For mixed uses add mixed=true and admit
only independently supported identities. Distinguish predicate мне легко (PRED)
from adverb он легко читает (ADVB), interrogative что from conjunction что,
and standalone нет from existential нет. In this lexicon use ADVB for price
questions like «Сколько стоит эта книга?» and NUMR for counts like «Сколько
книг?». Keep both readings if independently attested. State the reason. Keep real
vocabulary, independent common uses and meaningful acronyms. If mixed, admit
only supported lexical readings. Morphological name_hints are not proof.
Modern money is деньги, never the historical coin деньга. Distinguish the
particle давай in a suggestion from imperative давать. Do not infer an
independent sense from a fixed expression or a derivational relationship.
Otherwise exclude only clear OCR garbage, broken fragments, or nonlexical
letter/phonetic demonstrations. If uncertain whether a token is genuine,
choose review rather than exclude.
The listed pos is the POS of the canonical DICTIONARY HEADWORD, not the
observed grammatical form. The optional form_pos indicates the grammatical
form in the source. A PRTF, PRTS, or GRND word form normalized to a verb
infinitive MUST be a VERB headword, not a participle or gerund headword.
Regular short adjectives (ADJS forms of full adjectives) belong to ADJF
headwords; genuinely short-only adjectives such as рад, должен, горазд
belong to ADJS headwords. Never turn participles into independent entries
unless they are separate lexicalized words. If the options fail to represent
the genuine lexical identity, use review rather than inventing a lemma.
Do NOT admit PRTF, PRTS, or GRND as independent dictionary headwords in
automatic OCR processing. They normally belong to the verb paradigm; even
lexicalized participles require a separately verified word/adjective identity.
A proposal still tagged PRTF/PRTS/GRND will be held for manual review.
Classify genuine lexical abbreviations as entry_type="abbreviation" rather
than ordinary words. They can be inflecting (вуз) or initialisms (МГУ);
part of speech remains independent. All-caps headings alone do NOT prove an
abbreviation. Do not mark an unfamiliar capitalized OCR fragment as one
without contextual support. When uncertain, choose review.
Do not invent lemmas or context.
Return only JSON: {"results":[{"id":1,"decision":"admit|exclude|review",
"confidence":"high|medium|low","mixed":false,"entries":[{"lemma":"...","pos":"...","entry_type":"word|abbreviation","usage":"ordinary|geography"}],
"reason":"brief"}]}. Return one result per input ID; no tools.
INPUT:
"""


def review_batch(
    db,
    book: str,
    limit: int = 24,
    retry: bool = False,
    excluded: bool = False,
    after: int = 0,
) -> list[dict]:
    if retry and excluded:
        raise ValueError("Choose only one of uncertain or excluded")
    editions = db.execute(
        "SELECT COUNT(*) FROM books WHERE title=?", (book,)
    ).fetchone()[0]
    if editions > 1:
        raise ValueError(
            f"Book title {book!r} matches multiple editions. "
            "Use a distinct title per imported edition until edition-scoped review is supported."
        )
    status = "excluded" if excluded else "needs_review" if retry else "pending"
    candidates = db.execute(
        """
        SELECT r.id,r.surface,r.analyses_json,r.book_id,r.reason,r.model
        FROM reviews r JOIN books b ON b.id=r.book_id
        WHERE b.title=? AND r.status=? AND r.id>? ORDER BY r.id LIMIT ?
    """,
        (book, status, after, limit),
    ).fetchall()
    results = []
    for row in candidates:
        pages = db.execute(
            """
            SELECT p.pdf_page,p.printed_page,sp.context
            FROM surface_pages sp JOIN pages p ON p.id=sp.page_id
            WHERE p.book_id=? AND sp.surface=? ORDER BY p.pdf_page
        """,
            (row["book_id"], row["surface"]),
        ).fetchall()
        indices = {0, len(pages) // 2, len(pages) - 1}
        if len(pages) > 3:
            # Include contrasting capitalization and quoted labels within the same call.
            pattern = re.compile(r'(?<!\w)([«"]?)(' + re.escape(row["surface"]) + r')(?!\w)', re.I)
            variants = {}
            for i, page in enumerate(pages):
                for m in pattern.finditer(page["context"][:190].replace("\u0301", "")):
                    variants.setdefault((bool(m[1]), m[2][0].isupper()), i)
            indices.update(variants.values())
        item = {
            "id": row["id"],
            "surface": row["surface"],
            "analyses": json.loads(row["analyses_json"]),
            "examples": [
                {
                    "pdf_page": pages[i]["pdf_page"],
                    "printed_page": pages[i]["printed_page"],
                    "context": pages[i]["context"][:190],
                }
                for i in sorted(indices)
                if pages
            ],
        }
        if excluded:
            item["exclusion_reason"] = row["reason"]
            item["previous_model"] = row["model"]
        results.append(item)
    return results


def reopen_excluded(db, book: str, *, confirmed: bool) -> dict:
    """Restore excluded forms to pending in the disposable candidate only.

    Retains the former reason/model until a successful new decision replaces
    them, and never rewrites admitted forms or the live lexicon.
    """
    if not confirmed:
        raise ValueError("Explicit --confirm required")
    editions = db.execute(
        "SELECT COUNT(*) FROM books WHERE title=?", (book,)
    ).fetchone()[0]
    if editions != 1:
        raise ValueError("Expected exactly one edition for this book")
    with db:
        cur = db.execute(
            """
            UPDATE reviews SET status='pending', updated_at=CURRENT_TIMESTAMP
            WHERE book_id=(SELECT id FROM books WHERE title=?)
              AND status='excluded'
        """,
            (book,),
        )
    return {
        "reopened": cur.rowcount,
        "book": book,
        "new_status": "pending",
        "live_mutation": "none",
    }


def validate_decisions(batch: list[dict], response: dict) -> list:
    """Pure validation; safe to run in a worker with no database connection."""
    proposals = response.get("results") if isinstance(response, dict) else None
    if not isinstance(proposals, list) or len(proposals) != len(batch):
        raise ValueError("AI must return one decision for every input form")
    requested = {item["id"]: item for item in batch}
    seen = set()
    decisions = []
    for item in proposals:
        if not isinstance(item, dict) or type(item.get("id")) is not int:
            raise ValueError("Invalid AI form-review item")
        key = item["id"]
        if key not in requested or key in seen:
            raise ValueError("Unexpected or repeated review ID")
        seen.add(key)
        action = item.get("decision")
        if action not in {"admit", "exclude", "review"}:
            raise ValueError("Invalid review decision")
        if item.get("usage") in ("organization","title"):
            action = "review"
        confidence = item.get("confidence", "low")
        entries = []
        if action == "admit":
            allowed = {
                (part["lemma"], part["pos"], part.get("entry_type", "word"))
                for part in requested[key]["analyses"]
            }
            values = item.get("entries")
            if not isinstance(values, list) or not 1 <= len(values) <= 4:
                action = "review"
            else:
                for value in values:
                    if not isinstance(value, dict):
                        action = "review"
                        break
                    lemma = normalize(str(value.get("lemma", "")))
                    pos = str(value.get("pos", "")).upper()
                    entry_type = value.get("entry_type", "word")
                    pair = (lemma, pos, entry_type)
                    if (
                        value.get("usage", "ordinary") not in ("ordinary", "geography")
                        or (value.get("usage") == "geography" and (
                            confidence != "high" or pos != "NOUN" or entry_type != "word"
                            or not any(
                                part["lemma"] == lemma and "Geox" in part.get("name_hints", [])
                                for part in requested[key]["analyses"]
                            )
                        ))
                        or (value.get("usage") == "geography" and lemma in lexical.PLANETS)
                        or (lemma == "деньга" and requested[key].get("surface") in lexical.MONEY)
                        or (entry_type == "word" and (lemma in lexical.REVIEW_SPELLINGS or lemma in lexical.HISTORICAL
                            or (pos == "OTHER" and lemma in lexical.OPTIONS)))
                        or (entry_type == "word" and not word_usage.compatible(
                            lemma, pos, requested[key].get("surface", lemma)))
                        or FOREIGN.search(lemma)
                        or pair not in allowed
                        or pair in entries
                        or suspicious_identity(lemma, pos)
                        or unverified_form_headword(pos)
                    ):
                        action = "review"
                        break
                    entries.append(pair)
            if confidence == "low":
                action = "review"
        decisions.append(
            (
                key,
                action,
                str(item.get("reason", ""))[:1200],
                entries if action == "admit" else [],
            )
        )
    return decisions


def apply_decisions(db, batch: list[dict], response: dict, model: str) -> dict:
    """Revalidate the complete response before writing SQLite on the coordinator."""
    decisions = validate_decisions(batch, response)
    places = {
        (row["id"], normalize(str(e.get("lemma", ""))), str(e.get("pos", "")).upper())
        for row in response["results"] if isinstance(row.get("entries"), list)
        for e in row["entries"] if isinstance(e, dict) and e.get("usage") == "geography"
    }
    counts = Counter()
    with db:
        for review_id, action, reason, entries in decisions:
            original = db.execute(
                "SELECT book_id,surface,status FROM reviews WHERE id=?", (review_id,)
            ).fetchone()
            if not original or original["status"] not in {"pending", "needs_review"}:
                raise RuntimeError("Review changed during AI request; batch cancelled")
            status = {
                "admit": "admitted",
                "exclude": "excluded",
                "review": "needs_review",
            }[action]
            if status == "admitted" and any(repair.suppressed(db,lemma,pos) for lemma,pos,_ in entries):
                # Retain the exclusion and show the conflicting new passage to the editor.
                status="needs_review"
                reason="Previously removed identity. "+reason
                entries=[]
            db.execute(
                """UPDATE reviews SET status=?,entries_json=?,reason=?,model=?,
                updated_at=CURRENT_TIMESTAMP WHERE id=?""",
                (
                    status,
                    json.dumps(entries, ensure_ascii=False),
                    reason,
                    model,
                    review_id,
                ),
            )
            if status == "admitted":
                for lemma, pos, entry_type in entries:
                    if repair.suppressed(db, lemma, pos):
                        continue
                    # Existing lexemes, human decisions, senses and notes are preserved.
                    inserted = db.execute(
                        """INSERT OR IGNORE INTO lexemes(lemma,pos,entry_type)
                                  VALUES (?,?,?)""",
                        (lemma, pos, entry_type),
                    )
                    lexeme_id = db.execute(
                        "SELECT id FROM lexemes WHERE lemma=? AND pos=?", (lemma, pos)
                    ).fetchone()[0]
                    if (inserted.rowcount and (review_id, lemma, pos) in places
                        and lemma not in lexical.MIXED and len(entries) == 1
                        and not any(d.get("mixed") for d in response["results"] if d["id"] == review_id)):
                        from lexicon_core import book_refs
                        if book_refs.has_table(db, "lexeme_names"):
                            db.execute("INSERT INTO lexeme_names VALUES(?,?,?,?,?,?,?)",
                                       (lexeme_id, lemma, pos, entry_type, "geography", model, f"ocr:{review_id}"))
                    occurrences = db.execute(
                        """
                        SELECT p.id,sp.count,sp.context FROM surface_pages sp
                        JOIN pages p ON p.id=sp.page_id
                        WHERE p.book_id=? AND sp.surface=?
                    """,
                        (original["book_id"], original["surface"]),
                    ).fetchall()
                    for page in occurrences:
                        table = (
                            "_rx_evidence_candidates"
                            if repair.installed(db)
                            else "lexeme_pages"
                        )
                        db.execute(
                            f"""INSERT OR IGNORE INTO {table}
                            (lexeme_id,page_id,surface,context,count) VALUES (?,?,?,?,?)""",
                            (
                                lexeme_id,
                                page["id"],
                                original["surface"],
                                page["context"],
                                page["count"],
                            ),
                        )
            counts[status] += 1
    return dict(counts)


def resolve(
    db,
    *,
    workspace: Path,
    book: str,
    model: str,
    executable: str = "opencode",
    batch_size: int = 24,
    max_batches: int | None = None,
    timeout: int = 240,
    retry: bool = False,
    dry_run: bool = False,
    workers: int = 1,
) -> dict:
    if not 1 <= batch_size <= 100:
        raise ValueError("batch-size must be between 1 and 100")
    if type(workers) is not int or not 1 <= workers <= MAX_WORKERS:
        raise ValueError(f"workers must be between 1 and {MAX_WORKERS}")
    if max_batches is not None and max_batches < 1:
        raise ValueError("max-batches must be positive")
    if not db.execute("SELECT 1 FROM books WHERE title=?", (book,)).fetchone():
        raise ValueError("Book does not exist in candidate database")
    totals = Counter()
    completed = 0
    status = "needs_review" if retry else "pending"
    remaining_initial = db.execute(
        """SELECT COUNT(*) FROM reviews r JOIN books b ON b.id=r.book_id
           WHERE b.title=? AND r.status=?""",
        (book, status),
    ).fetchone()[0]
    # A resumed book run should show overall completion, rather than
    # resetting the progress bar to zero for each new CLI invocation.
    all_forms = db.execute(
        """SELECT COUNT(*) FROM reviews r JOIN books b ON b.id=r.book_id
           WHERE b.title=?""",
        (book,),
    ).fetchone()[0]
    total_for_pass = remaining_initial if retry else all_forms
    completed_before = 0 if retry else all_forms - remaining_initial
    progress = AIProgress(
        "forms" + ("/retry" if retry else ""),
        total=total_for_pass,
        completed=completed_before,
        batch_size=batch_size,
        max_batches=max_batches,
    )
    if not dry_run:
        progress.begin()
    # Collect immutable OCR evidence before any worker starts. Workers never
    # receive the SQLite connection or change the candidate database.
    queued = []
    cursor = 0
    while max_batches is None or len(queued) < max_batches:
        batch = review_batch(db, book, batch_size, retry=retry, after=cursor)
        if not batch:
            break
        while len(batch) > 1 and len(json.dumps(batch, ensure_ascii=False)) > 18000:
            batch = batch[: max(1, len(batch) // 2)]
        if dry_run:
            return {
                "dry_run": True,
                "next_batch": batch[:2],
                "total_pending": db.execute(
                    "SELECT COUNT(*) FROM reviews WHERE status='pending' AND book_id "
                    "IN (SELECT id FROM books WHERE title=?)",
                    (book,),
                ).fetchone()[0],
            }
        queued.append(batch)
        cursor = batch[-1]["id"]
        if retry:
            break  # Do not repeatedly classify the same unresolved form.

    def produce(task):
        batch_number, original = task
        parts = []

        def analyze(batch):
            first, last = batch[0]["id"], batch[-1]["id"]
            progress.batch_start(number=min(progress.total_batches, batch_number),
                                 first_id=first, last_id=last, count=len(batch))
            base = FORM_PROMPT + json.dumps(batch, ensure_ascii=False)
            prompt = base
            last_error = None
            for attempt in range(3):
                response = None
                actual = model
                try:
                    response = opencode(prompt, model, executable, timeout)
                except (ModelResponseError, ContextLimit) as exc:
                    last_error = exc
                else:
                    actual = response_model(model, opencode)
                    try:
                        validate_decisions(batch, response)
                    except (ValueError, TypeError, KeyError) as exc:
                        last_error = exc
                    else:
                        parts.append((batch, response, actual))
                        return
                atomic_json(
                    workspace / "form_reviews" / "rejected" /
                    f"{first:06d}-{last:06d}-{uuid4().hex}.json",
                    {"model": model, "actual_model": actual,
                     "input_ids": [b["id"] for b in batch],
                     "response": response, "error": str(last_error)},
                )
                # The shared provider already retries malformed JSON; context
                # errors cannot be repaired by repeating a larger prompt.
                if isinstance(last_error, (ModelResponseError, ContextLimit)) or attempt == 2:
                    break
                progress.retry(first_id=first, last_id=last, attempt=attempt+1,
                               error=str(last_error), phase="response")
                prompt = base + "\nCorrect the rejected response: " + str(last_error)[:200] + (
                    ". Return every supplied ID exactly once, with no extra IDs.")
            if len(batch) == 1:
                raise RuntimeError(
                    f"Unable to validate OCR review ID {first} after bounded retries: {last_error}. "
                    "No decision was invented; saved batches remain resumable."
                ) from last_error
            middle = len(batch) // 2
            progress.line(f"IDs {first}-{last}: splitting invalid response into "
                          f"{middle} + {len(batch)-middle} forms")
            analyze(batch[:middle])
            analyze(batch[middle:])

        try:
            analyze(original)
        except Exception as error:
            if not parts:
                raise
            # Commit only the validated prefix in the normal ordered writer.
            return parts, error
        return parts, None

    def save(task, result):
        nonlocal completed
        parts, error = result
        for batch, response, actual_model in parts:
            start, end = batch[0]["id"], batch[-1]["id"]
            path = workspace / "form_reviews" / f"{start:06d}-{end:06d}.json"
            revision = 2
            while path.exists():
                path = workspace / "form_reviews" / (
                    f"{start:06d}-{end:06d}-retry-{revision}.json")
                revision += 1
            atomic_json(path, {
                "model": model, "actual_model": actual_model,
                "input_ids": [b["id"] for b in batch], "response": response,
            })
            results = apply_decisions(db, batch, response, actual_model)
            totals.update(results)
            completed += 1
            progress.saved(len(batch), extra=f"decisions {dict(results)}")
        if error is not None:
            raise error

    try:
        process_batches(
            enumerate(queued, start=progress.completed // batch_size + 1),
            workers=workers,
            produce=produce,
            save=save,
            ordered_saves=True,
        )
    except Exception as exc:
        progress.failure(exc)
        raise
    if not dry_run:
        progress.finish()
    return {"batches": completed, "results": dict(totals)}
