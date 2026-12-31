import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from lexicon_core import learner, repair
from processing import learner_senses as job


def proposal():
    return dict(
        action="group",
        confidence="high",
        reason="The governing noun supplies the distinction.",
        groups=[
            dict(
                ids=[1, 2],
                meaning="Russian–Chinese",
                alternatives=["Russo-Chinese"],
                usage=[
                    "Dictionary titles indicate translation direction.",
                    "A joint work involves both countries.",
                ],
            )
        ],
    )


class LearnerSenses(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.live = self.root / "lexicon.db"
        self.status = self.root / "status" / "learner"
        with sqlite3.connect(self.live) as db:
            db.executescript(
                (
                    Path(__file__).parent / "fixtures/empty_lexicon_schema.sql"
                ).read_text()
            )
            repair.migrate(db)
            db.executescript("""
            INSERT INTO lexemes(id,lemma,pos,notes) VALUES(643,'русско-китайский','ADJF','private test note'),
                (644,'видеть','VERB','');
            INSERT INTO senses(id,lexeme_id,meaning) VALUES(1,643,'Russian–Chinese'),(2,643,'Russo-Chinese'),
                (3,644,'to see'),(4,644,'archived'); UPDATE senses SET active=0 WHERE id=4;
            INSERT INTO examples(id,sense_id,russian,english) VALUES(1,1,'Где словарь?','Where is the dictionary?');
            """)
        self.calls = []

    def provider(self, prompt, *args):
        self.calls.append(prompt)
        self.assertNotIn("private test note", prompt)
        if prompt.startswith(job.VERIFY):
            return dict(accept=True, reason="Both usages survive.")
        if "русско-китайский" in prompt[len(job.PROMPT) :]:
            return proposal()
        return dict(action="keep", confidence="high", reason="Clear entry.", groups=[])

    def pilot(self):
        return job.run(self.live, self.root, "pilot", provider=self.provider)

    def full(self):
        pilot = self.pilot()
        return job.run(
            self.live,
            self.root,
            "full",
            approve=pilot["revision"][:12],
            provider=self.provider,
        )

    def test_pilot_full_publish_and_fallback(self):
        before = self.live.read_bytes()
        with self.assertRaises(ValueError):
            job.run(
                self.live,
                self.root,
                "full",
                approve="incorrect",
                provider=self.provider,
            )
        with self.assertRaises(ValueError):
            job.run(self.live, self.root, "refresh", provider=self.provider)
        self.assertFalse(self.calls)
        pilot = self.pilot()
        self.assertEqual(pilot["calls"], 3)
        self.assertEqual(pilot["ready"], 1)
        with self.assertRaises(ValueError):
            job.publish(self.live, self.root, pilot["revision"])
        full = self.full()
        self.assertEqual(full["calls"], 0)
        self.assertEqual(full["reused"], 2)
        with self.assertRaises(ValueError):
            job.publish(self.live, self.root, pilot["revision"])
        result = job.publish(self.live, self.root, full["revision"][:12])
        self.assertEqual(result["learner_cards"], 1)
        self.assertEqual(self.live.read_bytes(), before)
        with sqlite3.connect(self.live) as db:
            self.assertEqual(
                learner.current(self.status, db, 643), proposal()["groups"]
            )
            self.assertIsNone(learner.current(self.status, db, 644))
            db.execute("UPDATE senses SET description='edited' WHERE id=1")
            self.assertIsNone(learner.current(self.status, db, 643))
        with self.assertRaises(ValueError):
            job.publish(self.live, self.root, full["revision"])
        updated = job.run(self.live, self.root, "refresh", provider=self.provider)
        self.assertEqual(updated["reused"], 1)
        pointer = self.status / "active.json"
        state = json.loads(pointer.read_text())
        pointer.write_text(json.dumps(dict(state, version="prior")))
        with self.assertRaisesRegex(ValueError, "policy changed"):
            job.run(self.live, self.root, "refresh", provider=self.provider)

    def test_scope_and_curated_glosses_block_grouping(self):
        with sqlite3.connect(self.live) as db:
            db.execute(
                "INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,source_sense_id,relation_type) VALUES(643,644,1,'related')"
            )
        self.assertEqual(self.pilot()["held"], 1)
        with sqlite3.connect(self.live) as db:
            db.execute("DELETE FROM lexeme_relations")
            repair.set_origin(db, "senses", 1, "human")
        self.assertEqual(self.pilot()["held"], 1)
        self.assertEqual(
            len(self.calls), 4
        )  # Removing the link changes both endpoints.

    def test_kept_falls_back_without_rereviewing_user_decisions(self):
        full = self.full()
        job.publish(self.live, self.root, full["revision"])
        with sqlite3.connect(self.live) as db:
            db.execute("UPDATE lexemes SET human_status='kept' WHERE id=643")
            self.assertIsNone(learner.current(self.status, db, 643))
        self.assertEqual(self.pilot()["ready"], 0)

    def test_no_fabricated_dropped_or_repeated_id(self):
        with sqlite3.connect(self.live) as db:
            word = learner.snapshots(db, 643)[643]
        for ids in ([1], [1, 1, 2], [1, 3], [1, True], [1, 2, 4]):
            response = proposal()
            response["groups"][0]["ids"] = ids
            with self.assertRaises(ValueError):
                job.validate(word, response)
        with self.assertRaises(ValueError):
            job.validate(word, dict(proposal(), action="split"))

    def test_disagreement_and_corrupt_preview(self):
        model = Mock(
            side_effect=lambda prompt, *args: (
                {"accept": False, "reason": "Possible technical distinction."}
                if prompt.startswith(job.VERIFY)
                else self.provider(prompt, *args)
            )
        )
        result = job.run(self.live, self.root, "pilot", provider=model)
        self.assertEqual(result["ready"], 0)
        path = self.status / "pilot.json"
        report = json.loads(path.read_text())
        report["rows"].pop()
        path.write_text(json.dumps(report))
        with self.assertRaises(ValueError):
            job.run(
                self.live, self.root, "full", approve=result["revision"], provider=model
            )

    def test_sample_is_bounded_and_covers_both_extremes(self):
        words = {
            i: dict(
                id=i,
                lemma=str(i),
                senses=[1] * (1 if i < 50 else i),
                links=[],
                entry_type="word",
            )
            for i in range(1, 101)
        }
        picked = job.sample(words)
        self.assertEqual(len(picked), 24)
        self.assertEqual(len({w["id"] for w in picked}), 24)
        self.assertTrue(any(len(w["senses"]) == 1 for w in picked))
        self.assertIn(words[100], picked)
