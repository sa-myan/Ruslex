#!/usr/bin/env python3
"""Run integration tests against disposable copies of both Ruslex databases.

Invoked by ``./manage.sh test`` inside the Docker image. The mounted live
lexicon is read only for backup; all test writes occur under a temporary
DATA_DIR, and the admin database is created from scratch.
"""

import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print(f"PASS {message}")


def copy_database(source: Path, destination: Path) -> None:
    """Use SQLite's backup API, not a potentially inconsistent file copy."""
    with sqlite3.connect(f"file:{source.resolve()}?mode=ro", uri=True) as original:
        with sqlite3.connect(destination) as backup:
            original.backup(backup)


def csrf_headers(client) -> dict:
    return {"HTTP_X_CSRFTOKEN": client.cookies["csrftoken"].value}


def json_request(client, method: str, path: str, payload) -> object:
    return getattr(client, method.lower())(
        path,
        data=json.dumps(payload),
        content_type="application/json",
        **csrf_headers(client),
    )


def validation_unit_tests() -> None:
    suite = unittest.defaultTestLoader.discover(
        str(PROJECT_ROOT / "tests"), pattern="test_backend_validation.py"
    )
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    check(result.wasSuccessful(), "Pure backend validation unit tests")


def check_database_isolation(connections) -> None:
    with connections["default"].cursor() as cursor:
        cursor.execute("SELECT name FROM sqlite_master WHERE name='lexemes'")
        check(not cursor.fetchone(), "Lexicon tables absent from admin database")
    with connections["lexicon"].cursor() as cursor:
        cursor.execute("SELECT name FROM sqlite_master WHERE name='auth_user'")
        check(not cursor.fetchone(), "Auth tables absent from lexicon database")


def check_textbook_page_permissions(anonymous, reviewer, editor, connections) -> None:
    """Full OCR pages must be available only to authenticated reviewers."""
    with connections["lexicon"].cursor() as cursor:
        cursor.execute(
            "SELECT id,markdown,pdf_page,printed_page FROM pages ORDER BY id LIMIT 1"
        )
        item = cursor.fetchone()
    if item is None:
        print("SKIP full-page viewer checks: corpus contains no textbook pages")
        return
    page_id, markdown, pdf_page, printed_page = item
    address = f"/api/textbook-pages/{page_id}"
    check(
        anonymous.get(address).status_code == 403,
        "Full textbook OCR cannot be read anonymously",
    )
    check(
        reviewer.get(address).status_code == 200, "Reviewer can read full textbook page"
    )
    answer = editor.get(address)
    check(
        answer.status_code == 200
        and answer.json()["markdown"] == markdown
        and answer.json()["pdf_page"] == pdf_page
        and answer.json()["printed_page"] == printed_page,
        "Editor sees exact stored OCR text and page labels",
    )
    check(
        editor.get("/api/textbook-pages/999999999").status_code == 404,
        "Missing textbook page does not fall back to another page",
    )


def check_book_reader(anonymous, reviewer, editor, connections) -> None:
    """Exercise sparse PDF numbering, book boundaries and protected page indexes."""
    with connections["lexicon"].cursor() as cursor:
        cursor.execute("INSERT INTO books(title,edition) VALUES('Reader smoke','test')")
        book_id = cursor.lastrowid
        cursor.execute(
            "INSERT INTO books(title,edition) VALUES('Empty reader smoke','test')"
        )
        empty_id = cursor.lastrowid
        for pdf_page in (9, 2, 5):
            cursor.execute(
                """INSERT INTO pages(book_id,pdf_page,printed_page,markdown,source)
                   VALUES(%s,%s,%s,'Reader test','smoke')""",
                [book_id, pdf_page, pdf_page - 2],
            )
        cursor.execute(
            """SELECT id AS page_id,pdf_page,printed_page FROM pages
               WHERE book_id=%s ORDER BY pdf_page,id""",
            [book_id],
        )
        expected = [
            dict(zip(("page_id", "pdf_page", "printed_page"), row))
            for row in cursor.fetchall()
        ]
    try:
        path = f"/api/books/{book_id}/pages"
        check(
            anonymous.get(path).status_code == 403,
            "Anonymous visitors cannot browse full book page indexes",
        )
        result = reviewer.get(path)
        check(
            result.status_code == 200 and result.json()["pages"] == expected,
            "Book reader returns only this book's pages in PDF order, including gaps",
        )
        check(
            [page["pdf_page"] for page in result.json()["pages"]] == [2, 5, 9],
            "Book order follows PDF numbering rather than page IDs",
        )
        check(
            editor.get(path).json()["id"] == book_id,
            "Editor can browse a book without changing its identity",
        )
        check(
            reviewer.get(f"/api/books/{empty_id}/pages").json()["pages"] == [],
            "Existing empty books have an empty page list",
        )
        check(
            reviewer.get("/api/books/999999999/pages").status_code == 404,
            "Missing books return 404",
        )
        check(
            reviewer.post(path).status_code in (403, 405),
            "Book page indexes reject writes",
        )
        for page in expected:
            detail = reviewer.get(f"/api/textbook-pages/{page['page_id']}").json()
            check(
                detail["book_id"] == book_id and detail["pdf_page"] == page["pdf_page"],
                "Every book navigation target opens the matching stored page",
            )
    finally:
        with connections["lexicon"].cursor() as cursor:
            cursor.execute("DELETE FROM pages WHERE book_id=%s", [book_id])
            cursor.execute("DELETE FROM books WHERE id IN (%s,%s)", [book_id, empty_id])


