"""Compose reversible repairs exclusively from existing evidence and current records."""

import json
import re
from collections import Counter, defaultdict
from contextlib import nullcontext

from lexicon_core import book_refs, lexical, repair, russian_text
from lexicon_core.reference_review import normalize
from . import context_meanings as cm, identity_audit as audit, identity_cases, quality
from . import expression_identity
from .storage import read_database, write_database


def _model(folder):
    manifest = folder / "manifest.json"
    if not manifest.exists():
        return None
    record = json.loads(manifest.read_text())
    if record.get("version") != (
        cm.VERSION if folder.name == "context-meanings" else audit.VERSION
    ):
        raise ValueError("Incompatible audit version. Retain the original workspace.")
    return cm._model(record["model"])


def _identity(db, lemma, pos, kind="word"):
    row = db.execute(
        "SELECT id,entry_type,human_status,notes FROM lexemes WHERE lemma=? AND pos=?",
        (lemma, pos),
    ).fetchone()
    if repair.suppressed(db, lemma, pos) or (
        row and (row[1] != kind or row[2] == "hidden")
    ):
        return False
    return row[0] if row else None


def _fresh(db, wid):
    return not db.execute(
        """SELECT 1 FROM lexemes l WHERE id=? AND (
        human_status NOT IN ('followup','unreviewed') OR notes!=''
        OR EXISTS(SELECT 1 FROM senses WHERE lexeme_id=l.id)
        OR EXISTS(SELECT 1 FROM lexeme_book_occurrences WHERE lexeme_id=l.id)
        OR EXISTS(SELECT 1 FROM lexeme_names WHERE lexeme_id=l.id)
        OR EXISTS(SELECT 1 FROM book_reference_review WHERE lexeme_id=l.id AND status!='stale'))""",
        (wid,),
    ).fetchone()


def _structural(db, ids, excluded, morph):
    """Use existing FK links, never guesses from a suffix or a shared spelling."""
    words = lexical.entries(db)
    parents = (
        dict(db.execute("SELECT participle_id,verb_id FROM participial_links"))
        if book_refs.has_table(db, "participial_links")
        else {}
    )
    components = {
        r[0] for r in db.execute("SELECT DISTINCT word_id FROM expression_components")
    }
    grouped = {src for src, in db.execute("SELECT source_id FROM lexical_links")}
    occupied = grouped | {
        dst for dst, in db.execute("SELECT target_id FROM lexical_links")
    }
    for wid in sorted(set(ids) - excluded - occupied):
        w = words.get(wid)
        if not w or w["entry_type"] != "word":
            continue
        lemma, pos = w["lemma"], w["pos"]
        if lemma in lexical.PLANETS:
            continue
        standard = lexical.spelling(lemma, morph)
        if standard == lemma and wid not in components and wid not in parents:
            continue
        if not _fresh(db, wid):
            continue
        if standard != lemma:
            dst = _identity(db, standard, pos)
            if dst is not False and dst not in grouped:
                yield wid, dict(role="spelling", target=dst, lemma=standard, pos=pos)
        elif (
            wid in parents
            and pos in ("PRTS", "PRTF")
            and parents[wid] in words
            and parents[wid] not in grouped
            and words[parents[wid]]["pos"] in ("VERB", "INFN")
        ):
            yield wid, dict(role="participle", target=parents[wid])
        elif (
            wid in components
            and not (pos == "OTHER" and lemma in lexical.OPTIONS)
            and not db.execute(
                "SELECT 1 FROM lexeme_book_refs WHERE lexeme_id=? AND kind='import'",
                (wid,),
            ).fetchone()
        ):
            yield wid, dict(role="component", target=None)


def _group(db, wid, change, name):
    dst = change["target"]
    if change["role"] == "spelling" and not dst:
        dst = _identity(db, change["lemma"], change["pos"])
        if dst is False:
            raise ValueError("Protected spelling")
        if not dst:
            dst = db.execute(
                "INSERT INTO lexemes(lemma,pos,human_status) VALUES(?,?,'followup')",
                (change["lemma"], change["pos"]),
            ).lastrowid
    lexical.link(db, wid, dst, change["role"], name)


