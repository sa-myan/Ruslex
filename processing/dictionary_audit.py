"""Cross-check every current lexical identity against independent local evidence."""

import json
import re
from collections import Counter, defaultdict

from lexicon_core import (
    book_gaps,
    lexical,
    repair,
    russian_text,
    book_refs,
    word_usage as usage,
)
from . import (
    adverb_repair,
    book_attribution,
    citation_repair,
    expression_identity,
    context_meanings,
    paradigms,
    place_glosses,
    quantity_repair,
)
from .occurrence_guard import tokens as _tokens
from .pronunciations import _backup, _check
from .storage import read_database, write_database


def _links(db):
    return {
        tuple(r)
        for r in db.execute(
            "SELECT lexeme_id,page_id,surface FROM lexeme_book_occurrences"
        )
    }


def _protected(db):
    # A positive editor decision can coexist with a machine witness. Treat the
    # entire key as protected, even for older approvals shadowed by examples.
    return {tuple(r) for r in db.execute("""
        SELECT lexeme_id,page_id,surface FROM lexeme_book_checks
          WHERE decision='present' AND (lower(model) LIKE 'human%'
          OR lower(model) LIKE 'manual%' OR lower(model) LIKE 'editor%')
        UNION SELECT lexeme_id,page_id,surface FROM _rx_evidence
          WHERE decision='human_keep' OR lower(model) LIKE 'human%'
        UNION SELECT lexeme_id,page_id,surface FROM book_reference_review
          WHERE status='approved'
        UNION SELECT lexeme_id,page_id,surface FROM _rx_book_attestations
          WHERE method IN ('editor','geography')""")}


def _clear_mismatch(word, surface):
    # Do not remove a quotation on the strength of a missing parse, an OCR
    # anomaly, different word order, or a disputed grammatical classification.
    token = usage.key(surface)
    if not usage.WORD.fullmatch(token):
        comparative = usage.COMPARATIVES.get(word["lemma"])
        return (
            word["pos"] == "ADVB"
            and comparative is not None
            and token == "не " + comparative
        )
    pos = usage.POS.get(word["pos"], word["pos"])
    parsed = usage.readings(token)
    return bool(parsed) and (
        any(p == pos for _, p in parsed)
        or pos == "ADVB"
        and all(p == "COMP" for _, p in parsed)
        or usage.sibling_evidence(word["lemma"], pos, [tag for _, tag in parsed], token)
    )


def _embedded_only(surface, page, context):
    """Old tokenizers extracted bits of по-русски and even endings of words.
    Hold broken lines, spaced compounds and unclear OCR for inspection."""
    form = usage.key(surface)
    if not context or not re.fullmatch("[а-я]+", form):
        return False
    text = usage.spelling(page).replace("ё", "е")
    excerpt = usage.key(context)
    boundary = rf"(?<![а-яёa-z0-9-]){re.escape(form)}(?![а-яёa-z0-9-])"
    if any(form not in s or re.search(boundary, s) for s in (text, excerpt)):
        return False
    # An underscore can join words in a pronunciation group. A line break
    # or discretionary hyphen can also stand inside a real spelling.
    if re.search(r"-\s|\s-|[а-я]_[а-я]", excerpt):
        return False
    return not re.search(boundary, re.sub(r"-\s+", "", text))


