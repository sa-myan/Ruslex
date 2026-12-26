"""Resolve generic expression records without changing either entry's contents."""

from collections import defaultdict

from lexicon_core import book_refs, lexical, repair
from . import quantity_repair


def gloss(text):
    return " ".join(text.casefold().split())


def aliases(db, words):
    """Only fresh, same-spelling expression links can disambiguate a citation."""
    return {
        src: dst
        for src, (dst, role) in lexical.active(db).items()
        if role == "duplicate"
        and src in words
        and dst in words
        and words[src]["entry_type"] == words[dst]["entry_type"] == "expression"
        and words[src]["lemma"] == words[dst]["lemma"]
        and _matching_senses(db, src, dst, linked=True)
    }


def _matching_senses(db, src, dst, *, linked=False, review=False):
    signatures = []
    for wid in (src, dst):
        senses = repair.rows(db, "SELECT * FROM senses WHERE lexeme_id=?", (wid,))
        if not senses:
            return False
        meanings = {}
        for s in senses:
            value = gloss(s["meaning"])
            if not s["active"] or not value or value in meanings:
                return False
            if (
                not linked
                and wid == src
                and not quantity_repair.editable(db, "senses", s)
            ):
                return False
            meanings[value] = gloss(s["description"])
        signatures.append(meanings)
    left, right = signatures
    # A fresh duplicate link already records an identity decision. Different
    # explanations do not invalidate it if the source senses are still covered.
    if linked:
        return left.keys() <= right.keys()
    if review:
        return left.keys() == right.keys()
    return left.keys() == right.keys() and all(
        not left[k] or not right[k] or left[k] == right[k] for k in left
    )


# Editorial identity decisions, keyed by the complete expression and reading.
# They allow two English descriptions of the same fixed use. Never apply them
# to a new sense, a different POS pair, or a partially overlapping gloss set.
_FIXED_READINGS = {
    "в свободное время": ("ADVB", "in one's spare time"),
    "друг друга": ("NPRO", "each other"),
    "друг с другом": ("NPRO", "with each other"),
    "к сожалению": ("ADVB", "unfortunately"),
    "может быть": ("ADVB", "maybe"),
    "по телевизору": ("ADVB", "on television"),
    "с удовольствием": ("ADVB", "gladly"),
}


def _fixed_reading(db, lemma, pos, dst):
    decision = _FIXED_READINGS.get(lemma)
    if not decision or decision[0] != pos:
        return False
    meanings = [gloss(m) for m, in db.execute(
        "SELECT meaning FROM senses WHERE lexeme_id=? AND active=1", (dst,)
    )]
    return meanings == [decision[1]]


def proposals(db, words, removed, scope=None, *, review=False):
    """Pair a generic expression with its sole classified twin, never two POS readings."""
    if not book_refs.has_table(db, "lexical_links"):
        return {}
    grouped = defaultdict(list)
    for wid, word in words.items():
        if " " in word["lemma"]:
            grouped[word["lemma"]].append(wid)
    occupied = {
        i
        for pair in db.execute("SELECT source_id,target_id FROM lexical_links")
        for i in pair
    }
    excluded = occupied | removed | set(book_refs.name_kinds(db))
    result = {}
    for lemma, ids in grouped.items():
        if len(ids) != 2 or excluded.intersection(ids):
            continue
        if scope is not None and not scope.intersection(ids):
            continue
        src, dst = sorted(ids, key=lambda i: words[i]["pos"] != "OTHER")
        if (
            words[src]["pos"] != "OTHER"
            or words[dst]["pos"] == "OTHER"
            or words[src]["human_status"] not in {"unreviewed", "followup"}
            or any(
                words[i]["entry_type"] != "expression"
                or repair.suppressed(db, lemma, words[i]["pos"])
                for i in ids
            )
            or db.execute(
                "SELECT 1 FROM lexemes WHERE id=? AND notes!=''", (src,)
            ).fetchone()
        ):
            continue
        if _matching_senses(
            db, src, dst, review=review or _fixed_reading(db, lemma, words[dst]["pos"], dst)
        ):
            result[src] = dst
    return result


def classified_owner(db, lemma, senses, existing, links, removed):
    """Never redirect a new passage on the strength of one overlapping translation."""
    incoming = {gloss(s["meaning"]) for s in senses}
    if not incoming or "" in incoming or (existing and existing["id"] not in links):
        return existing
    rows = list(
        db.execute(
            """SELECT id,entry_type,pos FROM lexemes WHERE lemma=? AND pos!='OTHER'
           AND entry_type='expression' AND human_status!='hidden'""",
            (lemma,),
        )
    )
    if len(rows) != 1:
        return existing
    row = rows[0]
    wid = row["id"]
    if (
        wid in removed
        or repair.suppressed(db, lemma, row["pos"])
        or (existing and links[existing["id"]] != wid)
    ):
        return existing
    known = {
        gloss(text)
        for text, in db.execute(
            "SELECT meaning FROM senses WHERE lexeme_id=? AND active=1", (wid,)
        )
    }
    return row if incoming <= known else existing
