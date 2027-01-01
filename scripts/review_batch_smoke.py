"""Combined review tests for the disposable database used by smoke_test."""

import json
import sqlite3
from unittest.mock import patch

from django.conf import settings
from django.db import connections

from dictionary.exception_review_api import load_report
from dictionary.paronym_data import evidence
from dictionary.query_helpers import legacy_rows
from lexicon_core import exception_review, families, repair


def run(check, json_request, anonymous, reviewer, editor):
    connection = connections["lexicon"]
    connection.ensure_connection()
    db = connection.connection
    root = settings.DATA_DIR / "processing-status" / "ai-reviews"
    root.mkdir(exist_ok=True, parents=True)
    names = []

    def save(category, number, votes):
        name = f"fixture_{category}_{number:02}"
        records = []
        for rid, action in votes:
            item = exception_review.item(db, category, rid)
            decision = dict(
                id=rid,
                action=action,
                choice=None,
                reason="Independent assessment",
                confidence="high",
            )
            records.append(
                dict(
                    **decision,
                    revision=item["revision"],
                    words=item["words"],
                    label=item["label"],
                    eligible=exception_review.can_apply(category, item, decision),
                    model="fixture/astra",
                )
            )
        (root / f"{name}.json").write_text(
            json.dumps(
                dict(
                    version=1,
                    name=name,
                    category=category,
                    model="fixture/astra",
                    rows=records,
                )
            )
        )
        names.append(name)

    def word(label):
        return db.execute(
            "INSERT INTO lexemes(lemma,pos,human_status) VALUES(?,'NOUN','kept')",
            (label,),
        ).lastrowid

    a, b, c, d, e, f, g, h = [word("тестпакета" + letter) for letter in "абвгдежз"]
    fid = families.save_family(
        db, dict(family_key="тестпакета", label="Тест", description="Group")
    )

    def family(w, prefix="", branch="", parent=None):
        source = dict(
            word=families.revision(db, w),
            candidates=[families.word(db, a)],
            families=repair.rows(db, "SELECT * FROM word_families WHERE id=?", (fid,)),
        )
        proposal = dict(
            family_key="тестпакета",
            label="Тест",
            description="Group",
            prefix=prefix,
            branch=branch,
            usage_note="original note",
            reason="Original proposal",
            confidence="medium",
            parent_id=parent,
        )
        return db.execute(
            """INSERT INTO family_review_items(proposal_key,lexeme_id,source_snapshot,payload,
                model,status,reason,created_at) VALUES(?,?,?,?,'fixture','pending','check',datetime('now'))""",
            (f"batch-{w}", w, json.dumps(source), json.dumps(proposal)),
        ).lastrowid

    good = family(b, parent=a)
    bad = family(c, "т-")
    save("families", 1, [(good, "approve"), (bad, "approve")])
    save("families", 2, [(family(d), "approve")])
    save("families", 3, [(family(e, "т-", "тест"), "approve")])
    save("families", 4, [(family(f, "те-", "тест"), "approve")])
    save("families", 5, [(family(g), "abstain"), (family(h), "reject")])

    def paronym(x, y):
        return db.execute(
            """INSERT INTO paronym_review_items(proposal_key,source_lexeme_id,target_lexeme_id,
        source_snapshot,reason,model,created_at) VALUES(?,?,?,?,'Original explanation','fixture',datetime('now'))""",
            (f"pair-{x}-{y}", x, y, json.dumps(evidence(legacy_rows, x, y))),
        ).lastrowid

    first = paronym(a, c)
    save("paronyms", 1, [(first, "approve")])
    save("paronyms", 2, [(first, "approve")])
    save("paronyms", 3, [(paronym(b, c), "approve")])
    rel = db.execute(
        """INSERT INTO relationship_review_items(proposal_key,book_id,source_lexeme_id,target_lexeme_id,
        relation_type,reason,created_at,source_snapshot) VALUES('batch-rel',1,?,?,'related','original',datetime('now'),?)""",
        (a, b, json.dumps(repair.pair_evidence(db, a, b))),
    ).lastrowid
    save("relationships", 1, [(rel, "reject")])
    url = "/api/review/ai-batch"

    def post(step, **data):
        return json_request(editor, "post", url + "/" + step, data)

    def inputs():
        return [(root / f"{name}.json").read_bytes() for name in names]

    saved = inputs()
    before = db.total_changes
    check(
        anonymous.get(url).status_code == reviewer.get(url).status_code == 403
        and json_request(
            reviewer, "post", url + "/preview", {"names": names}
        ).status_code
        == 403,
        "Only editors can inspect combined proposals",
    )
    check(
        set(names) <= {r["name"] for r in editor.get(url).json()},
        "All nine reports available",
    )
    check(
        post("preview", names=names + names[:1]).status_code == 400,
        "Duplicate report names rejected",
    )
    check(
        post("preview", names=["../secret"]).status_code == 400,
        "Arbitrary paths rejected",
    )
    check(
        json_request(editor, "post", "/api/review/ai/" + names[0], {}).status_code
        == 400,
        "Old endpoint cannot bypass combined preflight",
    )
    check(
        editor.post(
            url + "/preview", data={"names": names}, content_type="application/json"
        ).status_code
        == 403,
        "Preview requires editor CSRF protection",
    )
    preview = post("preview", names=names).json()
    rows = preview["rows"]
    available = [r["key"] for r in rows if not r["issue"]]
    check(
        len(available) == 5
        and len(rows) == 11
        and rows[0]["proposal"]["reason"] == "Original proposal",
        "Preview checks all queues and shows original evidence separately",
    )
    check(
        "without a family branch" in rows[1]["issue"]
        and "Conflicting" in rows[3]["issue"]
        and "Duplicate" in rows[7]["issue"],
        "Prefix rules and repeated decisions block bulk application",
    )
    check(
        post("apply", ticket=preview["ticket"], confirmation="APPLY 5").status_code
        == 400,
        "A preflight alone cannot apply anything",
    )
    check(
        post("preview", ticket=preview["ticket"], keys=[rows[1]["key"]]).status_code
        == 400,
        "Held decisions cannot be injected into the selection",
    )
    selected = post("preview", ticket=preview["ticket"], keys=available).json()
    ticket = selected["ticket"]
    check(
        post("apply", ticket=ticket, confirmation="APPLY 4").status_code == 400,
        "Require explicit confirmation for the reviewed count",
    )

    def commit():
        return post("apply", ticket=ticket, confirmation="APPLY 5")

    check(
        db.total_changes == before
        and saved == inputs()
        and not (settings.DATA_DIR / "lexicon" / "review-backups").exists(),
        "No changes or backups during preview and selection",
    )
    check(
        post("apply", ticket=ticket + "x", confirmation="APPLY 5").status_code == 400,
        "Modified selection rejected",
    )
    with patch(
        "dictionary.exception_review_api.load_report",
        side_effect=lambda name: {**load_report(name), "model": "different"},
    ):
        check(commit().status_code == 400, "Changed input report invalidates selection")
    with patch("dictionary.review_snapshot.backup", side_effect=OSError("full")):
        check(
            commit().status_code == 400 and db.total_changes == before,
            "Failed backup prevents all writes",
        )
    db.execute("UPDATE family_review_items SET reason='changed' WHERE id=?", (good,))
    check(
        commit().status_code == 400, "Recheck evidence immediately before application"
    )
    db.execute("UPDATE family_review_items SET reason='check' WHERE id=?", (good,))
    with patch(
        "dictionary.paronym_review.decide",
        side_effect=ValueError("changed during apply"),
    ):
        check(
            commit().status_code == 400
            and not db.execute(
                "SELECT 1 FROM family_members WHERE family_id=?", (fid,)
            ).fetchone(),
            "Failure after a family write rolls the whole selection back",
        )
    response = commit().json()
    check(
        response["applied"] == available
        and response["actions"] == {"approve": 3, "reject": 2}
        and response["remaining"]["families"] >= 4,
        "One confirmed operation reports applied and remaining records",
    )
    path = settings.DATA_DIR / "lexicon" / "review-backups" / response["backup"]
    with sqlite3.connect(path) as snap:
        check(
            snap.execute(
                "SELECT status FROM family_review_items WHERE id=?", (good,)
            ).fetchone()[0]
            == "pending"
            and snap.execute("PRAGMA quick_check").fetchone() == ("ok",),
            "Verified backup predates changes",
        )
    check(
        saved == inputs() and commit().status_code == 400,
        "Saved reports survive application and replay is blocked",
    )

    left, right = word("первыйтест"), word("второйтест")
    forward = family(left, parent=right)
    reverse = family(right, parent=left)
    save("families", 6, [(forward, "approve"), (reverse, "approve")])
    cycle = post("preview", names=[names[-1]]).json()["rows"]
    check(
        [r["issue"] for r in cycle] == ["Derivation cycle"] * 2,
        "Both sides of a proposed cycle are held before any decisions",
    )
    from dictionary import family_api

    check(
        cycle[0]["path"][0]["proposals"] == [cycle[1]["key"]],
        "Proposed cycle path points to the exact competing decision",
    )
    edge = db.execute(
        """INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,relation_type)
        VALUES(?,?,'derivation')""",
        (left, right),
    ).lastrowid
    live_cycle = post("preview", names=[names[-1]]).json()["rows"]
    check(
        live_cycle[0]["path"][0]["relations"] == [edge],
        "Stored reverse link ID in cycle path",
    )

    sibling = word("тестгруппы")
    primary = family(sibling)
    peer = db.execute(
        """INSERT INTO family_review_items(proposal_key,lexeme_id,source_snapshot,payload,
        model,status,reason,created_at)
        SELECT 'sibling',lexeme_id,source_snapshot,replace(payload,'original note','alternate note'),
        model,'deferred',reason,created_at FROM family_review_items WHERE id=?""",
        (primary,),
    ).lastrowid
    save("families", 7, [(primary, "approve"), (peer, "approve")])
    report = post("preview", names=[names[-1]]).json()
    leader, child = report["rows"]
    check(
        not leader["issue"]
        and leader["combined"][0]["note"] == "alternate note"
        and child["issue"],
        "Same structural placement retains both notes under a single selection",
    )
    selection = post("preview", ticket=report["ticket"], keys=[leader["key"]]).json()
    check(
        post("apply", ticket=selection["ticket"], confirmation="APPLY 1").status_code
        == 400,
        "Confirmation counts every affected queue row",
    )
    outcome = post("apply", ticket=selection["ticket"], confirmation="APPLY 2").json()
    check(
        outcome["consolidated"] == [child["key"]]
        and db.execute(
            "SELECT count(*) FROM family_members WHERE lexeme_id=?", (sibling,)
        ).fetchone()[0]
        == 1,
        "One membership covers both confirmed decisions",
    )
    family_api.decide(primary, "undo", "fixture")
    check(
        db.execute(
            "SELECT status,payload FROM family_review_items WHERE id=?", (peer,)
        ).fetchone()[0]
        == "deferred"
        and not db.execute(
            "SELECT 1 FROM family_members WHERE lexeme_id=?", (sibling,)
        ).fetchone(),
        "Consolidated undo restores the prior deferred status and removes only the new membership",
    )

    covered = word("действующийчлен")
    families.save_member(
        db,
        fid,
        dict(lexeme_id=covered, branch="", prefix="", usage_note="original note"),
    )
    rid = family(covered)
    save("families", 8, [(rid, "approve")])
    redundant = post("preview", names=[names[-1]]).json()["rows"][0]
    check(
        redundant["proposal"]["redundant"] and not redundant["issue"],
        "Exact existing membership can be confirmed without a rewrite",
    )
    db.execute(
        "UPDATE family_members SET usage_note='protected' WHERE lexeme_id=?", (covered,)
    )
    save("families", 9, [(rid, "approve")])
    conflict = post("preview", names=[names[-1]]).json()["rows"][0]
    check(
        "usage note" in conflict["issue"]
        and conflict["proposal"]["existing"]["usage_note"] == "protected",
        "Different existing notes stay visible and protected",
    )

    # Isolate test headwords even when smoke starts with a populated VPS copy.
    import re
    from lexicon_core import lexical

    with patch.dict(
        lexical.REVIEW_SPELLINGS, {"тестоопечатка": "тестисправления"}, clear=True
    ):
        wid = word("тестоопечатка")
        with patch(
            "dictionary.review_repairs._pattern",
            return_value=re.compile("учебник"),
        ):
            page = db.execute(
                """INSERT INTO pages(book_id,pdf_page,printed_page,markdown,source)
                VALUES(1,9000001,9000001,'Мой учебник','fixture')"""
            ).lastrowid
            db.execute(
                "INSERT INTO lexeme_pages VALUES(?,?,'учебник','Мой учебник',1)",
                (wid, page),
            )
            case = next(
                v
                for v in post("corrections").json()["items"]
                if v["id"] == wid and v["kind"] != "contrast"
            )
            check(
                case["pages"][0]["id"] == page and case["ticket"],
                "Original page available before correction",
            )
            proof = dict(ticket=case["ticket"], confirmation=case["new"], page=page)
            check(
                post("correct", **{**proof, "page": None}).status_code == 400,
                "Source page confirmation required",
            )
            db.execute("UPDATE pages SET markdown='Старый учебник' WHERE id=?", (page,))
            check(
                post("correct", **proof).status_code == 400,
                "Changed source invalidates spelling confirmation",
            )
            db.execute("UPDATE pages SET markdown='Мой учебник' WHERE id=?", (page,))
            answer = post("correct", **proof)
            check(
                answer.status_code == 200
                and answer.json()["backup"]
                and db.execute(
                    "SELECT context FROM lexeme_pages WHERE lexeme_id=?", (wid,)
                ).fetchone()[0]
                == "Мой учебник",
                "Verified correction retains original evidence and creates a backup",
            )
            check(
                post("correct", **proof).status_code == 400,
                "A correction cannot be replayed",
            )

        alias = word("тестоопечатка")
        db.execute(
            "INSERT INTO lexeme_pages VALUES(?,?,'учебник','Мой учебник',1)",
            (alias, page),
        )
        with patch(
            "dictionary.review_repairs._pattern", return_value=re.compile("учебник")
        ):
            case = next(
                v for v in post("corrections").json()["items"] if v["kind"] == "alias"
            )
            check(
                case["target"] == wid,
                "Prefer a spelling link if the destination already exists",
            )
            answer = post(
                "correct", ticket=case["ticket"], page=page, confirmation=case["new"]
            )
            check(
                answer.status_code == 200
                and lexical.active(db)[alias] == (wid, "spelling"),
                "A spelling link preserves both identities",
            )

    from dictionary import review_repairs, paronym_review

    for old, surface in (
        ("водо-химический", "водно-химического"),
        ("учёбник", "учебники"),
        ("мультифильм", "мультифильмов"),
        ("художник-модельёр", "художников-модельеров"),
        ("южно-африканский", "южно-африканскому"),
    ):
        check(
            review_repairs._pattern(old).fullmatch(surface), "Inflected spelling match"
        )
    with patch.object(review_repairs, "REVERSED_PAIR", ("тестигры", "тестпроигрыша")):
        x, y = [word(v) for v in review_repairs.REVERSED_PAIR]
        rid = paronym(x, y)
        db.execute(
            "UPDATE paronym_review_items SET reason=? WHERE id=?",
            (review_repairs.REVERSED_REASON, rid),
        )
        case = next(
            v for v in post("corrections").json()["items"] if v["kind"] == "contrast"
        )
        check(
            post(
                "correct", ticket=case["ticket"], page=None, confirmation=""
            ).status_code
            == 400,
            "Reversed contrast requires explicit confirmation",
        )
        answer = post(
            "correct", ticket=case["ticket"], page=None, confirmation=f"CORRECT {rid}"
        )
        check(
            answer.status_code == 200
            and tuple(
                db.execute(
                    "SELECT explanation,ai_explanation FROM lexeme_relations WHERE source_lexeme_id=? AND target_lexeme_id=?",
                    (x, y),
                ).fetchone()
            )
            == (case["new"], review_repairs.REVERSED_REASON),
            "Corrected contrast preserves the original AI text",
        )
        paronym_review.decide(rid, "undo")
    # Exercise the same CLI handlers as the networkless processing container.
    from dictionary import intelligent_jobs as jobs
    from dictionary.intelligent_cli import execute
    from django.core.files.uploadedfile import SimpleUploadedFile
    from lexicon_core.intelligent import read as read_json, save as write_json

    def cli(action, uid=None, **kwargs):
        return execute(dict(action=action, uid=uid, **kwargs))

    def refuses(func, message):
        try:
            func()
        except ValueError:
            check(True, message)
            return
        raise AssertionError(message)

    def start_auto(**extra):
        config = dict(model="fixture/astra", workers=2, **extra)
        uid = cli("run", config=config)["state"]["id"]
        staged = cli("resume", uid)
        check(
            staged["state"]["status"] == "review" and not staged["next"],
            "Offline CLI pauses for review",
        )
        return uid, cli("show", uid)

    def select(uid, screen, key, action="include"):
        return cli(
            "select",
            uid,
            base="none",
            revision=screen["state"]["revision"][:12],
            **{action: [key]},
        )

    def apply_one(uid, screen):
        return cli(
            "apply", uid, revision=screen["state"]["revision"], confirm="APPLY 1"
        )

    novel = family(word("тестинтеллект"))
    waiting = family(word("тестожидания"))
    save("families", 10, [(novel, "approve"), (waiting, "abstain")])
    original_reports = {x: x.read_bytes() for x in root.glob("*.json")}
    uid, screen = start_auto()
    key = f"families:{novel}"
    check(
        screen["state"]["summary"]["reused"]
        and key in screen["report"]["selected"]
        and db.execute(
            "SELECT status FROM family_review_items WHERE id=?", (novel,)
        ).fetchone()[0]
        == "pending",
        "Rehearse from prior votes without touching the original database",
    )
    refuses(
        lambda: cli(
            "apply", uid, revision=screen["state"]["revision"], confirm="APPLY 0"
        ),
        "Require exact typed count",
    )
    refuses(
        lambda: cli("apply", uid, revision="stale-review", confirm="APPLY 1"),
        "Require the exact plan revision",
    )
    screen = select(uid, screen, key)
    check(screen["state"]["count"] == 1, "Rehearse the selected subset")
    receipt = apply_one(uid, screen)["state"]
    check(
        receipt["applied"] == 1
        and receipt["backup"]
        and db.execute(
            "SELECT status FROM family_review_items WHERE id=?", (novel,)
        ).fetchone()[0]
        == "approved",
        "Backup and apply only the explicit CLI subset",
    )
    refuses(lambda: apply_one(uid, screen), "Completed CLI approval cannot be replayed")
    uid, screen = start_auto()
    key = f"families:{waiting}"

    def row(screen, key):
        return next(r for r in screen["report"]["rows"] if r["key"] == key)

    check(
        row(screen, key)["source"] == names[-1]
        and all(x.read_bytes() == v for x, v in original_reports.items()),
        "Additional family peers retain unchanged votes and all original reports",
    )
    db.execute(
        "UPDATE family_review_items SET reason='material change' WHERE id=?", (waiting,)
    )
    uid, screen = start_auto()
    check(not row(screen, key)["source"], "A material edit requires fresh assessment")
    refuses(
        lambda: cli(
            "select",
            uid,
            base="none",
            revision=screen["state"]["revision"],
            reject=[key],
            include=[key],
        ),
        "Block conflicting editor actions",
    )
    staged = select(uid, screen, key, "reject")
    check(
        staged["state"]["count"] == 1
        and row(cli("show", uid), key)["operation"] == "reject"
        and db.execute(
            "SELECT status FROM family_review_items WHERE id=?", (waiting,)
        ).fetchone()[0]
        == "pending",
        "Explicit editor choices require a new rehearsal and confirmation",
    )
    uid = cli("ask", uid, config=dict(model="fixture/astra", escalate=True))["state"][
        "id"
    ]
    check(
        cli("resume", uid)["next"]["phase"] == "infer",
        "Only opt-in CLI review requests AI",
    )
    folder = jobs.directory(uid)
    requests = read_json(folder / "input" / "tasks.json")
    answers = {
        t["token"]: dict(
            model="fixture/astra",
            references={},
            answer=dict(
                action="escalate",
                reason="Insufficient context",
                confidence="low",
                choice=None,
                text="",
            ),
        )
        for t in requests["tasks"]
    }
    write_json(jobs.output(folder) / "answers.json", answers)
    cli("done", uid)
    uid, screen = start_auto()
    check(
        row(screen, key)["advice"]["answer"]["action"] == "escalate"
        and screen["state"]["remaining"] == 0,
        "Reuse validated second opinions without another model call",
    )
    check(
        not cli("rebuild", uid)["next"]
        and any((jobs.directory(uid) / "history").glob("*.json")),
        "Rebuild retains the prior rehearsal",
    )
    child_id = word("тестсвязи")
    rid = family(child_id, parent=a)
    relation = db.execute(
        "INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,relation_type,notes) VALUES(?,?,'derivation','original')",
        (child_id, a),
    ).lastrowid

    def direction():
        return tuple(
            db.execute(
                "SELECT source_lexeme_id,target_lexeme_id,notes FROM lexeme_relations WHERE id=?",
                (relation,),
            ).fetchone()
        )

    save("families", 11, [(rid, "approve")])
    uid, screen = start_auto()
    key = f"families:{rid}"
    check(
        row(screen, key)["operation"] == "reverse"
        and key not in screen["report"]["selected"],
        "A stored reverse link requires individual selection",
    )
    screen = select(uid, screen, key)
    check(
        screen["state"]["count"] == 1 and direction() == (child_id, a, "original"),
        "Reverse rehearsal leaves original link intact",
    )
    apply_one(uid, screen)
    check(
        direction() == (a, child_id, "original"),
        "Reversal preserves original ID and notes",
    )
    family_api.decide(rid, "undo", "editor")
    check(
        direction() == (child_id, a, "original"),
        "Family undo restores the original direction",
    )

    def book(source):
        return execute(
            dict(
                action="book-import",
                config=dict(
                    model="fixture/astra",
                    book_model="fixture/base",
                    title="Test OCR",
                    workers=2,
                ),
            ),
            source,
        )

    refuses(
        lambda: book(SimpleUploadedFile("unsafe.zip", b"invalid")),
        "Reject malformed book archives before processing",
    )
    result = book(SimpleUploadedFile("text.md", b"Test OCR"))
    uid = result["state"]["id"]
    check(
        cli("resume", uid)["next"]["phase"] == "stage"
        and cli("done", uid)["next"]["phase"] == "rehearse",
        "All imports pass through the isolated promotion test",
    )
    book_info = dict(
        append_only=True,
        live_matches_baseline=True,
        revision="1" * 64,
        pages=1,
        sample=[],
        new_rows={},
        total_new_rows=2,
        uncertain_form_reviews=0,
    )
    write_json(jobs.output(jobs.directory(uid)) / "book.json", book_info)
    staged = cli("done", uid)
    check(
        staged["state"]["status"] == "import_review" and not staged["next"],
        "Rehearsal pauses for import approval",
    )
    refuses(
        lambda: apply_one(uid, staged), "Dictionary approval cannot authorize import"
    )
    publish = cli(
        "promote", uid, revision=staged["state"]["revision"], confirm="IMPORT Test OCR"
    )
    check(
        publish["next"] == dict(phase="publish", revision="1" * 64, workers=2),
        "Import permission binds only the rehearsed candidate",
    )
    cli("failed", uid)
    refuses(
        lambda: cli("resume", uid),
        "Interrupted publication requires explicit approval again",
    )
    uid, screen = start_auto(all_queues=True)
    check(
        len(screen["state"]["config"]["categories"]) == 8
        and cli("list")["runs"][0]["id"] == uid,
        "All eight queues work offline and appear in run history",
    )

    # Reproduce an older family proposal followed by a matching placement.
    # Only the placement was added after the first snapshot. Astra voted later.
    def placement(w):
        return families.save_member(
            db, fid, dict(lexeme_id=w, usage_note="Existing editor note")
        )

    dup_word = word("тестсохранения")
    duplicate = family(dup_word, parent=a)
    db.execute(
        "UPDATE family_review_items SET status='deferred',reviewer='prior' WHERE id=?",
        (duplicate,),
    )
    placement(dup_word)
    db.execute(
        "INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,relation_type) VALUES(?,?,'derivation')",
        (a, dup_word),
    )
    changed = word("тестисправленного")
    changed_id = family(changed)
    placement(changed)
    db.execute(
        "UPDATE lexemes SET lemma='тестисправленногоизменён' WHERE id=?", (changed,)
    )
    stale_word = word("тестустаревшего")
    stale_id = family(stale_word)
    db.execute(
        "UPDATE lexemes SET lemma='тестустаревшегоизменён' WHERE id=?", (stale_word,)
    )
    ordinary = family(word("тестобычного"))
    save(
        "families",
        12,
        [(n, "approve") for n in (duplicate, changed_id, stale_id, ordinary)],
    )
    records = jobs.plan.records

    def subset(connection, categories):
        for category, item, mark in records(connection, categories):
            if category == "families" and item["id"] in (
                duplicate,
                changed_id,
                stale_id,
                ordinary,
            ):
                yield category, item, mark

    def installed():
        return [
            db.execute("SELECT * FROM " + t + " ORDER BY id").fetchall()
            for t in ("word_families", "family_members", "lexeme_relations")
        ]

    before = installed()
    dkey = f"families:{duplicate}"
    with patch.object(jobs.plan, "records", subset):
        uid, screen = start_auto()
        check(
            screen["state"]["summary"]["ready"] == 1
            and screen["state"]["remaining"] == 0,
            "Changed ready candidate stays blocked and exact duplicates need no paid opinion",
        )
        # Simulate an old runner applying the strict check to both duplicates.
        strict = family_api.stale
        with patch.object(family_api, "stale", lambda db, item, **kw: strict(db, item)):
            failed = cli(
                "select",
                uid,
                base="none",
                revision=screen["state"]["revision"],
                include=[dkey, f"families:{changed_id}"],
            )["state"]
        check(
            failed["count"] == 0
            and sum(failed["blocked"].values()) == 2
            and failed["summary"]["ready"] == 1,
            "A zero selection explains every hold and cannot inflate ready totals",
        )
        uid, show = start_auto(backlog=True, escalate=True)
        batch = show["state"]
        check(
            batch["count"] == 2
            and sum(batch["blocked"].values()) == 2
            and set(show["report"]["selected"]) == {dkey, f"families:{ordinary}"}
            and batch["summary"]["ready"] == 2,
            "A new backlog review recovers old duplicate failures and skips material edits",
        )
        select(uid, show, dkey)
        show = cli("show", uid)
        check(
            installed() == before
            and db.execute(
                "SELECT status FROM family_review_items WHERE id=?", (duplicate,)
            ).fetchone()[0]
            == "deferred",
            "Trial and full ready checks never leak into live data",
        )
        check(
            apply_one(uid, show)["state"]["applied"] == 1
            and installed() == before
            and db.execute(
                "SELECT status FROM family_review_items WHERE id=?", (duplicate,)
            ).fetchone()[0]
            == "approved"
            and db.execute(
                "SELECT status FROM family_review_items WHERE id=?", (ordinary,)
            ).fetchone()[0]
            == "pending",
            "Duplicate approval only updates review history, preserving all membership, notes and links",
        )
        family_api.decide(duplicate, "undo", "editor")
        check(
            installed() == before
            and tuple(
                db.execute(
                    "SELECT status,reviewer FROM family_review_items WHERE id=?",
                    (duplicate,),
                ).fetchone()
            )
            == ("deferred", "prior"),
            "Undo returns the original deferred status without deleting the pre-existing membership",
        )

    # Simulate a completed first audit plus individual checkpoints from an
    # interrupted follow-up. No provider or real processing data is involved.
    def proposal(label, **fields):
        return family(word(label), **fields)

    parented = proposal("тестпотомок", parent=a)
    rejected = proposal("тестотказ")
    uncertain = proposal("тестсомнение")
    contested = proposal("тестразногласие", parent=a)
    corrected = proposal("тестприставка", prefix="на-", branch="наслово")
    group_word = word("тестгруппа")
    group = family(group_word)
    db.execute(
        "UPDATE family_review_items SET proposal_key=proposal_key||'-old' WHERE id=?",
        (group,),
    )
    peer = family(group_word)
    child = word("тестдобавить")
    supplemented = family(child, parent=a)
    placement(child)
    saved_membership = families.revision(db, child)["memberships"]
    pending_again = proposal("тестповторить")
    votes = [
        (parented, "approve"),
        (rejected, "reject"),
        (uncertain, "abstain"),
        (contested, "approve"),
        (corrected, "approve"),
        (group, "approve"),
        (peer, "approve"),
        (supplemented, "approve"),
        (pending_again, "abstain"),
    ]
    save("families", 13, votes)
    # Replaying an explanation must never imply whole-entry approval.
    x,y = word("тестпара"),word("тестпары")
    senses = [db.execute("INSERT INTO senses(lexeme_id,meaning) VALUES(?,?)",
                         (w,f"test meaning {w}")).lastrowid for w in (x,y)]
    pair = paronym(x,y)
    db.execute("UPDATE paronym_review_items SET source_sense_id=?,target_sense_id=? WHERE id=?",
               (*senses,pair))
    unscoped = paronym(word("тестнеясно"),word("тестясно"))
    annotated = paronym(word("тестзаметка"), word("тестзаметки"))
    db.execute(
        "UPDATE paronym_review_items SET notes='editor note' WHERE id=?", (annotated,)
    )
    save("paronyms", 13, [(pair, "abstain"), (annotated, "approve"), (unscoped,"approve")])
    ids = {"families": {i for i, _ in votes}, "paronyms": {pair, annotated, unscoped}}

    def outstanding(connection, categories):
        for category, item, mark in records(connection, categories):
            if item["id"] in ids.get(category, ()):
                yield category, item, mark

    def fkey(rid):
        return f"families:{rid}"

    with patch.object(jobs.plan, "records", outstanding):
        # Use the same task format generated by the older specialist review.
        config = dict(model="fixture/astra", categories=list(ids))
        raw, notes, context = jobs.plan.collect(db, config["categories"], {})
        initial = jobs.plan.inspect(db, raw, notes)
        for item in context.values():
            item["evidence"] = jobs.plan.evidence(db, item)
        tasks = {
            t["key"]: t for t in jobs.plan.tasks(initial, context, config["model"])
        }

        def checkpoint(key, action, text=""):
            token = tasks[key]["token"]
            write_json(
                settings.DATA_DIR / "intelligent-cache" / (token + ".json"),
                dict(
                    model=config["model"],
                    references={},
                    answer=dict(
                        action=action,
                        reason="Reviewed current example",
                        confidence="high",
                        choice=None,
                        text=text,
                    ),
                ),
            )

        checkpoint(fkey(contested), "reject")
        checkpoint(fkey(corrected), "correct")
        checkpoint(fkey(supplemented), "supplement")
        checkpoint(fkey(uncertain), "escalate")
        checkpoint(f"paronyms:{pair}", "correct", "тестпара differs from тестпары")
        inputs_before = inputs()
        uid, screen = start_auto(backlog=True, escalate=True)
        booked = {
            fkey(i) for i in [parented, rejected, corrected, group, supplemented]
        } | {f"paronyms:{pair}"}
        check(row(screen,f"paronyms:{unscoped}")["tier"] != "ready",
              "An unscoped vote cannot create a whole-entry link in the backlog")
        check(
            set(screen["report"]["selected"]) == booked
            and screen["state"]["count"] == len(booked) + 1
            and screen["state"]["remaining"] == 0
            and row(screen, fkey(peer))["tier"] == "grouped"
            and row(screen, fkey(contested))["advice"]["answer"]["action"] == "reject",
            "Replay saved votes and checkpoints, including grouped approvals, a rejection and exact corrections",
        )
        check(
            not db.execute(
                "SELECT 1 FROM lexeme_relations WHERE source_lexeme_id=? AND target_lexeme_id=?",
                (a, child),
            ).fetchone()
            and db.execute(
                "SELECT status FROM family_review_items WHERE id=?", (rejected,)
            ).fetchone()[0]
            == "pending",
            "Backlog rehearsal leaves the original database intact",
        )
        endpoint = "/api/review/backlog"

        def submit(client, **values):
            return json_request(client, "post", endpoint, values)

        check(
            anonymous.get(endpoint).status_code
            == reviewer.get(endpoint).status_code
            == 403
            and submit(reviewer, action="preview").status_code == 403,
            "Backlog previews are restricted to editors",
        )
        web = editor.get(endpoint).json()["batch"]
        check(
            web["id"] == uid
            and web["count"] == len(booked) + 1
            and sum(change["count"] for change in web["changes"]) == web["count"]
            and "digest" not in web
            and "config" not in web,
            "An editor can inspect the exact saved CLI selection including grouped decisions",
        )
        approval = dict(action="apply", ticket=web["ticket"], count=web["count"])
        check(
            submit(reviewer, **approval).status_code == 403
            and submit(editor, **dict(approval, count=1)).status_code == 400
            and submit(editor, **dict(approval, ticket=web["ticket"] + "x")).status_code
            == 400
            and submit(editor, **dict(approval, model="other")).status_code == 400
            and submit(editor, action="preview", escalate=True).status_code == 400
            and cli("status", uid)["state"]["status"] == "review",
            "Invalid tickets, changed counts and worker arguments cannot start a save",
        )
        # Web has no mount for processing credentials or raw worker checkpoints.
        raw_cache = settings.DATA_DIR / "intelligent-cache"
        hidden_cache = raw_cache.with_name("worker-only")
        raw_cache.rename(hidden_cache)
        try:
            receipt = submit(editor, **approval).json()["batch"]
        finally:
            hidden_cache.rename(raw_cache)
        result = cli("status", uid)
        check(
            receipt["applied"] == web["count"]
            and receipt["backup"]
            and editor.get(endpoint).json()["batch"] == receipt
            and submit(editor, **approval).status_code == 400
            and not read_json(jobs.directory(uid) / "intent.json")["actor"].startswith(
                "cli:"
            ),
            "Web save uses the real editor and cannot be replayed through the shared plan",
        )
        check(
            result["state"]["applied"] == len(booked) + 1
            and result["state"]["backup"]
            and db.execute(
                "SELECT status FROM family_review_items WHERE id=?", (rejected,)
            ).fetchone()[0]
            == "rejected"
            and db.execute(
                "SELECT count(*) FROM family_members WHERE lexeme_id=?", (group_word,)
            ).fetchone()[0]
            == 1
            and families.revision(db, child)["memberships"] == saved_membership
            and db.execute(
                "SELECT 1 FROM lexeme_relations WHERE source_lexeme_id=? AND target_lexeme_id=?",
                (a, child),
            ).fetchone()
            and db.execute(
                "SELECT notes FROM paronym_review_items WHERE id=?", (annotated,)
            ).fetchone()[0]
            == "editor note"
            and inputs() == inputs_before,
            "One confirmed save counts every item and preserves prior evidence and notes",
        )
        uid, screen = start_auto(backlog=True, escalate=True)
        check(
            screen["state"]["count"] == 0 and len(screen["report"]["rows"]) == 5,
            "Repeat operation leaves contested, uncertain, unscoped and editor-annotated items manual without paid calls",
        )
        newer = cli(
            "run", config=dict(model="fixture/newer", backlog=True, escalate=True)
        )["state"]["id"]
        check(
            cli("resume", newer)["next"]["phase"] == "infer"
            and fkey(pending_again)
            in {
                t["key"]
                for t in read_json(jobs.directory(newer) / "input" / "tasks.json")[
                    "tasks"
                ]
            },
            "An explicitly chosen different model can recheck the remaining manual queue",
        )
        family_api.decide(supplemented, "undo", "editor")
        check(
            families.revision(db, child)["memberships"] == saved_membership
            and not db.execute(
                "SELECT 1 FROM lexeme_relations WHERE source_lexeme_id=? AND target_lexeme_id=?",
                (a, child),
            ).fetchone(),
            "Undo removes only the new parent link",
        )

        # The browser cannot prepare, choose a model or silently replace a plan.
        import fcntl

        before = set(jobs.root().iterdir())
        check(
            editor.get(endpoint).json()["batch"]["status"] == "running"
            and submit(editor, action="preview").status_code == 400
            and set(jobs.root().iterdir()) == before,
            "A running CLI batch hides older plans and no browser request creates a run",
        )
        uid, screen = start_auto(backlog=True)
        old = editor.get(endpoint).json()["batch"]
        uid, screen = start_auto(backlog=True)
        new = editor.get(endpoint).json()["batch"]
        approval = dict(action="apply", ticket=new["ticket"], count=new["count"])
        check(
            new["id"] == uid
            and new["count"] == old["count"] == 1
            and submit(editor, **dict(approval, ticket=old["ticket"])).status_code == 400
            and cli("status", old["id"])["state"]["status"] == "review",
            "A stale tab cannot apply an older batch even if the new count is identical",
        )
        with (jobs.root() / "runner.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            check(
                submit(editor, **approval).status_code == 400
                and cli("status", uid)["state"]["status"] == "review",
                "Browser save respects the CLI installation lock",
            )
        db.execute(
            "UPDATE family_review_items SET reason='new evidence' WHERE id=?",
            (supplemented,),
        )
        check(
            submit(editor, **approval).status_code == 400
            and db.execute(
                "SELECT status FROM family_review_items WHERE id=?", (supplemented,)
            ).fetchone()[0] == "pending"
            and editor.get(endpoint).json()["batch"] == dict(id=uid, status="failed"),
            "Changed evidence prevents application and never revives an older batch",
        )
