import importlib.util
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lexicon_core import repair, book_refs, reference_review as queue
from processing import paradigms, morphology_references as search, book_finish
from processing.storage import write_database, read_database


class MorphologyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.live = self.root / "live.db"
        with sqlite3.connect(self.live) as db:
            db.executescript(
                (
                    Path(__file__).parent / "fixtures/empty_lexicon_schema.sql"
                ).read_text()
            )
            db.executescript(paradigms.SCHEMA)
            repair.migrate(db)
            db.executescript("""
                INSERT INTO books VALUES(1,'First',''),(2,'Second','');
                INSERT INTO pages VALUES
                (1,1,4,2,'У меня нет де́нег. Том пошёл домой.','test'),
                (2,1,5,3,'Деньгами делу не поможешь.','test'),
                (3,2,6,4,'На том столе лежит книга.','test'),
                (4,2,7,5,'Денежный вопрос. Книгами не торгуем.','test');
                INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES
                    (1,'деньги','NOUN','word'),(2,'том','NOUN','word'),(3,'книга','NOUN','word');
                INSERT INTO senses(id,lexeme_id,meaning) VALUES
                    (1,1,'money'),(2,2,'volume'),(3,3,'book');
                INSERT INTO lexeme_book_refs VALUES(1,1,'деньги','derived'),(2,1,'том','import'),(3,3,'книга','import');
                INSERT INTO lexeme_forms(lexeme_id,lemma_at_generation,pos_at_generation,form,form_key,grammemes,created_at) VALUES
                    (1,'деньги','NOUN','денег','денег','plur,gent','now'),
                    (1,'деньги','NOUN','деньгами','деньгами','plur,ablt','now'),
                    (1,'деньга','NOUN','вопрос','вопрос','stale','now'),
                    (3,'книга','NOUN','книгами','книгами','plur,ablt','now');
            """)
            db.execute(
                "INSERT INTO lexeme_book_prior VALUES(?,?,?,?,?,?,?,?)",
                book_refs.prior_row(
                    (2, 1, "Том"),
                    "fp",
                    "remove",
                    "A person's name, not the noun.",
                    "old",
                ),
            )
            db.execute(
                "INSERT INTO lexeme_book_prior VALUES(?,?,?,?,?,?,?,?)",
                book_refs.prior_row(
                    (2, 3, "том"), "fp", "remove", "A demonstrative form.", "old"
                ),
            )

    def scan(self, **kwargs):
        with patch.object(
            paradigms, "analyzer", return_value=unittest.mock.Mock(parse=lambda _: [])
        ):
            return search.reconcile(self.live, self.root / "backups", **kwargs)

    def decide(self, db, item, action):
        return queue.decide(
            db,
            item["id"],
            {
                "snapshot": item["snapshot"],
                "status": item["status"],
                "action": action,
                "passage": 0,
            },
            "editor",
        )

    def test_v9_archives_only_unverified_expression_inferences(self):
        with write_database(self.live) as db:
            db.executescript("""
            DELETE FROM _rx_versions WHERE version>=9;
            INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES(4,'настоящее время','OTHER','expression');
            INSERT INTO senses(id,lexeme_id,meaning) VALUES(4,4,'present tense');
            INSERT INTO pages VALUES(5,2,8,6,'Что происходит в настоящее время?','test'),
            (6,1,9,7,'Грамматика. Настоящее время глагола.','test');
            INSERT INTO lexeme_book_refs VALUES(4,5,'настоящее время','import');
            """)
            for pid, model in (
                (5, "deterministic:shared-expression-v1"),
                (6, "human:book-reference"),
            ):
                item, _, _, _ = queue.source(
                    db, dict(lexeme_id=4, page_id=pid, surface="настоящее время")
                )
                check = book_refs.check_row(
                    item,
                    dict(
                        decision="present",
                        confidence="high",
                        excerpt=item["page"],
                        reason="previous decision",
                    ),
                    model,
                )
                db.execute(
                    "INSERT INTO lexeme_book_checks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    check,
                )
            db.commit()
            self.assertEqual(
                db.execute("SELECT count(*) FROM lexeme_book_occurrences").fetchone()[
                    0
                ],
                2,
            )
            repair.migrate(db)
            self.assertFalse(repair.migrate(db)["changed"])
            self.assertEqual(
                [
                    r[0]
                    for r in db.execute("SELECT page_id FROM lexeme_book_occurrences")
                ],
                [6],
            )
            self.assertEqual(
                db.execute(
                    "SELECT proof FROM _rx_retired_expression_checks"
                ).fetchone()[0],
                "Что происходит в настоящее время?",
            )
        report = self.scan(all_books=True, entry_ids=[4], confirmed=True)
        self.assertEqual(report["proposed_references"], [])
        self.assertEqual(report["staged_candidates"], 1)

    def test_read_only_offline_scan_reports_inflections_and_vetoes(self):
        before = self.live.read_bytes()
        report = self.scan(entry_ids=[1, 2, 3])
        self.assertEqual(self.live.read_bytes(), before)
        self.assertEqual(report["entries_with_other_forms_only"], 1)
        self.assertEqual(report["entries_with_headword_hits"], 2)
        self.assertEqual(report["entry_book_pairs_for_review"], 2)
        self.assertEqual(report["new_review_candidates"], 4)
        self.assertEqual(report["match_counts"]["pages_blocked"], 2)
        self.assertEqual(report["proposed_references"], [])
        self.assertEqual(report["ai_calls"], 0)
        self.assertEqual(report["entries"][0]["matches"][0]["surface"], "денег")

    def test_pair_approval_is_idempotent_and_has_no_example_side_effects(self):
        report = self.scan(confirmed=True)
        self.assertTrue(Path(report["backup"]).exists())
        self.assertEqual(self.scan(confirmed=True)["live_mutation"], "none")
        with write_database(self.live) as db:
            self.assertEqual(queue.counts(db), {"pending": 2})
            self.assertEqual(
                list(db.execute("SELECT * FROM lexeme_book_occurrences")), []
            )
            item = queue.next_item(db, "pending", 0)
            if item["lexeme_id"] != 1:
                item = queue.next_item(db, "pending", item["cursor"])
            self.assertEqual(item["alternatives"], 2)
            self.assertIn("де́нег", item["passages"][0])
            self.assertFalse(item["stale"])
            self.assertEqual(
                queue.next_item(db, "pending", item["cursor"] - 1, 1)["surface"],
                "деньгами",
            )
            self.decide(db, item, "approve")
            self.assertEqual(queue.counts(db), {"pending": 1})
            with self.assertRaises(ValueError):
                self.decide(db, item, "approve")
            self.assertEqual(list(db.execute("SELECT * FROM lexeme_pages")), [])
            self.assertEqual(
                [
                    tuple(r)
                    for r in db.execute(
                        "SELECT lexeme_id,page_id FROM lexeme_book_occurrences"
                    )
                ],
                [(1, 1)],
            )
            db.execute("UPDATE senses SET meaning='changed' WHERE id=1")
            self.assertFalse(
                db.execute("SELECT * FROM lexeme_book_occurrences").fetchone()
            )

    def test_defer_reject_and_changed_ocr(self):
        self.scan(confirmed=True, entry_ids=[1])
        with write_database(self.live) as db:
            item = queue.next_item(db, "pending", 0)
            self.decide(db, item, "defer")
            self.assertEqual(queue.counts(db), {"deferred": 1})
            item = queue.next_item(db, "deferred", 0)
            self.decide(db, item, "reject")
            next_item = queue.next_item(db, "deferred", 0)
            self.assertEqual(next_item["surface"], "деньгами")
            db.execute("UPDATE pages SET markdown='Теперь другой текст.' WHERE id=2")
            self.assertTrue(queue.next_item(db, "deferred", 0)["stale"])
            with self.assertRaises(ValueError):
                self.decide(db, next_item, "approve")
        report = self.scan(confirmed=True, entry_ids=[1])
        self.assertEqual(report["new_review_candidates"], 0)
        with read_database(self.live) as db:
            self.assertEqual(queue.counts(db), {})
        self.assertEqual(report["match_counts"]["pages_blocked"], 1)

    def test_new_match_does_not_undo_manual_deferral(self):
        from processing import book_membership

        self.scan(entry_ids=[1], confirmed=True)
        with write_database(self.live) as db:
            self.decide(db, queue.next_item(db, "pending", 0), "defer")
            db.execute("INSERT INTO pages VALUES(12,1,12,12,'деньги — money','test')")
        report = self.scan(entry_ids=[1], confirmed=True)
        self.assertFalse(report["proposed_references"])
        with read_database(self.live) as db:
            self.assertEqual(queue.counts(db), {"deferred": 1})
            self.assertFalse(book_membership.candidates(db, staged=True)[0])

    def test_scope_full_and_new_book_only(self):
        with write_database(self.live) as db:
            db.execute("INSERT INTO lexeme_pages VALUES(3,1,'книга','existing',1)")
        self.assertEqual(self.scan(entry_ids=[3])["entries_scanned"], 0)
        self.assertEqual(
            self.scan(all_books=True, entry_ids=[3])["new_review_candidates"], 2
        )
        self.assertEqual(
            self.scan(book_id=1, entry_ids=[3])["new_review_candidates"], 0
        )
        self.assertEqual(
            self.scan(book_id=2, entry_ids=[3])["new_review_candidates"], 2
        )

    def test_unique_glossary_and_human_resolution_of_uncertainty(self):
        with write_database(self.live) as db:
            db.execute("UPDATE pages SET markdown='книга — book' WHERE id=3")
            item = {
                "word": {
                    "id": 1,
                    "lemma": "деньги",
                    "pos": "NOUN",
                    "entry_type": "word",
                },
                "page": db.execute("SELECT markdown FROM pages WHERE id=1").fetchone()[
                    0
                ],
                "link": {"lexeme_id": 1, "page_id": 1, "surface": "денег"},
                "meanings": repair.rows(
                    db, "SELECT id,meaning,description FROM senses WHERE id=1"
                ),
            }
            row = book_refs.check_row(
                item,
                {"decision": "uncertain", "confidence": "low", "reason": "unclear"},
                "old",
            )
            db.execute(
                "INSERT INTO lexeme_book_checks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", row
            )
        result = self.scan(confirmed=True)
        self.assertEqual(result["applied_references"], 1)
        with write_database(self.live) as db:
            self.assertEqual(queue.counts(db), {"pending": 1})
            item = queue.next_item(db, "pending", 0)
            self.assertEqual(item["prior"], ["unclear"])
            self.decide(db, item, "approve")
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM lexeme_book_occurrences").fetchone()[
                    0
                ],
                2,
            )
            self.assertTrue(
                db.execute(
                    "SELECT 1 FROM lexeme_book_checks WHERE decision='uncertain'"
                ).fetchone()
            )

    def test_book_receipt_and_v5_upgrade(self):
        with sqlite3.connect(self.live) as db:
            db.execute("DROP TABLE book_reference_review")
            db.execute("DELETE FROM _rx_versions WHERE version>=6")
            db.commit()
            before = list(db.execute("SELECT * FROM lexeme_book_prior"))
            repair.migrate(db)
            self.assertEqual(
                before, list(db.execute("SELECT * FROM lexeme_book_prior"))
            )
            self.assertFalse(repair.migrate(db)["changed"])
        with patch("processing.book_stress._context", return_value={"book": "First"}):
            self.assertTrue(
                search.finish(self.live, self.root, self.root / "backups")[
                    "legacy_not_required"
                ]
            )
            book_finish.enroll(self.root, "First", references=True)
            with patch.object(
                paradigms,
                "analyzer",
                return_value=unittest.mock.Mock(parse=lambda _: []),
            ):
                result = search.finish(self.live, self.root, self.root / "backups")
            self.assertTrue(result["completed"])
            self.assertEqual(result["pages_scanned"], 2)
            self.assertTrue(
                search.finish(self.live, self.root, self.root / "backups")[
                    "already_completed"
                ]
            )

    @unittest.skipUnless(importlib.util.find_spec("pymorphy3"), "pymorphy3 unavailable")
    def test_real_pymorphy_plural_and_irregular(self):
        morph = paradigms.analyzer()
        money = set(search.expansions("деньги", "NOUN", morph))
        self.assertIn("денег", money)
        self.assertNotIn("деньгу", money)
        self.assertIn("людей", set(search.expansions("человек", "NOUN", morph)))
        self.assertIn("шёл", set(search.expansions("идти", "VERB", morph)))

    def test_changed_during_backup_rolls_back_staging(self):
        def concurrent_edit(*args):
            with sqlite3.connect(self.live) as db:
                db.execute("UPDATE senses SET meaning='edit' WHERE id=1")
            return self.root / "copy.db"

        with patch.object(search, "_backup", side_effect=concurrent_edit):
            with self.assertRaisesRegex(RuntimeError, "changed during staging"):
                self.scan(confirmed=True)
        with read_database(self.live) as db:
            self.assertEqual(queue.counts(db), {})

    def test_no_hit_labels_are_scoped_and_invalidated(self):
        with write_database(self.live) as db:
            db.execute("UPDATE pages SET markdown='Иные слова.'")
        self.scan(confirmed=True, book_id=1)
        with read_database(self.live) as db:
            self.assertEqual(list(db.execute(queue.NO_HITS)), [])
        self.scan(confirmed=True)
        with write_database(self.live) as db:
            self.assertEqual({r[0] for r in db.execute(queue.NO_HITS)}, {1, 2, 3})
            db.execute("INSERT INTO pages VALUES(5,1,18,17,'Новая книга','test')")
            self.assertEqual(list(db.execute(queue.NO_HITS)), [])

    def test_example_only_and_explicit_rejections_are_distinct(self):
        with write_database(self.live) as db:
            db.execute(
                "INSERT INTO lexeme_book_prior VALUES(?,?,?,?,?,?,?,?)",
                book_refs.prior_row(
                    (1, 1, "денег"),
                    "audit",
                    "remove",
                    "Form drill with no usage example.",
                    "audit",
                ),
            )
            db.execute(
                "INSERT INTO lexeme_book_prior VALUES(?,?,?,?,?,?,?,?)",
                book_refs.prior_row(
                    (1, 2, "деньгами"),
                    "audit",
                    "remove",
                    "Wrong meaning and no context.",
                    "audit",
                ),
            )
        self.scan(confirmed=True, entry_ids=[1])
        with write_database(self.live) as db:
            item = queue.next_item(db, "pending", 0)
            self.assertEqual(item["alternatives"], 1)
            self.decide(db, item, "approve")
            self.assertEqual(
                list(
                    map(
                        tuple,
                        db.execute(
                            "SELECT page_id,blocks FROM lexeme_book_prior WHERE lexeme_id=1 ORDER BY page_id"
                        ),
                    )
                ),
                [(1, 0), (2, 1)],
            )
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM lexeme_pages").fetchone()[0], 0
            )

    def test_future_rejected_example_does_not_erase_independent_membership(self):
        from processing import quality

        with write_database(self.live) as db:
            db.execute("UPDATE pages SET markdown='книга — книги — книг' WHERE id=3")
            db.execute(
                "INSERT INTO _rx_evidence_candidates VALUES(3,3,'книги','forms',1)"
            )

        def provider(*args):
            return {
                "decision": "remove",
                "confidence": "high",
                "reason": "Form drill with no usage example.",
                "membership": {
                    "decision": "present",
                    "confidence": "high",
                    "excerpt": "книга — книги — книг",
                    "reason": "Explicit declension paradigm.",
                },
            }

        work = self.root / "quality"
        quality.run(
            self.live,
            work,
            kind="evidence",
            model="test",
            only_candidates=True,
            provider=provider,
        )
        quality.apply(self.live, work, self.root / "backups", confirmed=True)
        with read_database(self.live) as db:
            self.assertEqual(
                list(
                    map(
                        tuple,
                        db.execute(
                            "SELECT lexeme_id,page_id FROM lexeme_book_occurrences"
                        ),
                    )
                ),
                [(3, 3)],
            )
            self.assertFalse(db.execute("SELECT * FROM lexeme_pages").fetchone())

    @unittest.skipUnless(importlib.util.find_spec("pymorphy3"), "pymorphy3 unavailable")
    def test_end_to_end_without_saved_paradigms(self):
        with write_database(self.live) as db:
            db.execute("DELETE FROM lexeme_forms")
            db.execute(
                "INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES(4,'идти','VERB','word')"
            )
            db.execute("INSERT INTO senses(lexeme_id,meaning) VALUES(4,'go')")
            db.execute("INSERT INTO lexeme_book_refs VALUES(4,1,'идти','import')")
            db.execute(
                "UPDATE pages SET markdown='У него нет денег. Он шел домой.' WHERE id=1"
            )
        report = search.reconcile(
            self.live, self.root / "backups", entry_ids=[1, 4], confirmed=True
        )
        self.assertEqual(report["entries_with_other_forms_only"], 2)
        self.assertEqual(report["match_counts"]["е/ё variant"], 1)
        self.assertEqual(report["applied_references"], 0)
        self.assertEqual(report["entry_book_pairs_for_review"], 2)

    def add_entry(self, db, wid, lemma, pos, gloss, text, reason=None):
        db.execute("INSERT INTO lexemes(id,lemma,pos) VALUES(?,?,?)", (wid, lemma, pos))
        if gloss is not None:
            db.execute(
                "INSERT INTO senses(lexeme_id,meaning) VALUES(?,?)", (wid, gloss)
            )
        db.execute("INSERT INTO pages VALUES(?,1,?,?,?,'test')", (wid, wid, wid, text))
        db.execute(
            "INSERT INTO lexeme_book_refs VALUES(?,?,?,'import')", (wid, wid, lemma)
        )
        if reason:
            db.execute(
                "INSERT INTO lexeme_book_prior VALUES(?,?,?,?,?,?,?,?)",
                book_refs.prior_row((wid, wid, lemma), "fp", "remove", reason, "old"),
            )

    def test_explicit_glosses_resolve_only_their_own_example_objections(self):
        with write_database(self.live) as db:
            self.add_entry(
                db,
                10,
                "ведущий",
                "ADJF",
                "leading",
                "ведущий – leading",
                "The glossary gives the intended sense, but the sentence about the producer leaves the adjective blank.",
            )
            self.add_entry(
                db,
                11,
                "косвенный",
                "ADJF",
                "indirect",
                "косвенный – indirect",
                "The gloss confirms the indirect sense, but the page gives no example of what the adjective describes.",
            )
        before = self.live.read_bytes()
        report = self.scan(entry_ids=[10, 11])
        self.assertEqual(before, self.live.read_bytes())
        self.assertEqual(report["entries_by_outcome"], {"glossary_proposed": 2})
        self.assertEqual(
            [p["entry_id"] for p in report["proposed_references"]], [10, 11]
        )
        self.assertTrue(
            all(p["example_objections"] for p in report["proposed_references"])
        )
        result = self.scan(entry_ids=[10, 11], confirmed=True)
        self.assertEqual(result["glossary_example_blocks_resolved"], 2)
        with read_database(self.live) as db:
            self.assertEqual(
                {
                    r[0]
                    for r in db.execute("SELECT lexeme_id FROM lexeme_book_occurrences")
                },
                {10, 11},
            )
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM lexeme_book_prior WHERE blocks=0"
                ).fetchone()[0],
                2,
            )
            self.assertFalse(db.execute("SELECT 1 FROM lexeme_pages").fetchone())
        self.assertEqual(
            self.scan(entry_ids=[10, 11], confirmed=True)["live_mutation"], "none"
        )

    def test_conflict_or_nonmatching_old_gloss_does_not_unlock(self):
        with write_database(self.live) as db:
            for wid, lemma in enumerate(["дом", "город", "парк", "лес"], 10):
                self.add_entry(
                    db,
                    wid,
                    lemma,
                    "NOUN",
                    "place",
                    lemma + " — place",
                    "The gloss confirms the intended sense, but the page gives no example.",
                )
            db.execute("UPDATE lexeme_book_prior SET model='human' WHERE lexeme_id=10")
            db.execute(
                "UPDATE lexeme_book_prior SET reason='The gloss confirms the different sense, but the page gives no example.' WHERE lexeme_id=11"
            )
            db.execute(
                "INSERT INTO lexeme_book_prior VALUES(?,?,?,?,?,?,?,?)",
                book_refs.prior_row(
                    (12, 12, "парке"), "other", "remove", "Wrong lexeme.", "old"
                ),
            )
            db.execute(
                "UPDATE lexeme_book_prior SET reason='The gloss confirms the forest sense, but the page gives no example.' WHERE lexeme_id=13"
            )
        report = self.scan(entry_ids=[10, 11, 12, 13], confirmed=True)
        self.assertEqual(report["proposed_references"], [])
        self.assertEqual(len(report["blocked_glossary_details"]), 4)
        with read_database(self.live) as db:
            self.assertFalse(
                db.execute("SELECT 1 FROM lexeme_book_occurrences").fetchone()
            )
            self.assertFalse(
                db.execute("SELECT 1 FROM lexeme_book_prior WHERE blocks=0").fetchone()
            )

    def test_aspect_gloss_needs_stored_pair_and_exact_meaning_for_each_verb(self):
        text = "заражать / заразить (*что?*) *to pollute*"
        with write_database(self.live) as db:
            self.add_entry(db, 10, "заражать", "VERB", "to infect", text)
            self.add_entry(db, 11, "заразить", "VERB", "to pollute", "Текст")
        initial = self.scan(entry_ids=[10, 11])
        self.assertEqual(initial["proposed_references"], [])
        self.assertEqual(initial["structured_matches"]["bilingual verb pair"], 2)
        with write_database(self.live) as db:
            db.execute(
                "INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,relation_type) VALUES(11,10,'aspect_pair')"
            )
        result = self.scan(entry_ids=[10, 11], confirmed=True)
        self.assertEqual([p["entry_id"] for p in result["proposed_references"]], [11])
        self.assertEqual(result["proposed_references"][0]["witness"], text)
        self.assertEqual(result["entry_book_pairs_for_review"], 1)

    def test_context_resolves_surface_without_inventing_a_season(self):
        raw = "Где следующие Олимпíйские úгры? Напишúте поздравлúтельные открýтки."
        with write_database(self.live) as db:
            self.add_entry(db, 10, "игры", "NOUN", "games", raw)
            self.add_entry(
                db, 11, "летние олимпийские игры", "NOUN", "Summer Olympics", "Нет."
            )
            self.add_entry(db, 12, "поздравительные", "ADJF", "greeting", "Нет.")
        report = self.scan(entry_ids=[10, 11, 12], confirmed=True)
        self.assertEqual(report["entries_with_mixed_script_hits"], 2)
        self.assertEqual([w["entry_id"] for w in report["unmatched_entries"]], [11])
        self.assertEqual(report["proposed_references"], [])
        with write_database(self.live) as db:
            item = queue.next_item(db, "pending", 0)
            self.assertEqual(item["passages"], [raw])
            self.assertEqual(item["surface"], "игры")
            self.decide(db, item, "approve")
            self.assertEqual(
                db.execute("SELECT proof FROM lexeme_book_checks").fetchone()[0], raw
            )
            item = queue.next_item(db, "pending", 0)
            self.assertEqual(item["surface"], "поздравительные")
            self.decide(db, item, "approve")

    def test_mixed_script_preserves_original_in_review_and_public_witness(self):
        text = "Вот водá. Это окнó. Вот Антo\u0301н."
        with write_database(self.live) as db:
            self.add_entry(db, 10, "вода", "NOUN", "water", text)
        self.assertEqual(
            book_refs.ocr_stress("Áнна Антóн водá café École"),
            "Анна Антон вода café École",
        )
        self.assertEqual(len(text), len(book_refs.ocr_stress(text)))
        self.assertIn("антон", book_refs.surface_tokens(text))
        result = self.scan(entry_ids=[10], confirmed=True)
        self.assertEqual(result["entries_with_mixed_script_hits"], 1)
        with write_database(self.live) as db:
            item = queue.next_item(db, "pending", 0)
            self.assertEqual(item["surface"], "вода")
            self.assertEqual(item["passages"], [text])
            self.decide(db, item, "approve")
            self.assertEqual(
                db.execute("SELECT proof FROM lexeme_book_checks").fetchone()[0], text
            )

    def test_alphabet_and_drills_do_not_discard_a_later_real_occurrence(self):
        with write_database(self.live) as db:
            self.add_entry(
                db,
                10,
                "рр",
                "NOUN",
                "symbol",
                "| **Аа** (а) | **Рр** (эр) | **Тт** (тэ) |",
            )
            self.add_entry(
                db, 11, "лук", "NOUN", "onion", "ку ку - ук лук\nЯ режу лук для супа."
            )
            self.add_entry(db, 12, "ту", "NPRO", "that", "ту у - ту\nту - ут")
        result = self.scan(entry_ids=[10, 11, 12])
        self.assertEqual(
            result["entries_by_outcome"], {"drill_only": 2, "reviewable": 1}
        )
        self.assertEqual(result["match_counts"]["drill_hits_filtered"], 5)
        self.assertEqual(result["new_review_candidates"], 1)
        self.assertEqual(
            [
                e["entry_id"]
                for e in result["entries"]
                if any(m["status"] == "review" for m in e["matches"])
            ],
            [11],
        )

    def test_paradigms_are_prioritized_for_review_not_auto_published(self):
        with write_database(self.live) as db:
            self.add_entry(
                db,
                10,
                "посылать",
                "VERB",
                "send",
                "посылать I (НСВ) послать I (СВ)|что? (4) кому? (3)\nя посылаю я пошлю\nты посылаешь ты пошлёшь",
            )
            db.execute("INSERT INTO lexeme_book_refs VALUES(10,10,'посылаю','import')")
            db.execute(
                "UPDATE pages SET markdown='| И. п. | книга |\n| Р. п. | книги |' WHERE id=3"
            )
        result = self.scan(entry_ids=[10, 3])
        self.assertGreaterEqual(result["structured_matches"]["declension"], 1)
        self.assertGreaterEqual(result["structured_matches"]["conjugation"], 1)
        self.assertEqual(result["proposed_references"], [])

    def test_missing_meanings_and_unmatched_are_audited_even_if_blocked(self):
        with write_database(self.live) as db:
            self.add_entry(db, 10, "сосна", "NOUN", None, "Сосна растёт у реки.")
            self.add_entry(
                db, 11, "берёза", "NOUN", "birch", "Берёза налево.", "Wrong word."
            )
            db.execute("UPDATE senses SET active=0 WHERE lexeme_id=11")
            self.add_entry(db, 12, "осина", "NOUN", " ", "Осина здесь.")
            self.add_entry(db, 13, "ель", "NOUN", "spruce", "ель")
            self.add_entry(db, 14, "кипарис", "NOUN", "cypress", "Другая строка.")
        result = self.scan(list_missing_meanings=True, entry_ids=[10, 11, 12, 13, 14])
        self.assertEqual(
            result["entries_by_outcome"],
            {
                "missing_meaning": 2,
                "blocked": 1,
                "insufficient_context": 1,
                "no_hit": 1,
            },
        )
        self.assertEqual(
            result["lexical_enrichment"]["by_reason"],
            {"no_senses": 1, "inactive_only": 1, "blank_active_meaning": 1},
        )
        self.assertEqual([r["entry_id"] for r in result["unmatched_entries"]], [14])
        self.assertEqual(len(result["lexical_enrichment"]["entries"]), 3)
        self.assertEqual(result["new_review_candidates"], 0)

    def test_gap_context_preserves_overlapping_roles_and_sources(self):
        from processing.participles import SCHEMA

        with write_database(self.live) as db:
            db.executescript(SCHEMA)
            self.add_entry(db, 10, "взбить", "VERB", None, "Здесь пример.")
            self.add_entry(db, 11, "взбитый", "PRTF", None, "Взбитый крем.")
            self.add_entry(
                db, 12, "взбить сливки", "VERB", "whip cream", "Взбить сливки."
            )
            db.execute("UPDATE lexemes SET entry_type='expression' WHERE id=12")
            db.execute("UPDATE lexemes SET human_status='followup' WHERE id=10")
            db.execute(
                "INSERT INTO expression_components(expression_id,word_id,position) VALUES(12,10,1)"
            )
            db.execute(
                "INSERT INTO participial_links(participle_id,verb_id,created_at) VALUES(11,10,'now')"
            )
            db.execute("INSERT INTO lexeme_book_refs VALUES(10,12,'взбить','derived')")
        before = self.live.read_bytes()
        report = self.scan(entry_ids=[10, 11])["lexical_enrichment"]
        self.assertEqual(before, self.live.read_bytes())
        self.assertEqual(
            report["by_linked_roles"],
            {"expression_component+parent_verb": 1, "participle": 1},
        )
        self.assertEqual(report["by_provenance"], {"derived+import": 1, "import": 1})
        self.assertEqual(report["by_human_status"], {"followup": 1, "unreviewed": 1})

    def test_explicit_verb_sense_needs_exact_pair_and_same_gloss(self):
        line = "посещать / посетить – to visit"
        reason = (
            "The glossary gives the visit sense but no contextual example of the verb."
        )
        with write_database(self.live) as db:
            self.add_entry(db, 10, "посещать", "VERB", "to visit", line, reason)
            self.add_entry(db, 11, "посетить", "VERB", "to visit", "Текст")
            db.execute(
                "INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,relation_type) VALUES(11,10,'aspect_pair')"
            )
        result = self.scan(entry_ids=[10])
        self.assertEqual([p["entry_id"] for p in result["proposed_references"]], [10])
        with write_database(self.live) as db:
            db.execute(
                "UPDATE lexeme_book_prior SET reason=? WHERE lexeme_id=10",
                (reason.replace("visit", "travel"),),
            )
        self.assertFalse(self.scan(entry_ids=[10])["proposed_references"])
        with write_database(self.live) as db:
            db.execute(
                "UPDATE lexeme_book_prior SET reason=? WHERE lexeme_id=10",
                (
                    "The gloss gives a translation but no example of what is formed or produced.",
                ),
            )
        self.assertFalse(self.scan(entry_ids=[10])["proposed_references"])

    def test_proofs_only_preserves_review_and_labels_and_limits_ids(self):
        with write_database(self.live) as db:
            self.add_entry(
                db,
                10,
                "ведущий",
                "ADJF",
                "leading",
                "ведущий – leading",
                "The glossary gives the intended sense, but the sentence about the producer leaves the adjective blank.",
            )
            self.add_entry(db, 11, "лес", "NOUN", "forest", "лес – forest")
            self.add_entry(db, 12, "горка", "NOUN", "hill", "Нет совпадения.")
        preview = self.scan(entry_ids=[1, 10, 12], proofs_only=True)
        self.assertEqual(
            [row["entry_id"] for row in preview["proposed_references"]], [10]
        )
        self.assertEqual(preview["live_mutation"], "none")
        result = self.scan(entry_ids=[1, 10, 12], proofs_only=True, confirmed=True)
        self.assertEqual(result["applied_references"], 1)
        self.assertEqual(result["staged_candidates"], 0)
        self.assertEqual(result["glossary_example_blocks_resolved"], 1)
        self.assertTrue(Path(result["backup"]).is_file())
        with read_database(self.live) as db:
            self.assertEqual(
                [
                    r[0]
                    for r in db.execute("SELECT lexeme_id FROM lexeme_book_occurrences")
                ],
                [10],
            )
            self.assertFalse(
                db.execute("SELECT 1 FROM book_reference_review").fetchone()
            )
            self.assertFalse(
                db.execute("SELECT 1 FROM book_reference_no_hits").fetchone()
            )
        self.assertEqual(
            self.scan(entry_ids=[1, 10, 12], proofs_only=True, confirmed=True)[
                "live_mutation"
            ],
            "none",
        )
        self.assertGreater(self.scan()["new_review_candidates"], 0)

    def test_underscore_discovery_uses_original_offsets_and_no_automatic_proof(self):
        text = "наш_журнáл – our magazine"
        with write_database(self.live) as db:
            self.add_entry(db, 10, "наш журнал", "NOUN", "our magazine", text)
        result = self.scan(entry_ids=[10], confirmed=True)
        self.assertEqual(result["proposed_references"], [])
        self.assertEqual(result["new_review_candidates"], 1)
        with write_database(self.live) as db:
            item = queue.next_item(db, "pending", 0)
            self.assertEqual(item["surface"], "наш журнал")
            self.assertEqual(item["passages"], [text])
            self.decide(db, item, "approve")
            self.assertEqual(
                db.execute("SELECT proof FROM lexeme_book_checks").fetchone()[0], text
            )

    @unittest.skipUnless(
        importlib.util.find_spec("pymorphy3"), "requires local Russian morphology"
    )
    def test_inferred_script_correction_is_discovery_only(self):
        text = "фúльмы – films"
        with write_database(self.live) as db:
            self.add_entry(db, 10, "фильмы", "NOUN", "films", text)
        result = self.scan(entry_ids=[10], confirmed=True)
        self.assertEqual(result["proposed_references"], [])
        self.assertEqual(result["new_review_candidates"], 1)
        with write_database(self.live) as db:
            item = queue.next_item(db, "pending", 0)
            self.assertEqual(item["passages"], [text])
            self.assertEqual(item["surface"], "фильмы")
            self.decide(db, item, "approve")
            self.assertEqual(
                db.execute("SELECT proof FROM lexeme_book_checks").fetchone()[0], text
            )

    @unittest.skipUnless(importlib.util.find_spec("pymorphy3"), "pymorphy3 unavailable")
    def test_shared_citations_and_inflections_require_sense_review(self):
        with write_database(self.live) as db:
            for i, (name, word, form, text) in enumerate(
                [
                    (
                        "ходить пешком",
                        "пешком",
                        "пешком",
                        "Ходить пешком — полезно для здоровья.",
                    ),
                    (
                        "рабочий день",
                        "рабочий",
                        "рабочий",
                        "Как начинается ваш рабочий день?",
                    ),
                    (
                        "читательский билет",
                        "читательский",
                        "читательский",
                        "Покажите читательский билет.",
                    ),
                    (
                        "друг с другом",
                        "разговаривать",
                        "разговаривают",
                        "они́ разгова́ривают друг с дру́гом",
                    ),
                    (
                        "доброе утро",
                        "утро",
                        "утро",
                        "9.00 Доброе утро. В программе новости.",
                    ),
                    ("новый год", "год", "год", "Мы встречаем новый год."),
                    ("длинная дорога", "дорога", "дорога", "Там длинная дорога."),
                ],
                10,
            ):
                self.add_entry(db, i, name, "OTHER", "phrase", text)
                db.execute(
                    "UPDATE lexemes SET entry_type='expression' WHERE id=?", (i,)
                )
                db.execute(
                    "INSERT INTO lexemes(id,lemma,pos) VALUES(?,?,'OTHER')",
                    (i + 30, word),
                )
                db.execute(
                    "INSERT INTO lexeme_pages VALUES(?,?,?,?,1)",
                    (i + 30, i, form, "читательский билет" if i == 12 else text),
                )
            db.execute(
                "INSERT INTO lexeme_book_prior VALUES(15,15,'новый год','rev','remove','The phrase appears only in a list, with no example.','manual:alice',1)"
            )
            db.execute("UPDATE pages SET markdown='Потом длинная дорога.' WHERE id=16")
            db.execute(
                "UPDATE pages SET markdown='Начало рабочего дня. Рабочий, день. Ходили пешком.' WHERE id=3"
            )
            db.execute("DELETE FROM lexeme_book_refs WHERE lexeme_id=10")
            db.execute("UPDATE pages SET markdown='Мне нужен рабочий день.' WHERE id=1")
        options = dict(all_books=True, entry_ids=list(range(10, 17)))
        report = search.reconcile(self.live, self.root / "backups", **options)
        self.assertEqual(report["proposed_references"], [])
        self.assertEqual(report["match_counts"]["inflected expression"], 2)
        self.assertEqual(report["new_review_candidates"], 9)
        report = search.reconcile(
            self.live, self.root / "backups", confirmed=True, **options
        )
        self.assertEqual(report["applied_references"], 0)
        with read_database(self.live) as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM lexeme_pages").fetchone()[0], 7
            )
            self.assertFalse(
                db.execute(
                    "SELECT 1 FROM lexeme_book_occurrences WHERE lexeme_id=10"
                ).fetchone()
            )
            self.assertTrue(
                db.execute(
                    "SELECT 1 FROM book_reference_review WHERE lexeme_id=11"
                ).fetchone()
            )
            self.assertEqual(
                db.execute(
                    "SELECT blocks FROM lexeme_book_prior WHERE lexeme_id=15"
                ).fetchone()[0],
                1,
            )
        self.assertEqual(
            search.reconcile(
                self.live, self.root / "backups", confirmed=True, **options
            )["live_mutation"],
            "none",
        )

    def test_new_entries_search_old_books_but_other_entries_do_not_reopen(self):
        with write_database(self.live) as db:
            db.execute("DELETE FROM lexeme_book_refs WHERE lexeme_id=1")
            db.execute("INSERT INTO lexemes(id,lemma,pos) VALUES(4,'домой','ADVB')")
            db.execute("INSERT INTO senses(lexeme_id,meaning) VALUES(4,'home')")
        report = self.scan(book_id=2, new_entries={1}, confirmed=True)
        self.assertIn((1, 1), report["review_pairs"])
        self.assertNotIn((4, 1), report["review_pairs"])
        self.assertIn((3, 2), report["review_pairs"])

    def test_shared_gloss_requires_cited_partner_and_exact_identity(self):
        line = "образовывать / образовать (что?) to form"
        with write_database(self.live) as db:
            self.add_entry(
                db,
                10,
                "образовывать",
                "VERB",
                "to form",
                line,
                "The gloss gives a translation but no example of what is formed or produced.",
            )
            self.add_entry(db, 11, "образовать", "VERB", "to form", "Текст")
            db.execute(
                "INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,relation_type) VALUES(11,10,'aspect_pair')"
            )
            db.execute(
                "INSERT INTO lexeme_pages VALUES(11,10,'образовать',?,1)", (line,)
            )
        report = self.scan(entry_ids=[10], confirmed=True)
        self.assertEqual(report["proposed_references"][0]["format"], "shared_verb_pair")
        self.assertEqual(report["glossary_example_blocks_resolved"], 1)

    def test_book_gaps_measures_first_and_additional_links_separately(self):
        import contextlib
        import io
        import json
        import shutil
        from processing import book_gaps, cli

        self.scan(confirmed=True)
        with write_database(self.live) as db:
            db.execute("INSERT INTO lexeme_pages VALUES(3,3,'книга','На том столе лежит книга.',1)")
        backups = self.root / "backups"
        backup = backups / "before-stress-book-reference-review-test.db"
        shutil.copyfile(self.live, backup)
        with write_database(self.live) as db:
            db.execute("INSERT INTO lexeme_pages VALUES(1,1,'денег','У меня нет де́нег.',1)")
            db.execute("INSERT INTO lexeme_pages VALUES(3,2,'книга','Книга.',1)")
            db.execute("INSERT INTO lexemes(id,lemma,pos) VALUES(5,'чай','NOUN')")
        with read_database(self.live) as db:
            summary = search.exclusion_report(db)
        output = io.StringIO()
        with patch.multiple(cli, LIVE_DB=self.live, BACKUP_ROOT=backups), contextlib.redirect_stdout(output):
            cli.main(["book-gaps", "--before", backup.name, "--details"])
        result = json.loads(output.getvalue())
        self.assertEqual(result["breakdown"], summary["breakdown"])
        self.assertEqual(result["breakdown"]["no_provenance"], 1)
        self.assertEqual(result["live_mutation"], "none")
        self.assertNotIn("На том столе", output.getvalue())
        changes = result["comparison"]
        self.assertEqual(changes["new_entry_book_pairs"], 2)
        self.assertEqual(changes["lost_entry_book_pairs"], 0)
        self.assertEqual(changes["left_filter_with_first_link"], 1)
        self.assertEqual(changes["left_ids"], [1])
        self.assertEqual(changes["entered_ids"], [5])
        for invalid in ("../" + backup.name, "/tmp/before-test.db", "lexicon.db"):
            with self.assertRaises(ValueError):
                book_gaps.audit(self.live, backups, before=invalid)

    def test_book_gaps_reports_changed_category_without_claiming_a_new_reference(self):
        import shutil
        from processing import book_gaps

        self.scan(confirmed=True)
        backups = self.root / "backups"
        backup = backups / "before-test.db"
        shutil.copyfile(self.live, backup)
        with write_database(self.live) as db:
            db.execute("UPDATE book_reference_review SET status='stale' WHERE lexeme_id=1")
        report = book_gaps.audit(self.live, backups, before=backup.name)
        self.assertEqual(report["comparison"]["changed_category"],
                         {"pending_or_deferred -> other_unconfirmed": 1})
        self.assertEqual(report["comparison"]["new_entry_book_pairs"], 0)
        self.assertEqual(report["eligible_in_filter_sample"], ["3 книга"])

    def test_staged_sense_guard_and_legacy_checkpoints(self):
        import json
        from processing import book_membership as membership, staged_references

        self.scan(confirmed=True)
        with read_database(self.live) as db:
            item = staged_references.groups(db)[0][(1, 1)][0]
        value = dict(
            decision="present", confidence="high", reason="Money.", excerpt=item["page"]
        )
        record = dict(
            fingerprint=repair.fingerprint(item),
            model="openai/test-astra",
            result=value,
        )
        path = membership._path(self.root, item)
        path.write_text(json.dumps(record))
        self.assertEqual(membership._saved(self.root, item)[4], "present")
        record["sense_review"] = 1
        for sid in (None, True, 999):
            value["sense_id"] = sid
            path.write_text(json.dumps(record))
            self.assertEqual(membership._saved(self.root, item)[4], "uncertain")
        value["sense_id"] = 1
        path.write_text(json.dumps(record))
        self.assertEqual(membership._saved(self.root, item)[4], "present")

    def test_staged_legacy_person_and_explicit_hold_keep_checkpoints_and_editor_access(self):
        import json
        from processing import book_membership as membership, staged_references

        with write_database(self.live) as db:
            self.add_entry(db, 10, "владимир", "NOUN", "Vladimir (city)", "Владимир пишет о себе.")
            db.execute("INSERT INTO lexeme_names VALUES(10,'владимир','NOUN','word','geography','fixture','test')")
            db.execute("INSERT INTO pages VALUES(11,2,11,11,'Владимир — старый город.','test')")
        self.scan(confirmed=True)
        work = self.root / "review" / "staged-reference-review"
        work.mkdir(parents=True)
        model = "openai/test-astra"
        settings = dict(model=model, version=1, review_staged=True, entry_ids=[], scope=None)
        (work / "manifest.json").write_text(json.dumps(settings))
        with read_database(self.live) as db:
            groups = staged_references.groups(db)[0]
        for key, reason in [((10, 1), "Personal name Vladimir. He is a person."),
                            ((10, 2), "The city is explicitly identified."),
                            ((1, 1), "Money."), ((3, 2), "Book.")]:
            item = groups[key][0]
            result = dict(decision="present", confidence="high", reason=reason,
                          sense_id=item["meanings"][0]["id"], excerpt=item["page"])
            record = dict(fingerprint=repair.fingerprint(item), result=result,
                          model=model, sense_review=1)
            membership._path(work, item).write_text(json.dumps(record))
        original = {p: p.read_bytes() for p in work.glob("[0-9]*.json")}
        holds = {(1, 1)}
        plan = membership.plan(self.live, work, staged=True, holds=holds)
        self.assertEqual(plan["checks_present"], 2)
        self.assertEqual(plan["checks_uncertain"], 2)
        self.assertEqual({(p["entry_id"], p["page_id"]) for p in plan["withheld_proposals"]},
                         {(1, 1), (10, 10)})
        place = next(p for p in plan["positive_proposals"] if p["entry_id"] == 10)
        self.assertEqual((place["meaning"], place["pos"], place["reviewed_place"]),
                         ("Vladimir (city)", "NOUN", True))
        import contextlib
        import io
        from processing import cli

        args = self.live, work, self.root / "backups"

        def command(action, *options):
            output = io.StringIO()
            with patch.multiple(cli, WORK_ROOT=self.root, LIVE_DB=self.live, BACKUP_ROOT=args[2]), \
                    contextlib.redirect_stdout(output):
                cli.main(["book-reference-review", action, "review", "--review-staged",
                          "--compact", "--hold", "10:10", *options])
            return json.loads(output.getvalue())

        for invalid in ("1:999", "1", "1:x", "0:2"):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                command("apply", "--hold", invalid, "--confirm")
            self.assertEqual(error.exception.code, 1)
        self.assertFalse(list(args[2].glob("*book-reference-review*")))
        compact = command("plan", "--hold", "1:1")
        self.assertNotIn("positive_proposals", compact)
        self.assertEqual(len(compact["withheld_proposals"]), 2)
        self.assertNotIn("witness", compact["withheld_proposals"][0])
        report = command("apply", "--hold", "1:1", "--confirm")
        self.assertEqual(report["applied"], {"present": 2, "uncertain": 2})
        self.assertEqual(report["filter_before_apply"]["visible_after_excluding_all_books"]
                         - report["filter_after_apply"]["visible_after_excluding_all_books"], 2)
        self.assertEqual(membership.apply(*args, confirmed=True, staged=True)["applied"], {})
        self.assertEqual(original, {p: p.read_bytes() for p in original})
        with read_database(self.live) as db:
            self.assertEqual([r[0] for r in db.execute(
                "SELECT page_id FROM lexeme_book_occurrences WHERE lexeme_id=10")], [11])
            self.assertEqual(queue.counts(db), {"pending": 2})
            cursor = 0
            for _ in range(2):
                card = queue.next_item(db, "pending", cursor)
                self.assertFalse(card["stale"])
                cursor = card["cursor"]

    def test_new_import_requires_independent_usage_and_place_identity(self):
        import json
        from processing import book_membership as membership

        with write_database(self.live) as db:
            self.add_entry(db, 10, "владимир", "NOUN", "Vladimir (city)", "Владимир пишет о себе.")
            db.execute("INSERT INTO lexeme_names VALUES(10,'владимир','NOUN','word','geography','fixture','test')")
            db.execute("INSERT INTO pages VALUES(11,2,11,11,'Владимир — старый город.','test')")
        self.scan(confirmed=True)
        def provider(prompt, *args):
            data = json.loads(prompt.split("INPUT:\n", 1)[1])
            entry = data["entries"][0]
            self.assertTrue(entry["reviewed_place"])
            usage = "place" if "город" in data["page"] else "person"
            return {"results": [dict(key=entry["key"], usage=usage, decision="present",
                                     confidence="high", reason="Vladimir.",
                                     sense_id=entry["meanings"][0]["id"], excerpt=data["page"])]}

        work = self.root / "new"
        scope = {(10, 1), (10, 2)}
        opts = dict(staged=True, scope=scope, model="openai/test-astra", provider=provider)
        report = membership.run(self.live, work, **opts)
        self.assertEqual(report["checks_present"], 1)
        self.assertEqual(report["withheld_proposals"][0]["page_id"], 10)
        self.assertEqual(membership.run(self.live, work, **opts)["new_checks"], 0)
        path = next(work.glob("10-10-*.json"))
        record = json.loads(path.read_text())
        for usage in ("component", "title", "organization", "lexical", None):
            record["result"]["usage"] = usage
            path.write_text(json.dumps(record))
            plan = membership.plan(self.live, work, staged=True, scope=scope)
            self.assertEqual(plan["checks_uncertain"], 1)
        report = membership.apply(self.live, work, self.root / "backups",
                                  confirmed=True, staged=True, scope=scope)
        self.assertEqual(report["applied"], {"present": 1, "uncertain": 1})

    def test_duplicate_expressions_need_an_editor_and_third_page_is_reachable(self):
        from processing import staged_references

        with write_database(self.live) as db:
            db.executescript("""
                INSERT INTO pages VALUES(5,1,9,7,'У меня много денег. Они говорят друг с другом.','test');
                INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES
                    (4,'друг с другом','NPRO','expression'),(5,'друг с другом','OTHER','expression');
                INSERT INTO senses(lexeme_id,meaning) VALUES(4,'with each other'),(5,'with each other');
            """)
        self.scan(confirmed=True, all_books=True)
        with read_database(self.live) as db:
            groups, held, _ = staged_references.groups(db)
            self.assertEqual(held, 2)
            self.assertFalse({(4, 1), (5, 1)} & groups.keys())
            self.assertEqual(len(groups[1, 1]), 3)
            self.assertEqual(
                len(staged_references.groups(db, scope={(1, 1)})[0][1, 1]), 2
            )
            self.assertEqual(
                search.exclusion_report(db)["visible_after_excluding_all_books"], 5
            )

    def test_staged_review_is_scoped_resumable_and_abstention_stays_reviewable(self):
        import json
        from processing import book_membership as membership

        self.scan(confirmed=True)
        calls = []

        def provider(prompt, *args):
            data = json.loads(prompt.split("INPUT:\n", 1)[1])
            calls.extend(entry["word"]["id"] for entry in data["entries"])
            return {
                "results": [
                    dict(
                        key=entry["key"],
                        sense_id=entry["meanings"][0]["id"],
                        usage="lexical",
                        decision="present",
                        reason="Genitive plural.",
                        excerpt=data["page"],
                        confidence="high" if "де́нег" in data["page"] else "low",
                    )
                    for entry in data["entries"]
                ]
            }

        scope = {(1, 1), (3, 2)}
        work = self.root / "staged"
        options = dict(
            model="openai/test-astra", staged=True, provider=provider, scope=scope
        )
        with self.assertRaisesRegex(ValueError, "provider/model"):
            membership.run(self.live, work, staged=True, model="bad/", max_items=2)
        self.assertEqual(
            membership.run(self.live, work, max_items=1, **options)["new_checks"], 1
        )
        saved = {
            p: p.read_bytes() for p in work.glob("*.json") if p.name != "manifest.json"
        }
        self.assertEqual(len(saved), 1)
        options["model"] = "antigravity/other-reviewer"
        with self.assertRaisesRegex(ValueError, "settings changed"):
            membership.run(self.live, work, **dict(options, scope={(1, 1)}))
        self.assertEqual(membership.run(self.live, work, **options)["new_checks"], 2)
        self.assertEqual({p: p.read_bytes() for p in saved}, saved)
        self.assertEqual(membership.run(self.live, work, **options)["new_checks"], 0)
        self.assertEqual(sorted(calls), [1, 3, 3])
        with self.assertRaises(ValueError):
            membership.apply(
                self.live, work, self.root / "backups", confirmed=True, staged=True
            )
        report = membership.apply(
            self.live,
            work,
            self.root / "backups",
            confirmed=True,
            staged=True,
            scope=scope,
        )
        self.assertEqual(report["applied"], {"present": 1, "uncertain": 2})
        with read_database(self.live) as db:
            self.assertEqual(
                dict(
                    db.execute(
                        "SELECT model, count(*) FROM lexeme_book_checks GROUP BY model"
                    )
                ),
                {"openai/test-astra": 1, "antigravity/other-reviewer": 2},
            )
            self.assertEqual(queue.counts(db), {"pending": 1})
            item = queue.next_item(db, "pending", 0)
            self.assertFalse(item["stale"])
        self.assertEqual(membership.run(self.live, work, **options)["new_checks"], 0)

    def test_staged_resume_uses_saved_model_if_omitted(self):
        import contextlib
        import io
        import json
        from processing import cli, book_membership

        with patch.multiple(cli, WORK_ROOT=self.root, LIVE_DB=self.live), patch.object(
            book_membership, "run", return_value={}
        ) as run, contextlib.redirect_stdout(io.StringIO()):
            work = cli.workspace_dir("saved") / "staged-reference-review"
            work.mkdir(parents=True)
            (work / "manifest.json").write_text(json.dumps({"model": "provider/saved"}))
            cli.main(
                [
                    "book-reference-review",
                    "run",
                    "saved",
                    "--review-staged",
                    "--max-items",
                    "2",
                ]
            )
            self.assertEqual(run.call_args.kwargs["model"], "provider/saved")

    def test_import_second_pass_uses_receipt_and_will_not_restart(self):
        import contextlib
        import io
        import json
        from processing import cli, book_membership

        self.scan(confirmed=True)
        workspace = self.root / "newbook"
        workspace.mkdir()
        (workspace / book_finish.REFERENCES).write_text(
            json.dumps({"completed": True, "book": "First", "review_pairs": [[1, 1]]})
        )
        calls = []

        def provider(prompt, *args):
            data = json.loads(prompt.split("INPUT:\n", 1)[1])
            calls.extend(entry["word"]["id"] for entry in data["entries"])
            return {
                "results": [
                    dict(
                        key=entry["key"],
                        sense_id=entry["meanings"][0]["id"],
                        usage="lexical",
                        decision="present",
                        reason="Money is missing.",
                        excerpt=data["page"],
                        confidence="high",
                    )
                    for entry in data["entries"]
                ]
            }

        run = book_membership.run
        with patch.multiple(
            cli,
            WORK_ROOT=self.root,
            LIVE_DB=self.live,
            BACKUP_ROOT=self.root / "backups",
        ), patch(
            "processing.book_stress._context", return_value={"book": "First"}
        ), patch.object(
            book_membership,
            "run",
            side_effect=lambda *a, **kw: run(*a, provider=provider, **kw),
        ), contextlib.redirect_stdout(
            io.StringIO()
        ):
            for _ in range(2):
                cli.main(
                    [
                        "book-reference-review",
                        "run",
                        "newbook",
                        "--review-import",
                        "--model",
                        "openai/test-astra",
                    ]
                )
                cli.main(
                    [
                        "book-reference-review",
                        "apply",
                        "newbook",
                        "--review-import",
                        "--confirm",
                    ]
                )
        self.assertEqual(calls, [1])
        self.assertTrue(
            (workspace / "import-reference-review" / "completed.json").exists()
        )
        with read_database(self.live) as db:
            self.assertEqual(queue.counts(db), {"pending": 1})

    @unittest.skipUnless(importlib.util.find_spec("pymorphy3"), "pymorphy3 unavailable")
    def test_geographic_forms_are_candidates_only(self):
        with write_database(self.live) as db:
            self.add_entry(db, 10, "омск", "NOUN", "Omsk", "Мы живём в Омске.")
            db.execute(
                "INSERT INTO lexeme_names VALUES(10,'омск','NOUN','word','geography','fixture','test')"
            )
        report = search.reconcile(self.live, self.root / "backups", entry_ids=[10])
        self.assertEqual(report["proposed_references"], [])
        self.assertEqual(report["entries"][0]["matches"][0]["surface"], "омске")
