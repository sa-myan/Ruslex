"""Explicit modern word families, prefix branches and guarded AI suggestions.

Callers own transactions/authorization. Family membership is not inferred from
spelling, paronym links, or the transitive closure of generic related links.
"""

import json
import re
import unicodedata
from . import repair

SCHEMA = """
CREATE TABLE IF NOT EXISTS word_families(
 id INTEGER PRIMARY KEY AUTOINCREMENT,family_key TEXT NOT NULL UNIQUE,
 label TEXT NOT NULL,description TEXT NOT NULL DEFAULT '',origin TEXT NOT NULL DEFAULT 'manual',model TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS family_members(
 id INTEGER PRIMARY KEY AUTOINCREMENT,family_id INTEGER NOT NULL REFERENCES word_families(id) ON DELETE CASCADE,
 lexeme_id INTEGER NOT NULL REFERENCES lexemes(id) ON DELETE CASCADE,
 branch TEXT NOT NULL DEFAULT '',prefix TEXT NOT NULL DEFAULT '',usage_note TEXT NOT NULL DEFAULT '',
 origin TEXT NOT NULL DEFAULT 'manual',model TEXT NOT NULL DEFAULT '',reviewed INTEGER NOT NULL DEFAULT 1,
 UNIQUE(family_id,lexeme_id));
CREATE INDEX IF NOT EXISTS family_members_word ON family_members(lexeme_id);
CREATE TABLE IF NOT EXISTS family_review_items(
 id INTEGER PRIMARY KEY AUTOINCREMENT,proposal_key TEXT NOT NULL UNIQUE,
 lexeme_id INTEGER NOT NULL REFERENCES lexemes(id) ON DELETE CASCADE,
 source_snapshot TEXT NOT NULL,payload TEXT NOT NULL,model TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','deferred','approved','rejected','auto_applied','abstained')),reason TEXT NOT NULL DEFAULT '',
 created_records TEXT NOT NULL DEFAULT '[]',created_at TEXT NOT NULL,reviewer TEXT NOT NULL DEFAULT '',reviewed_at TEXT);
CREATE INDEX IF NOT EXISTS family_review_status ON family_review_items(status,id);
"""


def installed(db):
    return bool(
        db.execute("SELECT 1 FROM sqlite_master WHERE name='family_members'").fetchone()
    )


def install(db):
    for sql in SCHEMA.split(";"):
        if sql.strip():
            db.execute(sql)


def text(value, name, limit=1000, required=False):
    if (
        not isinstance(value, str)
        or len(value) > limit
        or (required and not value.strip())
    ):
        raise ValueError(f"Invalid {name}")
    return value.strip()


def key(value):
    value = unicodedata.normalize("NFC", text(value, "family key", 100, True)).lower()
    value = re.sub("[\u0300\u0301]", "", value)
    if not re.fullmatch(r"[а-яё :#\-]+", value):
        raise ValueError(
            "Use a Russian headword for the family key; distinguish homonymous roots with a label"
        )
    return " ".join(value.split())


def word(db, wid):
    if type(wid) is not int or wid < 1:
        raise ValueError("Invalid word ID")
    found = repair.rows(
        db,
        "SELECT id,lemma,pos,aspect,entry_type FROM lexemes WHERE id=? AND human_status!='hidden'",
        (wid,),
    )
    if not found:
        raise LookupError("Word no longer exists")
    if found[0]["entry_type"] != "word":
        raise ValueError(
            "Word families contain lexical words, not abbreviations or expressions"
        )
    result = found[0]
    result["senses"] = repair.rows(
        db,
        "SELECT id,meaning,description FROM senses WHERE lexeme_id=? AND active=1 ORDER BY id",
        (wid,),
    )
    return result


def revision(db, wid):
    result = word(db, wid)
    result["memberships"] = repair.rows(
        db, "SELECT * FROM family_members WHERE lexeme_id=? ORDER BY id", (wid,)
    )
    return result


