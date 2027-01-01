"""Extend SQLite relation checks while retaining rows, indexes, triggers and FKs."""

from __future__ import annotations

import re

CHECK = re.compile(
    r"CHECK\s*\(\s*[\"`]?relation_type[\"`]?\s+IN\s*\(([^)]*)\)\s*\)", re.I
)
TABLES = ("lexeme_relations", "relationship_review_items")


def extended_sql(sql: str) -> str:
    matches = list(CHECK.finditer(sql))
    if not matches:
        return sql  # A table without a closed relation CHECK already accepts paronyms.
    if len(matches) != 1:
        raise RuntimeError("Ambiguous relationship type constraint")
    values = re.findall(r"'([^']+)'", matches[0][1])
    if "paronym" in values:
        return sql
    if not {"aspect_pair", "synonym", "antonym", "derivation", "related"} <= set(
        values
    ):
        raise RuntimeError("Unexpected relationship type constraint")
    return CHECK.sub(
        "CHECK(relation_type IN ("
        + ",".join("'" + value + "'" for value in [*values, "paronym"])
        + "))",
        sql,
    )


def canonical_sql(sql: str) -> str:
    """Compare old/new import schemas across this specific additive type migration."""

    def normalize(match):
        values = re.findall(r"'([^']+)'", match[1])
        return (
            "CHECK(relation_type IN ("
            + ",".join("'" + x + "'" for x in sorted(set(values) - {"paronym"}))
            + "))"
        )

    normalized = CHECK.sub(normalize, sql)
    return re.sub(
        r'^CREATE TABLE ["`]?lexeme_relations["`]?',
        "CREATE TABLE lexeme_relations",
        normalized,
        flags=re.I,
    )


def needs_upgrade(db) -> bool:
    return any(
        extended_sql(row["sql"]) != row["sql"]
        for row in db.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name IN (?,?)", TABLES
        )
    )


def rebuild(db, table: str) -> None:
    if table not in TABLES:
        raise ValueError("Unsupported relation table")
    row = db.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    if row is None or extended_sql(row["sql"]) == row["sql"]:
        return
    original = row["sql"]
    objects = [
        item[0]
        for item in db.execute(
            "SELECT sql FROM sqlite_master WHERE tbl_name=? AND type IN ('index','trigger') AND sql IS NOT NULL ORDER BY type,name",
            (table,),
        )
    ]
    old_rows = [tuple(r) for r in db.execute(f'SELECT * FROM "{table}" ORDER BY id')]
    new_name = "__ruslex_new_" + table
    expression = (
        r'^CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?["`\[]?' + table + r'["`\]]?\s*\('
    )
    replacement, count = re.subn(
        expression,
        f'CREATE TABLE "{new_name}" (',
        extended_sql(original),
        count=1,
        flags=re.I,
    )
    if count != 1:
        raise RuntimeError("Unsupported relationship table definition")
    db.execute(replacement)
    db.execute(f'INSERT INTO "{new_name}" SELECT * FROM "{table}"')
    db.execute(f'DROP TABLE "{table}"')
    db.execute(f'ALTER TABLE "{new_name}" RENAME TO "{table}"')
    for definition in objects:
        db.execute(definition)
    if old_rows != [
        tuple(r) for r in db.execute(f'SELECT * FROM "{table}" ORDER BY id')
    ]:
        raise RuntimeError("Relationship migration changed existing rows")
