"""Persistent book provenance, independent of curated textbook evidence.

Raw provenance records why a book was associated with an entry. Public
membership uses accepted contextual evidence or a separately validated witness.
"""

import json
import re
from .russian_text import ocr_stress, citation_text
from .word_usage import compatible, context_conflict

TABLE = "lexeme_book_refs"
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS lexeme_book_refs(
       lexeme_id INTEGER NOT NULL REFERENCES lexemes(id) ON DELETE CASCADE,
       page_id INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
       surface TEXT NOT NULL,
       kind TEXT NOT NULL CHECK(kind IN ('import','derived')),
       PRIMARY KEY(lexeme_id,page_id,surface,kind))""",
    "CREATE INDEX IF NOT EXISTS lexeme_book_refs_page ON lexeme_book_refs(page_id,lexeme_id)",
    """CREATE TRIGGER IF NOT EXISTS book_ref_evidence AFTER INSERT ON lexeme_pages
       BEGIN INSERT OR IGNORE INTO lexeme_book_refs VALUES(NEW.lexeme_id,NEW.page_id,NEW.surface,'import'); END""",
    """CREATE TRIGGER IF NOT EXISTS book_ref_candidate AFTER INSERT ON _rx_evidence_candidates
       BEGIN INSERT OR IGNORE INTO lexeme_book_refs VALUES(NEW.lexeme_id,NEW.page_id,NEW.surface,'import'); END""",
)


def has_table(db, name=TABLE):
    return bool(
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
    )


# A reviewed place sense belongs in geography searches. It does not turn
# namesakes into geographical evidence or create an exclusive name label.
REVIEWED_PLACES = """
    SELECT DISTINCT c.lexeme_id AS id,'geography' AS kind
    FROM lexeme_book_checks c JOIN lexemes l ON l.id=c.lexeme_id
    JOIN pages p ON p.id=c.page_id
    WHERE c.model='reviewed-place' AND c.decision='present'
    AND l.human_status!='hidden' AND l.pos='NOUN' AND c.pos=l.pos
    AND c.lemma=l.lemma AND c.entry_type=l.entry_type AND c.page_text=p.markdown
    AND length(c.proof)>0 AND instr(p.markdown,c.proof)>0
    AND c.meanings=(SELECT json_group_array(json_array(id,meaning,description))
        FROM (SELECT id,meaning,description FROM senses
              WHERE lexeme_id=c.lexeme_id AND active=1 ORDER BY id))
    AND EXISTS(SELECT 1 FROM lexeme_book_occurrences o
        WHERE (o.lexeme_id,o.page_id,o.surface)=(c.lexeme_id,c.page_id,c.surface))
