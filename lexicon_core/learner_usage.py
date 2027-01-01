"""Display-only learner metadata; no writes to lexical identities or relations."""

from collections import defaultdict

# Conventional initialisms missing from some legacy word lists. Never classify
# an arbitrary all-capital token by typography alone.
INITIALISMS = frozenset({"яоо"})
ROUTES = (
    "government",
    "frames",
    "verbs",
    "nominals",
    "collocations",
    "terms",
    "expressions",
)


def entry_type(lemma, pos, stored):
    if stored == "word" and pos == "NOUN" and lemma.casefold() in INITIALISMS:
        return "abbreviation"
    return stored


def phrase_key(text):
    # Only cosmetic differences are safe. Keep word order, hyphens and е/ё.
    return " ".join(text.casefold().replace("\u0301", "").split()).strip(" .!?…")


def pattern_items(card, block):
    routes = card.get("routes", {})
    items = []
    for i in block["uses"]:
        for j, text in enumerate(card["senses"][i - 1]["patterns"], 1):
            key = f"{i}.{j}"
            if key in routes:
                items.append(dict(text=text, kind=routes[key], use=i))
    return items


def link_expressions(db, readings):
    """Resolve only visible unambiguous entries. Never trust a model-supplied ID.

    Resolve at read time so an expression added or hidden later takes effect
    immediately. Each verified component gets the same expression destination.
    """
    if not readings:
        return
    targets = defaultdict(list)
    members = defaultdict(set)
    slots = ",".join("?" for _ in readings)
    for eid, name, wid in db.execute(
        f"""SELECT e.id,e.lemma,c.word_id FROM lexemes e
            LEFT JOIN expression_components c ON c.expression_id=e.id
              AND c.word_id IN ({slots})
            WHERE e.entry_type='expression' AND e.human_status!='hidden'""",
        tuple(readings),
    ):
        key = phrase_key(name)
        if eid not in targets[key]:
            targets[key].append(eid)
        if wid is not None:
            members[wid].add(eid)
    # An inflected phrase can also have its own verified expression
    # witness. Never infer a destination from a shared root alone.
    variants = defaultdict(set)
    for eid, surface in db.execute(
        f"""SELECT DISTINCT p.lexeme_id,p.surface FROM expression_components c
            JOIN lexeme_pages p ON p.lexeme_id=c.expression_id
            WHERE c.word_id IN ({slots})""",
        tuple(readings),
    ):
        variants[phrase_key(surface)].add(eid)
    # Explicit editor metadata takes precedence over the model, including
    # when an expansion was corrected after the release was published.
    saved = {}
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='lexeme_metadata'"
    ).fetchone():
        saved = dict(
            db.execute(
                f"SELECT lexeme_id,expansion FROM lexeme_metadata WHERE lexeme_id IN ({slots}) AND trim(expansion)!=''",
                tuple(readings),
            )
        )
    for wid, groups in readings.items():
        for g in groups:
            for item in g.get("items", []):
                if item["kind"] not in ("terms", "expressions", "collocations"):
                    continue
                item.pop("target", None)
                key = phrase_key(item["text"])
                ids = variants[key].union(targets.get(key, []))
                matches = [i for i in ids if i in members[wid]]
                if len(matches) == 1:
                    item["target"] = matches[0]
            info = g.get("abbreviation")
            if info is not None and wid in saved:
                if info.get("expansion") and phrase_key(saved[wid]) != phrase_key(
                    info["expansion"]
                ):
                    info.clear()
                info["expansion"] = saved[wid]
            if info and info.get("expansion"):
                info.pop("target", None)
                ids = targets.get(phrase_key(info["expansion"]), [])
                if len(ids) == 1 and ids[0] != wid:
                    info["target"] = ids[0]
