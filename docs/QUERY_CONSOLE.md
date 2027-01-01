# Query console

Open **Query console** in the sidebar or `/query`. The page and its API require
the separate `accounts.query_lexicon` permission. It is automatically available
to active superusers through Django's standard permission handling. Ordinary
users, staff, Reviewers and Editors do not receive it automatically.

After deploying, use **Django Admin → Users → your user → Groups → Query user**
to grant access, or assign **Run read-only lexicon SQL queries** directly.
The normal deployment migrates administrative permission metadata and initializes
the new group. This feature does not migrate or change dictionary records.

The page includes a schema reference, a **Saved paronym pairs** preset and a SQL editor.
Click **Run query** or press Ctrl/⌘+Enter. Results appear as a scrollable table with
sortable columns, a local text filter, explicit NULL markers and CSV download.
Duplicate column names remain separate. Large integers are returned as text to
preserve every digit; BLOBs are shown as hexadecimal strings. Filtering/sorting
and CSV export use the returned rows, not the entire database.

Each run accepts one read-only SELECT/WITH statement. Joins, CTEs, aggregations
and window functions are supported. The default result limit is 200 rows, with
a selectable maximum of 1,000. Output stops at 1 MB and reports truncation.
Queries are interrupted after two seconds; use WHERE, LIMIT and OFFSET to
retrieve smaller slices. A list of permitted read-only SQL functions is maintained
in `backend/dictionary/query_console.py`.

SQL is executed on a fresh SQLite connection opened in read-only mode to the
lexicon database alone. SQLite's authorizer blocks writes, PRAGMAs, attachments,
extensions and unsupported functions. The authentication database is never attached.
The API enforces the permission and CSRF protection and sends `Cache-Control:
no-store`. Query text/results are not recorded in server query history or logs.
Grant this permission only to users who may read all dictionary data, including
hidden entries, private notes and review tables.

## Saved paronym pairs

The preset lists actual saved relationships, including manually entered ones.
Unapproved AI proposals remain in the review inbox.

When paronym review storage is initialized, two more presets are available.
**Paronym audit statistics** counts saved links, staged proposals by decision and
synonym links removed by approved decisions. These database totals cover all
staged audits. **Paronym proposals** lists staged findings with their decision,
reason and model; `pair_has_saved_paronym` means that pair has a saved link at
some meaning scope. An empty saved-pair list can coexist with many pending proposals.
Findings that have not been staged exist only in the processing workspace.
Use `./process.sh paronyms stats AUDIT_NAME` for statistics specific to one audit,
including unstaged findings and confidence counts.

```sql
SELECT
    a.lemma AS word_1,
    b.lemma AS word_2,
    sa.meaning AS meaning_1,
    sb.meaning AS meaning_2,
    r.source_lexeme_id AS word_1_id,
    r.target_lexeme_id AS word_2_id
FROM lexeme_relations AS r
LEFT JOIN lexemes AS a ON a.id = r.source_lexeme_id
LEFT JOIN lexemes AS b ON b.id = r.target_lexeme_id
LEFT JOIN senses AS sa ON sa.id = r.source_sense_id
LEFT JOIN senses AS sb ON sb.id = r.target_sense_id
WHERE r.relation_type = 'paronym'
ORDER BY a.lemma, b.lemma;
```
