"""One OCR token cannot independently prove two grammatical homographs."""

from collections import defaultdict

from lexicon_core import book_refs, word_usage
from . import place_glosses


def tokens(text):
    return tuple(t.replace("ё", "е") for t in book_refs.surface_tokens(text))


def collisions(claims, pages):
    """Yield only singleton collisions. Repeated uses may have distinct roles."""
    owners = defaultdict(set)
    for wid, pid, surface, lemma in claims:
        owners[pid, lemma, tokens(surface)].add(wid)
    cache = {}
    for (pid, lemma, target), ids in owners.items():
        if len(ids) < 2 or not target:
            continue
        if pid not in cache:
            cache[pid] = tokens(pages[pid])
        page = cache[pid]
        if sum(page[i : i + len(target)] == target for i in range(len(page))) == 1:
            yield pid, lemma, target, ids


def hold_competing_claims(units, current):
    """Review the entire incoming batch together without rewriting checkpoints."""
    proposed = []
    pages = {}
    for unit in units:
        i, r = unit["input"], unit["result"]
        if not i.get("word"):
            continue
        if not (
            r["decision"] == "keep"
            and r["confidence"] == "high"
            or isinstance(r.get("membership"), dict)
            and r["membership"].get("decision") == "present"
            and r["membership"].get("confidence") == "high"
        ):
            continue
        link = i["link"]
        pages[link["page_id"]] = current[i["key"]]["page"]
        proposed.append(
            (link["lexeme_id"], link["page_id"], link["surface"], i["word"]["lemma"])
        )
    held = {
        (wid, pid, target)
        for pid, _, target, ids in collisions(proposed, pages)
        for wid in ids
    }
    if held:
        for unit in units:
            link = unit["input"]["link"]
            if (link["lexeme_id"], link["page_id"], tokens(link["surface"])) in held:
                unit["result"] = dict(
                    decision="uncertain",
                    confidence="high",
                    excerpt="",
                    reason="A single occurrence was credited to competing grammatical readings.",
                )


def validate_additions(db, changes):
    """Recheck older prepared workspaces at both preview and commit time."""

    def additions(name):
        columns, added = changes.get(name, ([], {}))
        for row in added.values():
            yield dict(zip(columns, row))

    if not any(
        changes.get(k, (None, {}))[1]
        for k in (
            "senses",
            "expression_components",
            "lexeme_pages",
            "lexeme_book_checks",
            "patterns",
            "examples",
        )
    ):
        return
    words = {
        wid: (lemma, pos)
        for wid, lemma, pos in db.execute("SELECT id,lemma,pos FROM lexemes")
    }

    entry_types = dict(db.execute("SELECT id,entry_type FROM lexemes")) if changes.get("senses", (None, {}))[1] else {}
    for sense in additions("senses"):
        wid = sense["lexeme_id"]
        lemma, pos = words[wid]
        if pos == "NOUN":
            typ = entry_types[wid]
            if place_glosses.facility_gloss(dict(lemma=lemma, pos=pos, entry_type=typ), sense["meaning"]):
                raise ValueError(f"Review facility gloss for {wid} {lemma} before promotion")

    def check(wid, surface):
        lemma, pos = words[wid]
        if surface and not word_usage.compatible(lemma, pos, surface):
            raise ValueError(
                f"Conflicting import surface {surface!r} for {wid} {lemma} ({pos})"
            )

    for c in additions("expression_components"):
        lemma, pos = words[c["word_id"]]
        if not word_usage.comparative_component(
            lemma, pos, c["surface"], words[c["expression_id"]][0], c["position"]
        ):
            check(c["word_id"], c["surface"])
    pages = {}
    claims = []
    for table in ("lexeme_pages", "lexeme_book_checks"):
        for r in additions(table):
            if r.get("decision", "present") != "present":
                continue
            wid, pid, surface = r["lexeme_id"], r["page_id"], r["surface"]
            check(wid, surface)
            if pid not in pages:
                pages[pid] = db.execute(
                    "SELECT markdown FROM pages WHERE id=?", (pid,)
                ).fetchone()[0]
            lemma, pos = words[wid]
            quote = r.get("proof", r.get("context", ""))
            if (
                not book_refs.contains_surface(tokens(pages[pid]), tokens(surface))
                or not book_refs.contains_surface(tokens(quote), tokens(surface))
                or book_refs.clipped_surface(pages[pid], quote, surface)
                or (pos == "NOUN" and book_refs.plant_namesake(surface, quote, pages[pid]))
                or word_usage.context_conflict(lemma, pos, quote, page=pages[pid])
            ):
                raise ValueError(
                    f"Unsupported import citation for {wid} {lemma} on page {pid}"
                )
            if table == "lexeme_book_checks":
                book_refs.exact_proof(pages[pid], surface, quote)
            claims.append((wid, pid, surface, lemma))
    if claims:
        # Also check an incoming link against the other homograph already
        # credited on this page. Existing rows alone never block promotion.
        incoming = {(pid, lemma, tokens(form)) for _, pid, form, lemma in claims}
        source = book_refs.occurrence_table(db)
        for wid, pid, form in db.execute(
            f"SELECT lexeme_id,page_id,surface FROM {source}"
        ):
            if pid in pages and (pid, words[wid][0], tokens(form)) in incoming:
                claims.append((wid, pid, form, words[wid][0]))
    for pid, lemma, _, ids in collisions(claims, pages):
        raise ValueError(
            f"One occurrence of {lemma} on page {pid} assigned to {sorted(ids)}"
        )

    alternatives = defaultdict(set)
    for lemma, pos in words.values():
        alternatives[lemma].add(pos)
    owners = dict(db.execute("SELECT id,lexeme_id FROM senses"))
    for table, col in (("patterns", "pattern"), ("examples", "russian")):
        for r in additions(table):
            if not r["active"]:
                continue
            wid = owners[r["sense_id"]]
            lemma, pos = words[wid]
            if (
                word_usage.sibling_evidence(
                    lemma, pos, alternatives[lemma] - {pos}, r[col]
                )
                or table == "patterns"
                and pos == "ADVB"
                and word_usage.quantity_pattern(lemma, [r[col]])
                or table == "examples"
                and word_usage.context_conflict(lemma, pos, r[col], english=r.get("english"))
            ):
                raise ValueError(
                    f"Conflicting import {table} record {r['id']} for {wid} {lemma}"
                )
