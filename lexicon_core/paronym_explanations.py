"""Add learner-facing paronym contrasts without changing private relation notes."""


def upgrade(db):
    columns = {row[1] for row in db.execute("PRAGMA table_info(lexeme_relations)")}
    for name in ("explanation", "ai_explanation"):
        if name not in columns:
            db.execute(
                f"ALTER TABLE lexeme_relations ADD COLUMN {name} TEXT NOT NULL DEFAULT ''"
            )
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='paronym_review_items'"
    ).fetchone():
        return
    # Match both direction and meaning scope. Never infer a distinction from
    # private notes, a rejected proposal, or a differently scoped word pair.
    matches = db.execute("""SELECT l.id,(SELECT r.reason FROM paronym_review_items r
            WHERE r.review_status='approved' AND trim(r.reason)!='' AND
              ((r.source_lexeme_id=l.source_lexeme_id AND r.target_lexeme_id=l.target_lexeme_id
                AND r.source_sense_id IS l.source_sense_id AND r.target_sense_id IS l.target_sense_id)
               OR (r.source_lexeme_id=l.target_lexeme_id AND r.target_lexeme_id=l.source_lexeme_id
                AND r.source_sense_id IS l.target_sense_id AND r.target_sense_id IS l.source_sense_id))
            ORDER BY r.reviewed_at DESC,r.id DESC LIMIT 1)
        FROM lexeme_relations l
        WHERE l.relation_type='paronym' AND l.ai_explanation=''""").fetchall()
    for relation_id, reason in matches:
        if reason:
            db.execute(
                "UPDATE lexeme_relations SET explanation=CASE WHEN explanation='' THEN ? ELSE explanation END,ai_explanation=? WHERE id=?",
                (reason, reason, relation_id),
            )


def legacy_snapshot(record, *, ai_reason=""):
    """Account for additive columns when checking pre-upgrade Undo snapshots."""
    record = dict(record)
    reason = ai_reason if record["relation_type"] == "paronym" else ""
    record.setdefault("explanation", reason)
    record.setdefault("ai_explanation", reason)
    return record
