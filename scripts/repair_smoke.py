"""Core repair API regressions; invoked only on smoke runner's disposable copy."""

import json
from django.contrib.auth.models import Permission
from django.conf import settings
from lexicon_core import repair


def check_public_reader(
    check, json_request, anonymous, reviewer, editor, sql, pdf_path
):
    """Exercise both directions with the same clients and URLs."""
    import hashlib
    from django.contrib.auth.models import User
    from django.test import Client, override_settings
    from django.urls import reverse
    from accounts.models import SiteOptions

    toggle = reverse(
        "admin:accounts_siteoptions_change", args=[SiteOptions.current().pk]
    )
    page = "/api/textbook-pages/1"
    index = "/api/books/1/pages"
    image_bytes = b"synthetic illustration"
    digest = hashlib.sha256(image_bytes).hexdigest()
    (settings.DATA_DIR / "source-media" / digest).write_bytes(image_bytes)
    image_id = sql.execute(
        """INSERT INTO source_media(book_id,page_id,source_key,digest,mime)
           VALUES(1,1,'picture.png',?,'image/png')""",
        (digest,),
    ).lastrowid
    image = f"/api/source-media/{image_id}"
    owner = Client(enforce_csrf_checks=True)
    owner.force_login(User.objects.create_superuser("reader-owner", password=None))
    staff = Client(enforce_csrf_checks=True)
    manager = User.objects.create_user("reader-staff", is_staff=True)
    staff.force_login(manager)
    check(not SiteOptions.current().public_books, "Reader defaults to private")

    # Admin templates should also render in CI without a collected static manifest.
    with override_settings(
        STORAGES={
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
            }
        }
    ):
        landing = owner.get(reverse("admin:accounts_siteoptions_changelist"))
        form = owner.get(toggle)
        check(
            landing.status_code == 302
            and landing.url == toggle
            and form.status_code == 200
            and b'name="public_books"' in form.content
            and b'name="registration_open"' in form.content,
            "Site options opens both access settings directly",
        )
        for client in (anonymous, reviewer, editor, staff):
            check(
                client.get(toggle).status_code in (302, 403),
                "Ordinary accounts cannot open site options",
            )
        manager.user_permissions.add(
            Permission.objects.get(
                content_type__app_label="accounts", codename="change_siteoptions"
            )
        )
        staff_form = staff.get(toggle)
        check(
            staff_form.status_code == 200
            and b'name="public_books"' not in staff_form.content
            and b'name="registration_open"' in staff_form.content,
            "Delegated registration access keeps public reading read-only",
        )

    def save(client, **fields):
        return client.post(
            toggle,
            {
                "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
                "_save": "Save",
                **fields,
            },
        )

    check(
        owner.post(toggle, {"public_books": "on"}).status_code == 403
        and json_request(
            owner, "post", "/api/book-access", {"public_books": True}
        ).status_code
        == 404
        and anonymous.get(image).status_code == 403,
        "CSRF is enforced and the former publishing API is absent",
    )
    check(
        save(staff, registration_open="on", public_books="on").status_code == 302
        and SiteOptions.current().registration_open
        and not SiteOptions.current().public_books,
        "Registration staff cannot publish books through submitted form fields",
    )
    for public in (True, False):
        fields = {"public_books": "on"} if public else {}
        response = save(owner, registration_open="on", **fields)
        check(
            response.status_code == 302
            and SiteOptions.current().public_books is public
            and SiteOptions.current().registration_open,
            "Admin saves book visibility independently of registration",
        )
        guest = anonymous.get("/api/auth/me").json()
        check(
            guest["public_books"] is public
            and not guest["can_review"]
            and not guest["can_edit"]
            and not guest["can_query"],
            "Public access grants reading alone",
        )
        for client in (anonymous, staff):
            expected = 200 if public else 403
            check(
                client.get(index).status_code == expected
                and client.get(page).status_code == expected
                and client.head(image).status_code == expected
                and client.get(image).status_code == expected,
                "Direct links, indexes and images respect the current switch",
            )
        if public:
            detail = anonymous.get(page, {"ocr_review": "1"}).json()
            check(
                detail["markdown"]
                and detail["images"]["picture.png"] == image
                and not detail["original_pdf"]
                and "source" not in detail
                and detail["highlight"] is None
                and anonymous.get(pdf_path).status_code == 404
                and anonymous.head(pdf_path).status_code == 404,
                "Public reader shows illustrations without originals or review metadata",
            )
        check(
            reviewer.get(page).json()["original_pdf"].startswith(pdf_path)
            and reviewer.get(index).status_code == 200,
            "Reviewers retain access in both modes",
        )

    save(staff)
    check(not SiteOptions.current().registration_open, "Restore registration default")


