"""Learner pattern regression tests for C drafts and newly imported entries."""

from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from processing import learner_patterns, prompts, sense_trials, workflow
from processing.learner_patterns import compact

VARIANTS = [
    "кому (дательный падеж) + надо + инфинитив",
    "надо + инфинитив",
    "кому + надо было + инфинитив",
]
ACTION = "(кому) + надо + инфинитив"


def proposal():
    return dict(
        meaning="need to",
        description="The person is optional and takes the dative. The past form is надо было.",
        patterns=list(VARIANTS),
        examples=[dict(russian="Мне надо отдохнуть.", english="I need to rest.")],
        tags=dict(grammatical=[], semantic=[], usage=[]),
    )


class LearnerPatterns(unittest.TestCase):
    def test_action_and_quantity_are_not_interchangeable(self):
        quantity = "(кому) + надо + количество"
        for sequence in (VARIANTS, VARIANTS[::-1]):
            self.assertEqual(
                compact("на́до", [*sequence, quantity]), [ACTION, quantity]
            )
        self.assertEqual(compact("надо", [ACTION]), [ACTION])
        self.assertEqual(compact("надо", ["надо + инфинитив"]), ["надо + инфинитив"])
        self.assertEqual(
            compact(
                "надо", ["надо + инфинитив", "кому? (дат.) + на́до + будет + инф."]
            ),
            [ACTION],
        )

    def test_optional_slot_and_spacing_across_other_lemmas(self):
        full = "показать + (кому) + что"
        self.assertEqual(
            compact("показать", ["показать + что", "показать+кому+что", full]), [full]
        )
        self.assertEqual(
            compact("нужно", ["кому нужно было + инфинитив", "нужно + инфинитив"]),
            ["(кому) + нужно + инфинитив"],
        )
        self.assertEqual(
            compact("показать", ["показать+что", "показать + что"]), ["показать + что"]
        )

    def test_distinct_frames_negation_and_conditionals_survive(self):
        for lemma, patterns in (
            ("ключ", ["ключ от чего? (род.)", "ключ к чему? (дат.)"]),
            ("идти", ["идти + в + вин.", "идти + по + дат."]),
            ("помогать", ["помогать + кому", "помогать + инфинитив"]),
            (
                "надо",
                [ACTION, "не надо + инфинитив", "надо бы + инфинитив", "надо + что"],
            ),
        ):
            self.assertEqual(compact(lemma, patterns), patterns)

    def test_judge_and_offline_replay_see_the_same_compact_draft(self):
        word = dict(lemma="надо", pos="PRED", entry_type="word", senses=[dict(id=12)])
        passage = dict(raw="Мне надо встать.", surface="надо")
        revised = dict(action="keep", groups=[])
        counts = Counter()

        def ask(prompt, model):
            if prompt.startswith(sense_trials.FRESH):
                self.assertIn(learner_patterns.GUIDANCE, prompt)
                return dict(
                    confidence="high",
                    reason="Clear obligation.",
                    senses=[dict(proposal(), passage=0, quote=passage["raw"])],
                )
            self.assertTrue(prompt.startswith(sense_trials.JUDGE))
            self.assertIn(ACTION, prompt)
            self.assertNotIn(VARIANTS[2], prompt)
            return dict(
                prefer="C",
                confidence="high",
                reason="Clear usage.",
                fresh_ok=True,
                mapping=[[12]],
                issues=[],
            )

        with TemporaryDirectory() as folder:
            for provider in (ask, lambda *args: self.fail("Unexpected AI call")):
                draft, decision, problem = sense_trials.compare(
                    word,
                    [passage],
                    revised,
                    "test/model",
                    Path(folder),
                    provider,
                    counts,
                )
                self.assertFalse(problem)
                group = sense_trials.fresh_groups(draft, decision)[0]
                self.assertEqual(group["patterns"], [ACTION])
                self.assertEqual(group["usage"],["The person is optional and takes the dative."])
                self.assertEqual(draft["senses"][0]["quote"], passage["raw"])
            self.assertEqual(counts, {"calls": 2, "hits": 2})

    def test_import_and_verification_use_the_same_rules_per_sense(self):
        self.assertIn(learner_patterns.GUIDANCE, prompts.BASE_PROMPT)
        with TemporaryDirectory() as folder:
            for phase in ("generate", "verify"):
                result = workflow.validated_model_batch(
                    dict(
                        entries=[
                            dict(
                                id=1,
                                senses=[
                                    proposal(),
                                    dict(
                                        proposal(),
                                        meaning="need something",
                                        patterns=["надо + что"],
                                    ),
                                ],
                            )
                        ]
                    ),
                    stage="lexemes",
                    batch=[dict(id=1, lemma="надо", pos="PRED")],
                    prompt="fixture",
                    model="test/model",
                    executable="unused",
                    timeout=1,
                    workspace=Path(folder),
                    phase=phase,
                )
                self.assertEqual(
                    [s["patterns"] for s in result[0]["senses"]],
                    [[ACTION], ["надо + что"]],
                )
                self.assertNotIn("надо было",result[0]["senses"][0]["description"])