"""


# Shared by the public query and the offline processor. A normal reading
# or an independent new reference must be able to reopen a name-only entry.
ASIDE_KINDS = {"organization", "person", "title"}
USAGE_COVERAGE = """(SELECT json_group_array(json_array(page_id,surface))
    FROM (SELECT page_id,surface FROM lexeme_book_occurrences
          WHERE lexeme_id=l.id ORDER BY page_id,surface))"""


def name_kinds(db):
    if not has_table(db, "lexeme_names"):
        return {}
    labels = dict(db.execute("""
        SELECT l.id,n.kind FROM lexemes l JOIN lexeme_names n ON n.lexeme_id=l.id
        AND (l.lemma,l.pos,l.entry_type)=(n.lemma,n.pos,n.entry_type)
        WHERE n.kind='geography' OR (l.human_status!='kept' AND l.notes=''
          AND NOT EXISTS(SELECT 1 FROM senses WHERE lexeme_id=l.id)
          AND NOT EXISTS(SELECT 1 FROM lexeme_book_occurrences WHERE lexeme_id=l.id))
    """))
    if has_table(db, "_rx_usage_labels"):
        labels.update(db.execute(f"""
            SELECT l.id,u.kind FROM _rx_usage_labels u JOIN lexemes l ON l.id=u.lexeme_id
            JOIN pages p ON p.id=u.page_id
            WHERE (l.lemma,l.pos,l.entry_type)=(u.lemma,u.pos,u.entry_type)
              AND instr(p.markdown,u.witness)>0 AND length(u.witness)>0
              AND u.meanings=(SELECT json_group_array(json_array(id,meaning,description))
                  FROM (SELECT id,meaning,description FROM senses
                    WHERE lexeme_id=l.id AND active=1 ORDER BY id))
              AND (u.kind='geography' OR (l.human_status!='kept' AND l.notes=''
                  AND u.coverage={USAGE_COVERAGE}))
        """))
    labels.update(db.execute(REVIEWED_PLACES))
    if has_table(db, ATTESTATIONS):
        labels.update(db.execute("""SELECT DISTINCT lexeme_id,'geography'
            FROM _rx_current_attestations WHERE method='geography'"""))
    return labels


def set_aside(db):
    return {wid for wid, kind in name_kinds(db).items() if kind in ASIDE_KINDS}


def table(db):
    """Old frozen workspaces keep their original selection and batch order."""
    # Lexical processing retains its broad admitted vocabulary scope; never
    # use this helper for public page claims. Old snapshots are unchanged.
    return TABLE if has_table(db) else "lexeme_pages"


def derived(db):
    if not has_table(db):
        return 0
    changed = db.execute("""INSERT OR IGNORE INTO lexeme_book_refs
        SELECT c.word_id,r.page_id,c.surface,'derived'
        FROM expression_components c JOIN lexeme_book_refs r ON r.lexeme_id=c.expression_id
        WHERE r.kind='import'""").rowcount
    if has_table(db, "participial_links"):
        changed += db.execute("""INSERT OR IGNORE INTO lexeme_book_refs
            SELECT pl.verb_id,r.page_id,r.surface,'derived'
            FROM participial_links pl JOIN lexeme_book_refs r ON r.lexeme_id=pl.participle_id
            WHERE r.kind='import'""").rowcount
    return changed


def install(db):
    """Versioned, deterministic and additive. Never republish removed excerpts."""
    for sql in SCHEMA:
        db.execute(sql)
    imported = 0
    for name in ("lexeme_pages", "_rx_evidence_candidates", "_rx_evidence"):
        if not has_table(db, name):
            continue
        # Adjudications are deliberately retained even when an excerpt was
        # rejected; use them only as provenance, never as evidence.
        imported += db.execute(f"""INSERT OR IGNORE INTO lexeme_book_refs
            SELECT l.id,r.page_id,r.surface,'import' FROM {name} r
            JOIN lexemes l ON l.id=r.lexeme_id
            JOIN pages p ON p.id=r.page_id WHERE l.human_status!='hidden'""").rowcount
        if has_table(db, "lexeme_redirects"):
            imported += db.execute(f"""INSERT OR IGNORE INTO lexeme_book_refs
                SELECT l.id,r.page_id,r.surface,'import' FROM {name} r
                JOIN lexeme_redirects d ON d.old_id=r.lexeme_id
                JOIN lexemes l ON l.id=d.new_id JOIN pages p ON p.id=r.page_id
                WHERE l.human_status!='hidden'""").rowcount
    # Legacy quality removal records contain the exact old page and form.
    # Only quality-audit removals, not unrelated manual deletions.
    if has_table(db, "_rx_recovery"):
        for (raw,) in db.execute("""SELECT snapshot FROM _rx_recovery
                WHERE subject='lexeme_pages' AND actor='quality-audit'"""):
            for record in json.loads(raw).get("lexeme_pages", []):
                link = record["values"]
                imported += db.execute(
                    """INSERT OR IGNORE INTO lexeme_book_refs
                    SELECT l.id,p.id,?,'import' FROM lexemes l JOIN pages p ON p.id=?
                    WHERE l.id=COALESCE((SELECT new_id FROM lexeme_redirects WHERE old_id=?),?)
                    AND l.human_status!='hidden'""",
                    (
                        link["surface"],
                        link["page_id"],
                        link["lexeme_id"],
                        link["lexeme_id"],
                    ),
                ).rowcount
    # An admitted form is an association with the book, not a disambiguated
    # occurrence on every page. Match the saved identity, not bare spelling.
    words = {
        (lemma, pos): (wid, kind)
        for wid, lemma, pos, kind in db.execute(
            "SELECT id,lemma,pos,entry_type FROM lexemes WHERE human_status!='hidden'"
        )
    }
    aliases = {"INFN": "VERB", "VERB": "INFN", "PRON": "NPRO", "NPRO": "PRON"}
    pages = {}
    for book, surface, page in db.execute("""SELECT p.book_id,sp.surface,p.id
        FROM surface_pages sp JOIN pages p ON p.id=sp.page_id"""):
        pages.setdefault((book, surface), []).append(page)
    malformed = 0
    for book, surface, raw in db.execute(
        "SELECT book_id,surface,entries_json FROM reviews WHERE status='admitted'"
    ):
        try:
            entries = json.loads(raw)
        except (ValueError, TypeError):
            malformed += 1
            continue
        if not isinstance(entries, list):
            malformed += 1
            continue
        for entry in entries:
            if (
                not isinstance(entry, list)
                or len(entry) < 2
                or not all(isinstance(x, str) for x in entry[:2])
            ):
                malformed += 1
                continue
            lemma, pos = entry[:2]
            match = words.get((lemma, pos)) or words.get((lemma, aliases.get(pos)))
            if not match or (len(entry) >= 3 and entry[2] != match[1]):
                continue
            imported += db.executemany(
                "INSERT OR IGNORE INTO lexeme_book_refs VALUES(?,?,?,'import')",
                [(match[0], page, surface) for page in pages.get((book, surface), [])],
            ).rowcount
    membership = install_membership(db)
    return {
        **membership,
        "import_references_added": imported,
        "derived_references_added": derived(db),
        "malformed_admissions_skipped": malformed,
    }


def report(db):
    """Counts for filters and diagnostic followup, with no claim of exact corpus coverage."""
    if not has_table(db):
        raise RuntimeError("Deploy the book reference schema upgrade first")
    without_source, unconfirmed = db.execute("""
        SELECT COUNT(*) FILTER (WHERE NOT has_provenance),
               COUNT(*) FILTER (WHERE has_provenance)
        FROM (
            SELECT EXISTS(SELECT 1 FROM lexeme_book_refs r WHERE r.lexeme_id=l.id) AS has_provenance
            FROM lexemes l
            WHERE l.human_status!='hidden' AND NOT EXISTS(
                SELECT 1 FROM lexeme_book_occurrences o WHERE o.lexeme_id=l.id
            )
        )
    """).fetchone()
    return {
        "books": [
            dict(
                zip(
                    (
                        "id",
                        "title",
                        "associated_entries",
                        "verified_entries",
                        "without_verified_evidence",
                    ),
                    row,
                )
            )
            for row in db.execute("""WITH associated AS (
                SELECT DISTINCT p.book_id,r.lexeme_id FROM lexeme_book_occurrences r JOIN pages p ON p.id=r.page_id
            ), verified AS (
                SELECT DISTINCT p.book_id,e.lexeme_id FROM lexeme_pages e JOIN pages p ON p.id=e.page_id
            )
            SELECT b.id,b.title,COUNT(a.lexeme_id),COUNT(v.lexeme_id),COUNT(a.lexeme_id)-COUNT(v.lexeme_id)
            FROM books b LEFT JOIN associated a ON a.book_id=b.id
            LEFT JOIN verified v ON v.book_id=a.book_id AND v.lexeme_id=a.lexeme_id
            GROUP BY b.id ORDER BY b.id""")
        ],
        "entries_without_book_association": without_source + unconfirmed,
        "entries_with_provenance_but_no_confirmed_reference": unconfirmed,
        "entries_without_any_recorded_book_source": without_source,
    }

# Raw provenance is intentionally never the public source of book membership.
CHECKS = "lexeme_book_checks"
PRIOR = "lexeme_book_prior"
OCCURRENCES = "lexeme_book_occurrences"
MEMBERSHIP_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS lexeme_book_prior(
       lexeme_id INTEGER NOT NULL REFERENCES lexemes(id) ON DELETE CASCADE,
       page_id INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
       surface TEXT NOT NULL, fingerprint TEXT NOT NULL, decision TEXT NOT NULL,
       reason TEXT NOT NULL, model TEXT NOT NULL, blocks INTEGER NOT NULL CHECK(blocks IN (0,1)),
       PRIMARY KEY(lexeme_id,page_id,surface,fingerprint,decision,reason,model))""",
    """CREATE TABLE IF NOT EXISTS lexeme_book_checks(
       lexeme_id INTEGER NOT NULL REFERENCES lexemes(id) ON DELETE CASCADE,
       page_id INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
       surface TEXT NOT NULL, revision TEXT NOT NULL, decision TEXT NOT NULL
           CHECK(decision IN ('present','rejected','uncertain')),
       lemma TEXT NOT NULL,pos TEXT NOT NULL,entry_type TEXT NOT NULL,meanings TEXT NOT NULL,
       page_text TEXT NOT NULL, proof TEXT NOT NULL, reason TEXT NOT NULL, model TEXT NOT NULL,
       PRIMARY KEY(lexeme_id,page_id,surface,revision,decision))""",
    """CREATE INDEX IF NOT EXISTS book_checks_page ON lexeme_book_checks(page_id,lexeme_id)""",
    # The existing examples are already accepted. The independent membership
    # check must still match the exact identity, meanings and immutable OCR.
    """CREATE VIEW IF NOT EXISTS lexeme_book_occurrences AS
       SELECT lexeme_id,page_id,surface,'import' AS kind FROM lexeme_pages
       UNION ALL
       SELECT c.lexeme_id,c.page_id,c.surface,'import' AS kind
       FROM lexeme_book_checks c
       JOIN lexemes l ON l.id=c.lexeme_id JOIN pages p ON p.id=c.page_id
       WHERE c.decision='present' AND length(c.proof)>0
       AND l.human_status!='hidden' AND l.lemma=c.lemma AND l.pos=c.pos
       AND l.entry_type=c.entry_type AND p.markdown=c.page_text
       AND instr(p.markdown,c.proof)>0
       AND NOT EXISTS(SELECT 1 FROM lexeme_pages e
                      WHERE e.lexeme_id=c.lexeme_id AND e.page_id=c.page_id AND e.surface=c.surface)
       AND c.meanings=(SELECT COALESCE(json_group_array(json_array(id,meaning,description)),'[]')
                       FROM (SELECT id,meaning,description FROM senses
                       WHERE lexeme_id=l.id AND active=1 ORDER BY id))
       AND NOT EXISTS(SELECT 1 FROM lexeme_book_prior a
                      WHERE a.lexeme_id=c.lexeme_id AND a.page_id=c.page_id
                      AND a.surface=c.surface AND a.blocks=1)
       AND NOT EXISTS(SELECT 1 FROM lexeme_book_checks a
                      WHERE a.lexeme_id=c.lexeme_id AND a.page_id=c.page_id
                      AND a.surface=c.surface AND a.revision=c.revision AND (a.decision='rejected'
                        OR (a.decision='uncertain' AND c.model!='human:book-reference')))""",
)


