"""Editorial grouping, coverage and incremental updates with simulated replies."""

from collections import Counter
import json
from pathlib import Path
import tempfile
import unittest

from lexicon_core import learner
from processing import learner_editor as editor


def use(i, meaning, phrase, pattern=""):
    return dict(
        key=f"stable-{i}",
        meaning=meaning,
        description="",
        patterns=[pattern] if pattern else [],
        tags=dict(semantic=[], grammatical=[], usage=[]),
        examples=[dict(russian=phrase, english="Practice sentence.")],
        evidence=dict(page=i, book=1, pdf=i, printed=i),
    )


def group(ids, gloss, section="main", note="", patterns=None):
    return dict(
        uses=ids,
        meaning=gloss,
        description=note,
        patterns=patterns or [],
        section=section,
    )


class Editor(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.word = dict(lemma="любовь", pos="NOUN", entry_type="word")
        self.card = dict(
            senses=[
                use(1, "romantic love", "Я верю в любовь."),
                use(2, "deep affection", "Любовь к родителям важна."),
                use(3, "fondness", "От отца у меня любовь к чтению."),
                use(4, "beloved", "Она встретила свою первую любовь."),
            ]
        )

    def organize(self, proposal):
        def mock(prompt, *args):
            self.assertIn(editor.PROFILES[editor.profile(self.word)], prompt)
            self.assertNotIn("legacy meaning", prompt)
            if editor.EDIT in prompt:
                return proposal
            self.assertIn(editor.CHECK, prompt)
            return dict(
                accept=True, confidence="high", reason="All uses accounted for."
            )

        counts = Counter()
        result = editor.organize(
            self.word, self.card, "mock", Path(self.tmp.name), mock, counts
        )
        self.assertEqual(result, "")
        return learner.reading_groups(self.card)

    def test_merge_retains_all_witnesses_and_new_use_attaches_without_key_change(self):
        groups = self.organize(
            dict(
                groups=[
                    group([2, 1], "love"),
                    group([3], "fondness"),
                    group([4], "beloved"),
                ]
            )
        )
        self.assertEqual(len(groups), 3)
        self.assertEqual([u["evidence"]["page"] for u in groups[0]["uses"]], [2, 1])
        self.card["senses"].append(use(5, "love of country", "Любовь к родине."))
        updated = self.organize(dict(groups=[], attach=[dict(to=2, uses=[5])]))
        self.assertEqual([g["key"] for g in updated], [g["key"] for g in groups])
        self.assertEqual([u["number"] for u in updated[0]["uses"]], [2, 1, 5])
        self.assertEqual(learner.meaning_count(self.card), 3)
        with self.assertRaises(ValueError):
            editor.validate(
                dict(groups=[group([1], "rewrite")]),
                editor.context(self.word, self.card),
            )

    def test_relational_adjective_generalizes_without_new_evidence(self):
        self.word.update(lemma="русско-китайский", pos="ADJF")
        self.card = dict(
            senses=[use(1, "Russian–Chinese", "Русско-китайский словарь.")]
        )
        groups = self.organize(
            dict(
                groups=[
                    group(
                        [1],
                        "Russian–Chinese",
                        note="Relating to Russia and China, their peoples, languages or cultures.",
                    )
                ]
            )
        )
        self.assertIn("cultures", groups[0]["usage"][0])
        self.assertEqual(groups[0]["uses"][0]["meaning"], "Russian–Chinese")
        self.assertEqual(len(groups), 1)

    def test_preposition_can_reorder_59_uses_and_keep_government_out_of_count(self):
        self.word.update(lemma="на", pos="PREP")
        self.card = dict(
            senses=[
                use(1, "at", "Смотреть на море.", "смотреть на + что"),
                use(2, "to", "На работу."),
                use(3, "on", "На полке."),
                use(4, "conscientiously", "Работать на совесть."),
                use(5, "for", "Билет на поезд."),
            ]
            + [use(i, "place", "На площади.") for i in range(6, 60)]
        )
        groups = self.organize(
            dict(
                groups=[
                    group([3, *range(6, 60)], "location", "prepositional"),
                    group([2], "destination", "accusative"),
                    group([1], "looking", "verbs", patterns=["смотреть на + что"]),
                    group([5], "tickets", "nominals"),
                    group([4], "thoroughly", "expressions"),
                ]
            )
        )
        self.assertEqual(learner.meaning_count(self.card), 2)
        self.assertEqual(groups[0]["key"], "stable-3")
        self.assertEqual(
            sorted(u["number"] for g in groups for u in g["uses"]), list(range(1, 60))
        )
        self.assertEqual(editor.comparison(self.card)[2]["section"], "verbs")

    def test_unsupported_or_lossy_proposals_are_blocked(self):
        data = editor.context(self.word, self.card)
        for bad in [
            group([1, 2, 4], "missing"),
            group([1, 1, 2, 3, 4], "duplicate"),
            group([1, 2, 3, 4, 5], "invented"),
            group([1, 2, 3, True], "boolean"),
            group([1, 2, 3, 4], "love", "dative"),
            group([1, 2, 3, 4], "love", patterns=["любовь на + что"]),
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                editor.validate(dict(groups=[bad]), data)
        with self.assertRaises(ValueError):
            editor.validate(
                dict(groups=[], attach=[dict(to=1, uses=[1, 2, 3, 4])]), data
            )