def memberships(db, wid):
    if not installed(db):
        return []
    return repair.rows(
        db,
        """SELECT m.*,f.label,f.description,f.family_key,
        (SELECT COUNT(*) FROM family_members x JOIN lexemes l ON l.id=x.lexeme_id
          WHERE x.family_id=f.id AND l.human_status!='hidden') member_count
        FROM family_members m JOIN word_families f ON f.id=m.family_id
        WHERE m.lexeme_id=? ORDER BY f.label,f.id""",
        (wid,),
    )


def catalogue(db, query="", *, include_singletons=True):
    return repair.rows(
        db,
        """SELECT f.*,COUNT(m.id) member_count FROM word_families f
        JOIN family_members m ON m.family_id=f.id JOIN lexemes l ON l.id=m.lexeme_id
        WHERE l.human_status!='hidden'
        GROUP BY f.id HAVING COUNT(m.id) >= ? AND (f.label LIKE ? OR f.description LIKE ?
          OR EXISTS(SELECT 1 FROM family_members x JOIN lexemes w ON w.id=x.lexeme_id WHERE x.family_id=f.id AND w.human_status!='hidden' AND w.lemma LIKE ?))
        ORDER BY f.label,f.id""",
        (1 if include_singletons else 2, *([f"%{query}%"] * 3)),
    )


def detail(db, fid):
    found = repair.rows(db, "SELECT * FROM word_families WHERE id=?", (fid,))
    if not found:
        raise LookupError("Word family not found")
    result = dict(found[0])
    result["members"] = repair.rows(
        db,
        """SELECT m.*,l.lemma,l.pos,l.aspect FROM family_members m
       JOIN lexemes l ON l.id=m.lexeme_id WHERE m.family_id=? AND l.human_status!='hidden'
       ORDER BY m.branch,l.pos,l.lemma,m.id""",
        (fid,),
    )
    for m in result["members"]:
        m["senses"] = repair.rows(
            db,
            "SELECT id,meaning FROM senses WHERE lexeme_id=? AND active=1 ORDER BY id",
            (m["lexeme_id"],),
        )
        m["revision"] = repair.fingerprint(
            {
                k: v
                for k, v in m.items()
                if k not in {"lemma", "pos", "aspect", "senses"}
            }
        )
    ids = [m["lexeme_id"] for m in result["members"]]
    result["relations"] = []
    if ids:
        marks = ",".join("?" for _ in ids)
        result["relations"] = repair.rows(
            db,
            f"""SELECT r.id,r.source_lexeme_id,r.target_lexeme_id,r.relation_type,
            a.lemma source_lemma,b.lemma target_lemma FROM lexeme_relations r
            JOIN lexemes a ON a.id=r.source_lexeme_id JOIN lexemes b ON b.id=r.target_lexeme_id
            WHERE r.source_lexeme_id IN ({marks}) AND r.target_lexeme_id IN ({marks})
            AND r.relation_type IN ('derivation','aspect_pair','paronym')
            AND a.human_status!='hidden' AND b.human_status!='hidden'
            AND (r.source_sense_id IS NULL OR EXISTS(SELECT 1 FROM senses s WHERE s.id=r.source_sense_id AND s.active=1))
            AND (r.target_sense_id IS NULL OR EXISTS(SELECT 1 FROM senses s WHERE s.id=r.target_sense_id AND s.active=1)) ORDER BY r.id""",
            (*ids, *ids),
        )
    origins = relation_origins(db, [r["id"] for r in result["relations"]])
    for relation in result["relations"]:
        relation.update(origins.get(relation["id"], {}))
    result["revision"] = repair.fingerprint(found[0])
    return result


