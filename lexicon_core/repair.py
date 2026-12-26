"""Versioned, transactional lexicon repair and private recovery.

No Django or model-provider dependencies. Callers own the transaction.
"""

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone

VERSION = 10


def upgrade_attribution(db):
    from . import book_refs

    if not db.execute("SELECT 1 FROM _rx_versions WHERE version=9").fetchone():
        upgrade_usage(db)
        db.execute("INSERT INTO _rx_versions VALUES(9,?)", (now(),))
    book_refs.install_attestations(db)


def upgrade_usage(db):
    # Keep the complete previous verdict without occupying the unique key
    # for a new, independently verified witness for this same revision.
    db.execute("INSERT OR IGNORE INTO _rx_versions VALUES(8,?)", (now(),))
    db.execute("""CREATE TABLE IF NOT EXISTS _rx_retired_expression_checks AS
                  SELECT * FROM lexeme_book_checks WHERE 0""")
    where = " WHERE model='deterministic:shared-expression-v1' AND decision='present'"
    db.execute("INSERT INTO _rx_retired_expression_checks SELECT * FROM lexeme_book_checks" + where)
    db.execute("DELETE FROM lexeme_book_checks" + where)
    db.execute("""CREATE TABLE IF NOT EXISTS _rx_usage_keep(
        lexeme_id INTEGER NOT NULL REFERENCES lexemes(id) ON DELETE CASCADE,
        lemma TEXT NOT NULL,pos TEXT NOT NULL,entry_type TEXT NOT NULL,
        PRIMARY KEY(lexeme_id,lemma,pos,entry_type))""")
    db.execute("""CREATE TABLE IF NOT EXISTS _rx_usage_labels(
        lexeme_id INTEGER PRIMARY KEY REFERENCES lexemes(id) ON DELETE CASCADE,
        lemma TEXT NOT NULL,pos TEXT NOT NULL,entry_type TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('person','organization','title','geography')),
        meanings TEXT NOT NULL, page_id INTEGER NOT NULL, witness TEXT NOT NULL,
        reason TEXT NOT NULL,model TEXT NOT NULL,run_id TEXT NOT NULL,
        coverage TEXT NOT NULL, guard TEXT NOT NULL)""")



def install_names(db):
    db.execute("""CREATE TABLE IF NOT EXISTS lexeme_names(
        lexeme_id INTEGER PRIMARY KEY REFERENCES lexemes(id) ON DELETE CASCADE,
        lemma TEXT NOT NULL,pos TEXT NOT NULL,entry_type TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('person','organization','geography')),
        model TEXT NOT NULL,run_id TEXT NOT NULL)""")


