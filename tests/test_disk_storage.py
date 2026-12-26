"""Storage tests use isolated databases and never talk to Docker."""

import io
import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing, redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

from lexicon_core import disk_space as space
from scripts import storage
from scripts.backup import backup_both


def make_db(path, table="lexemes"):
    with closing(sqlite3.connect(path)) as db:
        db.execute(f"CREATE TABLE {table}(id integer)")


def age(path, seconds=7200):
    stamp = time.time() - seconds
    os.utime(path, (stamp, stamp))


class SpaceTest(unittest.TestCase):
    def test_shared_mount_consumes_sum_separate_mounts_keep_own_reserves(self):
        stats = dict(free=space.RESERVE + 100, inodes=5000)
        needs = [(Path("/a"), 70), (Path("/b"), 70)]
        with patch.object(space, "volume", return_value=(1, stats)):
            with self.assertRaisesRegex(RuntimeError, "storage plan"):
                space.require_space("test", needs)
        with patch.object(space, "volume", side_effect=[(1, stats), (2, stats)]):
            space.require_space("test", needs)

    def test_wal_and_inode_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.db"
            path.write_bytes(b"a" * 42)
            (Path(tmp) / "a.db-wal").write_bytes(b"x" * 13)
            self.assertEqual(space.database_bytes(path), 55)
            with patch.object(
                space,
                "volume",
                return_value=(1, dict(free=100 * space.RESERVE, inodes=1)),
            ):
                with self.assertRaisesRegex(RuntimeError, "inodes"):
                    backup_both(Path(tmp))
            self.assertFalse((Path(tmp) / "backups").exists())

    def test_no_space_stops_before_any_image_build_or_service_stop(self):
        from scripts import release

        with tempfile.TemporaryDirectory() as tmp, patch.object(
            release, "preflight", return_value=Path(tmp)
        ), patch.object(release, "compose") as compose, patch.object(
            release, "build"
        ) as build, patch.object(
            space, "volume", return_value=(1, dict(free=0, inodes=9999))
        ):
            with self.assertRaisesRegex(RuntimeError, "Insufficient"):
                release.deploy()
            compose.assert_not_called()
            build.assert_not_called()