def save_family(db, data, fid=None, *, origin="manual", model=""):
    if set(data) - {"family_key", "label", "description", "revision"}:
        raise ValueError("Unknown family fields")
    values = [
        key(data.get("family_key")),
        text(data.get("label"), "family label", 150, True),
        text(data.get("description", ""), "description", 2000),
    ]
    values.extend([origin, model])
    if fid is None:
        fid = db.execute(
            "INSERT INTO word_families(family_key,label,description,origin,model) VALUES(?,?,?,?,?)",
            values,
        ).lastrowid
    else:
        prior = repair.rows(db, "SELECT * FROM word_families WHERE id=?", (fid,))
        if not prior:
            raise LookupError("Family no longer exists")
        if data.get("revision") != repair.fingerprint(prior[0]):
            raise ValueError("Family changed; reload before saving")
        db.execute(
            "UPDATE word_families SET family_key=?,label=?,description=?,origin=?,model=? WHERE id=?",
            (*values, fid),
        )
    return fid


def save_member(db, fid, data, mid=None, *, origin="manual", model="", reviewed=True):
    if set(data) - {"lexeme_id", "branch", "prefix", "usage_note", "revision"}:
        raise ValueError("Unknown family member fields")
    word(db, data.get("lexeme_id"))
    if not db.execute("SELECT 1 FROM word_families WHERE id=?", (fid,)).fetchone():
        raise LookupError("Family no longer exists")
    values = [
        data["lexeme_id"],
        text(data.get("branch", ""), "branch", 100),
        text(data.get("prefix", ""), "prefix", 40),
        text(data.get("usage_note", ""), "usage note", 1500),
        origin,
        model,
        int(reviewed),
    ]
    if mid is None:
        mid = db.execute(
            "INSERT INTO family_members(family_id,lexeme_id,branch,prefix,usage_note,origin,model,reviewed) VALUES(?,?,?,?,?,?,?,?)",
            (fid, *values),
        ).lastrowid
    else:
        prior = repair.rows(
            db, "SELECT * FROM family_members WHERE id=? AND family_id=?", (mid, fid)
        )
        if not prior or data["lexeme_id"] != prior[0]["lexeme_id"]:
            raise LookupError("Membership no longer exists")
        if data.get("revision") != repair.fingerprint(prior[0]):
            raise ValueError("Membership changed; reload before saving")
        db.execute(
            "UPDATE family_members SET lexeme_id=?,branch=?,prefix=?,usage_note=?,origin=?,model=?,reviewed=? WHERE id=?",
            (*values, mid),
        )
    return mid


def validate_proposal(source, proposal):
    if not isinstance(proposal, dict) or set(proposal) != {
        "family_key",
        "label",
        "description",
        "branch",
        "prefix",
        "usage_note",
        "parent_id",
        "reason",
        "confidence",
    }:
        raise ValueError("Invalid family proposal fields")
    if proposal["confidence"] not in ("high", "medium", "low"):
        raise ValueError("Invalid confidence")
    if proposal["family_key"] is None:
        if proposal["parent_id"] is not None:
            raise ValueError(
                "An unassigned word cannot have a proposed family derivation"
            )
    else:
        key(proposal["family_key"])
        text(proposal["label"], "family label", 150, True)
    for name, limit in [
        ("description", 2000),
        ("branch", 100),
        ("prefix", 40),
        ("usage_note", 1500),
        ("reason", 1000),
    ]:
        text(proposal[name], name, limit, name == "reason")
    parent = proposal["parent_id"]
    if parent is not None and (
        type(parent) is not int
        or parent not in {w["id"] for w in source["candidates"]}
        or parent == source["word"]["id"]
    ):
        raise ValueError(
            "Derivation parent must be one of the supplied candidate words"
        )
    return proposal


def prefix_key(prefix):
    """Compare ordered prefix chains, preserving boundaries and actual spellings."""
    value = unicodedata.normalize("NFC", prefix.strip().casefold())
    value = value.replace("‐", "-").replace("‑", "-").rstrip("-").strip()
    if re.fullmatch(r"[а-яё]+(?:(?:-?\s*\+\s*|-)[а-яё]+)*", value):
        return "+".join(re.findall("[а-яё]+", value))
    return value