def check_paronym_review(anonymous, reviewer, editor, connections) -> None:
    from dictionary.paronym_data import evidence
    from dictionary.query_helpers import legacy_rows
    from dictionary.paronym_review import installed

    if not installed():
        print("SKIP paronym review: run ./process.sh paronyms init --confirm first")
        return
    with connections["lexicon"].cursor() as cur:
        cur.execute(
            "INSERT INTO lexemes(lemma,pos,entry_type,human_status,notes) VALUES('дымныйтест','ADJF','word','kept','Human note')"
        )
        a = cur.lastrowid
        cur.execute(
            "INSERT INTO lexemes(lemma,pos,entry_type,human_status) VALUES('дымовойтест','ADJF','word','kept')"
        )
        b = cur.lastrowid
        cur.execute(
            "INSERT INTO senses(lexeme_id,meaning) VALUES(%s,'smoky fixture')", [a]
        )
        sid_a = cur.lastrowid
        cur.execute(
            "INSERT INTO senses(lexeme_id,meaning) VALUES(%s,'smoke-related fixture')",
            [b],
        )
        sid_b = cur.lastrowid
        cur.execute(
            "INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,relation_type,notes) VALUES(%s,%s,'synonym','Original whole-entry note')",
            [a, b],
        )
        first_synonym = cur.lastrowid
        cur.execute(
            "INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,relation_type,source_sense_id,target_sense_id,notes) VALUES(%s,%s,'synonym',%s,%s,'Original scoped note')",
            [b, a, sid_b, sid_a],
        )
        second_synonym = cur.lastrowid
        cur.execute(
            "INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,relation_type,notes) VALUES(%s,%s,'antonym','Separate relation')",
            [a, b],
        )
        preserved_relation = cur.lastrowid
        original = evidence(legacy_rows, a, b)
        cur.execute(
            """INSERT INTO paronym_review_items(proposal_key,source_lexeme_id,target_lexeme_id,
               source_sense_id,target_sense_id,source_snapshot,reason,model,created_at)
               VALUES(%s,%s,%s,%s,%s,%s,'Different meanings in the fixture','test',datetime('now'))""",
            [
                f"smoke-paronym-{a}-{b}",
                a,
                b,
                sid_a,
                sid_b,
                json.dumps(original, sort_keys=True),
            ],
        )
        item_id = cur.lastrowid
    key = 2 * item_id + 1
    unified = f"/api/link-review/{key}/decision"
    next_link = f"/api/link-review/next?kind=paronym&after={key-1}"
    check(all(client.get(url).status_code == 403
              for client in (anonymous,reviewer)
              for url in (next_link,"/api/link-review/history","/api/review/checks")),
          "Combined queue and decision checks are editor-only")
    card = editor.get(next_link).json()["item"]
    check(card["id"] == key and card["original"] == item_id and card["category"] == "paronyms",
          "Unified paronym queue uses stable source identity")
    scope = {"scope":[sid_a,sid_b], "revision":card["revision"]}
    path = f"/api/paronym-review/{item_id}/decision"
    next_path = f"/api/paronym-review/next?after={item_id - 1}"
    try:
        check(
            anonymous.get(next_path).status_code == 403
            and reviewer.get(next_path).status_code == 403,
            "Only editors can review paronym proposals",
        )
        pending = editor.get(next_path)
        check(
            pending.status_code == 200
            and pending.json()["item"]["id"] == item_id
            and len(pending.json()["item"]["synonym_links"]) == 1,
            "Paronym review shows both existing synonym scopes without requiring textbook evidence",
        )
        check(
            json_request(editor, "patch", path, {"action": []}).status_code == 400,
            "Malformed paronym actions return a client error",
        )
        before = evidence(legacy_rows, a, b)
        with connections["lexicon"].cursor() as cur:
            cur.execute(
                "UPDATE lexeme_relations SET notes='Concurrent human edit' WHERE id=%s",
                [first_synonym],
            )
        check(
            json_request(editor, "patch", path, {"action": "approve"}).status_code
            == 400,
            "Concurrent synonym edits block stale AI approval",
        )
        check(json_request(editor, "patch", unified, {"action":"approve", **scope}).status_code == 400,
              "Unified approval checks concurrent synonym edits")
        check(
            len(evidence(legacy_rows, a, b)["synonyms"]) == 2,
            "Stale approval does not remove any synonym",
        )
        with connections["lexicon"].cursor() as cur:
            cur.execute(
                "UPDATE lexeme_relations SET notes='Original whole-entry note' WHERE id=%s",
                [first_synonym],
            )
        response = json_request(
            editor, "patch", unified, {"action": "approve", "notes": "Checked meanings", **scope}
        )
        check(
            response.status_code == 200 and response.json()["synonyms_replaced"] == 1,
            "Paronym approval replaces only the matching meaning scope",
        )
        check(
            len(evidence(legacy_rows, a, b)["synonyms"]) == 1,
            "Unrelated whole-entry synonym remains for a separate scope decision",
        )
        check(editor.get("/api/review/checks").json()["totals"]["links"] > 0
              and editor.get(f"/api/link-review/history/{key}").json()["item"]["notes"]=="Checked meanings"
              and any(r["id"]==key for r in editor.get("/api/link-review/history?kind=paronym").json()),
              "Live checks retain the original notes and precise history ID")
        history = "/api/paronym-review/history"
        check(
            reviewer.get(history).status_code == 403
            and any(row["id"] == item_id and row["status"] == "approved"
                    and "source_snapshot" not in row for row in editor.get(history).json())
            and editor.get(f"{history}/{item_id}").json()["item"]["notes"] == "Checked meanings",
            "Paronym history keeps saved notes behind the editor-only detail",
        )
        links = legacy_rows(
            "SELECT * FROM lexeme_relations WHERE relation_type='paronym' AND source_lexeme_id=%s AND target_lexeme_id=%s",
            [a, b],
        )
        check(
            len(links) == 1
            and links[0]["source_sense_id"] == sid_a
            and links[0]["target_sense_id"] == sid_b,
            "Paronym approval preserves meaning assignments",
        )
        relation_id = links[0]["id"]
        relation_path = f"/api/lexemes/{b}/relations/{relation_id}"
        contrast = "Different meanings in the fixture"

        def saved_relation(client, word_id=a):
            return next(
                r
                for r in client.get(f"/api/lexemes/{word_id}").json()["relations"]
                if r["id"] == relation_id
            )

        check(
            saved_relation(anonymous)["explanation"] == contrast
            and saved_relation(anonymous)["ai_explanation"] == contrast
            and saved_relation(anonymous)["notes"] == "",
            "Approved paronyms publish the AI distinction without private notes",
        )
        catalogue = anonymous.get("/api/relationships?type=paronym").json()
        for page in range(2, catalogue["pages"] + 1):
            catalogue["items"].extend(
                anonymous.get(f"/api/relationships?type=paronym&page={page}").json()[
                    "items"
                ]
            )
        check(
            any(
                r["id"] == relation_id and r["explanation"] == contrast
                for r in catalogue["items"]
            ),
            "Paronym catalogue includes saved differences in usage",
        )
        payload = {
            "target_lexeme_id": a,
            "relation_type": "paronym",
            "source_sense_id": sid_b,
            "target_sense_id": sid_a,
            "notes": links[0]["notes"],
            "explanation": "A human clarification",
        }
        check(
            json_request(anonymous, "put", relation_path, payload).status_code == 403
            and json_request(reviewer, "put", relation_path, payload).status_code
            == 403,
            "Paronym explanations require editor permission",
        )
        for invalid in (123, [], "x" * 3001):
            check(
                json_request(
                    editor, "put", relation_path, {**payload, "explanation": invalid}
                ).status_code
                == 400,
                "Invalid paronym explanation is rejected",
            )
        check(
            json_request(
                editor,
                "put",
                relation_path,
                {**payload, "ai_explanation": "Rewrite history"},
            ).status_code
            == 400,
            "The original AI explanation cannot be overwritten",
        )
        check(
            json_request(editor, "put", relation_path, payload).status_code == 200
            and saved_relation(anonymous)["explanation"] == "A human clarification"
            and saved_relation(anonymous, b)["explanation"] == "A human clarification"
            and saved_relation(anonymous)["ai_explanation"] == contrast,
            "Editing from either word page preserves the original AI distinction",
        )
        check(
            json_request(editor, "patch", path, {"action": "undo"}).status_code == 400,
            "Paronym Undo protects later explanation edits",
        )
        omitted = {k: v for k, v in payload.items() if k != "explanation"}
        check(
            json_request(editor, "put", relation_path, omitted).status_code == 200
            and saved_relation(anonymous)["explanation"] == "A human clarification",
            "Older clients preserve explanations when the field is omitted",
        )
        check(
            json_request(
                editor, "put", relation_path, {**payload, "explanation": ""}
            ).status_code
            == 200
            and saved_relation(anonymous)["explanation"] == ""
            and saved_relation(anonymous)["ai_explanation"] == contrast,
            "An explanation can be cleared without losing its AI original",
        )
        json_request(editor, "put", relation_path, {**payload, "explanation": contrast})
        check(
            bool(
                legacy_rows(
                    "SELECT id FROM lexeme_relations WHERE id=%s", [preserved_relation]
                )
            ),
            "Paronym conversion preserves other relationship types",
        )
        check(
            json_request(editor, "patch", path, {"action": "approve"}).status_code
            == 400,
            "Repeated approval cannot duplicate a paronym link",
        )
        with connections["lexicon"].cursor() as cur:
            cur.execute(
                "UPDATE lexeme_relations SET notes='Human changed approved link' WHERE id=%s",
                [links[0]["id"]],
            )
        check(
            json_request(editor, "patch", path, {"action": "undo"}).status_code == 400,
            "Undo refuses to overwrite an edited paronym link",
        )
        with connections["lexicon"].cursor() as cur:
            cur.execute(
                "UPDATE lexeme_relations SET notes=%s WHERE id=%s",
                [links[0]["notes"], links[0]["id"]],
            )
        # Saved approvals made before the two additive columns still support Undo.
        with connections["lexicon"].cursor() as cur:
            cur.execute(
                "SELECT created_relation FROM paronym_review_items WHERE id=%s",
                [item_id],
            )
            legacy_created = json.loads(cur.fetchone()[0])
            legacy_created.pop("explanation")
            legacy_created.pop("ai_explanation")
            cur.execute(
                "UPDATE paronym_review_items SET created_relation=%s WHERE id=%s",
                [json.dumps(legacy_created), item_id],
            )
        check(
            json_request(editor, "patch", path, {"action": "undo"}).status_code == 200,
            "Editor can undo an approval saved before the explanation upgrade",
        )
        check(
            evidence(legacy_rows, a, b) == before,
            "Undo restores exact synonym IDs, directions, meaning scopes and notes",
        )
        check(
            not legacy_rows(
                "SELECT id FROM lexeme_relations WHERE relation_type='paronym' AND source_lexeme_id=%s AND target_lexeme_id=%s",
                [a, b],
            ),
            "Undo removes the paronym created by that decision",
        )
        existing = json_request(
            editor,
            "post",
            f"/api/lexemes/{a}/relations",
            {
                "target_lexeme_id": b,
                "relation_type": "paronym",
                "source_sense_id": sid_a,
                "target_sense_id": sid_b,
                "notes": "Existing private note",
            },
        )
        check(
            existing.status_code == 400 and evidence(legacy_rows, a, b) == before,
            "Manual creation cannot silently conflict with a scoped synonym",
        )
        # Simulate a pre-existing conflict to exercise legacy approval and undo.
        with connections["lexicon"].cursor() as cur:
            cur.execute(
                """INSERT INTO lexeme_relations
                   (source_lexeme_id,target_lexeme_id,relation_type,
                    source_sense_id,target_sense_id,notes)
                   VALUES(%s,%s,'paronym',%s,%s,'Existing private note')""",
                [a, b, sid_a, sid_b],
            )
            existing_id = cur.lastrowid
        json_request(editor, "patch", path, {"action": "approve"})
        check(
            legacy_rows(
                "SELECT explanation FROM lexeme_relations WHERE id=%s", [existing_id]
            )[0]["explanation"]
            == contrast,
            "Approval fills a missing explanation on an existing scoped paronym",
        )
        check(
            json_request(editor, "patch", path, {"action": "undo"}).status_code == 200
            and legacy_rows(
                "SELECT explanation,ai_explanation,notes FROM lexeme_relations WHERE id=%s",
                [existing_id],
            )
            == [
                {
                    "explanation": "",
                    "ai_explanation": "",
                    "notes": "Existing private note",
                }
            ],
            "Undo restores an existing relationship instead of deleting it",
        )
        json_request(
            editor,
            "put",
            f"/api/lexemes/{a}/relations/{existing_id}",
            {
                "target_lexeme_id": b,
                "relation_type": "paronym",
                "source_sense_id": sid_a,
                "target_sense_id": sid_b,
                "notes": "Existing private note",
                "explanation": "Existing human distinction",
            },
        )
        check(
            json_request(editor, "patch", path, {"action": "approve"}).status_code
            == 200
            and legacy_rows(
                "SELECT explanation FROM lexeme_relations WHERE id=%s", [existing_id]
            )[0]["explanation"]
            == "Existing human distinction",
            "Another approval cannot overwrite an existing human explanation",
        )
        json_request(editor, "patch", path, {"action": "undo"})
        json_request(editor, "delete", f"/api/lexemes/{a}/relations/{existing_id}", {})
        check(
            json_request(
                editor, "patch", path, {"action": "defer", "notes": "Later"}
            ).status_code
            == 200,
            "Editor can defer a paronym proposal",
        )
        check(
            evidence(legacy_rows, a, b) == before,
            "Deferring preserves existing synonym links",
        )
        check(
            json_request(editor, "patch", path, {"action": "reject"}).status_code
            == 200,
            "Editor can reject a paronym proposal",
        )
        check(
            evidence(legacy_rows, a, b) == before,
            "Rejecting preserves existing synonym links",
        )
    finally:
        with connections["lexicon"].cursor() as cur:
            cur.execute("DELETE FROM paronym_review_items WHERE id=%s", [item_id])
            cur.execute(
                "DELETE FROM lexeme_relations WHERE source_lexeme_id IN (%s,%s) OR target_lexeme_id IN (%s,%s)",
                [a, b, a, b],
            )
            cur.execute("DELETE FROM senses WHERE lexeme_id IN (%s,%s)", [a, b])
            cur.execute("DELETE FROM lexemes WHERE id IN (%s,%s)", [a, b])