def book_screen(db, bid, morph=None):
    if not book_refs.has_table(db, "lexical_links"):
        return {}
    ids = {
        r[0]
        for r in db.execute(
            """SELECT DISTINCT r.lexeme_id FROM lexeme_book_refs r
        JOIN pages p ON p.id=r.page_id WHERE p.book_id=? AND NOT EXISTS(
        SELECT 1 FROM lexeme_book_refs x JOIN pages y ON y.id=x.page_id
        WHERE x.lexeme_id=r.lexeme_id AND y.book_id<>?)""",
            (bid, bid),
        )
    }
    removed = cm.removed_sense_ids(db)
    changes = dict(_structural(db, ids, removed, morph))
    groups = expression_identity.proposals(db, lexical.entries(db), removed, scope=ids)
    for src, dst in groups.items():
        changes[src] = dict(role="duplicate", target=dst)
    return changes


def apply_screen(db, bid, changes):
    for wid, change in changes.items():
        _group(db, wid, change, f"book:{bid}")


class _Held(Exception):
    """A saved interpretation cannot safely be used in this plan."""


def _reading_target(db, lemma, pos, gloss, passage):
    dst = _identity(db, lemma, pos)
    if dst is False:
        raise _Held(f"{pos}: protected or incompatible target")
    if dst is None:
        return None, "add_meaning"
    label = f"{pos} entry-{dst}"
    if (
        dst in cm.removed_sense_ids(db)
        or db.execute(
            "SELECT 1 FROM lexical_links WHERE source_id=?", (dst,)
        ).fetchone()
    ):
        raise _Held(f"{label}: removed sense or grouped target")
    if _fresh(db, dst) and audit._can_link(db, dst, passage):
        return dst, "add_meaning"
    if not db.execute(
        """SELECT 1 FROM senses s JOIN lexemes l ON l.id=s.lexeme_id
        WHERE l.id=? AND s.active=1 AND lower(trim(s.meaning))=?
        AND NOT EXISTS(SELECT 1 FROM lexeme_names WHERE lexeme_id=l.id)""",
        (dst, gloss),
    ).fetchone():
        raise _Held(f"{label}: no exact active gloss or protected target")
    # Never republish a vetoed passage. A confirmed book association with an
    # exact active gloss needs only a link from the old OTHER entry.
    if db.execute(
        """SELECT 1 FROM lexeme_book_occurrences o JOIN pages p ON p.id=o.page_id
           WHERE o.lexeme_id=? AND p.book_id=?""",
        (dst, passage["book_id"]),
    ).fetchone():
        return dst, "reuse"
    if not audit._can_link(db, dst, passage):
        raise _Held(f"{label}: prior decision or review on the proposed page")
    if db.execute(
        "SELECT 1 FROM lexemes WHERE id=? AND (notes!='' OR human_status='kept')",
        (dst,),
    ).fetchone():
        raise _Held(f"{label}: curated target")
    return dst, "add_reference"


