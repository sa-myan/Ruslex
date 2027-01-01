"""Offline, explicitly reviewed meanings for previously restored place names."""

import json
import re

from lexicon_core import book_refs, lexical, repair, russian_text
from . import identity_audit as audit, identity_cases, context_meanings as cm, review_models


def _witness(folder, model, event, case):
    # The old case revision describes a now-deleted state. Treat its quotation
    # only as a search lead. Never replay it as a current membership decision.
    key = f"undo-{event}"
    matches = {}
    reviewed_quotes = set()
    for path in folder.glob(f"{key}-*.json"):
        saved = json.loads(path.read_text())
        result = saved["result"]
        if (
            not review_models.registered(folder, model, saved["model"])
            or result.get("case") != key
            or result.get("confidence") != "high"
            or result.get("decision") != "reconsider"
        ):
            continue
        reviewed_quotes.add(
            (result["book_id"], result["printed_page"], result["quote"])
        )
        for i, p in enumerate(case["passages"]):
            if (
                p["book_id"] != result["book_id"]
                or p["printed_page"] != result["printed_page"]
                or not p["capital"]
                or p["match"] == "е/ё variant"
            ):
                continue
            try:
                quote = book_refs.exact_proof(p["raw"], p["surface"], result["quote"])
            except ValueError:
                continue
            # One source can contain both Владимир and Владимире. Prefer
            # the capitalized headword, without merging different witnesses.
            if not any(
                token[0].isupper() and identity_cases.normalize(token) == p["surface"]
                for token in identity_cases.mr.TOKEN.findall(
                    book_refs.ocr_stress(quote)
                )
            ):
                continue
            matches.setdefault((p["page_id"], quote), []).append(
                (p["surface"] != case["lemma"], i, quote, saved["model"])
            )
    if len(matches) != 1 or len(reviewed_quotes) != 1:
        return None
    _, i, quote, source = min(next(iter(matches.values())))
    return i, quote, source


def plan(db, root, requests, fresh):
    folder = root / "identity-audit" / "rejects"
    if not (folder / "manifest.json").is_file():
        raise ValueError("Missing saved rejection audit")
    manifest = json.loads((folder / "manifest.json").read_text())
    if manifest["version"] != audit.VERSION:
        raise ValueError("Incompatible rejection audit")
    model = cm._model(manifest["model"])
    held, pending, jobs = {}, {}, {}
    removed = cm.removed_sense_ids(db)
    for spec in requests:
        parts = spec.split(":")
        if (
            len(parts) != 3
            or not re.fullmatch("[1-9][0-9]{0,17}", parts[0])
            or not re.fullmatch("[а-яё-]+", parts[1])
            or not re.fullmatch("[A-Z][A-Za-z .'()-]{1,179}", parts[2])
        ):
            raise ValueError(
                "Expected --restored-place EVENT:lemma:English (for example 10:омск:Omsk)"
            )
        event, lemma, gloss = parts
        row = db.execute(
            """SELECT snapshot FROM _rx_recovery
            WHERE id=? AND subject='lexemes' AND status='restored'""",
            (event,),
        ).fetchone()
        original = json.loads(row[0])["lexemes"] if row else []
        if len(original) != 1:
            raise ValueError(f"Expected one restored lexeme for undo-{event}")
        word = original[0]["values"]
        wid = word["id"]
        key = f"entry-{wid}"
        if (word["lemma"], word["pos"], word["entry_type"]) != (lemma, "NOUN", "word"):
            raise ValueError(f"Original identity mismatch for undo-{event}")
        if key in pending or key in held:
            raise ValueError(f"Repeated place: {key}")
        if (
            lemma in lexical.PLANETS
            or wid in removed
            or not fresh(db, wid)
            or not db.execute(
                """SELECT 1 FROM lexemes WHERE id=? AND lemma=? AND pos='NOUN'
                 AND entry_type='word' AND human_status IN ('unreviewed','followup')
                 AND NOT EXISTS(SELECT 1 FROM lexical_links WHERE source_id=? OR target_id=?)""",
                (wid, lemma, wid, wid),
            ).fetchone()
        ):
            held[key] = "protected, changed or already resolved"
            continue
        pending[key] = (event, gloss)
    if not pending:
        return jobs, held
    cases = identity_cases.collect(db, root, "entries", set(pending))
    for key, (event, gloss) in pending.items():
        c = cases[key]
        if c.get("earlier_review", {}).get("senses") or c.get("components_of"):
            held[key] = "existing proposal or expression component"
            continue
        witness = _witness(folder, model, event, c)
        if not witness:
            held[key] = "no unique current match for the saved passage"
            continue
        index, quote, source = witness
        p = c["passages"][index]
        # Require a geographical analysis for inflections. Exact names absent
        # from the morphology dictionary still need an explicit reviewed quote.
        surface = p["surface"]
        parses = russian_text.analyzer().parse(surface)
        if not any(
            a.is_known and a.normal_form == c["lemma"] and "Geox" in a.tag.grammemes
            for a in parses
        ) and not (
            surface == c["lemma"]
            and not any(a.is_known for a in parses)
            and re.search(
                r"\b(?:площадь|город|улица|река|озеро|аэропорт|стадион)\s+"
                + re.escape(surface)
                + r"\b",
                identity_cases.normalize(quote),
            )
        ):
            held[key] = "unverified geographical form"
            continue
        result = dict(
            decision="geography",
            passage=index,
            quote=quote,
            exclusive=False,
            book_id=p["book_id"],
            printed_page=p["printed_page"],
            meaning=gloss,
            event=f"undo-{event}",
            confidence="high",
            reason=f"Reviewed place use only: {gloss}. Quote from {source} undo-{event}.",
        )
        actions = audit._actions(db, c, result, reviewed_place=True)
        if actions != ["meaning", "reference"]:
            held[key] = "prior decision, excluded surface or unusable passage"
            continue
        # Bind the review token to the entire page, even edits outside this window.
        result["page_revision"] = repair.fingerprint(
            db.execute(
                "SELECT markdown FROM pages WHERE id=?", (p["page_id"],)
            ).fetchone()[0]
        )
        jobs[key] = ("restored_place", actions, c, result, "reviewed-place")
    return jobs, held
