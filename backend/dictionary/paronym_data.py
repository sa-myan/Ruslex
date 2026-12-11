"""Pure snapshot helpers shared by the offline audit and the review API."""

from __future__ import annotations

import hashlib
import json

SCHEMA = """
CREATE TABLE IF NOT EXISTS paronym_review_items (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 proposal_key TEXT NOT NULL UNIQUE,
 source_lexeme_id INTEGER NOT NULL REFERENCES lexemes(id),
 target_lexeme_id INTEGER NOT NULL REFERENCES lexemes(id),
 source_sense_id INTEGER REFERENCES senses(id),
 target_sense_id INTEGER REFERENCES senses(id),
 source_snapshot TEXT NOT NULL,
 reason TEXT NOT NULL,
 model TEXT NOT NULL,
 confidence TEXT NOT NULL DEFAULT '',
 reviewer TEXT NOT NULL DEFAULT '',
 review_status TEXT NOT NULL DEFAULT 'pending'
   CHECK(review_status IN ('pending','deferred','approved','rejected')),
 notes TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL,
 reviewed_at TEXT,
 created_relation TEXT NOT NULL DEFAULT '',
 removed_synonyms TEXT NOT NULL DEFAULT '[]',
 CHECK(source_lexeme_id < target_lexeme_id)
);
CREATE INDEX IF NOT EXISTS idx_paronym_review_status ON paronym_review_items(review_status,id);
"""


def digest(value) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def word(query, word_id: int) -> dict | None:
    rows = query(
        "SELECT id,lemma,pos,aspect,entry_type,human_status FROM lexemes WHERE id=%s",
        [word_id],
    )
    if not rows:
        return None
    result = dict(rows[0])
    # Review status changes preserve the lexical evidence of a proposal.
    result["hidden"] = result.pop("human_status") == "hidden"
    result["senses"] = query(
        "SELECT id,meaning,description FROM senses WHERE lexeme_id=%s AND active=1 ORDER BY id",
        [word_id],
    )
    return result


def synonyms(query, a: int, b: int) -> list[dict]:
    return query(
        """SELECT id,source_lexeme_id,target_lexeme_id,relation_type,source_sense_id,target_sense_id,notes
           FROM lexeme_relations WHERE relation_type='synonym' AND
           ((source_lexeme_id=%s AND target_lexeme_id=%s) OR
            (source_lexeme_id=%s AND target_lexeme_id=%s)) ORDER BY id""",
        [a, b, b, a],
    )


def evidence(query, a: int, b: int) -> dict:
    return {
        "words": [word(query, a), word(query, b)],
        "synonyms": synonyms(query, a, b),
    }


def replacement_synonyms(links, source, source_sense, target_sense):
    """Only the exact proposed scope is eligible for replacement."""
    result = []
    for link in links:
        scope = (link["source_sense_id"], link["target_sense_id"])
        if link["source_lexeme_id"] != source:
            scope = scope[::-1]
        if scope == (source_sense, target_sense):
            result.append(link)
    return result
