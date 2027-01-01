"""Apply validated AI enrichment *additively* to an isolated candidate DB.

Existing senses, tags, notes, aspect, and relations are never rewritten.
Newly discovered relationships are reported as suggestions for manual review.
"""

from __future__ import annotations

from lexicon_core import lexical, repair
from . import expression_identity, place_glosses, sense_content

import json
from pathlib import Path

from .storage import (
    checked_workspace,
    read_database,
    staged_files,
    write_database,
    atomic_json,
    new_word_ids,
)
from .taxonomy import seed_tags
from lexicon_core import russian_text, word_usage
from .validation import attested, validate_lexemes, validate_pages
from .workflow import find_or_add_word, insert_senses


def _staged_lexemes(stage: Path, source: Path):
    with read_database(source) as db:
        selected_new = new_word_ids(stage)
        known = {
            row["id"]: dict(row)
            for row in db.execute(
                "SELECT id,lemma,pos,entry_type,human_status FROM lexemes WHERE entry_type IN ('word','abbreviation') AND human_status!='hidden'"
            )
            if row["human_status"] == "kept" or row["id"] in selected_new
        }
        unknown = selected_new - set(known)
        if unknown:
            raise RuntimeError(
                f"New enrichment word IDs are invalid or hidden: {sorted(unknown)}"
            )
    entries = {}
    for path in staged_files(stage, "lexemes"):
        payload = json.loads(path.read_text(encoding="utf-8"))
        ids = payload.get("input_ids", [])
        if (
            not isinstance(ids, list)
            or len(set(ids)) != len(ids)
            or any(i not in known for i in ids)
        ):
            raise ValueError(f"Invalid staged lexeme IDs: {path}")
        for item in validate_lexemes(payload, {key: known[key] for key in ids}):
            if item["id"] in entries:
                raise ValueError("Repeated lexeme enrichment output")
            entries[item["id"]] = {**item, "actual_model": payload.get("verifier_model") or payload.get("actual_model", "")}
    return known, entries


def _staged_expressions(stage: Path, source: Path):
    with read_database(source) as db:
        pages = {
            row["id"]: row["markdown"]
            for row in db.execute("SELECT id,markdown FROM pages")
        }
    expressions = {}
    for path in staged_files(stage, "pages"):
        payload = json.loads(path.read_text(encoding="utf-8"))
        ids = payload.get("input_ids", [])
        if (
            not isinstance(ids, list)
            or len(set(ids)) != len(ids)
            or any(i not in pages for i in ids)
        ):
            raise ValueError(f"Invalid staged page IDs: {path}")
        batch = validate_pages(payload, {key: pages[key] for key in ids})
        for expression in batch:
            key = (expression["lemma"].strip().lower(), expression["pos"])
            if key not in expressions:
                expressions[key] = {**expression, "actual_model": payload.get("verifier_model") or payload.get("actual_model", "")}
                continue
            # Preserve first proposed definition; collect all real attestations.
            previous = expressions[key]["attestations"]
            recorded = {(item["page_id"], item["surface"]) for item in previous}
            for item in expression["attestations"]:
                if (item["page_id"], item["surface"]) not in recorded:
                    previous.append(item)
                    recorded.add((item["page_id"], item["surface"]))
    return pages, expressions


def verified_surfaces(expression, pages):
    from lexicon_core.book_refs import contains_surface, surface_tokens
    lemma, pos = expression["lemma"].strip().lower(), expression["pos"]
    attestations = [
        a for a in expression["attestations"]
        if word_usage.compatible(lemma, pos, a["surface"])
        and contains_surface(surface_tokens(pages[a["page_id"]]), surface_tokens(a["surface"]))
    ]
    return attestations


def create_expression(db, expression, statistics, missing_words, *, resolved=None, distinct=sense_content.distinct):
    """One writer for page discovery and evidence-backed completion."""
    lemma, pos = expression["lemma"].strip().lower(), expression["pos"]
    expression_id = db.execute(
        """INSERT INTO lexemes
        (lemma,pos,entry_type,human_status) VALUES(?,?,'expression','followup')""",
        (lemma, pos),
    ).lastrowid
    senses, _ = distinct(expression["senses"])
    insert_senses(db, expression_id, senses, model=expression.get("actual_model", ""))
    parts = word_usage.spelling(lemma).split()
    for position, component in enumerate(expression["components"], start=1):
        base = word_usage.component_lemma(
            component["lemma"], component["pos"], component["surface"],
            expression=lemma, position=position,
        )
        if base is None or (base != component["lemma"] and (
            position > len(parts) or parts[position - 1] != word_usage.spelling(component["surface"])
        )):
            statistics["held_components"] = statistics.get("held_components", 0) + 1
            continue
        word_id = (resolved[position - 1] if resolved is not None
                   else find_or_add_word(db, base, component["pos"], missing_words))
        if word_id is None:
            continue
        db.execute(
            """INSERT INTO expression_components
            (expression_id,word_id,position,surface) VALUES (?,?,?,?)""",
            (expression_id, word_id, position, russian_text.generated(component["surface"])),
        )
    return expression_id