ATTESTATIONS = "_rx_book_attestations"


def install_attestations(db):
    # Owned by the offline scanner, like _rx_usage_labels. Never copied out of
    # an import workspace. Retain the exact text for context-sensitive proofs.
    db.execute("""CREATE TABLE IF NOT EXISTS _rx_book_attestations(
        lexeme_id INTEGER NOT NULL REFERENCES lexemes(id) ON DELETE CASCADE,
        page_id INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
        book_id INTEGER NOT NULL, lemma TEXT NOT NULL, pos TEXT NOT NULL,
        entry_type TEXT NOT NULL, surface TEXT NOT NULL, page_text TEXT NOT NULL,
        start INTEGER NOT NULL, original TEXT NOT NULL, method TEXT NOT NULL,
        PRIMARY KEY(lexeme_id,page_id),
        CHECK(start>=0 AND length(original)>0 AND length(surface)>0
              AND substr(page_text,start+1,length(original))=original))""")
    db.execute("""CREATE INDEX IF NOT EXISTS attestation_page
                  ON _rx_book_attestations(page_id,lexeme_id)""")
    db.execute("""CREATE VIEW IF NOT EXISTS _rx_current_attestations AS
        SELECT a.lexeme_id,a.page_id,a.surface,a.method
        FROM _rx_book_attestations a
        JOIN lexemes l ON l.id=a.lexeme_id JOIN pages p ON p.id=a.page_id
        WHERE (l.lemma,l.pos,l.entry_type)=(a.lemma,a.pos,a.entry_type)
          AND l.human_status!='hidden' AND p.book_id=a.book_id
          AND p.markdown=a.page_text""")
    refresh_occurrences(db)