class Audit:
    def __init__(self, db):
        self.db = db
        self.words = lexical.entries(db)
        self.groups = defaultdict(list)
        for wid, word in self.words.items():
            self.groups[word["lemma"]].append(wid)
        self.links = _links(db)
        self.exclusion, self.gaps = book_gaps.exclusion_snapshot(db)
        self.unlinked = set(self.gaps)
        self.protected = _protected(db)
        groups = expression_identity.proposals(
            db, self.words, context_meanings.removed_sense_ids(db)
        )
        self.aliases = expression_identity.aliases(db, self.words) | groups
        self.destinations = citation_repair.Destinations(
            db, self.words, self.links, self.aliases
        )
        self.replacement_search = {}
        self.bound_citations = []
        self.excluded_forms = []
        self.actions = [
            dict(
                action="group_expression",
                source=src,
                target=dst,
                lemma=self.words[src]["lemma"],
            )
            for src, dst in sorted(groups.items())
        ]
        self.held = []
        self.scanned = Counter(
            forms=0,
            components=0,
            patterns=0,
            examples=0,
            entries=len(self.words),
            references=len(self.links),
            homograph_groups=sum(len(g) > 1 for g in self.groups.values()),
        )

    def issue(self, wid, reason, **values):
        w = self.words[wid]
        self.held.append(
            dict(entry_id=wid, lemma=w["lemma"], pos=w["pos"], reason=reason, **values)
        )

    def components(self):
        for cid, eid, wid, position, surface, notes in self.db.execute("""
            SELECT id,expression_id,word_id,position,surface,notes
            FROM expression_components ORDER BY id"""):
            if wid not in self.words or eid not in self.words:
                continue
            self.scanned["components"] += 1
            word, expr = self.words[wid], self.words[eid]
            if not surface or usage.compatible(word["lemma"], word["pos"], surface):
                continue
            if expr["entry_type"] == "expression" and usage.comparative_component(
                word["lemma"], word["pos"], surface, expr["lemma"], position
            ):
                self.scanned["comparative_components"] += 1
                continue
            token = usage.spelling(surface)
            parts = usage.spelling(expr["lemma"]).split()
            targets = self.groups.get(token, [])
            data = dict(
                id=cid, expression=expr["lemma"], expression_id=eid, surface=surface
            )
            if (
                len(targets) == 1
                and self.words[targets[0]]["entry_type"] == "word"
                and self.words[targets[0]]["pos"] == word["pos"]
                and not notes
                and expr["entry_type"] == "expression"
                and 0 < position <= len(parts)
                and parts[position - 1] == token
                and usage.readings(token) == {(usage.key(token), word["pos"])}
            ):
                self.actions.append(
                    dict(action="component", source=wid, target=targets[0], **data)
                )
            else:
                self.issue(wid, "component_mismatch", **data)

    def _check_dependencies(self, move, dependent):
        # Include even held passages in the short report. No additional
        # database inspection should be required to see what blocked a move.
        for key in dependent:
            for quote, reason in self.db.execute(
                """SELECT DISTINCT c.proof,c.reason FROM lexeme_book_checks c
                JOIN pages p ON p.id=c.page_id
                WHERE c.lexeme_id=? AND c.page_id=? AND c.surface=?
                AND c.decision='present' AND c.page_text=p.markdown
                AND c.meanings=(SELECT json_group_array(json_array(id,meaning,description))
                    FROM (SELECT id,meaning,description FROM senses WHERE lexeme_id=c.lexeme_id
                    AND active=1 ORDER BY id))""",
                key,
            ):
                self.bound_citations.append(
                    dict(
                        entry_id=key[0],
                        page_id=key[1],
                        surface=key[2],
                        result="held",
                        excerpt=quote,
                        reason=reason,
                    )
                )
        if not self.db.execute(
            "SELECT 1 FROM senses WHERE lexeme_id=? AND id!=? AND active=1 AND trim(meaning)!=''",
            (move["source"], move["sense_id"]),
        ).fetchone():
            return None
        planned = []
        occupied = set(self.destinations.reserved)
        for key in dependent:
            if key in self.protected:
                return None
            resolution = citation_repair.recheck_quantity(
                self.db, move, key, self.destinations, occupied
            )
            if not resolution:
                return None
            if "proof" in resolution:
                occupied.add((resolution["proof"]["lexeme_id"], key[1]))
            planned.append(resolution)
        return planned

    def senses(self):
        moves = set()
        retired = {
            (r["entry_id"], r["page_id"], r["surface"])
            for r in self.actions
            if r["action"] == "retire_reference"
        }
        for lemma in sorted(usage.QUANTITY):
            for wid in self.groups.get(lemma, []):
                if (
                    self.words[wid]["pos"] != "ADVB"
                    or self.words[wid]["entry_type"] != "word"
                ):
                    continue
                plan = adverb_repair._plan(
                    self.db, lemma, retiring=retired, recheck=self._check_dependencies
                )
                move = plan["move_sense"]
                if move and all(
                    (r["entry_id"], r["page_id"], r["surface"]) in retired
                    for r in plan["retire_references"]
                ):
                    moves.add(move["sense_id"])
                    self.actions.append(dict(action="sense", **move))
                elif move:
                    self.issue(
                        wid, "protected_sense_reference", sense_id=move["sense_id"]
                    )
                for reason in plan["held"]:
                    if not reason.startswith("Check component"):
                        self.issue(wid, "quantity_sense", detail=reason)
        active = {}
        linked = {wid for wid, _, _ in self.links}
        glosses = defaultdict(set)
        for sid, wid, meaning in self.db.execute(
            "SELECT id,lexeme_id,meaning FROM senses WHERE active=1 ORDER BY id"
        ):
            if wid not in self.words:
                continue
            active[sid] = wid
            word = self.words[wid]
            if place_glosses.facility_gloss(word, meaning):
                change = place_glosses.plan(self.db, word, sid, meaning, wid in linked)
                if change:
                    self.actions.append(change)
                else:
                    self.issue(wid, "facility_gloss", sense_id=sid, detail=meaning)
            if meaning.strip():
                glosses[
                    self.words[wid]["lemma"], " ".join(meaning.casefold().split())
                ].add(wid)
        with_gloss = {wid for owners in glosses.values() for wid in owners}
        receiving = {a["target"] for a in self.actions if a["action"] == "sense"}
        for ids in self.groups.values():
            if len(ids) > 1 and with_gloss.intersection(ids):
                for wid in ids:
                    if wid in linked and wid not in with_gloss and wid not in receiving:
                        self.issue(wid, "homograph_without_gloss", entries=ids)
        self.scanned["senses"] = len(active)
        for (_, meaning), owners in glosses.items():
            owners = {self.aliases.get(i, i) for i in owners}
            if len(owners) > 1:
                self.issue(
                    min(owners), "shared_gloss", entries=sorted(owners), meaning=meaning
                )
        for table, col in (("patterns", "pattern"), ("examples", "russian")):
            translation = "english" if table == "examples" else "NULL"
            for rid, sid, text, english in self.db.execute(
                f"SELECT id,sense_id,{col},{translation} FROM {table} WHERE active=1 ORDER BY id"
            ):
                if sid not in active:
                    continue
                self.scanned[table] += 1
                if sid in moves:
                    continue
                wid = active[sid]
                w = self.words[wid]
                others = [
                    self.words[i]["pos"] for i in self.groups[w["lemma"]] if i != wid
                ]
                conflict = table == "examples" and usage.context_conflict(
                    w["lemma"], w["pos"], text, english=english
                )
                if conflict or usage.sibling_evidence(
                    w["lemma"], w["pos"], others, text
                ):
                    if (
                        conflict
                        and w["lemma"] == "сколько"
                        and w["pos"] in {"NUMR", "ADVB"}
                    ):
                        action = quantity_repair.question_example(
                            self.db, sid, rid, w["pos"]
                        )
                        if action:
                            self.actions.append(action)
                            continue
                    self.issue(
                        wid,
                        "sense_grammar",
                        sense_id=sid,
                        record=table,
                        id=rid,
                        text=text[:160],
                    )

    def forms(self):
        if not paradigms.installed(self.db):
            return
        for wid, lemma, pos, form in self.db.execute(
            """SELECT DISTINCT f.lexeme_id,l.lemma,l.pos,f.form
            FROM lexeme_forms f JOIN lexemes l ON l.id=f.lexeme_id
            WHERE (l.lemma,l.pos)=(f.lemma_at_generation,f.pos_at_generation)"""
        ):
            if wid in self.words:
                self.scanned["forms"] += 1
                if not usage.compatible(lemma, pos, form):
                    if pos == "NUMR" and lemma in usage.QUANTITY:
                        self.excluded_forms.append(
                            dict(entry_id=wid, lemma=lemma, surface=form)
                        )
                    else:
                        self.issue(wid, "paradigm_mismatch", surface=form)

    def _reassign(self, key, data, page, reason, count, context=None):
        if key in self.protected:
            return False
        if not count or (count > 1 and not context):
            return False
        wid = key[0]
        dest = self.destinations.find(
            wid, data, page, reason, repeated_quote=context if count > 1 else None
        )
        if not dest and reason == "different_expression":
            dest = self.destinations.independent_expression(
                self.db, wid, data, page, context
            )
        if not dest:
            return False
        self.actions.append(
            dict(
                action="retire_reference",
                entry_id=wid,
                lemma=self.words[wid]["lemma"],
                reason=reason,
                **dest,
                **data,
            )
        )
        return True

    def references(self):
        by_page = defaultdict(list)
        for wid, pid, surface in sorted(self.links):
            if wid in self.words:
                by_page[pid].append((wid, surface))
        contexts = {
            (w, p, s): text
            for w, p, s, text in self.db.execute(
                "SELECT lexeme_id,page_id,surface,context FROM lexeme_pages"
            )
        }
        examples = set(contexts)
        competing = set()
        parse = book_attribution._readings(russian_text.analyzer())
        # Re-key only an isolated, unreviewed example. Never overwrite another
        # judgment, attestation or hidden evidence on the same page.
        reviewed_pages = {(w, p) for w, p in self.db.execute("""
            SELECT lexeme_id,page_id FROM lexeme_book_checks
            UNION SELECT lexeme_id,page_id FROM book_reference_review
            UNION SELECT lexeme_id,page_id FROM _rx_evidence WHERE decision IN ('human_keep','human_remove','remove')
            UNION SELECT lexeme_id,page_id FROM _rx_book_attestations
            UNION SELECT lexeme_id,page_id FROM _rx_retired_expression_checks
        """)}
        for wid, pid, surface, proof in self.db.execute(
            """SELECT c.lexeme_id,c.page_id,c.surface,c.proof
            FROM lexeme_book_checks c JOIN pages p ON p.id=c.page_id
            JOIN lexemes l ON l.id=c.lexeme_id WHERE c.decision='present'
            AND c.page_text=p.markdown AND (c.lemma,c.pos,c.entry_type)=(l.lemma,l.pos,l.entry_type)
            AND c.meanings=(SELECT json_group_array(json_array(id,meaning,description))
                FROM (SELECT id,meaning,description FROM senses WHERE lexeme_id=c.lexeme_id
                AND active=1 ORDER BY id))"""
        ):
            key = wid, pid, surface
            if contexts.setdefault(key, proof) != proof:
                competing.add(key)
        for wid, pid, surface, original in self.db.execute(
            "SELECT lexeme_id,page_id,surface,original FROM _rx_book_attestations"
        ):
            competing.add((wid, pid, surface))
            contexts.setdefault((wid, pid, surface), original)
        for pid, bid, number, page in self.db.execute(
            "SELECT id,book_id,printed_page,markdown FROM pages ORDER BY id"
        ):
            self.scanned["pages"] += 1
            if pid not in by_page:
                continue
            normalized = book_refs.citation_text(page)
            has_plant = re.search(r"\b(?:[атг]эс\b|электростанци)", normalized, re.I)
            tokens = _tokens(page)
            counts = Counter(tokens)
            owners = defaultdict(set)
            on_page = defaultdict(set)
            for owner, form in by_page[pid]:
                on_page[owner].add(tuple(book_refs.surface_tokens(form)))
            for wid, surface in by_page[pid]:
                word = self.words[wid]
                lemma, pos = word["lemma"], word["pos"]
                key = (wid, pid, surface)
                data = dict(
                    page_id=pid, book_id=bid, printed_page=number, surface=surface
                )
                reason = usage.conflict(lemma, pos, surface)
                target = _tokens(surface)
                count = (
                    counts[target[0]]
                    if len(target) == 1
                    else (
                        sum(
                            tokens[i : i + len(target)] == target
                            for i in range(len(tokens) - len(target) + 1)
                        )
                        if target
                        else 0
                    )
                )
                context = contexts.get(key, "")
                if (has_plant and pos == "NOUN" and word["entry_type"] == "word"
                        and book_refs.plant_namesake(surface, context, page)):
                    self.issue(wid, "facility_reference", protected=key in self.protected, **data)
                if reason:
                    if reason == "different_expression" and self._reassign(
                        key,
                        data,
                        page,
                        reason,
                        count,
                        context if key not in competing else None,
                    ):
                        continue
                    if (
                        key not in self.protected
                        and reason == "different_word"
                        and count
                        and word["entry_type"] == "word"
                        and _clear_mismatch(word, surface)
                    ):
                        self.actions.append(
                            dict(
                                action="retire_reference",
                                entry_id=wid,
                                lemma=lemma,
                                reason=reason,
                                **data,
                            )
                        )
                    else:
                        self.issue(
                            wid,
                            reason,
                            protected=key in self.protected,
                            occurrences=count,
                            **data,
                        )
                    continue
                if not count:
                    if key not in self.protected and _embedded_only(
                        surface, page, context
                    ):
                        self.actions.append(
                            dict(
                                action="retire_reference",
                                entry_id=wid,
                                lemma=lemma,
                                reason="embedded_fragment",
                                **data,
                            )
                        )
                    else:
                        self.issue(wid, "surface_missing_from_page", **data)
                    continue
                if context and not book_refs.contains_surface(_tokens(context), target):
                    corrected = None
                    if (
                        key in examples
                        and key not in self.protected
                        and count == 1
                        and len(self.groups[lemma]) == 1
                        and word["entry_type"] == "word"
                        and pos in {"NOUN", "VERB", "ADJF"}
                        and wid not in self.destinations.excluded
                        and (wid, pid) not in self.destinations.closed
                        and parse(usage.spelling(surface)) == {(lemma, pos, "ordinary")}
                        and not usage.context_conflict(lemma, pos, page)
                    ):
                        corrected = citation_repair.extend_excerpt(
                            page, surface, context
                        )
                        if (
                            not corrected
                            and (wid, pid) not in reviewed_pages
                            and key not in competing
                            and word["human_status"] in {"followup", "unreviewed"}
                            and pos in {"VERB", "NOUN"}
                        ):
                            form = citation_repair.quoted_inflection(
                                page, context, lemma, pos, parse
                            )
                            if (
                                form
                                and tuple(book_refs.surface_tokens(form))
                                not in on_page[wid]
                                and usage.compatible(lemma, pos, form)
                                and not self.db.execute(
                                    "SELECT 1 FROM _rx_evidence WHERE lexeme_id=? AND page_id=? AND surface=?",
                                    (wid, pid, form),
                                ).fetchone()
                            ):
                                self.actions.append(
                                    dict(
                                        action="correct_surface",
                                        entry_id=wid,
                                        lemma=lemma,
                                        actual=form,
                                        excerpt=context,
                                        **data,
                                    )
                                )
                                on_page[wid].add(tuple(book_refs.surface_tokens(form)))
                                continue
                        if not corrected and pos == "VERB" and key not in competing:
                            corrected = citation_repair.paradigm_excerpt(
                                page, surface, context, lemma, parse
                            )
                    if corrected:
                        self.actions.append(
                            dict(
                                action="extend_excerpt",
                                entry_id=wid,
                                lemma=lemma,
                                previous=context,
                                excerpt=corrected,
                                **data,
                            )
                        )
                    else:
                        self.issue(
                            wid,
                            "surface_missing_from_excerpt",
                            excerpt=context,
                            occurrences=count,
                            protected=key in self.protected,
                            **data,
                        )
                elif context and book_refs.clipped_surface(
                    page, context, surface, normalized
                ):
                    self.issue(wid, "clipped_surface", **data)
                    continue
                if usage.context_conflict(lemma, pos, page if count == 1 else context):
                    expected = {
                        "PRCL": "ADVB" if lemma in ("ещё", "еще") else None,
                        "PRED": "PRCL" if lemma == "нет" else "ADVB",
                        "NUMR": "ADVB",
                        "ADVB": "PRCL" if lemma == "хорошо" else "NUMR",
                        "NPRO": "PRCL" if lemma == "это" else None,
                    }.get(pos)
                    sibling = any(
                        i != wid
                        and tuple(book_refs.surface_tokens(surface)) in on_page[i]
                        and self.words[i]["pos"] == expected
                        and not usage.context_conflict(lemma, expected, page)
                        for i in self.groups[lemma]
                    )
                    if count == 1 and sibling and key not in self.protected:
                        self.actions.append(
                            dict(
                                action="retire_reference",
                                entry_id=wid,
                                lemma=lemma,
                                reason="reference_grammar",
                                **data,
                            )
                        )
                        continue
                    # A second saved proof might refer to a different use on
                    # this page. Do not retire it along with the excerpt.
                    if self._reassign(
                        key,
                        data,
                        page,
                        "reference_grammar",
                        count,
                        context if key not in competing else None,
                    ):
                        continue
                    targets = [
                        i
                        for i in self.groups[lemma]
                        if self.words[i]["pos"] == expected
                    ]
                    if key in self.protected:
                        detail = "protected citation"
                    elif len(targets) != 1:
                        detail = "no unique destination"
                    elif (targets[0], pid) in self.destinations.closed:
                        detail = "prior objection on destination"
                    elif key in competing:
                        detail = "additional saved evidence"
                    else:
                        detail = "no safe transfer for this passage"
                    self.issue(
                        wid,
                        "reference_grammar",
                        detail=detail,
                        excerpt=context,
                        occurrences=count,
                        protected=key in self.protected,
                        **data,
                    )
                if count == 1 and len(self.groups[lemma]) > 1:
                    owners[lemma, target].add(self.aliases.get(wid, wid))
            for (_, target), ids in owners.items():
                if len(ids) > 1:
                    self.issue(
                        min(ids),
                        "shared_single_occurrence",
                        entries=sorted(ids),
                        page_id=pid,
                        book_id=bid,
                        printed_page=number,
                        surface=" ".join(target),
                    )

    def recover_expressions(self):
        """Replace lost expression links with independent evidence, including on reruns."""
        removed = {
            (a["entry_id"], a["page_id"], a["surface"])
            for a in self.actions
            if a["action"] == "retire_reference"
        }
        surviving = {wid for wid, _, _ in self.links - removed}
        surviving.update(a["target"] for a in self.actions if a.get("proof"))
        losses = {wid for wid, _, _ in removed} - surviving
        candidates = {
            wid
            for wid in (self.unlinked | losses) - surviving
            if self.words[wid]["entry_type"] == "expression"
        }
        if not candidates:
            return
        # Raw imports, retired verdicts and recoverable removals survive a
        # previous --confirm. Never use the retired page as its own replacement.
        old = set(removed)
        for table in ("lexeme_book_refs", "_rx_retired_expression_checks"):
            old.update(
                (w, p, s)
                for w, p, s in self.db.execute(
                    f"SELECT lexeme_id,page_id,surface FROM {table}"
                )
                if w in candidates
            )
        for table, snapshot in self.db.execute(
            """
            SELECT subject,snapshot FROM _rx_recovery WHERE actor='dictionary-audit'
            AND subject IN ('lexeme_pages','_rx_book_attestations') AND reason='different_expression'"""
        ):
            for item in json.loads(snapshot)[table]:
                row = item["values"]
                old.add((row["lexeme_id"], row["page_id"], row["surface"]))
        wrong = {
            (wid, pid)
            for wid, pid, surface in old
            if wid in candidates
            and usage.conflict(
                self.words[wid]["lemma"], self.words[wid]["pos"], surface
            )
            == "different_expression"
        }
        scope = {wid for wid, _ in wrong}
        if not scope:
            return
        proposals, _, hits, _, _ = book_attribution._scan(
            self.db,
            russian_text.analyzer(),
            None,
            set(),
            scope,
            losing_last=losses & scope,
            planned_aliases=self.aliases,
            skip_pages=wrong | self.destinations.reserved,
        )
        for wid in sorted(scope):
            self.replacement_search[str(wid)] = dict(
                lemma=self.words[wid]["lemma"],
                status="held" if any(w == wid for w, _ in hits) else "no_match",
                pages=[],
            )
        for (wid, _), proof in proposals.items():
            row = self.replacement_search[str(wid)]
            row["status"] = "replacement"
            row["pages"].append(proof["page_id"])
            self.actions.append(
                dict(
                    action="replace_reference",
                    entry_id=wid,
                    lemma=row["lemma"],
                    page_id=proof["page_id"],
                    proof=proof,
                )
            )

    def pending_quantity(self):
        for card, dest in citation_repair.pending_decompositions(
            self.db, self.destinations, self.protected
        ):
            self.bound_citations.append(
                dict(
                    card,
                    target=dest["target"] if dest else None,
                    result="held",
                    reason="Explicit word formation with a plural genitive noun",
                )
            )
            if dest:
                self.actions.append(dict(action="resolve_quantity", **card, **dest))
            else:
                self.issue(
                    card["entry_id"],
                    "quantity_sense",
                    detail=f'Check numeral destination on page ID {card["page_id"]}',
                )

    def scan(self):
        self.components()
        self.references()
        self.pending_quantity()
        self.recover_expressions()
        self.senses()
        self.forms()
        return self

    def summary(self, details):
        citations = [c for a in self.actions for c in a.get("citations", [])]
        outcomes = {
            (c["entry_id"], c["page_id"], c["surface"]): c["result"] for c in citations
        }
        for a in self.actions:
            if a["action"] == "resolve_quantity":
                outcomes[a["entry_id"], a["page_id"], a["surface"]] = (
                    "numeral" if "proof" in a else "numeral_already_linked"
                )
        result = dict(
            scanned=dict(self.scanned),
            not_from_book_before=len(self.unlinked),
            replacement_search=self.replacement_search,
            quantity_citations=[
                dict(
                    c,
                    result=outcomes.get(
                        (c["entry_id"], c["page_id"], c["surface"]), "held"
                    ),
                )
                for c in self.bound_citations
            ],
            excluded_quantity_forms=len(self.excluded_forms),
            surface_corrections=[
                f"{a['lemma']} · page {a['page_id']} · {a['surface']} → {a['actual']}"
                for a in self.actions
                if a["action"] == "correct_surface"
            ],
            excerpt_corrections=[
                f"{a['lemma']} · page {a['page_id']} · {a['surface']}"
                for a in self.actions
                if a["action"] == "extend_excerpt"
            ],
            place_corrections=[
                f"{a['lemma']} · {a['previous']} → {a['meaning']}"
                for a in self.actions if a["action"] == "place_gloss"
            ],
            facility_gloss_review=[
                f"{h['entry_id']} {h['lemma']} · {h['detail']}"
                for h in self.held if h["reason"] == "facility_gloss"
            ][:20],
            expression_groups=[
                f"{a['lemma']} · {a['source']} → {a['target']}"
                for a in self.actions
                if a["action"] == "group_expression"
            ],
            repairs=dict(Counter(x["action"] for x in self.actions)),
            reassigned_references=sum(
                "target" in a and a["action"] == "retire_reference"
                for a in self.actions
            )
            + sum(
                c["result"] in ("numeral", "numeral_already_linked") for c in citations
            ),
            new_witnesses=sum("proof" in a for a in self.actions + citations),
            consolidated_senses=sum("destination_sense" in a for a in self.actions),
            held=dict(Counter(x["reason"] for x in self.held)),
            live_mutation="none",
            ai_calls=0,
        )
        if details:
            result.update(
                actions=self.actions,
                review=self.held,
                excluded_forms=self.excluded_forms,
            )
        else:
            sample = {}
            for a in self.actions:
                if a["action"] not in {
                    "resolve_quantity",
                    "extend_excerpt",
                    "correct_surface",
                    "place_gloss",
                }:
                    sample.setdefault(
                        (a["action"], a.get("entry_id", a.get("source"))), a
                    )
            result["repair_sample"] = [
                (
                    f"{a['entry_id']} {a['lemma']} · {a['reason']} · book {a['book_id']} p. {a['printed_page']} · {a['surface']}"
                    + (f" → entry {a['target']}" if "target" in a else "")
                    if a["action"] == "retire_reference"
                    else (
                        f"{a['lemma']} · new witness on page ID {a['page_id']}"
                        if a["action"] == "replace_reference"
                        else f"{a['action']} · {a['source']} → {a['target']}"
                    )
                )
                for a in list(sample.values())[:6]
            ]
            result["expression_changes"] = [
                f"page ID {a['page_id']} · {a['lemma']} ≠ {a['surface']} · "
                + (
                    f"retained on page ID {a['supported_page']}"
                    if "supported_page" in a
                    else f"moved to entry {a['target']}"
                )
                for a in self.actions
                if a.get("reason") == "different_expression"
            ][:12]
            result["grammar_changes"] = [
                (
                    f"page ID {a['page_id']} · {a['lemma']} · entry {a['entry_id']} → "
                    + (f"entry {a['target']}" if "proof" in a else "already linked")
                    if a["action"] == "retire_reference"
                    else f"example {a['example_id']} → entry {a['target_entry']}"
                )
                for a in self.actions
                if a.get("reason") == "reference_grammar" or a["action"] == "example"
            ][:12]
            result["grammar_sample"] = [
                f'{h["entry_id"]} {h["lemma"]} ({h["pos"]}) · '
                + (
                    f'page ID {h["page_id"]} · {h["detail"]} · '
                    if "page_id" in h
                    else ""
                )
                + " ".join(
                    (h.get("excerpt") or h.get("text") or h.get("surface", "")).split()
                )[:160]
                for h in self.held
                if h["reason"] in {"reference_grammar", "sense_grammar"}
            ][:6]
            result["quantity_holds"] = [
                f'{h["entry_id"]} {h["lemma"]} · {h["detail"]}'
                for h in self.held
                if h["reason"] == "quantity_sense"
            ]
            result["sample"] = list(
                dict.fromkeys(
                    f'{r["entry_id"]} {r["lemma"]} · {r["reason"]}' for r in self.held
                )
            )[:8]
        return result

    def compact_review(self):
        """One row per spelling. Only include brief, relevant source text."""
        rows = defaultdict(list)
        for h in self.held:
            reason, wid, lemma = h["reason"], h["entry_id"], h["lemma"]
            ids = h.get("entries", [wid])
            key = (
                lemma
                + " "
                + "/".join(f"{i}-{self.words[i]['pos']}" for i in sorted(ids))
            )
            if reason == "shared_gloss":
                info = "shared " + h["meaning"][:50]
            elif reason == "homograph_without_gloss":
                info = f"{wid} lacks a gloss"
            elif reason == "component_mismatch":
                info = f"{h['surface']} in {h['expression']}"
            elif "page_id" in h:
                page = h["page_id"]
                if reason == "shared_single_occurrence":
                    source = self.db.execute(
                        "SELECT markdown FROM pages WHERE id=?", (page,)
                    ).fetchone()[0]
                    text = _nearby(source, h["surface"])
                elif reason == "surface_missing_from_excerpt":
                    source = self.db.execute(
                        "SELECT markdown FROM pages WHERE id=?", (page,)
                    ).fetchone()[0]
                    around = _nearby(source, " ".join(_tokens(h["surface"])))
                    text = f"{h['surface']} · saved {' '.join(h['excerpt'].split())[:90]} · page text {around} · hits {h['occurrences']}"
                elif reason == "different_expression":
                    owner = citation_repair.expression_owner(lemma, h["surface"])
                    targets = self.destinations.owners.get(owner, [])
                    status = (
                        "ambiguous"
                        if not owner
                        else ("no entry" if not targets else str(targets))
                    )
                    text = f"{h['surface']} → {owner or '?'} ({status})"
                else:
                    text = h.get("surface", "")
                    if h.get("excerpt"):
                        text += " · " + " ".join(h["excerpt"].split())[:72]
                info = f"page {page} {text}"
                if h.get("protected"):
                    info += " [protected]"
            else:
                info = str(
                    h.get("text") or h.get("detail") or h.get("surface") or reason
                )[:90]
            if info not in rows[key]:
                rows[key].append(info)
        return [key + " · " + " | ".join(rows[key]) for key in sorted(rows)]

    def apply(self):
        components = [a for a in self.actions if a["action"] == "component"]
        retire = [a for a in self.actions if a["action"] == "retire_reference"]
        moves = [a for a in self.actions if a["action"] == "sense"]
        adverb_repair.apply_corrections(
            self.db, components, retire, moves, actor="dictionary-audit"
        )
        expected = self.links - {
            (r["entry_id"], r["page_id"], r["surface"]) for r in retire
        }
        proofs = [r["proof"] for r in self.actions if "proof" in r]
        for move in moves:
            for citation in move.get("citations", []):
                key = (citation["entry_id"], citation["page_id"], citation["surface"])
                # The old judgement is untouched. Its meanings snapshot is
                # now stale and must no longer be the basis for this link.
                expected.discard(key)
                if citation["result"] == "review":
                    citation_repair.queue_quantity(self.db, citation)
                elif "proof" in citation:
                    proofs.append(citation["proof"])
        if proofs:
            book_attribution.store_proofs(self.db, proofs)
            expected.update(
                (r["lexeme_id"], r["page_id"], r["surface"]) for r in proofs
            )
        for a in self.actions:
            if a["action"] == "correct_surface":
                old = (a["entry_id"], a["page_id"], a["surface"])
                new = (*old[:2], a["actual"])
                repair.remove(
                    self.db,
                    "lexeme_pages",
                    "lexeme_id=? AND page_id=? AND surface=?",
                    old,
                    actor="dictionary-audit",
                    reason="surface_missing_from_excerpt",
                )
                self.db.execute(
                    "INSERT INTO lexeme_pages(lexeme_id,page_id,surface,context,count) VALUES(?,?,?,?,1)",
                    (*new, a["excerpt"]),
                )
                expected.remove(old)
                expected.add(new)
            if a["action"] == "place_gloss":
                place_glosses.apply(self.db, a)
            if a["action"] == "group_expression":
                lexical.link(
                    self.db, a["source"], a["target"], "duplicate", "dictionary-audit"
                )
            if a["action"] == "extend_excerpt":
                changed = self.db.execute(
                    """UPDATE lexeme_pages SET context=?
                    WHERE lexeme_id=? AND page_id=? AND surface=? AND context=?""",
                    (
                        a["excerpt"],
                        a["entry_id"],
                        a["page_id"],
                        a["surface"],
                        a["previous"],
                    ),
                )
                if changed.rowcount != 1:
                    raise RuntimeError("Textbook excerpt changed. Rolled back.")
            if a["action"] == "resolve_quantity":
                if (
                    self.db.execute(
                        """UPDATE book_reference_review SET status='stale',actor='dictionary-audit',
                    decided_at=CURRENT_TIMESTAMP WHERE id=? AND status='pending' AND actor=''""",
                        (a["review_id"],),
                    ).rowcount
                    != 1
                ):
                    raise RuntimeError("Quantity review changed. Rolled back.")
            if a["action"] == "example":
                quantity_repair.move_example(self.db, a)
        if _links(self.db) != expected:
            raise RuntimeError("Unexpected change to book references. Rolled back.")


