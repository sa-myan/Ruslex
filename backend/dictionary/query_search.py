"""Dictionary search filters, relevance ranking, and results previews.

The supplied lexicon is small enough to score matches in Python. Search tiers
and result ordering intentionally remain compatible with the v3 fixtures.
"""

from collections import defaultdict
from functools import lru_cache
import json
import re
from types import SimpleNamespace

from django.conf import settings
from django.db.models import Q
from django.db.models.expressions import RawSQL

from .catalog import PARTS_OF_SPEECH, STATUSES
from .models import Lexeme, Sense
from .pronunciation import pronunciations_for, display_lemma
from .abbreviation_display import display as display_abbreviation
from .inflections import ids_matching as form_ids_matching, known_lemmas, geographical_lemmas
from lexicon_core.russian_text import plain
from lexicon_core import lexical, learner_usage
from django.db import connections
from .query_helpers import (
    LEXICON,
    display_name, name_kinds,
    _page_counts,
    book_reference_table,
    book_provenance_table,
    _sql_placeholders,
    legacy_rows,
    paginate,
    tags_for_senses,
)
from .search_rank import english_quality, folded, score

PAGE_FILTERS = (
    "pdf_page",
    "printed_page",
    "pdf_page_min",
    "pdf_page_max",
    "printed_page_min",
    "printed_page_max",
)


def summaries(words: list, matching: dict | None = None) -> list[dict]:
    """Serialize the entries on one results page (including sense previews)."""
    word_ids = [entry.id for entry in words]
    if not word_ids:
        return []

    senses_by_word = defaultdict(list)
    sense_ids = []
    active_senses = (
        Sense.objects.using(LEXICON)
        .filter(lexeme_id__in=word_ids, active=1)
        .order_by("id")
    )
    for item in active_senses:
        senses_by_word[item.lexeme_id].append(item)
        sense_ids.append(item.id)

    tags_by_sense = tags_for_senses(sense_ids)
    counts = _page_counts(word_ids)
    # Show only the source category, never private passages or decisions.
    unlinked = [key for key in word_ids if not counts.get(key)]
    history = set()
    if unlinked:
        history = {
            row["lexeme_id"]
            for row in legacy_rows(
                f"SELECT DISTINCT lexeme_id FROM {book_provenance_table()} "
                f"WHERE lexeme_id IN ({_sql_placeholders(len(unlinked))})",
                unlinked,
            )
        }
    readings = pronunciations_for(word_ids)
    names = name_kinds()
    results = []

    for entry in words:
        senses = senses_by_word[entry.id]
        if matching and matching.get("english"):
            query = matching["query"]
            senses = sorted(
                senses,
                key=lambda item: (-english_quality(item.meaning, query), item.id),
            )

        unique_tags = {
            (tag["id"], tag["name"], tag["category"])
            for item in senses
            for tag in tags_by_sense.get(item.id, [])
        }
        results.append(
            {
                "id": entry.id,
                "lemma": entry.lemma,
                "identity_kind": names.get(entry.id),
                "stressed_lemma": display_name(display_abbreviation(
                    entry.lemma,
                    learner_usage.entry_type(entry.lemma, entry.pos, entry.entry_type),
                    display_lemma(entry.lemma, readings.get(entry.id, [])),
                ), names.get(entry.id)),
                "pos": entry.pos,
                "entry_type": learner_usage.entry_type(entry.lemma, entry.pos, entry.entry_type),
                "aspect": entry.aspect,
                "animacy": entry.animacy,
                "human_status": entry.human_status,
                "page_count": counts.get(entry.id, 0),
                "reference_status": (
                    "confirmed" if counts.get(entry.id) else
                    "unconfirmed" if entry.id in history else "none"
                ),
                "gloss_preview": " · ".join(item.meaning for item in senses[:2])
                or None,
                "tags": [
                    {"id": tag_id, "name": name, "category": category}
                    for tag_id, name, category in sorted(
                        unique_tags, key=lambda item: (item[2], item[1])
                    )
                ],
            }
        )
    return results


def _search_paging(params) -> tuple[int, int]:
    try:
        page = int(params.get("page", 1))
        page_size = int(params.get("page_size", 40))
        if page < 1 or page > 100000 or not 1 <= page_size <= 100:
            raise ValueError
    except (ValueError, TypeError) as exc:
        raise ValueError("Invalid pagination") from exc
    return page, page_size