def refresh_occurrences(db):
    db.execute("DROP VIEW IF EXISTS lexeme_book_occurrences")
    sql = MEMBERSHIP_SCHEMA[-1]
    if has_table(db, ATTESTATIONS):
        sql += """ UNION ALL
            SELECT lexeme_id,page_id,surface,'attestation'
            FROM _rx_current_attestations"""
    db.execute(sql)


def occurrence_table(db):
    """Public queries never expose provisional provenance, even on v4."""
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='view' AND name=?", (OCCURRENCES,)).fetchone():
        return OCCURRENCES
    return "lexeme_pages"


def prior_blocks(decision, reason):
    """A legacy removal is a veto, except narrowly explicit non-contextual use.

    It is never a positive decision. Even that narrow exception requires fresh
    positive source validation. Do not infer affirmation from a bare spelling,
    'no example', or a general reason such as 'not useful'.
    """
    import re

    text = " ".join(reason.lower().split())
    negative = re.search(
        r"\b(?:homograph|proper name|personal name|surname|first name|ocr error|ocr noise|spelling error|wrong|incorrect|unrelated|different (?:lexeme|word|meaning|sense)|not (?:the|this) (?:word|lexeme|meaning|sense)|no (?:occurrence|match)|absent|ambiguous)\b",
        text,
    )
    if decision == "remove":
        context_only = re.search(
            r"\b(?:(?:the )?(?:word|lexeme|term|entry)|it) (?:appears|occurs|is listed|is given|is present) (?:only )?in (?:a |the )?(?:vocabulary list|word list|glossary|dictionary entry)\b",
            text,
        )
        return not bool(context_only and not negative)
    if decision == "uncertain":
        # An explicitly negative explanation must not be converted into a
        # positive purely because the historic action was called uncertain.
        return bool(negative)
    return decision == "rejected"


