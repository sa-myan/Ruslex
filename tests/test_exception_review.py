import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from processing.exception_review import run
from processing.provider import ContextLimit

SCHEMA = Path(__file__).parent / "fixtures" / "empty_lexicon_schema.sql"


class SecondPassTests(unittest.TestCase):
    def test_partial_model_failure_retains_saved_choices_and_excludes_finished_items(self):
        with tempfile.TemporaryDirectory() as location:
            root = Path(location)
            live = root / "lexicon.db"
            with sqlite3.connect(live) as db:
                db.executescript(SCHEMA.read_text())
                db.execute("INSERT INTO books VALUES(1,'Fixture','')")
                for i, status in enumerate(("needs_review", "needs_review", "admitted"), 1):
                    db.execute(
                        """INSERT INTO reviews(id,book_id,surface,status,analyses_json)
                           VALUES(?,1,?,?,?)""",
                        (i, f"слово{i}", status, json.dumps([{"lemma": "слово", "pos": "NOUN"}])),
                    )
            checksum = live.read_bytes()
            work, output = root / "work", root / "status" / "audit.json"
            options = {"category": "ocr", "name": "audit", "model": "new/model"}
            calls = []

            def provider(prompt, *_):
                cards = json.loads("{" + prompt.split("\n{", 1)[1])["items"]
                calls.append([item["id"] for item in cards])
                if calls[-1] in ([1, 2], [2]) and not output.exists() and len(calls) <= 3:
                    raise ContextLimit("synthetic context limit")
                return {"decisions": [
                    {"id": card["id"], "action": "abstain", "choice": None,
                     "confidence": "low", "reason": "Insufficient OCR evidence"}
                    for card in cards
                ]}

            with self.assertRaisesRegex(RuntimeError, "OCR ID 2|ocr ID 2"):
                run(live, work, output, provider=provider, **options)
            self.assertFalse(output.exists())
            saved = (work / "decisions" / "1.json").read_bytes()
            result = run(live, work, output, provider=provider, **options)
            self.assertEqual(calls, [[1, 2], [1], [2], [2]])
            self.assertEqual((work / "decisions" / "1.json").read_bytes(), saved)
            self.assertEqual(result["reviewed"], 2)
            self.assertEqual(result["abstained"], 2)
            self.assertEqual(result["eligible"], 0)
            self.assertEqual(live.read_bytes(), checksum)
