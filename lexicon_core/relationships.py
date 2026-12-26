"""Relationships are directional or symmetric and may be scoped to two senses."""

from collections import defaultdict

SYMMETRIC = frozenset({"aspect_pair", "synonym", "antonym", "related", "paronym"})
OPPOSITE = {"synonym": "paronym", "paronym": "synonym"}
COLUMNS = (
    "source_lexeme_id,target_lexeme_id,relation_type,source_sense_id,target_sense_id"
)


def canonical(a, b, kind, sa, sb):
    if kind in SYMMETRIC and a > b:
        return b, a, kind, sb, sa
    return a, b, kind, sa, sb


class Graph:
    """Snapshot for one audit or transaction. Do not cache across writes."""

    def __init__(self, db, *, omit=None):
        self.replaced = None
        self.rows = {}
        self.scopes = defaultdict(list)
        self.children = defaultdict(set)
        for rid, a, b, kind, sa, sb in db.execute(
            f"SELECT id,{COLUMNS} FROM lexeme_relations ORDER BY id"
        ):
            edge = canonical(a, b, kind, sa, sb)
            if rid == omit:
                self.replaced = edge
                continue
            self.rows[rid] = edge
            self.scopes[edge].append(rid)
            if kind == "derivation":
                self.children[a].add(b)

    def reaches(self, start, end):
        pending = [start]
        seen = set()
        while pending:
            node = pending.pop()
            if node == end:
                return True
            if node not in seen:
                seen.add(node)
                pending.extend(self.children.get(node, ()))
        return False

    def conflict(self, edge):
        a, b, kind, sa, sb = edge
        if kind == "derivation" and self.reaches(b, a):
            return "derivation_cycle"
        if kind in OPPOSITE and (a, b, OPPOSITE[kind], sa, sb) in self.scopes:
            return "synonym_paronym_conflict"
        return None

    def issues(self, db, *, only_ids=None):
        """Check each edge against the final graph, including other new edges."""
        words = {
            wid: (pos, aspect)
            for wid, pos, aspect in db.execute(
                "SELECT id,pos,aspect FROM lexemes WHERE human_status!='hidden'"
            )
        }
        senses = dict(db.execute("SELECT id,lexeme_id FROM senses WHERE active=1"))
        for rid, edge in self.rows.items():
            if only_ids is not None and rid not in only_ids:
                continue
            a, b, kind, sa, sb = edge
            if a == b:
                yield rid, "self_link"
            if a not in words or b not in words:
                yield rid, "missing_or_hidden_endpoint"
            elif kind == "aspect_pair" and (
                any(words[i][0] not in {"VERB", "INFN"} for i in (a, b))
                or {words[a][1], words[b][1]} != {"perfective", "imperfective"}
            ):
                yield rid, "invalid_aspect_pair"
            if any(
                sid is not None and senses.get(sid) != wid
                for wid, sid in ((a, sa), (b, sb))
            ):
                yield rid, "inactive_or_wrong_sense"
            if len(self.scopes[edge]) > 1:
                yield rid, "duplicate_scope"
            reason = self.conflict(edge)
            if reason:
                yield rid, reason


def check_change(db, a, b, kind, sa, sb, *, replacing=None, allow_existing=False):
    """Return whether to insert, or refuse invalid changes before any write."""
    if a == b:
        raise ValueError("Cannot link an entry to itself")
    graph = Graph(db, omit=replacing)
    edge = canonical(a, b, kind, sa, sb)
    # Notes and explanation edits leave legacy issues available for review.
    if edge == graph.replaced:
        return True
    if edge in graph.scopes and allow_existing:
        return False
    if edge in graph.scopes:
        raise ValueError("This relationship and meaning scope already exist")
    reason = graph.conflict(edge)
    if reason == "derivation_cycle":
        raise ValueError("Proposed derivation would create a cycle")
    if reason == "synonym_paronym_conflict":
        raise ValueError(
            "Synonym and paronym conflict for the same meanings. "
            "Review the existing link or use the dedicated Paronyms queue."
        )
    return True


def validate_additions(db, changes):
    if "lexeme_relations" not in changes:
        return
    _, added = changes["lexeme_relations"]
    if added:
        ids = {rid for (rid,) in added}
        for rid, reason in Graph(db).issues(db, only_ids=ids):
            raise ValueError(f"Invalid new relationship {rid}: {reason}")


def paronym_scopes(db, *, pending=False):
    """Normalize both endpoint order and sense order, including legacy rows."""
    scopes = defaultdict(set)
    sources = [("lexeme_relations", "relation_type='paronym'")]
    if pending:
        sources.append(
            ("paronym_review_items", "review_status IN ('pending','deferred')")
        )
        sources.append(
            (
                "relationship_review_items",
                "relation_type='paronym' AND review_status IN ('pending','deferred')",
            )
        )
    for table, condition in sources:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name=?", (table,)
        ).fetchone():
            continue
        for a, b, sa, sb in db.execute(
            f"SELECT source_lexeme_id,target_lexeme_id,source_sense_id,target_sense_id FROM {table} WHERE {condition}"
        ):
            a, b, _, sa, sb = canonical(a, b, "paronym", sa, sb)
            scopes[a, b].add((sa, sb))
    return scopes


def narrower(scopes, scope):
    """Distinct senses and crossing partial scopes must never be collapsed."""
    return any(
        other != scope
        and all(want is None or want == have for want, have in zip(scope, other))
        for other in scopes
    )


def derivation_path(graph, start, end):
    """Shortest directed path, including both endpoints, for an editor's audit."""
    from collections import deque

    todo = deque([start])
    prev = {start: None}
    while todo:
        word = todo.popleft()
        if word == end:
            path = []
            while word is not None:
                path.append(word)
                word = prev[word]
            return path[::-1]
        for child in sorted(graph.children.get(word, ())):
            if child not in prev:
                prev[child] = word
                todo.append(child)
    return []