def prior_row(key, fingerprint, decision, reason, model):
    return (*key, fingerprint, decision, reason, model, int(prior_blocks(decision, reason)))


def install_membership(db):
    for sql in MEMBERSHIP_SCHEMA:
        db.execute(sql)
    rows = db.execute("""SELECT a.lexeme_id,a.page_id,a.surface,a.fingerprint,a.decision,a.reason,a.model
        FROM _rx_evidence a JOIN lexemes l ON l.id=a.lexeme_id JOIN pages p ON p.id=a.page_id
        WHERE l.human_status!='hidden'""").fetchall()
    rows += db.execute("""SELECT l.id,a.page_id,a.surface,a.fingerprint,a.decision,a.reason,a.model
        FROM _rx_evidence a JOIN lexeme_redirects d ON d.old_id=a.lexeme_id
        JOIN lexemes l ON l.id=d.new_id JOIN pages p ON p.id=a.page_id
        WHERE l.human_status!='hidden'""").fetchall()
    db.executemany("INSERT OR IGNORE INTO lexeme_book_prior VALUES(?,?,?,?,?,?,?,?)",
                   [prior_row(r[:3], *r[3:]) for r in rows])
    # A removal receipt can be the only surviving negative decision in a
    # legacy database. Preserve it even if the audit row was lost.
    for event, raw, reason, actor in db.execute("""SELECT id,snapshot,reason,actor FROM _rx_recovery
        WHERE subject='lexeme_pages' AND status!='restored'"""):
        for record in json.loads(raw).get("lexeme_pages", []):
            link = record["values"]
            wid = db.execute("SELECT COALESCE((SELECT new_id FROM lexeme_redirects WHERE old_id=?),?)",
                             (link["lexeme_id"],link["lexeme_id"])).fetchone()[0]
            key = (wid,link["page_id"],link["surface"])
            existing = db.execute("SELECT decision FROM lexeme_book_prior WHERE lexeme_id=? AND page_id=? AND surface=? AND reason=?", (*key,reason)).fetchone()
            if actor == "quality-audit" and existing:
                continue
            row = prior_row(key, f"recovery:{event}", "remove" if actor=="quality-audit" else "rejected", reason, actor if actor=="quality-audit" else "human")
            db.execute("""INSERT OR IGNORE INTO lexeme_book_prior
                SELECT l.id,p.id,?,?,?,?,?,? FROM lexemes l JOIN pages p ON p.id=?
                WHERE l.id=?""", (*row[2:],link["page_id"],wid))
    return {"historical_decisions": db.execute("SELECT COUNT(*) FROM lexeme_book_prior").fetchone()[0]}


