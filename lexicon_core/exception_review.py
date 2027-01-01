"""Evidence snapshots and bounded decisions for the optional AI inbox pass."""

import json
import re

from . import families, repair

# All SQL identifiers come from here, never from a request or a model.
QUEUES = {
    "lexemes": ("lexemes", "id", "human_status", ("unreviewed", "followup")),
    "constructions": ("constructions", "id", "human_status", ("unreviewed", "followup")),
    "ocr": ("reviews", "id", "status", ("needs_review",)),
    "pronunciations": ("lexemes", "id", "human_status", ()),
    "meanings": ("sense_cleanup_items", "sense_id", "status", ("pending", "deferred")),
    "relationships": ("relationship_review_items", "id", "review_status", ("pending", "deferred")),
    "paronyms": ("paronym_review_items", "id", "review_status", ("pending", "deferred")),
    "families": ("family_review_items", "id", "status", ("pending", "deferred")),
}
ACTIONS = {
    "lexemes": {"keep", "reject"},
    "constructions": {"keep", "reject"},
    "ocr": {"admit", "exclude"},
    "pronunciations": {"select"},
    "meanings": {"keep", "merge", "reject"},
    "relationships": {"approve", "reject"},
    "paronyms": {"approve", "reject"},
    "families": {"approve", "reject"},
}
CHOICES = {"admit", "select", "merge"}
MAX_ITEMS = 200
VERSION = 1


def valid_name(name):
    return isinstance(name, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name) is not None