def _check_automatic_branch(db, fid, proposal):
    prefix = prefix_key(proposal["prefix"])
    if not prefix:
        return
    branch = proposal["branch"].strip()
    if not branch:
        raise ValueError("A prefix was suggested without a family branch")
    existing = db.execute(
        """
        SELECT m.prefix FROM family_members m JOIN lexemes l ON l.id=m.lexeme_id
        WHERE m.family_id=? AND m.branch=? AND l.human_status!='hidden'
    """,
        (fid, branch),
    )
    if any(prefix_key(p) not in ("", prefix) for (p,) in existing):
        raise ValueError("Check the different prefixes proposed for this branch")


def apply_proposal(db, source, proposal, model, *, reviewed=False, origin="ai", enforce_branch=False):
    validate_proposal(source, proposal)
    current = revision(db, source["word"]["id"])
    if current != source["word"]:
        raise ValueError("Word or family membership changed; rescan before applying")
    parent = proposal["parent_id"]
    if parent is not None:
        before = next(w for w in source["candidates"] if w["id"] == parent)
        if word(db, parent) != before:
            raise ValueError("Derivation parent changed; rescan before applying")
    if proposal["family_key"] is None:
        return []
    existing = repair.rows(
        db,
        "SELECT * FROM word_families WHERE family_key=?",
        (key(proposal["family_key"]),),
    )
    if not reviewed or enforce_branch:
        _check_automatic_branch(db, existing[0]["id"] if existing else None, proposal)
        prefix = prefix_key(proposal["prefix"]).replace("+", "")
        if prefix and not current["lemma"].casefold().startswith(prefix):
            raise ValueError("Check prefix against the headword")
        if not prefix and parent is not None:
            base = next(w["lemma"] for w in source["candidates"] if w["id"] == parent)
            if current["lemma"] == "не" + base:
                raise ValueError("Check missing negative prefix and branch")
    if existing:
        fid = existing[0]["id"]
        # Family definitions supplied to the model must still be current.
        original = next((f for f in source["families"] if f["id"] == fid), None)
        if original is not None and original != existing[0]:
            raise ValueError("Family definition changed; rescan before applying")
    else:
        fid = save_family(
            db,
            {k: proposal[k] for k in ("family_key", "label", "description")},
            origin=origin,
            model=model,
        )
    created = []
    for wid in [source["word"]["id"]]:
        member = db.execute(
            "SELECT prefix,branch,usage_note FROM family_members WHERE family_id=? AND lexeme_id=?",
            (fid, wid),
        ).fetchone()
        if member:
            if (not reviewed or enforce_branch) and (
                prefix_key(member[0]) != prefix_key(proposal["prefix"])
                or member[1].strip() != proposal["branch"].strip()
                or (
                    proposal["usage_note"].strip()
                    and member[2].strip() != proposal["usage_note"].strip()
                )
            ):
                raise ValueError("Existing family placement or usage note differs")
            continue
        mid = save_member(
            db,
            fid,
            {
                "lexeme_id": wid,
                "branch": proposal["branch"] if wid == source["word"]["id"] else "",
                "prefix": proposal["prefix"] if wid == source["word"]["id"] else "",
                "usage_note": (
                    proposal["usage_note"] if wid == source["word"]["id"] else ""
                ),
            },
            origin=origin,
            model=model,
            reviewed=reviewed,
        )
        created.append(
            {
                "table": "family_members",
                "row": repair.rows(
                    db, "SELECT * FROM family_members WHERE id=?", (mid,)
                )[0],
            }
        )
    if parent is not None:
        # Direct derivation must stay acyclic and must not contradict an existing
        # reverse link. Aspect/paronym links never imply derivation.
        cycle = db.execute(
            """WITH RECURSIVE children(id) AS (
            SELECT target_lexeme_id FROM lexeme_relations WHERE source_lexeme_id=? AND relation_type='derivation'
            UNION SELECT r.target_lexeme_id FROM lexeme_relations r JOIN children c ON c.id=r.source_lexeme_id WHERE r.relation_type='derivation')
            SELECT 1 FROM children WHERE id=?""",
            (source["word"]["id"], parent),
        ).fetchone()
        if cycle:
            raise ValueError("Proposed derivation would create a cycle")
        if not db.execute(
            "SELECT 1 FROM lexeme_relations WHERE source_lexeme_id=? AND target_lexeme_id=? AND relation_type='derivation'",
            (parent, source["word"]["id"]),
        ).fetchone():
            rid = db.execute(
                "INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,relation_type,notes) VALUES(?,?,'derivation','AI family proposal')",
                (parent, source["word"]["id"]),
            ).lastrowid
            created.append(
                {
                    "table": "lexeme_relations",
                    "row": repair.rows(
                        db, "SELECT * FROM lexeme_relations WHERE id=?", (rid,)
                    )[0],
                }
            )
    return created


