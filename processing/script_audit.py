"""Offline, read-only inventory of Russian tokens across the entire lexicon."""

from collections import Counter, defaultdict
from functools import lru_cache
import json
from pathlib import Path
import zipfile

from lexicon_core import book_refs, repair, russian_text as ru

ORIGINS = {"senses", "patterns", "examples", "constructions", "construction_examples"}


def characters(tokens):
    return Counter(
        f"{c} U+{ord(c):04X}" for token in tokens for c in ru.FOREIGN.findall(token)
    )


def _strings(value):
    # Decode escaped Cyrillic and avoid treating JSON control escapes as Latin.
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, part in value.items():
            yield key
            yield from _strings(part)
    elif isinstance(value, list):
        for part in value:
            yield from _strings(part)


def _tokens(value):
    if value.lstrip().startswith(("{", "[", '"')) and "\\" in value:
        try:
            return tuple(
                t for s in _strings(json.loads(value)) for t in ru.mixed_tokens(s)
            )
        except (ValueError, RecursionError):
            pass
    if not ru.CYR.search(value) or not ru.FOREIGN.search(value):
        return ()
    return tuple(ru.mixed_tokens(value))


def inventory(db, fields, details):
    """Count physical copies separately. No dumps of notes, JSON, or page text."""
    tables = [
        r[0]
        for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*' ORDER BY name"
        )
    ]
    cache = lru_cache(512)(_tokens)
    scan = Counter()
    by_column = Counter()
    layers = Counter()
    origins = Counter()
    scripts = defaultdict(Counter)
    source_words = set()
    lexical = Counter()
    examples = []
    if "pages" in tables:
        for (page,) in db.execute("SELECT markdown FROM pages"):
            source_words.update(ru.mixed_tokens(page))
    for table in tables:
        name = '"' + table.replace('"', '""') + '"'
        cur = db.execute("SELECT * FROM " + name)
        columns = [c[0] for c in cur.description]
        scan["columns"] += len(columns)
        for row in cur:
            scan["rows"] += 1
            for col, value in zip(columns, row):
                if not isinstance(value, str) or not value:
                    continue
                scan["nonempty_text_values"] += 1
                tokens = cache(value) if len(value) <= 16384 else _tokens(value)
                if not tokens:
                    continue
                label = table + "." + col
                if label == "pages.markdown":
                    layer = "source_pages"
                elif fields.get(table) == col:
                    layer = "dictionary"
                elif table in (
                    "senses",
                    "word_families",
                    "family_members",
                    "lexemes",
                    "lexeme_relations",
                    "examples",
                    "patterns",
                    "constructions",
                    "construction_examples",
                ):
                    layer = "other_lexical_text"
                elif table in (
                    "surface_pages",
                    "lexeme_pages",
                    "lexeme_book_checks",
                    "_rx_book_attestations",
                    "_rx_evidence",
                    "_rx_evidence_candidates",
                ):
                    layer = "evidence_copies"
                else:
                    layer = "other_or_history"
                by_column[label] += len(tokens)
                layers[layer] += len(tokens)
                scripts[layer].update(characters(tokens))
                if layer in ("dictionary", "other_lexical_text"):
                    origin = "unknown"
                    if table in ORIGINS and "content_origins" in tables:
                        meta = repair.origin(db, table, row)
                        origin = meta["origin"]
                        if origin == "ai" and meta.get("model"):
                            origin += " · " + meta["model"]
                    origins[origin] += len(tokens)
                    for token in tokens:
                        lexical[
                            (
                                "also_on_source_pages"
                                if token in source_words
                                else "not_on_source_pages"
                            )
                        ] += 1
                    if details or len(examples) < 10:
                        examples.append(
                            dict(
                                field=label,
                                id=row["id"] if "id" in columns else None,
                                tokens=sorted(set(tokens))[:10],
                                origin=origin,
                            )
                        )
    return dict(
        tables=len(tables),
        **scan,
        occurrences_by_layer=dict(layers),
        by_column=dict(by_column),
        characters=dict(scripts),
        lexical_origins=dict(origins),
        lexical_overlap=dict(lexical),
        lexical_sample=examples,
    )


def trace(db, page_id, quote, root):
    """Compare a stored page with the original export, accounting for shifted pages."""
    from .ocr import input_pages

    row = db.execute(
        """SELECT p.*,b.title FROM pages p JOIN books b ON b.id=p.book_id
                      WHERE p.id=?""",
        (page_id,),
    ).fetchone()
    if not row:
        raise ValueError(f"Unknown page ID {page_id}")
    raw = row["markdown"]
    tokens = ru.mixed_tokens(raw)
    source = Path(row["source"].replace("\\", "/"))
    result = dict(
        page_id=page_id,
        book=row["title"],
        pdf=row["pdf_page"],
        printed=row["printed_page"],
        source_file=source.name,
        export="unavailable",
        mixed_tokens=len(tokens),
        spellings={t: ru.ocr_reading(t) for t in sorted(set(tokens))[:30]},
        contextual_readings={
            phrase: ru.ocr_reading(phrase)
            for phrase in sorted({p for p, _ in ru.context_readings(raw).values()})
        },
    )
    if quote:
        result.update(
            quote_in_database=quote in raw,
            reading=ru.ocr_reading(quote),
            quote_characters=dict(characters(ru.mixed_tokens(quote))),
        )
    if not root or not source.name:
        return result
    root = Path(root).resolve()
    for option in (source, Path(source.name)):
        target = (root / option).resolve()
        if not target.is_relative_to(root) or target == root or not target.exists():
            continue
        try:
            if target.is_dir() and any(p.is_symlink() for p in target.rglob("*")):
                continue
            pages = input_pages(target)
        except (OSError, ValueError, KeyError, zipfile.BadZipFile, RuntimeError):
            result["export"] = "unreadable"
            continue
        matches = [n for n, md in pages if md == raw]
        result["export"] = "identical_page" if matches else "page_not_identical"
        result["matching_export_pages"] = matches[:10]
        if quote:
            result["export_pages_with_quote"] = [n for n, md in pages if quote in md][
                :10
            ]
        break
    return result


def legacy_links(db):
    """Find old Latin-vowel conversions that now conflict with a supported ы reading."""
    if not all(
        book_refs.has_table(db, t) for t in ("pages", "lexeme_pages", "lexemes")
    ):
        return []
    problems = []
    for pid, raw in db.execute(
        "SELECT id,markdown FROM pages WHERE instr(markdown,'ý') OR instr(markdown,'Ý') OR instr(markdown,'í') OR instr(markdown,'Í')"
    ):
        for token in sorted(set(ru.mixed_tokens(raw))):
            alt = ru.alternative_i(token)
            if "ý" not in token.lower() and not alt:
                continue
            options = (alt,) if alt else ru.ocr_options(token)
            if not any("ы́" in s.lower() for s in options):
                continue
            prior = ru.plain(token.lower().replace("ý", "у").replace("í", "и"))
            for wid, lemma in db.execute(
                """SELECT e.lexeme_id,l.lemma FROM lexeme_pages e
                    JOIN lexemes l ON l.id=e.lexeme_id WHERE page_id=? AND surface=?""",
                (pid, prior),
            ):
                problems.append(
                    dict(
                        page=pid,
                        entry=wid,
                        lemma=lemma,
                        token=token,
                        old_surface=prior,
                        possible_readings=list(options),
                    )
                )
    return problems
