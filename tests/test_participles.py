"""Attested participle backfill regressions using a deterministic fake morph."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

from processing.participles import initialize, backfill, plan, _candidates, SCHEMA
from processing.storage import read_database, write_database

SCHEMA_FILE = Path(__file__).parent / "fixtures" / "empty_lexicon_schema.sql"


class Tag:
    def __init__(self, pos, *features):
        self.POS = pos
        self.grammemes = frozenset({pos, *features})


class Parse:
    def __init__(self, form, pos, parent, features=(), forms=None):
        self.word = form
        self.tag = Tag(pos, *features)
        self.normal_form = parent
        self.is_known = True
        self.lexeme = forms or []


class FakeMorph:
    def __init__(self):
        full = Parse("прочитанный", "PRTF", "прочитать",
                     ("past", "pssv", "sing", "masc", "nomn"))
        short = Parse("прочитан", "PRTS", "прочитать",
                      ("past", "pssv", "sing", "masc"))
        plural = Parse("прочитанные", "PRTF", "прочитать",
                       ("past", "pssv", "plur", "nomn"))
        feminine = Parse("прочитана", "PRTS", "прочитать",
                         ("past", "pssv", "sing", "femn"))
        neuter = Parse("прочитано", "PRTS", "прочитать",
                       ("past", "pssv", "sing", "neut"))
        short_plural = Parse("прочитаны", "PRTS", "прочитать",
                             ("past", "pssv", "plur"))
        full.lexeme = short.lexeme = plural.lexeme = [
            full, short, plural, feminine, neuter, short_plural]
        verb = Parse("прочитать", "INFN", "прочитать")
        ambiguous = Parse("учёный", "PRTF", "учить",
                           ("past", "pssv", "sing", "masc", "nomn"))
        ambiguous.lexeme = [ambiguous]
        adjective = Parse("учёный", "ADJF", "учёный")
        verb_uchit = Parse("учить", "INFN", "учить")
        self.words = {
            "прочитанный": [full],
            "прочитанные": [plural],
            "прочитан": [short],
            "прочитать": [verb],
            "учёный": [adjective, ambiguous],
            "учить": [verb_uchit],
        }

    def parse(self, word):
        return self.words.get(word, [])


class ParticipleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.dbpath = self.root / "lexicon.db"
        db = sqlite3.connect(self.dbpath)
        db.executescript(SCHEMA_FILE.read_text())
        db.execute("INSERT INTO books(title,edition) VALUES('technical_book2','')")
        db.execute(
            """INSERT INTO pages(book_id,pdf_page,printed_page,markdown,source)
               VALUES(1,3,3,'прочитанные прочитан учёный','ocr')"""
        )
        db.execute(
            "INSERT INTO lexemes(lemma,pos,human_status) VALUES('прочитать','VERB','kept')")
        db.execute(
            "INSERT INTO lexemes(lemma,pos,human_status) VALUES('рад','ADJF','kept')")
        for surface, lemma, pos in [
            ("прочитанные", "прочитать", "VERB"),
            ("прочитан", "прочитать", "VERB"),
            ("учёный", "учёный", "ADJF"),
        ]:
            db.execute(
                """INSERT INTO reviews(book_id,surface,status,entries_json)
                   VALUES(1,?,'admitted',?)""",
                (surface, json.dumps([[lemma, pos, "word"]], ensure_ascii=False)),
            )
            db.execute(
                """INSERT INTO surface_pages(page_id,surface,count,context)
                   VALUES(1,?,1,?)""",
                (surface, f"Context: {surface}"),
            )
        db.commit()
        db.close()
        self.morph = FakeMorph()

    def test_normalization_restores_participial_lemmas(self):
        full, issue = _candidates("прочитанные", self.morph)
        self.assertFalse(issue)
        self.assertEqual(full[0]["lemma"], "прочитанный")
        self.assertEqual(full[0]["verb"], "прочитать")
        short, issue = _candidates("прочитан", self.morph)
        self.assertFalse(issue)
        self.assertEqual(short[0]["lemma"], "прочитан")
        self.assertEqual(short[0]["full"], "прочитанный")
        self.assertEqual(short[0]["pos"], "PRTS")
        ambiguous, issue = _candidates("учёный", self.morph)
        self.assertEqual(ambiguous, [])
        self.assertEqual(issue, "ambiguous_with_other_reading")

    def test_participle_inflections_do_not_include_verb_finite_forms(self):
        from processing.paradigms import generate, SCHEMA as FORM_SCHEMA
        full_forms, issue = generate("прочитанный", "PRTF", self.morph)
        self.assertFalse(issue)
        by_form = {form: tags for form, tags in full_forms}
        self.assertIn("прочитанные", by_form)
        self.assertIn("прочитан", by_form)
        self.assertNotIn("прочитать", by_form)

        short_forms, issue = generate("прочитан", "PRTS", self.morph)
        self.assertFalse(issue)
        self.assertTrue(all("PRTS" in tags for _, tags in short_forms))
        self.assertNotIn("прочитать", {form for form, _ in short_forms})
        self.assertNotIn("прочитанный", {form for form, _ in short_forms})

        with write_database(self.dbpath) as db:
            db.executescript(FORM_SCHEMA)
        initialize(self.dbpath, self.root / "backups")
        result = backfill(self.dbpath, self.root / "backups",
                          confirmed=True, morph=self.morph)
        self.assertGreater(result["generated_forms"]["forms_added"], 0)

    def test_plan_then_backfill_is_idempotent_without_touching_existing_entries(self):
        before = plan(self.dbpath, book="technical_book2", morph=self.morph)
        self.assertFalse(before["schema_installed"])
        self.assertEqual(before["candidate_entries"], 2)
        initial = initialize(self.dbpath, self.root / "backups")
        self.assertTrue(initial["changed"])
        self.assertFalse(initialize(self.dbpath, self.root / "backups")["changed"])
        preview = plan(self.dbpath, book="technical_book2", morph=self.morph)
        self.assertEqual(preview["eligible"]["safe"], 2)
        with read_database(self.dbpath) as db:
            old = {r["id"]: (r["lemma"], r["pos"], r["human_status"])
                   for r in db.execute("SELECT * FROM lexemes")}
        result = backfill(self.dbpath, self.root / "backups",
                          book="technical_book2", confirmed=True, morph=self.morph)
        self.assertEqual(result["added"]["new_participle_entries"], 2)
        self.assertEqual(result["added"]["new_links"], 2)
        self.assertEqual(result["added"]["new_attestations"], 2)
        self.assertEqual(result["added"]["short_to_full_links"], 1)
        with read_database(self.dbpath) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            now = {r["id"]: (r["lemma"], r["pos"], r["human_status"])
                   for r in db.execute("SELECT * FROM lexemes")}
            for id, entry in old.items():
                self.assertEqual(now[id], entry)
            full = db.execute(
                "SELECT id FROM lexemes WHERE lemma='прочитанный' AND pos='PRTF'"
            ).fetchone()[0]
            short = db.execute(
                "SELECT id FROM lexemes WHERE lemma='прочитан' AND pos='PRTS'"
            ).fetchone()[0]
            link = db.execute(
                "SELECT verb_id,full_participle_id FROM participial_links WHERE participle_id=?",
                (short,),
            ).fetchone()
            self.assertEqual(tuple(link), (1, full))
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM lexeme_pages WHERE lexeme_id IN (?,?)",
                (full, short),
            ).fetchone()[0], 2)
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM senses WHERE lexeme_id IN (?,?)", (full, short)
            ).fetchone()[0], 0)
            # The unrelated adjective interpretation was not copied.
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM participial_links"
            ).fetchone()[0], 2)
        repeat = backfill(self.dbpath, self.root / "backups",
                          book="technical_book2", confirmed=True, morph=self.morph)
        self.assertEqual(repeat["added"].get("new_links", 0), 0)
        self.assertEqual(repeat["added"].get("new_attestations", 0), 0)

    def test_missing_parent_is_inserted_once_for_multiple_participles(self):
        """Two participles sharing an absent infinitive must reuse its new ID."""
        initialize(self.dbpath, self.root / "backups")
        with write_database(self.dbpath) as db:
            db.execute("DELETE FROM lexemes WHERE lemma='прочитать' AND pos='VERB'")
        before = plan(self.dbpath, book="technical_book2", morph=self.morph)
        self.assertEqual(before["eligible"]["safe"], 2)

        result = backfill(self.dbpath, self.root / "backups",
                          book="technical_book2", confirmed=True, morph=self.morph)
        self.assertEqual(result["added"]["new_parent_verbs_for_review"], 1)
        self.assertEqual(result["added"]["new_participle_entries"], 2)
        self.assertEqual(result["added"]["new_links"], 2)
        with read_database(self.dbpath) as db:
            parents = db.execute(
                "SELECT id,human_status FROM lexemes WHERE lemma='прочитать' AND pos='VERB'"
            ).fetchall()
            self.assertEqual(len(parents), 1)
            self.assertEqual(parents[0]["human_status"], "followup")
            links = db.execute(
                "SELECT DISTINCT verb_id FROM participial_links"
            ).fetchall()
            self.assertEqual(len(links), 1)
            self.assertEqual(links[0]["verb_id"], parents[0]["id"])
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

        rerun = backfill(self.dbpath, self.root / "backups",
                         book="technical_book2", confirmed=True, morph=self.morph)
        self.assertEqual(rerun["added"].get("new_parent_verbs_for_review", 0), 0)
        self.assertEqual(rerun["added"].get("new_participle_entries", 0), 0)
        self.assertEqual(rerun["added"].get("new_links", 0), 0)

    def test_pos_audit_recognizes_linked_participles_as_valid(self):
        from processing.pos_audit import audit as pos_audit
        initialize(self.dbpath, self.root / "backups")
        backfill(self.dbpath, self.root / "backups",
                 book="technical_book2", confirmed=True, morph=self.morph)
        report = pos_audit(self.dbpath, book="technical_book2")
        self.assertEqual(report["linked_participle_entries_exempted"], 2)
        self.assertFalse(any(
            item["reason"] == "participial_headword_needs_lexical_verification"
            for item in report["issues"]
        ))
        self.assertTrue(any(
            item["lemma"] == "рад" and item["suggested_pos"] == "ADJS"
            for item in pos_audit(self.dbpath)["issues"]
        ))

    def test_does_not_mutate_without_confirmation(self):
        initialize(self.dbpath, self.root / "backups")
        before = self.dbpath.read_bytes()
        with self.assertRaisesRegex(ValueError, "confirm"):
            backfill(self.dbpath, self.root / "backups", morph=self.morph)
        self.assertEqual(self.dbpath.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