def check_book_filters(anonymous, connections) -> None:
    from django.db import transaction

    with transaction.atomic(using="lexicon"):
        with connections["lexicon"].cursor() as cur:
            def insert(sql, args):
                cur.execute(sql, args)
                return cur.lastrowid

            books = [
                insert("INSERT INTO books(title,edition) VALUES(%s,'Test edition')",
                       [f"Book filter smoke test {letter}"])
                for letter in ("A", "B", "C")
            ]
            a, b, c = books
            pages = {
                (book_id, page): insert(
                    """INSERT INTO pages(book_id,pdf_page,printed_page,markdown,source)
                       VALUES(%s,%s,%s,'Synthetic book filter fixture.','smoke')""",
                    [book_id, page, page - 2],
                )
                for book_id, page in ((a, 10), (b, 10), (b, 20), (c, 10))
            }

            def entry(suffix, references=(), *, pos="NOUN", kind="word"):
                lemma = "тесткнижногофильтра" + suffix
                item = insert(
                    "INSERT INTO lexemes(lemma,pos,entry_type,human_status) VALUES(%s,%s,%s,'kept')",
                    [lemma, pos, kind],
                )
                cur.executemany(
                    """INSERT INTO lexeme_pages(lexeme_id,page_id,surface,context,count)
                       VALUES(%s,%s,%s,'Synthetic book filter fixture.',1)""",
                    [(item, pages[reference], lemma) for reference in references],
                )
                return item

            only_a = entry("а", [(a, 10)])
            only_b = entry("б", [(b, 10), (b, 20)], pos="VERB")
            ab = entry("общая", [(a, 10), (b, 20)])
            bc = entry("бв", [(b, 10), (c, 10)])
            only_c = entry("в", [(c, 10)])
            unlinked = entry("безкниги")
            entry("выражение", [(b, 10)], kind="expression")

        def search(**filters):
            response = anonymous.get(
                "/api/lexemes",
                {"q": "тесткнижногофильтра", "entry_type": "word", **filters},
            )
            if response.status_code != 200:
                raise AssertionError(response.content.decode())
            return response.json()

        def check_matches(message, expected, **filters):
            data = search(**filters)
            check(data["total"] == len(expected) and {row["id"] for row in data["items"]} == expected,
                  message)

        check_matches("Book subtraction uses whole-book occurrences", {only_b, bc},
                      include_book_id=b, exclude_book_id=a)
        check_matches("Book union includes each entry once", {only_a, only_b, ab, bc},
                      include_book_id=[a, b])
        check_matches("Book intersection uses distinct books", {ab},
                      include_book_id=[a, b, b], book_match="all")
        check_matches("Exactly one means one selected book, even with three selected",
                      {only_a, only_b, only_c}, include_book_id=books, book_match="one")
        check_matches("Exclusion alone includes entries without a source", {only_c, unlinked},
                      exclude_book_id=[a, b])
        check_matches("Book scope combines with the part-of-speech filter", {only_b},
                      include_book_id=b, exclude_book_id=a, pos="VERB")
        check_matches("Legacy single-book URLs still scope the page query", {only_b, ab},
                      book_id=b, pdf_page=20)
        check_matches("A range scopes only the chosen book after testing whole-book membership",
                      {ab}, include_book_id=[a, b], book_match="all", page_book_id=b,
                      printed_page_min=18, printed_page_max=18)
        check_matches("An exclusion applies even outside the selected page range",
                      {only_b}, include_book_id=b, exclude_book_id=a, pdf_page=20)
        first = search(include_book_id=b, exclude_book_id=a, page_size=1)
        second = search(include_book_id=b, exclude_book_id=a, page_size=1, page=2)
        check(first["total"] == second["total"] == 2 and
              {first["items"][0]["id"], second["items"][0]["id"]} == {only_b, bc},
              "Book filtering precedes counting and pagination")

        # Raw provenance must not be published after an excerpt is removed.
        with connections["lexicon"].cursor() as cur:
            cur.execute("DELETE FROM lexeme_pages WHERE lexeme_id=%s", [only_a])
        check_matches("Exclusion retains entries without confirmed occurrences",
                      {only_a, unlinked}, exclude_book_id=books)
        check_matches("Not from a book includes both unconfirmed history and absent history",
                      {only_a, unlinked}, not_from_book="include")
        rows = search(not_from_book="include")["items"]
        check({r["id"]: r["reference_status"] for r in rows}
              == {only_a: "unconfirmed", unlinked: "none"},
              "Search distinguishes source history without exposing private evidence")
        check_matches("Virtual book exclusion keeps entries with any confirmed reference",
                      {only_b, ab, bc, only_c}, not_from_book="exclude")
        check_matches("Virtual book combines with global status",
                      {only_a}, not_from_book="include", reference_status="unconfirmed")
        check_matches("Virtual union and subtraction use separate real books",
                      {only_a, unlinked, only_b, bc}, not_from_book="include",
                      include_book_id=b, exclude_book_id=a)
        check_matches("Virtual set cannot intersect a real book", set(),
                      include_book_id=b, not_from_book="include", book_match="all")
        check_matches("Virtual set counts as one for exactly-one matching",
                      {only_a, unlinked, only_b, ab, only_c}, include_book_id=[b,c],
                      not_from_book="include", book_match="one")
        check_matches("The virtual set cannot satisfy a page range", set(),
                      not_from_book="include", pdf_page=10)
        check_matches("Virtual union leaves the page range scoped to its real book",
                      {only_b, ab}, not_from_book="include", include_book_id=b, pdf_page=20)
        check_matches("Raw provenance is not a confirmed book occurrence",
                      {ab}, include_book_id=a)
        check_matches("No recorded book source excludes raw provenance",
                      {unlinked}, reference_status="none", exclude_book_id=books)
        check_matches("Unconfirmed source includes only entries with raw provenance",
                      {only_a}, reference_status="unconfirmed", exclude_book_id=books)
        check_matches("Confirmed source status precedes pagination",
                      {only_b, ab, bc, only_c}, reference_status="confirmed")

        with connections["lexicon"].cursor() as cur:
            cur.execute("""INSERT INTO book_reference_no_hits
                SELECT id,lemma,pos,entry_type,(SELECT COUNT(*) FROM pages) FROM lexemes WHERE id=%s""", [only_a])
            cur.execute("""INSERT INTO book_reference_review(lexeme_id,page_id,surface,snapshot,passages,reason,priority)
                VALUES(%s,%s,'тест','test','[]','test',0)""",[only_b,pages[(a,10)]])
        check_matches("Pending reference filter includes partially referenced entries",
                      {only_b},reference_status="pending")
        check_matches("Last full scan distinguishes entries without any OCR hit",
                      {only_a},reference_status="no_hits")
        check_matches("Strict subtraction excludes pending references in the selected book",
                      {bc},include_book_id=b,exclude_book_id=a,exclude_pending="1")
        detail = anonymous.get(f"/api/lexemes/{only_a}").json()
        check(detail["source_page_count"] == 0 and detail["reference_page_count"] == 0,
              "Entry detail does not expose unconfirmed provenance")
        # Exercise the same public endpoints with a lexical occurrence only.
        with connections["lexicon"].cursor() as cur:
            cur.execute("UPDATE pages SET markdown=(SELECT lemma FROM lexemes WHERE id=%s) WHERE id=%s",
                        [only_a,pages[(a,10)]])
            cur.execute("""INSERT INTO _rx_book_attestations
                SELECT l.id,p.id,p.book_id,l.lemma,l.pos,l.entry_type,l.lemma,p.markdown,0,l.lemma,'headword'
                FROM lexemes l JOIN pages p ON p.id=%s WHERE l.id=%s""",[pages[(a,10)],only_a])
        match = anonymous.get(f"/api/lexemes/{only_a}/reference-pages").json()["items"][0]
        check(match["matched_forms"] == detail["lemma"] and not match["occurrence_count"],
              "Membership-only references display the matched form separately from examples")
        check_matches("Independent occurrence counts before meaning review",
                      {only_a, ab}, include_book_id=a)
        check_matches("Independent occurrence is not a verified example",
                      {ab}, include_book_id=a, book_basis="verified")
        check_matches("Independent occurrence leaves the all-books exclusion",
                      {unlinked}, exclude_book_id=books)
        check_matches("Not from a book agrees with the all-books exclusion",
                      {unlinked}, not_from_book="include")
        check_matches("Independent occurrence supersedes a stale no-hit flag",
                      set(), reference_status="no_hits")
        pages_data = anonymous.get(f"/api/lexemes/{only_a}/reference-pages").json()
        check(pages_data["total"] == 1 and pages_data["items"][0]["occurrence_count"] == 0,
              "Independent occurrence is browsable without a published example")
        # Independently establish a valid source witness without inventing a
        # contextual example, using a synthetic glossary entry.
        from lexicon_core import book_refs
        with connections["lexicon"].cursor() as cur:
            cur.execute("SELECT id,lemma,pos,entry_type FROM lexemes WHERE id=%s", [only_a])
            word = dict(zip(("id","lemma","pos","entry_type"),cur.fetchone()))
            witness = word["lemma"] + " — fixture"
            page = pages[(a,10)]
            cur.execute("UPDATE pages SET markdown=%s WHERE id=%s",[witness,page])
            item = {"word":word,"meanings":[],"page":witness,
                    "link":{"lexeme_id":only_a,"page_id":page,"surface":word["lemma"]}}
            row = book_refs.check_row(item,{"decision":"present","confidence":"high",
                       "excerpt":witness,"reason":"Synthetic glossary witness"},"fixture")
            cur.execute("INSERT INTO lexeme_book_checks VALUES("+",".join(["%s"]*13)+")",row)
        check_matches("A confirmed membership witness restores book filtering",
                      {only_a, ab}, include_book_id=a)
        check_matches("Contextual-only filtering excludes a glossary witness",
                      {ab}, include_book_id=a, book_basis="verified")
        check_matches("A new glossary confirmation leaves the virtual set immediately",
                      {unlinked}, not_from_book="include")
        check_matches("The virtual set does not misclassify confirmed glossary references",
                      {unlinked}, not_from_book="include", book_basis="verified")
        check_matches("Contextual exclusion still permits confirmed glossary references",
                      {only_a}, exclude_book_id=books, book_basis="verified", not_from_book="exclude")
        check_matches("A glossary witness counts as a confirmed book reference",
                      {only_a, only_b, ab, bc, only_c}, reference_status="confirmed")
        check_matches("Confirmed glossary entry leaves the unconfirmed source category",
                      set(), reference_status="unconfirmed")

        detail = anonymous.get(f"/api/lexemes/{only_a}").json()
        check(detail["source_page_count"] == 0 and detail["reference_page_count"] == 1
              and detail["book_references"][0]["book_id"] == a,
              "Entry detail exposes confirmed membership without mislabelling evidence")
        pages_data = anonymous.get(f"/api/lexemes/{only_a}/reference-pages").json()
        check(pages_data["total"] == 1 and pages_data["items"][0]["occurrence_count"] == 0,
              "A confirmed reference is browsable without a contextual example")

        # A reviewed place use is discoverable without a global name label.
        with connections["lexicon"].cursor() as cur:
            cur.execute("INSERT INTO senses(lexeme_id,meaning) VALUES(%s,'Fixture City')",[only_a])
            item["meanings"] = [{"id":cur.lastrowid,"meaning":"Fixture City","description":""}]
            row = book_refs.check_row(item,{"decision":"present","confidence":"high",
                       "excerpt":witness,"reason":"Reviewed use"},"reviewed-place")
            cur.execute("INSERT INTO lexeme_book_checks VALUES("+",".join(["%s"]*13)+")",row)
        check_matches("Reviewed place use appears in geography and its own book",
                      {only_a},identity="geography",include_book_id=a)
        check_matches("Excluding all books removes reviewed places",
                      set(),identity="geography",exclude_book_id=books)
        with connections["lexicon"].cursor() as cur:
            cur.execute("UPDATE pages SET markdown='Different source' WHERE id=%s",[page])
        check_matches("A stale place citation cannot confer a name label",
                      set(),identity="geography")

        with connections["lexicon"].cursor() as cur:
            cur.execute("UPDATE lexemes SET human_status='unreviewed' WHERE id=%s",[unlinked])
            cur.execute("""INSERT INTO _rx_usage_labels
                SELECT l.id,l.lemma,l.pos,l.entry_type,'title','[]',p.id,p.markdown,
                       'fixture','fixture','test','[]','guard'
                FROM lexemes l JOIN pages p ON p.id=%s WHERE l.id=%s""",
                [pages[(a,10)],unlinked])
        check_matches("A title stays out of default vocabulary after all exclusions",
                      {only_a},exclude_book_id=books)
        check_matches("Titles remain inspectable in their own filter",
                      {unlinked},identity="title",exclude_book_id=books)
        check_matches("The set-aside filter includes titles", {unlinked},identity="aside")
        for filters in (
            {"not_from_book": "invalid"},
            {"book_basis": "invalid"},
            {"reference_status": "invalid"},
            {"include_book_id": [a, b], "pdf_page": 10},
            {"include_book_id": [a, b], "page_book_id": c, "pdf_page": 10},
            {"include_book_id": b, "exclude_book_id": b},
            {"include_book_id": 2**63},
            {"book_match": "invalid"},
        ):
            check(anonymous.get("/api/lexemes", filters).status_code == 400,
                  f"Invalid or ambiguous book filters return 400 ({', '.join(filters)})")
        transaction.set_rollback(True, using="lexicon")


