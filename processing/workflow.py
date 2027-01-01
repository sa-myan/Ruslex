from lexicon_core import repair, russian_text

"""Resumable AI analysis and validated staging (no replacement build)."""
import json
import sqlite3
import tempfile
from pathlib import Path
from . import learner_patterns
from .prompts import BASE_PROMPT, LEXEME_TASK, PAGE_TASK
from .provider import opencode, fixed_verifier, response_model
from .parallel import process_batches, MAX_WORKERS
from .progress import AIProgress
from .storage import (
    read_database,
    write_database,
    snapshot,
    atomic_json,
    checked_workspace,
    staged_files,
    inputs,
    chunks,
    new_word_ids,
)
from .validation import validate_lexemes, validate_pages, normalized
from .taxonomy import seed_tags


def validated_model_batch(
    response,
    *,
    stage: str,
    batch,
    prompt: str,
    model: str,
    executable: str,
    timeout: int,
    workspace: Path,
    phase: str,
    progress: AIProgress | None = None,
):
    """Validate model output; request at most two targeted repairs when needed.

    Rejected responses are kept for inspection but are never imported.
    """
    ids = [item["id"] for item in batch]
    first, last = ids[0], ids[-1]
    for attempt in range(3):
        try:
            if stage == "lexemes":
                requested = {item["id"]: item for item in batch}
                entries = validate_lexemes(response, requested)
            else:
                entries = validate_pages(
                    response, {item["id"]: item["markdown"] for item in batch}
                )
            # Normalize only newly generated output. Historical batch validation
            # and replay must leave every saved decision and raw response intact.
            for entry in entries:
                source = requested[entry["id"]] if stage == "lexemes" else entry
                for sense in entry["senses"]:
                    if sense.get("description"):
                        sense["description"] = learner_patterns.usage(
                            source.get("lemma", ""), sense["description"]
                        )
                    sense["patterns"] = learner_patterns.compact(
                        source.get("lemma", ""), sense["patterns"]
                    )
            return entries
        except (ValueError, TypeError, KeyError) as exc:
            rejected = (
                workspace
                / "rejected"
                / stage
                / f"{first:06d}-{last:06d}-{phase}-attempt{attempt + 1}.json"
            )
            atomic_json(rejected, {"validation_error": str(exc), "response": response})
            if attempt == 2:
                raise ValueError(
                    f"{stage} batch {first}-{last} failed validation after 3 responses: "
                    f"{exc}. Rejected output saved in {rejected}"
                ) from exc
            if progress:
                progress.retry(
                    first_id=first,
                    last_id=last,
                    attempt=attempt + 1,
                    error=str(exc),
                    phase=phase,
                )
            else:
                print(
                    f"{stage} batch {first}-{last}: {exc}; "
                    f"requesting correction {attempt + 1}/2",
                    flush=True,
                )
            repair_prompt = (
                BASE_PROMPT + "\n\nVALIDATION REPAIR: The following output failed "
                "a strict database validation check. Correct the error, preserving "
                "all other sound linguistic content. Return the COMPLETE corrected "
                "JSON structure, including exactly the original input IDs and fields. "
                "Do not add comments, Markdown, or extra entries. If an English "
                "meaning includes Russian text, translate it; an English description "
                "may quote Russian terms inside English prose. Preserve genuine "
                "Russian examples and grammatical patterns. "
                f"\nERROR: {exc}\nORIGINAL TASK:\n{prompt}\nREJECTED JSON:\n"
                + json.dumps(response, ensure_ascii=False)
            )
            response = opencode(repair_prompt, model, executable, timeout)
    raise AssertionError("Unreachable")


