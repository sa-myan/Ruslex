"""Book associations survive excerpt loss, migration, and promotion."""

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lexicon_core import book_refs, repair
from processing import book_reference_scan, book_references, book_membership
from processing.promotion import create_workspace, promote


class BookReferenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.live = self.root / "live.db"
        with sqlite3.connect(self.live) as db:
            db.executescript(
                (
                    Path(__file__).parent / "fixtures/empty_lexicon_schema.sql"
                ).read_text()
            )
            db.executescript("""
                INSERT INTO books VALUES(1,'Book 1',''),(2,'Book 2','');
                INSERT INTO pages VALUES(1,1,1,1,'Книга лежит на столе.','fixture'),
                    (2,2,1,1,'Другая книга.','fixture');
                INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES
                    (1,'книга','NOUN','word'),(2,'стол','NOUN','word'),
                    (3,'тайна','NOUN','word'),(4,'на столе','PREP','expression'),
                    (5,'на','PREP','word');
                INSERT INTO senses(id,lexeme_id,meaning) VALUES(1,1,'book');
                INSERT INTO surface_pages VALUES(1,'книга',1,'Книга лежит на столе.');
                INSERT INTO reviews(book_id,surface,status,entries_json)
                    VALUES(1,'книга','admitted','[["книга","NOUN","word"]]');
                INSERT INTO expression_components(expression_id,word_id,position,surface)
                    VALUES(4,5,1,'на');
            """)
        with sqlite3.connect(self.live) as db:
            repair.migrate(db)

    def test_deterministic_scan_only_recovers_unique_unblocked_glossary_rows(self):
        with sqlite3.connect(self.live) as db:
            db.execute("UPDATE pages SET markdown='Книга лежит на столе.\n| кни́га | book |' WHERE id=1")
            db.execute("UPDATE pages SET markdown=? WHERE id=2", (
                "Том читает книгу.\nтом — volume\nстолик — table\n"
                "стол объявлен | table\nтайна — mystery\nслово — word\n",
            ))
            db.executemany("INSERT INTO lexemes(id,lemma,pos) VALUES(?,?,?)",
                           [(6,"том","NOUN"), (7,"тайна","ADVB"), (8,"слово","NOUN")])
            db.executemany("INSERT INTO senses(lexeme_id,meaning) VALUES(?,?)",
                           [(2,"table"), (3,"mystery"), (6,"volume"), (7,"mystery"), (8,"word")])
            db.executemany("INSERT INTO lexeme_book_refs VALUES(?,?,?,'derived')",
                           [(2, 2, "стол"), (3, 2, "тайна"), (6, 2, "том")])
            db.execute("INSERT INTO lexeme_book_prior VALUES(?,?,?,?,?,?,?,?)",
                       book_refs.prior_row((6, 2, "тома"), "old", "remove",
                                           "Only a personal name.", "legacy"))

        before = self.live.read_bytes()
        preview = book_reference_scan.scan(self.live, self.root / "backups")
        self.assertEqual(self.live.read_bytes(), before)
        self.assertEqual(preview["ai_calls"], 0)
        self.assertEqual(preview["entries_with_exact_headword_hits"], 4)
        self.assertEqual(preview["previously_blocked_glossary_matches"], 1)
        self.assertEqual(preview["blocked_glossary_details"][0]["prior_decisions"][0]["reason"],
                         "Only a personal name.")
        self.assertEqual(preview["entries_with_deterministic_proof"], 1)
        self.assertEqual(preview["proposed_references"][0]["entry_id"], 1)

        result = book_reference_scan.scan(self.live, self.root / "backups", confirmed=True)
        self.assertEqual(result["applied_references"], 1)
        self.assertTrue(Path(result["backup"]).is_file())
        with sqlite3.connect(self.live) as db:
            self.assertEqual(list(db.execute("SELECT lexeme_id FROM lexeme_book_occurrences")), [(1,)])
            self.assertFalse(db.execute("SELECT 1 FROM lexeme_pages").fetchone())
            report = book_refs.report(db)
            self.assertEqual(report["entries_with_provenance_but_no_confirmed_reference"], 3)
            self.assertEqual(report["entries_without_any_recorded_book_source"], 4)

        again = book_reference_scan.scan(self.live, self.root / "backups", confirmed=True)
        self.assertEqual(again["live_mutation"], "none")
        self.assertEqual(again["proposed_references"], [])

    def test_fresh_ocr_review_only_sends_new_context_to_reviewer(self):
        from processing.provider import models_for

        reviewer = "openrouter/vendor/model:free"
        with sqlite3.connect(self.live) as db:
            db.executemany("INSERT INTO lexemes(id,lemma,pos) VALUES(?,?,?)",
                           [(6, "том", "NOUN"), (7, "деньги", "NOUN")])
            db.executemany("INSERT INTO senses(lexeme_id,meaning) VALUES(?,?)",
                           [(6, "volume"), (7, "money")])
            db.executemany("INSERT INTO pages VALUES(?,2,?,?,?,'fixture')", [
                (3, 3, 3, "Том купил вчера новую книгу."),
                (4, 4, 4, "На том месте стояла старая школа."),
                (5, 5, 5, "Она копит деньги на ремонт квартиры."),
                (6, 6, 6, "деньги, дом, улица"),
            ])
            db.executemany("INSERT INTO lexeme_book_refs VALUES(?,?,?,'derived')",
                           [(6, 3, "том"), (7, 5, "деньги")])
            db.execute("INSERT INTO lexeme_book_prior VALUES(?,?,?,?,?,?,?,?)",
                       book_refs.prior_row((6, 4, "том"), "previous", "remove",
                                           "The demonstrative form.", "legacy"))
        work = self.root / "reviewer-fresh"
        calls = []

        def provider(prompt, model, executable, timeout):
            self.assertEqual(models_for(model), (reviewer,))
            data = json.loads(prompt.split("INPUT:\n", 1)[1])
            self.assertEqual(data["page"], "Она копит деньги на ремонт квартиры.")
            calls.extend(entry["word"]["id"] for entry in data["entries"])
            return {"results": [
                {"key": entry["key"], "decision": "present", "confidence": "high",
                 "reason": "Saving money for repairs.", "excerpt": data["page"]}
                for entry in data["entries"]
            ]}

        ids = [6, 7]
        self.assertEqual(book_membership.plan(
            self.live, work, fresh=True, entry_ids=ids,
        )["eligible_missing_pairs"], 1)
        with self.assertRaisesRegex(ValueError, "provider/model"):
            book_membership.run(self.live, work, model="missing-provider",
                                fresh=True, max_items=1, provider=provider)
        with patch.dict(os.environ, {
            "RUSLEX_AI_PRIMARY_MODEL": reviewer,
            "RUSLEX_AI_FALLBACK_MODEL": "antigravity/something-else",
        }):
            result = book_membership.run(self.live, work, model=reviewer, fresh=True,
                                         max_items=2, entry_ids=ids, provider=provider)
            book_membership.run(self.live, work, model="openai/other", fresh=True,
                                max_items=2, entry_ids=ids, provider=provider)
        self.assertEqual(calls, [7])
        self.assertEqual(result["positive_proposals"][0]["page_id"], 5)
        self.assertEqual(result["positive_proposals"][0]["model"], reviewer)

        with self.assertRaisesRegex(ValueError, "same fresh OCR option"):
            book_membership.apply(self.live, work, self.root / "backups", confirmed=True)
        applied = book_membership.apply(self.live, work, self.root / "backups",
                                        fresh=True, confirmed=True)
        self.assertEqual(applied["applied"], {"present": 1})
        with sqlite3.connect(self.live) as db:
            self.assertEqual(list(db.execute("SELECT lexeme_id,page_id FROM lexeme_book_occurrences")), [(7, 5)])
            self.assertEqual(db.execute("SELECT blocks FROM lexeme_book_prior").fetchone()[0], 1)

    def test_legacy_admission_and_rejected_record_migration(self):
        with sqlite3.connect(self.live) as db:
            # Recreate the pre-reference schema with a completed evidence audit.
            db.execute("DROP TRIGGER book_ref_evidence")
            db.execute("DROP TRIGGER book_ref_candidate")
            db.execute("DROP VIEW lexeme_book_occurrences")
            db.execute("DROP TABLE lexeme_book_checks")
            db.execute("DROP TABLE lexeme_book_prior")
            db.execute("DROP TABLE lexeme_book_refs")
            db.execute("DELETE FROM _rx_versions WHERE version>=4")
            db.execute(
                "INSERT INTO _rx_evidence VALUES(2,1,'столе','x','uncertain','not contextual','model')"
            )
            db.execute(
                "INSERT INTO lexeme_pages VALUES(4,1,'на столе','Книга лежит на столе.',1)"
            )
            db.execute("UPDATE lexemes SET notes='Important' WHERE id=1")
            repair.set_origin(db, "senses", 1, "ai", "original")
            db.commit()
            prior = [tuple(r) for r in db.execute("SELECT * FROM lexeme_pages")]
            self.assertTrue(repair.migrate(db)["changed"])
            self.assertFalse(repair.migrate(db)["changed"])
            self.assertEqual(list(db.execute("SELECT * FROM lexeme_pages")), prior)
            self.assertEqual(
                set(db.execute("SELECT lexeme_id,page_id,kind FROM lexeme_book_refs")),
                {
                    (1, 1, "import"),
                    (2, 1, "import"),
                    (4, 1, "import"),
                    (5, 1, "derived"),
                },
            )
            self.assertEqual(
                book_refs.report(db)["entries_without_book_association"], 4
            )
            self.assertEqual(
                db.execute("SELECT origin FROM content_origins").fetchone()[0], "ai"
            )
            self.assertEqual(
                db.execute("SELECT notes FROM lexemes WHERE id=1").fetchone()[0],
                "Important",
            )

    def test_quality_deletion_keeps_import_reference_and_lexeme_undo(self):
        with sqlite3.connect(self.live) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute(
                "INSERT INTO lexeme_pages VALUES(2,1,'столе','Книга лежит на столе.',1)"
            )
            repair.remove(
                db,
                "lexeme_pages",
                "lexeme_id=?",
                (2,),
                actor="quality-audit",
                reason="uncertain",
            )
            self.assertFalse(
                db.execute("SELECT 1 FROM lexeme_pages WHERE lexeme_id=2").fetchone()
            )
            self.assertTrue(
                db.execute(
                    "SELECT 1 FROM lexeme_book_refs WHERE lexeme_id=2"
                ).fetchone()
            )
            db.execute("INSERT INTO _rx_evidence_candidates VALUES(2,2,'стол','raw',1)")
            event = repair.remove(
                db,
                "lexemes",
                "id=?",
                (2,),
                actor="owner",
                reason="test",
                identity={"lemma": "стол", "pos": "NOUN"},
            )
            self.assertFalse(
                db.execute(
                    "SELECT 1 FROM lexeme_book_refs WHERE lexeme_id=2"
                ).fetchone()
            )
            repair.undo(db, event, "owner")
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM lexeme_book_refs WHERE lexeme_id=2"
                ).fetchone()[0],
                2,
            )
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

    def test_book_processing_uses_associations_without_inventing_context(self):
        from processing import constructions, families, relations_book, storage

        with sqlite3.connect(self.live) as db:
            db.row_factory = sqlite3.Row
            db.execute("INSERT INTO lexeme_book_refs VALUES(2,1,'столе','import')")
            db.execute("INSERT INTO lexeme_book_refs VALUES(4,1,'на столе','import')")
            db.execute("UPDATE lexemes SET human_status='kept' WHERE id=2")
            entries, _ = relations_book._eligible(db, "Book 1")
            self.assertEqual({r["id"] for r in entries}, {1, 2})
            self.assertTrue(all(not r["contexts"] for r in entries))
            self.assertEqual(
                {r["word"]["id"] for r in families.inputs(db, "Book 1")}, {1, 2}
            )
            self.assertEqual(
                [r["id"] for r in storage.inputs(db, "lexemes", book="Book 1")], [2]
            )
            self.assertEqual(
                [
                    r["source_id"]
                    for r in constructions.sources(
                        db, book="Book 1", kind="expressions"
                    )
                ],
                [4],
            )
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM lexeme_pages").fetchone()[0], 0
            )

    def test_rejected_candidate_promotes_reference_not_excerpt(self):
        work = self.root / "workspace"
        create_workspace(self.live, work)
        with sqlite3.connect(work / "candidate.db") as db:
            db.execute(
                "INSERT INTO _rx_evidence_candidates VALUES(2,2,'стол','unclear',1)"
            )
            db.execute("DELETE FROM _rx_evidence_candidates")
        result = promote(self.live, work, self.root / "backups", confirmed=True)
        self.assertTrue(result["promoted"])
        with sqlite3.connect(self.live) as db:
            self.assertTrue(
                db.execute(
                    "SELECT 1 FROM lexeme_book_refs WHERE lexeme_id=2 AND page_id=2"
                ).fetchone()
            )
            self.assertFalse(
                db.execute("SELECT 1 FROM lexeme_pages WHERE lexeme_id=2").fetchone()
            )

    def test_promoted_workspace_recovers_unpublished_expression_reference(self):
        work = self.root / "processed"
        work.mkdir()
        candidate = work / "candidate.db"
        with sqlite3.connect(self.live) as source, sqlite3.connect(candidate) as dest:
            source.backup(dest)
        with sqlite3.connect(candidate) as db:
            db.execute(
                "INSERT INTO _rx_evidence VALUES(4,1,'на столе','x','remove','not useful','model')"
            )
            # Same ID but changed identity; never assume this is the same entry.
            db.execute("UPDATE lexemes SET lemma='другая' WHERE id=3")
            db.execute(
                "INSERT INTO _rx_evidence VALUES(3,1,'тайна','x','remove','not useful','model')"
            )
        (work / "promotion.json").write_text(json.dumps({"promoted": True}))
        (work / "book-run-settings.json").write_text(json.dumps({"book": "Book 1"}))
        before = candidate.read_bytes()
        preview = book_references.recover(self.live, self.root, self.root / "backups")
        self.assertEqual(preview["additional_import_references"], 1)
        self.assertEqual(
            preview["workspaces"][0]["identity_or_page_conflicts_skipped"], 1
        )
        result = book_references.recover(
            self.live, self.root, self.root / "backups", confirmed=True
        )
        self.assertEqual(result["import_references_added"], 1)
        self.assertEqual(result["derived_references_added"], 1)
        self.assertEqual(candidate.read_bytes(), before)
        self.assertEqual(
            book_references.recover(self.live, self.root, self.root / "backups")[
                "additional_import_references"
            ],
            0,
        )
        with sqlite3.connect(self.live) as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM lexeme_pages").fetchone()[0], 0
            )
            self.assertFalse(
                db.execute(
                    "SELECT 1 FROM lexeme_book_refs WHERE lexeme_id=3"
                ).fetchone()
            )

    def test_rejected_homograph_never_published_and_targeted_recovery_resumes(self):
        with sqlite3.connect(self.live) as db:
            db.execute("INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES(6,'том','NOUN','word')")
            db.execute("INSERT INTO senses(id,lexeme_id,meaning) VALUES(2,6,'volume')")
            db.execute("UPDATE pages SET markdown='Том читает книгу.' WHERE id=2")
            db.execute("INSERT INTO lexeme_book_refs VALUES(6,2,'том','import')")
            db.execute("INSERT INTO _rx_evidence VALUES(6,2,'том','x','remove','Only a proper name, not the noun','model')")
            db.execute("INSERT INTO lexeme_book_refs VALUES(2,1,'столе','import')")
            db.execute("INSERT INTO lexeme_book_refs VALUES(2,1,'стол','import')")
            db.execute("INSERT INTO lexeme_book_refs VALUES(1,2,'книгу','import')")
            db.execute("INSERT INTO lexeme_pages VALUES(1,2,'книгу','Том читает книгу.',1)")
            book_refs.install_membership(db)
            self.assertFalse(db.execute("SELECT 1 FROM lexeme_book_occurrences WHERE lexeme_id=6").fetchone())
            groups, _, _ = book_membership.candidates(db)
            self.assertNotIn((6,2),groups)
            self.assertNotIn((1,2),groups)
            self.assertIn((2,1),groups)
        calls = []
        def provider(prompt, model, executable, timeout):
            payload = json.loads(prompt.split("INPUT:\n",1)[1])
            calls.extend(e["key"] for e in payload["entries"])
            return {"results":[{"key":e["key"], "decision":"present","confidence":"high",
                                "excerpt":"Книга лежит на столе.","reason":"Unambiguous noun."}
                                for e in payload["entries"]]}
        work = self.root / "reference-review"
        first = book_membership.run(self.live,work,model="model",provider=provider)
        self.assertEqual(first["confirmed_pairs"],2)
        self.assertEqual(len(calls),2)
        book_membership.run(self.live,work,model="model",provider=provider)
        self.assertEqual(len(calls),2)
        applied = book_membership.apply(self.live,work,self.root/"backups",confirmed=True)
        self.assertEqual(applied["applied"],{"present":2})
        with sqlite3.connect(self.live) as db:
            self.assertEqual(set(db.execute("SELECT lexeme_id,page_id FROM lexeme_book_occurrences")),{(1,1),(1,2),(2,1)})
            self.assertEqual(db.execute("SELECT COUNT(*) FROM lexeme_pages").fetchone()[0],1)
            # A changed sense or page invalidates a witness, not the rest of the audit.
            db.execute("UPDATE senses SET meaning='different meaning' WHERE id=1")
            self.assertFalse(db.execute("SELECT 1 FROM lexeme_book_occurrences WHERE lexeme_id=1 AND page_id=1").fetchone())
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

    def test_reference_plan_explains_exclusions_without_writes(self):
        with sqlite3.connect(self.live) as db:
            db.executemany(
                "INSERT INTO lexeme_book_refs VALUES(?,?,?,?)",
                [(1, 2, "книга", "import"), (2, 1, "стол", "import"),
                 (2, 1, "столе", "import"), (3, 2, "тайна", "derived"),
                 (4, 1, "на столе", "import")],
            )
            db.executemany(
                "INSERT INTO lexeme_book_prior VALUES(?,?,?,?,?,?,?,?)",
                [
                    book_refs.prior_row((1, 1, "книга"), "x", "remove", "No useful contextual excerpt", "legacy"),
                    book_refs.prior_row((2, 1, "столе"), "y", "remove", "Wrong lexeme", "legacy"),
                ],
            )
            item = {
                "word": {"id": 1, "lemma": "книга", "pos": "NOUN", "entry_type": "word"},
                "link": {"lexeme_id": 1, "page_id": 2, "surface": "книга"},
                "meanings": [{"id": 1, "meaning": "book", "description": ""}],
                "page": "Другая книга.",
            }
            row = book_refs.check_row(
                item, {"decision": "uncertain", "confidence": "low", "reason": "No proof"},
                "model",
            )
            db.execute("INSERT INTO lexeme_book_checks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", row)

        before = self.live.read_bytes()
        work = self.root / "reference-review"
        result = book_membership.plan(self.live, work, entry_ids=[1, 2, 3, 4, 999])
        self.assertEqual(result["eligible_missing_pairs"], 1)
        self.assertEqual(result["pairs_with_only_blocked_or_already_reviewed_candidates"], 3)
        self.assertEqual(
            result["unconfirmed_pairs_by_reason"],
            {"already_checked": 1, "already_checked_uncertain": 1,
             "blocked_by_prior_decision": 2, "derived_only": 1, "surface_missing_from_ocr": 1},
        )
        entries = {entry["entry_id"]: entry for entry in result["entries"]}
        first = entries[1]["unconfirmed_candidates"]
        self.assertEqual(first[0]["prior_decisions"][0]["reason"], "No useful contextual excerpt")
        self.assertEqual(first[1]["applied_checks"], [{"decision": "uncertain", "reason": "No proof"}])
        self.assertEqual(entries[3]["unconfirmed_candidates"][0]["status"], "derived_only")
        self.assertEqual(entries[4]["unconfirmed_candidates"][0]["status"], "eligible")
        self.assertTrue(entries[999]["entry_not_found"])
        self.assertEqual(self.live.read_bytes(), before)
        self.assertFalse(work.exists())

    def test_teaching_review_preserves_lexical_rejections_and_prior_decisions(self):
        sample = [
            (6, "том", "NOUN", "Том читает книгу.", "том",
             "The matching form is a person's name, not a book volume."),
            (7, "бежать", "VERB", "бежать — бежал, бежала", "бежать",
             "The verb appears only in a list of forms, with no usage illustrating a meaning."),
            (8, "мало", "ADVB", "мало, давно, рано", "мало",
             "It appears only in a stress drill list, with no context showing a small amount."),
            (9, "доброе утро", "OTHER", "Программа «Доброе утро»", "Доброе утро",
             "The phrase occurs only in a program title, not as a greeting in use."),
            (10, "деньги", "NOUN", "Деньги", "деньги", ""),
            (11, "бежать", "VERB", "бежать — бежал, бежала", "бежал",
             "The form drill gives no subject or situation to distinguish the verb's senses."),
        ]
        with sqlite3.connect(self.live) as db:
            for wid, lemma, pos, page, surface, reason in sample:
                if wid != 11:
                    db.execute("INSERT INTO lexemes(id,lemma,pos) VALUES(?,?,?)", (wid, lemma, pos))
                db.execute("INSERT INTO pages VALUES(?,2,?,?,?,'fixture')", (wid, wid, wid, page))
                key = (7 if wid == 11 else wid, wid, surface)
                db.execute("INSERT INTO lexeme_book_refs VALUES(?,?,?,?)",
                           (*key, "import" if reason else "derived"))
                if reason:
                    db.execute("INSERT INTO lexeme_book_prior VALUES(?,?,?,?,?,?,?,?)",
                               book_refs.prior_row(key, str(wid), "remove", reason, "legacy"))
            # Even a matching teaching-format objection cannot supersede a
            # second decision about the lexical identity of a candidate.
            db.execute("INSERT INTO lexeme_book_prior VALUES(?,?,?,?,?,?,?,?)",
                       book_refs.prior_row((7, 11, "бежал"), "extra", "remove",
                                           "The form belongs to a different lexeme.", "legacy"))

        work = self.root / "teaching-review"
        ids = [6, 7, 8, 9, 10]
        preview = book_membership.plan(self.live, work, teaching=True, entry_ids=ids)
        self.assertEqual(preview["eligible_missing_pairs"], 2)
        calls = []

        def provider(prompt, model, executable, timeout):
            self.assertIn("Every candidate below had its contextual example removed", prompt)
            entry = json.loads(prompt.split("INPUT:\n", 1)[1])["entries"][0]
            wid = entry["word"]["id"]
            calls.append(wid)
            if wid == 7:
                decision = {"decision": "present", "confidence": "high",
                            "excerpt": "бежать — бежал, бежала", "reason": "The headword has its past forms."}
            else:
                decision = {"decision": "present", "confidence": "high",
                            "excerpt": "мало", "reason": "Unlabelled stress drill."}
            return {"results": [{"key": entry["key"], **decision}]}

        result = book_membership.run(self.live, work, model="model", teaching=True,
                                     entry_ids=ids, provider=provider)
        self.assertEqual(result["checks_present"], 1)
        self.assertEqual(result["checks_uncertain"], 1)
        self.assertEqual(calls, [7, 8])
        self.assertFalse(book_membership.plan(self.live, work)["checks_present"])
        review = book_membership.plan(self.live, work, teaching=True, entry_ids=[7])
        self.assertEqual(review["entries"][0]["unconfirmed_candidates"][0]["saved_proposal"]["witness"],
                         "бежать — бежал, бежала")
        with self.assertRaisesRegex(ValueError, "same teaching-material option"):
            book_membership.apply(self.live, work, self.root / "backups", confirmed=True)

        applied = book_membership.apply(self.live, work, self.root / "backups",
                                        confirmed=True, teaching=True)
        self.assertEqual(applied["applied"], {"present": 1, "uncertain": 1, "teaching_blocks_resolved": 1})
        with sqlite3.connect(self.live) as db:
            self.assertEqual(list(db.execute("SELECT lexeme_id,page_id FROM lexeme_book_occurrences")), [(7, 7)])
            self.assertEqual(list(db.execute("SELECT decision,reason FROM lexeme_book_prior WHERE blocks=0")),
                             [("remove", sample[1][5])])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM lexeme_pages").fetchone()[0], 0)
        book_membership.run(self.live, work, model="model", teaching=True,
                            entry_ids=ids, provider=provider)
        self.assertEqual(calls, [7, 8])

    def test_exact_glossary_witness_and_historical_veto(self):
        self.assertEqual(book_refs.exact_proof("том — volume", "том", "том — volume"),"том — volume")
        for excerpt in ("том","том —","Том — volume","том — book"):
            with self.assertRaises(ValueError):
                book_refs.exact_proof("том — volume", "том", excerpt)
        self.assertTrue(book_refs.prior_blocks("remove","Only the proper name Tom"))
        self.assertTrue(book_refs.prior_blocks("remove","Not useful"))
        self.assertFalse(book_refs.prior_blocks("remove","The word appears only in a vocabulary list"))

    def test_reuses_saved_audit_with_no_new_calls(self):
        from processing import quality
        with sqlite3.connect(self.live) as db:
            db.execute("INSERT INTO _rx_evidence_candidates VALUES(2,1,'столе','Книга лежит на столе.',1)")
            db.row_factory = sqlite3.Row
            item = next(i for i in quality.inputs(db,"evidence") if i["word"]["id"]==2)
            fp = repair.fingerprint(item)
            db.execute("INSERT INTO _rx_evidence VALUES(2,1,'столе',?,'keep','clear noun','model')",(fp,))
            db.execute("DELETE FROM _rx_evidence_candidates")
            book_refs.install_membership(db)
        directory = self.root/"old-audit"/"quality"
        directory.mkdir(parents=True)
        (directory/f"{item['key']}-{fp}.json").write_text(json.dumps({
            "kind":"evidence","input":{k:v for k,v in item.items() if k!="page"},
            "fingerprint":fp,"model":"model","result":{"decision":"keep","confidence":"high",
            "excerpt":"Книга лежит на столе.","reason":"clear noun"}}))
        result = book_references.recover(self.live,self.root,self.root/"backups",confirmed=True)
        self.assertEqual(result["confirmed_from_saved_ai_without_new_calls"],1)
        with sqlite3.connect(self.live) as db:
            self.assertTrue(db.execute("SELECT 1 FROM lexeme_book_occurrences WHERE lexeme_id=2").fetchone())
            self.assertEqual(db.execute("SELECT COUNT(*) FROM lexeme_pages").fetchone()[0],0)

    def test_v4_raw_reference_never_becomes_public_and_prior_veto_overrides_positive(self):
        with sqlite3.connect(self.live) as db:
            db.execute("DROP VIEW lexeme_book_occurrences")
            db.execute("DROP TABLE lexeme_book_checks")
            db.execute("DROP TABLE lexeme_book_prior")
            db.execute("DELETE FROM _rx_versions WHERE version>=5")
            db.execute("INSERT INTO lexeme_book_refs VALUES(2,1,'столе','import')")
            db.execute("INSERT INTO _rx_evidence VALUES(2,1,'столе','x','remove','Wrong lexeme','model')")
            db.commit()
            repair.migrate(db)
            self.assertTrue(db.execute("SELECT 1 FROM lexeme_book_refs WHERE lexeme_id=2").fetchone())
            item = {"word":{"id":2,"lemma":"стол","pos":"NOUN","entry_type":"word"},
                    "link":{"lexeme_id":2,"page_id":1,"surface":"столе"},
                    "meanings":[],"page":"Книга лежит на столе."}
            row = book_refs.check_row(item,{"decision":"present","confidence":"high",
                    "excerpt":"Книга лежит на столе.","reason":"plausible"},"new-model")
            db.execute("INSERT INTO lexeme_book_checks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",row)
            self.assertFalse(db.execute("SELECT 1 FROM lexeme_book_occurrences WHERE lexeme_id=2").fetchone())

    def test_future_quality_audit_records_glossary_membership_without_second_call(self):
        from processing import quality
        with sqlite3.connect(self.live) as db:
            db.execute("UPDATE pages SET markdown='стол — table' WHERE id=1")
            db.execute("INSERT INTO _rx_evidence_candidates VALUES(2,1,'стол','стол — table',1)")
        calls = []
        def provider(prompt, model, executable, timeout):
            calls.append(prompt)
            return {"decision":"uncertain","confidence":"high","excerpt":"","reason":"Only glossary evidence",
                    "membership":{"decision":"present","confidence":"high","excerpt":"стол — table","reason":"Glossary identifies noun"}}
        work = self.root/"future"
        quality.run(self.live,work,kind="evidence",model="model",only_candidates=True,provider=provider)
        quality.apply(self.live,work,self.root/"backups",confirmed=True)
        self.assertEqual(len(calls),1)
        with sqlite3.connect(self.live) as db:
            self.assertTrue(db.execute("SELECT 1 FROM lexeme_book_occurrences WHERE lexeme_id=2").fetchone())
            self.assertFalse(db.execute("SELECT 1 FROM lexeme_pages WHERE lexeme_id=2").fetchone())