def _nearby(page, surface):
    """Keep the contested occurrence in the window even on a long page."""
    tokens = list(book_gaps.TOKEN.finditer(book_refs.citation_text(page)))
    keys = [usage.key(t[0]) for t in tokens]
    parts = surface.split()
    for i, token in enumerate(tokens):
        if keys[i : i + len(parts)] == parts:
            start, end = token.start(), tokens[i + len(parts) - 1].end()
            return " ".join(page[max(0, start - 34) : end + 44].split())
    return surface


def _compact(result, audit):
    omit = {"sample", "grammar_sample", "quantity_holds"}
    if "held_after" in result:
        omit.add("held")
    report = {
        key: value for key, value in result.items() if key not in omit and value != []
    }
    report["open_by_lemma"] = audit.compact_review()
    return report


def run(
    live,
    backups,
    *,
    confirmed=False,
    details=False,
    compact=False,
    converge=False,
    on_verified=None,
):
    russian_text.analyzer()
    with write_database(live) if confirmed else read_database(live) as db:
        db.execute("BEGIN")
        version = db.execute("PRAGMA data_version").fetchone()[0]
        audit = Audit(db).scan()
        result = audit.summary(details)
        if not confirmed or not audit.actions:
            return _compact(result, audit) if compact else result
        db.rollback()
        backup = _backup(live, backups, "dictionary-audit")
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA data_version").fetchone()[0] != version:
            raise RuntimeError("Dictionary changed during audit. Run again.")
        audit.apply()
        after = Audit(db).scan()
        if converge:
            counts = Counter(result["repairs"])
            for _ in range(3):
                if not after.actions:
                    break
                counts.update(a["action"] for a in after.actions)
                after.apply()
                after = Audit(db).scan()
            result["repairs"] = dict(counts)
        if after.actions:
            raise RuntimeError("Repairs did not converge. Rolled back.")
        _check(db)
        if on_verified:
            on_verified(audit, after)
        result = dict(
            result,
            live_mutation="backup_guarded_repair",
            backup=str(backup),
            references_after=len(after.links),
            not_from_book_after=len(after.unlinked),
            newly_unlinked=len(after.unlinked - audit.unlinked),
            newly_unlinked_ids=sorted(after.unlinked - audit.unlinked)[
                : None if details else 8
            ],
            verified_remaining_repairs=len(after.actions),
            held_after=after.summary(False)["held"],
        )
        return _compact(result, after) if compact else result
