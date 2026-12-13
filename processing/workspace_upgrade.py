"""Rehearse an old workspace upgrade without discarding saved AI batches.

Only an unchanged live baseline is supported. Never remap paid output's IDs or
force a candidate over later manual edits. Originals are retained on confirmation.
"""

import hashlib
import json
import shutil
import sqlite3
import tempfile
from pathlib import Path

from lexicon_core import repair
from .promotion import workspace_paths, _compare, _live_matches_baseline, _integrity
from .storage import snapshot, read_database, atomic_json


def _current(db):
    return repair.installed(db) and bool(
        db.execute(
            "SELECT 1 FROM _rx_versions WHERE version=?", (repair.VERSION,)
        ).fetchone()
    )


def upgrade(live: Path, workspace: Path, *, confirmed=False):
    if (workspace / "promotion.json").exists():
        return {"upgraded": False, "reason": "Already promoted; resume book-aftercare"}
    baseline, candidate = workspace_paths(workspace)
    with read_database(live) as db:
        if not _current(db):
            raise ValueError("Upgrade the live database through manage.sh deploy first")
    with read_database(baseline) as db:
        legacy_evidence = not repair.installed(db)
        if _current(db):
            with read_database(live) as current:
                _live_matches_baseline(db, current)
            return {
                "upgraded": False,
                "reason": "Workspace already uses current schema",
            }
    with tempfile.TemporaryDirectory(prefix=".core-upgrade-", dir=workspace) as temp:
        root = Path(temp)
        copies = [root / "baseline.db", root / "candidate.db"]
        for source, dest in zip((baseline, candidate), copies):
            snapshot(source, dest)
            with sqlite3.connect(dest) as db:
                result = repair.migrate(db)
                if result.get("normalized_aliases"):
                    raise RuntimeError(
                        "Legacy identities changed; automatic workspace reuse is unsafe. Saved batches were left untouched"
                    )
                _integrity(db)
        with read_database(copies[0]) as base, read_database(
            copies[1]
        ) as proposed, read_database(live) as current:
            _live_matches_baseline(base, current)
            if list(
                base.execute("SELECT lemma,pos FROM _rx_deleted ORDER BY lemma,pos")
            ) != list(
                current.execute("SELECT lemma,pos FROM _rx_deleted ORDER BY lemma,pos")
            ):
                raise RuntimeError(
                    "Deletion history changed; cannot reuse this workspace"
                )
            changes = _compare(base, proposed)
            columns, links = changes["lexeme_pages"]
        with sqlite3.connect(copies[1]) as db:
            for values in links.values() if legacy_evidence else ():
                row = dict(zip(columns, values))
                db.execute(
                    "INSERT OR IGNORE INTO _rx_evidence_candidates(lexeme_id,page_id,surface,context,count) VALUES(?,?,?,?,?)",
                    tuple(
                        row[k]
                        for k in ("lexeme_id", "page_id", "surface", "context", "count")
                    ),
                )
                db.execute(
                    "DELETE FROM lexeme_pages WHERE lexeme_id=? AND page_id=? AND surface=?",
                    (row["lexeme_id"], row["page_id"], row["surface"]),
                )
            _integrity(db)
        report = {
            "upgraded": False,
            "compatible": True,
            "links_needing_validation": len(links) if legacy_evidence else 0,
            "saved_ai_files": "untouched",
            "live_mutation": "none",
        }
        if not confirmed:
            return report
        archive = workspace / "before-core-upgrade"
        if archive.exists():
            archive = workspace / f"before-core-upgrade-v{repair.VERSION}"
        archive.mkdir(exist_ok=False)
        manifest_path = workspace / "manifest.json"
        for path in (baseline, candidate, manifest_path):
            shutil.copy2(path, archive / path.name)
        try:
            for dest, source in zip((baseline, candidate), copies):
                shutil.copy2(source, dest)
            manifest = json.loads(manifest_path.read_text())
            manifest["baseline_sha256"] = hashlib.sha256(
                baseline.read_bytes()
            ).hexdigest()
            manifest["core_upgrade"] = repair.VERSION
            atomic_json(manifest_path, manifest)
            workspace_paths(workspace)
        except Exception:
            for path in (baseline, candidate, manifest_path):
                shutil.copy2(archive / path.name, path)
            raise
        return {**report, "upgraded": True, "originals": str(archive)}
