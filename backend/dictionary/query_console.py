"""Restricted, bounded SQL reads on a separate lexicon-only SQLite connection."""

from contextlib import contextmanager
import json
import math
from pathlib import Path
import sqlite3
import time

MAX_SQL_BYTES = 20_000
MAX_ROWS = 1000
DEFAULT_ROWS = 200
MAX_RESULT_BYTES = 1_000_000
MAX_SECONDS = 2

PARONYMS_SQL = """SELECT
    a.lemma AS word_1,
    b.lemma AS word_2,
    sa.meaning AS meaning_1,
    sb.meaning AS meaning_2,
    r.source_lexeme_id AS word_1_id,
    r.target_lexeme_id AS word_2_id
FROM lexeme_relations AS r
LEFT JOIN lexemes AS a ON a.id = r.source_lexeme_id
LEFT JOIN lexemes AS b ON b.id = r.target_lexeme_id
LEFT JOIN senses AS sa ON sa.id = r.source_sense_id
LEFT JOIN senses AS sb ON sb.id = r.target_sense_id
WHERE r.relation_type = 'paronym'
ORDER BY a.lemma, b.lemma;"""

PARONYM_STATS_SQL = """SELECT 'Saved paronym links' AS statistic, COUNT(*) AS value
FROM lexeme_relations WHERE relation_type = 'paronym'
UNION ALL
SELECT 'Staged AI proposals', COUNT(*) FROM paronym_review_items
UNION ALL
SELECT 'Pending review', COUNT(*) FROM paronym_review_items WHERE review_status = 'pending'
UNION ALL
SELECT 'Deferred', COUNT(*) FROM paronym_review_items WHERE review_status = 'deferred'
UNION ALL
SELECT 'Approved', COUNT(*) FROM paronym_review_items WHERE review_status = 'approved'
UNION ALL
SELECT 'Rejected', COUNT(*) FROM paronym_review_items WHERE review_status = 'rejected'
UNION ALL
SELECT 'Synonym links removed by approved decisions',
       COALESCE(SUM(json_array_length(removed_synonyms)), 0)
FROM paronym_review_items WHERE review_status = 'approved';"""

PARONYM_PROPOSALS_SQL = """SELECT a.lemma AS word_1, b.lemma AS word_2,
       p.review_status, p.reason, p.model,
       EXISTS (
           SELECT 1 FROM lexeme_relations AS r
           WHERE r.relation_type = 'paronym'
             AND ((r.source_lexeme_id = p.source_lexeme_id AND r.target_lexeme_id = p.target_lexeme_id)
               OR (r.source_lexeme_id = p.target_lexeme_id AND r.target_lexeme_id = p.source_lexeme_id))
       ) AS pair_has_saved_paronym
FROM paronym_review_items AS p
LEFT JOIN lexemes AS a ON a.id = p.source_lexeme_id
LEFT JOIN lexemes AS b ON b.id = p.target_lexeme_id
ORDER BY p.review_status, a.lemma, b.lemma;"""

# A fresh connection has no application UDFs or loaded extensions. Default-deny
# functions as well, so filesystem/extension helpers never become query features.
FUNCTIONS = frozenset("""
abs avg char coalesce concat concat_ws count cume_dist date datetime dense_rank
first_value format glob group_concat hex ifnull iif instr json json_array
json_array_length json_error_position json_extract json_group_array json_group_object
json_insert json_object json_patch json_quote json_remove json_replace json_set
json_type json_valid julianday lag last_value lead length likelihood likely lower
ltrim like max min mod nth_value ntile nullif percent_rank printf quote random rank
replace round row_number rtrim sign sqlite_version strftime string_agg substr
substring sum time timediff total trim typeof unhex unicode unixepoch unlikely upper
""".split())


class QueryError(ValueError):
    pass


@contextmanager
def _connect(path: Path):
    db = sqlite3.connect(
        path.resolve().as_uri() + "?mode=ro",
        uri=True,
        timeout=0.25,
        isolation_level=None,
        cached_statements=0,
    )
    try:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=FILE")
        db.execute("PRAGMA cache_size=-2048")
        for category, value in (
            (sqlite3.SQLITE_LIMIT_LENGTH, MAX_RESULT_BYTES),
            (sqlite3.SQLITE_LIMIT_SQL_LENGTH, MAX_SQL_BYTES),
            (sqlite3.SQLITE_LIMIT_COLUMN, 100),
            (sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 50),
            (sqlite3.SQLITE_LIMIT_COMPOUND_SELECT, 20),
            (sqlite3.SQLITE_LIMIT_ATTACHED, 0),
            (sqlite3.SQLITE_LIMIT_VDBE_OP, 100_000),
            (sqlite3.SQLITE_LIMIT_LIKE_PATTERN_LENGTH, 1000),
            (sqlite3.SQLITE_LIMIT_WORKER_THREADS, 0),
        ):
            db.setlimit(category, value)
        yield db
    finally:
        db.close()


