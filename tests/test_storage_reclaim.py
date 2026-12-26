"""Exercise backup archival with real SQLite files and an isolated Docker double."""

import io
import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts import (
    archive_backups as archive,
    retired_images as images,
    reclaim,
    restore,
    storage,
)


def database(path, admin=False):
    with closing(sqlite3.connect(path)) as db:
        for table in (
            ["django_content_type", "django_migrations"]
            if admin
            else archive.DICTIONARY
        ):
            db.execute(f"CREATE TABLE {table} (id integer)")
        db.execute("CREATE TABLE payload (data blob)")
        db.execute("INSERT INTO payload VALUES (zeroblob(65536))")
        db.commit()


def old(path, n):
    os.utime(path, (time.time() - 9000 - n,) * 2)


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repairs = self.root / "lexicon" / "repair-backups"
        self.repairs.mkdir(parents=True)
        self.folder = self.root / "backups"
        self.folder.mkdir()
        self.checkpoint = self.root / "processing/staged_refs_v1/result.json"
        self.checkpoint.parent.mkdir(parents=True)
        self.checkpoint.write_text("saved")
        self.pairs = []
        self.copies = []
        for n in range(5):
            pair = self.folder / f"20261224-141351-{n:06d}"
            pair.mkdir()
            database(pair / "lexicon.db")
            database(pair / "admin.sqlite3", True)
            for f in [*pair.iterdir(), pair]:
                old(f, n)
            self.pairs.append(pair)
            copy = self.repairs / f"before-core-20261224-141351-{n:06d}.db"
            database(copy)
            old(copy, n)
            self.copies.append(copy)

    def test_plan_excludes_hazards_and_pins(self):
        self.assertEqual(len(archive.archive_plan(self.root, True)), 5)
        self.assertEqual(len(archive.archive_plan(self.root, False)), 3)
        Path(str(self.copies[4]) + ".keep").touch()
        Path(str(self.copies[3]) + "-wal").touch()
        os.link(self.copies[2], self.root / "linked")
        (self.pairs[3] / ".ruslex-deployment-v1").touch()
        Path(str(self.pairs[4]) + ".keep").touch()
        self.assertFalse(archive.archive_plan(self.root, True))
        self.repairs.rename(self.root / "elsewhere")
        self.repairs.symlink_to(self.root / "elsewhere")
        with self.assertRaises(RuntimeError):
            archive.archive_plan(self.root, False)

    def test_compression_and_restore_round_trip(self):
        pair = self.pairs[-1]
        original = (pair / "lexicon.db").read_bytes()
        admin = (pair / "admin.sqlite3").read_bytes()
        for row in archive.archive_plan(self.root, True):
            self.assertGreater(archive.compact(row), 0)
        self.assertFalse(archive.archive_plan(self.root, True))
        self.assertEqual(admin, (pair / "admin.sqlite3").read_bytes())
        self.assertEqual(self.checkpoint.read_text(), "saved")
        self.assertTrue(self.copies[1].is_file())
        self.assertTrue(Path(str(self.copies[2]) + ".zip").is_file())
        self.assertTrue((self.pairs[2] / "lexicon.db").exists())
        archive.unpack(pair / "lexicon.db.zip", self.root / "check.db")
        self.assertEqual((self.root / "check.db").read_bytes(), original)
        database(self.root / "lexicon/lexicon.db")
        (self.root / "admin").mkdir()
        database(self.root / "admin/admin.sqlite3", True)
        with patch.object(restore, "data_root", return_value=self.root), patch.object(
            restore, "web_is_running", return_value=False
        ), patch(
            "sys.argv", ["restore", "--from", str(pair), "--confirm"]
        ), redirect_stdout(
            io.StringIO()
        ):
            restore.main()
        self.assertEqual(len(list(self.folder.glob("before-manual-restore-*"))), 1)
        self.assertTrue((pair / "lexicon.db.zip").exists())
        self.assertFalse(list(self.folder.glob(".unpack-*")))

    def test_failed_validation_or_changed_source_keeps_original(self):
        row = archive.archive_plan(self.root, False)[0]
        original = Path(row["source"])
        with patch.object(archive, "check_copy", side_effect=RuntimeError("corrupt")):
            with self.assertRaisesRegex(RuntimeError, "corrupt"):
                archive.compact(row)
        self.assertTrue(original.exists())
        self.assertFalse(list(self.repairs.glob("*.zip")))
        self.assertFalse(list(self.repairs.glob(".pack-*")))
        original.touch()
        with self.assertRaisesRegex(RuntimeError, "Changed"):
            archive.compact(row)

    def test_extended_retention_requires_separate_opt_in(self):
        (self.folder / storage.ENABLED).touch()
        with patch.object(images, "plan", return_value=[]), redirect_stdout(
            io.StringIO()
        ) as log:
            reclaim.reclaim(self.root, "maintain")
            self.assertTrue(self.copies[-1].exists())
            reclaim.reclaim(self.root, "plan")
            token = log.getvalue().split("--confirm ")[-1].strip()
            with self.assertRaisesRegex(RuntimeError, "stale"):
                reclaim.reclaim(self.root, "enable", confirm="stale")
            self.assertFalse(storage.reclaim_enabled(self.folder))
            reclaim.reclaim(self.root, "enable", confirm=token)
            self.assertTrue(storage.reclaim_enabled(self.folder))
            reclaim.reclaim(self.root, "disable")
            self.assertFalse(storage.reclaim_enabled(self.folder))
            self.assertTrue(storage.enabled(self.folder))


