"""End-to-end corpus preview, additive publication and subsequent imports."""

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from lexicon_core import learner, repair
from processing import (
    monitor,
    corpus_senses as corpus,
    learner_editor as editor,
    learner_senses as job,
    expression_completion as ec,
)


class Completion(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.live = self.root / "dict.db"
        self.status = self.root / "status/learner"
        self.backups = self.root / "backups"
        self.questions = []
        self.rejected = False
        with sqlite3.connect(self.live) as db:
            db.executescript(
                (
                    Path(__file__).parent / "fixtures/empty_lexicon_schema.sql"
                ).read_text()
            )
            repair.migrate(db)
            db.executescript("""
                INSERT INTO books VALUES(1,'a',''),(2,'b','');
                INSERT INTO pages VALUES(1,1,1,1,'Прибор измеряет мощность дозы в помещении.','test');
                INSERT INTO lexemes(id,lemma,pos,human_status) VALUES(1,'мощность','NOUN','kept'),(2,'доза','NOUN','kept');
                INSERT INTO senses(id,lexeme_id,meaning) VALUES(17,1,'power'),(18,2,'dose');
                INSERT INTO lexeme_pages VALUES(1,1,'мощность','',1),(2,1,'дозы','',1);
            """)

    def model(self, prompt, *args):
        answer = dict(confidence="high", reason="Textbook context confirms this use.")
        if prompt.startswith(ec.DISCOVER):
            data = json.loads(prompt[len(ec.DISCOVER) :])
            self.questions.append(data["phrase"])
            return dict(
                answer,
                lemma="мощность дозы",
                pos="NOUN",
                components=[["мощность", "NOUN"], ["доза", "NOUN"]],
                accepted=list(range(len(data["examples"]))),
            )
        if prompt.startswith(ec.VERIFY):
            return dict(answer, accept=not self.rejected)
        if prompt.startswith(corpus.COMPARE):
            return dict(answer, prefer="C")
        if prompt.startswith(editor.POLICY):
            if editor.CHECK in prompt:
                return dict(answer, accept=True)
            data = json.loads(prompt.split(editor.EDIT)[1])
            return dict(
                groups=[
                    dict(
                        section="main", uses=[i], meaning=data["uses"][i - 1]["meaning"]
                    )
                    for i in data["new_ids"]
                ],
                routes={"terms": data["pending_pattern_ids"]},
            )
        if prompt.startswith(corpus.VERIFY):
            return dict(answer, accept=True)
        self.assertTrue(prompt.startswith(corpus.DRAFT))
        data = json.loads(prompt[len(corpus.DRAFT) :])
        if data["established"]:
            return dict(answer, senses=[], links=[])
        return dict(
            answer,
            senses=[
                dict(
                    meaning={
                        "мощность": "power",
                        "доза": "dose",
                        "мощность дозы": "dose rate",
                    }[data["lemma"]],
                    description="",
                    quote=data["passages"][0]["raw"],
                    passage=0,
                    tags=dict(semantic=[], grammatical=[], usage=[]),
                    patterns=(
                        ["мощность дозы"]
                        if data["entry_type"] != "expression"
                        else ["новый прибор"]
                    ),
                    examples=[
                        dict(
                            russian="Какова мощность дозы?",
                            english="What is the dose rate?",
                        )
                    ],
                )
            ],
            links=[],
        )

    def prepare(self):
        pilot = job.run(self.live, self.root, "corpus", provider=self.model)
        self.assertFalse(self.questions)
        return job.run(
            self.live,
            self.root,
            "full",
            strategy="corpus",
            approve=pilot["revision"],
            provider=self.model,
        )

    def publish(self, result):
        return job.publish(
            self.live, self.root, result["revision"], expression_backups=self.backups
        )

    def test_progress_covers_the_full_rebuild_and_expression_stages(self):
        snapshots = self.root / "snapshots"
        with monitor.controller(snapshots, "Learner senses · full rebuild"):
            self.prepare()
        (path,) = snapshots.glob("*.json")
        run = json.loads(path.read_text())
        self.assertEqual(run["state"], "completed")
        self.assertEqual((run["completed"], run["total"]), (3, 3))
        self.assertIn("Sense comparison", run["next"])
        events = [event["message"] for event in run["events"]]
        for stage in (
            "Learner entries",
            "Expression checks",
            "Expression cards",
            "Checking staged entries",
        ):
            self.assertIn(stage, events)
        self.assertNotIn("мощность", path.read_text())

    def test_add_once_and_refresh(self):
        original = self.live.read_bytes()
        result = self.prepare()
        self.assertEqual(original, self.live.read_bytes())
        self.assertEqual(self.questions, ["мощность дозы"])
        self.assertEqual(result["expression_completion"]["created"], 1, result)
        self.assertEqual(result["ready"], 3)
        with self.assertRaisesRegex(ValueError, "include-expressions"):
            job.publish(self.live, self.root, result["revision"])
        receipt = self.publish(result)
        self.assertTrue(Path(receipt["backup"]).exists())
        with sqlite3.connect(self.live) as db:
            self.assertEqual(
                db.execute("SELECT id,meaning FROM senses ORDER BY id").fetchall(),
                [(17, "power"), (18, "dose"), (19, "dose rate")],
            )
            for i in (1, 2):
                self.assertEqual(
                    learner.current(self.status, db, i)[0]["items"][0]["target"], 3
                )
            self.assertEqual(
                learner.current(self.status, db, 3)[0]["meaning"], "dose rate"
            )
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM expression_components").fetchone()[0],
                2,
            )
        fresh = job.run(self.live, self.root, "refresh", provider=self.model)
        self.assertEqual(fresh["calls"], 0)
        self.assertEqual(fresh["expression_completion"]["created"], 0)
        with sqlite3.connect(self.live) as db:
            db.execute(
                "INSERT INTO pages VALUES(2,2,1,1,'Работа с мощностью дозы описана в книге.','test')"
            )
        changed = job.run(self.live, self.root, "refresh", provider=self.model)
        self.assertEqual(changed["expression_completion"]["updated"], 1, changed)
        self.publish(changed)
        with sqlite3.connect(self.live) as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM lexemes").fetchone()[0], 3
            )
            self.assertEqual(
                db.execute(
                    "SELECT surface FROM lexeme_pages WHERE lexeme_id=3 AND page_id=2"
                ).fetchone()[0],
                "мощностью дозы",
            )
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertNotIn("новый прибор", self.questions)

    def test_declined_does_not_hold_words(self):
        self.rejected = True
        result = self.prepare()
        self.assertEqual(result["expression_completion"]["held"], 1)
        self.assertEqual(result["ready"], 2)
        job.publish(self.live, self.root, result["revision"])
        with sqlite3.connect(self.live) as db:
            self.assertNotIn(
                "target", learner.current(self.status, db, 1)[0]["items"][0]
            )

    def test_prior_deletion_and_stale_preview(self):
        result = self.prepare()
        with sqlite3.connect(self.live) as db:
            db.execute("INSERT INTO _rx_deleted VALUES('мощность дозы','OTHER',99)")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.publish(result)
        self.assertFalse((self.status / "active.json").exists())
        self.questions.clear()
        self.assertEqual(self.prepare()["expression_completion"]["created"], 0)
        self.assertFalse(self.questions)

    def test_missing_proof_cannot_publish(self):
        result = self.prepare()
        for p in (self.root / "audits/learner/answers/expression-check").glob("*.json"):
            p.unlink()
        with self.assertRaisesRegex(ValueError, "checkpoint"):
            self.publish(result)
        self.assertFalse((self.status / "active.json").exists())
        with sqlite3.connect(self.live) as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM lexemes").fetchone()[0], 2
            )

    def test_page_extractor_entry_reused_and_missing_component_link_filled(self):
        with sqlite3.connect(self.live) as db:
            db.executescript("""
                INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES(42,'мощность дозы','NOUN','expression');
                INSERT INTO senses(id,lexeme_id,meaning) VALUES(99,42,'dose rate');
                INSERT INTO expression_components(expression_id,word_id,position,surface) VALUES(42,2,2,'дозы');
                INSERT INTO lexeme_pages VALUES(42,1,'мощность дозы','Прибор измеряет мощность дозы в помещении.',1);
            """)
        result = self.prepare()
        info = result["expression_completion"]
        self.assertEqual(
            (info["created"], info["updated"], info["links"], info["references"]),
            (0, 1, 1, 0),
        )
        self.publish(result)
        with sqlite3.connect(self.live) as db:
            self.assertEqual(
                db.execute("SELECT id FROM senses WHERE lexeme_id=42").fetchall(),
                [(99,)],
            )
            self.assertEqual(
                learner.current(self.status, db, 1)[0]["items"][0]["target"], 42
            )

    def test_stressed_witness_and_no_recursion(self):
        with sqlite3.connect(self.live) as db:
            db.execute(
                "UPDATE pages SET markdown='Прибор измеряет мо́щность до́зы в помещении. Новый прибор.'"
            )
        result = self.prepare()
        self.assertEqual(result["expression_completion"]["created"], 1, result)
        self.assertEqual(self.questions, ["мощность дозы"])
        self.publish(result)

    def test_late_failure_rolls_back_every_addition(self):
        from unittest.mock import patch

        result = self.prepare()
        with patch.object(
            corpus, "search_index", side_effect=RuntimeError("disk fault")
        ):
            with self.assertRaisesRegex(RuntimeError, "disk fault"):
                self.publish(result)
        self.assertFalse((self.status / "active.json").exists())
        with sqlite3.connect(self.live) as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM lexemes").fetchone()[0], 2
            )
        self.publish(result)

    def test_activation_recovery_after_commit(self):
        from unittest.mock import patch

        result = self.prepare()
        real = job.atomic_json

        def interrupted(path, obj):
            if path.name == "active.json":
                raise OSError("activation interrupted")
            real(path, obj)

        with patch.object(job, "atomic_json", side_effect=interrupted):
            with self.assertRaises(OSError):
                self.publish(result)
        self.publish(result)
        with sqlite3.connect(self.live) as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM expression_components").fetchone()[0],
                2,
            )

    def test_rejected_candidate_for_old_entry_cannot_return(self):
        with sqlite3.connect(self.live) as db:
            db.executescript("""
                INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES(42,'мощность дозы','NOUN','expression');
                INSERT INTO senses(id,lexeme_id,meaning) VALUES(99,42,'dose rate');
                INSERT INTO lexeme_book_prior VALUES(42,1,'мощность дозы','abc','remove','wrong','human',1);
            """)
        result = self.prepare()
        self.assertEqual(result["expression_completion"]["updated"], 0)
        self.assertFalse(self.questions)