def _grammatical(db, item, value):
    """Use narrow syntactic witnesses. Never retype a polyfunctional headword."""
    word = item["entry"]
    lemma = word["lemma"]
    results = []
    for s in value["senses"]:
        q = normalize(s["quote"])
        gloss = s["meaning"].casefold()
        if (
            lemma == "что"
            and gloss == "what"
            and re.search(
                r"\bчто (?:я|ты|он|она|мы|вы|они) (?:буд\w+ )?(?:дела\w+|сдела\w+|чита\w+|купи\w+)\b",
                q,
            )
        ):
            pos = "NPRO"
        elif (
            lemma == "что"
            and gloss == "that"
            and re.search(r"\b(?:узна\w+|сказа\w+|зна\w+|дума\w+), что \w+", q)
        ):
            pos = "CONJ"
        elif (
            lemma == "нет"
            and gloss == "no"
            and re.search(r"(?:^|[—?!])\s*нет[.!]\s*(?:я|ты|он|она|мы|вы|они) не\b", q)
        ):
            pos = "PRCL"
        elif (
            lemma == "сколько"
            and gloss == "how much"
            and re.search(r"\bсколько стоит\b", q)
            and len(re.findall(r"\bсколько\b", q)) == 1
        ):
            # Respect the local price/count distinction. A price question
            # alone cannot establish a new grammatical identity.
            pos = "ADVB"
        else:
            raise _Held(f"No verified grammatical pattern for {gloss}")
        p = item["passages"][s["passage"]]
        if p["surface"] != lemma or s["membership"] != "present":
            raise _Held(f"{pos}: missing exact membership witness")
        dst, mode = _reading_target(db, lemma, pos, gloss, p)
        if lemma == "сколько" and mode == "add_meaning":
            raise _Held("Price question requires an existing ADVB reading for how much")
        if any(parts[0] == pos for parts in results):
            raise _Held(f"{pos}: competing readings")
        results.append((pos, dst, s, mode))
    return results


def _context(db, item, value):
    w = item["entry"]
    lemma = w["lemma"]
    if cm.facility_reading(item, value):
        return None
    if w["pos"] == "OTHER":
        readings = _grammatical(db, item, value)
        return ("grammar", readings) if readings else None
    if lemma == "чем" and w["pos"] == "CONJ":
        for s in value["senses"]:
            q = normalize(s["quote"])
            if "чем больше" not in q or "тем больше" not in q:
                return None
            s.update(
                meaning="the …, the …",
                description="Introduces the first half of a paired comparative construction.",
            )
    if lemma == "обобщающий" and w["pos"] == "ADJF":
        for s in value["senses"]:
            if "обобщающее слово" not in normalize(s["quote"]):
                return None
            s.update(
                meaning="generalizing",
                description="In a category label, an umbrella term.",
            )
    if any(s["meaning"].casefold() == "the" for s in value["senses"]):
        return None
    return ("meaning", value)


def _duplicate(db, c, r, used):
    target = r.get("target_id")
    if not target or target in used or target == c["id"] or not r["exclusive"]:
        return None
    alt = next(a for a in c["alternatives"] if a["id"] == target)
    if (
        alt.get("kind")
        or not alt.get("meanings")
        or c["lemma"].replace("ё", "е") != alt["lemma"].replace("ё", "е")
    ):
        return None
    if c["pos"] != alt["pos"] and not (
        c["entry_type"] == "expression" and c["pos"] == "OTHER"
    ):
        return None
    if not set(c.get("meanings", [])).issubset(alt["meanings"]):
        return None
    if _identity(db, alt["lemma"], alt["pos"], c["entry_type"]) != target:
        return None
    return dict(role="duplicate", target=target)