def table_exists(db, table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def selection(category):
    table, key, status, statuses = QUEUES[category]
    if category == "pronunciations":
        condition = """entry_type IN ('word','abbreviation') AND human_status!='hidden'
            AND NOT EXISTS(SELECT 1 FROM lexeme_pronunciations p
                WHERE p.lexeme_id=lexemes.id AND p.verification IN ('verified','source_backed'))"""
    elif category == "lexemes":
        condition = "entry_type IN ('word','abbreviation','expression') AND human_status IN (?,?)"
    else:
        condition = f"{status} IN ({','.join('?' for _ in statuses)})"
    return table, key, condition, statuses


def word_context(db, word_id):
    words = repair.rows(db, """SELECT id,lemma,pos,aspect,entry_type FROM lexemes
        WHERE id=? AND human_status!='hidden'""", (word_id,))
    if not words:
        return None
    word = words[0]
    word["senses"] = repair.rows(db, """SELECT id,meaning,description FROM senses
        WHERE lexeme_id=? AND active=1 ORDER BY id""", (word_id,))
    word["sources"] = repair.rows(db, """SELECT p.id page_id,b.title,p.pdf_page,lp.surface,
        substr(lp.context,1,600) context FROM lexeme_pages lp
        JOIN pages p ON p.id=lp.page_id JOIN books b ON b.id=p.book_id
        WHERE lp.lexeme_id=? ORDER BY lp.count DESC,p.id,lp.surface LIMIT 4""", (word_id,))
    word["examples"] = repair.rows(db, """SELECT e.id,e.sense_id,e.russian,e.english
        FROM examples e JOIN senses s ON s.id=e.sense_id
        WHERE s.lexeme_id=? AND s.active=1 AND e.active=1 ORDER BY e.id LIMIT 8""", (word_id,))
    return word


def item(db, category, item_id):
    table, key, condition, statuses = selection(category)
    found = repair.rows(db, f"SELECT * FROM {table} WHERE {condition} AND {key}=?", (*statuses, item_id))
    if not found:
        return None
    row = found[0]
    # Human notes stay local. Their revision still guards application.
    revision = repair.fingerprint(row)
    options = {}
    constraint = True
    if category == "ocr":
        label = row["surface"]
        analyses = json.loads(row["analyses_json"])
        options = {str(i): value for i, value in enumerate(analyses)}
        evidence = {"reason": row["reason"], "sources": repair.rows(db, """
            SELECT p.id page_id,b.title,p.pdf_page,substr(sp.context,1,600) context
            FROM surface_pages sp JOIN pages p ON p.id=sp.page_id JOIN books b ON b.id=p.book_id
            WHERE p.book_id=? AND sp.surface=? ORDER BY p.pdf_page LIMIT 5
            """, (row["book_id"], label))}
        constraint = bool(evidence["sources"])
    elif category == "constructions":
        label = row["pattern"]
        evidence = {k: row[k] for k in ("pattern", "meaning", "grammar")}
        evidence["examples"] = repair.rows(db, """SELECT russian,english FROM construction_examples
            WHERE construction_id=? ORDER BY id LIMIT 8""", (item_id,))
        evidence["sources"] = repair.rows(db, """SELECT a.page_id,b.title,p.pdf_page,a.surface
            FROM construction_attestations a JOIN pages p ON p.id=a.page_id
            JOIN books b ON b.id=p.book_id WHERE a.construction_id=?
            ORDER BY a.page_id,a.surface LIMIT 8""", (item_id,))
        constraint = bool(evidence["sources"])
    elif category in {"relationships", "paronyms"}:
        a, b = row["source_lexeme_id"], row["target_lexeme_id"]
        words = [word_context(db, wid) for wid in (a, b)]
        if any(word is None for word in words):
            return None
        label = f"{words[0]['lemma']} / {words[1]['lemma']}"
        evidence = {
            "words": words, "reason": row["reason"],
            "relation_type": row.get("relation_type", "paronym"),
            "sense_ids": [row["source_sense_id"], row["target_sense_id"]],
        }
        if category == "paronyms":
            links = repair.rows(db, """SELECT * FROM lexeme_relations WHERE relation_type='synonym'
                AND ((source_lexeme_id=? AND target_lexeme_id=?) OR
                (source_lexeme_id=? AND target_lexeme_id=?)) ORDER BY id""", (a,b,b,a))
            evidence["existing_synonyms"] = links
            constraint = not links  # Exact synonym replacement stays in the dedicated review.
        elif row["relation_type"] == "paronym":
            constraint = False  # Use the dedicated paronym review for these.
    else:
        word = word_context(db, row.get("lexeme_id", item_id))
        if word is None:
            return None
        label = word["lemma"]
        evidence = {"word": word}
        if category == "families":
            proposal = json.loads(row["payload"])
            evidence["proposal"] = proposal
            evidence["membership"] = families.revision(db, word["id"])["memberships"]
            current_family = repair.rows(db, "SELECT * FROM word_families WHERE family_key=?", (proposal["family_key"],))
            evidence["family"] = current_family
            evidence["established_members"] = repair.rows(db, """
                SELECT l.id,l.lemma,l.pos,m.branch FROM family_members m
                JOIN lexemes l ON l.id=m.lexeme_id JOIN word_families f ON f.id=m.family_id
                WHERE f.family_key=? AND l.human_status!='hidden' ORDER BY m.id LIMIT 12
                """, (proposal["family_key"],))
            if proposal["parent_id"] is not None:
                evidence["parent"] = word_context(db, proposal["parent_id"])
            constraint = bool(current_family)
        elif category == "pronunciations":
            options = {str(i): value for i, value in enumerate(repair.rows(db, """
                SELECT reading,reference_glosses,source_warnings
                FROM pronunciation_review_candidates WHERE lexeme_id=? ORDER BY reading
                """, (item_id,)))} if table_exists(db, "pronunciation_review_candidates") else {}
            if table_exists(db, "pronunciation_ai_suggestions"):
                evidence["prior_suggestions"] = repair.rows(db, """
                    SELECT action,reading,reason,confidence,model FROM pronunciation_ai_suggestions
                    WHERE lexeme_id=? ORDER BY staged_at DESC,book_id DESC LIMIT 3
                    """, (item_id,))
            constraint = False
        elif category == "meanings":
            found_sense = repair.rows(db, "SELECT id,meaning,description,active FROM senses WHERE id=?", (item_id,))
            if not found_sense:
                return None
            evidence["candidate_sense"] = found_sense[0]
            options = {str(s["id"]): s for s in word["senses"] if s["id"] != item_id}
        elif category == "lexemes":
            constraint = bool(word["senses"] and word["sources"])
    linked = evidence.get("words", [evidence["word"]] if "word" in evidence else [])
    record = {"id": item_id, "label": label, "evidence": evidence, "options": options,
              "words": [{"id": w["id"], "lemma": w["lemma"]} for w in linked]}
    return {**record, "revision": repair.fingerprint([revision, record]), "allow_apply": constraint}


def select_items(db, category, after, limit):
    table, key, condition, statuses = selection(category)
    required = "lexeme_pronunciations" if category == "pronunciations" else table
    if not table_exists(db, required):
        raise ValueError(f"The {category} review queue is not initialized")
    records = []
    cursor = db.execute(f"SELECT {key} FROM {table} WHERE {condition} AND {key}>? ORDER BY {key}", (*statuses, after))
    for (item_id,) in cursor:
        record = item(db, category, item_id)
        if record:
            records.append(record)
            if len(records) >= limit:
                break
    return records


def decision(category, record, value):
    if not isinstance(value, dict) or set(value) != {"id", "action", "choice", "confidence", "reason"}:
        raise ValueError("Return exactly id, action, choice, confidence and reason")
    if type(value["id"]) is not int or value["id"] != record["id"]:
        raise ValueError("Unexpected review ID")
    action, confidence, choice, reason = (value[k] for k in ("action", "confidence", "choice", "reason"))
    if not isinstance(action, str) or action not in ACTIONS[category] | {"abstain"}:
        raise ValueError("Invalid action for this review queue")
    if not isinstance(confidence, str) or confidence not in {"high", "medium", "low"}:
        raise ValueError("Invalid confidence")
    if action in CHOICES:
        if type(choice) is not int or str(choice) not in record["options"]:
            raise ValueError("Choose an ID from the supplied options")
    elif choice is not None:
        raise ValueError("An option applies only to admit, select or merge")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 600:
        raise ValueError("Provide a short review reason")
    return {**value, "reason": reason.strip()}


def can_apply(category, record, result):
    if not record["allow_apply"] or result["confidence"] != "high":
        return False
    if category == "ocr" and result["action"] == "admit":
        choice = record["options"].get(str(result["choice"]))
        return isinstance(choice, dict) and choice.get("pos") not in {"PRTF", "PRTS", "GRND"}
    if category in {"relationships", "paronyms", "families"}:
        return result["action"] in {"approve", "reject"}
    return category in {"lexemes", "constructions", "meanings"} and result["action"] == "keep"
