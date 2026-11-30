"""Read-only POS integrity audit of the *live* Russian lexicon.

No automatic migration: changing lexical POS can collide with another entry
and can invalidate pre-generated forms or pronunciation metadata. This report
identifies deterministic errors and highlights suspicious morphological forms.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from .lexical_pos import SHORT_ONLY_ADJECTIVES, is_infinitive_shape
from .storage import read_database

PARTICIPIAL = frozenset({"PRTF", "PRTS", "GRND"})


def audit(live: Path, *, book: str | None = None, limit: int = 200) -> dict:
    if not 1 <= limit <= 1000:
        raise ValueError("limit must be between 1 and 1000")
    with read_database(live) as db:
        if book is not None:
            book_ids = db.execute("SELECT id FROM books WHERE title=?", (book,)).fetchall()
            if len(book_ids) != 1:
                raise ValueError(f"Expected exactly one edition for book {book!r}")
            book_id = book_ids[0][0]
            rows = db.execute(
                """SELECT DISTINCT l.id,l.lemma,l.pos,l.entry_type,l.human_status,l.notes
                   FROM lexemes l JOIN lexeme_pages lp ON lp.lexeme_id=l.id
                   JOIN pages p ON p.id=lp.page_id
                   WHERE p.book_id=? ORDER BY l.id""",
                (book_id,),
            ).fetchall()
        else:
            rows = db.execute(
                """SELECT id,lemma,pos,entry_type,human_status,notes
                   FROM lexemes ORDER BY id"""
            ).fetchall()
        all_lemmas = {}
        for r in db.execute("SELECT id,lemma,pos FROM lexemes"):
            all_lemmas.setdefault(r["lemma"], []).append(
                {"id": r["id"], "pos": r["pos"]}
            )
        has_forms = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='lexeme_forms'"
        ).fetchone() is not None
        has_stress = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='lexeme_pronunciations'"
        ).fetchone() is not None
        linked_participles = set()
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='participial_links'"
        ).fetchone():
            linked_participles = {
                row[0] for row in db.execute("SELECT participle_id FROM participial_links")
            }
        counts = Counter()
        issues = []
        for row in rows:
            if row["entry_type"] != "word":
                continue
            pos, lemma = row["pos"], row["lemma"]
            counts[pos] += 1
            if (row["human_status"] == "hidden"
                    and "POS duplicate archived; canonical entry #" in row["notes"]):
                counts["archived_pos_duplicates"] += 1
                continue
            proposed = None
            reason = None
            if pos in PARTICIPIAL and is_infinitive_shape(lemma):
                proposed = "VERB"
                reason = "infinitive_lemma_with_verbal_form_pos"
            elif pos == "ADJF" and lemma in SHORT_ONLY_ADJECTIVES:
                proposed = "ADJS"
                reason = "short_only_adjective_mislabeled_full"
            elif pos in {"PRTF", "PRTS"} and row["id"] in linked_participles:
                # Separate attested participle entries have a verified parent
                # verb and source pages. They are no longer POS anomalies.
                counts["linked_participles"] += 1
                continue
            elif pos in PARTICIPIAL:
                reason = "participial_headword_needs_lexical_verification"
            elif pos == "ADJS" and lemma not in SHORT_ONLY_ADJECTIVES:
                reason = "short_adjective_check_full_form"
            if not reason:
                continue
            same_lemma = [candidate for candidate in all_lemmas[lemma]
                          if candidate["id"] != row["id"]]
            blockers = []
            if proposed and any(candidate["pos"] == proposed for candidate in same_lemma):
                blockers.append("target_pos_entry_already_exists")
            # Even when the lexical POS correction is unambiguous, associated
            # paradigms, stress, senses and references require review before any write.
            usage = db.execute(
                "SELECT COUNT(*) FROM lexeme_pages WHERE lexeme_id=?", (row["id"],)
            ).fetchone()[0]
            senses = db.execute(
                "SELECT COUNT(*) FROM senses WHERE lexeme_id=?", (row["id"],)
            ).fetchone()[0]
            forms = (db.execute(
                "SELECT COUNT(*) FROM lexeme_forms WHERE lexeme_id=?", (row["id"],)
            ).fetchone()[0] if has_forms else 0)
            stress = (db.execute(
                "SELECT COUNT(*) FROM lexeme_pronunciations WHERE lexeme_id=?", (row["id"],)
            ).fetchone()[0] if has_stress else 0)
            issues.append({
                "id": row["id"], "lemma": lemma, "pos": pos,
                "human_status": row["human_status"],
                "reason": reason, "suggested_pos": proposed,
                "other_entries_same_lemma": same_lemma,
                "blockers": blockers,
                "senses": senses, "attestations": usage,
                "stored_forms": forms, "pronunciations": stress,
            })
        by_reason = Counter(item["reason"] for item in issues)
        return {
            "book": book,
            "scanned_word_entries": sum(counts.values()),
            "pos_counts": dict(sorted(counts.items())),
            "linked_participle_entries_exempted": counts["linked_participles"],
            "archived_pos_duplicates_exempted": counts["archived_pos_duplicates"],
            "issues_total": len(issues),
            "issues_by_reason": dict(sorted(by_reason.items())),
            "issues": issues[:limit],
            "items_truncated": max(0, len(issues)-limit),
            "no_rows_modified": True,
            "policy": "Report only. No POS, sense, paradigm, or pronunciation changes.",
        }