PRIVATE_PREFIX = "_rx_"
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS source_media(id INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id INTEGER NOT NULL REFERENCES books(id),page_id INTEGER REFERENCES pages(id),
    source_key TEXT NOT NULL,digest TEXT NOT NULL,mime TEXT NOT NULL)""",
    "CREATE UNIQUE INDEX IF NOT EXISTS source_media_key ON source_media(book_id,COALESCE(page_id,-1),source_key)",
    "CREATE TABLE IF NOT EXISTS _rx_review_undo(kind TEXT NOT NULL,item_id INTEGER NOT NULL,previous_status TEXT NOT NULL,created_relation TEXT NOT NULL,PRIMARY KEY(kind,item_id))",
    "CREATE TABLE IF NOT EXISTS _rx_versions(version INTEGER PRIMARY KEY,applied_at TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS _rx_recovery(
      id INTEGER PRIMARY KEY AUTOINCREMENT,subject TEXT NOT NULL,actor TEXT NOT NULL,
      reason TEXT NOT NULL,snapshot TEXT NOT NULL,identity TEXT NOT NULL DEFAULT '{}',dependencies TEXT NOT NULL DEFAULT '[]',
      status TEXT NOT NULL DEFAULT 'available',created_at TEXT NOT NULL,restored_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS _rx_deleted(
      lemma TEXT NOT NULL,pos TEXT NOT NULL,recovery_id INTEGER NOT NULL,
      PRIMARY KEY(lemma,pos))""",
    """CREATE TABLE IF NOT EXISTS content_origins(
      record_type TEXT NOT NULL,record_id INTEGER NOT NULL,origin TEXT NOT NULL,
      model TEXT NOT NULL DEFAULT '',run_id TEXT NOT NULL DEFAULT '',
      content_hash TEXT NOT NULL,reviewed_hash TEXT,reviewed_by TEXT,reviewed_at TEXT,
      PRIMARY KEY(record_type,record_id))""",
    """CREATE TABLE IF NOT EXISTS example_patterns(
      example_id INTEGER NOT NULL REFERENCES examples(id) ON DELETE CASCADE,
      pattern_id INTEGER NOT NULL REFERENCES patterns(id) ON DELETE CASCADE,
      example_hash TEXT NOT NULL,pattern_hash TEXT NOT NULL,model TEXT NOT NULL DEFAULT '',
      PRIMARY KEY(example_id,pattern_id))""",
    """CREATE TABLE IF NOT EXISTS _rx_evidence(
      lexeme_id INTEGER NOT NULL,page_id INTEGER NOT NULL,surface TEXT NOT NULL,
      fingerprint TEXT NOT NULL,decision TEXT NOT NULL,reason TEXT NOT NULL,model TEXT NOT NULL,
      PRIMARY KEY(lexeme_id,page_id,surface))""",
    """CREATE TABLE IF NOT EXISTS quality_issues(sense_id INTEGER NOT NULL REFERENCES senses(id) ON DELETE CASCADE,fingerprint TEXT NOT NULL,issues TEXT NOT NULL,model TEXT NOT NULL,PRIMARY KEY(sense_id,fingerprint))""",
    """CREATE TABLE IF NOT EXISTS _rx_evidence_candidates(
      lexeme_id INTEGER NOT NULL REFERENCES lexemes(id) ON DELETE CASCADE,
      page_id INTEGER NOT NULL REFERENCES pages(id),surface TEXT NOT NULL,context TEXT NOT NULL,count INTEGER NOT NULL,
      PRIMARY KEY(lexeme_id,page_id,surface))""",
    """CREATE TABLE IF NOT EXISTS lexeme_redirects(old_id INTEGER PRIMARY KEY,new_id INTEGER NOT NULL REFERENCES lexemes(id) ON DELETE CASCADE)""",
    """CREATE TABLE IF NOT EXISTS lexeme_metadata(
      lexeme_id INTEGER PRIMARY KEY REFERENCES lexemes(id) ON DELETE CASCADE,
      category TEXT NOT NULL DEFAULT '',expansion TEXT NOT NULL DEFAULT '',
      reading TEXT NOT NULL DEFAULT '')""",
    """CREATE TRIGGER IF NOT EXISTS active_lexemes_insert BEFORE INSERT ON lexemes
      WHEN NEW.human_status='hidden' BEGIN SELECT RAISE(ABORT,'Use deletion with Undo'); END""",
    """CREATE TRIGGER IF NOT EXISTS active_lexemes_update BEFORE UPDATE OF human_status ON lexemes
      WHEN NEW.human_status='hidden' BEGIN SELECT RAISE(ABORT,'Use deletion with Undo'); END""",
    """CREATE TRIGGER IF NOT EXISTS deleted_identity_guard BEFORE INSERT ON lexemes
      WHEN EXISTS(SELECT 1 FROM _rx_deleted WHERE lemma=NEW.lemma AND CASE pos WHEN 'INFN' THEN 'VERB' WHEN 'PRON' THEN 'NPRO' ELSE pos END = CASE NEW.pos WHEN 'INFN' THEN 'VERB' WHEN 'PRON' THEN 'NPRO' ELSE NEW.pos END)
      BEGIN SELECT RAISE(ABORT,'Deleted identity requires Undo'); END""",
    """CREATE TRIGGER IF NOT EXISTS deleted_identity_update_guard BEFORE UPDATE OF lemma,pos ON lexemes
      WHEN EXISTS(SELECT 1 FROM _rx_deleted WHERE lemma=NEW.lemma AND CASE pos WHEN 'INFN' THEN 'VERB' WHEN 'PRON' THEN 'NPRO' ELSE pos END = CASE NEW.pos WHEN 'INFN' THEN 'VERB' WHEN 'PRON' THEN 'NPRO' ELSE NEW.pos END)
      BEGIN SELECT RAISE(ABORT,'Deleted identity requires Undo'); END""",
    """CREATE TRIGGER IF NOT EXISTS example_pattern_parent BEFORE INSERT ON example_patterns
      WHEN (SELECT sense_id FROM examples WHERE id=NEW.example_id)
        != (SELECT sense_id FROM patterns WHERE id=NEW.pattern_id)
      BEGIN SELECT RAISE(ABORT,'Example and pattern must share a meaning'); END""",
)