class BackupTest(unittest.TestCase):
    def setUp(self):
        clock = patch("time.time", return_value=1798196400)
        clock.start()
        self.addCleanup(clock.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "backups"
        self.folder.mkdir()
        self.status = self.root / "processing/status/storage-summary"
        self.work = self.root / "processing/staged_refs_v1"
        self.work.mkdir(parents=True)
        (self.work / "result.json").write_text("saved checkpoint")

    def run_action(self, action, token=None):
        self.output = io.StringIO()
        with redirect_stdout(self.output), redirect_stderr(io.StringIO()):
            return storage.operate(self.root, action, token)

    def snapshot(self, index, seconds=7200, table="lexemes"):
        path = (
            self.folder
            / f"before-stress-book-reference-review-20261224-141351-{index:06d}.db"
        )
        make_db(path, table)
        age(path, seconds + index)
        return path

    def pair(self, index, marked=True):
        path = self.folder / f"20261224-111111-{index:06d}"
        path.mkdir()
        make_db(path / "lexicon.db")
        make_db(path / "admin.sqlite3", "django_migrations")
        if marked:
            (path / storage.DEPLOY).touch()
        for f in [*path.iterdir(), path]:
            age(f, 7200 + index)
        return path

    def token(self):
        return storage.digest(storage.inventory(self.folder))

    def test_successful_deploy_protects_schema_changes(self):
        from scripts import release

        (self.root / "admin").mkdir()
        (self.root / "lexicon").mkdir()
        make_db(self.root / "lexicon" / "lexicon.db")
        admin = self.root / "admin" / "admin.sqlite3"
        with closing(sqlite3.connect(admin)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE django_migrations(app TEXT, name TEXT)")

        def new_migration():
            with closing(sqlite3.connect(admin)) as db:
                db.execute("INSERT INTO django_migrations VALUES('accounts','new')")
                db.commit()

        for core, change, expected in [
            (False, None, 1),
            (True, None, 1),
            (False, new_migration, 1),
        ]:
            with patch.object(
                release, "preflight", return_value=self.root
            ), patch.object(
                release, "preserve_previous_image", return_value="previous"
            ), patch.object(
                release, "build"
            ), patch.object(
                release, "call", return_value=""
            ), patch.object(
                release, "schema_upgrade_pending", return_value=core
            ), patch.object(
                release, "compose", return_value=""
            ), patch.object(
                release, "migrate", side_effect=change
            ), patch.object(
                release, "healthcheck"
            ), redirect_stdout(
                io.StringIO()
            ):
                release.deploy()
            self.assertEqual(
                sum(r["kind"] == "deployment" for r in storage.inventory(self.folder)),
                expected,
            )
        self.assertEqual(len(storage.inventory(self.folder)), 3)

    def test_preview_does_not_write_or_allow_stale_confirmation(self):
        files = [self.snapshot(i) for i in range(7)]
        info = self.run_action("plan")
        self.assertEqual(info["eligible"], 2)
        token = self.token()
        self.assertIn(token, self.output.getvalue())
        self.assertFalse(self.status.exists())
        Path(str(files[-1]) + ".keep").touch()
        with self.assertRaisesRegex(RuntimeError, "stale"):
            self.run_action("enable", token)
        self.assertFalse(storage.enabled(self.folder))
        self.assertTrue(all(p.exists() for p in files))

    def test_only_allowlisted_unpinned_snapshots_rotate_and_disable_sticks(self):
        files = [self.snapshot(i) for i in range(11)]
        Path(str(files[6]) + ".keep").touch()
        Path(str(files[7]) + "-wal").touch()
        os.link(files[8], self.root / "also.db")
        files[9].write_text("incomplete")
        extra = (
            self.folder
            / "before-stress-book-reference-review-20261224-141351-111111.db"
        )
        extra.symlink_to(files[10])
        protected = [
            "before-promotion-20261224-111111-111111.db",
            "mine.db",
            "before-stress-schema-20261224-111111-111111.db",
        ]
        for name in protected:
            make_db(self.folder / name)
            age(self.folder / name, 40 * 86400)
        self.run_action("maintain")
        self.assertTrue(files[5].exists())
        info = self.run_action("enable", self.token())
        self.assertTrue(info["enabled"])
        self.assertEqual(info["eligible"], 0)
        self.assertTrue(all(p.exists() for p in files[:5] + files[6:10]))
        self.assertFalse(files[5].exists())
        self.assertTrue(extra.is_symlink())
        self.assertTrue(all((self.folder / n).exists() for n in protected))
        self.assertEqual((self.work / "result.json").read_text(), "saved checkpoint")
        self.assertEqual(info, json.loads(self.status.read_text()))
        self.assertNotIn("book-reference", self.status.read_text())
        old = self.snapshot(100)
        self.run_action("maintain")
        self.assertFalse(old.exists())
        self.run_action("disable")
        old = self.snapshot(101)
        self.run_action("maintain")
        self.assertTrue(old.exists())

    def test_protect_recent_daily_and_weekly_recovery_points(self):
        for i in range(5):
            self.snapshot(i, seconds=500)
        recent = self.snapshot(6, seconds=600)
        daily = self.snapshot(7, seconds=2 * 86400)
        weekly = self.snapshot(8, seconds=15 * 86400)
        expired = self.snapshot(9, seconds=40 * 86400)
        self.run_action("cleanup", self.token())
        self.assertTrue(all(p.exists() for p in (recent, daily, weekly)))
        self.assertFalse(expired.exists())
        self.assertFalse(storage.enabled(self.folder))

    def test_deployment_pairs_rotate_together_and_manual_or_extra_files_protected(self):
        pairs = [self.pair(i) for i in range(4)]
        manual = self.pair(4, marked=False)
        extra = self.pair(5)
        (extra / "notes").touch()
        self.run_action("cleanup", self.token())
        self.assertFalse(pairs[-1].exists())
        for path in pairs[:3] + [manual, extra]:
            self.assertTrue((path / "admin.sqlite3").exists())
            self.assertTrue((path / "lexicon.db").exists())

    def test_invalid_retained_database_blocks_all_deletions(self):
        self.snapshot(0, table="unrelated")
        for i in range(1, 7):
            self.snapshot(i)
        pairs = [self.pair(i) for i in range(4)]
        before = set(self.folder.iterdir())
        with self.assertRaisesRegex(RuntimeError, "Invalid retained"):
            self.run_action("enable", self.token())
        self.assertEqual(before, set(self.folder.iterdir()))
        self.assertTrue(all(p.exists() for p in pairs))

    def test_refuse_symlink_backup_root(self):
        self.folder.rename(self.root / "real")
        self.folder.symlink_to(self.root / "real", target_is_directory=True)
        with self.assertRaises(RuntimeError):
            self.run_action("plan")

    def test_status_filters_untrusted_content(self):
        try:
            from dictionary.operations import storage_report
        except ModuleNotFoundError as exc:
            if exc.name == "django":
                self.skipTest("Django not installed")
            raise
        info = self.run_action("refresh")
        self.status.write_text(json.dumps({**info, "path": "private"}))
        self.assertEqual(storage_report(self.status.parent)["backups"], info)
        for invalid in ({"size": "not a number"}, {"enabled": 1}, {"count": -1}):
            self.status.write_text(json.dumps({**info, **invalid}))
            result = storage_report(self.status.parent)
            self.assertIsNone(result["backups"])
            self.assertIsNotNone(result["disk"])