def check_public_search(anonymous, queries, connections) -> None:
    from django.db import transaction
    from django.http import QueryDict
    from lexicon_core import book_refs, lexical

    current = queries.search(QueryDict(""))
    with transaction.atomic(using="lexicon"), connections["lexicon"].cursor() as cursor:
        ids = []
        for spelling in ("тестсловоформа", "тесторигинал"):
            cursor.execute("INSERT INTO lexemes(lemma,pos) VALUES(%s,'NOUN')", [spelling])
            ids.append(cursor.lastrowid)
        lexical.link(connections["lexicon"].connection, *ids, "spelling", "smoke")
        canonical = anonymous.get("/api/lexemes", {"q":"тестсловоформа"}).json()["items"]
        check([w["id"] for w in canonical] == ids[1:], "Original spelling finds the canonical word")
        linked = anonymous.get("/api/lexemes", {"identity":"linked", "q":"тестсловоформа"}).json()["items"]
        check(linked[0]["id"] == ids[0], "Grouped filter preserves the original entry")
        detail = anonymous.get(f"/api/lexemes/{ids[0]}").json()
        check(detail["lexical_links"][0]["id"] == ids[1], "Original word still links to the canonical entry")
        partner = current["items"][0]["id"]
        cursor.execute("""INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,relation_type,explanation,notes)
           VALUES(%s,%s,'paronym','Original contrast','Private note')""", [ids[0],partner])
        rid = cursor.lastrowid
        cursor.execute("INSERT INTO word_families(family_key,label) VALUES('тесталиас','Тест')")
        cursor.execute("INSERT INTO family_members(family_id,lexeme_id) VALUES(%s,%s)", [cursor.lastrowid,ids[0]])
        standard = anonymous.get(f"/api/lexemes/{ids[1]}").json()
        rel = standard["relations"][0]
        check(rel["id"] == rid and rel["via_spelling"]["id"] == ids[0] and
              rel["explanation"] == "Original contrast" and not rel["notes"] and
              standard["families"][0]["via_spelling"]["id"] == ids[0],
              "Canonical spelling preserves a variant's paronym and family without exposing private notes")
        for lemma, kind in (("тестгород", "geography"), ("тестимя", "person"), ("тестмагазин", "organization")):
            cursor.execute("INSERT INTO lexemes(lemma,pos) VALUES(%s,'NOUN')", [lemma])
            wid = cursor.lastrowid
            cursor.execute("INSERT INTO lexeme_names VALUES(%s,%s,'NOUN','word',%s,'fixture','test')", [wid,lemma,kind])
            visible = anonymous.get("/api/lexemes", {"q":lemma}).json()["items"]
            check(any(item["id"] == wid for item in visible) == (kind == "geography"), f"Name visibility for {kind}")
            named = anonymous.get("/api/lexemes", {"q":lemma,"identity":kind}).json()["items"]
            check(named[0]["identity_kind"] == kind and named[0]["stressed_lemma"][0].isupper(), f"Name filter and capitalization for {kind}")
        cursor.execute("INSERT INTO lexemes(lemma,pos) VALUES('тесткомпонент','NOUN')")
        lexical.link(connections["lexicon"].connection, cursor.lastrowid, None, "component", "smoke")
        # Of the six temporary entries, only the canonical spelling and place
        # belong in vocabulary. Check this before the transaction rolls back.
        check(
            anonymous.get("/api/lexemes").json()["total"] == current["total"] + 2,
            "Default count accounts for names, spelling aliases and dependent forms",
        )
        transaction.set_rollback(True, using="lexicon")
    all_words = queries.search(QueryDict("status=all&identity=all"), allow_review=True)
    with connections["lexicon"].cursor() as cursor:
        cursor.execute("SELECT id FROM lexemes WHERE human_status!='hidden'")
        all_ids = {row[0] for row in cursor.fetchall()}
    check(all_words["total"] == len(all_ids), "Full search includes all entries")

    hidden_id = (
        max([r["id"] for r in queries.legacy_rows("SELECT id FROM lexemes")], default=0)
        + 100000
    )
    check(
        anonymous.get(f"/api/lexemes/{hidden_id}").status_code == 404,
        "Hidden entry inaccessible anonymously",
    )
    check(
        anonymous.get(f"/api/lexemes/{hidden_id}/references").status_code == 404,
        "Hidden entry references inaccessible anonymously",
    )

    search_response = anonymous.get("/api/lexemes?q=read")
    check(search_response.status_code == 200, "English search succeeds")
    check(search_response.json()["total"] > 0, "English search returns matches")
    public = anonymous.get("/api/lexemes").json()
    default_items = public["items"]
    check(
        all(item["human_status"] != "hidden" for item in default_items),
        "Hidden entries excluded from default search",
    )

    # Compute the expected vocabulary independently of the search pipeline.
    # A grouped spelling remains visible if its target is outside the selection.
    db = connections["lexicon"].connection
    vocabulary = all_ids - book_refs.set_aside(db)
    dependent = lexical.dependent_only(db)
    grouped = {
        source for source, (target, role) in lexical.active(db).items()
        if source in dependent or (role in {"spelling", "duplicate"} and target in vocabulary)
    }
    expected = sorted(vocabulary - grouped)
    check(
        public["total"] == current["total"] == len(expected),
        f"Default search reflects current vocabulary (expected {len(expected)}, "
        f"API {public['total']}, query {current['total']})",
    )
    check(
        [item["id"] for item in default_items]
        == [item["id"] for item in current["items"]]
        == expected[:current["page_size"]],
        "Default search returns the first vocabulary page in lexeme-ID order",
    )
    for search_term in ("read", "write", "book", "читать", "замок"):
        params = QueryDict("", mutable=True)
        params["q"] = search_term
        first = queries.search(params)
        second = queries.search(params)
        check(first == second, f"Search ranking deterministic for {search_term!r}")
        check(
            first["total"] >= len(first["items"]),
            f"Search paging total valid for {search_term!r}",
        )
        check(
            all(item["human_status"] != "hidden" for item in first["items"]),
            f"Search excludes hidden entries for {search_term!r}",
        )

    # Historical parity requires the identical original v3 corpus, including
    # senses and review decisions. The live 1,710-row dictionary is mutable.
    # Keep the fixture as an explicit opt-in regression for a known v3 snapshot.
    if os.environ.get("RUSLEX_TEST_V3_PARITY") != "1":
        print("SKIP historical v3 fixture parity (opt-in only on original v3 snapshot)")
        return

    fixtures = json.loads(
        (PROJECT_ROOT / "tests" / "v3_search_fixtures.json").read_text()
    )
    for query, expected in fixtures.items():
        params = QueryDict("", mutable=True)
        params["q"] = query
        result = queries.search(params)
        actual_ids = [entry["id"] for entry in result["items"][:15]]
        check(
            result["total"] == expected["total"] and actual_ids == expected["ids"],
            f"original v3 parity {query!r}: actual total={result['total']}, "
            f"ids={actual_ids}; expected total={expected['total']}, "
            f"ids={expected['ids']}",
        )


def check_dictionary_inflections(anonymous, connections) -> None:
    """Test missing paradigms independently of the existing dictionary."""
    from django.db import transaction
    from dictionary.inflections import known_lemmas

    cases = [
        ("дать", "VERB", ["дай"]),
        ("давать", "VERB", ["давай", "ДАВА́Й"]),
        ("кошка", "NOUN", ["кошек", "кóшек"]),
    ]
    check(
        ("много", "NUMR") not in known_lemmas("многу")
        and ("мало", "NUMR") not in known_lemmas("малу")
        and ("книга", "NOUN") in known_lemmas("книг"),
        "Live morphology respects the same form exclusions as saved paradigms",
    )
    check(("дать", "VERB") not in known_lemmas("давай"), "No aspect expansion")
    check(not known_lemmas("даваи"), "No guessed paradigm for a misspelling")
    with transaction.atomic(using="lexicon"):
        with connections["lexicon"].cursor() as cur:
            for lemma, pos, forms in cases:
                cur.execute(
                    "SELECT id FROM lexemes WHERE lemma=%s AND pos=%s", [lemma, pos]
                )
                if not cur.fetchone():
                    cur.execute(
                        "SELECT 1 FROM _rx_deleted WHERE lemma=%s AND pos=%s",
                        [lemma, pos],
                    )
                    if cur.fetchone():
                        continue
                    cur.execute(
                        "INSERT INTO lexemes(lemma,pos) VALUES(%s,%s)", [lemma, pos]
                    )
                for query in forms:
                    rows = anonymous.get("/api/lexemes", {"q": query}).json()["items"]
                    check(
                        lemma in [row["lemma"] for row in rows],
                        f"{query} finds {lemma}",
                    )
                    if lemma == "кошка":
                        filtered = anonymous.get(
                            "/api/lexemes", {"q": query, "pos": "VERB"}
                        ).json()
                        check(
                            not any(row["lemma"] == lemma for row in filtered["items"]),
                            "Morphology preserves filters",
                        )
        transaction.set_rollback(True, using="lexicon")


def check_word_forms(anonymous, connections) -> None:
    """Verify morphology form search and entry detail on a migrated snapshot."""
    from urllib.parse import quote

    with connections["lexicon"].cursor() as cursor:
        cursor.execute("SELECT 1 FROM sqlite_master WHERE name='lexeme_forms'")
        if cursor.fetchone() is None:
            print("SKIP morphological forms tests: schema not installed in snapshot")
            return
        cursor.execute("""SELECT f.lexeme_id,f.form,f.form_key
               FROM lexeme_forms f JOIN lexemes l ON l.id=f.lexeme_id
               WHERE l.human_status!='hidden' AND f.form_key!=lower(l.lemma)
               ORDER BY length(f.form_key) DESC,f.lexeme_id LIMIT 1""")
        row = cursor.fetchone()
    if row is None:
        print("SKIP morphology search test: no inflected forms in snapshot")
        return
    lexeme_id, form, _ = row
    entry = anonymous.get(f"/api/lexemes/{lexeme_id}")
    check(
        entry.status_code == 200
        and any(candidate["form"] == form for candidate in entry.json()["word_forms"]),
        "Inflected forms are visible in dictionary entry",
    )
    response = anonymous.get("/api/lexemes?identity=all&q=" + quote(form))
    ids = [item["id"] for item in response.json()["items"]]
    check(
        response.status_code == 200 and lexeme_id in ids,
        "Search by inflected form finds its dictionary lemma",
    )


def check_query_console(anonymous, reviewer, editor, connections) -> None:
    from django.contrib.auth.models import Group, User
    from django.test import Client

    for client, label in (
        (anonymous, "Anonymous"),
        (reviewer, "Reviewer"),
        (editor, "Editor"),
    ):
        check(
            client.get("/api/query-console").status_code == 403,
            f"{label} cannot see query schema without query permission",
        )
        check(
            not client.get("/api/auth/me").json()["can_query"],
            f"{label} has no implicit query permission",
        )
        denied = json_request(client, "POST", "/api/query-console", {"sql": "SELECT 1"})
        check(
            denied.status_code == 403,
            f"{label} cannot execute SQL without query permission",
        )
    user = User.objects.create_user("query_user", password="StrongPassword!49")
    user.groups.add(Group.objects.get(name="Query user"))
    client = Client(enforce_csrf_checks=True)
    client.force_login(user)
    handshake = client.get("/api/auth/me").json()
    check(
        handshake["can_query"]
        and not handshake["can_edit"]
        and not handshake["can_review"],
        "Query permission is independent from editing and reviewing",
    )
    schema = client.get("/api/query-console")
    check(
        schema.status_code == 200 and schema["Cache-Control"] == "no-store",
        "Query schema is private and available to query users",
    )
    table_names = [row["name"] for row in schema.json()["tables"]]
    check(
        "lexemes" in table_names and "auth_user" not in table_names,
        "Query schema exposes only the lexicon database",
    )
    missing_csrf = client.post(
        "/api/query-console",
        data=json.dumps({"sql": "SELECT 1"}),
        content_type="application/json",
    )
    check(missing_csrf.status_code == 403, "SQL execution retains CSRF protection")
    result = json_request(
        client,
        "POST",
        "/api/query-console",
        {
            "sql": "SELECT lemma AS word, id AS word_id FROM lexemes ORDER BY id LIMIT 2",
            "limit": 100,
        },
    )
    check(
        result.status_code == 200
        and result["Cache-Control"] == "no-store"
        and result.json()["row_count"] == 2,
        "Query user receives structured columns, rows and timing",
    )
    preset = schema.json()["examples"][0]["sql"]
    check(
        json_request(client, "POST", "/api/query-console", {"sql": preset}).status_code
        == 200,
        "Saved paronym-pair query runs against the actual lexicon schema",
    )
    for preset in schema.json()["examples"][1:]:
        check(
            json_request(
                client, "POST", "/api/query-console", {"sql": preset["sql"]}
            ).status_code
            == 200,
            "Paronym statistics/proposal presets run through the restricted SQL API",
        )
    with connections["lexicon"].cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM lexemes")
        before = cursor.fetchone()[0]
    for sql in (
        "DELETE FROM lexemes",
        "PRAGMA query_only=OFF",
        "ATTACH DATABASE ':memory:' AS other",
        "SELECT * FROM auth_user",
        "SELECT 1; SELECT 2",
    ):
        check(
            json_request(client, "POST", "/api/query-console", {"sql": sql}).status_code
            == 400,
            "Query API rejects writes, attachments and out-of-scope SQL",
        )
    with connections["lexicon"].cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM lexemes")
        check(
            cursor.fetchone()[0] == before,
            "Rejected SQL leaves dictionary data unchanged",
        )
    check(
        json_request(
            client, "POST", "/api/query-console", {"sql": "SELECT 1", "limit": True}
        ).status_code
        == 400,
        "Query API rejects malformed row limits",
    )
    check(
        json_request(client, "POST", "/api/query-console", []).status_code == 400,
        "Query API rejects non-object bodies",
    )
    user.groups.clear()
    check(
        client.get("/api/query-console").status_code == 403,
        "Revoking query permission immediately blocks schema access",
    )
    check(
        json_request(
            client, "POST", "/api/query-console", {"sql": "SELECT 1"}
        ).status_code
        == 403,
        "Revoking query permission immediately blocks execution",
    )
    staff_user = User.objects.create_user(
        "query_staff", password="StrongPassword!49", is_staff=True
    )
    client.force_login(staff_user)
    check(
        client.get("/api/query-console").status_code == 403,
        "Staff status alone does not grant query access",
    )
    superuser = User.objects.create_superuser(
        "query_admin", password="StrongPassword!49"
    )
    client.force_login(superuser)
    check(
        client.get("/api/query-console").status_code == 200,
        "Active superusers retain standard Django permission access",
    )


