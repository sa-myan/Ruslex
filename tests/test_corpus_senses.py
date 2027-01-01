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
    learner_editor as editor,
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
        if prompt.startswith(editor.POLICY):
            if editor.CHECK in prompt:
                return dict(answer, accept=True)
            data = json.loads(prompt.split(editor.EDIT)[1])
            return dict(
                groups=[
                    dict(
                        section="main",
                        uses=[i],
                        meaning=data["uses"][i - 1]["meaning"],
                        description="",
                        patterns=data["uses"][i - 1]["patterns"][:1],
                    )
                    for i in data["new_ids"]
                ]
            )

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
        self.assertEqual(pilot["focus"][0]["headings"], {"main": ["need to"]})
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

    def test_saved_draft_rechecked_and_repaired_before_publication(self):
        with sqlite3.connect(self.live) as db:
            word = learner.snapshots(db)[1228]
            passages = learner_sources.sources(db, exhaustive=True)[1228]
        data = dict(learner_sources.blind(word, passages), established=[])
        key = repair.fingerprint(["corpus", job.DEFAULT, corpus.PREVIOUS_DRAFT, data])
        path = self.root / "audits/learner/answers/corpus" / (key + ".json")
        old = self.model(corpus.DRAFT + json.dumps(data))
        old["senses"][0]["description"] = "General grammar."
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(old))
        feedback = "Remove the generic grammar note."

        def revise(prompt, *args):
            if prompt.startswith(corpus.VERIFY):
                self.assertIn("Never require", prompt)
                if "General grammar." in prompt:
                    return dict(accept=False, reason=feedback, confidence="high")
            if prompt.startswith(corpus.DRAFT):
                correction = json.loads(prompt[len(corpus.DRAFT) :])["correction"]
                self.assertEqual(correction["feedback"], feedback)
                self.assertEqual(
                    correction["proposal"]["senses"][0]["description"],
                    "General grammar.",
                )
            return self.model(prompt, *args)

        pilot = job.run(self.live, self.root, "corpus", provider=revise, workers=1)
        self.assertEqual(pilot["ready"], 1)
        self.assertEqual(pilot["cached_stages"], 1)
        self.assertEqual(pilot["corrections"], 1)
        self.assertEqual(pilot["calls"], 6)
        self.assertEqual(json.loads(path.read_text()), old)
        full = self.run_job("full", strategy="corpus", approve=pilot["revision"])
        self.assertEqual(full["calls"], 0)
        job.publish(self.live, self.root, full["revision"])
        self.assertEqual(self.read()[0]["meaning"], "need to")

    def test_rejected_batch_split_replays_and_checks_both_halves(self):
        self.add(2, "Мне надо пять минут.")

        def verify_one(prompt, *args):
            if prompt.startswith(corpus.VERIFY):
                data = json.loads(prompt[len(corpus.VERIFY) :])
                if len(data["passages"]) > 1:
                    return dict(
                        accept=False, confidence="high", reason="Check one at a time."
                    )
            return self.model(prompt, *args)

        pilot = job.run(self.live, self.root, "corpus", provider=verify_one, workers=1)
        self.assertEqual(pilot["splits"], 1)
        self.assertEqual(pilot["verified_windows"], 2)
        self.assertEqual(pilot["added_senses"], 2)
        repeat = self.run_job("corpus")
        self.assertEqual(repeat["calls"], 0)
        self.assertEqual(repeat["revision"], pilot["revision"])
        full = self.run_job("full", strategy="corpus", approve=pilot["revision"])
        self.assertEqual(full["calls"], 0)
        job.publish(self.live, self.root, full["revision"])
        self.assertEqual(len(self.read()), 2)

    def test_partial_preview_continues_after_disputed_batch(self):
        for i in range(2, 49):
            self.add(i, f"Урок {i}. Надо читать.")
        self.add(49, "Мне надо пять минут.")

        def reject_middle(prompt, *args):
            if prompt.startswith(corpus.VERIFY):
                data = json.loads(prompt[len(corpus.VERIFY) :])
                if any(p["page"] == 30 for p in data["passages"]):
                    return dict(
                        accept=False, confidence="high", reason="Unclear passage."
                    )
            return self.model(prompt, *args)

        pilot = job.run(
            self.live, self.root, "corpus", provider=reject_middle, workers=1
        )
        self.assertEqual(pilot["ready"], 0)
        self.assertEqual(pilot["held"], 1)
        self.assertEqual(pilot["verified_windows"], 37)
        self.assertEqual(pilot["unresolved_windows"], 12)
        self.assertEqual(pilot["compared"], 0)
        self.assertEqual(pilot["preferences"], {})
        self.assertEqual(pilot["partial_comparisons"], 1)
        row = json.loads((self.status / "pilot.json").read_text())["rows"][0]
        self.assertEqual(row["unresolved"][0]["first"], 25)
        self.assertEqual(
            [s["meaning"] for s in row["fresh"]["senses"]],
            ["need to", "need something"],
        )
        self.assertEqual(row["selection"], "hold")
        self.assertEqual(self.run_job("corpus")["calls"], 0)
        self.assertFalse((self.status / "active.json").exists())

    def test_copied_example_and_invented_quote_blocked_with_feedback(self):
        def invalid(prompt, *args):
            answer = self.model(prompt, *args)
            if len(self.requests) == 1:
                answer["senses"][0]["examples"][0]["russian"] = "Мне надо учиться."
            else:
                self.assertIn("Copied example", prompt)
                answer["senses"][0]["quote"] = "Ему надо спать."
            return answer

        pilot = job.run(self.live, self.root, "corpus", provider=invalid, workers=1)
        self.assertEqual(pilot["hold_reasons"], {"draft error": 1})
        self.assertEqual(pilot["verified_windows"], 0)
        row = json.loads((self.status / "pilot.json").read_text())["rows"][0]
        self.assertIn("verbatim", row["hold"])
        self.assertIsNone(row["fresh"])

    def test_editor_feedback_is_checked_and_only_approved_layout_can_publish(self):
        def fix(prompt, *args):
            if editor.CHECK in prompt:
                bad = "a narrow textbook phrase" in prompt
                return dict(
                    confidence="high",
                    accept=not bad,
                    reason="Generalize the definition.",
                )
            reply = self.model(prompt, *args)
            if editor.EDIT in prompt and "Generalize the definition." not in prompt:
                reply["groups"][0]["description"] = "a narrow textbook phrase"
            return reply

        pilot = job.run(self.live, self.root, "corpus", provider=fix, workers=1)
        self.assertEqual(pilot["corrections"], 1)
        self.assertEqual(pilot["ready"], 1)
        full = self.run_job("full", strategy="corpus", approve=pilot["revision"])
        self.assertEqual(full["calls"], 0)
        for path in (self.root / "audits/learner/answers/learner-layout-check").glob(
            "*.json"
        ):
            if json.loads(path.read_text())["accept"]:
                path.unlink()
        with self.assertRaisesRegex(RuntimeError, "Missing corpus checkpoint"):
            job.publish(self.live, self.root, full["revision"])
        self.assertIsNone(self.read())

    def test_editorial_failure_on_refresh_preserves_established_layout(self):
        first = self.initial()
        self.add(2, "Мне надо ещё десять минут.")

        def reject_organization(prompt, *args):
            if editor.CHECK in prompt:
                return dict(
                    accept=False, reason="Wrong semantic role.", confidence="high"
                )
            return self.model(prompt, *args)

        report = job.run(
            self.live, self.root, "refresh", provider=reject_organization, workers=1
        )
        self.assertEqual(report["hold_reasons"], {"organization": 1})
        self.assertEqual(
            job.publish(self.live, self.root, report["revision"])["retained"], 1
        )
        self.assertEqual(self.read(), first)