def _plan(db, root):
    if not book_refs.has_table(db, "lexical_links"):
        raise ValueError("Upgrade the core lexicon first")
    words = lexical.entries(db)
    used = {src for (src,) in db.execute("SELECT source_id FROM lexical_links")}
    parents = {
        dst
        for (dst,) in db.execute(
            "SELECT target_id FROM lexical_links WHERE target_id IS NOT NULL"
        )
    }
    removed = cm.removed_sense_ids(db)
    jobs = {}
    skipped = Counter()
    blocked = {}
    context_holds = {}
    for manual, scope in ((True, "rejects"), (False, "entries")):
        folder = root / "identity-audit" / scope
        current = _model(folder)
        if not current:
            continue
        cases = identity_cases.collect(db, root, scope, set(), tolerate_stale=True)
        saved_keys = {f.stem.rsplit("-", 1)[0] for f in folder.glob("*.json")}
        for key, c in cases.items():
            if c["lemma"] in lexical.PLANETS:
                continue
            if not audit.checkpoint(folder, c).exists():
                if key in saved_keys:
                    skipped["stale_identity"] += 1
                    if not manual and c.get("id"):
                        blocked[c["id"]] = "stale identity checkpoint"
                continue
            wid = c.get("id")
            try:
                r, model = audit._decision(folder, c, current, manual)
            except ValueError:
                skipped["stale_identity"] += 1
                if wid:
                    blocked[wid] = "invalid identity checkpoint"
                continue
            kind = r["decision"]
            if r["confidence"] != "high" or kind == "uncertain":
                skipped["uncertain"] += 1
                if wid:
                    blocked[wid] = "uncertain identity decision"
                continue
            if manual:
                if kind == "reconsider" and key.startswith("undo-"):
                    event = int(key[5:])
                    row = db.execute(
                        "SELECT subject,snapshot FROM _rx_recovery WHERE id=? AND status='available'",
                        (event,),
                    ).fetchone()
                    if not row or row[0] != "lexemes":
                        continue
                    originals = json.loads(row[1])["lexemes"]
                    if len(originals) == 1:
                        # Enrich only the preview, after verifying the saved
                        # checkpoint. Never send editorial metadata to the model.
                        original = originals[0]["values"]
                        occupied = db.execute(
                            """SELECT id FROM lexemes WHERE id=?
                               OR (lemma=? AND pos=?) ORDER BY id""",
                            (original["id"], original["lemma"], original["pos"]),
                        )
                        preview = dict(
                            original_id=original["id"],
                            pos=original["pos"],
                            entry_type=original["entry_type"],
                            meanings=c["removed_meanings"],
                            has_notes=bool(original.get("notes")),
                            human_status=original.get("human_status"),
                            conflicting_ids=[v[0] for v in occupied],
                        )
                        jobs[key] = (
                            "restore",
                            event,
                            dict(c, original=preview),
                            r,
                            model,
                        )
                continue
            if (
                not wid
                or wid in used
                or c.get("has_notes")
                or c["human_status"] == "kept"
                or c.get("inactive")
                or c.get("human_objection")
                or wid in removed
            ):
                continue
            if kind not in ("ordinary", "component", "participle"):
                blocked[wid] = "identity decision: " + kind
            if kind == "organization":
                if c["human_status"] == "unreviewed":
                    jobs[key] = ("organization_review", wid, c, r, model)
                continue
            if kind == "duplicate" and c["lemma"] == "учения":
                # A plural training exercise has its own contextual meaning.
                blocked.pop(wid, None)
            if kind == "duplicate" and wid not in parents and c["lemma"] != "учения":
                change = _duplicate(db, c, r, used)
                if change:
                    used.add(wid)
                    parents.add(change["target"])
                    jobs[key] = ("duplicate", change, c, r, model)
                    continue
            if (
                kind in ("wrong_pos", "wrong_lemma")
                and r.get("target_id")
                and r["target_id"] not in used
            ):
                actions = audit._actions(db, c, r)
                if (
                    actions == ["alternative_reference"]
                    and r["target_id"] not in removed
                ):
                    jobs[key] = ("alternative_reference", actions, c, r, model)
                    continue
            if (
                kind == "geography"
                and not r["exclusive"]
                and r.get("meaning") in c.get("meanings", [])
            ):
                # A mixed identity can still have a clear individual geographical use.
                actions = audit._actions(db, c, r, passage_only=True)
                if "reference" in actions:
                    jobs[key] = ("place_reference", ["reference"], c, r, model)
                    continue
            if kind in ("geography", "person") and c["lemma"] not in lexical.MIXED | {
                "дмитровка"
            }:
                actions = audit._actions(db, c, r)
                if actions and kind in actions:
                    jobs[key] = (kind, actions, c, r, model)
                    continue
            if kind in ("duplicate", "wrong_lemma", "wrong_pos", "geography", "person"):
                skipped[kind + "_held"] += 1
                if (
                    kind == "wrong_lemma"
                    and lexical.spelling(c["lemma"], russian_text.analyzer())
                    != c["lemma"]
                ):
                    blocked.pop(wid, None)
                elif (
                    kind == "wrong_pos"
                    and c["lemma"] in lexical.OPTIONS
                    and c["pos"] == "OTHER"
                ):
                    blocked.pop(wid, None)
    folder = root / "context-meanings"
    current = _model(folder)
    if current:
        saved_ids = {p.stem.split("-", 1)[0] for p in folder.glob("*.json")}
        for wid, item in cm._candidates(db, ()).items():
            key = f"entry-{wid}"
            try:
                value, model = cm._decision(folder, item, current)
            except ValueError:
                value = None
            if not value:
                if str(wid) in saved_ids:
                    skipped["stale_context"] += 1
                    blocked[wid] = "stale context checkpoint"
                continue
            if not value["senses"] or key in jobs or wid in used:
                continue
            # A positive reading remains evidence of a possible independent word
            # even if a different target, live veto or stale audit blocks its use.
            # Never turn that failure into an instruction to hide a component.
            lemma = words[wid]["lemma"]
            if lemma in lexical.PLANETS:
                continue
            prior = blocked.setdefault(wid, "supported context")
            try:
                if prior != "supported context":
                    raise _Held(prior)
                if lemma in lexical.MIXED | {"ярославль", "деньга"}:
                    raise _Held("requires a separate identity decision")
                if not _fresh(db, wid):
                    raise _Held("protected source, notes, label or pending review")
                if any(
                    s["membership"] == "present"
                    and not audit._can_link(db, wid, item["passages"][s["passage"]])
                    for s in value["senses"]
                ):
                    raise _Held("prior check or decision on the source page")
                proposal = _context(db, item, value)
                if proposal and proposal[0] == "grammar":
                    if wid in parents:
                        raise _Held("already used as a canonical target")
                    for pos, dst, _, _ in proposal[1]:
                        if dst and f"entry-{dst}" in jobs:
                            raise _Held(
                                f"{pos} entry-{dst}: another correction pending"
                            )
                if not proposal:
                    raise _Held("no validated construction or gloss")
                jobs[key] = (*proposal, item, value, model)
            except _Held as exc:
                context_holds[key] = {"lemma": lemma, "reason": str(exc)}
    reserved = {int(k[6:]) for k in jobs if k.startswith("entry-")}
    grammar_targets = {
        dst
        for action, readings, *_ in jobs.values()
        if action == "grammar"
        for _, dst, _, _ in readings
        if dst
    }
    for wid, change in _structural(
        db,
        words,
        removed | reserved | parents | set(blocked) | grammar_targets,
        russian_text.analyzer(),
    ):
        if change["target"] not in reserved:
            jobs[f"entry-{wid}"] = (change["role"], change, words[wid], {}, None)
    # An existing organization label from an earlier release may already be
    # set aside. Put it back in the vocabulary inbox without changing its senses.
    for (wid,) in db.execute(
        """SELECT n.lexeme_id FROM lexeme_names n JOIN lexemes l ON n.lexeme_id=l.id
        WHERE n.kind='organization' AND n.run_id=? AND n.lemma=l.lemma AND n.pos=l.pos
        AND n.entry_type=l.entry_type AND l.human_status IN ('unreviewed','followup') AND l.notes=''
        AND NOT EXISTS(SELECT 1 FROM senses WHERE lexeme_id=l.id)""",
        (root.name,),
    ):
        jobs[f"entry-{wid}"] = ("reopen_organization", wid, words[wid], {}, None)
    # A confirmed entry/book pair needs only one witness. Do not alter a
    # target that also has another pending identity correction in this plan.
    pairs = {
        (dst, c["passages"][sense["passage"]]["book_id"])
        for action, readings, c, *_ in jobs.values()
        if action == "grammar"
        for _, dst, sense, _ in readings
        if dst
    }
    for key, (action, data, c, r, model) in list(jobs.items()):
        if action == "alternative_reference":
            pair = (r["target_id"], r["book_id"])
            if pair in pairs or f"entry-{pair[0]}" in jobs:
                del jobs[key]
                skipped["conflicting_target"] += 1
            pairs.add(pair)
    # Never group a canonical target as a source in the same batch.
    targets = {
        data.get("target")
        for action, data, *_ in jobs.values()
        if action in {"participle", "spelling", "duplicate"}
    }
    for dst in targets - {None}:
        key = f"entry-{dst}"
        if key in jobs and jobs[key][0] in (
            "component",
            "participle",
            "duplicate",
            "spelling",
            "grammar",
        ):
            if jobs[key][0] == "grammar":
                context_holds[key] = {
                    "lemma": words[dst]["lemma"],
                    "reason": "conflicting lexical group",
                }
            del jobs[key]
            skipped["conflicting_group"] += 1
    return jobs, skipped, context_holds