@fixed_verifier
def run(
    workspace: Path,
    *,
    stage: str,
    model: str,
    executable: str,
    batch_size: int,
    max_batches: int | None,
    timeout: int,
    dry_run=False,
    verify_model: str | None = None,
    book: str | None = None,
    workers: int = 1,
):
    source = checked_workspace(workspace)
    selection = workspace / f"selection-{stage}.json"
    previous = (
        json.loads(selection.read_text(encoding="utf-8"))
        if selection.exists()
        else None
    )
    if previous is not None and previous != {"book": book}:
        raise RuntimeError("Enrichment scope changed; start a new workspace")
    if previous is None and not dry_run:
        atomic_json(selection, {"book": book})
    with read_database(source) as db:
        todo = list(inputs(db, stage, book=book, allow_new_ids=new_word_ids(workspace)))
    expected = len(todo)
    completed = 0
    all_batches = list(chunks(todo, batch_size))
    prior = sum(
        len(batch)
        for batch in all_batches
        if (
            workspace
            / "batches"
            / stage
            / f"{batch[0]['id']:06d}-{batch[-1]['id']:06d}.json"
        ).exists()
    )
    progress = AIProgress(
        stage,
        total=expected,
        completed=prior,
        batch_size=batch_size,
        max_batches=max_batches,
    )
    if not dry_run:
        progress.begin()
    if type(workers) is not int or not 1 <= workers <= MAX_WORKERS:
        raise ValueError(f"workers must be between 1 and {MAX_WORKERS}")
    pending_tasks = []
    for batch_number, batch in enumerate(all_batches, start=1):
        ids = [item["id"] for item in batch]
        target = workspace / "batches" / stage / f"{ids[0]:06d}-{ids[-1]:06d}.json"
        if target.exists():
            continue
        if max_batches is not None and len(pending_tasks) >= max_batches:
            break
        payload = json.dumps(batch, ensure_ascii=False, separators=(",", ":"))
        prompt = (
            BASE_PROMPT
            + "\n\n"
            + (LEXEME_TASK if stage == "lexemes" else PAGE_TASK)
            + payload
        )
        if dry_run:
            print(
                json.dumps(
                    {
                        "stage": stage,
                        "first_ids": ids,
                        "model": model,
                        "prompt_preview": prompt[:2000],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            break
        pending_tasks.append((batch_number, batch, ids, target, payload, prompt))

    def produce(task):
        number, batch, ids, target, payload, prompt = task
        progress.batch_start(
            number=number, first_id=ids[0], last_id=ids[-1], count=len(ids)
        )
        response = opencode(prompt, model, executable, timeout)
        validated = validated_model_batch(
            response,
            stage=stage,
            batch=batch,
            prompt=prompt,
            model=model,
            executable=executable,
            timeout=timeout,
            workspace=workspace,
            phase="generate",
            progress=progress,
        )
        actual = response_model(model, opencode)
        normalized_result = {
            "input_ids": ids,
            "entries" if stage == "lexemes" else "expressions": validated,
        }
        if verify_model:
            verify_prompt = (
                BASE_PROMPT + "\n\nIndependently scrutinize this prior analysis "
                "for false lexical senses, case government errors, false aspect pairs, "
                "unnatural examples, unsupported multiword expressions and weak tags. "
                "Correct every real error. Return EXACTLY the same JSON structure, "
                "including all requested IDs and actual page attestations. "
                "ORIGINAL SOURCE INPUT:\n"
                + payload
                + "\nPRIOR OUTPUT:\n"
                + json.dumps(normalized_result, ensure_ascii=False)
            )
            reviewed = opencode(verify_prompt, verify_model, executable, timeout)
            validated = validated_model_batch(
                reviewed,
                stage=stage,
                batch=batch,
                prompt=verify_prompt,
                model=verify_model,
                executable=executable,
                timeout=timeout,
                workspace=workspace,
                phase="verify",
                progress=progress,
            )
            normalized_result = {
                "input_ids": ids,
                "entries" if stage == "lexemes" else "expressions": validated,
            }
        normalized_result["actual_model"] = actual
        if verify_model:
            normalized_result["verifier_model"] = response_model(verify_model, opencode)
        return normalized_result, len(validated)

    def save(task, result):
        number, batch, ids, target, payload, prompt = task
        normalized_result, record_count = result
        atomic_json(target, normalized_result)
        progress.saved(len(ids), extra=f"{record_count} records; file {target.name}")

    try:
        completed = process_batches(
            pending_tasks, workers=workers, produce=produce, save=save
        )
    except Exception as exc:
        progress.failure(exc)
        raise
    if not dry_run:
        progress.finish()
    remaining = sum(
        not (
            workspace
            / "batches"
            / stage
            / f"{part[0]['id']:06d}-{part[-1]['id']:06d}.json"
        ).exists()
        for part in chunks(todo, batch_size)
    )
    return {
        "stage": stage,
        "total_inputs": expected,
        "new_batches": completed,
        "remaining_batches": remaining,
        "batch_size": batch_size,
    }


def report(workspace: Path, *, book: str | None = None):
    source = checked_workspace(workspace)
    with read_database(source) as db:
        total = {
            "lexemes": len(
                list(
                    inputs(
                        db, "lexemes", book=book, allow_new_ids=new_word_ids(workspace)
                    )
                )
            ),
            "pages": len(list(inputs(db, "pages", book=book))),
        }
    complete = {}
    for stage in ("lexemes", "pages"):
        entries = 0
        for file in staged_files(workspace, stage):
            result = json.loads(file.read_text(encoding="utf-8"))
            entries += len(
                result.get("entries" if stage == "lexemes" else "expressions", [])
            )
        complete[stage] = {
            "input_total": total[stage],
            "batch_files": len(staged_files(workspace, stage)),
            "records_staged": entries,
        }
    return complete


def insert_senses(db, lexeme_id: int, senses, *, model=""):
    ids = []
    for sense in senses:
        cursor = db.execute(
            "INSERT INTO senses(lexeme_id,meaning,description) VALUES(?,?,?)",
            (lexeme_id, sense["meaning"].strip(), sense.get("description", "").strip()),
        )
        sense_id = cursor.lastrowid
        if repair.installed(db):
            repair.set_origin(db, "senses", sense_id, "ai", model=model)
        ids.append(sense_id)
        for category, names in sense["tags"].items():
            for name in names:
                row = db.execute(
                    "SELECT id FROM tags WHERE category=? AND name=?", (category, name)
                ).fetchone()
                if row is None:
                    raise RuntimeError(f"Missing tag seed: {category}/{name}")
                db.execute(
                    "INSERT OR IGNORE INTO sense_tags(sense_id,tag_id) VALUES(?,?)",
                    (sense_id, row[0]),
                )
        for pattern in sense["patterns"]:
            cur = db.execute(
                "INSERT INTO patterns(sense_id,pattern) VALUES(?,?)",
                (sense_id, russian_text.generated(pattern.strip())),
            )
            if repair.installed(db):
                repair.set_origin(db, "patterns", cur.lastrowid, "ai", model=model)
        for example in sense["examples"]:
            cur = db.execute(
                "INSERT INTO examples(sense_id,russian,english) VALUES(?,?,?)",
                (
                    sense_id,
                    russian_text.generated(example["russian"].strip()),
                    example["english"].strip(),
                ),
            )
            if repair.installed(db):
                repair.set_origin(db, "examples", cur.lastrowid, "ai", model=model)
    return ids


def find_or_add_word(db, lemma: str, pos: str, missing_words: set[str]):
    lemma = russian_text.checked(
        russian_text.plain(lemma.strip()), lexical=True
    ).lower()
    from lexicon_core import lexical
    morph = None
    from .lexical_pos import is_infinitive_shape
    if lemma.endswith("ъ") or pos in ("INFN", "VERB"):
        try:
            morph = russian_text.analyzer()
        except ImportError:
            pass
    if lemma in lexical.CONTEXT_SPELLINGS:
        return None
    lemma = lexical.spelling(lemma, morph)
    pos = {"INFN": "VERB", "PRON": "NPRO"}.get(pos, pos)
    if pos == "VERB" and morph and not is_infinitive_shape(lemma):
        readings = {p.normal_form for p in morph.parse(lemma)
                    if p.is_known and p.tag.POS in ("VERB", "INFN")}
        if len(readings) == 1:
            lemma = readings.pop()
    existing = db.execute(
        """SELECT id FROM lexemes WHERE lemma=? AND pos=?
                             AND entry_type IN ('word','abbreviation')""",
        (lemma, pos),
    ).fetchone()
    if existing:
        return existing[0]
    # A lone homograph may be a different word. Never recreate a human deletion.
    if repair.suppressed(db, lemma, pos):
        return None
    cursor = db.execute(
        "INSERT INTO lexemes(lemma,pos,entry_type,human_status) VALUES(?,?,'word','followup')",
        (lemma, pos),
    )
    missing_words.add(f"{lemma}/{pos}")
    return cursor.lastrowid