def now():
    return datetime.now(timezone.utc).isoformat()


def quote(value):
    return '"' + value.replace('"', '""') + '"'


def rows(db, sql, params=()):
    cur = db.execute(sql, params)
    names = [c[0] for c in cur.description or []]
    return [dict(zip(names, tuple(r))) for r in cur.fetchall()]


def installed(db):
    return bool(
        db.execute("SELECT 1 FROM sqlite_master WHERE name='_rx_versions'").fetchone()
    )


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def record_content(table, row):
    fields = {
        "senses": ("meaning", "description"),
        "examples": ("russian", "english"),
        "patterns": ("pattern",),
        "constructions": ("pattern", "meaning", "grammar"),
        "construction_examples": ("russian", "english"),
    }[table]
    return {key: row[key] for key in fields}


def origin(db, table, record, origins=None):
    content_hash = fingerprint(record_content(table, record))
    if origins is None:
        found = rows(
            db,
            "SELECT * FROM content_origins WHERE record_type=? AND record_id=?",
            (table, record["id"]),
        )
        item = found[0] if found else None
    else:
        item = origins.get((table, record["id"]))
    if not item:
        return {"origin": "unknown", "reviewed": False}
    return {
        "origin": item["origin"] if item["content_hash"] == content_hash else "unknown",
        "reviewed": item["reviewed_hash"] == content_hash,
        "model": item["model"],
    }


def set_origin(db, table, record_id, source, model="", run_id=""):
    record = rows(db, f"SELECT * FROM {quote(table)} WHERE id=?", (record_id,))[0]
    db.execute(
        """INSERT INTO content_origins(record_type,record_id,origin,model,run_id,content_hash)
      VALUES(?,?,?,?,?,?) ON CONFLICT(record_type,record_id) DO UPDATE SET
      origin=excluded.origin,model=excluded.model,run_id=excluded.run_id,
      content_hash=excluded.content_hash,reviewed_hash=NULL,reviewed_by=NULL,reviewed_at=NULL""",
        (
            table,
            record_id,
            source,
            model,
            run_id,
            fingerprint(record_content(table, record)),
        ),
    )


def suppressed(db, lemma, pos):
    return installed(db) and bool(
        db.execute(
            "SELECT 1 FROM _rx_deleted WHERE lemma=? AND CASE pos WHEN 'INFN' THEN 'VERB' WHEN 'PRON' THEN 'NPRO' ELSE pos END = ?",
            (lemma, {"INFN": "VERB", "PRON": "NPRO"}.get(pos, pos)),
        ).fetchone()
    )


def dependency_snapshot(db, table, where, params):
    """Follow reverse foreign keys only; never remove a neighboring parent."""
    tables = [
        r["name"]
        for r in rows(
            db,
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'",
        )
        if not r["name"].startswith(PRIVATE_PREFIX)
        or r["name"] in {"_rx_evidence_candidates", "_rx_book_attestations"}
    ]
    links = []
    for child in tables:
        for fk in rows(db, f"PRAGMA foreign_key_list({quote(child)})"):
            links.append((child, fk["from"], fk["table"], fk["to"] or "id"))
    selected = {t: {} for t in tables}

    def add(t, records):
        changed = False
        for item in records:
            rid = item.pop("__rx_rowid")
            if rid not in selected[t]:
                selected[t][rid] = item
                changed = True
        return changed

    add(
        table,
        rows(
            db,
            f"SELECT rowid AS __rx_rowid,* FROM {quote(table)} WHERE {where}",
            params,
        ),
    )
    changed = True
    while changed:
        changed = False
        for child, col, parent, key in links:
            values = {
                r[key]
                for r in selected.get(parent, {}).values()
                if r.get(key) is not None
            }
            for value in values:
                changed = (
                    add(
                        child,
                        rows(
                            db,
                            f"SELECT rowid AS __rx_rowid,* FROM {quote(child)} WHERE {quote(col)}=?",
                            (value,),
                        ),
                    )
                    or changed
                )
    for kind in (
        "senses",
        "examples",
        "patterns",
        "constructions",
        "construction_examples",
    ):
        for record in selected.get(kind, {}).values():
            add(
                "content_origins",
                rows(
                    db,
                    "SELECT rowid AS __rx_rowid,* FROM content_origins WHERE record_type=? AND record_id=?",
                    (kind, record["id"]),
                ),
            )
    return {
        t: [{"rowid": rid, "values": v} for rid, v in data.items()]
        for t, data in selected.items()
        if data
    }


