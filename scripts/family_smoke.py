"""Exercise family permissions, stale edits, review and Undo on the smoke copy."""

import json
from lexicon_core import repair, families


def run(check, json_request, anonymous, reviewer, editor, connections):
    connection = connections["lexicon"]
    connection.ensure_connection()
    db = connection.connection
    created = []
    with connection.cursor() as cur:
        for lemma, pos in [("семействотест", "NOUN"), ("семейныйтест", "ADJF")]:
            cur.execute(
                "INSERT INTO lexemes(lemma,pos,human_status) VALUES(%s,%s,'kept')",
                [lemma, pos],
            )
            wid = cur.lastrowid
            created.append(wid)
            cur.execute(
                "INSERT INTO senses(lexeme_id,meaning) VALUES(%s,'Synthetic family meaning')",
                [wid],
            )
    a, b = created
    fid = None
    try:
        definition = {
            "family_key": "семействотест",
            "label": "Synthetic family",
            "description": "Synthetic modern root grouping",
        }
        for client in [anonymous, reviewer]:
            check(
                json_request(client, "post", "/api/families", definition).status_code
                == 403,
                "Only editors create word families",
            )
        response = json_request(editor, "post", "/api/families", definition)
        check(response.status_code == 201, "Editor creates an explicit word family")
        fid = response.json()["id"]
        base = f"/api/families/{fid}"
        membership = {
            "lexeme_id": a,
            "branch": "",
            "prefix": "",
            "usage_note": "Root noun",
        }
        check(
            json_request(editor, "post", base + "/members", membership).status_code
            == 201,
            "Editor assigns an existing dictionary word",
        )
        check(
            json_request(editor, "post", base + "/members", membership).status_code
            == 409,
            "Duplicate family membership is rejected",
        )
        check(
            json_request(
                reviewer, "post", base + "/members", {"lexeme_id": b}
            ).status_code
            == 403,
            "Reviewer cannot alter family membership",
        )
        public = anonymous.get(base).json()
        member = public["members"][0]
        check(
            public["members"][0]["lemma"] == "семействотест"
            and not public["relations"],
            "Family membership does not invent pairwise relations",
        )
        check(
            any(
                f["family_id"] == fid
                for f in anonymous.get(f"/api/lexemes/{a}").json()["families"]
            ),
            "Word detail links to its family",
        )
        check(
            anonymous.get("/api/families?q=семействотест").json()["total"] == 1,
            "Families are searchable by member words",
        )
        check(
            anonymous.get("/api/families?q=семействотест&singletons=0").json()["total"] == 0
            and anonymous.get("/api/families?q=семействотест&singletons=1").json()["total"] == 1
            and anonymous.get(base).status_code == 200,
            "The catalogue filter hides singleton families while direct links still work",
        )
        change = {
            **membership,
            "branch": "семействотест",
            "usage_note": "Human clarification",
            "revision": member["revision"],
        }
        check(
            json_request(
                editor, "put", base + f'/members/{member["id"]}', change
            ).status_code
            == 200,
            "Membership branch and usage are editable",
        )
        check(
            json_request(
                editor, "put", base + f'/members/{member["id"]}', change
            ).status_code
            == 400,
            "Stale membership edits cannot overwrite newer work",
        )
        changed = {
            **definition,
            "description": "Edited family description",
            "revision": public["revision"],
        }
        check(
            json_request(editor, "put", base, changed).status_code == 200,
            "Family definition is editable",
        )
        check(
            json_request(editor, "put", base, changed).status_code == 400,
            "Stale family definition edits are rejected",
        )
        source = {
            "key": str(b),
            "word": families.revision(db, b),
            "candidates": [families.word(db, a)],
            "families": repair.rows(
                db, "SELECT * FROM word_families WHERE id=?", (fid,)
            ),
        }
        proposal = {
            "family_key": "семействотест",
            "label": "Synthetic family",
            "description": "Synthetic root",
            "branch": "",
            "prefix": "",
            "usage_note": "Derived adjective",
            "parent_id": a,
            "reason": "Synthetic direct derivation proposal",
            "confidence": "medium",
        }
        with connection.cursor() as cur:
            cur.execute(
                "INSERT INTO family_review_items(proposal_key,lexeme_id,source_snapshot,payload,model,status,reason,created_at) VALUES(%s,%s,%s,%s,'fixture','pending','AI uncertainty',%s)",
                [
                    f"family-smoke-{b}",
                    b,
                    json.dumps(source),
                    json.dumps(proposal),
                    repair.now(),
                ],
            )
            rid = cur.lastrowid
        route = f"/api/family-review/{rid}/decision"
        check(
            anonymous.get("/api/family-review/next").status_code == 403
            and reviewer.get("/api/family-review/next").status_code == 403,
            "Family review is private to editors",
        )
        item = editor.get(f"/api/family-review/next?after={rid-1}").json()["item"]
        check(
            item["id"] == rid and not item["stale"],
            "Family review exposes a current structured suggestion",
        )
        check(
            json_request(editor, "patch", route, {"action": []}).status_code == 400,
            "Malformed family decisions return a client error",
        )
        check(
            json_request(editor, "patch", route, {"action": "defer"}).status_code
            == 200,
            "Family suggestion can be deferred",
        )
        counts = editor.get("/api/family-review/next?queue=deferred").json()
        hub = editor.get("/api/review/inbox").json()
        category = next(c for c in hub["categories"] if c["id"] == "families")
        check(
            category["deferred"] == counts["total"],
            "Family inbox and queue totals agree",
        )
        check(
            json_request(
                editor,
                "patch",
                route,
                {
                    "action": "approve",
                    "proposal": {**proposal, "parent_id": a + 100000},
                },
            ).status_code
            == 400,
            "Review cannot invent a derivation parent",
        )
        check(
            json_request(editor, "patch", route, {"action": "approve"}).status_code
            == 200,
            "Editor approves family membership and a direct derivation",
        )
        history = "/api/family-review/history"
        check(
            reviewer.get(history).status_code == 403
            and any(row["id"] == rid and row["status"] == "approved"
                    and "proposal" not in row for row in editor.get(history).json())
            and editor.get(f"{history}/{rid}").json()["item"]["id"] == rid,
            "Saved family assignments have compact history and exact details",
        )
        member_b = next(
            m for m in anonymous.get(base).json()["members"] if m["lexeme_id"] == b
        )
        check(
            member_b["reviewed"] == 1 and member_b["origin"] == "ai",
            "Reviewed AI membership retains its AI origin",
        )
        json_request(
            editor,
            "put",
            base + f'/members/{member_b["id"]}',
            {
                "lexeme_id": b,
                "usage_note": "Later human edit",
                "revision": member_b["revision"],
            },
        )
        check(
            json_request(editor, "patch", route, {"action": "undo"}).status_code == 400,
            "Family review Undo protects later human edits",
        )
        # Restore the exact approved record to exercise an ordinary guarded Undo.
        with connection.cursor() as cur:
            cur.execute(
                "SELECT created_records FROM family_review_items WHERE id=%s", [rid]
            )
            records = json.loads(cur.fetchone()[0])
            original = next(r["row"] for r in records if r["table"] == "family_members")
            cur.execute(
                "UPDATE family_members SET branch=%s,prefix=%s,usage_note=%s,origin=%s,model=%s,reviewed=%s WHERE id=%s",
                [
                    original[k]
                    for k in [
                        "branch",
                        "prefix",
                        "usage_note",
                        "origin",
                        "model",
                        "reviewed",
                        "id",
                    ]
                ],
            )
        check(
            json_request(editor, "patch", route, {"action": "undo"}).status_code == 200,
            "Guarded Undo removes only the family records created by approval",
        )
        check(
            not any(m["lexeme_id"] == b for m in anonymous.get(base).json()["members"]),
            "Undo preserves the pre-existing family and other memberships",
        )
        deleted = json_request(editor, "delete", base + f'/members/{member["id"]}', {})
        check(
            deleted.status_code == 200
            and anonymous.get("/api/families?q=семействотест").json()["total"] == 0,
            "Removed memberships disappear from family search",
        )
        check(
            json_request(
                editor, "post", "/api/recovery", {"id": deleted.json()["undo_id"]}
            ).status_code
            == 200,
            "Membership removal has recoverable Undo",
        )
    finally:
        with connection.cursor() as cur:
            cur.execute(
                "DELETE FROM family_review_items WHERE lexeme_id IN (%s,%s)", created
            )
            cur.execute(
                "DELETE FROM lexeme_relations WHERE source_lexeme_id IN (%s,%s) OR target_lexeme_id IN (%s,%s)",
                [*created, *created],
            )
            if fid:
                cur.execute("DELETE FROM family_members WHERE family_id=%s", [fid])
                cur.execute("DELETE FROM word_families WHERE id=%s", [fid])
            cur.execute("DELETE FROM senses WHERE lexeme_id IN (%s,%s)", created)
            cur.execute("DELETE FROM lexemes WHERE id IN (%s,%s)", created)
