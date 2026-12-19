"""Shared review table contract; safe to import without Django or a provider."""

RELATIONSHIP_SCHEMA = """
CREATE TABLE IF NOT EXISTS relationship_review_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    proposal_key TEXT NOT NULL UNIQUE,
    book_id INTEGER NOT NULL REFERENCES books(id),
    source_lexeme_id INTEGER NOT NULL REFERENCES lexemes(id),
    target_lexeme_id INTEGER NOT NULL REFERENCES lexemes(id),
    relation_type TEXT NOT NULL CHECK(relation_type IN
        ('aspect_pair','paronym','synonym','antonym','derivation','related')),
    source_sense_id INTEGER REFERENCES senses(id),
    target_sense_id INTEGER REFERENCES senses(id),
    reason TEXT NOT NULL DEFAULT '',
    review_status TEXT NOT NULL DEFAULT 'pending'
        CHECK(review_status IN ('pending','deferred','approved','rejected')),
    notes TEXT NOT NULL DEFAULT '',
    confidence TEXT NOT NULL DEFAULT '',
    reviewer TEXT NOT NULL DEFAULT '',
    source_snapshot TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    reviewed_at TEXT,
    CHECK(source_lexeme_id != target_lexeme_id)
);
CREATE INDEX IF NOT EXISTS idx_relationship_review_status
    ON relationship_review_items(review_status, id);
"""
