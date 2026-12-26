"""Normalization never rewrites source evidence or guesses at a proper noun."""

import unittest

from lexicon_core import lexical, relationships


class ImportSafeguards(unittest.TestCase):
    def test_ordinary_inflections_and_context_sensitive_spelling(self):
        for raw, expected in [
            ("учёбника", "учебника"),
            ("водо-химическом", "водно-химическом"),
            ("художники-модельёры", "художники-модельеры"),
            ("мультифильмы", "мультфильмы"),
            ("южно-африканская", "южно-африканская"),
            ("учёбниковый", "учёбниковый"),
        ]:
            self.assertEqual(lexical.corrected_surface(raw), expected)

    def test_distinct_and_crossing_partial_senses_remain_independent(self):
        specific = {(2, 4)}
        self.assertTrue(relationships.narrower(specific, (None, None)))
        self.assertTrue(relationships.narrower(specific, (None, 4)))
        self.assertFalse(relationships.narrower(specific, (2, 5)))
        self.assertFalse(relationships.narrower(specific, (2, 4)))
        self.assertFalse(relationships.narrower({(2, None)}, (None, 4)))