def check_ai_second_pass(anonymous, reviewer, editor, connections):
    from django.conf import settings
    from lexicon_core import exception_review as second_pass

    conn = connections["lexicon"]
    rows = []
    with conn.cursor() as cur:
        cur.execute("INSERT INTO books(title,edition) VALUES('AI second-pass smoke fixture','')")
        book_id = cur.lastrowid
        cur.execute("""INSERT INTO pages(book_id,pdf_page,printed_page,markdown,source)
                    VALUES(%s,1,1,'Тестовая страница для повторной проверки.','smoke')""", [book_id])
        page_id = cur.lastrowid
        for lemma in ("тестсовет", "тестизменение", "тестсомнение"):
            cur.execute("INSERT INTO lexemes(lemma,pos) VALUES(%s,'NOUN')", [lemma])
            word_id = cur.lastrowid
            rows.append(word_id)
            cur.execute("INSERT INTO senses(lexeme_id,meaning) VALUES(%s,'test sense')", [word_id])
            cur.execute(
                "INSERT INTO lexeme_pages(lexeme_id,page_id,surface,context,count) VALUES(%s,%s,%s,%s,1)",
                [word_id, page_id, lemma, "Тестовая строка со словом " + lemma],
            )

    conn.ensure_connection()
    records = []
    for word_id in rows:
        record = second_pass.item(conn.connection, "lexemes", word_id)
        vote = {
            "id": word_id, "action": "abstain" if word_id == rows[-1] else "keep",
            "choice": None, "confidence": "low" if word_id == rows[-1] else "high",
            "reason": "Synthetic second opinion for this smoke test",
        }
        records.append({
            **vote, "label": record["label"], "revision": record["revision"],
            "model": "fixture/model", "eligible": second_pass.can_apply("lexemes", record, vote),
        })
    output = settings.DATA_DIR / "processing-status" / "ai-reviews" / "smoke.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({
        "name": "smoke", "version": second_pass.VERSION, "category": "lexemes",
        "model": "fixture/model", "rows": records,
    }), encoding="utf-8")
    url = "/api/review/ai/smoke"
    check(anonymous.get(url).status_code == reviewer.get(url).status_code == 403,
          "Only Editors can open AI review reports")
    report = editor.get(url).json()
    check([row["eligible"] for row in report["rows"]] == [True, True, False],
          "AI abstention remains in the human queue")
    with conn.cursor() as cur:
        cur.execute("UPDATE senses SET meaning='human correction' WHERE lexeme_id=%s", [rows[1]])
    revision = report["revision"]
    response = json_request(editor, "post", url, {"ids": [rows[-1]], "revision": revision})
    check(response.status_code == 400, "An abstention cannot be batch applied")
    response = json_request(editor, "post", url, {"ids": rows[:2], "revision": revision})
    result = response.json()
    check(response.status_code == 200 and result["applied"] == rows[:1]
          and [value["id"] for value in result["skipped"]] == rows[1:2],
          "AI bulk approval saves current evidence and skips a human edit")
    with conn.cursor() as cur:
        for word_id, expected in zip(rows, ("kept", "unreviewed", "unreviewed")):
            cur.execute("SELECT human_status FROM lexemes WHERE id=%s", [word_id])
            check(cur.fetchone()[0] == expected, "AI apply preserves unresolved items")
            cur.execute("DELETE FROM lexeme_pages WHERE lexeme_id=%s", [word_id])
            cur.execute("DELETE FROM senses WHERE lexeme_id=%s", [word_id])
            cur.execute("DELETE FROM lexemes WHERE id=%s", [word_id])
        cur.execute("DELETE FROM pages WHERE id=%s", [page_id])
        cur.execute("DELETE FROM books WHERE id=%s", [book_id])


def check_permissions(anonymous, reviewer, editor) -> None:
    check(
        json_request(anonymous, "patch", "/api/lexemes/1", {"notes": "bad"}).status_code
        == 403,
        "Anonymous editing rejected",
    )
    missing_csrf = editor.patch(
        "/api/lexemes/1",
        data=json.dumps({"notes": "must not save"}),
        content_type="application/json",
    )
    check(missing_csrf.status_code == 403, "Editing requires a CSRF token")
    check(
        json_request(
            anonymous,
            "post",
            "/api/auth/signup",
            {
                "username": "guest1",
                "email": "g@example.org",
                "password": "StrongPassword!49",
            },
        ).status_code
        == 403,
        "Registration defaults disabled",
    )
    check(
        json_request(reviewer, "patch", "/api/lexemes/1", {"notes": "no"}).status_code
        == 403,
        "Reviewer cannot edit notes",
    )
    check(
        json_request(
            reviewer, "patch", "/api/lexemes/1", {"human_status": "followup"}
        ).status_code
        == 200,
        "Reviewer can update review status",
    )

    check(
        json_request(
            editor, "patch", "/api/lexemes/1", {"notes": "smoke test"}
        ).status_code
        == 200,
        "Editor can edit entry",
    )
    public_entry = anonymous.get("/api/lexemes/1")
    check(
        public_entry.status_code == 200
        and public_entry.json()["notes"] == "smoke test",
        "Entry notes are visible to anonymous readers",
    )


def check_bad_input(editor) -> None:
    invalid_json = editor.patch(
        "/api/lexemes/1",
        data='{"notes":',
        content_type="application/json",
        **csrf_headers(editor),
    )
    check(invalid_json.status_code == 400, "Malformed dictionary JSON returns 400")

    invalid_shape = editor.patch(
        "/api/lexemes/1",
        data="[1, 2]",
        content_type="application/json",
        **csrf_headers(editor),
    )
    check(invalid_shape.status_code == 400, "Dictionary payload must be an object")
    check(
        json_request(editor, "patch", "/api/lexemes/1", {"unknown": True}).status_code
        == 400,
        "Unknown entry fields rejected",
    )
    check(
        json_request(
            editor, "patch", "/api/lexemes/1", {"human_status": []}
        ).status_code
        == 400,
        "Malformed review status rejected",
    )


def check_existing_tag_reuse(anonymous, editor, connections) -> None:
    with connections["lexicon"].cursor() as cursor:
        cursor.execute(
            "SELECT id FROM senses WHERE lexeme_id=1 AND active=1 ORDER BY id LIMIT 1"
        )
        sense_id = cursor.fetchone()[0]
        cursor.execute(
            """SELECT t.id, t.name, t.category FROM tags t
               WHERE NOT EXISTS (
                   SELECT 1 FROM sense_tags st
                   WHERE st.sense_id=%s AND st.tag_id=t.id
               ) ORDER BY t.id LIMIT 1""",
            [sense_id],
        )
        tag_id, name, category = cursor.fetchone()

    attached = json_request(
        editor,
        "post",
        f"/api/lexemes/1/senses/{sense_id}/tags",
        {"name": name, "category": category},
    )
    check(
        attached.status_code == 201 and attached.json()["id"] == tag_id,
        "Adding an existing tag reuses its dictionary ID",
    )
    check(
        any(
            tag["id"] == tag_id
            for sense in anonymous.get("/api/lexemes/1").json()["senses"]
            for tag in sense["tags"]
        ),
        "Existing tag visible on the updated sense",
    )


def check_editing_workflow(anonymous, editor) -> None:
    """Exercise important editor operations without touching production data."""
    first = json_request(
        editor, "post", "/api/lexemes", {"lemma": "тестоваялексема", "pos": "NOUN"}
    )
    second = json_request(
        editor, "post", "/api/lexemes", {"lemma": "тестоваяединица", "pos": "NOUN"}
    )
    check(
        first.status_code == 201 and second.status_code == 201,
        "Create two isolated test entries",
    )
    first_id, second_id = first.json()["id"], second.json()["id"]

    first_sense = json_request(
        editor,
        "post",
        f"/api/lexemes/{first_id}/senses",
        {"meaning": "first sense", "description": "for testing"},
    )
    second_sense = json_request(
        editor,
        "post",
        f"/api/lexemes/{second_id}/senses",
        {"meaning": "second sense"},
    )
    check(
        first_sense.status_code == 201 and second_sense.status_code == 201,
        "Create senses beneath their own entries",
    )
    first_sid, second_sid = first_sense.json()["id"], second_sense.json()["id"]

    example_path = f"/api/lexemes/{first_id}/senses/{first_sid}/examples"
    pattern_path = f"/api/lexemes/{first_id}/senses/{first_sid}/patterns"
    example = json_request(
        editor,
        "post",
        example_path,
        {"russian": "Пример.", "english": "Example."},
    )
    pattern = json_request(
        editor,
        "post",
        pattern_path,
        {"pattern": "что + падеж"},
    )
    check(
        example.status_code == 201 and pattern.status_code == 201,
        "Create sense-specific examples and patterns",
    )
    wrong_parent = json_request(
        editor,
        "post",
        f"/api/lexemes/{first_id}/senses/{second_sid}/examples",
        {"russian": "Wrong parent", "english": "Invalid"},
    )
    check(wrong_parent.status_code == 404, "Child records cannot cross entries")

    activation_path = (
        f"/api/lexemes/{first_id}/records/examples/{example.json()['id']}/active"
    )
    invalid_activation = json_request(editor, "patch", activation_path, {"active": 1})
    check(invalid_activation.status_code == 400, "Activation requires a JSON boolean")
    disabled = json_request(editor, "patch", activation_path, {"active": False})
    check(
        disabled.status_code == 200 and disabled.json()["active"] == 0,
        "Sense example activation remains functional",
    )

    link_path = f"/api/lexemes/{first_id}/external-links"
    rejected_link = json_request(
        editor,
        "post",
        link_path,
        {"label": "unsafe", "url": "https://user@example.org"},
    )
    check(rejected_link.status_code == 400, "Credential-bearing external URLs rejected")
    added_link = json_request(
        editor,
        "post",
        link_path,
        {"label": "Reference", "url": "https://example.org/word"},
    )
    check(added_link.status_code == 201, "External reference links work")

    relation = json_request(
        editor,
        "post",
        f"/api/lexemes/{first_id}/relations",
        {
            "target_lexeme_id": second_id,
            "relation_type": "derivation",
            "source_sense_id": first_sid,
            "target_sense_id": second_sid,
            "notes": "editor-only explanation",
        },
    )
    check(relation.status_code == 201, "Create a sense-scoped derivation")
    reverse = json_request(
        editor,
        "post",
        f"/api/lexemes/{second_id}/relations",
        {
            "target_lexeme_id": first_id,
            "relation_type": "derivation",
            "source_sense_id": None,
            "target_sense_id": None,
            "notes": "",
        },
    )
    check(reverse.status_code == 400, "Reject a circular derivation across meaning scopes")
    relation_id = relation.json()["id"]

    public_relations = anonymous.get(f"/api/lexemes/{first_id}").json()["relations"]
    editor_relations = editor.get(f"/api/lexemes/{first_id}").json()["relations"]
    public_note = next(
        item["notes"] for item in public_relations if item["id"] == relation_id
    )
    private_note = next(
        item["notes"] for item in editor_relations if item["id"] == relation_id
    )
    check(
        public_note == "" and private_note == "editor-only explanation",
        "Relation notes remain private while entry notes are public",
    )

    updated = json_request(
        editor,
        "put",
        f"/api/lexemes/{second_id}/relations/{relation_id}",
        {
            "target_lexeme_id": first_id,
            "relation_type": "derivation",
            "source_sense_id": second_sid,
            "target_sense_id": first_sid,
            "notes": "updated editor-only explanation",
        },
    )
    relation_data = updated.json() if updated.status_code == 200 else {}
    check(
        updated.status_code == 200
        and relation_data["source_lexeme_id"] == first_id
        and relation_data["target_lexeme_id"] == second_id
        and relation_data["source_sense_id"] == first_sid
        and relation_data["target_sense_id"] == second_sid,
        "Editing an incoming derivation preserves direction and sense links",
    )