def remove(db, table, where, params, *, actor, reason, identity=None):
    if table not in {
        "lexemes",
        "constructions",
        "senses",
        "examples",
        "patterns",
        "lexeme_pages",
        "_rx_book_attestations",
        "lexeme_relations",
        "family_members",
    }:
        raise ValueError("Unsupported deletion")
    snapshot = dependency_snapshot(db, table, where, params)
    if not snapshot:
        raise ValueError("Record no longer exists")
    dependencies = []
    for name, records in snapshot.items():
        for fk in rows(db, f"PRAGMA foreign_key_list({quote(name)})"):
            parent, key = fk["table"], fk["to"] or "id"
            for record in records:
                value = record["values"].get(fk["from"])
                if value is None or any(
                    item["values"].get(key) == value
                    for item in snapshot.get(parent, [])
                ):
                    continue
                related = rows(
                    db, f"SELECT * FROM {quote(parent)} WHERE {quote(key)}=?", (value,)
                )
                dependencies.append(
                    {
                        "table": parent,
                        "key": key,
                        "value": value,
                        "hash": fingerprint(related),
                    }
                )
    event = db.execute(
        """INSERT INTO _rx_recovery(subject,actor,reason,snapshot,identity,dependencies,created_at)
        VALUES(?,?,?,?,?,?,?)""",
        (
            table,
            actor,
            reason,
            json.dumps(snapshot, ensure_ascii=False),
            json.dumps(identity or {}, ensure_ascii=False),
            json.dumps(dependencies, ensure_ascii=False),
            now(),
        ),
    ).lastrowid
    if table == "lexeme_pages" and actor not in {"quality-audit", "dictionary-audit"}:
        from . import book_refs
        if book_refs.has_table(db, book_refs.PRIOR):
            for record in snapshot.get("lexeme_pages", []):
                link = record["values"]
                key = tuple(link[k] for k in ("lexeme_id","page_id","surface"))
                db.execute("INSERT OR IGNORE INTO lexeme_book_prior VALUES(?,?,?,?,?,?,?,?)",
                           book_refs.prior_row(key, f"recovery:{event}", "rejected", reason,"human"))
    if identity:
        db.execute(
            "INSERT INTO _rx_deleted VALUES(?,?,?)",
            (identity["lemma"], identity["pos"], event),
        )
    db.execute("PRAGMA defer_foreign_keys=ON")
    for name, records in reversed(list(snapshot.items())):
        for item in records:
            db.execute(f"DELETE FROM {quote(name)} WHERE rowid=?", (item["rowid"],))
            if name in {
                "senses",
                "examples",
                "patterns",
                "constructions",
                "construction_examples",
            }:
                db.execute(
                    "DELETE FROM content_origins WHERE record_type=? AND record_id=?",
                    (name, item["values"]["id"]),
                )
    return event