def run(check, json_request, anonymous, reviewer, editor, connections):
    db = connections["lexicon"]
    db.ensure_connection()
    sql = db.connection
    comparisons = "/api/review/senses"
    check(
        editor.get(comparisons).status_code == 200
        and all(
            client.get(comparisons).status_code == 403
            for client in (anonymous, reviewer)
        )
        and editor.post(comparisons).status_code in (403, 405),
        "Only editors can inspect sense comparisons and the web cannot start a job",
    )
    # A disposable worker report exercises the browser's exact filter and page shape.
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from django.test import override_settings

    with TemporaryDirectory() as tmp, override_settings(DATA_DIR=Path(tmp)):
        location = Path(tmp) / "processing-status" / "learner"
        location.mkdir(parents=True)
        (location / "latest.json").write_text(json.dumps({"mode": "pilot"}))
        item = dict(id=643, lemma="русско-китайский", hold="Pending", before=[{}, {}])
        (location / "pilot.json").write_text(
            json.dumps(dict(mode="pilot", rows=[item]))
        )
        data = editor.get(comparisons, {"q": "643", "filter": "held"}).json()
        check(
            data["rows"] == [item]
            and data["matches"] == 1
            and not editor.get(comparisons, {"filter": "complex"}).json()["rows"],
            "Sense comparison respects the entry and review filters",
        )
        sample = dict(
            item,
            comparable=True,
            judgment=dict(prefer="C"),
            selection="hold",
            queued=True,
        )
        (location / "previous.json").write_text(
            json.dumps(dict(mode="pilot", rows=[sample]))
        )

        def filtered(kind):
            return editor.get(comparisons, {"mode": "previous", "filter": kind}).json()

        check(
            filtered("prefer-C")["rows"] == [sample]
            and filtered("queue")["previous"]
            and not filtered("ready")["matches"],
            "Model preference and eligibility stay separate for archived pilots",
        )
    # Attachments share the full textbook permission boundary, including HEAD.
    import hashlib

    media_bytes = b"%PDF-1.4\nSynthetic protected media fixture\n%%EOF"
    digest = hashlib.sha256(media_bytes).hexdigest()
    media_dir = settings.DATA_DIR / "source-media"
    media_dir.mkdir(exist_ok=True)
    (media_dir / digest).write_bytes(media_bytes)
    mid = sql.execute(
        "INSERT INTO source_media(book_id,source_key,digest,mime) VALUES(1,'original.pdf',?,'application/pdf')",
        (digest,),
    ).lastrowid
    media_path = f"/api/source-media/{mid}"
    check(
        anonymous.get(media_path).status_code == 403
        and anonymous.head(media_path).status_code == 403,
        "Protected source attachment cannot be read anonymously, including HEAD",
    )
    attachment = reviewer.get(media_path)
    check(
        attachment.status_code == 200
        and b"".join(attachment.streaming_content) == media_bytes
        and attachment["X-Content-Type-Options"] == "nosniff",
        "Authorized reviewer can read protected original PDF",
    )
    attachment.close()
    db.ensure_connection()
    sql = db.connection
    check(
        reviewer.get("/api/textbook-pages/1")
        .json()["original_pdf"]
        .startswith(media_path),
        "Reader links to the protected original PDF",
    )
    check_public_reader(
        check, json_request, anonymous, reviewer, editor, sql, media_path
    )
    sql.execute("UPDATE source_media SET digest=? WHERE id=?", ("../outside", mid))
    check(
        reviewer.get(media_path).status_code == 404,
        "Unsafe media path cannot reach the filesystem",
    )
    created = json_request(
        editor, "post", "/api/lexemes", {"lemma": "тестремонта", "pos": "NOUN"}
    )
    check(created.status_code == 201, "Repair fixture entry created through editor API")
    wid = created.json()["id"]
    check_review_highlights(check, anonymous, reviewer, sql, wid)
    cid = sql.execute(
        "INSERT INTO constructions(pattern,pattern_key,meaning,human_status,created_at) VALUES('тест X','repair-synthetic','synthetic schema','followup',datetime('now'))"
    ).lastrowid
    sql.execute(
        "INSERT INTO construction_expression_links VALUES(?,?,?)",
        (cid, wid, "Synthetic link"),
    )
    check(
        not anonymous.get(f"/api/lexemes/{wid}").json()["constructions"],
        "Unpublished construction cannot leak through reciprocal discovery",
    )
    sql.execute("UPDATE constructions SET human_status='kept' WHERE id=?", (cid,))
    check(
        anonymous.get(f"/api/lexemes/{wid}").json()["constructions"][0]["id"] == cid,
        "Published construction has a reciprocal stable entry link",
    )
    route = f"/api/lexemes/{wid}"
    meaning = json_request(
        editor, "post", route + "/senses", {"meaning": "synthetic repair meaning"}
    ).json()["id"]
    pattern = json_request(
        editor, "post", route + f"/senses/{meaning}/patterns", {"pattern": "тест чего?"}
    ).json()["id"]
    example = json_request(
        editor,
        "post",
        route + f"/senses/{meaning}/examples",
        {
            "russian": "Это тест ремонта.",
            "english": "This is a repair test.",
            "pattern_ids": [pattern],
        },
    )
    check(
        example.status_code == 201,
        "Manual example can explicitly demonstrate a same-meaning pattern",
    )
    eid = example.json()["id"]
    repair.set_origin(sql, "examples", eid, "ai", "synthetic/model")
    from lexicon_core import learner

    with TemporaryDirectory() as tmp, override_settings(DATA_DIR=Path(tmp)):
        location = Path(tmp) / "processing-status" / "learner"
        rev = "a" * 64
        folder = location / "releases" / rev
        folder.mkdir(parents=True)
        (location / "active.json").write_text(json.dumps(dict(revision=rev)))
        snap = learner.snapshots(sql, wid)[wid]
        card = dict(
            schema=learner.SCHEMA,
            source=repair.fingerprint(snap),
            groups=[dict(ids=[meaning])],
        )
        (folder / f"{wid}.json").write_text(json.dumps(card))
        check(
            "learner_groups" not in anonymous.get(route).json(),
            "Manual meanings retain their original cards",
        )
    response = anonymous.get(route).json()
    value = response["senses"][0]["examples"][0]
    check(
        value["origin"] == "ai" and value["pattern_ids"] == [pattern],
        "AI origin and pattern mapping are serialized",
    )
    sql.execute(
        "INSERT INTO senses(lexeme_id,meaning,active) VALUES(?,'ARCHIVED REPAIR SENTINEL',0)",
        (wid,),
    )
    check(
        all(s["active"] for s in reviewer.get(route).json()["senses"]),
        "Normal entry response excludes archived content even for reviewers",
    )
    bad = json_request(
        editor,
        "patch",
        route,
        {
            "metadata": {
                "expansion": "Развёрнутая форма",
                "reading": "По буквам",
                "category": "Noun",
            }
        },
    )
    check(
        bad.status_code == 200
        and anonymous.get(route).json()["metadata"]["expansion"] == "Развёрнутая форма",
        "Structured expansion and reading survive editing",
    )
    check(
        anonymous.get("/api/content-review").status_code == 403,
        "Optional proofreading is permission-gated",
    )
    first = reviewer.get("/api/content-review").json()["item"]
    record = {
        "table": first["table"],
        "id": first["id"],
        "fingerprint": first["fingerprint"],
    }
    check(
        json_request(
            reviewer, "patch", "/api/content-review", {**record, "fingerprint": "stale"}
        ).status_code
        == 400,
        "Proofreading rejects a stale content fingerprint",
    )
    check(
        json_request(reviewer, "patch", "/api/content-review", record).status_code
        == 200,
        "Reviewer can mark one record reviewed",
    )
    check(
        json_request(
            reviewer, "patch", "/api/content-review", {**record, "action": "undo"}
        ).status_code
        == 200,
        "Reviewer can undo their proofreading decision",
    )
    deleted = json_request(reviewer, "delete", route, {})
    check(deleted.status_code == 200, "Review deletion uses private recovery")
    undo_id = deleted.json()["undo_id"]
    check(
        editor.get(route).status_code == 404
        and anonymous.get(route).status_code == 404,
        "Deleted entry is unavailable to public and editor routes",
    )
    check(
        editor.get("/api/lexemes?q=тестремонта&status=all").json()["total"] == 0,
        "Deleted entry cannot be found in privileged search",
    )
    check(anonymous.get("/api/recovery").status_code == 403, "Recovery is not public")
    recreated = json_request(
        editor, "post", "/api/lexemes", {"lemma": "тестремонта", "pos": "NOUN"}
    )
    check(recreated.status_code == 400, "Deleted identity cannot silently be recreated")
    restored = json_request(reviewer, "post", "/api/recovery", {"id": undo_id})
    check(
        restored.status_code == 200 and anonymous.get(route).status_code == 200,
        "Undo restores the same entry and URL",
    )
    check(
        anonymous.get(route).json()["senses"][0]["examples"][0]["pattern_ids"]
        == [pattern],
        "Undo restores example-pattern associations",
    )
    check(
        editor.get("/api/processing-status").status_code == 403,
        "Editor has no implicit processing permission",
    )
    permission = Permission.objects.get(
        codename="view_processing", content_type__app_label="accounts"
    )
    user = editor.session.get("_auth_user_id")
    from django.contrib.auth.models import User

    identity = User.objects.get(pk=user)
    identity.user_permissions.add(permission)
    status_dir = settings.DATA_DIR / "processing-status"
    status_dir.mkdir(exist_ok=True)
    (status_dir / "stale.json").write_text(
        json.dumps(
            {
                "id": "stale",
                "state": "running",
                "updated_at": 0,
                "completed": 7,
                "total": 10,
                "events": [],
            }
        )
    )
    check(
        editor.get("/api/processing-status").status_code == 200,
        "Explicit processing observer can read sanitized status",
    )
    check(
        editor.get("/api/processing-status").json()["runs"][0]["state"]
        == "stopped_or_unreachable",
        "Dead worker heartbeat is never presented as still running",
    )
    identity.user_permissions.remove(permission)
    check(
        editor.get("/api/processing-status").status_code == 403,
        "Revoked processing permission takes effect immediately",
    )
    # Generic proposals use the same stale-input and guarded-Undo contracts.
    from lexicon_core.review_schema import RELATIONSHIP_SCHEMA as SCHEMA

    sql.executescript(SCHEMA)
    peer = 3
    if peer == wid:
        peer = 1
    sql.execute(
        "INSERT INTO lexeme_pages(lexeme_id,page_id,surface,context,count) VALUES(?,1,?,?,1)",
        (wid, "тестремонта", "Это тест ремонта."),
    )
    snapshot = json.dumps(
        repair.pair_evidence(sql, wid, peer), ensure_ascii=False, sort_keys=True
    )
    cursor = sql.execute(
        "INSERT INTO relationship_review_items(proposal_key,book_id,source_lexeme_id,target_lexeme_id,relation_type,reason,created_at,source_snapshot) VALUES('repair-smoke',1,?,?,'related','synthetic',datetime('now'),?)",
        (wid, peer, snapshot),
    )
    pid = cursor.lastrowid
    path = f"/api/relationship-review/{pid}/decision"
    sql.execute(
        "UPDATE senses SET description='Changed after staging' WHERE id=?", (meaning,)
    )
    check(
        json_request(editor, "patch", path, {"action": "approve"}).status_code == 400,
        "Generic relationship approval rejects changed meaning text",
    )
    sql.execute("UPDATE senses SET description='' WHERE id=?", (meaning,))
    check(
        json_request(editor, "patch", path, {"action": "approve"}).status_code == 200,
        "Generic relationship approves current source snapshot",
    )
    check(
        json_request(editor, "patch", path, {"action": "undo"}).status_code == 200,
        "Generic relationship approval has guarded Undo",
    )

    second = sql.execute(
        "INSERT INTO senses(lexeme_id,meaning) VALUES(?, 'smoke evidence')", (peer,)
    ).lastrowid
    old = sql.execute(
        "INSERT INTO lexeme_relations(source_lexeme_id,target_lexeme_id,relation_type,source_sense_id,target_sense_id,notes) VALUES(?,?,'synonym',?,?,'retain me')",
        (peer,wid,second,meaning)
    ).lastrowid
    unified_id = 2 * sql.execute(
        "INSERT INTO relationship_review_items(proposal_key,book_id,source_lexeme_id,target_lexeme_id,relation_type,reason,created_at,source_snapshot) VALUES('unified-smoke',1,?,?,'paronym','Test',datetime('now'),?)",
        (wid,peer,snapshot)
    ).lastrowid
    manual_url = f"/api/link-review/{unified_id}/decision"
    card = editor.get(f"/api/link-review/next?kind=paronym&after={unified_id-1}").json()["item"]
    check(card["stale"] and card["id"]==unified_id and
          json_request(editor,"patch",manual_url,{"action":"approve"}).status_code==400,
          "Recovered meanings require explicit selection on a stale book proposal")
    response = json_request(editor,"patch",manual_url,{"action":"approve","scope":[meaning,second],
        "revision":card["revision"]})
    check(response.status_code==200 and
          not sql.execute("SELECT 1 FROM lexeme_relations WHERE id=? AND relation_type='synonym'",(old,)).fetchone()
          and editor.get(f"/api/link-review/history/{unified_id}").json()["item"]["selected_meanings"][1]=="smoke evidence",
          "Legacy paronym records retain the explicit scope chosen after recovery")
    check(json_request(editor,"patch",manual_url,{"action":"undo","expected_status":"approved"}).status_code==200
          and sql.execute("SELECT notes FROM lexeme_relations WHERE id=?",(old,)).fetchone()[0]=="retain me",
          "Undo restores the original scoped synonym and notes")
    sql.execute("DELETE FROM relationship_review_items WHERE proposal_key='unified-smoke'")
    sql.execute("DELETE FROM lexeme_relations WHERE id=?",(old,))
    sql.execute("DELETE FROM senses WHERE id=?",(second,))

    # This runner also copies real dictionaries, which may already have
    # deferred work. Measure that baseline and address our own new fixtures
    # explicitly; never assume five fixtures are the whole queue.
    previous = editor.get("/api/relationship-review/next?queue=deferred").json()
    previous_total = previous["total"]
    previous_first = previous["item"]["id"] if previous["item"] else None
    previous_max = sql.execute(
        "SELECT COALESCE(MAX(id),0) FROM relationship_review_items"
    ).fetchone()[0]
    deferred_ids = []
    for index in range(5):
        deferred_ids.append(
            sql.execute(
                "INSERT INTO relationship_review_items(proposal_key,book_id,source_lexeme_id,target_lexeme_id,relation_type,reason,review_status,created_at,source_snapshot) VALUES(?,1,?,?,'related','Deferred fixture','deferred',datetime('now'),?)",
                (
                    f"deferred-regression-{index}",
                    wid,
                    peer,
                    "{broken snapshot" if index == 0 else snapshot,
                ),
            ).lastrowid
        )
    deferred = editor.get(
        f"/api/relationship-review/next?queue=deferred&after={previous_max}"
    )
    check(
        deferred.status_code == 200,
        "A malformed legacy snapshot does not block the deferred queue",
    )
    check(
        deferred.json()["total"] == previous_total + 5
        and deferred.json()["item"]["id"] == deferred_ids[0]
        and deferred.json()["item"]["stale"],
        "Deferred relationship queue preserves existing work and exposes the new stale fixture",
    )
    wrapped = editor.get(
        f"/api/relationship-review/next?queue=deferred&after={deferred_ids[-1]}"
    )
    check(
        wrapped.status_code == 200
        and wrapped.json()["item"]["id"]
        == (previous_first if previous_first is not None else deferred_ids[0]),
        "Deferred relationship cursor wraps to the first available proposal, including existing work",
    )
    inbox = editor.get("/api/review/inbox").json()
    category = next(row for row in inbox["categories"] if row["id"] == "relationships")
    check(
        category["deferred"] == editor.get("/api/link-review/next?queue=deferred").json()["total"]
        and all(row["id"] != "paronyms" for row in inbox["categories"]),
        "Relationship inbox and deferred queue use the same count",
    )
    decision = json_request(
        editor,
        "patch",
        f"/api/relationship-review/{deferred_ids[0]}/decision",
        {"action": "reject"},
    )
    check(
        decision.status_code == 200
        and editor.get("/api/relationship-review/next?queue=deferred").json()["total"]
        == previous_total + 4,
        "A stale deferred proposal remains rejectable and the queue advances",
    )

    history = "/api/relationship-review/history"
    detail = f"{history}/{deferred_ids[0]}"
    check(
        all(client.get(url).status_code == 403 for url in (history, detail)
            for client in (anonymous, reviewer)),
        "Decision lists and details are restricted to editors",
    )
    rows = editor.get(history).json()
    saved = next(row for row in rows if row["id"] == deferred_ids[0])
    check(
        saved["status"] == "rejected" and saved["kind"] == "related"
        and set(saved) == {"id", "source", "target", "status", "kind", "decided_at"}
        and not any(row["id"] in deferred_ids[1:] for row in rows)
        and editor.get(detail).json()["item"]["id"] == deferred_ids[0],
        "History lists compact decisions and opens the exact pair on demand",
    )
    path = f"/api/relationship-review/{deferred_ids[0]}/decision"
    check(
        json_request(editor, "patch", path, {"action": "undo", "expected_status": "approved"}).status_code == 400
        and editor.get(detail).json()["item"]["review_status"] == "rejected",
        "A stale history tab cannot undo a different decision",
    )
    check(
        json_request(editor, "patch", path, {"action": "undo", "expected_status": "rejected"}).json()["status"] == "deferred"
        and editor.get(detail).status_code == 404
        and all(r["id"] != deferred_ids[0] for r in editor.get(history).json()),
        "Undo removes that decision and a stale link never opens a different proposal",
    )