def _search_queryset(params, allow_review: bool):
    """Apply lexical filters and status visibility before optional SQL joins."""
    status = params.get("status", "visible") if allow_review else "visible"
    if status not in ((STATUSES - {"hidden"}) | {"visible", "all"}):
        raise ValueError("Invalid status")

    queryset = (
        Lexeme.objects.using(LEXICON).exclude(human_status="hidden").order_by("id")
    )
    if status == "visible":
        queryset = queryset.exclude(human_status="hidden")
    elif status != "all":
        queryset = queryset.filter(human_status=status)

    identity = params.get("identity") or "vocabulary"
    if identity not in {"vocabulary", "person", "organization", "title", "geography", "aside", "all", "linked"}:
        raise ValueError("Unknown name filter")
    if identity == "linked":
        connections[LEXICON].ensure_connection()
        queryset = queryset.filter(id__in=list(lexical.active(connections[LEXICON].connection)))
    elif identity != "all":
        kinds = {"person", "organization", "title"} if identity in {"vocabulary", "aside"} else {identity}
        ids = [wid for wid, label in name_kinds().items() if label in kinds]
        queryset = (queryset.exclude if identity == "vocabulary" else queryset.filter)(id__in=ids)

    pos = params.get("pos")
    kind = params.get("entry_type")
    if pos:
        if pos not in {code for code, _ in PARTS_OF_SPEECH}:
            raise ValueError("Unknown part of speech")
        if pos in {"NPRO", "ADJF"}:
            pronouns = [
                r["id"]
                for r in legacy_rows(
                    "SELECT DISTINCT l.id FROM lexemes l JOIN senses s ON s.lexeme_id=l.id JOIN sense_tags st ON st.sense_id=s.id JOIN tags t ON t.id=st.tag_id WHERE s.active=1 AND t.name LIKE %s",
                    ["%pronoun%"],
                )
            ]
            if pos == "NPRO":
                queryset = queryset.filter(
                    Q(pos__in=["NPRO", "PRON"]) | Q(id__in=pronouns)
                )
            else:
                queryset = queryset.filter(pos=pos).exclude(id__in=pronouns)
        else:
            queryset = queryset.filter(pos=pos)
    if kind:
        if kind not in {"word", "expression", "abbreviation"}:
            raise ValueError("Invalid entry type")
        legacy = Q(entry_type="word", pos="NOUN", lemma__in=learner_usage.INITIALISMS)
        lookup = Q(entry_type=kind)
        if kind == "abbreviation":
            lookup |= legacy
        elif kind == "word":
            lookup &= ~legacy
        queryset = queryset.filter(lookup)
    return queryset


def _selected_tag_ids(params) -> set[int]:
    ids = set()
    for raw in params.getlist("tag_id"):
        try:
            tag_id = int(raw)
            if tag_id <= 0:
                raise ValueError
        except (TypeError, ValueError) as exc:
            raise ValueError("Invalid tag ID") from exc
        ids.add(tag_id)
    return ids


def _word_ids_with_tags(tag_ids: set[int]) -> set[int]:
    """All selected tags must occur on the SAME active sense."""
    tags = sorted(tag_ids)
    rows = legacy_rows(
        f"""SELECT s.lexeme_id
            FROM senses s
            JOIN sense_tags st ON st.sense_id = s.id
            WHERE s.active = 1 AND st.tag_id IN ({_sql_placeholders(len(tags))})
            GROUP BY s.id
            HAVING COUNT(DISTINCT st.tag_id) = %s""",
        [*tags, len(tags)],
    )
    return {row["lexeme_id"] for row in rows}


def _source_number(raw, label):
    try:
        number = int(raw)
        if not 0 < number < 2**63:
            raise ValueError
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid {label}") from exc
    return number


# Book and page filters only count confirmed occurrences or saved excerpts.
def _occurrence_select(basis):
    table = "lexeme_pages" if basis == "verified" else book_reference_table()
    return f"SELECT lp.lexeme_id FROM {table} lp JOIN pages p ON p.id=lp.page_id"



def _book_matches(books, count=None, *, basis="recorded"):
    sql = _occurrence_select(basis) + f" WHERE p.book_id IN ({_sql_placeholders(len(books))})"
    args = sorted(books)
    if count is not None:
        sql += " GROUP BY lp.lexeme_id HAVING COUNT(DISTINCT p.book_id) = %s"
        args.append(count)
    return RawSQL(sql, args)