def _describe(k, job, details):
    action, data, c, r, model = job
    word = c.get("entry", c)
    result = {"case": k, "lemma": word["lemma"], "action": action}
    if action == "restore":
        result["original"] = c["original"]
    if action in ("duplicate", "component", "participle", "spelling"):
        result.update(data)
        result["lemma"] = word["lemma"]
        if action == "spelling":
            result["canonical"] = data["lemma"]
    if action == "alternative_reference":
        result.update(
            target=r["target_id"],
            quote=r["quote"],
            book=r["book_id"],
            page=r["printed_page"],
        )
    if action in ("person", "geography", "place_reference"):
        result.update(changes=data, meaning=r.get("meaning"))
    if action == "restored_place":
        result.update(
            meaning=r["meaning"],
            book=r["book_id"],
            page=r["printed_page"],
            quote=r["quote"],
            event=r["event"],
            changes=data,
        )
    if action == "grammar":
        result["targets"] = [
            dict(pos=pos, id=dst, action=mode) for pos, dst, _, mode in data
        ]
    if action in ("grammar", "meaning"):
        result["readings"] = (
            [(pos, s["meaning"]) for pos, _, s, _ in data]
            if action == "grammar"
            else [(word["pos"], s["meaning"]) for s in r["senses"]]
        )
    if details:
        result.update(
            model=model,
            reason=r.get("reason"),
            examples=[s["quote"] for s in r.get("senses", [])],
        )
        if "quote" in r:
            result.update(quote=r["quote"], book=r["book_id"], page=r["printed_page"])
    return result


