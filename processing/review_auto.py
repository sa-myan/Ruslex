"""Conservative automatic triage of *new* book lexemes.

Morphology + actual textbook occurrence + a validated sense + independent
reference agreement must all be present. The model's self-reported
confidence alone NEVER promotes an entry to kept.
"""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from .openrussian import connect_reference, lookup_key, match_capitalization, pos_code, word_rows
from .storage import read_database, write_database

def auto_keep_new_words(candidate: Path, baseline: Path, book: str, reference: Path) -> dict:
    result = {"auto_kept": 0, "uncertain": 0, "reason_counts": {},
              "model_confidence_used_as_proof": False}
    if not reference.is_file():
        result["reference_unavailable"] = True
        return result
    with read_database(baseline) as old:
        existing_ids = {row[0] for row in old.execute("SELECT id FROM lexemes")}
    with connect_reference(reference) as ref:
        wanted = set()
        with read_database(candidate) as db:
            ids = db.execute(
                """SELECT DISTINCT l.id,l.lemma,l.pos
                   FROM lexemes l JOIN lexeme_pages lp ON lp.lexeme_id=l.id
                   JOIN pages p ON p.id=lp.page_id JOIN books b ON b.id=p.book_id
                   WHERE b.title=? AND l.entry_type='word' AND l.human_status='unreviewed'""",
                (book,),
            ).fetchall()
            for row in ids:
                if row["id"] not in existing_ids:
                    wanted.add(lookup_key(row["lemma"]))
        matches = defaultdict(list)
        for row in word_rows(ref):
            code = pos_code(row.word_type)
            if lookup_key(row.bare) in wanted:
                matches[lookup_key(row.bare)].append((row, code))
    reasons = defaultdict(int)
    with write_database(candidate) as db:
        db.execute("BEGIN IMMEDIATE")
        for entry in ids:
            if entry["id"] in existing_ids:
                continue
            options = matches.get(lookup_key(entry["lemma"]), [])
            exact = [w for w, pos in options if pos == {
                "INFN": "VERB", "ADJS": "ADJF", "COMP": "ADJF"
            }.get(entry["pos"], entry["pos"]) and not w.warnings]
            readings = set()
            for w in exact:
                try:
                    readings.add(match_capitalization(w.stressed, entry["lemma"]))
                except ValueError:
                    pass
            if not exact or len(readings) != 1 or any(
                w.warnings for w, _ in options
            ):
                reasons["missing_or_ambiguous_reference"] += 1
                continue
            senses = db.execute(
                """SELECT COUNT(*) FROM senses s WHERE s.lexeme_id=?
                   AND s.active=1 AND length(trim(s.meaning))>0
                   AND EXISTS(SELECT 1 FROM examples e WHERE e.sense_id=s.id
                              AND length(trim(e.russian))>5 AND length(trim(e.english))>3)""",
                (entry["id"],),
            ).fetchone()[0]
            if not senses:
                reasons["missing_validated_sense_or_example"] += 1
                continue
            # All admitted headwords must have at least one real textbook
            # occurrence. Hidden or established entries are never edited.
            cursor = db.execute(
                "UPDATE lexemes SET human_status='kept' WHERE id=? AND human_status='unreviewed'",
                (entry["id"],),
            )
            result["auto_kept"] += int(cursor.rowcount > 0)
    result["uncertain"] = sum(reasons.values())
    result["reason_counts"] = dict(reasons)
    return result
