"""Collect lexical decisions and exact OCR context without sending private notes."""

import json
import re
from collections import defaultdict

from lexicon_core import book_refs, repair, russian_text
from lexicon_core.reference_review import normalize
from . import context_meanings as cm, morphology_references as mr

HINTS = {"Geox", "Name", "Surn", "Patr", "Orgn"}
PLACE = re.compile(
    r"\b(?:geographic\w*|toponym|city|town|village|country|place name|river)\b", re.I
)
NAME = re.compile(
    r"\b(?:name|surname|title|shop|organization|brand|patronymic)\b", re.I
)


def manual(row):
    return row["model"].casefold() in {"manual", "human"} or bool(
        re.search(r"(?im)^(?:manual exclude\b|manually reviewed on VPS)", row["reason"])
    )


def _saved(db, directory, ids, tolerate_stale=False):
    """Reuse only the exact current revision of earlier meaning proposals."""
    manifest = directory / "manifest.json"
    if not manifest.exists() or not ids:
        return {}
    model = json.loads(manifest.read_text())["model"]
    saved = {}
    for wid, item in cm._candidates(db, ids).items():
        try:
            value = cm._read(directory, item, model)
        except ValueError:
            if not tolerate_stale:
                raise
            continue
        if value:
            saved[wid] = value
    return saved


def _rejects(db, words):
    for row in repair.rows(
        db, "SELECT * FROM reviews WHERE status='excluded' ORDER BY id"
    ):
        if manual(row):
            yield f"ocr-{row['id']}", {
                "source": "manual exclusion",
                "lemma": row["surface"],
                "book_id": row["book_id"],
                "analyses": [
                    [a.get("lemma"), a.get("pos")]
                    for a in json.loads(row["analyses_json"])
                    if isinstance(a, dict)
                ],
                "guard": repair.fingerprint(row),
            }
    for row in repair.rows(
        db,
        """SELECT id,subject,actor,snapshot FROM _rx_recovery
                WHERE subject IN ('lexemes','senses') AND status='available'
                AND (actor!='migration' OR reason='Previously hidden entry') ORDER BY id""",
    ):
        if row["actor"] == "quality-audit":
            continue
        snapshot = json.loads(row["snapshot"])
        record = snapshot[row["subject"]][0]["values"]
        word = record if row["subject"] == "lexemes" else words.get(record["lexeme_id"])
        if word:
            yield f"undo-{row['id']}", {
                "source": (
                    "legacy removal"
                    if row["actor"] == "migration"
                    else "manual removal"
                ),
                "lemma": word["lemma"],
                "pos": word["pos"],
                "entry_type": word["entry_type"],
                "original_forms": sorted(
                    {
                        r["values"][field]
                        for table, field in (
                            ("lexeme_book_refs", "surface"),
                            ("lexeme_pages", "surface"),
                            ("lexeme_forms", "form"),
                        )
                        for r in snapshot.get(table, [])
                        if r["values"].get(field)
                    }
                ),
                "removed_meanings": [
                    r["values"]["meaning"] for r in snapshot.get("senses", [])
                ],
                "guard": repair.fingerprint(row),
            }
    for wid, pid, surface in db.execute(
        """SELECT lexeme_id,page_id,surface FROM book_reference_review WHERE status='rejected'
        UNION SELECT lexeme_id,page_id,surface FROM lexeme_book_checks WHERE model LIKE 'human%' AND decision='rejected'
        UNION SELECT lexeme_id,page_id,surface FROM lexeme_book_prior WHERE (model LIKE 'human%' OR model='manual') AND blocks=1
        ORDER BY 1,2,3"""
    ):
        yield f"reference-{wid}-{pid}-{repair.fingerprint(surface)[:12]}", {
            "source": "rejected reference",
            "lemma": words[wid]["lemma"],
            "pos": words[wid]["pos"],
            "surface": surface,
            "meanings": words[wid].get("meanings", []),
            "page_id": pid,
            "id": wid,
        }


