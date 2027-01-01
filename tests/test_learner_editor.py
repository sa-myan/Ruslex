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

    def test_one_use_routes_each_pattern_independently_without_highlights(self):
        self.word.update(lemma="на", pos="PREP")
        self.card = dict(senses=[use(1, "purpose", "Закрыт на ремонт.")])
        patterns = [
            "направлен + на + что",
            "подписаться + на + что",
            "на память",
            "билет + на + что",
            "на + что",
        ]
        self.card["senses"][0]["patterns"] = patterns
        proposal = dict(
            groups=[group([1], "purpose", "accusative")],
            routes=dict(
                nominals=["1.1", "1.4"],
                verbs=["1.2"],
                expressions=["1.3"],
                frames=["1.5"],
            ),
        )
        data = editor.context(self.word, self.card)
        view = editor.review_view(data, editor.validate(proposal, data))
        self.assertEqual([p[2] for p in view["uses"][0]["retained_patterns"]], patterns)
        self.assertNotIn("patterns", view["proposal"]["groups"][0])
        for ids in [["1.2"], ["2.1"], ["1.0"]]:
            with self.assertRaises(ValueError):
                editor.validate(
                    dict(proposal, routes=dict(proposal["routes"], terms=ids)), data
                )
        published = self.organize(proposal)
        self.assertEqual(
            [p["kind"] for p in published[0]["items"]],
            ["nominals", "verbs", "expressions", "nominals", "frames"],
        )
        patterns.append("на совесть")
        self.assertEqual(
            editor.context(self.word, self.card)["pending_pattern_ids"], ["1.6"]
        )
        updated = self.organize(dict(groups=[], routes=dict(expressions=["1.6"])))
        self.assertEqual(updated[0]["items"][:-1], published[0]["items"])
        self.assertEqual(updated[0]["items"][-1]["kind"], "expressions")

    def test_government_and_formula_are_separate(self):
        self.word.update(lemma="слушать", pos="VERB")
        self.card = dict(
            senses=[
                use(1, "listen", "Я слушаю музыку.", "слушать, как + предложение"),
                use(2, "go ahead", "Слушаю вас!", "Слушаю вас!"),
            ]
        )
        first = dict(group([1], "listen"), government=["слушать кого/что (вин.)"])
        proposal = dict(
            groups=[first, group([2], "go ahead", "expressions")],
            routes=dict(frames=["1.1"], expressions=["2.1"]),
        )
        groups = self.organize(proposal)
        self.assertEqual(learner.meaning_count(self.card), 1)
        self.assertEqual(groups[0]["government"], first["government"])
        self.assertEqual(groups[1]["items"][0]["text"], "Слушаю вас!")
        with self.assertRaises(ValueError):
            editor.government(
                ["слышать кого/что (вин.)"], editor.context(self.word, self.card)
            )

    def test_reactor_terms_and_frame_remain_distinct(self):
        self.word.update(lemma="реактор")
        self.card = dict(senses=[use(1, "nuclear reactor", "Реактор работает.")])
        self.card["senses"][0]["patterns"] = [
            "ядерный реактор",
            "атомный реактор",
            "реактор + на + каких нейтронах",
        ]
        reading = self.organize(
            dict(
                groups=[group([1], "reactor")],
                routes=dict(terms=["1.1", "1.2"], frames=["1.3"]),
            )
        )
        self.assertEqual(
            [p["kind"] for p in reading[0]["items"]], ["terms", "terms", "frames"]
        )

    def test_abbreviation_expansion_and_hidden_expression_guards(self):
        from lexicon_core import learner_usage
        import sqlite3

        self.word.update(lemma="яоо")
        self.card = dict(
            senses=[use(1, "hazardous facility", "На ЯОО работают инженеры.")]
        )
        self.card["senses"][0]["description"] = "ЯОО stands for ядерно опасный объект."
        self.assertEqual(editor.profile(self.word), "abbreviation")
        with self.assertRaises(ValueError):
            editor.abbreviation(
                dict(expansion="ядерно опасное оборудование"),
                editor.context(self.word, self.card),
            )
        groups = self.organize(
            dict(
                groups=[group([1], "hazardous facility")],
                abbreviation=dict(gender="masculine", declension="indeclinable"),
            )
        )
        self.assertEqual(
            groups[0]["abbreviation"]["expansion"], "ядерно опасный объект"
        )
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript(
            (Path(__file__).parent / "fixtures/empty_lexicon_schema.sql").read_text()
        )
        db.executescript("""
        INSERT INTO lexemes(id,lemma,pos,entry_type) VALUES
        (1,'мощность','NOUN','word'),(2,'доза','NOUN','word'),
        (3,'мощность дозы','NOUN','expression'),(4,'ядерно опасный объект','NOUN','expression'),
        (5,'яоо','NOUN','word');
        INSERT INTO expression_components(expression_id,word_id,position) VALUES(3,1,1),(3,2,2);
        """)

        def terms():
            return [
                dict(
                    items=[
                        dict(text="Мо́щность дозы", kind="terms"),
                        dict(text="мощность + чего", kind="frames"),
                    ]
                )
            ]

        readings = {1: terms(), 2: terms(), 5: groups}
        learner_usage.link_expressions(db, readings)
        self.assertEqual(groups[0]["abbreviation"]["target"], 4)
        for wid in (1, 2):
            self.assertEqual(readings[wid][0]["items"][0]["target"], 3)
            self.assertNotIn("target", readings[wid][0]["items"][1])
        db.execute("UPDATE lexemes SET human_status='hidden' WHERE id=3")
        visible = readings[1]
        learner_usage.link_expressions(db, {1: visible})
        self.assertNotIn("target", visible[0]["items"][0])
