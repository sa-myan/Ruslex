"""Raw query boundaries: SQLite authorization, isolation and bounded results."""

import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from dictionary import query_console as query
from dictionary.paronym_data import SCHEMA as REVIEW_SCHEMA


class QueryConsoleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "lexicon #1?.db"
        with sqlite3.connect(self.path) as db:
            db.executescript("""
                CREATE TABLE lexemes(id INTEGER PRIMARY KEY,lemma TEXT,notes TEXT);
                CREATE TABLE senses(id INTEGER PRIMARY KEY,lexeme_id INTEGER,meaning TEXT);
                CREATE TABLE lexeme_relations(id INTEGER PRIMARY KEY,source_lexeme_id INTEGER,target_lexeme_id INTEGER,source_sense_id INTEGER,target_sense_id INTEGER,relation_type TEXT);
                INSERT INTO lexemes VALUES(1,'эффектный','Private note'),(2,'эффективный','Another note');
                INSERT INTO senses VALUES(1,1,'impressive'),(2,2,'effective');
                INSERT INTO lexeme_relations VALUES(1,1,2,1,2,'paronym');
            """)

    def test_paronym_preset_schema_and_normal_sql_features(self):
        result = query.execute(self.path, query.PARONYMS_SQL)
        self.assertEqual(
            result["rows"],
            [["эффектный", "эффективный", "impressive", "effective", 1, 2]],
        )
        schema = query.schema(self.path)
        self.assertEqual(schema["examples"][0]["sql"], query.PARONYMS_SQL)
        self.assertIn("lexemes", [t["name"] for t in schema["tables"]])
        self.assertIn(
            {"name": "lemma", "type": "TEXT"},
            next(t["columns"] for t in schema["tables"] if t["name"] == "lexemes"),
        )
        sql = "WITH found AS (SELECT * FROM lexemes WHERE lemma LIKE 'эфф%') SELECT count(*), max(id) FROM found"
        self.assertEqual(query.execute(self.path, sql)["rows"], [[2, 2]])
        self.assertEqual(
            query.execute(
                self.path, "SELECT lemma, row_number() OVER (ORDER BY id) FROM lexemes"
            )["rows"][1][1],
            2,
        )
        self.assertEqual(
            query.execute(self.path, "SELECT 'DROP;DELETE' /* keywords are data */;")[
                "rows"
            ],
            [["DROP;DELETE"]],
        )

    def test_writes_pragmas_attachments_extensions_and_multiple_statements_are_blocked(
        self,
    ):
        before = self.path.read_bytes()
        attempts = [
            "DELETE FROM lexemes",
            "UPDATE lexemes SET notes='lost'",
            "INSERT INTO lexemes VALUES(3,'x','') RETURNING id",
            "WITH x AS (SELECT 1) DELETE FROM lexemes RETURNING id",
            "CREATE TABLE stolen(x)",
            "CREATE TEMP TABLE stolen(x)",
            "DROP TABLE lexemes",
            "PRAGMA query_only=OFF",
            "PRAGMA writable_schema=ON",
            "PRAGMA table_info(lexemes)",
            "SELECT * FROM pragma_table_info('lexemes')",
            "ATTACH DATABASE ':memory:' AS auth",
            "SELECT load_extension('anything')",
            "SELECT writefile('stolen.txt','x')",
            "SELECT readfile('/etc/passwd')",
            "BEGIN",
            "SELECT 1; SELECT 2;",
            f"VACUUM INTO '{self.path.parent / 'stolen.db'}'",
        ]
        for sql in attempts:
            with self.subTest(sql=sql), self.assertRaises(query.QueryError):
                query.execute(self.path, sql)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse((self.path.parent / "stolen.db").exists())
        self.assertEqual(
            query.execute(self.path, "SELECT count(*) FROM lexemes")["rows"], [[2]]
        )

    def test_statistics_and_proposals_separate_pending_proposals_from_saved_links(self):
        self.assertEqual(len(query.schema(self.path)["examples"]), 1)
        with sqlite3.connect(self.path) as db:
            db.executescript(REVIEW_SCHEMA)
            db.execute("DELETE FROM lexeme_relations")
            db.execute(
                "INSERT INTO paronym_review_items(proposal_key,source_lexeme_id,target_lexeme_id,source_snapshot,reason,model,created_at) VALUES('test',1,2,'{}','Distinct meanings','test/model','2026-12-05')"
            )
        self.assertEqual(len(query.schema(self.path)["examples"]), 3)
        self.assertEqual(query.execute(self.path, query.PARONYMS_SQL)["row_count"], 0)
        metrics = dict(query.execute(self.path, query.PARONYM_STATS_SQL)["rows"])
        self.assertEqual(metrics["Saved paronym links"], 0)
        self.assertEqual(metrics["Staged AI proposals"], 1)
        self.assertEqual(metrics["Pending review"], 1)
        self.assertEqual(
            query.execute(self.path, query.PARONYM_PROPOSALS_SQL)["rows"][0],
            [
                "эффектный",
                "эффективный",
                "pending",
                "Distinct meanings",
                "test/model",
                0,
            ],
        )
        with sqlite3.connect(self.path) as db:
            db.execute(
                "UPDATE paronym_review_items SET review_status='approved',removed_synonyms='[{\"id\":8},{\"id\":9}]'"
            )
            db.execute("INSERT INTO lexeme_relations VALUES(2,2,1,2,1,'paronym')")
        metrics = dict(query.execute(self.path, query.PARONYM_STATS_SQL)["rows"])
        self.assertEqual(metrics["Saved paronym links"], 1)
        self.assertEqual(metrics["Approved"], 1)
        self.assertEqual(metrics["Pending review"], 0)
        self.assertEqual(metrics["Synonym links removed by approved decisions"], 2)
        self.assertEqual(
            query.execute(self.path, query.PARONYM_PROPOSALS_SQL)["rows"][0][-1], 1
        )

    def test_saved_pair_list_does_not_hide_relations_with_missing_headwords(self):
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT INTO lexeme_relations VALUES(2,99,1,NULL,NULL,'paronym')")
        rows = query.execute(self.path, query.PARONYMS_SQL)["rows"]
        self.assertEqual(len(rows), 2)
        self.assertIn([None, "эффектный", None, None, 99, 1], rows)

    def test_authentication_database_is_never_connected(self):
        with sqlite3.connect(self.path.parent / "admin.sqlite3") as db:
            db.executescript(
                "CREATE TABLE auth_user(password TEXT); INSERT INTO auth_user VALUES('private hash')"
            )
        with self.assertRaisesRegex(query.QueryError, "no such table"):
            query.execute(self.path, "SELECT * FROM auth_user")
        self.assertNotIn("auth_user", json.dumps(query.schema(self.path)))

    def test_row_and_result_size_caps_are_explicit(self):
        sql = "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<300) SELECT x FROM n"
        limited = query.execute(self.path, sql, 100)
        self.assertEqual(limited["row_count"], 100)
        self.assertEqual(limited["truncation_reason"], "row_limit")
        self.assertTrue(limited["truncated"])
        exact = query.execute(self.path, sql + " LIMIT 100", 100)
        self.assertFalse(exact["truncated"])
        with patch.object(query, "MAX_RESULT_BYTES", 2048):
            sized = query.execute(
                self.path,
                sql.replace("SELECT x FROM n", "SELECT printf('%0100d',x) FROM n"),
                100,
            )
        self.assertTrue(sized["truncated"])
        self.assertEqual(sized["truncation_reason"], "size_limit")
        self.assertLess(sized["row_count"], 100)

    def test_expensive_recursive_aggregate_is_interrupted_and_next_query_works(self):
        started = time.monotonic()
        with patch.object(query, "MAX_SECONDS", 0.02):
            with self.assertRaisesRegex(query.QueryError, "time limit"):
                query.execute(
                    self.path,
                    "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n) SELECT sum(x) FROM n",
                )
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(query.execute(self.path, "SELECT 42")["rows"], [[42]])

    def test_duplicate_columns_null_blob_large_integer_and_nonfinite_values(self):
        result = query.execute(
            self.path,
            "SELECT NULL AS value, '' AS value, X'00FF' AS value, 9223372036854775807 AS value, 1e999 AS value",
        )
        self.assertEqual(result["columns"], ["value"] * 5)
        self.assertEqual(
            result["rows"], [[None, "", "0x00ff", "9223372036854775807", "inf"]]
        )
        json.dumps(result, allow_nan=False)
        self.assertEqual(
            query.execute(self.path, "SELECT lemma FROM lexemes WHERE 0")["rows"], []
        )

    def test_invalid_inputs_are_rejected_without_creating_files(self):
        for sql in (
            None,
            [],
            23,
            "",
            " \n",
            "SELECT\x001",
            "SELECT '\ud800'",
            "-- no statement",
        ):
            with self.subTest(sql=sql), self.assertRaises(query.QueryError):
                query.execute(self.path, sql)
        for limit in (True, "20", 0, -1, 1001, None):
            with self.subTest(limit=limit), self.assertRaises(query.QueryError):
                query.execute(self.path, "SELECT 1", limit)
        with self.assertRaisesRegex(query.QueryError, "exceeds"):
            query.execute(self.path, "SELECT '" + "я" * query.MAX_SQL_BYTES + "'")
        missing = self.path.parent / "missing.db"
        with self.assertRaises(query.QueryError):
            query.execute(missing, "SELECT 1")
        self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