def undo_proposal(db, event):
    created = json.loads(event["created_records"])
    previous = [(event["id"], "pending", "", None)]
    if created and created[-1]["table"] == "review_group":
        marker = created.pop()
        owner = marker["row"]["id"]
        if owner != event["id"]:
            raise ValueError(f"Undo the consolidated family decision #{owner} first")
        previous = marker["row"]["previous"]
        for rid, *_ in previous:
            current = db.execute(
                "SELECT status,created_records FROM family_review_items WHERE id=?",
                (rid,),
            ).fetchone()
            if (
                not current
                or current[0] != "approved"
                or json.loads(current[1])[-1:] != [marker]
            ):
                raise ValueError("A consolidated family decision has changed")
    if created and created[-1]["table"] == "reverse_link":
        from . import relationships

        link = created.pop()["row"]
        rid = link["id"]
        if repair.rows(db, "SELECT * FROM lexeme_relations WHERE id=?", (rid,)) != [
            link
        ]:
            raise ValueError("The reversed link has since changed")
        a, b = link["target_lexeme_id"], link["source_lexeme_id"]
        relationships.check_change(db, a, b, "derivation", None, None, replacing=rid)
        db.execute(
            "UPDATE lexeme_relations SET source_lexeme_id=?,target_lexeme_id=? WHERE id=?",
            (a, b, rid),
        )
    for record in created:
        table = record["table"]
        if table not in {"family_members", "lexeme_relations"} or repair.rows(
            db, f"SELECT * FROM {table} WHERE id=?", (record["row"]["id"],)
        ) != [record["row"]]:
            raise ValueError(
                "A saved family or derivation was edited; Undo would discard later work"
            )
    for record in reversed(created):
        db.execute(f"DELETE FROM {record['table']} WHERE id=?", (record["row"]["id"],))
    for rid, status, reviewer, reviewed_at in previous:
        db.execute(
            "UPDATE family_review_items SET status=?,created_records='[]',reviewer=?,reviewed_at=? WHERE id=?",
            (status, reviewer, reviewed_at, rid),
        )


def relation_origins(db, ids):
    """Only exact saved AI decisions prove origin; edits invalidate that proof."""
    if not ids or not installed(db):
        return {}
    marks = ",".join("?" for _ in ids)
    current = {
        r["id"]: r
        for r in repair.rows(
            db, f"SELECT * FROM lexeme_relations WHERE id IN ({marks})", ids
        )
    }
    targets = sorted({r["target_lexeme_id"] for r in current.values()})
    if not targets:
        return {}
    marks = ",".join("?" for _ in targets)
    proofs = repair.rows(
        db,
        f"SELECT status,created_records FROM family_review_items WHERE lexeme_id IN ({marks}) AND status IN ('approved','auto_applied')",
        targets,
    )
    result = {}
    for proof in proofs:
        for record in json.loads(proof["created_records"]):
            row = record["row"]
            if record["table"] == "lexeme_relations" and current.get(row["id"]) == row:
                result[row["id"]] = {
                    "origin": "ai",
                    "reviewed": proof["status"] == "approved",
                }
    return result