def check_pronunciation(anonymous, reviewer, editor, connections) -> None:
    """Exercise the new API on a migrated, disposable dictionary."""
    with connections["lexicon"].cursor() as cursor:
        cursor.execute("SELECT 1 FROM sqlite_master WHERE name='lexeme_pronunciations'")
        if cursor.fetchone() is None:
            print("SKIP pronunciation API tests: source snapshot has no stress schema")
            return

    first = json_request(
        editor,
        "post",
        "/api/lexemes",
        {
            "lemma": "пробаслово",
            "pos": "NOUN",
        },
    )
    check(first.status_code == 201, "Create isolated pronunciation test entry")
    word_id = first.json()["id"]
    sense = json_request(
        editor,
        "post",
        f"/api/lexemes/{word_id}/senses",
        {
            "meaning": "temporary pronunciation test",
        },
    )
    check(sense.status_code == 201, "Create pronunciation test sense")
    sid = sense.json()["id"]
    url = f"/api/lexemes/{word_id}/pronunciations"
    payload = {"stressed": "про́баслово", "is_primary": True, "sense_ids": [sid]}
    denied = json_request(reviewer, "post", url, payload)
    check(denied.status_code == 403, "Reviewers cannot modify pronunciation")
    denied = json_request(anonymous, "post", url, payload)
    check(denied.status_code == 403, "Anonymous pronunciation editing denied")
    bad = json_request(
        editor,
        "post",
        url,
        {
            "stressed": "друго́еслово",
            "is_primary": True,
        },
    )
    check(bad.status_code == 400, "Pronunciation cannot change lexical identity")
    added = json_request(editor, "post", url, payload)
    check(added.status_code == 201, "Editor can add stressed headword")
    reading_id = added.json()["id"]
    detail = anonymous.get(f"/api/lexemes/{word_id}").json()
    check(
        detail["stressed_lemma"] == "про́баслово",
        "Public entry displays selected stressed reading",
    )
    check(
        detail["pronunciations"][0]["sense_ids"] == [sid],
        "Reading is attached to the correct sense",
    )
    updated = json_request(
        editor,
        "put",
        f"{url}/{reading_id}",
        {
            "stressed": "проба́слово",
            "is_primary": True,
            "sense_ids": [],
        },
    )
    check(updated.status_code == 200, "Editor can correct stress")
    check(
        anonymous.get(f"/api/lexemes/{word_id}").json()["stressed_lemma"]
        == "проба́слово",
        "Corrected pronunciation is shown",
    )
    deleted = json_request(editor, "delete", f"{url}/{reading_id}", {})
    check(deleted.status_code == 200, "Editor can remove pronunciation")
    check(
        anonymous.get(f"/api/lexemes/{word_id}").json()["stressed_lemma"]
        == "пробаслово",
        "No reading falls back to original lemma",
    )


def check_pronunciation_review_jump(anonymous, reviewer, editor, connections) -> None:
    """Navigate by exact headword or ID without editing the queue."""
    with connections["lexicon"].cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM sqlite_master WHERE name='pronunciation_review_queue'"
        )
        if cursor.fetchone() is None:
            print("SKIP pronunciation jump API: optional queue schema not installed")
            return

    created = json_request(
        editor,
        "post",
        "/api/lexemes",
        {
            "lemma": "пробапереход",
            "pos": "NOUN",
            "entry_type": "word",
        },
    )
    check(created.status_code == 201, "Create disposable pronunciation jump target")
    word_id = created.json()["id"]
    route = "/api/pronunciation-review/next"
    check(
        anonymous.get(route, {"queue": "all", "find": str(word_id)}).status_code == 403,
        "Anonymous pronunciation queue cannot be queried",
    )
    check(
        reviewer.get(route, {"queue": "all", "find": str(word_id)}).status_code == 403,
        "General reviewers cannot access editor-only pronunciation queue",
    )
    for target in (str(word_id), f"#{word_id}", "ПРОБАПЕРЕХОД"):
        response = editor.get(route, {"queue": "all", "find": target})
        check(
            response.status_code == 200 and response.json()["entry"]["id"] == word_id,
            "Jump finds exact unresolved entry by ID or casefolded lemma",
        )
    missing = editor.get(route, {"queue": "all", "find": "not-a-real-lemma"})
    check(
        missing.status_code == 200 and missing.json()["entry"] is None,
        "Unknown jump target does not silently select another word",
    )
    invalid = editor.get(route, {"queue": "all", "find": " "})
    check(invalid.status_code == 400, "Blank jump target is rejected")
    huge = editor.get(route, {"queue": "all", "find": "#" + "9" * 40})
    check(huge.status_code == 400, "Out-of-range ID is rejected")

    deferred = json_request(
        editor,
        "put",
        f"/api/pronunciation-review/{word_id}/defer",
        {"deferred": True, "note": "test later"},
    )
    check(deferred.status_code == 200, "Can defer test word")
    found = editor.get(route, {"queue": "all", "find": str(word_id)})
    check(
        found.status_code == 200 and found.json()["deferred"],
        "Jump includes deferred entries without clearing their notes",
    )
    pending = editor.get(route, {"queue": "pending", "find": str(word_id)})
    check(
        pending.status_code == 200 and pending.json()["entry"] is None,
        "Jump honors explicit queue filter",
    )
    json_request(
        editor,
        "put",
        f"/api/pronunciation-review/{word_id}/defer",
        {"deferred": False, "note": ""},
    )


def check_abbreviations(anonymous, editor, connections) -> None:
    """Abbreviations work as a third entry type on the migrated snapshot."""
    from django.http import QueryDict
    from dictionary import queries

    with connections["lexicon"].cursor() as cursor:
        cursor.execute("SELECT sql FROM sqlite_master WHERE name='lexemes'")
        ddl = cursor.fetchone()[0]
    if "'abbreviation'" not in ddl:
        print("SKIP abbreviation integration: dictionary has not been migrated")
        return
    metadata = anonymous.get("/api/meta").json()
    check(
        "abbreviation" in metadata["entry_types"],
        "API advertises abbreviation category",
    )

    created = json_request(
        editor,
        "post",
        "/api/lexemes",
        {
            "lemma": "РЖДПРИМЕР",
            "pos": "NOUN",
            "entry_type": "abbreviation",
        },
    )
    check(created.status_code == 201, "Editor can create abbreviation")
    abbr_id = created.json()["id"]
    detail = anonymous.get(f"/api/lexemes/{abbr_id}").json()
    check(
        detail["entry_type"] == "abbreviation"
        and detail["stressed_lemma"] == "РЖДПРИМЕР",
        "Abbreviation retains kind and conventional uppercase display",
    )
    listing = queries.search(QueryDict("entry_type=abbreviation&q=рждпример"))
    check(
        abbr_id in [entry["id"] for entry in listing["items"]],
        "Abbreviations are searchable independently",
    )

    expression = json_request(
        editor,
        "post",
        "/api/lexemes",
        {
            "lemma": "сказать пример",
            "pos": "OTHER",
            "entry_type": "expression",
        },
    )
    check(
        expression.status_code == 201,
        "Create temporary expression for abbreviation link",
    )
    expr_id = expression.json()["id"]
    adverb = json_request(editor, "post", "/api/lexemes",
                          {"lemma":"тестовонаречно", "pos":"ADVB", "entry_type":"word"})
    mismatch = json_request(editor, "post", f"/api/lexemes/{expr_id}/components",
                            {"word_id":adverb.json()["id"], "position":2, "surface":"менее"})
    check(mismatch.status_code == 400, "Editor cannot attach a different adverb as a form")
    constituent = json_request(
        editor,
        "post",
        f"/api/lexemes/{expr_id}/components",
        {"word_id": abbr_id, "position": 1, "surface": "РЖДПРИМЕР", "notes": ""},
    )
    check(
        constituent.status_code == 201, "Expressions can contain abbreviation entries"
    )
    check(
        anonymous.get(f"/api/lexemes/{expr_id}").status_code == 200,
        "Expression with abbreviation renders normally",
    )


def check_constructions(anonymous, reviewer, editor, connections) -> None:
    """Test construction review against populated as well as empty dictionaries.

    All writes below are to the disposable SQLite backup created by main().
    Existing constructions must never be repurposed as test fixtures.
    """
    with connections["lexicon"].cursor() as cursor:
        cursor.execute("SELECT 1 FROM sqlite_master WHERE name='constructions'")
        if cursor.fetchone() is None:
            print("SKIP construction API: optional schema not initialized")
            return
        cursor.execute("SELECT COALESCE(MAX(id), 0) FROM constructions")
        original_max_id = cursor.fetchone()[0]

        # Always seed one existing, published record in the disposable DB.
        # This exercises the bug that was previously hidden on empty databases:
        # the smoke test wrongly assumed ID 1 did not exist.
        seed_token = f"smoke_existing_{original_max_id + 1}"
        cursor.execute(
            """INSERT INTO constructions(
                   pattern,pattern_key,meaning,grammar,human_status,created_at)
               VALUES(%s,%s,%s,%s,'kept',datetime('now'))""",
            [
                f"если X, то Y ({seed_token})",
                seed_token,
                "pre-existing smoke fixture",
                "smoke test only",
            ],
        )
        existing_id = cursor.lastrowid
        cursor.execute("SELECT COALESCE(MAX(id), 0) FROM constructions")
        previous_max_id = cursor.fetchone()[0]

    listing = anonymous.get("/api/constructions")
    check(
        listing.status_code == 200 and listing.json()["installed"],
        "Public constructions endpoint responds",
    )

    # Choose a non-existent ID above all stored IDs, including the seed.
    missing_id = previous_max_id + 1000
    denied = json_request(
        anonymous,
        "patch",
        f"/api/constructions/{existing_id}/status",
        {"human_status": "hidden"},
    )
    check(denied.status_code == 403, "Anonymous users cannot classify constructions")
    denied = json_request(
        editor,
        "patch",
        f"/api/constructions/{missing_id}/status",
        {"human_status": "kept"},
    )
    check(
        denied.status_code == 404,
        "Editor has reviewer rights; genuinely missing construction returns 404",
    )
    invalid = json_request(
        reviewer,
        "patch",
        f"/api/constructions/{existing_id}/status",
        {"human_status": "not-real"},
    )
    check(invalid.status_code == 400, "Invalid construction status rejected")

    # Isolate the new fixture by a unique searchable token rather than
    # hard-coding a real canonical construction that may already exist.
    token = f"smoke_pending_{missing_id}"
    pattern = f"чем X, тем Y ({token})"
    with connections["lexicon"].cursor() as cursor:
        cursor.execute(
            """INSERT INTO constructions(pattern,pattern_key,meaning,grammar,created_at)
               VALUES(%s,%s,%s,%s,datetime('now'))""",
            [pattern, pattern.casefold(), "the more, the more", "comparatives"],
        )
        construction_id = cursor.lastrowid
        cursor.execute(
            "INSERT INTO construction_examples(construction_id,russian,english) VALUES(%s,%s,%s)",
            [
                construction_id,
                "Чем больше читаешь, тем больше узнаёшь.",
                "The more you read, the more you learn.",
            ],
        )

    scoped_url = f"/api/constructions?q={token}"
    public = anonymous.get(scoped_url).json()
    check(
        public["total"] == 0,
        "Pending constructions are PRIVATE even in explicitly filtered public search",
    )
    check(
        anonymous.get("/api/construction-review/next").status_code == 403,
        "Public clients cannot enumerate construction proposals",
    )
    queue = reviewer.get(
        f"/api/construction-review/next?queue=deferred&after={previous_max_id}"
    )
    check(
        queue.status_code == 200 and queue.json()["item"]["id"] == construction_id,
        "Reviewer can inspect newly deferred construction even with existing queue items",
    )
    check(
        reviewer.get("/api/construction-review/next?queue=wrong").status_code == 400,
        "Review queue validates filters",
    )
    note_response = json_request(
        reviewer,
        "patch",
        f"/api/constructions/{construction_id}/status",
        {"human_status": "unreviewed", "notes": "Inspect surrounding context"},
    )
    check(note_response.status_code == 200, "Reviewer can reopen with private note")
    queue = reviewer.get(
        f"/api/construction-review/next?queue=pending&after={previous_max_id}"
    )
    check(
        queue.status_code == 200
        and queue.json()["item"]["id"] == construction_id
        and queue.json()["item"]["notes"] == "Inspect surrounding context",
        "Review queue preserves notes and selects the correct pending item",
    )
    response = json_request(
        reviewer,
        "patch",
        f"/api/constructions/{construction_id}/status",
        {"human_status": "hidden"},
    )
    check(response.status_code == 200, "Reviewer can hide a construction")
    check(
        anonymous.get(scoped_url).json()["total"] == 0,
        "Hidden construction inaccessible to public list",
    )
    check(
        not any(
            item["id"] == construction_id
            for item in reviewer.get(f"/api/constructions?status=all&q={token}").json()[
                "items"
            ]
        ),
        "Deleted constructions are absent even for reviewers",
    )
    undo_id = response.json()["undo_id"]
    check(
        json_request(reviewer, "post", "/api/recovery", {"id": undo_id}).status_code
        == 200,
        "Reviewer can undo their construction deletion",
    )
    response = json_request(
        reviewer,
        "patch",
        f"/api/constructions/{construction_id}/status",
        {"human_status": "kept"},
    )
    check(response.status_code == 200, "Reviewer can keep a construction")
    check(
        anonymous.get("/api/constructions?status=hidden").status_code == 400,
        "Deleted status is no longer a searchable category",
    )
    public = anonymous.get(scoped_url).json()
    check(
        public["total"] == 1 and public["items"][0]["id"] == construction_id,
        "Kept construction becomes public only after reviewer acceptance",
    )

    # The pre-existing fixture, and by extension real pre-existing rows, must
    # not be overwritten by any of the review tests.
    with connections["lexicon"].cursor() as cursor:
        cursor.execute(
            "SELECT human_status FROM constructions WHERE id=%s", [existing_id]
        )
        check(
            cursor.fetchone()[0] == "kept",
            "Pre-existing construction keeps its review status",
        )