def meanings_key(meanings):
    return json.dumps([[m["id"], m["meaning"], m["description"]] for m in meanings],
                      ensure_ascii=False, separators=(",", ":"))


def surface_tokens(text):
    import re
    import unicodedata
    return re.findall(r"(?<!\w)[а-яё0-9]+(?:[-‑][а-яё0-9]+)*(?!\w)",
        unicodedata.normalize("NFC", citation_text(text)).replace("\u0301","").replace("\u0300","").replace("‑","-").lower())


def contains_surface(found, target):
    return bool(target and any(found[i:i+len(target)] == target for i in range(len(found)-len(target)+1)))


class ClippedProof(ValueError):
    """The quoted target is only a fragment of a token on the page."""


def _whole_use(page, start, end, target, normalized=None):
    """Discard partial edge tokens while retaining complete words inside."""
    import re
    token = r"[\w\u0300\u0301\u0306\u0308‑-]"
    left = start > 0 and re.fullmatch(token, page[start - 1])
    right = end < len(page) and re.fullmatch(token, page[end])
    if not left and not right:
        return True  # The excerpt already passed the surface check.
    # Offset-preserving normalization separates superscripts and stress joins.
    if normalized is None:
        normalized = citation_text(page)
    text = normalized[start:end]
    if left and re.fullmatch(token, normalized[start - 1]):
        text = re.sub("^" + token + "+", "", text)
    if right and re.fullmatch(token, normalized[end]):
        text = re.sub(token + "+$", "", text)
    return contains_surface(surface_tokens(text), target)


def clipped_surface(page, excerpt, surface, normalized=None):
    """Check literal saved excerpts which already passed token matching."""
    start = page.find(excerpt)
    if start < 0 or not excerpt:
        return False
    target = surface_tokens(surface)
    while start >= 0:
        if _whole_use(page, start, start + len(excerpt), target, normalized):
            return False
        start = page.find(excerpt, start + 1)
    return True


