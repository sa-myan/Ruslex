"""Deletion, recovery, migration and quality contracts on disposable databases."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from lexicon_core import repair
from processing import quality
from backend.dictionary import query_console


class CoreRepairTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / "lexicon.db"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.executescript(
            (Path(__file__).parent / "fixtures/empty_lexicon_schema.sql").read_text()
        )
        self.db.executescript(
            """INSERT INTO lexemes(id,lemma,pos,human_status,notes) VALUES(1,'читать','VERB','kept','Human notes'),(2,'тайна','NOUN','hidden','Keep for recovery'),(3,'книга','NOUN','kept','');
        INSERT INTO senses(id,lexeme_id,meaning) VALUES(1,1,'read'),(2,2,'secret'),(3,3,'book');
        INSERT INTO books VALUES(1,'Book','');
        INSERT INTO pages VALUES(1,1,1,1,'Я читаю книгу. Том читает.','fixture');
        INSERT INTO patterns(id,sense_id,pattern) VALUES(1,1,'читать что?'),(2,1,'читать кому?');
        INSERT INTO examples(id,sense_id,russian,english) VALUES(1,1,'Я читаю книгу.','I am reading a book.');
        INSERT INTO lexeme_pages VALUES(1,1,'читаю','Я читаю книгу.',1);
        INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,relation_type) VALUES(1,3,'related');"""
        )
        self.result = repair.migrate(self.db)
        self.db.row_factory = sqlite3.Row

    def test_migration_deletes_hidden_preserves_notes_and_is_idempotent(self):
        self.assertIsNone(
            self.db.execute("SELECT id FROM lexemes WHERE id=2").fetchone()
        )
        self.assertEqual(
            self.db.execute("SELECT notes FROM lexemes WHERE id=1").fetchone()[0],
            "Human notes",
        )
        self.assertFalse(repair.migrate(self.db)["changed"])
        self.assertFalse(self.db.execute("PRAGMA foreign_key_check").fetchall())

    def test_delete_undo_dependency_graph_and_reserved_ids(self):
        with self.db:
            event = repair.remove(
                self.db,
                "lexemes",
                "id=?",
                (1,),
                actor="owner",
                reason="Test",
                identity={"lemma": "читать", "pos": "VERB"},
            )
        self.assertFalse(self.db.execute("SELECT 1 FROM senses WHERE id=1").fetchall())
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM lexemes").fetchone()[0], 1
        )
        with self.db:
            other = self.db.execute(
                "INSERT INTO lexemes(lemma,pos) VALUES('новый','ADJF')"
            ).lastrowid
        self.assertGreater(other, 3)
        with self.db:
            repair.undo(self.db, event, "owner")
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM patterns WHERE sense_id=1"
            ).fetchone()[0],
            2,
        )
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM lexeme_relations").fetchone()[0], 1
        )

    def test_deleted_identity_cannot_be_recreated_by_a_worker(self):
        self.assertTrue(repair.suppressed(self.db, "тайна", "NOUN"))
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute("INSERT INTO lexemes(lemma,pos) VALUES('тайна','NOUN')")
        with self.db:
            repair.undo(self.db, 1, "editor", editor=True)
        self.assertFalse(repair.suppressed(self.db, "тайна", "NOUN"))
        self.assertEqual(
            self.db.execute("SELECT human_status FROM lexemes WHERE id=2").fetchone()[
                0
            ],
            "unreviewed",
        )

    def test_undo_rejects_changed_neighbor_atomically(self):
        with self.db:
            event = repair.remove(
                self.db,
                "lexemes",
                "id=?",
                (1,),
                actor="owner",
                reason="Test",
                identity={"lemma": "читать", "pos": "VERB"},
            )
        with self.db:
            self.db.execute("UPDATE lexemes SET notes='Later human edit' WHERE id=3")
        with self.assertRaisesRegex(ValueError, "related record changed"), self.db:
            repair.undo(self.db, event, "owner")
        self.assertIsNone(
            self.db.execute("SELECT id FROM lexemes WHERE id=1").fetchone()
        )
        self.assertTrue(repair.suppressed(self.db, "читать", "VERB"))

    def test_undo_permissions(self):
        with self.assertRaisesRegex(ValueError, "own decisions"), self.db:
            repair.undo(self.db, 1, "stranger")

    def test_recovery_is_denied_to_sql_even_through_a_view(self):
        with self.db:
            self.db.execute(
                "CREATE VIEW indirect_recovery AS SELECT * FROM _rx_recovery"
            )
        for sql in (
            "SELECT * FROM _rx_recovery",
            "SELECT * FROM indirect_recovery",
            "SELECT * FROM _rx_deleted",
        ):
            with self.assertRaises(query_console.QueryError):
                query_console.execute(self.path, sql)
        names = {t["name"] for t in query_console.schema(self.path)["tables"]}
        self.assertNotIn("_rx_recovery", names)
        self.assertEqual(
            query_console.execute(self.path, "SELECT lemma FROM lexemes")["row_count"],
            2,
        )

    def test_cross_sense_pattern_link_is_rejected(self):
        with self.db:
            self.db.execute(
                "INSERT INTO examples(id,sense_id,russian) VALUES(2,3,'Книга.')"
            )
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute("INSERT INTO example_patterns VALUES(2,1,'a','b','test')")

    def test_origin_review_invalidates_when_content_changes(self):
        repair.set_origin(self.db, "examples", 1, "ai", "test/model")
        self.db.execute("UPDATE content_origins SET reviewed_hash=content_hash")
        example = repair.rows(self.db, "SELECT * FROM examples WHERE id=1")[0]
        self.assertEqual(repair.origin(self.db, "examples", example)["origin"], "ai")
        self.assertTrue(repair.origin(self.db, "examples", example)["reviewed"])
        self.db.execute("UPDATE examples SET russian='Другой пример.' WHERE id=1")
        self.assertFalse(
            repair.origin(
                self.db,
                "examples",
                repair.rows(self.db, "SELECT * FROM examples WHERE id=1")[0],
            )["reviewed"]
        )

    def test_quality_is_resumable_and_additive(self):
        self.db.commit()
        work = self.root / "quality"
        calls = []

        def provider(prompt, *args):
            calls.append(prompt)
            if "Review only the proposed examples" in prompt:
                return {"approved_indexes": [0]}
            item = json.loads(prompt.split("INPUT:\n", 1)[1])
            if not item["patterns"]:
                return {
                    "links": [],
                    "new_examples": [],
                    "issues": [],
                    "pattern_issues": [],
                }
            return {
                "links": [{"pattern_id": 1, "example_ids": [1]}],
                "new_examples": [
                    {
                        "russian": "Я читаю дочке книгу.",
                        "english": "I am reading my daughter a book.",
                        "pattern_ids": [1, 2],
                    }
                ],
                "issues": [],
                "pattern_issues": [],
            }

        first = quality.run(
            self.path, work, kind="examples", model="test/model", provider=provider
        )
        count = len(calls)
        again = quality.run(
            self.path, work, kind="examples", model="test/model", provider=provider
        )
        self.assertEqual(len(calls), count)
        self.assertEqual(again["remaining"], 0)
        applied = quality.apply(self.path, work, self.root / "backups", confirmed=True)
        self.assertEqual(applied["applied"]["new_examples"], 1)
        quality.apply(self.path, work, self.root / "backups", confirmed=True)
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM examples").fetchone()[0], 2
        )
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM example_patterns").fetchone()[0], 3
        )
        self.assertEqual(
            self.db.execute("SELECT notes FROM lexemes WHERE id=1").fetchone()[0],
            "Human notes",
        )

    def test_parallel_quality_examples_and_evidence_checkpoint_independently(self):
        import threading
        self.db.commit()
        with self.db:
            self.db.execute("INSERT INTO pages VALUES(2,1,2,2,'Вижу книгу.','fixture')")
            self.db.execute("INSERT INTO lexeme_pages VALUES(3,2,'книгу','Вижу книгу.',1)")
        before = self.path.read_bytes()
        for kind in ("examples", "evidence"):
            work = self.root / ("parallel-" + kind)
            gate = threading.Barrier(2, timeout=5)
            seen = []
            def provider(prompt, *args):
                item = json.loads(prompt.split("INPUT:\n", 1)[1])
                gate.wait()
                seen.append(item["key"])
                if kind == "examples":
                    return {"links": [], "new_examples": [], "issues": [], "pattern_issues": []}
                return {"decision": "remove", "confidence": "high", "excerpt": "", "reason": "Fixture"}
            result = quality.run(self.path, work, kind=kind, model="test/model",
                                 provider=provider, workers=2)
            self.assertEqual(result["remaining"], 0)
            self.assertEqual(len(set(seen)), 2)
            saved = {p: p.read_bytes() for p in work.glob("*-*.json")}
            again = quality.run(self.path, work, kind=kind, model="test/model",
                                provider=lambda *a: self.fail("Replayed a saved unit"), workers=3)
            self.assertEqual(again["remaining"], 0)
            self.assertEqual({p: p.read_bytes() for p in saved}, saved)
        self.assertEqual(self.path.read_bytes(), before)

    def test_book_quality_selection_does_not_reaudit_existing_meanings(self):
        self.db.commit()
        calls = []

        def provider(prompt, *args):
            item = json.loads(prompt.split("INPUT:\n", 1)[1])
            calls.append(item["sense"]["id"])
            return {"links": [], "new_examples": [], "issues": [], "pattern_issues": []}

        work = self.root / "selected-examples"
        quality.run(
            self.path,
            work,
            kind="examples",
            model="test/model",
            provider=provider,
            sense_ids={3},
        )
        self.assertEqual(calls, [3])
        quality.apply(self.path, work, self.root / "backups", confirmed=True)
        self.assertEqual(
            self.db.execute("SELECT russian FROM examples WHERE id=1").fetchone()[0],
            "Я читаю книгу.",
        )

    def test_current_database_cannot_accumulate_new_hidden_rows(self):
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute("UPDATE lexemes SET human_status='hidden' WHERE id=1")
        self.assertEqual(
            self.db.execute("SELECT notes FROM lexemes WHERE id=1").fetchone()[0],
            "Human notes",
        )

    def test_quality_evidence_rejects_invented_excerpt(self):
        item = quality.inputs(self.db, "evidence")[0]
        with self.assertRaisesRegex(ValueError, "verbatim"):
            quality.validate(
                item,
                {
                    "decision": "keep",
                    "confidence": "high",
                    "excerpt": "Этого предложения в книге нет.",
                    "reason": "test",
                },
                "evidence",
            )

    def test_bad_excerpt_is_deferred_and_the_evidence_audit_can_finish(self):
        with self.db:
            self.db.execute(
                "INSERT INTO pages VALUES(2,1,2,2,'Я вижу книгу на полке.','fixture')"
            )
            self.db.execute(
                "INSERT INTO lexeme_pages VALUES(3,2,'книгу','Я вижу книгу.',2)"
            )
        work = self.root / "quality"
        calls = []

        def provider(prompt, *_):
            item, _ = json.JSONDecoder().raw_decode(prompt.split("INPUT:\n", 1)[1])
            word_id = item["word"]["id"]
            calls.append(word_id)
            return {
                "decision": "keep",
                "confidence": "high",
                "excerpt": (
                    "Я читаю длинную книгу." if word_id == 1 else "Я вижу книгу на полке."
                ),
                "reason": "Test excerpt",
            }

        result = quality.run(
            self.path, work, kind="evidence", model="test/model", provider=provider
        )
        self.assertEqual(result["remaining"], 0)
        self.assertEqual(calls, [1, 1, 1, 3])
        quality.run(
            self.path, work, kind="evidence", model="test/model", provider=provider
        )
        self.assertEqual(calls, [1, 1, 1, 3])
        self.assertEqual(
            quality.plan(self.path, work)["proposals"],
            {"unresolved_excerpt": 1, "keep": 1},
        )

        quality.apply(self.path, work, self.root / "backups", confirmed=True)
        links = self.db.execute(
            "SELECT context,count FROM lexeme_pages ORDER BY lexeme_id"
        )
        self.assertEqual(
            [tuple(row) for row in links],
            [("Я читаю книгу.", 1), ("Я вижу книгу на полке.", 1)],
        )
        self.assertEqual(
            quality.plan(self.path, work)["proposals"], {"unresolved_excerpt": 1}
        )

    def test_bad_excerpt_for_staged_book_evidence_stays_private(self):
        with self.db:
            self.db.execute(
                "INSERT INTO _rx_evidence_candidates VALUES(3,1,'книгу','Я читаю книгу.',1)"
            )
        work = self.root / "book-quality"
        quality.run(
            self.path,
            work,
            kind="evidence",
            model="test/model",
            only_candidates=True,
            provider=lambda *_: {
                "decision": "keep",
                "confidence": "high",
                "excerpt": "Я читаю совсем другую книгу.",
                "reason": "Test excerpt",
            },
        )
        result = quality.apply(self.path, work, self.root / "backups", confirmed=True)
        self.assertEqual(result["proposals"], {"unresolved_excerpt": 1})
        published = self.db.execute(
            "SELECT 1 FROM lexeme_pages WHERE lexeme_id=3"
        ).fetchone()
        pending = self.db.execute(
            "SELECT 1 FROM _rx_evidence_candidates WHERE lexeme_id=3"
        ).fetchone()
        decision = self.db.execute(
            "SELECT decision FROM _rx_evidence WHERE lexeme_id=3"
        ).fetchone()
        self.assertIsNone(published)
        self.assertIsNone(pending)
        self.assertEqual(decision[0], "uncertain")
        self.assertTrue(self.db.execute(
            "SELECT 1 FROM lexeme_book_refs WHERE lexeme_id=3 AND page_id=1"
        ).fetchone())

    def test_quality_stale_meaning_cannot_be_applied(self):
        self.db.commit()
        work = self.root / "quality"
        quality.run(
            self.path,
            work,
            kind="evidence",
            model="test/model",
            provider=lambda *a: {
                "decision": "remove",
                "confidence": "high",
                "excerpt": "",
                "reason": "Synthetic test",
            },
        )
        with self.db:
            self.db.execute("UPDATE senses SET meaning='changed' WHERE id=1")
        self.assertEqual(quality.plan(self.path, work)["stale_units"], 1)
        quality.apply(self.path, work, self.root / "backups", confirmed=True)
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM lexeme_pages").fetchone()[0], 1
        )

    def test_bad_batch_keys_split_without_losing_successes_or_repeating_on_resume(self):
        with self.db:
            self.db.execute(
                "INSERT INTO lexeme_pages VALUES(3,1,'книгу','Я читаю книгу.',1)"
            )
        calls = []

        def provider(prompt, *args):
            calls.append(prompt)
            if "For EACH entry" in prompt:
                return {"results": [{"key": []}, {"key": []}]}
            return {
                "decision": "remove",
                "confidence": "high",
                "excerpt": "",
                "reason": "Synthetic batch regression",
            }

        work = self.root / "batch-quality"
        result = quality.run(
            self.path, work, kind="evidence", model="test/model", provider=provider
        )
        self.assertEqual(result["remaining"], 0)
        self.assertEqual(len(calls), 3)
        quality.run(
            self.path, work, kind="evidence", model="test/model", provider=provider
        )
        self.assertEqual(len(calls), 3)
        quality.apply(self.path, work, self.root / "backups", confirmed=True)
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM lexeme_pages").fetchone()[0], 0
        )

    def test_deleted_alias_cannot_return_under_its_canonical_pos(self):
        with self.db:
            self.db.execute("INSERT INTO _rx_deleted VALUES('местоимение','PRON',999)")
        self.assertTrue(repair.suppressed(self.db, "местоимение", "NPRO"))
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute(
                "INSERT INTO lexemes(lemma,pos) VALUES('местоимение','NPRO')"
            )

    def test_undo_kept_evidence_is_respected_by_next_ai_audit(self):
        with self.db:
            event = repair.remove(
                self.db,
                "lexeme_pages",
                "lexeme_id=?",
                (1,),
                actor="quality-audit",
                reason="Synthetic false positive",
            )
        with self.db:
            repair.undo(self.db, event, "editor", editor=True)
        self.assertEqual(quality.inputs(self.db, "evidence"), [])
        with self.db:
            self.db.execute("UPDATE senses SET meaning='Different meaning' WHERE id=1")
        self.assertEqual(len(quality.inputs(self.db, "evidence")), 1)