def undo(db, event_id, actor, *, editor=False, quarantine=False):
    found = rows(
        db, "SELECT * FROM _rx_recovery WHERE id=? AND status='available'", (event_id,)
    )
    if not found:
        raise ValueError("Undo is no longer available")
    event = found[0]
    if not editor and event["actor"] != actor:
        raise ValueError("You may undo only your own decisions")
    snapshot = json.loads(event["snapshot"])
    for dependency in json.loads(event["dependencies"]):
        current = rows(
            db,
            f'SELECT * FROM {quote(dependency["table"])} WHERE {quote(dependency["key"])}=?',
            (dependency["value"],),
        )
        if fingerprint(current) != dependency["hash"]:
            raise ValueError(
                "A related record changed after deletion; nothing was restored"
            )
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    db.execute("PRAGMA defer_foreign_keys=ON")
    db.execute("DELETE FROM _rx_deleted WHERE recovery_id=?", (event_id,))
    ordered = []
    pending = set(snapshot)
    while pending:
        ready = [
            t
            for t in pending
            if not {
                r["table"] for r in rows(db, f"PRAGMA foreign_key_list({quote(t)})")
            }
            & (pending - {t})
        ]
        if not ready:
            raise ValueError("Cyclic recovery dependencies need manual repair")
        # Restore provenance before evidence/candidate triggers can create it.
        ordered.extend(sorted(ready, key=lambda t: (t != "lexeme_book_refs", t)))
        pending.difference_update(ready)
    if quarantine and event["subject"] != "lexemes":
        raise ValueError("Quarantine requires an entire word snapshot")
    for table in ordered:
        if quarantine and table in {"_rx_book_attestations", "lexeme_pages", "lexeme_book_checks", "_rx_evidence", "_rx_evidence_candidates"}:
            continue
        records = snapshot[table]
        for item in records:
            keys = [
                r["name"]
                for r in rows(db, f"PRAGMA table_info({quote(table)})")
                if r["pk"]
            ]
            condition = (
                " AND ".join(f"{quote(key)} IS ?" for key in keys)
                if keys
                else "rowid=?"
            )
            identity = (
                tuple(item["values"][key] for key in keys) if keys else (item["rowid"],)
            )
            if db.execute(
                f"SELECT 1 FROM {quote(table)} WHERE {condition}", identity
            ).fetchone():
                raise ValueError(
                    f"A {table} record changed or its identifier is occupied; nothing was restored"
                )
            values = dict(item["values"])
            if (
                table in {"lexemes", "constructions"}
                and values.get("human_status") == "hidden"
            ):
                values["human_status"] = "unreviewed"
            cols = list(values)
            try:
                db.execute(
                    f'INSERT INTO {quote(table)} ({",".join(quote(c) for c in cols)}) VALUES({",".join("?" for _ in cols)})',
                    tuple(values[c] for c in cols),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(
                    "Restoration conflicts with current data; nothing was restored"
                ) from exc
    if db.execute("PRAGMA foreign_key_check").fetchall():
        raise ValueError(
            "A related record was deleted; restoration needs that record first"
        )
    if quarantine:
        # Original rows remain intact in the recovery history. Old attestations
        # are leads only. Preserve rejections even if the word is reinstated.
        for table in ("lexeme_pages", "lexeme_book_checks", "_rx_evidence_candidates"):
            for item in snapshot.get(table, []):
                v = item["values"]
                link = (v["lexeme_id"], v["page_id"], v["surface"])
                db.execute("INSERT OR IGNORE INTO lexeme_book_refs VALUES(?,?,?,'import')", link)
                if table == "lexeme_book_checks" and v["decision"] != "present":
                    cols = ",".join(quote(k) for k in v)
                    db.execute(f"INSERT INTO lexeme_book_checks({cols}) VALUES({','.join('?' for _ in v)})", tuple(v.values()))
    if event["subject"] == "lexeme_pages":
        for restored in snapshot.get("lexeme_pages", []):
            link = restored["values"]
            key = (link["lexeme_id"], link["page_id"], link["surface"])
            db.execute(
                "INSERT OR REPLACE INTO _rx_evidence VALUES(?,?,?,?,?,?,?)",
                (
                    *key,
                    evidence_revision(db, *key),
                    "human_keep",
                    "Restored through Undo",
                    "",
                ),
            )
    db.execute("DELETE FROM _rx_deleted WHERE recovery_id=?", (event_id,))
    from . import book_refs
    if book_refs.has_table(db, book_refs.PRIOR):
        db.execute("DELETE FROM lexeme_book_prior WHERE fingerprint=? AND model='human'", (f"recovery:{event_id}",))
    db.execute(
        "UPDATE _rx_recovery SET status='restored',restored_at=? WHERE id=?",
        (now(), event_id),
    )
    return {"id": event_id, "restored": True}


def migrate(db):
    """Run with no open transaction. Foreign keys are checked before committing."""
    if (
        installed(db)
        and db.execute(
            "SELECT 1 FROM _rx_versions WHERE version=?", (VERSION,)
        ).fetchone()
    ):
        return {"version": VERSION, "changed": False}
    # Later upgrades must not repeat the original purge, provenance reset, or
    # review snapshot refresh. Preserve all work completed since core version 1.
    from .paronym_explanations import upgrade as upgrade_paronyms
    from .families import install as install_families
    from .book_refs import install as install_book_refs
    from .reference_review import install as install_reference_review
    from .lexical import install as install_lexical

    if (
        installed(db)
        and db.execute("SELECT 1 FROM _rx_versions WHERE version=1").fetchone()
    ):
        try:
            db.execute("BEGIN IMMEDIATE")
            book_references = {}
            if not db.execute("SELECT 1 FROM _rx_versions WHERE version=5").fetchone():
                if not db.execute("SELECT 1 FROM _rx_versions WHERE version=2").fetchone():
                    upgrade_paronyms(db)
                    db.execute("INSERT INTO _rx_versions VALUES(2,?)", (now(),))
                install_families(db)
                if not db.execute("SELECT 1 FROM _rx_versions WHERE version=3").fetchone():
                    db.execute("INSERT INTO _rx_versions VALUES(3,?)", (now(),))
                book_references = install_book_refs(db)
                db.execute("INSERT OR IGNORE INTO _rx_versions VALUES(4,?)", (now(),))
                db.execute("INSERT INTO _rx_versions VALUES(5,?)", (now(),))
            if not db.execute("SELECT 1 FROM _rx_versions WHERE version=6").fetchone():
                install_reference_review(db)
                db.execute("INSERT INTO _rx_versions VALUES(6,?)", (now(),))
            install_names(db)
            db.execute("INSERT OR IGNORE INTO _rx_versions VALUES(7,?)", (now(),))
            install_lexical(db)
            upgrade_attribution(db)
            db.execute("INSERT INTO _rx_versions VALUES(?,?)", (VERSION, now()))
            if db.execute("PRAGMA foreign_key_check").fetchall():
                raise ValueError("Migration introduced foreign key violations")
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Migration failed SQLite integrity check")
            db.commit()
        except Exception:
            db.rollback()
            raise
        return {"version": VERSION, "changed": True, "book_references": book_references}
    db.execute("PRAGMA foreign_keys=OFF")
    try:
        db.execute("BEGIN IMMEDIATE")
        views = rows(db, "SELECT name,sql FROM sqlite_master WHERE type='view'")
        for view in views:
            db.execute(f'DROP VIEW {quote(view["name"])}')
        triggers = rows(db, "SELECT name,sql FROM sqlite_master WHERE type='trigger'")
        for trigger in triggers:
            db.execute(f'DROP TRIGGER {quote(trigger["name"])}')
        # AUTOINCREMENT reserves deleted URL/record IDs, even at the end of a table.
        for table in rows(
            db,
            "SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'",
        ):
            name, sql = table["name"], table["sql"]
            if not re.search(
                r"\bid\s+INTEGER\s+PRIMARY\s+KEY\b(?!\s+AUTOINCREMENT)", sql, re.I
            ):
                continue
            indexes = rows(
                db,
                "SELECT sql FROM sqlite_master WHERE tbl_name=? AND type='index' AND sql IS NOT NULL",
                (name,),
            )
            temporary = "_rx_upgrade_" + name
            altered = re.sub(
                r"\bid\s+INTEGER\s+PRIMARY\s+KEY\b",
                "id INTEGER PRIMARY KEY AUTOINCREMENT",
                sql,
                count=1,
                flags=re.I,
            )
            start = altered.index("(")
            db.execute(f"CREATE TABLE {quote(temporary)} " + altered[start:])
            db.execute(f"INSERT INTO {quote(temporary)} SELECT * FROM {quote(name)}")
            db.execute(f"DROP TABLE {quote(name)}")
            db.execute(f"ALTER TABLE {quote(temporary)} RENAME TO {quote(name)}")
            for index in indexes:
                db.execute(index["sql"])
        for view in views:
            db.execute(view["sql"])
        for trigger in triggers:
            db.execute(trigger["sql"])
        for statement in SCHEMA:
            db.execute(statement)
        from .review_schema import RELATIONSHIP_SCHEMA

        for statement in RELATIONSHIP_SCHEMA.split(";"):
            if statement.strip():
                db.execute(statement)
        for table in ("senses", "examples", "patterns"):
            for record in rows(db, f"SELECT * FROM {table}"):
                set_origin(db, table, record["id"], "unknown")
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='relationship_review_items'"
        ).fetchone():
            columns = {
                r["name"]
                for r in rows(db, "PRAGMA table_info(relationship_review_items)")
            }
            if "source_snapshot" not in columns:
                db.execute(
                    "ALTER TABLE relationship_review_items ADD COLUMN source_snapshot TEXT NOT NULL DEFAULT ''"
                )
            for item in rows(
                db,
                "SELECT id,source_lexeme_id,target_lexeme_id FROM relationship_review_items",
            ):
                db.execute(
                    "UPDATE relationship_review_items SET source_snapshot=? WHERE id=?",
                    (
                        json.dumps(
                            pair_evidence(
                                db, item["source_lexeme_id"], item["target_lexeme_id"]
                            ),
                            ensure_ascii=False,
                            sort_keys=True,
                        ),
                        item["id"],
                    ),
                )
        for table in ("paronym_review_items", "relationship_review_items"):
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE name=?", (table,)
            ).fetchone():
                columns = {
                    r["name"] for r in rows(db, f"PRAGMA table_info({quote(table)})")
                }
                for column in ("confidence", "reviewer"):
                    if column not in columns:
                        db.execute(
                            f"ALTER TABLE {quote(table)} ADD COLUMN {quote(column)} TEXT NOT NULL DEFAULT ''"
                        )
        removed = 0
        for record in rows(
            db, "SELECT id,lemma,pos FROM lexemes WHERE human_status='hidden'"
        ):
            remove(
                db,
                "lexemes",
                "id=?",
                (record["id"],),
                actor="migration",
                reason="Previously hidden entry",
                identity=record,
            )
            removed += 1
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='constructions'"
        ).fetchone():
            for record in rows(
                db, "SELECT id FROM constructions WHERE human_status='hidden'"
            ):
                remove(
                    db,
                    "constructions",
                    "id=?",
                    (record["id"],),
                    actor="migration",
                    reason="Previously hidden construction",
                )
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='constructions'"
        ).fetchone():
            for operation, suffix in (
                ("INSERT", "insert"),
                ("UPDATE OF human_status", "update"),
            ):
                db.execute(
                    f"CREATE TRIGGER IF NOT EXISTS active_constructions_{suffix} BEFORE {operation} ON constructions WHEN NEW.human_status='hidden' BEGIN SELECT RAISE(ABORT,'Use deletion with Undo'); END"
                )
        normalized = normalize_legacy(db)
        for item in rows(
            db,
            "SELECT id,source_lexeme_id,target_lexeme_id FROM relationship_review_items",
        ):
            db.execute(
                "UPDATE relationship_review_items SET source_snapshot=? WHERE id=?",
                (
                    json.dumps(
                        pair_evidence(
                            db, item["source_lexeme_id"], item["target_lexeme_id"]
                        ),
                        ensure_ascii=False,
                        sort_keys=True,
                    ),
                    item["id"],
                ),
            )
        db.execute("INSERT INTO _rx_versions VALUES(1,?)", (now(),))
        upgrade_paronyms(db)
        db.execute("INSERT INTO _rx_versions VALUES(2,?)", (now(),))
        install_families(db)
        db.execute("INSERT INTO _rx_versions VALUES(3,?)", (now(),))
        book_references = install_book_refs(db)
        db.execute("INSERT OR IGNORE INTO _rx_versions VALUES(4,?)", (now(),))
        db.execute("INSERT INTO _rx_versions VALUES(5,?)", (now(),))
        if not db.execute("SELECT 1 FROM _rx_versions WHERE version=6").fetchone():
            install_reference_review(db)
            db.execute("INSERT INTO _rx_versions VALUES(6,?)", (now(),))
        install_names(db)
        db.execute("INSERT OR IGNORE INTO _rx_versions VALUES(7,?)", (now(),))
        install_lexical(db)
        upgrade_attribution(db)
        db.execute("INSERT INTO _rx_versions VALUES(?,?)", (VERSION, now()))
        if db.execute("PRAGMA foreign_key_check").fetchall():
            raise ValueError("Migration introduced foreign key violations")
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Migration failed SQLite integrity check")
        db.commit()
        return {
            "version": VERSION,
            "changed": True,
            "deleted_legacy_entries": removed,
            "normalized_aliases": normalized,
            "book_references": book_references,
        }
    except Exception:
        db.rollback()
        raise
    finally:
        db.execute("PRAGMA foreign_keys=ON")