def _filter_sources(queryset, params):
    """Combine whole-book membership with an optional additional page requirement."""
    included = {_source_number(raw, "included book ID") for raw in params.getlist("include_book_id")}
    excluded = {_source_number(raw, "excluded book ID") for raw in params.getlist("exclude_book_id")}
    if params.get("book_id"):
        legacy_book = _source_number(params["book_id"], "book ID")
        if included and included != {legacy_book}:
            raise ValueError("Use either book_id or included book IDs")
        included.add(legacy_book)
    if included & excluded:
        raise ValueError("A book cannot be both included and excluded")

    unlinked = params.get("not_from_book", "")
    if unlinked not in {"", "include", "exclude"}:
        raise ValueError("Invalid Not from a book filter")
    reference_status = params.get("reference_status", "")
    from lexicon_core import reference_review
    if reference_status not in {"", "confirmed", "unconfirmed", "none", "pending", "no_hits"}:
        raise ValueError("Invalid book reference status")
    # Global membership is independent of the stricter contextual evidence
    # option for real books. This is also the all-books exclusion metric.
    if unlinked or reference_status in {"confirmed", "unconfirmed", "none"}:
        confirmed = Q(id__in=RawSQL(_occurrence_select("recorded"), []))
    if reference_status == "pending":
        queryset = queryset.filter(id__in=RawSQL(reference_review.OPEN + "SELECT lexeme_id FROM groups", []))
    elif reference_status == "no_hits":
        queryset = queryset.filter(id__in=RawSQL(reference_review.NO_HITS, []))
    elif reference_status == "confirmed":
        queryset = queryset.filter(confirmed)
    elif reference_status in {"unconfirmed", "none"}:
        provenance = Q(id__in=RawSQL(f"SELECT lexeme_id FROM {book_provenance_table()}", []))
        queryset = queryset.exclude(confirmed).filter(
            provenance if reference_status == "unconfirmed" else ~provenance
        )

    basis = params.get("book_basis", "recorded")
    if basis not in {"recorded", "verified"}:
        raise ValueError("Invalid book reference basis")
    mode = params.get("book_match", "any")
    if mode not in {"any", "all", "one"}:
        raise ValueError("Invalid book matching mode")
    if unlinked == "exclude":
        queryset = queryset.filter(confirmed)
    if included:
        count = {"any": None, "all": len(included), "one": 1}[mode]
        matches = Q(id__in=_book_matches(included, count, basis=basis))
        if unlinked == "include":
            # The virtual set is disjoint from every real book, so it adds
            # one match to a union or exactly-one selection, never to All.
            matches = Q(pk__in=[]) if mode == "all" else matches | ~confirmed
        queryset = queryset.filter(matches)
    elif unlinked == "include":
        queryset = queryset.exclude(confirmed)
    if excluded:
        queryset = queryset.exclude(id__in=_book_matches(excluded, basis=basis))
        if params.get("exclude_pending") == "1":
            queryset = queryset.exclude(id__in=RawSQL(
                reference_review.OPEN + f"SELECT lexeme_id FROM groups WHERE book_id IN ({_sql_placeholders(len(excluded))})",
                sorted(excluded)))

    pages = {
        key: _source_number(params[key], "source page")
        for key in PAGE_FILTERS if params.get(key)
    }
    if not pages:
        return queryset

    page_book = params.get("page_book_id")
    if page_book:
        page_book = _source_number(page_book, "page range book ID")
        if (included and page_book not in included) or page_book in excluded:
            raise ValueError("Choose an included book for the page range")
    elif len(included) > 1:
        raise ValueError("Choose a book for the page range")
    else:
        page_book = next(iter(included), None)

    conditions = []
    arguments = []
    if page_book:
        conditions.append("p.book_id=%s")
        arguments.append(page_book)
    for key, number in pages.items():
        # Only keys from PAGE_FILTERS enter the query.
        column = key.removesuffix("_min").removesuffix("_max")
        operator = ">=" if key.endswith("_min") else "<=" if key.endswith("_max") else "="
        conditions.append(f"p.{column}{operator}%s")
        arguments.append(number)

    for column in ("pdf_page", "printed_page"):
        if pages.get(f"{column}_min", 1) > pages.get(f"{column}_max", 2**63):
            raise ValueError("Page range start must not exceed its end")

    sql = _occurrence_select(basis) + " WHERE " + " AND ".join(conditions)
    return queryset.filter(id__in=RawSQL(sql, arguments))