def check_signup(anonymous, User, SiteOptions) -> None:
    SiteOptions.objects.filter(pk=1).update(registration_open=True)
    signup = json_request(
        anonymous,
        "post",
        "/api/auth/signup",
        {
            "username": "guest1",
            "email": "g@example.org",
            "password": "StrongPassword!49",
        },
    )
    check(signup.status_code == 201, "Admin-controlled registration switch")
    check(
        not User.objects.get(username="guest1").groups.exists(),
        "Signup receives no editing roles",
    )


def check_sense_cleanup(anonymous, reviewer, editor, connections) -> None:
    """Actual API/CSRF/merge/undo test on the disposable DB copy only."""
    from django.db import transaction

    check(
        anonymous.get("/api/sense-cleanup/next").status_code == 403,
        "Anonymous clients cannot view semantic review candidates",
    )
    check(
        reviewer.get("/api/sense-cleanup/next").status_code == 403,
        "Reviewer cannot access editor-only semantic cleanup",
    )
    with transaction.atomic(using="lexicon"):
        with connections["lexicon"].cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS sense_cleanup_items(
                    sense_id INTEGER PRIMARY KEY REFERENCES senses(id),
                    lexeme_id INTEGER NOT NULL REFERENCES lexemes(id),
                    source_lexeme_id INTEGER REFERENCES lexemes(id),
                    source_sense_id INTEGER REFERENCES senses(id),
                    inherited_active INTEGER NOT NULL,
                    initial_active INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    merge_target_id INTEGER REFERENCES senses(id),
                    notes TEXT NOT NULL DEFAULT '',
                    suggested_action TEXT NOT NULL DEFAULT '',
                    suggested_target_id INTEGER REFERENCES senses(id),
                    suggested_reason TEXT NOT NULL DEFAULT '',
                    suggested_model TEXT NOT NULL DEFAULT '',
                    suggested_fingerprint TEXT NOT NULL DEFAULT '',
                    reviewed_at TEXT
                )""")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS sense_cleanup_transfers(
                    id INTEGER PRIMARY KEY,sense_id INTEGER NOT NULL,
                    target_sense_id INTEGER NOT NULL,kind TEXT NOT NULL,
                    record_id INTEGER NOT NULL,fingerprint TEXT NOT NULL
                )""")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS sense_cleanup_history(
                    id INTEGER PRIMARY KEY,sense_id INTEGER NOT NULL,
                    action TEXT NOT NULL,merge_target_id INTEGER,
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )""")
            cur.execute("""INSERT INTO lexemes(lemma,pos,entry_type,human_status)
                   VALUES('смыслотестировать','VERB','word','kept')""")
            word_id = cur.lastrowid
            cur.execute(
                "INSERT INTO senses(lexeme_id,meaning,active) VALUES(%s,'to carry out',1)",
                [word_id],
            )
            target_id = cur.lastrowid
            cur.execute(
                "INSERT INTO senses(lexeme_id,meaning,active) VALUES(%s,'to perform',0)",
                [word_id],
            )
            candidate_id = cur.lastrowid
            cur.execute(
                """INSERT INTO sense_cleanup_items(sense_id,lexeme_id,
                   inherited_active,initial_active)
                   VALUES(%s,%s,1,0)""",
                [candidate_id, word_id],
            )
            cur.execute(
                """INSERT INTO examples(sense_id,russian,english)
                   VALUES(%s,'Он выполнил задачу.','He completed the task.')""",
                [candidate_id],
            )
            cur.execute(
                "INSERT INTO patterns(sense_id,pattern) VALUES(%s,'выполнить X')",
                [candidate_id],
            )
            cur.execute(
                "INSERT INTO tags(name,category) VALUES('semantic-test','usage')"
            )
            tag_id = cur.lastrowid
            cur.execute(
                "INSERT INTO sense_tags(sense_id,tag_id) VALUES(%s,%s)",
                [candidate_id, tag_id],
            )

    check(
        editor.get("/api/sense-cleanup/next?queue=pending").status_code == 200,
        "Editor can access the semantic cleanup queue",
    )
    response = editor.get("/api/sense-cleanup/next?find=" + str(candidate_id))
    check(
        response.status_code == 200
        and response.json()["item"]["sense_id"] == candidate_id,
        "Jump finds a semantic candidate by exact sense ID",
    )
    check(
        target_id in response.json()["item"]["mergeable_ids"],
        "Only permitted active senses are merge targets",
    )
    denied = json_request(
        anonymous,
        "patch",
        f"/api/sense-cleanup/{candidate_id}/decision",
        {"action": "keep"},
    )
    check(denied.status_code == 403, "Anonymous semantic decision rejected")
    denied = json_request(
        reviewer,
        "patch",
        f"/api/sense-cleanup/{candidate_id}/decision",
        {"action": "keep"},
    )
    check(denied.status_code == 403, "Reviewer cannot modify semantic decisions")
    denied = json_request(
        editor,
        "patch",
        f"/api/sense-cleanup/{candidate_id}/decision",
        {"action": "merge", "target_sense_id": candidate_id},
    )
    check(denied.status_code == 400, "Cannot merge a sense into itself")

    approved = json_request(
        editor,
        "patch",
        f"/api/sense-cleanup/{candidate_id}/decision",
        {"action": "merge", "target_sense_id": target_id, "notes": "Synonyms"},
    )
    check(
        approved.status_code == 200 and approved.json()["status"] == "merged",
        "Editor merges a candidate into the selected active meaning",
    )
    with connections["lexicon"].cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM examples WHERE sense_id=%s", [target_id])
        check(cur.fetchone()[0] == 1, "Merge preserves candidate examples")
        cur.execute("SELECT COUNT(*) FROM patterns WHERE sense_id=%s", [target_id])
        check(cur.fetchone()[0] == 1, "Merge preserves candidate grammatical patterns")
        cur.execute("SELECT COUNT(*) FROM sense_tags WHERE sense_id=%s", [target_id])
        check(cur.fetchone()[0] == 1, "Merge preserves candidate tags")
        cur.execute("SELECT active FROM senses WHERE id=%s", [candidate_id])
        check(cur.fetchone()[0] == 0, "Merged candidate remains archived")

    undone = json_request(
        editor,
        "patch",
        f"/api/sense-cleanup/{candidate_id}/decision",
        {"action": "undo"},
    )
    check(
        undone.status_code == 200 and undone.json()["status"] == "pending",
        "Semantic decision is undoable",
    )
    with connections["lexicon"].cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM examples WHERE sense_id=%s", [target_id])
        check(cur.fetchone()[0] == 0, "Undo removes only copied example")
        cur.execute("SELECT COUNT(*) FROM patterns WHERE sense_id=%s", [target_id])
        check(cur.fetchone()[0] == 0, "Undo removes only copied pattern")
        cur.execute("SELECT COUNT(*) FROM sense_tags WHERE sense_id=%s", [target_id])
        check(cur.fetchone()[0] == 0, "Undo removes only copied tag")
        cur.execute("SELECT COUNT(*) FROM examples WHERE sense_id=%s", [candidate_id])
        check(cur.fetchone()[0] == 1, "Undo retains original evidence")

    for action, expected_active in (("keep", 1), ("reject", 0), ("defer", 0)):
        decided = json_request(
            editor,
            "patch",
            f"/api/sense-cleanup/{candidate_id}/decision",
            {"action": action},
        )
        check(
            decided.status_code == 200
            and decided.json()["status"]
            == (
                "kept"
                if action == "keep"
                else "rejected" if action == "reject" else "deferred"
            ),
            f"Editor can {action} semantic candidate",
        )
        with connections["lexicon"].cursor() as cur:
            cur.execute("SELECT active FROM senses WHERE id=%s", [candidate_id])
            check(
                cur.fetchone()[0] == expected_active,
                f"Semantic {action} maintains correct publication state",
            )
        check(
            json_request(
                editor,
                "patch",
                f"/api/sense-cleanup/{candidate_id}/decision",
                {"action": "undo"},
            ).status_code
            == 200,
            f"Undo {action} restores pending state",
        )


def check_reference_review(anonymous, reviewer, editor, connections) -> None:
    from lexicon_core import reference_review as queue
    from django.db import transaction

    endpoint = "/api/reference-review/next"
    check(anonymous.get(endpoint).status_code == reviewer.get(endpoint).status_code == 403,
          "Only editors can browse unresolved textbook passages")
    with transaction.atomic(using="lexicon"):
        db = connections["lexicon"].connection
        book = db.execute("INSERT INTO books(title,edition) VALUES('Reference fixture','review')").lastrowid
        text = "Мы ищем новую тестоссылку. Какiе фúльмы? Вот ключú."
        page = db.execute("INSERT INTO pages(book_id,pdf_page,printed_page,markdown,source) VALUES(?,5,4,?,'test')",
                          (book, text)).lastrowid
        word = db.execute("INSERT INTO lexemes(lemma,pos,entry_type,human_status) VALUES('тестоссылка','NOUN','word','kept')").lastrowid
        db.execute("INSERT INTO senses(lexeme_id,meaning) VALUES(?,'test link')",(word,))
        row = {"lexeme_id":word, "page_id":page, "surface":"тестоссылку"}
        snapshot = queue.source(db,row)[3]
        rid = db.execute("""INSERT INTO book_reference_review(lexeme_id,page_id,surface,snapshot,passages,reason,priority)
                         VALUES(?,?,?,?,?,'saved form',0)""",
                         (word,page,row["surface"],snapshot,json.dumps([text]))).lastrowid
        item = editor.get(endpoint,{"after":rid-1}).json()["item"]
        check(item["passages"] == [text] and item["printed_page"] == 4 and not item["stale"],
              "Editor sees exact OCR and printed page")
        gaps_url = "/api/reference-review/gaps"
        gap_url = f"{gaps_url}/{word}"
        check(anonymous.get(gaps_url).status_code == reviewer.get(gaps_url).status_code == 403
              and reviewer.get(gap_url).status_code == json_request(reviewer,"patch",gap_url,{}).status_code == 403,
              "Only editors can inspect or decide book gaps")
        gaps = editor.get(gaps_url).json()["entries"]
        detail = editor.get(gap_url).json()
        check(any(g["id"] == word for g in gaps) and detail["passages"][0]["original"] == row["surface"],
              "Book gaps show a pending entry and its recorded inflection")
        check(json_request(editor,"patch",gap_url,{"action":"approve","index":0,"override":False,
              "snapshot":detail["snapshot"],"excerpt":"invented"}).status_code == 400,
              "Gap approvals cannot supply a fabricated witness")
        with transaction.atomic(using="lexicon"):
            search_url = gap_url + "?all_books=1"
            search = editor.get(search_url).json()
            decision = {"action":"approve","index":0,"override":False,"snapshot":search["snapshot"]}
            check(search["all_books"] and json_request(editor,"patch",search_url,decision).status_code == 200
                  and all(g["id"] != word for g in editor.get(gaps_url).json()["entries"]),
                  "Confirming a first link removes the entry from the exclusion list")
            transaction.set_rollback(True, using="lexicon")
        page_data = editor.get(f"/api/textbook-pages/{page}").json()
        check(page_data["markdown"] == text and
              item["ocr_spellings"] == page_data["ocr_spellings"] ==
              {"Какiе":"Какие", "фúльмы":"фи́льмы"},
              "Display corrections retain raw passages and exclude ambiguous OCR")
        check(any(c["id"]=="references" and c["pending"] for c in editor.get("/api/review/inbox").json()["categories"]),
              "Unconfirmed references appear in the editor inbox")
        route = f"/api/reference-review/{rid}/decision"
        payload = {"snapshot":snapshot, "status":"pending", "action":"approve", "passage":0}
        check(json_request(reviewer,"patch",route,payload).status_code == 403,
              "Reviewer cannot publish membership")
        check(json_request(editor,"patch",route,{**payload,"excerpt":"invented"}).status_code == 400,
              "Client cannot supply an invented witness")
        check(json_request(editor,"patch",route,payload).status_code == 200,
              "Editor can approve a saved passage")
        check(json_request(editor,"patch",route,payload).status_code == 400,
              "A stale editor tab cannot approve again")
        detail = anonymous.get(f"/api/lexemes/{word}").json()
        check(detail["reference_page_count"] == 1 and detail["source_page_count"] == 0,
              "Membership restores book references without publishing an example")
        transaction.set_rollback(True, using="lexicon")


def check_ocr_review(anonymous, reviewer, editor, connections) -> None:
    """OCR exceptions are source-linked, permission-gated and idempotent."""
    with connections["lexicon"].cursor() as cur:
        cur.execute("INSERT INTO books(title,edition) VALUES('OCR Test Book','test')")
        book_id = cur.lastrowid
        cur.execute(
            "INSERT INTO lexemes(lemma,pos,entry_type,human_status) "
            "VALUES('пробалексема','NOUN','word','kept')"
        )
        existing_word_id = cur.lastrowid
        cur.execute(
            """INSERT INTO pages(book_id,pdf_page,printed_page,markdown,source)
               VALUES(%s,17,15,'Вот пробалексему.','test')""",
            [book_id],
        )
        page_id = cur.lastrowid
        cur.execute(
            """INSERT INTO surface_pages(page_id,surface,count,context)
               VALUES(%s,'пробалексему',1,'Вот пробалексему.')""",
            [page_id],
        )
        cur.execute(
            """INSERT INTO reviews(book_id,surface,analyses_json,status,reason)
               VALUES(%s,'пробалексему',%s,'needs_review','OCR ambiguous')""",
            [
                book_id,
                json.dumps(
                    [{"lemma": "пробалексема", "pos": "NOUN", "entry_type": "word"}]
                ),
            ],
        )
        review_id = cur.lastrowid
    route = f"/api/ocr-review/{review_id}/decision"
    reviewer_inbox = reviewer.get("/api/review/inbox")
    check(
        reviewer_inbox.status_code == 200
        and not any(x["id"] == "ocr" for x in reviewer_inbox.json()["categories"]),
        "Reviewer inbox hides editor-only OCR actions",
    )
    inbox = editor.get("/api/review/inbox")
    check(
        inbox.status_code == 200
        and any(
            x["id"] == "ocr" and x["pending"] >= 1 for x in inbox.json()["categories"]
        ),
        "OCR exceptions appear in unified inbox",
    )
    check(
        anonymous.get("/api/ocr-review/next").status_code == 403,
        "Anonymous users cannot read uncertain OCR evidence",
    )
    # Original dictionaries may have earlier unresolved OCR reviews. Move
    # the cursor immediately before our newly inserted fixture rather than
    # assuming it is the first pending item in the entire database.
    next_item = reviewer.get(f"/api/ocr-review/next?after={review_id - 1}")
    check(
        next_item.status_code == 200
        and next_item.json()["item"]["id"] == review_id
        and next_item.json()["item"]["evidence"][0]["pdf_page"] == 17,
        "Reviewer sees accurate book and PDF evidence",
    )
    check(
        json_request(
            reviewer,
            "patch",
            route,
            {
                "action": "admit",
                "analysis_index": 0,
            },
        ).status_code
        == 403,
        "Review-only account cannot add OCR lexemes",
    )
    check(
        json_request(
            editor,
            "patch",
            route,
            {
                "action": "admit",
                "analysis_index": 50,
            },
        ).status_code
        == 400,
        "Unrecorded morphological analysis is rejected",
    )
    accepted = json_request(
        editor,
        "patch",
        route,
        {
            "action": "admit",
            "analysis_index": 0,
            "note": "Book context",
        },
    )
    check(
        accepted.status_code == 200 and accepted.json()["status"] == "admitted",
        "Editor admits only a documented OCR analysis",
    )
    check(
        json_request(
            editor,
            "patch",
            route,
            {
                "action": "exclude",
            },
        ).status_code
        == 400,
        "OCR decision cannot silently be overwritten",
    )
    with connections["lexicon"].cursor() as cur:
        cur.execute(
            """SELECT COUNT(*) FROM _rx_evidence_candidates
               WHERE lexeme_id=%s AND page_id=%s AND surface='пробалексему'""",
            [existing_word_id, page_id],
        )
        check(
            cur.fetchone()[0] == 1,
            "OCR admission stages evidence for contextual validation",
        )
        cur.execute("SELECT human_status FROM lexemes WHERE id=%s", [existing_word_id])
        check(
            cur.fetchone()[0] != "hidden",
            "OCR admission does not hide existing curated vocabulary",
        )
        cur.execute(
            "INSERT INTO surface_pages(page_id,surface,count,context) "
            "VALUES(%s,'радиотест',1,'Оператор проверил радиотест.')",
            [page_id],
        )
        cur.execute(
            """INSERT INTO reviews(book_id,surface,analyses_json,status,reason)
               VALUES(%s,'радиотест','[]','needs_review','No analyzer option')""",
            [book_id],
        )
        manual_id = cur.lastrowid
    manual_path = f"/api/ocr-review/{manual_id}/decision"
    wrong = json_request(
        editor,
        "patch",
        manual_path,
        {
            "action": "admit",
            "manual_identity": {
                "lemma": "радиотест",
                "pos": "PRTF",
                "entry_type": "word",
            },
        },
    )
    check(wrong.status_code == 400, "Manual OCR identity rejects participle POS")
    corrected = json_request(
        editor,
        "patch",
        manual_path,
        {
            "action": "admit",
            "manual_identity": {
                "lemma": "радиотест",
                "pos": "NOUN",
                "entry_type": "word",
            },
        },
    )
    check(
        corrected.status_code == 200, "Editor corrects morphology absent from analyzer"
    )
    with connections["lexicon"].cursor() as cur:
        cur.execute(
            "SELECT human_status FROM lexemes WHERE id=%s",
            [corrected.json()["lexeme_id"]],
        )
        check(
            cur.fetchone()[0] == "unreviewed",
            "Manual OCR correction is not falsely marked fully reviewed",
        )


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="ruslex-test-") as temporary:
        temp_root = Path(temporary)
        (temp_root / "lexicon").mkdir()
        (temp_root / "admin").mkdir()

        source = Path(
            os.environ.get("RUSLEX_SMOKE_LEXICON_SOURCE")
            or (Path(os.environ.get("DATA_DIR", "/data")) / "lexicon" / "lexicon.db")
        )
        copy_database(source, temp_root / "lexicon" / "lexicon.db")
        os.environ["DATA_DIR"] = str(temp_root)
        os.environ["DJANGO_ALLOWED_HOSTS"] = "testserver,localhost"
        os.environ["HTTPS_ENABLED"] = "0"
        os.environ.setdefault("DJANGO_SETTINGS_MODULE", "siteconf.settings")
        os.environ.setdefault("DJANGO_SECRET_KEY", "test-only-never-production")

        import django

        django.setup()
        from django.contrib.auth.models import Group, User
        from django.core.management import call_command
        from django.db import connections
        from django.test import Client
        from accounts.models import SiteOptions
        from dictionary import queries

        validation_unit_tests()
        call_command("migrate", database="default", interactive=False, verbosity=0)
        call_command("initialize_roles", verbosity=0)
        call_command("repair_lexicon", apply=True, rehearse=False, verbosity=0)
        call_command("check_lexicon", verbosity=0)
        check_database_isolation(connections)

        anonymous = Client(enforce_csrf_checks=True)
        check(anonymous.get("/api/auth/me").status_code == 200, "Auth handshake")
        check_public_search(anonymous, queries, connections)
        check_book_filters(anonymous, connections)
        check_word_forms(anonymous, connections)
        check_dictionary_inflections(anonymous, connections)

        reviewer_user = User.objects.create_user(
            "reviewer", password="StrongPassword!49"
        )
        reviewer_user.groups.add(Group.objects.get(name="Reviewer"))
        editor_user = User.objects.create_user("editor", password="StrongPassword!49")
        editor_user.groups.add(Group.objects.get(name="Editor"))

        reviewer = Client(enforce_csrf_checks=True)
        reviewer.force_login(reviewer_user)
        reviewer.get("/api/auth/me")  # Issue a CSRF cookie.
        editor = Client(enforce_csrf_checks=True)
        editor.force_login(editor_user)
        editor.get("/api/auth/me")

        check_textbook_page_permissions(anonymous, reviewer, editor, connections)
        check_book_reader(anonymous, reviewer, editor, connections)
        check_paronym_review(anonymous, reviewer, editor, connections)
        from family_smoke import run as check_family_api

        check_family_api(check, json_request, anonymous, reviewer, editor, connections)
        check_ai_second_pass(anonymous, reviewer, editor, connections)
        check_query_console(anonymous, reviewer, editor, connections)
        check_permissions(anonymous, reviewer, editor)
        check_bad_input(editor)
        check_existing_tag_reuse(anonymous, editor, connections)
        check_editing_workflow(anonymous, editor)
        check_pronunciation(anonymous, reviewer, editor, connections)
        check_pronunciation_review_jump(anonymous, reviewer, editor, connections)
        check_abbreviations(anonymous, editor, connections)
        check_reference_review(anonymous, reviewer, editor, connections)
        check_ocr_review(anonymous, reviewer, editor, connections)
        check_constructions(anonymous, reviewer, editor, connections)
        check_sense_cleanup(anonymous, reviewer, editor, connections)
        from repair_smoke import run as check_core_repair

        check_core_repair(check, json_request, anonymous, reviewer, editor, connections)
        check_signup(anonymous, User, SiteOptions)
        from review_batch_smoke import run as check_combined_review
        check_combined_review(check, json_request, anonymous, reviewer, editor)
        print("ALL DJANGO SMOKE TESTS PASSED; live databases were not touched")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback

        traceback.print_exc()
        sys.exit(1)