def pair_evidence(db, a, b):
    result = []
    for wid in (a, b):
        found = rows(
            db,
            "SELECT id,lemma,pos,aspect,entry_type,human_status FROM lexemes WHERE id=?",
            (wid,),
        )
        if not found:
            result.append(None)
            continue
        item = found[0]
        item["deleted"] = item.pop("human_status") == "hidden"
        item["senses"] = rows(
            db,
            "SELECT id,meaning,description FROM senses WHERE lexeme_id=? AND active=1 ORDER BY id",
            (wid,),
        )
        result.append(item)
    return result


def normalize_legacy(db):
    count = 0
    for item in rows(
        db,
        "SELECT * FROM lexemes WHERE pos IN ('INFN','PRON') AND human_status!='hidden' ORDER BY id",
    ):
        canonical = {"INFN": "VERB", "PRON": "NPRO"}[item["pos"]]
        matches = rows(
            db,
            "SELECT * FROM lexemes WHERE lemma=? AND pos=?",
            (item["lemma"], canonical),
        )
        if not matches:
            db.execute("UPDATE lexemes SET pos=? WHERE id=?", (canonical, item["id"]))
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='lexeme_forms'"
            ).fetchone():
                db.execute(
                    "UPDATE lexeme_forms SET pos_at_generation=? WHERE lexeme_id=? AND pos_at_generation=?",
                    (canonical, item["id"], item["pos"]),
                )
            count += 1
            continue
        target = matches[0]
        # Move child identities; preserve meanings and notes instead of discarding them.
        for relation in rows(
            db,
            "SELECT id FROM lexeme_relations WHERE (source_lexeme_id=? AND target_lexeme_id=?) OR (source_lexeme_id=? AND target_lexeme_id=?)",
            (item["id"], target["id"], target["id"], item["id"]),
        ):
            remove(
                db,
                "lexeme_relations",
                "id=?",
                (relation["id"],),
                actor="migration",
                reason="Self-link removed during lexical alias merge",
            )
        tables = [
            r["name"]
            for r in rows(
                db,
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'",
            )
            if not r["name"].startswith(PRIVATE_PREFIX)
        ]
        for table in tables:
            for fk in rows(db, f"PRAGMA foreign_key_list({quote(table)})"):
                if fk["table"] == "lexemes":
                    db.execute(
                        f'UPDATE OR IGNORE {quote(table)} SET {quote(fk["from"])}=? WHERE {quote(fk["from"])}=?',
                        (target["id"], item["id"]),
                    )
        if item["notes"] and item["notes"] not in target["notes"]:
            db.execute(
                "UPDATE lexemes SET notes=? WHERE id=?",
                (target["notes"] + "\n\nMerged notes:\n" + item["notes"], target["id"]),
            )
        remove(
            db,
            "lexemes",
            "id=?",
            (item["id"],),
            actor="migration",
            reason="Merged duplicate lexical alias",
        )
        db.execute(
            "INSERT INTO lexeme_redirects VALUES(?,?)", (item["id"], target["id"])
        )
        count += 1
    # Deduplicate identical edges in canonical direction, retaining note text.
    seen = {}
    for relation in rows(db, "SELECT * FROM lexeme_relations ORDER BY id"):
        a, b = relation["source_lexeme_id"], relation["target_lexeme_id"]
        sa, sb = relation["source_sense_id"], relation["target_sense_id"]
        if (
            relation["relation_type"]
            in {"aspect_pair", "synonym", "antonym", "related", "paronym"}
            and b < a
        ):
            a, b, sa, sb = b, a, sb, sa
        key = (a, b, relation["relation_type"], sa, sb)
        if key in seen:
            previous = seen[key]
            if relation["notes"] and relation["notes"] not in previous["notes"]:
                previous["notes"] += "\n" + relation["notes"]
                db.execute(
                    "UPDATE lexeme_relations SET notes=? WHERE id=?",
                    (previous["notes"], previous["id"]),
                )
            remove(
                db,
                "lexeme_relations",
                "id=?",
                (relation["id"],),
                actor="migration",
                reason="Duplicate scoped relationship",
            )
        else:
            db.execute(
                "UPDATE lexeme_relations SET source_lexeme_id=?,target_lexeme_id=?,source_sense_id=?,target_sense_id=? WHERE id=?",
                (a, b, sa, sb, relation["id"]),
            )
            seen[key] = relation
    return count


def evidence_revision(db, word_id, page_id, surface):
    return fingerprint(
        {
            "word": rows(
                db, "SELECT lemma,pos,entry_type FROM lexemes WHERE id=?", (word_id,)
            ),
            "meanings": rows(
                db,
                "SELECT meaning,description FROM senses WHERE lexeme_id=? AND active=1 ORDER BY id",
                (word_id,),
            ),
            "page": rows(db, "SELECT markdown FROM pages WHERE id=?", (page_id,)),
            "surface": surface,
        }
    )