def check_review_highlights(check, anonymous, reviewer, sql, word_id):
    """Review highlights stay bound to source records, without requiring a lexeme."""
    book_id = sql.execute(
        "INSERT INTO books(title,edition) VALUES(?,'synthetic')",
        (f"Review highlight fixture {word_id}",),
    ).lastrowid
    passage = "Проверка тестремонта. Затем он взял и прочитал письмо."
    markdown = "начало " * 100 + passage + " конец" * 100
    page_id = sql.execute(
        "INSERT INTO pages(book_id,pdf_page,printed_page,markdown,source) VALUES(?,1,1,?,'synthetic')",
        (book_id, markdown),
    ).lastrowid
    other_page = sql.execute(
        "INSERT INTO pages(book_id,pdf_page,printed_page,markdown,source) VALUES(?,2,2,?,'synthetic')",
        (book_id, markdown),
    ).lastrowid
    sql.execute(
        "INSERT INTO lexeme_pages VALUES(?,?,? ,?,1)",
        (word_id, page_id, "тестремонта", passage),
    )
    review_id = sql.execute(
        "INSERT INTO reviews(book_id,surface,analyses_json,status) VALUES(?,'взял','[]','needs_review')",
        (book_id,),
    ).lastrowid
    sql.execute(
        "INSERT INTO surface_pages(page_id,surface,context,count) VALUES(?,'взял',?,1)",
        (page_id, passage),
    )
    construction_id = sql.execute(
        "INSERT INTO constructions(pattern,pattern_key,meaning,human_status,created_at) VALUES('взять и X',?,'sudden action','unreviewed',datetime('now'))",
        (f"highlight-construction-{word_id}",),
    ).lastrowid
    sql.execute(
        "INSERT INTO construction_attestations(construction_id,page_id,surface) VALUES(?,?,'взял и')",
        (construction_id, page_id),
    )
    route = f"/api/textbook-pages/{page_id}"
    word = reviewer.get(route, {"word": word_id, "surface": "тестремонта"})
    check(
        word.status_code == 200
        and word.json()["highlight"]["surface"] == "тестремонта",
        "Word-review highlights retain their saved lexical evidence",
    )
    ocr = reviewer.get(route, {"ocr_review": review_id, "surface": "взял"})
    check(
        ocr.status_code == 200
        and ocr.json()["highlight"] == {"surface": "взял", "context": passage},
        "OCR review can highlight a saved form before lexical admission",
    )
    construction = reviewer.get(
        route, {"construction": construction_id, "surface": "взял и"}
    )
    check(
        construction.status_code == 200
        and construction.json()["highlight"]["surface"] == "взял и"
        and "прочитал письмо" in construction.json()["highlight"]["context"],
        "Construction review highlights its attested phrase with source context",
    )
    sources = reviewer.get(
        "/api/constructions", {"id": construction_id, "status": "all"}
    ).json()["items"][0]["sources"]
    check(
        sources[0]["surface"] == "взял и"
        and "прочитал письмо" in sources[0]["context"]
        and len(sources[0]["context"]) < 400
        and "markdown" not in sources[0],
        "Construction evidence exposes a bounded excerpt, not the full source page",
    )
    for source, value, surface in [
        ("ocr_review", review_id, "взял"),
        ("construction", construction_id, "взял и"),
    ]:
        check(
            anonymous.get(route, {source: value, "surface": surface}).status_code
            == 403,
            f"{source} highlight links retain full-page permission checks",
        )
        wrong_page = reviewer.get(
            f"/api/textbook-pages/{other_page}", {source: value, "surface": surface}
        )
        forged_surface = reviewer.get(
            route, {source: value, "surface": "неподтверждённый текст"}
        )
        check(
            wrong_page.status_code == 200
            and wrong_page.json()["highlight"] is None
            and forged_surface.json()["highlight"] is None,
            f"{source} highlights cannot invent evidence on another page or for another surface",
        )
