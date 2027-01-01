"""One explicit, backed-up upgrade for the shared lexicon contract."""

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from lexicon_core.disk_space import database_bytes, require_space
from lexicon_core.repair import migrate, rows, installed, VERSION


class Command(BaseCommand):
    help = "Plan, rehearse, or apply the versioned core repair; never calls AI"

    def add_arguments(self, parser):
        group = parser.add_mutually_exclusive_group()
        group.add_argument("--apply", action="store_true")
        group.add_argument("--rehearse", action="store_true")

    def handle(self, *args, **options):
        source = Path(settings.LEXICON_DB)
        if not source.is_file():
            raise CommandError("Existing lexicon is required")
        with sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as db:
            if not options["apply"] and not options["rehearse"]:
                self.stdout.write(
                    json.dumps(
                        {
                            "installed": installed(db),
                            "hidden_entries_to_delete": db.execute(
                                "SELECT count(*) FROM lexemes WHERE human_status='hidden'"
                            ).fetchone()[0],
                            "data_mutation": "none",
                        }
                    )
                )
                return
            if options["rehearse"]:
                with TemporaryDirectory(prefix="ruslex-repair-") as root:
                    require_space(
                        "repair rehearsal", [(Path(root), 2 * database_bytes(source))]
                    )
                    target = sqlite3.connect(Path(root) / "lexicon.db")
                    db.backup(target)
                    first = migrate(target)
                    second = migrate(target)
                    assert not second["changed"]
                    assert (
                        target.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                    )
                    assert not target.execute("PRAGMA foreign_key_check").fetchall()
                    target.close()
                    self.stdout.write(
                        json.dumps(
                            {
                                "rehearsal": first,
                                "idempotent": True,
                                "live_mutation": "none",
                            }
                        )
                    )
                    return
            if (
                installed(db)
                and db.execute(
                    "SELECT 1 FROM _rx_versions WHERE version=?", (VERSION,)
                ).fetchone()
            ):
                self.stdout.write(json.dumps({"version": VERSION, "changed": False}))
                return
            backup_dir = settings.DATA_DIR / "lexicon" / "repair-backups"
            require_space(
                "core upgrade",
                [
                    (backup_dir, database_bytes(source)),
                    (source.parent, database_bytes(source)),
                ],
            )
            backup_dir.mkdir(exist_ok=True)
            backup = (
                backup_dir
                / f"before-core-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S-%f')}.db"
            )
            with sqlite3.connect(backup) as copy:
                db.backup(copy)
            backup.chmod(0o600)
        with sqlite3.connect(source) as db:
            result = migrate(db)
        self.stdout.write(json.dumps({**result, "backup": str(backup)}))