def _apply(db, name, jobs):
    counts = Counter()
    by_model = defaultdict(list)
    meanings = []
    for action, data, c, r, model in jobs.values():
        if action == "restore":
            repair.undo(db, data, "identity-cleanup", editor=True, quarantine=True)
        elif action in ("organization_review", "reopen_organization"):
            if action == "reopen_organization":
                db.execute(
                    "DELETE FROM lexeme_names WHERE lexeme_id=? AND kind='organization' AND run_id=?",
                    (data, name),
                )
            db.execute(
                "UPDATE lexemes SET human_status='followup' WHERE id=? AND human_status='unreviewed'",
                (data,),
            )
        elif action in (
            "geography",
            "person",
            "place_reference",
            "restored_place",
            "alternative_reference",
        ):
            by_model[model].append((c, r, data))
        elif action == "meaning":
            meanings.append((c, r, model))
        elif action == "grammar":
            word = c["entry"]
            for pos, dst, sense, mode in data:
                if mode in ("reuse", "add_reference"):
                    lexical.link(db, word["id"], dst, "grammar", name)
                    if mode == "reuse":
                        continue
                    ref = dict(
                        decision="ordinary",
                        quote=sense["quote"],
                        reason=r["reason"],
                        passage=sense["passage"],
                    )
                    by_model[model].append((dict(c, id=dst), ref, ["reference"]))
                    continue
                if not dst:
                    dst = db.execute(
                        "INSERT INTO lexemes(lemma,pos,human_status) VALUES(?,?,'followup')",
                        (word["lemma"], pos),
                    ).lastrowid
                target = dict(c, entry=dict(word, id=dst, pos=pos))
                meanings.append((target, dict(r, senses=[sense]), model))
                lexical.link(db, word["id"], dst, "grammar", name)
        elif action == "clear":
            db.execute("DELETE FROM lexical_links WHERE source_id=?", (data,))
        else:
            _group(db, c["id"], data, name)
        counts[action] += 1
    # Both writers check the entire database. Batch them on a small VPS.
    if meanings:
        cm._insert(db, meanings, name)
    for model, batch in by_model.items():
        audit._apply(db, batch, model, name)
    if not meanings and not by_model:
        cm._check(db)
    return dict(counts)


