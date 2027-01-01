"""Source-only inventory, incremental book additions and reversible activation."""

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from lexicon_core import learner, learner_sources, repair
from processing import (
    corpus_senses as corpus,
    learner_senses as job,
    prompts,
    context_meanings,
)


class Corpus(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.status = self.root / "status" / "learner"
        self.live = self.root / "dict.db"
        with sqlite3.connect(self.live) as db:
            db.executescript(
                (
                    Path(__file__).parent / "fixtures/empty_lexicon_schema.sql"
                ).read_text()
            )
            repair.migrate(db)
            db.executescript("""
            INSERT INTO books VALUES(1,'a',''),(2,'b','');
            INSERT INTO lexemes(id,lemma,pos,human_status) VALUES(1228,'надо','PRED','kept');
            INSERT INTO senses(id,lexeme_id,meaning) VALUES(17,1228,'legacy meaning');
            """)
        self.add(1, "Мне надо учиться.")
        self.requests = []
        self.reject = False

    def add(self, num, text):
        with sqlite3.connect(self.live) as db:
            db.execute(
                "INSERT INTO pages VALUES(?,?,?,?,?,'test')",
                (num, 1 if num == 1 else 2, num, num, text),
            )
            db.execute("INSERT INTO lexeme_pages VALUES(1228,?,'надо','',1)", (num,))

    def model(self, prompt, *_):
        answer = dict(confidence="high", reason="Clear attested use.")
        if prompt.startswith(corpus.COMPARE):
            self.assertIn("legacy meaning", prompt)
            return dict(answer, prefer="A")
        self.assertNotIn("legacy meaning", prompt)
        if prompt.startswith(corpus.VERIFY):
            return dict(answer, accept=not self.reject)
        self.assertTrue(prompt.startswith(corpus.DRAFT))
        data = json.loads(prompt[len(corpus.DRAFT) :])
        self.requests.append(data)
        found = []
        for i, p in enumerate(data["passages"]):
            nominal = "минут" in p["raw"]
            if not nominal and (data["established"] or found):
                continue
            found.append(
                dict(
                    meaning="need something" if nominal else "need to",
                    description="",
                    quote=p["raw"],
                    passage=i,
                    patterns=[
                        (
                            "(кому) + надо + количество"
                            if nominal
                            else "(кому) + надо + инфинитив"
                        )
                    ],
                    examples=[
                        dict(
                            russian=(
                                "Нам надо ещё два дня."
                                if nominal
                                else "Нам надо отдохнуть."
                            ),
                            english=(
                                "We need two more days."
                                if nominal
                                else "We need to rest."
                            ),
                        )
                    ],
                    tags=dict(grammatical=[], semantic=[], usage=[]),
                )
            )
        return dict(answer, senses=found, links=[])

    def run_job(self, mode, **kw):
        return job.run(self.live, self.root, mode, provider=self.model, workers=1, **kw)

    def initial(self):
        pilot = self.run_job("corpus")
        self.assertEqual(pilot["preferences"], {"A": 1})
        self.assertEqual(pilot["choices"], {"C": 1})
        self.assertFalse((self.status / "active.json").exists())
        with self.assertRaises(ValueError):
            self.run_job("full", strategy="best", approve=pilot["revision"])
        full = self.run_job("full", strategy="corpus", approve=pilot["revision"])
        self.assertEqual(full["calls"], 0)
        job.publish(self.live, self.root, full["revision"])
        self.requests.clear()
        return self.read()

    def read(self):
        with sqlite3.connect(self.live) as db:
            return learner.current(self.status, db, 1228)

    def test_history_stable_new_context_then_new_sense(self):
        old_db = self.live.read_bytes()
        first = self.initial()
        self.assertEqual(self.live.read_bytes(), old_db)
        self.assertEqual(first[0]["meaning"], "need to")
        self.assertEqual(first[0]["ids"], [])
        self.add(2, "Ане надо идти домой.")
        self.assertEqual(self.read(), first)
        same = self.run_job("refresh")
        self.assertEqual(same["added_senses"], 0)
        self.assertEqual(self.requests[-1]["passages"][0]["page"], 2)
        self.assertEqual(len(self.requests[-1]["established"]), 1)
        job.publish(self.live, self.root, same["revision"])
        self.assertEqual(first, self.read())
        self.add(3, "Мне надо ещё десять минут.")
        more = self.run_job("refresh")
        self.assertEqual(more["new_windows"], 1)
        self.assertEqual(more["added_senses"], 1)
        self.assertEqual(self.read(), first)
        job.publish(self.live, self.root, more["revision"])
        self.assertEqual(self.read()[0], first[0])
        self.assertEqual(self.read()[1]["meaning"], "need something")
        self.assertEqual(self.run_job("refresh")["calls"], 0)
        with sqlite3.connect(self.live) as db:
            self.assertEqual(
                db.execute("select id,meaning from senses").fetchall(),
                [(17, "legacy meaning")],
            )

    def test_rejected_addition_keeps_old_card_and_changed_source_blocks(self):
        first = self.initial()
        self.reject = True
        self.add(2, "Мне надо пять минут.")
        report = self.run_job("refresh")
        self.assertEqual(report["held"], 1)
        self.assertEqual(
            job.publish(self.live, self.root, report["revision"])["retained"], 1
        )
        self.assertEqual(self.read(), first)
        with sqlite3.connect(self.live) as db:
            db.execute("UPDATE pages SET markdown='Нет.' WHERE id=1")
        self.assertEqual(self.read(), [])
        self.assertEqual(self.run_job("refresh")["held"], 1)

    def test_full_coverage_and_replay(self):
        for i in range(2, 26):
            self.add(i, f"Урок {i}. Надо читать.")
        self.add(26, "Мне надо десять минут.")
        report = self.run_job("corpus")
        self.assertEqual(report["new_windows"], 26)
        self.assertEqual(report["added_senses"], 2)
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.run_job("corpus")["calls"], 0)
        full = self.run_job("full", strategy="corpus", approve=report["revision"])
        self.add(27, "Всем надо слушать.")
        with self.assertRaises(ValueError):
            job.publish(self.live, self.root, full["revision"])

    def test_distinct_same_page_and_no_senses(self):
        with sqlite3.connect(self.live) as db:
            db.execute("DELETE FROM senses")
            db.execute(
                "UPDATE pages SET markdown=?",
                ("Мне надо идти. " + "Дом. " * 115 + "Мне надо десять минут.",),
            )
            self.assertEqual(len(learner_sources.sources(db, exhaustive=True)[1228]), 2)
        pilot = self.run_job("corpus")
        self.assertEqual(pilot["ready"], 1)
        self.assertEqual(pilot["compared"], 0)

    def test_prompt_policy_and_pattern_extension(self):
        for prompt in (
            job.PROMPT,
            corpus.DRAFT,
            corpus.VERIFY,
            prompts.BASE_PROMPT,
            context_meanings.PROMPT,
        ):
            self.assertIn(learner.ENTRY_GUIDANCE, prompt)
        data = dict(
            lemma="надо",
            pos="PRED",
            passages=[dict(raw="Мне надо два дня.", surface="надо")],
            established=[
                dict(meaning="need to", patterns=["(кому) + надо + инфинитив"])
            ],
        )
        answer = dict(
            senses=[],
            confidence="high",
            reason="Another pattern.",
            extensions=[
                dict(
                    sense=0,
                    pattern="надо было + инфинитив",
                    passage=0,
                    quote="Мне надо два дня.",
                ),
                dict(
                    sense=0,
                    pattern="надо + количество",
                    passage=0,
                    quote="Мне надо два дня.",
                ),
            ],
        )
        self.assertEqual(len(corpus.validate(answer, data)["extensions"]), 1)
        answer["extensions"][0]["quote"] = "Мне надо два часа."
        with self.assertRaises(ValueError):
            corpus.validate(answer, data)