def apply_enrichment(workspace: Path) -> dict:
    """Safely insert missing senses/expressions in workspace candidate only."""
    stage = workspace / "enrichment"
    source = checked_workspace(stage)
    candidate = workspace / "candidate.db"
    baseline = workspace / "baseline.db"
    known, lexemes = _staged_lexemes(stage, source)
    pages, expressions = _staged_expressions(stage, source)
    if not lexemes and not expressions:
        raise RuntimeError("No validated enrichment batches found")

    with read_database(baseline) as db:
        original_ids = {row[0] for row in db.execute("SELECT id FROM lexemes")}

    suggestions = []
    statistics = {
        "new_senses_on_entries": 0,
        "skipped_entries_with_senses": 0,
        "new_expressions": 0,
        "expression_attestations": 0,
        "relationship_suggestions": 0,
        "followup_component_words": 0,
    }

    def distinct_senses(senses):
        unique, owners = sense_content.distinct(senses)
        if len(unique) < len(senses):
            count = len(senses) - len(unique)
            key = "exact_sense_repeats_skipped"
            statistics[key] = statistics.get(key, 0) + count
        return unique, owners

    missing_words = set()
    with write_database(candidate) as db:
        db.execute("BEGIN IMMEDIATE")
        seed_tags(db)
        from .context_meanings import removed_sense_ids
        removed = removed_sense_ids(db) if repair.installed(db) else set()
        siblings = {}
        for base, tag in db.execute("SELECT lemma,pos FROM lexemes WHERE human_status!='hidden'"):
            siblings.setdefault(base, set()).add(tag)
        for entry_id, item in sorted(lexemes.items()):
            row = db.execute(
                "SELECT id,lemma,pos,entry_type FROM lexemes WHERE id=?", (entry_id,)
            ).fetchone()
            if not row or (row["lemma"], row["pos"], row["entry_type"]) != (
                known[entry_id]["lemma"],
                known[entry_id]["pos"],
                known[entry_id]["entry_type"],
            ):
                raise RuntimeError(
                    f"Lexeme changed since enrichment snapshot: {entry_id}"
                )
            sense_count = db.execute(
                "SELECT COUNT(*) FROM senses WHERE lexeme_id=?", (entry_id,)
            ).fetchone()[0]
            if "hold" in item or entry_id in removed or any(s["meaning"].strip().casefold()=="the" for s in item["senses"]):
                statistics["held_for_review"] = statistics.get("held_for_review", 0) + 1
                if entry_id not in original_ids:
                    db.execute("UPDATE lexemes SET human_status='followup' WHERE id=?", (entry_id,))
                    # Only in this unpromoted candidate. Preserve raw sources,
                    # the classification and the held checkpoint for review.
                    from lexicon_core import book_refs
                    if book_refs.has_table(db):
                        db.execute("""DELETE FROM _rx_evidence_candidates AS e
                            WHERE e.lexeme_id=? AND EXISTS(SELECT 1 FROM lexeme_book_refs r
                            WHERE (r.lexeme_id,r.page_id,r.surface,r.kind)=
                            (e.lexeme_id,e.page_id,e.surface,'import'))""",(entry_id,))
                        if book_refs.has_table(db,"lexeme_names"):
                            db.execute("DELETE FROM lexeme_names WHERE lexeme_id=? AND run_id LIKE 'ocr:%'",(entry_id,))
                continue
            if sense_count:
                statistics["skipped_entries_with_senses"] += 1
                continue
            # Do not modify any existing headword fields from the original DB.
            if entry_id not in original_ids:
                db.execute(
                    "UPDATE lexemes SET aspect=?,animacy=? WHERE id=?",
                    (item["aspect"], item["animacy"], entry_id),
                )
            # Apply the same checks to completed batches without asking the
            # provider again. Keep the complete original in the checkpoint.
            senses, indices = [], {}
            for i, sense in enumerate(item["senses"]):
                if place_glosses.facility_gloss(row, sense["meaning"]):
                    key = "held_facility_glosses"
                    statistics[key] = statistics.get(key, 0) + 1
                    continue
                if (row["pos"] == "ADVB" and word_usage.quantity_pattern(row["lemma"], sense["patterns"])) or any(
                    word_usage.context_conflict(row["lemma"], row["pos"], example["russian"], english=example.get("english"))
                    for example in sense["examples"]
                ):
                    counter = "held_quantity_senses" if row["lemma"] in word_usage.QUANTITY else "held_grammar_senses"
                    statistics[counter] = statistics.get(counter, 0) + 1
                    continue
                alternatives = siblings[row["lemma"]] - {row["pos"]}
                if alternatives and any(
                    word_usage.sibling_evidence(row["lemma"], row["pos"], alternatives, text)
                    for text in [*sense["patterns"], *(e["russian"] for e in sense["examples"])]
                ):
                    statistics["held_grammar_senses"] = statistics.get("held_grammar_senses", 0) + 1
                    continue
                indices[i] = len(senses)
                senses.append(sense)
            if not senses:
                statistics["held_for_review"] = statistics.get("held_for_review", 0) + 1
                if entry_id not in original_ids:
                    db.execute("UPDATE lexemes SET human_status='followup' WHERE id=?", (entry_id,))
                continue
            senses, owners = distinct_senses(senses)
            insert_senses(db, entry_id, senses, model=item.get("actual_model", ""))
            statistics["new_senses_on_entries"] += 1
            for relation in item.get("relations", []):
                index = relation.get("source_sense_index")
                if index is not None:
                    if index not in indices:
                        continue
                    relation = dict(relation, source_sense_index=owners[indices[index]])
                suggestions.append({"lexeme_id": entry_id, **relation})
        aliases = expression_identity.aliases(db, lexical.entries(db))
        owners, protected, _, observed = expression_identity.registry(db)
        # Insert classified expressions first so generic proposals in the same
        # batch can reuse them even when OTHER sorts before VERB.
        for lemma, pos in sorted(expressions, key=lambda k: (k[0], k[1] == "OTHER", k[1])):
            expression = dict(expressions[lemma, pos], lemma=lemma, pos=pos)
            attestations = verified_surfaces(expression, pages)
            held = len(expression["attestations"]) - len(attestations)
            if held:
                statistics["held_expression_passages"] = statistics.get("held_expression_passages", 0) + held
            if not attestations:
                continue
            row = db.execute(
                "SELECT id,entry_type,human_status FROM lexemes WHERE lemma=? AND pos=?",
                (lemma, pos),
            ).fetchone()
            if (row and row["human_status"] == "hidden") or repair.suppressed(db, lemma, pos):
                continue
            if pos == "OTHER":
                row = expression_identity.classified_owner(
                    db, lemma, expression["senses"], row, aliases, removed
                )
            key = expression_identity.spelling(lemma)
            if not row and (key in protected or owners[key] or observed[key]):
                # A different POS or an inflected spelling alone never
                # warrants creating a second owner for an existing phrase.
                statistics["held_expression_identities"] = statistics.get("held_expression_identities", 0) + 1
                continue
            if row and row["entry_type"] != "expression":
                raise ValueError(
                    f"Expression conflicts with a word entry: {lemma}/{pos}"
                )
            if row:
                expression_id = row["id"]
            else:
                expression_id = create_expression(db, expression, statistics, missing_words, distinct=distinct_senses)
                owners[key].append((expression_id, pos))
                statistics["new_expressions"] += 1
            for attestation in attestations:
                page_id, surface = attestation["page_id"], attestation["surface"]
                observed[expression_identity.spelling(surface)].add(expression_id)
                current = db.execute(
                    "SELECT markdown FROM pages WHERE id=?", (page_id,)
                ).fetchone()
                if (
                    not current
                    or current[0] != pages[page_id]
                    or not attested(surface, current[0])
                ):
                    raise RuntimeError(
                        "Expression attestation changed since model analysis"
                    )
                evidence_table = (
                    "_rx_evidence_candidates"
                    if repair.installed(db)
                    else "lexeme_pages"
                )
                cursor = db.execute(
                    f"""INSERT OR IGNORE INTO {evidence_table}
                    (lexeme_id,page_id,surface,context,count) VALUES(?,?,?,?,1)""",
                    (expression_id, page_id, surface, surface),
                )
                statistics["expression_attestations"] += int(cursor.rowcount > 0)
        from lexicon_core.book_refs import derived
        derived(db)
        if db.execute("PRAGMA foreign_key_check").fetchall():
            raise RuntimeError("Enrichment introduced foreign-key violations")
    statistics["relationship_suggestions"] = len(suggestions)
    statistics["followup_component_words"] = len(missing_words)
    atomic_json(
        workspace / "enrichment_review.json",
        {
            "statistics": statistics,
            "unapplied_relationships": suggestions,
            "component_words_for_followup": sorted(missing_words),
            "policy": "Existing senses/notes/links untouched; relations require manual review",
        },
    )
    return statistics
