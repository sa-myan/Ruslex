import hashlib
import importlib.util
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lexicon_core import book_refs, learner_sources, russian_text as ru
from processing import ocr, ocr_quality, pdf_check


class OcrQuality(unittest.TestCase):
    def test_reading_never_fabricates_raw_evidence(self):
        raw = "Ёсли начнётся стройтельство, Привёт! университете́т университетéте рабѣтает."
        reading = "Е́сли начнётся строительство, Приве́т! университе́т университе́те рабо́тает."
        self.assertEqual(ru.ocr_reading(raw), reading)
        self.assertEqual(ru.ocr_reading(reading), reading)
        self.assertEqual(
            ru.ocr_spellings("Стройтельство")["Стройтельство"], "Строительство"
        )
        self.assertIn("стройтельство", ru.citation_text(raw))
        self.assertEqual(len(ru.citation_text(raw)), len(raw))
        with self.assertRaises(ValueError):
            book_refs.exact_proof(raw, "строительство", reading)
        self.assertEqual(ru.dictionary_reading("Привёт"), "Привёт")
        self.assertEqual(
            ru.ocr_reading("бѣду дѣлать. В бѣду."), "бу́ду де́лать. В бѣду."
        )

    def test_bounded_phrase_and_teaching_material(self):
        self.assertEqual(ru.ocr_reading("В и́ктор: — Привёт!"), "Ви́ктор: — Приве́т!")
        self.assertEqual(
            ru.ocr_reading("журна-ли́ст, препо-дава́тель"), "журнали́ст, преподава́тель"
        )
        self.assertEqual(
            ru.ocr_reading("Мой друзья говорят. Мой друзья?"),
            "Мои друзья говорят. Мой друзья?",
        )
        issues = ocr_quality.page_checks("с ☐ оварь. ждет. [твайа́]")[2]
        self.assertEqual(issues, [])

    def test_do_not_edit_names_phonetics_or_markup(self):
        raw = "Неёлова. Всё ещё. бѣду. [Привёт] \x60Привёт\x60 $Привёт$ ![a](Привёт.png) https://site/Привёт"
        self.assertEqual(ru.ocr_reading(raw), raw)
        self.assertEqual(ru.ocr_spellings(raw), {})
        self.assertEqual(ru.ocr_reading("вýста...ка"), "вýста...ка")

    @unittest.skipUnless(importlib.util.find_spec("pymorphy3"), "requires morphology")
    def test_wraps(self):
        raw = "Он лю́-\nбит фут-\nбóл. инсти-\nтýт по-\nанглийски. Проду́к- ты"
        self.assertEqual(
            ru.ocr_reading(raw), "Он лю́бит футбо́л. институ́т по-английски. Проду́кты"
        )
        self.assertEqual(ru.ocr_spellings(raw)["лю́-\nбит"], "лю́бит")
        self.assertEqual(len(ru.citation_text(raw)), len(raw))
        self.assertEqual(
            ru.ocr_reading("за-\nмок. по- русскому языку. мир-\n\nный. А- 12."),
            "за-\nмок. по- русскому языку. мир-\n\nный. А- 12.",
        )
        self.assertIn("футбол", [k for k, _ in ocr.tokenize(raw)])
        self.assertEqual(
            ocr_quality.import_summary([(2, raw)])["additional_readings"],
            {"line_wrap": 5},
        )

    def test_unknowns_are_diagnostics(self):
        raw = "Мой друзья. вн́имание. о́ши́бка. мірѣ. вода\ufffd. вýста...ка. [йиво́] Привёт, центр́."
        reading, changes, issues = ocr_quality.page_checks(raw)
        self.assertEqual(len(changes), 2)
        self.assertIn("це́нтр", reading)
        kinds = [i["kind"] for i in issues]
        self.assertNotIn("mixed_script", kinds)
        self.assertIn("possible_agreement", kinds)
        self.assertIn("older_orthography", kinds)
        self.assertEqual(kinds.count("malformed_stress"), 2)
        self.assertIn("encoding_or_invisible", kinds)
        self.assertEqual(ocr_quality.page_checks("")[2][0]["kind"], "empty_page")

    def test_pdf_difference_requires_surrounding_agreement(self):
        a = "Здесь сегодня мы все вместе идём в театр."
        b = a.replace("все", "уже")
        self.assertTrue(pdf_check.differences(a, b)["spans"][0]["anchored"])
        self.assertFalse(
            pdf_check.differences(a, a.replace("театр", "музей"))["spans"][0][
                "anchored"
            ]
        )
        self.assertEqual(
            pdf_check.differences("![1](img-2.png) " + a, a)["status"], "same_words"
        )

    def test_independent_reading_and_cache(self):
        text = "Сегодня мы все вместе идём в театр."
        different = text.replace("театр", "музей")
        with TemporaryDirectory() as tmp, patch.object(
            pdf_check, "recognize", return_value=different
        ) as read:
            root = Path(tmp)
            file = root / "digest"
            a = pdf_check.compare(file, 2, text, root)
            self.assertEqual(a["status"], "differences")
            self.assertEqual(a["spans"][0]["second"], ["музей"])
            self.assertEqual(
                pdf_check.compare(file, 2, different, root)["status"], "same_words"
            )
            read.assert_called_once_with(file, 2)
            read.side_effect = OSError()
            self.assertEqual(
                pdf_check.compare(file, 3, text, root)["status"], "comparison_failed"
            )
            self.assertEqual(
                pdf_check.differences(text, "один")["status"], "insufficient_text"
            )
            self.assertEqual(
                pdf_check.differences(text, "один два три четыре пять шесть")["status"],
                "check_page_alignment",
            )

    def test_snapshot_report_and_verified_pdf(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            dbfile = root / "fixture.db"
            content = b"%PDF-local-test"
            digest = hashlib.sha256(content).hexdigest()
            (root / digest).write_bytes(content)
            with sqlite3.connect(dbfile) as db:
                db.executescript("""
                CREATE TABLE pages(id, book_id, pdf_page, printed_page, markdown);
                INSERT INTO pages VALUES(2,1,7,5,'Привёт, я сейчас иду домой к другу.'),(3,1,10,8,'');
                CREATE TABLE lexemes(id, lemma);
                INSERT INTO lexemes VALUES(45,'привёт');
                CREATE TABLE lexeme_pages(lexeme_id,page_id,surface);
                INSERT INTO lexeme_pages VALUES(45,2,'домой');
                CREATE TABLE source_media(book_id,page_id,source_key,mime,digest);
                """)
                db.execute(
                    "INSERT INTO source_media VALUES(1,NULL,'original','application/pdf',?)",
                    (digest,),
                )
                p = learner_sources.sources(db)[45][0]
                self.assertIn("Привёт", p["raw"])
                self.assertIn("Приве́т", p["suggested_reading"])
            before = dbfile.read_bytes()
            with patch.object(
                pdf_check,
                "recognize",
                return_value="Привет, я сейчас иду домой к другу.",
            ) as read:
                report = ocr_quality.run(dbfile, root, root)
                self.assertEqual(read.call_count, 2)
                self.assertEqual(report["books"][1]["numbering_gaps"], [(8, 9)])
                self.assertEqual(report["books"][1]["coverage"]["same_words"], 1)
                self.assertEqual(report["lexical_sample"][0]["id"], 45)
                self.assertEqual(
                    json.loads(Path(report["report"]).read_text())["pages"][0]["id"], 2
                )
                (root / digest).write_bytes(b"changed")
                again = ocr_quality.run(dbfile, root, root)
                self.assertEqual(
                    again["books"][1]["coverage"], {"original_unavailable": 2}
                )
                self.assertEqual(read.call_count, 2)
            self.assertEqual(before, dbfile.read_bytes())
