"""Offline release evidence. Read one live snapshot and write only a private report."""

from collections import Counter, defaultdict
from datetime import datetime, timezone

from lexicon_core import (
    book_refs,
    families,
    lexical,
    relationships,
    repair,
    russian_text,
)
from .audit import repeated_content_groups
from .dictionary_audit import Audit
from .openrussian import lookup_key, plain_spelling
from .pronunciations import _check
from .relations_book import _source_pairs
from .storage import atomic_json, read_database


def report(audit):
    gaps = {i: dict(w) for i, w in audit.gaps.items()}
    groups = lexical.active(audit.db)
    source = {
        i for i, in audit.db.execute("SELECT DISTINCT lexeme_id FROM lexeme_book_refs")
    }
    classified = Counter()
    for i, w in gaps.items():
        kind = (
            groups[i][1]
            if i in groups
            else "unattributed" if i not in source else w["category"]
        )
        w["disposition"] = kind
        classified[kind] += 1
    return (
        dict(
            scanned=dict(audit.scanned),
            not_from_book=len(gaps),
            gaps_by_reason=dict(classified),
            geographical_gaps=[
                w["lemma"] for w in gaps.values() if w["label"] == "geography"
            ],
            held=dict(Counter(r["reason"] for r in audit.held)),
            remaining_automatic_repairs=len(audit.actions),
        ),
        gaps,
    )


def relationship_report(db, details, reference=None):
    graph = relationships.Graph(db)
    issues = list(graph.issues(db))
    words = dict(db.execute("SELECT id,lemma FROM lexemes"))
    details["relationship_findings"] = [
        dict(
            id=rid,
            reason=reason,
            edge=graph.rows[rid],
            lemmas=[words.get(i) for i in graph.rows[rid][:2]],
        )
        for rid, reason in issues
    ]
    aspects = {
        rid: (a, b)
        for rid, (a, b, kind, _, _) in graph.rows.items()
        if kind == "aspect_pair"
    }
    evidence = _source_pairs(reference) if aspects and reference is not None else set()
    coverage = "unavailable" if aspects else "no_pairs"
    if reference is None:
        coverage = "not_checked"
    if evidence:
        missing = {}
        for rid, pair in aspects.items():
            names = [plain_spelling(words.get(wid, "")).casefold() for wid in pair]
            if tuple(sorted(names)) not in evidence:
                missing[rid] = names
        details["without_reciprocal_evidence"] = missing
        coverage = dict(
            corroborated=len(aspects) - len(missing), uncorroborated=len(missing)
        )
    sample = {}
    for item in details["relationship_findings"]:
        sample.setdefault(item["reason"], dict(id=item["id"], lemmas=item["lemmas"]))
    return dict(
        sample=sample,
        total=len(graph.rows),
        by_type=Counter(edge[2] for edge in graph.rows.values()),
        findings=Counter(reason for _, reason in issues),
        reciprocal_aspects=coverage,
    )


def _families(db, details):
    if not families.installed(db):
        return None
    sizes = dict(db.execute("SELECT id,0 FROM word_families"))
    flags = []
    prefixes = defaultdict(set)
    for fid, wid, branch, prefix, kind in db.execute("""
        SELECT m.family_id,m.lexeme_id,m.branch,m.prefix,l.entry_type
        FROM family_members m JOIN lexemes l ON m.lexeme_id=l.id
        WHERE l.human_status!='hidden' ORDER BY m.id"""):
        sizes[fid] += 1
        if kind != "word":
            flags.append(dict(family=fid, entry=wid, reason="non_word"))
        if prefix and not branch:
            flags.append(dict(family=fid, entry=wid, reason="prefix_without_branch"))
        if prefix and branch:
            prefixes[fid, branch].add(prefix)
    for (fid, branch), values in prefixes.items():
        if len(values) > 1:
            flags.append(
                dict(
                    family=fid,
                    branch=branch,
                    prefixes=sorted(values),
                    reason="multiple_prefixes",
                )
            )
    shown = {row["id"] for row in families.catalogue(db, include_singletons=False)}
    for fid, n in sizes.items():
        if (n >= 2) != (fid in shown):
            flags.append(dict(family=fid, reason="catalogue_mismatch"))
    details["family_findings"] = flags
    details["family_visible_size"] = sizes
    return dict(
        total=len(sizes),
        empty=sum(n == 0 for n in sizes.values()),
        singletons=sum(n == 1 for n in sizes.values()),
        listed=len(shown),
        review=Counter(row["reason"] for row in flags),
    )


def _pronunciations(db, details):
    if not book_refs.has_table(db, "lexeme_pronunciations"):
        return None
    states = Counter()
    flags = []
    for rid, wid, lemma, stressed, state in db.execute("""
        SELECT p.id,l.id,l.lemma,p.stressed,p.verification
        FROM lexeme_pronunciations p JOIN lexemes l ON l.id=p.lexeme_id
        WHERE l.human_status!='hidden' ORDER BY p.id"""):
        states[state] += 1
        if plain_spelling(stressed).casefold() != plain_spelling(lemma).casefold():
            reason = (
                "yo_variant"
                if lookup_key(stressed) == lookup_key(lemma)
                else "spelling_mismatch"
            )
            flags.append(
                dict(id=rid, entry=wid, lemma=lemma, stressed=stressed, reason=reason)
            )
    details["pronunciation_variants"] = flags
    return dict(verification=states, spellings=Counter(row["reason"] for row in flags))


def _queues(db):
    counts = {}
    for table, column in (
        ("relationship_review_items", "review_status"),
        ("paronym_review_items", "review_status"),
        ("family_review_items", "status"),
    ):
        if book_refs.has_table(db, table):
            counts[table] = dict(
                db.execute(f"SELECT {column},count(*) FROM {table} GROUP BY {column}")
            )
    return counts


def run(live, reference, directory):
    russian_text.analyzer()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    path = directory / f"{stamp}.json"
    with read_database(live) as db:
        db.execute("BEGIN")
        _check(db)
        audit = Audit(db).scan()
        summary, gaps = report(audit)
        details = dict(
            gaps=gaps, filter=audit.exclusion, dictionary=audit.summary(details=True)
        )
        fingerprints = dict(
            visible_ids=repair.fingerprint(sorted(audit.words)),
            citations=repair.fingerprint(sorted(audit.links)),
        )
        for key, table, fields, order in [
            ("notes", "lexemes", "id,notes", "id"),
            ("provenance", "lexeme_book_refs", "*", "lexeme_id,page_id,surface,kind"),
            ("origins", "content_origins", "*", "record_type,record_id"),
            ("relationships", "lexeme_relations", "*", "id"),
        ]:
            if book_refs.has_table(db, table):
                fingerprints[key] = repair.fingerprint(
                    [
                        tuple(r)
                        for r in db.execute(
                            f"SELECT {fields} FROM {table} ORDER BY {order}"
                        )
                    ]
                )
        details["fingerprints"] = fingerprints
        repeats = repeated_content_groups(db)
        details["repeated_content"] = repeats
        summary.update(
            repeated_content_groups={kind: len(rows) for kind, rows in repeats.items()},
            relationships=relationship_report(db, details, reference),
            families=_families(db, details),
            pronunciations=_pronunciations(db, details),
            queues=_queues(db),
            integrity="ok",
            ai_calls=0,
            live_mutation="none",
            report=str(path),
        )
    atomic_json(path, dict(version=1, created_utc=stamp, summary=summary, **details))
    return summary
