"""Keep proper-name translations distinct from the things named after a place."""

import json
import re

from lexicon_core import reference_review as review, repair

GUIDANCE = """Translate the headword itself with a reusable dictionary equivalent.
Use context to choose a sense. Keep incidental objects, owners, locations,
dates and modifiers out of the English meaning. For a place use its usual
English name. A facility named after a locality belongs in an example or
usage note. For example, Ванделгос means Vandellòs, while АЭС «Ванделгос»
can translate as Vandellòs nuclear power plant. A facility mention alone
does not establish a geographical citation. Keep genuine technical senses,
established landmark names and full expressions intact.
"""

# A proper name plus an industrial facility warrants review. Neither a
# generic term (электростанция) nor a complete expression is such a name.
_FACILITY = re.compile(
    r"(?P<name>.+?)\s+(?:NPP|nuclear (?:power (?:plant|station)|plant)|"
    r"(?:hydroelectric|thermal) power (?:plant|station)|power (?:plant|station)|"
    r"oil refinery|steel mill)(?:\s+(?:[IVX]+|\d+))?",
    re.I,
)
_VANDELLOS = re.compile(
    r"vandell[oò]s (?:npp|nuclear (?:power (?:plant|station)|plant))", re.I
)


def facility_gloss(word, meaning):
    if word["pos"] != "NOUN" or word["entry_type"] != "word" or " " in word["lemma"]:
        return False
    text = " ".join(meaning.split())
    if word["lemma"] == "ванделгос" and _VANDELLOS.fullmatch(text):
        return True
    match = _FACILITY.fullmatch(text)
    if not match:
        return False
    name = match["name"].removeprefix("the ").removeprefix("The ")
    return bool(
        name[:1].isupper()
        and name.casefold()
        not in {
            "nuclear",
            "thermal",
            "hydroelectric",
            "solar",
            "wind",
            "electric",
            "gas",
            "coal",
            "a",
            "an",
        }
    )


def plan(db, word, sid, meaning, linked):
    """Only the explicitly identified toponym is safe to repair without review."""
    wid = word["id"]
    if word["lemma"] != "ванделгос" or not _VANDELLOS.fullmatch(meaning.strip()):
        return None
    if linked or word["human_status"] not in {"unreviewed", "followup"}:
        return None
    senses = repair.rows(db, "SELECT * FROM senses WHERE lexeme_id=?", (wid,))
    if len(senses) != 1 or senses[0]["id"] != sid:
        return None
    origin = repair.origin(db, "senses", senses[0])
    if origin["origin"] != "ai" or origin["reviewed"]:
        return None
    if db.execute(
        """
        SELECT 1 FROM lexemes WHERE id=:wid AND notes!=''
        UNION ALL SELECT 1 FROM lexical_links WHERE source_id=:wid OR target_id=:wid
        UNION ALL SELECT 1 FROM lexeme_names WHERE lexeme_id=:wid AND kind!='geography'
        UNION ALL SELECT 1 FROM _rx_usage_labels WHERE lexeme_id=:wid
        UNION ALL SELECT 1 FROM content_origins WHERE record_type='senses'
            AND record_id=:sid AND COALESCE(reviewed_hash,'')!=''
        """,
        dict(wid=wid, sid=sid),
    ).fetchone():
        return None
    return dict(
        action="place_gloss",
        entry_id=wid,
        lemma=word["lemma"],
        sense_id=sid,
        previous=meaning,
        meaning="Vandellòs",
    )


def apply(db, action):
    wid, sid = action["entry_id"], action["sense_id"]
    # A meaning is part of a card's revision. Carry forward only open cards
    # that were current before this correction. Never refresh a stale decision.
    current = []
    for row in repair.rows(
        db,
        """SELECT * FROM book_reference_review
            WHERE lexeme_id=? AND status IN ('pending','deferred')""",
        (wid,),
    ):
        _, _, prior, revision = review.source(db, row)
        if review.current_card(row, prior, revision):
            current.append(row)
    description = "A locality in Catalonia, Spain."
    if db.execute(
        "SELECT 1 FROM examples WHERE sense_id=? AND active=1 AND instr(russian,'Вандельос')",
        (sid,),
    ).fetchone():
        description += " The plant in the example uses the spelling «Вандельос»."
    if (
        db.execute(
            """UPDATE senses SET meaning=?,description=?
            WHERE id=? AND lexeme_id=? AND meaning=? AND active=1""",
            (action["meaning"], description, sid, wid, action["previous"]),
        ).rowcount
        != 1
    ):
        raise RuntimeError("Place sense changed during audit")
    # Preserve the generating model and run. The database backup retains
    # the previous text and hash. Never reset a human verification.
    digest = repair.fingerprint(
        dict(meaning=action["meaning"], description=description)
    )
    db.execute(
        """UPDATE content_origins SET content_hash=?
        WHERE record_type='senses' AND record_id=? AND origin='ai'""",
        (digest, sid),
    )
    db.execute(
        """INSERT INTO lexeme_names
        SELECT id,lemma,pos,entry_type,'geography','editorial','dictionary-audit'
        FROM lexemes WHERE id=? ON CONFLICT(lexeme_id) DO NOTHING""",
        (wid,),
    )
    for row in current:
        _, _, prior, revision = review.source(db, row)
        snapshot = revision
        if row["snapshot"].startswith(review.EDITOR_PREFIX):
            snapshot = review.editor_snapshot(snapshot, json.loads(row["passages"]))
        if (
            db.execute(
                """UPDATE book_reference_review SET snapshot=?
                WHERE id=? AND snapshot=?""",
                (snapshot, row["id"], row["snapshot"]),
            ).rowcount
            != 1
        ):
            raise RuntimeError("Reference card changed during audit")
        if not review.current_card({**row, "snapshot": snapshot}, prior, revision):
            raise RuntimeError("Could not retain the open reference card")