def execute(
    live,
    root,
    backups,
    *,
    action,
    selected=(),
    token=None,
    confirmed=False,
    details=False,
    restored_places=(),
):
    if restored_places and (selected or action == "clear" or (confirmed and not token)):
        raise ValueError(
            "Preview restored places separately, then repeat the same options with --token and --confirm"
        )
    if action not in {"plan", "apply", "clear"} or confirmed != (action != "plan"):
        raise ValueError("Require --confirm only for apply or clear")
    if token and (action != "apply" or selected):
        raise ValueError("Use the plan token alone with apply")
    if confirmed and not (selected or token):
        raise ValueError("Select cases or supply the reviewed automatic plan token")
    if not root.is_dir():
        raise ValueError("No saved workspace with that name")
    with quality.lock(root / "identity-cleanup") if confirmed else nullcontext(), (
        write_database if confirmed else read_database
    )(live) as db:
        version = db.execute("PRAGMA data_version").fetchone()[0]
        if not confirmed:
            db.execute("BEGIN")
        if restored_places:
            from . import restored_places as places

            jobs, skipped = places.plan(db, root, restored_places, _fresh)
            context_holds = {}
        elif action == "clear":
            jobs = {
                f"entry-{wid}": ("clear", wid, {}, {}, None)
                for wid, in db.execute("SELECT source_id FROM lexical_links")
            }
            skipped = {}
        else:
            jobs, skipped, context_holds = _plan(db, root)
        if selected:
            missing = set(selected) - jobs.keys()
            if missing:
                raise ValueError(
                    "Unavailable or changed cases: " + ", ".join(sorted(missing))
                )
            jobs = {k: v for k, v in jobs.items() if k in selected}
        auto = {k: v for k, v in jobs.items() if not k.startswith("undo-")}
        signature = repair.fingerprint([root.name, auto]) if auto else None
        if token:
            if signature != token:
                raise ValueError("Plan changed. Preview again.")
            jobs = auto
        if not confirmed:
            report = dict(
                actions=dict(Counter(v[0] for v in jobs.values())),
                held=dict(skipped),
                context_holds=context_holds,
                ai_calls=0,
                live_mutation="none",
                explicit_only=[
                    k + " " + v[2]["lemma"]
                    for k, v in jobs.items()
                    if k.startswith("undo-")
                ],
                automatic_token=signature if not selected else None,
            )
            report["proposals"] = [
                _describe(k, v, details or bool(selected))
                for k, v in jobs.items()
                if details
                or selected
                or v[0] not in ("person", "component", "participle", "restore")
            ]
            if restored_places:
                report["review_token"] = report.pop("automatic_token")
                return report
            if not details and not selected:
                report["grouped"] = {
                    kind: [
                        k + " " + v[2]["lemma"] for k, v in jobs.items() if v[0] == kind
                    ]
                    for kind in ("person", "component", "participle")
                }
            return report
        backup = cm._backup(live, backups, "identity-cleanup")
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA data_version").fetchone()[0] != version:
            raise ValueError("Database changed. Preview again.")
        return dict(
            backup=str(backup),
            applied=_apply(db, root.name, jobs),
            ai_calls=0,
            live_mutation="backup_guarded",
        )