@lru_cache(maxsize=2)
def _corpus_index(path):
    index = json.loads(path.read_text())
    return {
        (int(wid), e["lemma"], e["pos"], e["entry_type"]):
            [SimpleNamespace(**s) for s in e["senses"]]
        for wid, e in index.items()
    }


def _published_senses(words):
    root = settings.DATA_DIR / "processing-status" / "learner"
    pointer = root / "active.json"
    if not pointer.is_file():
        return None
    state = json.loads(pointer.read_text())
    if state.get("strategy") != "corpus":
        return None
    revision = state["revision"]
    if not re.fullmatch("[a-f0-9]{64}", revision):
        return None
    index = _corpus_index(root / "releases" / revision / "search.json")
    return {w.id: index.get((w.id, w.lemma, w.pos, w.entry_type), []) for w in words}


def _rank_words(words: list, query: str, english: bool, surface: str, matching_senses=None) -> list:
    if matching_senses is None:
        matching_senses = defaultdict(list)
        for item in Sense.objects.using(LEXICON).filter(
            lexeme_id__in=[entry.id for entry in words], active=1
        ):
            matching_senses[item.lexeme_id].append(item)

    exact_forms = (
        form_ids_matching(query, {entry.id for entry in words})
        if not english
        else set()
    )
    analyses = known_lemmas(surface) if not english and words else ()
    places = geographical_lemmas(surface) if not english and words else ()
    names = name_kinds() if places else {}
    if words and not english:
        connections[LEXICON].ensure_connection()
        links = lexical.active(connections[LEXICON].connection)
        for w in words:
            if w.id in links and (folded(w.lemma) == query or w.id in exact_forms):
                dst, role = links[w.id]
                if role in ("duplicate", "spelling"):
                    exact_forms.add(dst)
    ranked = []
    for entry in words:
        tier = score(entry.lemma, matching_senses[entry.id], query, english=english)
        if entry.id in exact_forms or (names.get(entry.id) == "geography" and folded(entry.lemma) in places) or (
            analyses
            and entry.entry_type == "word"
            and (folded(entry.lemma), entry.pos) in analyses
        ):
            # Exact headwords first, then inflections, then prefix and text hits.
            if tier != 0:
                tier = 0.5
        if tier is None:
            continue
        ranked.append((tier, len(entry.lemma), folded(entry.lemma), entry.id, entry))
    return [result[-1] for result in sorted(ranked)]


def search(params, *, allow_review: bool = False) -> dict:
    surface = plain(params.get("q", "").strip()).casefold()
    query = folded(surface)
    if len(query) > 200:
        raise ValueError("Search text is too long")

    page, size = _search_paging(params)
    words = list(_filter_sources(_search_queryset(params, allow_review), params))
    published = _published_senses(words)
    if published is not None:
        tag_map = {(r["category"], r["name"]): r["id"] for r in legacy_rows("SELECT id,category,name FROM tags")}

        def tags(sense):
            return {(tag_map[cat, name], name, cat) for cat, names in sense.tags.items()
                    for name in names if (cat, name) in tag_map}

    tag_ids = _selected_tag_ids(params)
    if tag_ids:
        if published is None:
            allowed_ids = _word_ids_with_tags(tag_ids)
        else:
            allowed_ids = {wid for wid, senses in published.items()
                           if any(tag_ids <= {t[0] for t in tags(s)} for s in senses)}
        words = [entry for entry in words if entry.id in allowed_ids]
    english = bool(re.search("[a-z]", query)) and not bool(re.search("[а-я]", query))
    if query:
        words = _rank_words(words, query, english, surface, published)

    if not params.get("identity") or params.get("identity") == "vocabulary":
        connections[LEXICON].ensure_connection()
        words = lexical.fold(connections[LEXICON].connection, words)
    result = paginate(words, page, size)
    result["items"] = summaries(result["items"], {"english": english, "query": query})
    if published is not None:
        for row in result["items"]:
            senses = published[row["id"]]
            if english:
                senses = sorted(senses, key=lambda s: -english_quality(s.meaning, query))
            row["gloss_preview"] = " · ".join(s.meaning for s in senses[:2]) or None
            row["tags"] = [dict(id=i, name=n, category=c)
                           for i,n,c in sorted({t for s in senses for t in tags(s)})]
    return result