def collect(db, root, scope, selected, *, tolerate_stale=False):
    if not book_refs.has_table(db, "lexeme_names"):
        raise ValueError("Run the core lexicon upgrade first")
    morph = russian_text.analyzer()
    if not morph:
        raise ValueError("Install the processing morphology dependencies")
    words = {}
    by_form = defaultdict(set)
    for row in repair.rows(
        db,
        """SELECT id,lemma,pos,entry_type,human_status,notes
            FROM lexemes WHERE human_status!='hidden' ORDER BY id""",
    ):
        wid = row["id"]
        row["guard"] = repair.fingerprint(row)
        row["has_notes"] = bool(row.pop("notes"))
        words[wid] = row
        by_form[normalize(row["lemma"])].add(wid)
    saved_forms = defaultdict(set)
    for wid, lemma, pos, form in (
        db.execute(
            "SELECT lexeme_id,lemma_at_generation,pos_at_generation,form FROM lexeme_forms"
        )
        if mr.paradigms.installed(db)
        else ()
    ):
        if wid in words and (lemma, pos) == (words[wid]["lemma"], words[wid]["pos"]):
            by_form[normalize(form)].add(wid)
            saved_forms[wid].add(form)
    for wid, meaning, active in db.execute(
        "SELECT lexeme_id,meaning,active FROM senses ORDER BY id"
    ):
        if wid in words:
            words[wid].setdefault("meanings" if active else "inactive", []).append(
                meaning
            )
    for wid in cm.removed_sense_ids(db):
        if wid in words:
            words[wid]["removed_sense"] = True
    for wid, kind in db.execute(
        """SELECT l.id,n.kind FROM lexemes l JOIN lexeme_names n ON l.id=n.lexeme_id
            AND (l.lemma,l.pos,l.entry_type)=(n.lemma,n.pos,n.entry_type)"""
    ):
        if wid in words:
            words[wid]["kind"] = kind
    for wid, bid in db.execute(
        """SELECT DISTINCT o.lexeme_id,p.book_id FROM lexeme_book_occurrences o
            JOIN pages p ON p.id=o.page_id ORDER BY 1,2"""
    ):
        if wid in words:
            words[wid].setdefault("books", []).append(bid)
    for wid, phrase in db.execute(
        """SELECT DISTINCT c.word_id,l.lemma FROM expression_components c
             JOIN lexemes l ON l.id=c.expression_id ORDER BY 1,2"""
    ):
        if wid in words:
            words[wid].setdefault("components_of", []).append(phrase)
    prior = defaultdict(list)
    for wid, pid, reason, actor in db.execute(
        """SELECT lexeme_id,page_id,reason,model FROM lexeme_book_prior WHERE blocks=1
             UNION SELECT lexeme_id,page_id,reason,model FROM lexeme_book_checks WHERE decision!='present' ORDER BY 1,2,3,4"""
    ):
        if actor.startswith(("human", "manual")):
            reason = "Human objection"
        prior[wid].append((pid, reason[:320]))
    cases = {}
    if scope == "rejects":
        cases.update(_rejects(db, words))
        admitted_places = []
        for wid, w in words.items():
            if (
                w["pos"] != "NOUN"
                or not w.get("books")
                or w.get("kind") in {"organization", "person"}
            ):
                continue
            if w.get("kind") == "geography" or any(
                p.is_known and p.normal_form == w["lemma"] and "Geox" in p.tag.grammemes
                for p in morph.parse(w["lemma"])
            ):
                admitted_places.append(
                    [wid, w["lemma"], w.get("meanings", [])[:2], w["books"]]
                )
                if len(admitted_places) == 6:
                    break
        for case in cases.values():
            parses = morph.parse(case["lemma"])
            case["hints"] = sorted(
                {tag for p in parses if p.is_known for tag in p.tag.grammemes & HINTS}
            )
            if "Geox" in case["hints"]:
                case["comparable_place_candidates"] = admitted_places
    else:
        gaps = {
            r[0]
            for r in db.execute("SELECT DISTINCT lexeme_id FROM lexeme_book_refs")
            if r[0] in words
            and not any(k in words[r[0]] for k in ("meanings", "inactive", "books"))
        }
        saved = _saved(db, root / "context-meanings", gaps, tolerate_stale)
        for wid, w in words.items():
            if scope != "usage" and (
                w.get("kind") or w["entry_type"] == "abbreviation"
            ):
                continue
            tags = set()
            if w["entry_type"] == "word":
                for parse in morph.parse(w["lemma"]):
                    if parse.is_known and normalize(parse.normal_form) == normalize(
                        w["lemma"]
                    ):
                        tags.update(parse.tag.grammemes & HINTS)
            reasons = " ".join(r for _, r in prior[wid])
            geo = "Geox" in tags or PLACE.search(reasons)
            suspects = (
                geo
                or tags
                or NAME.search(reasons)
                or w["pos"] in {"PRTF", "PRTS", "GRND", "OTHER"}
            )
            if scope == "geography" and not geo:
                continue
            old = saved.get(wid)
            if (
                scope != "usage"
                and not suspects
                and f"entry-{wid}" not in selected
                and (
                    (wid not in gaps and w.get("meanings"))
                    or (
                        old
                        and old["decision"] == "supported"
                        and all(
                            s["meaning"].lower() != "the" and ";" not in s["meaning"]
                            for s in old["senses"]
                        )
                    )
                )
            ):
                continue
            case = {**w, "source": "entry", "hints": sorted(tags)}
            if old:
                case["earlier_review"] = old
            cases[f"entry-{wid}"] = case
        for row in (
            ()
            if scope == "usage"
            else repair.rows(
                db, "SELECT * FROM reviews WHERE status='excluded' ORDER BY id"
            )
        ):
            if manual(row) or not row["model"].strip():
                continue
            options = sorted(
                {
                    p.normal_form
                    for p in morph.parse(row["surface"])
                    if p.is_known and "Geox" in p.tag.grammemes and p.tag.POS == "NOUN"
                }
            )
            if (
                len(options) == 1
                and not by_form.get(options[0])
                and not repair.suppressed(db, options[0], "NOUN")
            ):
                cases[f"place-{row['id']}"] = {
                    "source": "AI excluded place candidate",
                    "lemma": options[0],
                    "pos": "NOUN",
                    "entry_type": "word",
                    "surface": row["surface"],
                    "book_id": row["book_id"],
                    "guard": repair.fingerprint(row),
                }
    if selected:
        cases = {k: v for k, v in cases.items() if k in selected}
        if selected - set(cases):
            raise ValueError(
                "Unknown or no longer eligible case: "
                + ", ".join(sorted(selected - set(cases)))
            )
    if not cases:
        return {}
    searchable = {
        k: dict(v, pos=v.get("pos", ""), entry_type=v.get("entry_type", "word"))
        for k, v in cases.items()
    }
    index, _, _ = mr.form_index(db, searchable, morph)
    for key, c in cases.items():
        c.update(case=key, passages=[])
        lemma = normalize(c["lemma"])
        if c.get("surface") or c["source"] == "manual exclusion":
            forms = [c.get("surface", lemma)]
        else:
            forms = {
                f.word
                for p in morph.parse(lemma)
                if p.is_known and p.normal_form == lemma and p.tag.grammemes & HINTS
                for f in p.lexeme
            }
            forms.update(saved_forms[c.get("id")])
            forms.update(c.pop("original_forms", []))
        for form in forms:
            parts = tuple(mr.key(normalize(form)).split())
            if parts:
                index[parts[0]][parts].setdefault(key, {})[normalize(form)] = "analysis"
    phrases = (
        mr.reference_inference.Phrases(searchable, morph) if scope == "usage" else None
    )
    for pid, bid, printed, text in db.execute(
        "SELECT id,book_id,printed_page,markdown FROM pages ORDER BY id"
    ):
        hits = mr.matches(text, index, {}, phrases)
        for (key, surface), spans in hits.items():
            c = cases[key]
            if c.get("book_id", bid) != bid or c.get("page_id", pid) != pid:
                continue
            if (
                "surface" in c or c["source"] == "manual exclusion"
            ) and surface != normalize(c.get("surface", c["lemma"])):
                continue
            for (a, b), origin in spans.items():
                raw = mr.passage(text, a, b)
                if raw:
                    c["passages"].append(
                        dict(
                            page_id=pid,
                            book_id=bid,
                            printed_page=printed,
                            surface=surface,
                            match=origin,
                            raw=raw,
                            capital=text[a].isupper(),
                        )
                    )
    for c in cases.values():
        wid = c.get("id")
        history = prior[wid]
        c["prior"] = list(dict.fromkeys(r for _, r in history))[:6]
        page_ids = {p["page_id"] for p in c["passages"]}
        c["human_objection"] = any(
            pid in page_ids and reason == "Human objection" for pid, reason in history
        )
        c["guard"] = repair.fingerprint([c.get("guard"), history, c["passages"]])
        related = set(by_form[normalize(c["lemma"])])
        if scope == "rejects":
            for parse in morph.parse(c["lemma"]):
                if parse.is_known:
                    related.update(by_form[normalize(parse.normal_form)])
        for p in c["passages"]:
            related.update(by_form[p["surface"]])
        for lemma, _ in c.get("analyses", []):
            if lemma:
                related.update(by_form[normalize(lemma)])
        c["alternatives"] = [
            {
                k: w[k]
                for k in ("id", "lemma", "pos", "meanings", "books", "kind")
                if k in w
            }
            for w in (words[i] for i in sorted(related - {wid})[:12])
        ]
        c["total_hits"] = len(c["passages"])
        # Preserve every hit in the revision. Never conclude name-only on a sample.
        c["passages"].sort(
            key=lambda p: (not p["capital"], p["match"] == "е/ё variant", p["page_id"])
        )
        # Mix books and capitalization patterns for high-frequency homographs.
        seen = set()
        first, other = [], []
        for p in c["passages"]:
            group = (p["book_id"], p["surface"], p["capital"])
            (other if group in seen else first).append(p)
            seen.add(group)
        if scope == "usage":
            # Keep the standard slice intact so older checkpoints still match.
            c["_all"] = first + other
        c["passages"] = (first + other)[:16]
    return cases