def exact_proof(page, surface, excerpt):
    """Require a contiguous, case-sensitive source quote with the whole form.

    Whitespace may vary in model output; save the exact substring from OCR.
    No case-folding of the quote, no е/ё conflation, and no substring matches.
    """
    import re
    if not isinstance(excerpt, str) or not excerpt.strip() or len(excerpt) > 1000:
        raise ValueError("Missing or oversized occurrence witness")
    matches = re.finditer(r"\s+".join(re.escape(part) for part in excerpt.split()), page)
    match = next(matches, None)
    if not match:
        raise ValueError("Occurrence witness must quote the page verbatim")
    target, found = surface_tokens(surface), surface_tokens(match.group())
    if not contains_surface(found, target):
        raise ValueError("Occurrence witness must contain the exact attested surface form")
    if not _whole_use(page, *match.span(), target):
        match = next((m for m in matches if _whole_use(page, *m.span(), target)), None)
        if match is None:
            raise ClippedProof("The quoted form is clipped from a longer word on the page")
    # A bare form cannot disambiguate a homograph. Require another token,
    # e.g. a glossary translation or a short phrase; the AI must determine
    # whether it actually identifies this lexeme.
    if len(re.findall(r"[^\W\d_]+", match.group(), re.UNICODE)) <= len(target):
        raise ValueError("Occurrence witness must contain disambiguating context or a glossary label")
    return match.group()


def revision(item):
    from .repair import fingerprint
    return fingerprint({"word": item["word"], "meanings": item["meanings"],
                        "page": item["page"], "surface": item["link"]["surface"]})


_PLANT = re.compile(
    r'\b(?:аэс|тэс|гэс|электростанци[яиюей])\s*(?P<quote>[«"“„]?)\s*$',
    re.I,
)


def plant_namesake(surface, excerpt, page=""):
    """An industrial label alone cannot prove an independent place reading."""
    from .word_usage import spelling

    token = spelling(surface)
    if not re.fullmatch("[а-яё-]+", token):
        return False

    def labelled(text):
        if not isinstance(text, str):
            return False
        text = ocr_stress(text).replace("\u0301", "").replace("\u0300", "")
        found = False
        for hit in re.finditer(rf"(?<![\w-]){re.escape(token)}(?![\w-])", text, re.I):
            label = _PLANT.search(text[max(0, hit.start() - 40):hit.start()])
            if not label or not (label["quote"] or hit[0][0].isupper()):
                return False
            found = True
        return found

    return labelled(excerpt) or labelled(page)


def check_row(item, result, model):
    if not isinstance(result, dict) or result.get("decision") not in {"present", "rejected", "uncertain"} or result.get("confidence") not in {"high", "medium", "low"}:
        raise ValueError("Invalid membership decision")
    if not isinstance(result.get("reason"), str) or not 1 <= len(result["reason"]) <= 1000:
        raise ValueError("Missing membership reason")
    key = tuple(item["link"][field] for field in ("lexeme_id", "page_id", "surface"))
    word = item["word"]
    state = result["decision"] if result["confidence"] == "high" else "uncertain"
    if state == "present" and (
        not compatible(word["lemma"], word["pos"], key[2])
        or (model != "human:book-reference" and word["pos"] == "NOUN"
            and word["entry_type"] == "word" and plant_namesake(key[2], result.get("excerpt"), item["page"]))
        or (model != "human:book-reference" and context_conflict(word["lemma"], word["pos"], result.get("excerpt"), page=item["page"]))
    ):
        if model == "human:book-reference":
            raise ValueError("This surface belongs to a different headword")
        state = "uncertain"
        result = dict(result, reason="Surface conflicts with this headword. " + result["reason"][:950])
    proof = ""
    if state == "present":
        try:
            proof = exact_proof(item["page"], key[2], result["excerpt"])
        except ClippedProof as exc:
            if model == "human:book-reference":
                raise
            state = "uncertain"
            result = dict(result, reason=str(exc))
    return (*key, revision(item), state, word["lemma"], word["pos"], word["entry_type"],
            meanings_key(item["meanings"]), item["page"] if state == "present" else "",
            proof, result["reason"], model)
