import sqlite3
import unittest

from lexicon_core import relationships


class RelationshipIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE lexemes(id,pos,aspect,human_status);
            INSERT INTO lexemes VALUES(1,'VERB','perfective','kept'),
              (2,'INFN','imperfective','kept'),(3,'NOUN','','kept'),(4,'VERB','perfective','hidden');
            CREATE TABLE senses(id,lexeme_id,active);
            INSERT INTO senses VALUES(10,1,1),(11,1,1),(20,2,1),(21,2,0);
            CREATE TABLE lexeme_relations(id INTEGER PRIMARY KEY,source_lexeme_id,target_lexeme_id,
                relation_type,source_sense_id,target_sense_id);
        """)

    def put(self, *rows):
        self.db.executemany("INSERT INTO lexeme_relations VALUES(?,?,?,?,?,?)", rows)

    def test_reverse_links_preserve_sense_ownership_and_distinct_scopes(self):
        self.put((1, 2, 1, "synonym", 20, 10))
        change = relationships.check_change
        self.assertFalse(change(self.db, 1, 2, "synonym", 10, 20, allow_existing=True))
        with self.assertRaisesRegex(ValueError, "already exist"):
            change(self.db, 1, 2, "synonym", 10, 20)
        with self.assertRaisesRegex(ValueError, "conflict"):
            change(self.db, 1, 2, "paronym", 10, 20)
        self.assertTrue(change(self.db, 1, 2, "paronym", 11, 20))
        self.put(
            (2, 1, 2, "synonym", 10, 20),
            (3, 1, 2, "synonym", 11, 20),
            (4, 1, 2, "paronym", 10, 20),
        )
        self.assertCountEqual(
            relationships.Graph(self.db).issues(self.db),
            [(i, "duplicate_scope") for i in (1, 2)]
            + [(i, "synonym_paronym_conflict") for i in (1, 2, 4)],
        )

    def test_cycles_across_new_and_existing_edges_and_replacement(self):
        self.put((1, 1, 2, "derivation", 10, 20), (2, 2, 3, "derivation", None, None))
        with self.assertRaisesRegex(ValueError, "cycle"):
            relationships.check_change(self.db, 3, 1, "derivation", None, None)
        self.assertTrue(
            relationships.check_change(
                self.db, 3, 1, "derivation", None, None, replacing=2
            )
        )
        self.put((3, 3, 1, "derivation", None, None))
        self.assertCountEqual(
            relationships.Graph(self.db).issues(self.db),
            [(i, "derivation_cycle") for i in (1, 2, 3)],
        )
        with self.assertRaisesRegex(ValueError, "derivation_cycle"):
            relationships.validate_additions(
                self.db, {"lexeme_relations": ([], {(2,): (), (3,): ()})}
            )

    def test_existing_issues_do_not_block_valid_new_aspect_pair(self):
        self.put(
            (1, 1, 3, "aspect_pair", None, None),
            (2, 4, 2, "related", None, None),
            (3, 1, 2, "synonym", 10, 21),
            (4, 2, 1, "antonym", 10, None),
            (5, 1, 2, "aspect_pair", None, None),
        )
        self.assertCountEqual(
            relationships.Graph(self.db).issues(self.db),
            [
                (1, "invalid_aspect_pair"),
                (2, "missing_or_hidden_endpoint"),
                (3, "inactive_or_wrong_sense"),
                (4, "inactive_or_wrong_sense"),
            ],
        )
        relationships.validate_additions(
            self.db, {"lexeme_relations": ([], {(5,): ()})}
        )
