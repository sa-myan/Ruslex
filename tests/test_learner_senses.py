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
        self.assertEqual(len(picked), 48)
        self.assertEqual(len({w["id"] for w in picked}), 48)
        self.assertTrue(any(len(w["senses"]) == 1 for w in picked))
        self.assertIn(words[100], picked)

    def seed_evidence(self):
        with sqlite3.connect(self.live) as db:
            db.executescript("""
            INSERT INTO books VALUES(1,'book','');
            INSERT INTO pages VALUES(1,1,2,1,'Это русско-китайский словарь.','test'),
                (2,1,3,2,'Это русско-китайский балет.','test'),
                (3,1,4,3,'Предвидеть результат.','test');
            INSERT INTO lexeme_pages VALUES
                (643,1,'русско-китайский','do not copy old stored context',1),
                (643,2,'русско-китайский','irrelevant',1),
                (644,3,'видеть','impossible',1);
            """)

    def comparison_provider(self, prompt, *args):
        from processing import sense_trials as trials

        if prompt.startswith(trials.FRESH):
            self.calls.append(prompt)
            data = json.loads(prompt[len(trials.FRESH) :])
            self.assertEqual(set(data), {"lemma", "pos", "entry_type", "passages"})
            self.assertEqual(len(data["passages"]), 2)
            self.assertNotIn("do not copy", prompt)
            for hint in [
                "Russo-Chinese",
                "Russian–Chinese",
                "Где словарь",
                "private test note",
                "edited",
                "original ID",
            ]:
                self.assertNotIn(hint, prompt)
            return dict(
                confidence="high",
                reason="Two relational uses.",
                links=[],
                senses=[
                    dict(
                        meaning="Russian and Chinese",
                        description="The order gives translation direction for dictionaries.",
                        passage=0,
                        quote="русско-китайский словарь",
                        patterns=[],
                        tags={"grammatical": [], "semantic": ["language"], "usage": []},
                        examples=[
                            dict(
                                russian="Мне нужен русско-китайский словарь.",
                                english="I need a Russian-to-Chinese dictionary.",
                            )
                        ],
                    )
                ],
            )
        if prompt.startswith(trials.JUDGE):
            self.calls.append(prompt)
            return dict(
                prefer="C",
                confidence="high",
                reason="The new example clarifies direction.",
                issues=[],
                fresh_ok=True,
                mapping=[[1, 2]],
            )
        return self.provider(prompt, *args)

    def test_three_way_rehearsal_independent_reuse_and_reversible_release(self):
        self.seed_evidence()
        before = self.live.read_bytes()

        def trial(mode, **kwargs):
            return job.run(
                self.live, self.root, mode, provider=self.comparison_provider, **kwargs
            )

        pilot = trial("compare")
        self.assertEqual(pilot["compared"], 1)
        self.assertEqual(pilot["preferences"], {"C": 1})
        self.assertEqual(pilot["choices"], {"C": 1, "hold": 1})
        self.assertEqual(pilot["calls"], 5)
        self.assertFalse((self.status / "active.json").exists())
        report = json.loads((self.status / "pilot.json").read_text())
        self.assertNotIn('"quote"', json.dumps(report))
        self.assertNotIn('"raw"', json.dumps(report))
        self.assertEqual(trial("compare")["calls"], 0)
        self.assertEqual(trial("compare")["revision"], pilot["revision"])
        with self.assertRaises(ValueError):
            trial(
                "full", approve=pilot["revision"], model="other/model", strategy="best"
            )
        full = trial("full", approve=pilot["revision"], strategy="best")
        self.assertEqual(full["calls"], 0)
        self.assertEqual(full["ready"], 1)
        self.assertEqual(
            job.publish(self.live, self.root, full["revision"])["learner_cards"], 1
        )
        self.assertEqual(self.live.read_bytes(), before)
        with sqlite3.connect(self.live) as db:
            card = learner.current(self.status, db, 643)[0]
            self.assertEqual(card["meaning"], "Russian and Chinese")
            self.assertEqual(
                card["examples"][0]["english"],
                "I need a Russian-to-Chinese dictionary.",
            )
            db.execute("UPDATE pages SET markdown='Нет слова.' WHERE id=1")
            self.assertIsNone(learner.current(self.status, db, 643))
        with self.assertRaises(ValueError):
            job.publish(self.live, self.root, full["revision"])
        with self.assertRaises(ValueError):
            trial("full", approve=pilot["revision"], strategy="best")

    def test_model_change_and_edited_definition_invalidate_only_dependent_calls(self):
        self.seed_evidence()
        from processing.sense_trials import FRESH

        def run(**opts):
            return job.run(
                self.live,
                self.root,
                "compare",
                provider=self.comparison_provider,
                **opts
            )

        first = run()
        with sqlite3.connect(self.live) as db:
            db.execute("UPDATE senses SET description='edited' WHERE id=1")
        second = run()
        self.assertEqual(second["calls"], 3)
        self.assertEqual(sum(s.startswith(FRESH) for s in self.calls), 1)
        self.assertNotEqual(first["revision"], second["revision"])
        self.assertEqual(run(model="other/model")["calls"], 5)
        self.assertEqual(sum(s.startswith(FRESH) for s in self.calls), 2)
        self.assertEqual(
            json.loads((self.status / "previous.json").read_text())["revision"],
            second["revision"],
        )
        self.assertEqual(run()["calls"], 0)

    def test_bad_evidence_or_missing_mapping_can_never_select_fresh(self):
        from processing import sense_trials as trials

        self.seed_evidence()
        for stage in ("quote", "mapping"):

            def bad(prompt, *args):
                response = self.comparison_provider(prompt, *args)
                if stage == "quote" and prompt.startswith(trials.FRESH):
                    response["senses"][0]["quote"] = "invented evidence"
                elif stage == "mapping" and prompt.startswith(trials.JUDGE):
                    response["mapping"] = [[1, 1]]
                return response

            pilot = job.run(
                self.live, self.root, "compare", provider=bad, model="test/" + stage
            )
            self.assertEqual(pilot["ready"], 0)
            self.assertFalse((self.status / "active.json").exists())

    def test_fresh_links_check_rejected_pairs_both_ways(self):
        from processing import sense_trials as trials

        self.seed_evidence()
        with sqlite3.connect(self.live) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS paronym_review_items(id,source_lexeme_id,target_lexeme_id,review_status)"
            )
            db.execute(
                "INSERT INTO paronym_review_items(id,source_lexeme_id,target_lexeme_id,review_status) VALUES(9,644,643,'rejected')"
            )
            words = learner.snapshots(db)
            idx = trials.EditorialIndex(db, words)
        draft = dict(
            senses=[{}],
            stress="",
            aspect="",
            links=[dict(target="видеть", kind="paronym", reason="Test pair", sense=0)],
        )
        result = idx.match(words[643], draft)
        self.assertEqual(result["links"][0]["state"], "prior rejection")
        self.assertEqual(trials.queue([dict(id=643, hold="", editorial=result)]), [])

    def test_whole_form_matching_preserves_stress_and_distinguishes_yo(self):
        from lexicon_core import learner_sources

        self.seed_evidence()
        with sqlite3.connect(self.live) as db:
            self.assertNotIn(644, learner_sources.sources(db))
            db.execute("UPDATE pages SET markdown='Можно ви́деть город.' WHERE id=3")
            data = learner_sources.sources(db)
            self.assertEqual(data[644][0]["raw"], "Можно ви́деть город.")
            self.assertEqual(data[644], learner_sources.sources(db, only=644)[644])
            db.execute("UPDATE pages SET markdown='Можно видёть город.' WHERE id=3")
            self.assertNotIn(644, learner_sources.sources(db))

    def test_each_strategy_still_requires_a_matching_offline_release(self):
        self.seed_evidence()

        def run(mode, **options):
            return job.run(
                self.live, self.root, mode, provider=self.comparison_provider, **options
            )

        pilot = run("compare")
        revised = run("full", approve=pilot["revision"], strategy="revised")
        self.assertEqual(revised["choices"]["B"], 1)
        fresh = run("full", approve=pilot["revision"], strategy="fresh")
        self.assertEqual(fresh["choices"]["C"], 1)
        self.assertEqual(fresh["calls"], 0)
        with self.assertRaises(ValueError):
            job.publish(self.live, self.root, revised["revision"])
        self.assertFalse((self.status / "active.json").exists())
        self.assertEqual(
            job.publish(self.live, self.root, fresh["revision"])["learner_cards"], 1
        )
        update = run("refresh")
        self.assertEqual(update["strategy"], "fresh")
        self.assertEqual(update["calls"], 0)
