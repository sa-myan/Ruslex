from pathlib import Path
import json
import os
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile

from lexicon_core import proofreading, learner_sources, repair
from processing import proofread, visual_proof as visual, storage, ocr

RAW = "Адресъ музея — Красная площадь. Старый домъ."
EDITS = [
    dict(before="Адресъ", after="Адрес", reason="No hard sign in print"),
    dict(before="домъ", after="дом", reason="Modern spelling"),
]


class Proofreading(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "book.db"
        with sqlite3.connect(self.db) as db:
            db.executescript(
                (
                    Path(__file__).parent / "fixtures/empty_lexicon_schema.sql"
                ).read_text()
            )
            db.execute("INSERT INTO books VALUES(1,'test','')")
            db.execute("INSERT INTO pages VALUES(1,1,60,60,?,'test')", (RAW,))
            db.execute(
                "INSERT INTO lexemes(id,lemma,pos) VALUES(1,'музей','NOUN'),(2,'домъ','NOUN')"
            )
            db.execute(
                "INSERT INTO lexeme_pages VALUES(1,1,'музея','',1),(2,1,'домъ','',1)"
            )
        self.status = self.root / "proofread"
        status = patch.object(proofreading, "status_dir", return_value=self.status)
        status.start()
        self.addCleanup(status.stop)
        self.job = proofread.page(
            "test", "", 60, 58, RAW, self.root / "test.pdf", "pdf"
        )
        self.calls = []

    def answer(self, prompt, model, executable, timeout, image):
        self.assertEqual(image, b"jpeg")
        self.assertNotIn("12345678", prompt)
        self.calls.append(prompt)
        reply = dict(status="match", issues=[], code="12345678")
        return (
            dict(reply, edits=EDITS)
            if prompt.startswith(visual.FIRST)
            else dict(reply, accept=[0, 1])
        )

    def run_preview(self, jobs=None, provider=None):
        original = visual.inspect
        with patch.object(
            visual, "stamp", return_value=(b"jpeg", "12345678")
        ), patch.object(
            visual,
            "inspect",
            side_effect=lambda *args, **kwargs: original(
                *args,
                **kwargs,
                provider=provider or self.answer,
                renderer=lambda *a: object()
            ),
        ):
            return proofread.preview(jobs or [self.job], self.root, "test/model", 1)

    def test_bad_verification_preserves_first_pass_and_later_pages(self):
        jobs = [
            self.job,
            proofread.page("test", "", 61, 59, RAW + "!", self.job["pdf"], "pdf"),
        ]

        def malformed(prompt, *args, **kwargs):
            result = self.answer(prompt, *args, **kwargs)
            if prompt.startswith(visual.SECOND) and RAW + "!" not in prompt:
                result["issues"] = {"bad": "shape"}
            return result

        report = self.run_preview(jobs, malformed)
        self.assertEqual(len(self.calls), 6)
        self.assertIn("issues must be an array", self.calls[2])
        self.assertEqual(report["counts"], {"unverified": 1, "match": 1})
        self.assertEqual(report["held"], [["test", 60]])
        self.assertEqual(report["pages"][self.job["key"]]["edits"], [])
        self.assertEqual(report["changes"], 2)
        self.assertEqual(
            proofread.preview(jobs, self.root, "test/model", 1, True), report
        )
        proofread.activate(
            report, self.status, report["revision"], repair.fingerprint({})
        )
        self.assertEqual(list(proofreading.Readings().index), [jobs[1]["key"]])
        self.calls.clear()
        recovered = self.run_preview(jobs)
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(self.calls[0].startswith(visual.SECOND))
        self.assertEqual(recovered["changes"], 4)
        self.assertEqual(
            proofread.preview(jobs, self.root, "test/model", 1, True), recovered
        )
        self.assertNotEqual(report["revision"], recovered["revision"])

    def test_failed_first_pass_skips_verification_and_stops_repeated_failures(self):
        def invalid(*args, **kwargs):
            raise visual.ModelResponseError("bad JSON")

        jobs = [
            proofread.page("test", "", i, i, RAW, self.job["pdf"], "pdf")
            for i in range(1, 5)
        ]
        report = self.run_preview(jobs[:1], invalid)
        self.assertEqual(report["counts"], {"unverified": 1})
        self.assertEqual(report["changes"], 0)
        self.assertEqual(
            proofread.preview(jobs[:1], self.root, "test/model", 1, True), report
        )
        with self.assertRaisesRegex(RuntimeError, "Three consecutive"):
            self.run_preview(jobs, invalid)
        self.assertEqual(len(list((self.root / "holds").glob("*.json"))), 3)

    def test_image_failure_and_infrastructure_errors_still_stop(self):
        with self.assertRaisesRegex(ValueError, "Image check failed"):
            self.run_preview(provider=lambda *a, **kw: dict(code="00000000"))

        def failure(*args, **kwargs):
            raise OSError("storage failure")

        with self.assertRaises(OSError):
            self.run_preview(provider=failure)
        self.assertFalse((self.root / "holds").exists())

    def test_whitespace_normalization_is_limited_to_diagnostics(self):
        edit = dict(EDITS[0], before="Адресъ\nмузея")
        result = visual.check(
            dict(
                code="1", status="match", issues=["OCR\nline\u00a0wrap"], edits=[edit]
            ),
            "1",
        )
        self.assertEqual(result["issues"], ["OCR line wrap"])
        self.assertEqual(result["edits"][0]["before"], "Адресъ\nмузея")
        with self.assertRaisesRegex(visual.InvalidAssessment, "status"):
            visual.check(dict(code="1", status="ok", issues=[], edits=[]), "1")

    def test_preview_replay_offline_and_evidence(self):
        before = self.db.read_bytes()
        with storage.read_database(self.db) as db:
            deps = learner_sources.dependencies(db)
        report = self.run_preview()
        self.assertEqual(report["changes"], 2)
        self.assertEqual(report["counts"], {"match": 1})
        self.assertEqual(
            proofread.preview([self.job], self.root, "test/model", 1, True), report
        )
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(
            proofread.impact(self.db, report), [dict(word=2, page=1, surface="домъ")]
        )
        self.assertFalse(self.status.exists())
        with self.assertRaises(ValueError):
            proofread.activate(report, self.status, "bad", repair.fingerprint({}))
        self.assertEqual(
            proofread.activate(
                report, self.status, report["revision"], repair.fingerprint({})
            ),
            1,
        )
        self.assertEqual(self.db.read_bytes(), before)
        with storage.read_database(self.db) as db:
            window = learner_sources.sources(db)[1][0]
            self.assertEqual(window["raw"], RAW)
            self.assertEqual(
                window["suggested_reading"],
                "Адрес музея — Красная площадь. Старый дом.",
            )
            self.assertNotEqual(learner_sources.dependencies(db), deps)
            self.assertEqual(list(storage.inputs(db, "pages"))[0]["markdown"], RAW)
        self.assertIsNone(proofreading.Readings().page("test", "", 60, RAW + "."))
        self.assertIsNone(proofreading.Readings().page("test", "2", 60, RAW))
        with self.assertRaises(ValueError):
            proofread.activate(
                report, self.status, report["revision"], repair.fingerprint({})
            )
        with self.assertRaises(ValueError):
            proofread.preview(
                [dict(self.job, digest="other")], self.root, "test/model", 1, True
            )

    def test_visual_checks_and_unsafe_response(self):
        with self.assertRaises(ValueError):
            visual.check(
                {"code": "99999999", "status": "match", "issues": [], "edits": []},
                "12345678",
            )
        for value in ([1], [False], [0, 0]):
            with self.assertRaises(ValueError):
                visual.check(
                    dict(code="1", status="match", issues=[], accept=value), "1", 1
                )
        first = dict(edits=EDITS, status="match")
        self.assertFalse(
            visual.approved(RAW, first, dict(status="mismatch", accept=[0, 1]))
        )
        self.assertEqual(
            len(visual.approved(RAW, first, dict(status="match", accept=[1]))), 1
        )
        for text in (
            "[Адресъ]",
            "Адресъ...",
            "Адресъ Адресъ",
            "https://example.org/Адресъ",
            "$Адресъ$",
        ):
            self.assertFalse(
                visual.approved(text, first, dict(status="match", accept=[0]))
            )
        for value in ("<script>", "Aдрес", "Адрес 2", "Адрес__", "", "Адрес\n"):
            self.assertFalse(
                visual.approved(
                    RAW,
                    dict(edits=[dict(EDITS[0], after=value)], status="match"),
                    dict(status="match", accept=[0]),
                )
            )

    def test_no_unattended_change_to_an_existing_book(self):
        from types import SimpleNamespace

        with patch.object(proofread, "LIVE", self.db), self.assertRaisesRegex(
            ValueError, "already exists"
        ):
            proofread.incoming(SimpleNamespace(title="test", edition=""))

    def test_new_book_pdf_requires_deliberate_filename(self):
        from scripts import proofread as host

        source = self.root / "sample.zip"
        source.touch()
        source.with_suffix(".pdf").touch()
        args = [
            "book-import",
            "--offset",
            "-1",
            str(source),
            "--title",
            "Book",
            "--model",
            "test/model",
        ]
        with patch.object(host, "launch") as launch:
            host.incoming(args)
            launch.assert_not_called()
            source.with_suffix(".proof.pdf").touch()
            host.incoming(args)
            launch.assert_called_once()
            self.assertTrue(launch.call_args.kwargs["automatic"])

    def test_pack_alignment_and_digest(self):
        package = self.root / "test.zip"
        sample = self.root / "book"
        sample.write_bytes(b"fixture")
        manifest = dict(
            version=1,
            books=[
                dict(
                    title="test",
                    file="source.pdf",
                    sha256=proofread.digest(sample),
                    first=60,
                    last=60,
                    shift=-2,
                    count=119,
                )
            ],
        )
        for data in (b"fixture", b"invalid"):
            with zipfile.ZipFile(package, "w") as archive:
                archive.writestr("manifest.json", json.dumps(manifest))
                archive.writestr("source.pdf", data)
            if data == b"invalid":
                with self.assertRaises(ValueError):
                    proofread.corpus(self.db, package, self.root)
            else:
                job = proofread.corpus(self.db, package, self.root)[0]
                self.assertEqual((job["number"], job["physical"]), (60, 58))

    def test_import_uses_reading_but_stores_original(self):
        report = self.run_preview()
        proofread.activate(
            report, self.status, report["revision"], repair.fingerprint({})
        )
        with sqlite3.connect(":memory:") as db, patch.object(
            ocr, "input_pages", return_value=[(60, RAW)]
        ), patch.object(ocr, "parse_forms", return_value=[]):
            db.executescript(
                (
                    Path(__file__).parent / "fixtures/empty_lexicon_schema.sql"
                ).read_text()
            )
            ocr.import_book(
                db,
                title="test",
                edition="",
                source=Path("demo"),
                first=60,
                last=60,
                analyzer=object(),
            )
            self.assertEqual(
                db.execute("SELECT markdown FROM pages").fetchone()[0], RAW
            )
            forms = [r[0] for r in db.execute("SELECT surface FROM surface_pages")]
            self.assertIn("дом", forms)
            self.assertNotIn("домъ", forms)
