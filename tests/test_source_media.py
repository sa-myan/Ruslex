"""Source attachments stay bounded, content-addressed, and linked to exact pages."""

import base64
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path
from lexicon_core import repair
from processing.source_media import attach

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jc1sAAAAASUVORK5CYII="
)


class SourceMediaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = self.root / "lexicon.db"
        self.source = self.root / "book.zip"
        self.markdown = "# Диаграмма\n\n![Схема](images/diagram.png)\n"
        with sqlite3.connect(self.db) as db:
            db.executescript(
                (
                    Path(__file__).parent / "fixtures/empty_lexicon_schema.sql"
                ).read_text()
            )
            db.execute("INSERT INTO books VALUES(1,'Book','')")
            db.execute(
                "INSERT INTO pages VALUES(1,1,7,5,?,?)", (self.markdown, "fixture")
            )
            db.commit()
            repair.migrate(db)
        with zipfile.ZipFile(self.source, "w") as z:
            z.writestr("Book/page1/page.md", self.markdown)
            z.writestr("Book/page1/images/diagram.png", PNG)

    def run_attach(self, confirmed=False, **options):
        return attach(
            self.db,
            self.source,
            self.root / "media",
            self.root / "backups",
            book="Book",
            confirmed=confirmed,
            **options
        )

    def test_preview_is_read_only_and_repeat_attach_is_idempotent(self):
        before = self.db.read_bytes()
        self.assertEqual(self.run_attach()["assets"], 1)
        self.assertEqual(before, self.db.read_bytes())
        self.assertFalse((self.root / "media").exists())
        self.run_attach(True)
        self.run_attach(True)
        with sqlite3.connect(self.db) as db:
            rows = db.execute(
                "SELECT page_id,source_key,digest,mime FROM source_media"
            ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], 1)
        self.assertEqual(rows[0][3], "image/png")
        self.assertEqual((self.root / "media" / rows[0][2]).read_bytes(), PNG)

    def test_archive_traversal_is_never_extracted_or_attached(self):
        bad = "![x](../../outside.png)"
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE pages SET markdown=?", (bad,))
        with zipfile.ZipFile(self.source, "w") as z:
            z.writestr("page/page.md", bad)
            z.writestr("../outside.png", PNG)
        result = self.run_attach(True)
        self.assertEqual(result["assets"], 0)
        self.assertTrue(result["unavailable"])
        self.assertFalse((self.root / "outside.png").exists())

    def test_html_disguised_as_an_image_is_rejected(self):
        with zipfile.ZipFile(self.source, "w") as z:
            z.writestr("Book/page1/page.md", self.markdown)
            z.writestr("Book/page1/images/diagram.png", "<script>alert(1)</script>")
        self.assertEqual(self.run_attach()["assets"], 0)

    def test_original_pdf_is_explicitly_attached_to_the_book(self):
        pdf = self.root / "original.pdf"
        pdf.write_bytes(b"%PDF-1.4\nSynthetic PDF fixture\n%%EOF")
        self.run_attach(True, pdf=pdf)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM source_media WHERE page_id IS NULL AND mime='application/pdf'"
                ).fetchone()[0],
                1,
            )

    def test_identical_page_text_does_not_guess_between_pages(self):
        with sqlite3.connect(self.db) as db:
            db.execute(
                "INSERT INTO pages VALUES(2,1,8,6,?,?)", (self.markdown, "fixture")
            )
        self.assertEqual(self.run_attach()["assets"], 0)
