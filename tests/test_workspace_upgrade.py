import sqlite3
import tempfile
import unittest
from pathlib import Path

from lexicon_core import repair
from processing.promotion import create_workspace, plan, promote
from processing.workspace_upgrade import upgrade


class WorkspaceUpgradeTests(unittest.TestCase):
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
            db.execute(
                "INSERT INTO lexemes(id,lemma,pos,notes) VALUES(1,'книга','NOUN','Human note')"
            )
            db.execute("INSERT INTO senses(id,lexeme_id,meaning) VALUES(1,1,'book')")
            db.execute("INSERT INTO books VALUES(1,'Book','')")
            db.execute("INSERT INTO pages VALUES(1,1,1,1,'Я читаю книгу.','fixture')")
        self.work = self.root / "book"
        create_workspace(self.live, self.work)
        self.batch = self.work / "paid-output.json"
        self.batch.write_text('{"retained":"unchanged"}')
        with sqlite3.connect(self.work / "candidate.db") as db:
            db.execute("INSERT INTO lexemes(id,lemma,pos) VALUES(2,'читать','VERB')")
            db.execute("INSERT INTO senses(id,lexeme_id,meaning) VALUES(2,2,'read')")
            db.execute(
                "INSERT INTO lexeme_pages VALUES(2,1,'читаю','Я читаю книгу.',1)"
            )
        with sqlite3.connect(self.live) as db:
            repair.migrate(db)

    def test_rehearsal_preserves_files_and_confirm_preserves_paid_output_and_ids(self):
        baseline = (self.work / "baseline.db").read_bytes()
        candidate = (self.work / "candidate.db").read_bytes()
        result = upgrade(self.live, self.work)
        self.assertTrue(result["compatible"])
        self.assertEqual(result["links_needing_validation"], 1)
        self.assertEqual((self.work / "baseline.db").read_bytes(), baseline)
        self.assertEqual((self.work / "candidate.db").read_bytes(), candidate)
        self.assertTrue(upgrade(self.live, self.work, confirmed=True)["upgraded"])
        self.assertEqual(self.batch.read_text(), '{"retained":"unchanged"}')
        self.assertEqual(
            (self.work / "before-core-upgrade/baseline.db").read_bytes(), baseline
        )
        with sqlite3.connect(self.work / "candidate.db") as db:
            self.assertEqual(
                db.execute("SELECT lemma FROM lexemes WHERE id=2").fetchone()[0],
                "читать",
            )
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM _rx_evidence_candidates").fetchone()[
                    0
                ],
                1,
            )
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM lexeme_pages").fetchone()[0], 0
            )
        self.assertEqual(plan(self.live, self.work)["unvalidated_source_links"], 1)
        with self.assertRaisesRegex(RuntimeError, "Unvalidated"):
            promote(self.live, self.work, self.root / "backups", confirmed=True)
        self.assertFalse(upgrade(self.live, self.work, confirmed=True)["upgraded"])

    def test_later_manual_edit_prevents_upgrade_without_touching_originals(self):
        original = (self.work / "candidate.db").read_bytes()
        with sqlite3.connect(self.live) as db:
            db.execute("UPDATE lexemes SET notes='Later human edit' WHERE id=1")
        with self.assertRaisesRegex(RuntimeError, "Live dictionary changed"):
            upgrade(self.live, self.work, confirmed=True)
        self.assertEqual((self.work / "candidate.db").read_bytes(), original)
        self.assertFalse((self.work / "before-core-upgrade").exists())

    def test_already_promoted_workspace_can_resume_aftercare(self):
        (self.work / "promotion.json").write_text("{}")
        self.assertIn("aftercare", upgrade(self.live, self.work)["reason"])

    def test_changed_legacy_identity_is_not_silently_remapped(self):
        for path in (self.work / "baseline.db", self.work / "candidate.db"):
            with sqlite3.connect(path) as db:
                db.execute("UPDATE lexemes SET pos='PRON' WHERE id=1")
        import hashlib, json

        path = self.work / "manifest.json"
        manifest = json.loads(path.read_text())
        manifest["baseline_sha256"] = hashlib.sha256(
            (self.work / "baseline.db").read_bytes()
        ).hexdigest()
        path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(RuntimeError, "identities changed"):
            upgrade(self.live, self.work, confirmed=True)

    def test_v1_workspace_upgrades_without_reauditing_validated_evidence(self):
        import hashlib, json

        upgrade(self.live, self.work, confirmed=True)
        for name in ("baseline.db", "candidate.db"):
            with sqlite3.connect(self.work / name) as db:
                db.execute("ALTER TABLE lexeme_relations DROP COLUMN explanation")
                db.execute("ALTER TABLE lexeme_relations DROP COLUMN ai_explanation")
                db.execute("DELETE FROM _rx_versions WHERE version>=2")
        with sqlite3.connect(self.work / "candidate.db") as db:
            db.execute("DELETE FROM _rx_evidence_candidates")
            db.execute(
                "INSERT INTO lexeme_pages VALUES(2,1,'читаю','Я читаю книгу.',1)"
            )
        path = self.work / "manifest.json"
        manifest = json.loads(path.read_text())
        manifest["baseline_sha256"] = hashlib.sha256(
            (self.work / "baseline.db").read_bytes()
        ).hexdigest()
        path.write_text(json.dumps(manifest))
        original = (self.work / "candidate.db").read_bytes()
        self.assertTrue(upgrade(self.live, self.work)["compatible"])
        self.assertEqual((self.work / "candidate.db").read_bytes(), original)
        self.assertTrue(upgrade(self.live, self.work, confirmed=True)["upgraded"])
        self.assertTrue(
            (
                self.work / f"before-core-upgrade-v{repair.VERSION}/candidate.db"
            ).is_file()
        )
        self.assertEqual(self.batch.read_text(), '{"retained":"unchanged"}')
        with sqlite3.connect(self.work / "candidate.db") as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM lexeme_pages").fetchone()[0], 1
            )
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM _rx_evidence_candidates").fetchone()[
                    0
                ],
                0,
            )
        self.assertEqual(plan(self.live, self.work)["unvalidated_source_links"], 0)
