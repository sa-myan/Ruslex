import importlib.util
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dictionary.search_rank import folded
from dictionary.validation import identity, BadRequest, russian_value
from lexicon_core import book_refs, repair, russian_text as ru
from processing import ocr, paradigms, russian_cleanup, reference_material
from processing.storage import read_database


class RussianTextTests(unittest.TestCase):
    def test_accented_and_plain_letters(self):
        text = "Áнна, Антóн, водá, водá, кoшка, ёж, мой. École café X H2O мQт"
        expected = "А́нна, Анто́н, вода́, вода́, кошка, ёж, мой. École café X H2O мQт"
        self.assertEqual(ru.corrected(text), expected)
        self.assertEqual(ru.corrected(expected), expected)
        self.assertEqual(len(ru.ocr_stress(text)), len(text))
        self.assertEqual(ru.plain("водá дáй ёж"), "вода дай ёж")
        self.assertNotEqual(folded("давай"), folded("даваи"))
        self.assertEqual(folded("Ёж"), folded("еж"))
        self.assertEqual(book_refs.surface_tokens("водá водq там"), ["вода", "там"])
        with self.assertRaises(BadRequest):
            russian_value("water")

    def test_short_preposition_and_accented_i(self):
        text = "Вo что? вo что? спасíбо спасíбо"
        self.assertEqual(ru.corrected(text), "Во что? во что? спаси́бо спаси́бо")
        self.assertEqual(len(ru.ocr_stress(text)), len(text))
        self.assertEqual(ru.plain(text), "Во что? во что? спасибо спасибо")
        self.assertEqual(ru.corrected("Bo Co VO вO xв i í Sí"), "Bo Co VO вO xв i í Sí")
        self.assertEqual(russian_value("билет вo что? (вин.)"), "билет во что? (вин.)")
        self.assertEqual(
            [w for w, _ in ocr.tokenize("спасíбо вo что")], ["спасибо", "во", "что"]
        )

    def test_stressed_ocr_phrases_and_historical_spelling(self):
        raw = "наш_журнáл нáша_гостíница прилѣтáетъ"
        self.assertEqual(ru.corrected(raw), "наш журна́л на́ша гости́ница прилѣта́етъ")
        self.assertEqual(ru.ocr_stress(raw), "наш журнал наша гостиница прилѣтаетъ")
        self.assertEqual(len(ru.ocr_stress(raw)), len(raw))
        self.assertEqual(
            [w for w, _ in ocr.tokenize("наш_журнáл нáша_гостíница")],
            ["наш", "журнал", "наша", "гостиница"],
        )
        for token in ("большúм", "ABC_шкóла", "_журнáл_", "пример_имя", "наш__журнáл"):
            self.assertEqual(ru.corrected(token), token)

    @unittest.skipUnless(
        importlib.util.find_spec("pymorphy3"), "requires local Russian morphology"
    )
    def test_dictionary_assisted_ocr_reading(self):
        text = "Какiе фúльмы? Вiktор Вiktóром dóкторскую ктò кнúги"
        expected = "Какие фи́льмы? Виктор Викто́ром до́кторскую кто̀ кни́ги"
        self.assertEqual(ru.ocr_reading(text), expected)
        self.assertEqual(
            ru.ocr_stress(text), "Какие фильмы? Виктор Виктором докторскую кто книги"
        )
        self.assertEqual(len(ru.ocr_stress(text)), len(text))
        self.assertEqual(ru.ocr_reading(expected), expected)
        self.assertEqual(
            [w for w, _ in ocr.tokenize(text)],
            "какие фильмы виктор виктором докторскую кто книги".split(),
        )
        self.assertEqual(ru.ocr_spellings("кнúги úгры"), {"кнúги": "кни́ги"})
        for token in (
            "ABC",
            "café",
            "кнúгú",
            "Xкнúги",
            "úгры",
            "ключú",
            "поздравлúтельные",
            "ID_кнúги",
        ):
            self.assertEqual(ru.ocr_reading(token), token)
        # Only the reading layer may use a dictionary inference.
        self.assertEqual(ru.corrected("кнúги"), "кнúги")
        with self.assertRaises(BadRequest):
            russian_value("кнúги")

    @unittest.skipUnless(
        importlib.util.find_spec("pymorphy3"), "requires local Russian morphology"
    )
    def test_unknown_and_ambiguous_ocr_excerpts_are_read_only(self):
        self.fixture()
        raw = "Спортивные úгры. Вот ключú. Это поздравлúтельные. Вот фúльмы."
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE pages SET markdown=?", (raw,))
        original = self.db.read_bytes()
        summary = russian_cleanup.clean(self.db, self.backups)["original_ocr"]
        self.assertNotIn("unresolved_excerpts", summary)
        details = russian_cleanup.clean(self.db, self.backups, details=True)[
            "original_ocr"
        ]
        self.assertEqual(original, self.db.read_bytes())
        self.assertEqual(details["normalized_with_morphology"], 1)
        self.assertEqual(details["remaining_mixed_tokens"], 3)
        excerpts = details["unresolved_excerpts"]
        self.assertEqual(
            [r["token"] for r in excerpts], ["úгры", "ключú", "поздравлúтельные"]
        )
        self.assertEqual([len(r["known_spellings"]) for r in excerpts], [2, 2, 0])
        self.assertTrue(
            all(r["excerpt"] == raw and r["page_id"] == 1 for r in excerpts)
        )

    def test_context_readings_are_per_occurrence(self):
        self.fixture()
        raw = (
            "Олимпíйские úгры. поздравлúтельные открýтки. "
            "Я потеря́л ключú от кóмнаты. Вот ключú. Вот úгры."
        )
        expected = (
            "Олимпи́йские и́гры. поздрави́тельные откры́тки. "
            "Я потеря́л ключи́ от ко́мнаты. Вот ключú. Вот úгры."
        )
        self.assertEqual(ru.ocr_reading(raw), expected)
        self.assertEqual(ru.ocr_reading(expected), expected)
        self.assertEqual(
            ru.ocr_reading("ключú от комнаты-студии"), "ключú от комнаты-студии"
        )
        self.assertEqual(
            ru.ocr_spellings(raw),
            {
                "Олимпíйские úгры": "Олимпи́йские и́гры",
                "поздравлúтельные открýтки": "поздрави́тельные откры́тки",
                "ключú от кóмнаты": "ключи́ от ко́мнаты",
            },
        )
        self.assertIn("ключú", ru.corrected(raw))
        reading = ru.ocr_stress(raw)
        self.assertEqual(len(reading), len(raw))
        self.assertEqual(reading.index("ключи"), raw.index("ключú"))
        self.assertEqual(
            [w for w, _ in ocr.tokenize(raw)][:4],
            ["олимпийские", "игры", "поздравительные", "открытки"],
        )
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE pages SET markdown=?", (raw,))
        original = self.db.read_bytes()
        report = russian_cleanup.clean(self.db, self.backups, details=True)[
            "original_ocr"
        ]
        self.assertEqual(original, self.db.read_bytes())
        self.assertEqual(report["normalized_with_context"], 4)
        self.assertEqual(report["unresolved_spellings"], {"ключú": 1, "úгры": 1})
        self.assertEqual(len(report["unresolved_excerpts"]), 2)

    @unittest.skipUnless(
        importlib.util.find_spec("pymorphy3"), "requires local Russian morphology"
    )
    def test_mixed_readings_across_exercise_layouts(self):
        # Short contexts from the 49 outstanding occurrences. Use one fixture
        # page so repeated surface spellings cannot rely on a page-wide guess.
        cases = [
            ("салáт\n\nсыр\n\nмýсо", "сала́т\n\nсыр\n\nмя́со"),
            ("знáет\nМосквý", "зна́ет\nМоскву́"),
            (
                "слýшать по слýшать | слýшал | по слýшал",
                "слу́шать по слу́шать | слу́шал | по слу́шал",
            ),
            (
                "послýшали\nмýзыку?\n— Да, послýшала",
                "послу́шали\nму́зыку?\n— Да, послу́шала",
            ),
            ("слýшала лѣ́кцию", "слу́шала лѣ́кцию"),
            ("совремéнном искýстве", "совреме́нном иску́сстве"),
            ("В прóшлом годý", "В про́шлом году́"),
            ("В прошлóм годý", "В про́шлом году́"),
            ("В óтом годý", "В э́том году́"),
            ("приéхали в Москвý", "прие́хали в Москву́"),
            ("настоя́щую звездý", "настоя́щую звезду́"),
            ("Э́ту звездý", "Э́ту звезду́"),
            ("свою́ звездý", "свою́ звезду́"),
            ("комý-нибудь звездý", "кому́-нибудь звезду́"),
            ("рýчка, часý, очкí", "ру́чка, часы́, очки́"),
            ("музéе Москвý", "музе́е Москвы́"),
            ("твоемý отцý", "твоему́ отцу́"),
            ("Какíе часý", "Каки́е часы́"),
            ("часý с кукýшкой", "часы́ с куку́шкой"),
            ("в аэропортý", "в аэропорту́"),
            ("катáться на лýжах", "ката́ться на лы́жах"),
            ("Мóйте рýки", "Мо́йте ру́ки"),
            *(
                (f"в {y} годý", f"в {y} году́")
                for y in (1863, 1769, 1726, 1750, 1959, 1992)
            ),
            ("приéхали в Москвý", "прие́хали в Москву́"),
            ("приéхали в Москвý", "прие́хали в Москву́"),
            ("знать Москвý", "знать Москву́"),
            ("Комý и где постáвили", "Кому́ и где поста́вили"),
            ("освободíть странý", "освободи́ть страну́"),
            ("берегý Москвý-рекí", "берегу́ Москвы́-реки́"),
            ("В какóм годý", "В како́м году́"),
            ("мнѣ нýженъ", "мнѣ ну́женъ"),
            ("В э́том годý", "В э́том году́"),
        ]
        preserved = "ýни - унь | ýри - урь | вýста...ка. украшеніемъ, названіе, мірѣ, послѣдніе."
        raw = ". ".join(a for a, b in cases) + ". " + preserved
        expected = ". ".join(b for a, b in cases) + ". " + preserved
        for a, b in cases:
            with self.subTest(a=a):
                self.assertEqual(ru.ocr_reading(a), b)
                self.assertEqual(len(ru.citation_text(a)), len(a))
        self.assertEqual(ru.ocr_reading(raw), expected)
        self.assertEqual(ru.ocr_reading(expected), expected)
        self.assertEqual(ru.citation_text(raw).index("мнѣ"), raw.index("мнѣ"))
        self.assertNotIn("искусстве", ru.citation_text(raw))
        self.assertEqual(
            len(
                [
                    start
                    for start in ru.context_readings(raw)
                    if "ý" in ru.TOKEN.match(raw, start)[0]
                ]
            ),
            42,
        )
        self.assertEqual(ru.mixed_tokens(expected), ru.mixed_tokens(preserved))
        words = [w for w, _ in ocr.tokenize(raw)]
        self.assertIn("москву", words)
        self.assertIn("москвы", words)
        self.assertIn("слушать", words)
        self.assertNotIn("слышать", words)
        self.assertFalse(
            set(words) & {"уни", "ури", "унь", "урь", "выста", "ка", "выставка"}
        )
        self.fixture()
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE pages SET markdown=?", (raw,))
        original = self.db.read_bytes()
        report = russian_cleanup.clean(self.db, self.backups, details=True)[
            "original_ocr"
        ]
        self.assertEqual(self.db.read_bytes(), original)
        self.assertEqual(report["remaining_mixed_tokens"], 0)
        self.assertEqual(
            report["automatically_normalized_for_reading"], report["mixed_tokens"] - 7
        )
        self.assertEqual(report["preserved_verbatim"], 7)
        self.assertEqual(
            report["preserved_by_reason"],
            {"pronunciation_drill": 2, "exercise_gap": 1, "historical_spelling": 4},
        )
        self.assertEqual(
            [x["token"] for x in report["preserved_excerpts"]],
            ru.mixed_tokens(preserved),
        )

    def test_fully_cyrillic_output_can_still_have_the_wrong_vowel(self):
        raw = "ты лóбишь бóльше всегó? в óтот музéй"
        self.assertEqual(
            ru.ocr_reading(raw), "ты лю́бишь бо́льше всего́? в э́тот музе́й"
        )
        self.assertEqual(ru.ocr_stress(raw), "ты любишь больше всего? в этот музей")
        self.assertEqual(ru.context_readings("лóбишь. óтот."), {})

    def test_similar_fragments_still_require_evidence(self):
        raw = "Москвý. слýшал. в лýжах. часý. годý. послýшала. звездý. ýни. вýста. названіе."
        self.assertEqual(ru.ocr_reading(raw), raw)
        self.assertFalse(any(ru.preserved_reason(m) for m in ru.TOKEN.finditer(raw)))
        self.assertEqual(
            ru.ocr_reading("из Москвý, приéхали в Москвý"),
            "из Москвý, прие́хали в Москву́",
        )

    def test_prevention(self):
        self.assertEqual(identity({"lemma": "Водá", "pos": "NOUN"})["lemma"], "вода")
        self.assertEqual(russian_value("Этo водá. NASA"), "Это вода́. NASA")
        for invalid in ("water", "водq", "NASAв"):
            with self.assertRaises(BadRequest):
                identity({"lemma": invalid, "pos": "NOUN"})
        with self.assertRaises(BadRequest):
            russian_value("Это водq.")
        forms = [s for s, _ in ocr.tokenize("Водá, Áнна, Антóн. кoшка вoдq café.")]
        self.assertEqual(forms, ["вода", "анна", "антон", "кошка"])
        self.assertEqual(
            reference_material.non_drill_tokens("ту - ут\nЯ вижу ту кошку."),
            [None, "я", "вижу", "ту", "кошку"],
        )

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.db = root / "lexicon.db"
        self.backups = root / "backups"

    def fixture(self):
        with sqlite3.connect(self.db) as db:
            db.executescript(
                (
                    Path(__file__).parent / "fixtures/empty_lexicon_schema.sql"
                ).read_text()
            )
            db.executescript(paradigms.SCHEMA)
            repair.migrate(db)
            db.executescript("""
                INSERT INTO books VALUES(1,'First','');
                INSERT INTO pages VALUES(1,1,1,1,'Водá. Café.','test');
                INSERT INTO lexemes(id,lemma,pos) VALUES (1,'водá','NOUN'),(2,'кoшка','NOUN'),
                    (3,'кошка','NOUN'),(4,'тoм','NOUN'),(5,'водq','NOUN');
                INSERT INTO lexeme_book_prior VALUES(4,1,'том','old','remove','Wrong word','human',1);
                INSERT INTO senses(id,lexeme_id,meaning) VALUES(1,1,'water');
                INSERT INTO examples(id,sense_id,russian,english) VALUES(1,1,'Это водá.','Water, café.');
                INSERT INTO patterns(id,sense_id,pattern) VALUES(1,1,'водá + X');
                INSERT INTO lexeme_forms VALUES(1,3,'кошка','NOUN','кóшек','bad','gent','manual','fixture');
            """)
            for table in ("examples", "patterns"):
                repair.set_origin(db, table, 1, "ai", "saved-model", "old")
            db.execute(
                "UPDATE content_origins SET reviewed_hash=content_hash, reviewed_by='editor'"
            )
            db.execute(
                """INSERT INTO example_patterns SELECT 1,1,e.content_hash,p.content_hash,'manual'
                FROM content_origins e, content_origins p WHERE e.record_type='examples' AND p.record_type='patterns'"""
            )

    def test_safe_repairs_keep_review_history_and_source(self):
        self.fixture()
        original = self.db.read_bytes()
        preview = russian_cleanup.clean(self.db, self.backups)
        self.assertEqual(original, self.db.read_bytes())
        self.assertEqual(preview["dictionary_fixes"], 4)
        self.assertEqual(preview["original_ocr"]["mixed_tokens"], 1)
        self.assertEqual(
            {r["reason"] for r in preview["unresolved"]},
            {"ambiguous_or_latin", "collision", "protected_identity"},
        )
        result = russian_cleanup.clean(self.db, self.backups, confirmed=True)
        self.assertEqual(result["applied"], 4)
        with read_database(Path(result["backup"])) as db:
            self.assertEqual(
                db.execute("SELECT lemma FROM lexemes WHERE id=1").fetchone()[0], "водá"
            )
        with read_database(self.db) as db:
            self.assertEqual(
                [r[0] for r in db.execute("SELECT lemma FROM lexemes ORDER BY id")],
                ["вода", "кoшка", "кошка", "тoм", "водq"],
            )
            self.assertEqual(
                db.execute("SELECT markdown FROM pages").fetchone()[0], "Водá. Café."
            )
            self.assertEqual(
                tuple(db.execute("SELECT russian,english FROM examples").fetchone()),
                ("Это вода́.", "Water, café."),
            )
            self.assertEqual(
                tuple(db.execute("SELECT form,form_key FROM lexeme_forms").fetchone()),
                ("кошек", "кошек"),
            )
            for table in ("examples", "patterns"):
                row = db.execute(f"SELECT * FROM {table}").fetchone()
                self.assertEqual(
                    repair.origin(db, table, row),
                    {"origin": "ai", "reviewed": True, "model": "saved-model"},
                )
                link = db.execute("SELECT * FROM example_patterns").fetchone()
                self.assertEqual(
                    link[table[:-1] + "_hash"],
                    repair.fingerprint(repair.record_content(table, row)),
                )
        self.assertEqual(
            russian_cleanup.clean(self.db, self.backups, confirmed=True)[
                "live_mutation"
            ],
            "none",
        )

    def test_short_preposition_repair_retains_grammatical_text(self):
        self.fixture()
        with sqlite3.connect(self.db) as db:
            db.execute(
                "INSERT INTO patterns(id,sense_id,pattern) VALUES(489,1,'билет вo что? (вин.)')"
            )
            db.execute("UPDATE pages SET markdown='спасíбо мQт мQт'")
        report = russian_cleanup.clean(self.db, self.backups, confirmed=True)
        self.assertEqual(report["original_ocr"]["unresolved_spellings"], {"мQт": 2})
        with read_database(self.db) as db:
            self.assertEqual(
                db.execute("SELECT pattern FROM patterns WHERE id=489").fetchone()[0],
                "билет во что? (вин.)",
            )
            self.assertEqual(
                db.execute("SELECT markdown FROM pages").fetchone()[0],
                "спасíбо мQт мQт",
            )
        self.assertEqual(
            russian_cleanup.clean(self.db, self.backups)["dictionary_fixes"], 0
        )

    def test_changed_during_backup(self):
        self.fixture()

        def concurrent_change(*args):
            with sqlite3.connect(self.db) as db:
                db.execute("UPDATE examples SET russian='Изменено.'")
            return "unused"

        with patch.object(russian_cleanup, "_backup", side_effect=concurrent_change):
            with self.assertRaisesRegex(RuntimeError, "changed"):
                russian_cleanup.clean(self.db, self.backups, confirmed=True)
        with read_database(self.db) as db:
            self.assertEqual(
                db.execute("SELECT russian FROM examples").fetchone()[0], "Изменено."
            )
            self.assertEqual(
                db.execute("SELECT lemma FROM lexemes WHERE id=1").fetchone()[0], "водá"
            )

    @unittest.skipUnless(
        importlib.util.find_spec("pymorphy3"), "needs Russian morphology"
    )
    def test_mixed_i_and_y_are_distinct_and_stress_is_preserved(self):
        raw = "клубни́ку со взбíтыми слíвками"
        self.assertEqual(ru.ocr_reading(raw), "клубни́ку со взби́тыми сли́вками")
        self.assertEqual(ru.checked("взбітыми слiвками"), "взбитыми сливками")
        self.assertEqual(ru.checked("Віктора рýба новýй"), "Виктора ры́ба новы́й")
        self.assertEqual(ru.ocr_reading("перерýв бýли рýба"), "переры́в бы́ли ры́ба")
        self.assertEqual(ru.ocr_reading("слýшать"), "слýшать")
        self.assertEqual(ru.ocr_reading("открíтка слíвками"), "откры́тка сли́вками")
        self.assertEqual(
            ru.ocr_reading("знáет Москвý, из Москвý"), "зна́ет Москву́, из Москвý"
        )
        source = "Менíо. Я идý в лесý. рýба или мýсо"
        self.assertEqual(
            ru.ocr_reading(source), "Меню́. Я иду́ в лесу́. ры́ба или мя́со"
        )
        self.assertEqual(len(ru.ocr_stress(source)), len(source))
        self.assertEqual(set(ru.ocr_options("слýшать")), {"слу́шать", "слы́шать"})
        self.assertEqual(
            [t for t, _ in ocr.tokenize("рýба слýшать Віктора")], ["рыба", "виктора"]
        )
        for token in [
            "NASA",
            "café",
            "і",
            "іон_X",
            "І-123",
            "прилѣтáетъ",
            "слýшать",
            raw,
            "новýй",
        ]:
            self.assertEqual(len(ru.ocr_stress(token)), len(token))
        with self.assertRaises(BadRequest):
            russian_value("слýшать")
        self.assertEqual(
            ru.dictionary_reading("і I First A42 мQт"), "і I First A42 мQт"
        )
        self.assertEqual(
            ru.mixed_tokens("мΙр клiент кніга"), ["мΙр", "клiент", "кніга"]
        )

    def test_database_scan_and_ocr_export_trace(self):
        import json

        self.fixture()
        raw = "клубни́ку со взбíтыми слíвками"
        root = self.db.parent / "ocr"
        root.mkdir()
        (root / "book.json").write_text(
            json.dumps({"pages": [{"index": 3, "markdown": raw}]})
        )
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE pages SET markdown=?,source='/ocr/book.json'", (raw,))
            db.execute(
                "CREATE TABLE archived_data(id INTEGER PRIMARY KEY, answer TEXT, payload BLOB)"
            )
            db.execute(
                "INSERT INTO archived_data VALUES(1,?,?)",
                (json.dumps({"quote": "Віктора"}), raw.encode()),
            )
            db.execute("INSERT INTO lexeme_pages VALUES(1,1,'сливками',?,1)", (raw,))
        before = self.db.read_bytes()
        report = russian_cleanup.clean(
            self.db, self.backups, page=1, quote=raw, ocr_root=root
        )
        self.assertEqual(self.db.read_bytes(), before)
        trace = report["page_trace"]
        self.assertTrue(trace["quote_in_database"])
        self.assertEqual(trace["reading"], "клубни́ку со взби́тыми сли́вками")
        self.assertEqual(trace["export"], "identical_page")
        self.assertEqual(trace["matching_export_pages"], [4])
        scan = report["database_before"]
        self.assertEqual(scan["by_column"]["archived_data.answer"], 1)
        self.assertEqual(scan["by_column"]["lexeme_pages.context"], 2)
        self.assertEqual(scan["characters"]["source_pages"]["í U+00ED"], 2)
        self.assertEqual(scan["characters"]["other_or_history"]["і U+0456"], 1)
        self.assertEqual(scan["lexical_origins"]["ai · saved-model"], 2)
        with self.assertRaises(ValueError):
            russian_cleanup.clean(self.db, self.backups, confirmed=True, page=99)
        self.assertEqual(self.db.read_bytes(), before)

    @unittest.skipUnless(
        importlib.util.find_spec("pymorphy3"), "needs Russian morphology"
    )
    def test_legacy_y_conflict_is_never_relinked_and_ambiguous_text_is_held(self):
        self.fixture()
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE pages SET markdown='Это рýба. Надо слýшать.'")
            db.execute("INSERT INTO lexeme_pages VALUES(1,1,'руба','Это рýба.',1)")
            db.execute(
                "INSERT INTO examples(id,sense_id,russian) VALUES(11,1,'Віктора. Рýба.'),(12,1,'слýшать')"
            )
        report = russian_cleanup.clean(self.db, self.backups, confirmed=True)
        self.assertEqual(report["possible_old_link_errors"], 1)
        self.assertEqual(report["remaining_automatic_repairs"], 0)
        self.assertEqual(report["integrity"], "ok")
        with read_database(self.db) as db:
            self.assertEqual(
                db.execute("SELECT russian FROM examples WHERE id=11").fetchone()[0],
                "Виктора. Ры́ба.",
            )
            self.assertEqual(
                db.execute("SELECT russian FROM examples WHERE id=12").fetchone()[0],
                "слýшать",
            )
            self.assertEqual(
                tuple(
                    db.execute("SELECT surface,context FROM lexeme_pages").fetchone()
                ),
                ("руба", "Это рýба."),
            )