def _authorize(action, first, second, database, trigger):
    if action in {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE}:
        return sqlite3.SQLITE_OK
    # SQLite can omit the database name for column-free reads such as COUNT(*).
    if action == sqlite3.SQLITE_READ and (
        (database == "main" or (database is None and second == ""))
        and not (first or "").startswith("_rx_")
    ):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and (second or "").lower() in FUNCTIONS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _cell(value):
    if isinstance(value, bytes):
        return "0x" + value.hex()
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, int) and abs(value) > 2**53 - 1:
        return str(value)  # Preserve integers beyond JavaScript's exact range.
    return value


def execute(path: Path, sql: object, limit: object = DEFAULT_ROWS) -> dict:
    if not isinstance(sql, str) or not sql.strip() or "\x00" in sql:
        raise QueryError("Enter one SELECT or WITH query")
    try:
        sql_size = len(sql.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise QueryError("Query must contain valid Unicode text") from exc
    if sql_size > MAX_SQL_BYTES:
        raise QueryError(f"Query exceeds {MAX_SQL_BYTES:,} bytes")
    if type(limit) is not int or not 1 <= limit <= MAX_ROWS:
        raise QueryError(f"Row limit must be between 1 and {MAX_ROWS}")
    started = time.monotonic()
    deadline = started + MAX_SECONDS
    try:
        with _connect(path) as db:
            db.set_authorizer(_authorize)
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
            cursor = db.execute(sql)
            if cursor.description is None:
                raise QueryError(
                    "Only SELECT or WITH queries returning columns are allowed"
                )
            columns = [c[0] for c in cursor.description]
            # Reserve room for response keys/timing in the overall JSON payload.
            size = 512 + len(json.dumps(columns, ensure_ascii=False).encode("utf-8"))
            rows = []
            truncated = False
            reason = None
            for raw in cursor:
                if len(rows) >= limit:
                    truncated, reason = True, "row_limit"
                    break
                row = [_cell(v) for v in raw]
                size += (
                    len(
                        json.dumps(row, ensure_ascii=False, allow_nan=False).encode(
                            "utf-8"
                        )
                    )
                    + 2
                )
                if size > MAX_RESULT_BYTES:
                    truncated, reason = True, "size_limit"
                    break
                rows.append(row)
                if time.monotonic() > deadline:
                    raise QueryError(
                        "Query exceeded the time limit; simplify it or add a filter"
                    )
    except sqlite3.Error as exc:
        if time.monotonic() > deadline:
            raise QueryError(
                "Query exceeded the time limit; simplify it or add a filter"
            ) from exc
        if "authorized" in str(exc).lower() or "readonly" in str(exc).lower():
            raise QueryError(
                "Only read-only SELECT/WITH queries and supported SQL functions are allowed"
            ) from exc
        raise QueryError(str(exc)[:1000]) from exc
    except MemoryError as exc:
        raise QueryError(
            "Query exceeds the SQL complexity or value size limit"
        ) from exc
    return {
        "columns": columns,
        "rows": rows,
        "row_count": len(rows),
        "row_limit": limit,
        "truncated": truncated,
        "truncation_reason": reason,
        "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
    }


def schema(path: Path) -> dict:
    with _connect(path) as db:
        tables = []
        for (name,) in db.execute(
            "SELECT name FROM sqlite_schema WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' AND name NOT GLOB '_rx_*' ORDER BY name"
        ):
            quoted = '"' + name.replace('"', '""') + '"'
            columns = [
                {"name": row[1], "type": row[2]}
                for row in db.execute(f"PRAGMA table_info({quoted})")
            ]
            tables.append({"name": name, "columns": columns})
    examples = [{"name": "Saved paronym pairs", "sql": PARONYMS_SQL}]
    if any(table["name"] == "paronym_review_items" for table in tables):
        examples.extend(
            [
                {"name": "Paronym audit statistics", "sql": PARONYM_STATS_SQL},
                {"name": "Paronym proposals", "sql": PARONYM_PROPOSALS_SQL},
            ]
        )
    return {
        "tables": tables,
        "limits": {
            "max_rows": MAX_ROWS,
            "default_rows": DEFAULT_ROWS,
            "seconds": MAX_SECONDS,
            "result_bytes": MAX_RESULT_BYTES,
        },
        "examples": examples,
    }