def image_id(c):
    return "sha256:" + c * 64


class ImageTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.tags = {
            image_id("a"): ["ruslex-ai-check:local"],
            image_id("b"): ["ruslex:previous"],
            image_id("c"): ["notes-notes:latest"],
            image_id("d"): ["ruslex:local"],
            image_id("e"): ["ruslex-processing:local"],
        }
        self.roles = {}
        self.dangling = []
        self.refs = []
        self.removed = []
        self.config = "ruslex-processing:local"
        self.mock = patch.object(images, "docker", side_effect=self.docker)
        self.mock.start()
        self.addCleanup(self.mock.stop)
        env = patch.dict(
            os.environ,
            {"DOCKER_HOST": "unix:///var/run/docker.sock", "DOCKER_CONTEXT": ""},
        )
        env.start()
        self.addCleanup(env.stop)

    def docker(self, *args):
        if args[0] == "compose":
            return [self.config]
        if args[:2] == ("container", "ls"):
            return [str(i) for i in range(len(self.refs))]
        if args[:2] == ("container", "inspect"):
            return self.refs
        if args[:2] == ("image", "ls"):
            if "dangling=true" in args:
                return self.dangling
            return [
                f"{image} {tag}" for image, tags in self.tags.items() for tag in tags
            ]
        if args[:2] == ("image", "inspect"):
            self.assertEqual(len(args), 3)
            image = args[-1]
            info = {
                "Id": image,
                "RepoTags": self.tags.get(image, []),
                "RepoDigests": [],
                "Created": "2025-01-01T00:00:00Z",
                "Config": {},
            }
            if image in self.roles:
                info["Config"]["Labels"] = {images.LABEL: self.roles[image]}
            return json.dumps([info], indent=2).splitlines()
        if args[:3] == ("image", "rm", "--no-prune"):
            self.assertEqual(len(args), 4)
            self.removed.append(args[-1])
            return []
        raise AssertionError(args)

    def test_inspect_handles_omitted_and_empty_metadata(self):
        image = image_id("a")
        for extra in (
            {},
            {"Config": None},
            {"Config": {}},
            {"Config": {"Labels": None}},
            {"Config": {"Labels": {}}},
            {"Config": {"Labels": {"other": "web"}}, "RepoTags": None},
        ):
            with self.subTest(extra=extra), patch.object(
                images, "docker", return_value=[json.dumps([{"Id": image, **extra}])]
            ):
                self.assertEqual(
                    images.inspect_image(image), (image, [], [], None, None)
                )

    def test_inspect_rejects_ambiguous_or_invalid_results(self):
        for payload in (
            [],
            [{}],
            [{}, {}],
            [{"Id": image_id("a"), "Config": {"Labels": "web"}}],
        ):
            with self.subTest(payload=payload), patch.object(
                images, "docker", return_value=[json.dumps(payload)]
            ), self.assertRaises(ValueError):
                images.inspect_image(image_id("a"))

    def test_ignore_already_removed_ids_and_unrelated_tags(self):
        self.assertEqual(images.plan(self.root, ["f" * 12, "c" * 12]), [])
        self.tags[image_id("a")] = ["ruslex-unknown:local"]
        self.assertEqual(images.plan(self.root, ["a" * 12]), [])

    def test_image_inspect_normalizes_local_registry_and_ids(self):
        self.tags["a" * 64] = ["docker.io/library/ruslex-ai-check:local"]
        actual, tags, *_ = images.inspect_image("a" * 64)
        self.assertEqual(actual, image_id("a"))
        self.assertEqual(tags, ["ruslex-ai-check:local"])

    def test_exact_retired_name_and_id_only_no_parent_prune(self):
        rows = images.plan(self.root, [c * 12 for c in "abcde"])
        self.assertEqual([r["id"] for r in rows], [image_id("a")])
        images.remove(self.root, rows)
        self.assertEqual(self.removed, [image_id("a")])

    def test_protect_changed_tags_custom_worker_and_stopped_containers(self):
        rows = images.plan(self.root, ["a" * 12])
        self.refs = [image_id("a") + " old:tag"]
        with self.assertRaises(RuntimeError):
            images.remove(self.root, rows)
        self.refs = []
        self.config = "ruslex-ai-check:local"
        self.assertFalse(images.plan(self.root, ["a" * 12]))
        self.config = "ruslex-processing:local"
        self.tags[image_id("a")].append("another-app:latest")
        with self.assertRaises(RuntimeError):
            images.remove(self.root, rows)
        self.assertEqual(self.removed, [])

    def test_only_tracked_untagged_images_with_spare_and_current(self):
        self.dangling = [image_id(c) for c in "1234"]
        directory = self.root / "releases/managed-images"
        directory.mkdir(parents=True)
        for c in "123":
            (directory / ("web-" + c * 64)).touch()
        # Unlabeled historical checks can be explicitly retired, but a build
        # marker alone cannot authorize automatic deletion.
        self.assertEqual(images.plan(self.root, []), [])
        self.roles.update({image: "web" for image in self.dangling})
        rows = images.plan(self.root, [])
        self.assertEqual(len(rows), 2)
        self.assertNotIn(image_id("4"), [r["id"] for r in rows])
        del self.tags[image_id("d")]
        self.assertFalse(images.plan(self.root, []))
