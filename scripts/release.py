#!/usr/bin/env python3
"""Build and deploy only Ruslex; never modify shared Caddy or other apps.

Uses the current Git working tree. Default deploy requires a clean tree.
Deploy coordinates the versioned lexicon upgrade and Django admin migrations.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
import time
import urllib.request
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lexicon_core.disk_space import preflight as check_space
from scripts.storage import DEPLOY
from scripts.backup import backup_both


def call(*command: str, capture: bool = False) -> str:
    print("+", " ".join(command), flush=True)
    result = subprocess.run(
        command,
        cwd=ROOT,
        text=True,
        check=True,
        stdout=subprocess.PIPE if capture else None,
    )
    return result.stdout.strip() if capture else ""


def compose(*args: str, capture: bool = False) -> str:
    return call("docker", "compose", *args, capture=capture)


def commit() -> str:
    try:
        return call("git", "rev-parse", "HEAD", capture=True)
    except subprocess.CalledProcessError:
        return "unknown"


def preflight(allow_dirty=False):
    if not (ROOT / ".env").is_file():
        raise RuntimeError("Missing .env; run ./manage.sh init")
    if not allow_dirty and call("git", "status", "--porcelain", capture=True):
        raise RuntimeError(
            "Uncommitted code changes; commit first or explicitly use --allow-dirty"
        )
    compose("config", "--quiet")
    call("docker", "network", "inspect", "proxy", capture=True)
    from install import validate_database

    data_root = next(
        (
            line.split("=", 1)[1]
            for line in (ROOT / ".env").read_text().splitlines()
            if line.startswith("DATA_ROOT=")
        ),
        "/srv/data/ruslex",
    )
    validate_database(Path(data_root) / "lexicon" / "lexicon.db")
    return Path(data_root)


def healthcheck():
    endpoint = "http://127.0.0.1:8790/healthz"
    for _ in range(30):
        try:
            with urllib.request.urlopen(endpoint, timeout=3) as response:
                if response.status == 200 and response.read().strip() == b"ok":
                    return
        except OSError:
            pass
        time.sleep(2)
    raise RuntimeError(f"Ruslex did not become healthy at {endpoint}")


def migrate():
    for command in (
        ("repair_lexicon", "--apply"),
        ("check_lexicon",),
        ("migrate", "--database=default", "--noinput"),
        ("initialize_roles",),
        ("check",),
    ):
        compose(
            "run",
            "--rm",
            "--no-deps",
            "--entrypoint",
            "python",
            "web",
            "manage.py",
            *command,
        )


def build():
    compose("build", "web")


def preserve_previous_image() -> str:
    """Preserve the deployed image if Docker can still access it locally.

    Compose can report the ID recorded on a container even after that image
    has disappeared from the local image store. Such an ID cannot be tagged.
    This is a missing rollback opportunity, not a reason to stop a release.
    """
    image_ids = compose("images", "-q", "web", capture=True).splitlines()
    if not image_ids:
        print("No previous web image found; this release has no image rollback point")
        return ""

    for image_id in image_ids:
        try:
            # Check *before* tagging: a container's historical image ID may
            # no longer exist in Docker's local image store.
            call("docker", "image", "inspect", image_id, capture=True)
            call("docker", "image", "tag", image_id, "ruslex:previous")
            return image_id
        except subprocess.CalledProcessError:
            print(
                f"WARNING: Previous web image {image_id} is not available "
                "for tagging; cannot preserve it for rollback",
                file=sys.stderr,
            )

    print(
        "WARNING: No usable previous image was saved. The release can "
        "continue, but automatic image rollback will not be available.",
        file=sys.stderr,
    )
    return ""


def schema_upgrade_pending(root):
    from lexicon_core.repair import VERSION

    path = root / "lexicon" / "lexicon.db"
    if not path.is_file():
        return False  # preflight validates real deployments
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='_rx_versions'"
        ).fetchone():
            return True
        return not db.execute(
            "SELECT 1 FROM _rx_versions WHERE version=?", (VERSION,)
        ).fetchone()


def admin_migrations(path, *, snapshot=False):
    options = "?mode=ro&immutable=1" if snapshot else "?mode=ro"
    with closing(sqlite3.connect(path.resolve().as_uri() + options, uri=True)) as db:
        return set(db.execute("SELECT app, name FROM django_migrations"))


def deploy(*, allow_dirty=False):
    root = preflight(allow_dirty)
    check_space(root, "deploy")
    (root / "processing" / "status").mkdir(parents=True, exist_ok=True)
    (root / "source-media").mkdir(parents=True, exist_ok=True)
    previous_image = preserve_previous_image()
    build()
    upgrading = schema_upgrade_pending(root)
    if upgrading:
        running = call(
            "docker",
            "ps",
            "-q",
            "--filter",
            "label=com.docker.compose.project=ruslex-processing",
            capture=True,
        )
        if running.strip():
            raise RuntimeError(
                "Processing is running. Stop or finish it before the core migration; saved batches are retained."
            )
    check_space(root, "migration")
    was_running = call(
        "docker", "compose", "ps", "--status", "running", "-q", "web", capture=True
    )
    compose("stop", "web")
    # Capture the last web edit, after writers stop and before either migration.
    try:
        backup = backup_both(root)
        check_space(root, "after-backup")
    except Exception:
        if was_running:
            compose("start", "web")
        raise
    try:
        migrate()
        compose("up", "-d", "--no-deps", "--force-recreate", "web")
        healthcheck()
    except Exception:
        if upgrading:
            print(
                "Core upgrade failed. Web remains stopped: restore the coordinated database backup and matching code before rollback. See docs/CORE_REPAIR_RELEASE.md.",
                file=sys.stderr,
            )
            raise
        print(
            "Deployment failed; attempting to restore the previous web image",
            file=sys.stderr,
        )
        if previous_image:
            # The saved tag is the verified rollback image, even if Docker
            # changed other tags or removed the original ID during the build.
            call("docker", "image", "tag", "ruslex:previous", "ruslex:local")
            compose("up", "-d", "--no-deps", "--force-recreate", "web")
        else:
            print(
                "WARNING: No previous image was available; the previous "
                "website cannot be restored automatically. See "
                "docs/DEPLOYMENT.md for manual recovery.",
                file=sys.stderr,
            )
        # Admin DB migration rollback requires an explicit restore procedure.
        raise
    # Only a successful deployment with unchanged schemas may rotate as a pair.
    if not upgrading:
        try:
            if admin_migrations(
                backup / "admin.sqlite3", snapshot=True
            ) == admin_migrations(root / "admin" / "admin.sqlite3"):
                (backup / DEPLOY).touch(mode=0o600, exist_ok=False)
        except (OSError, sqlite3.Error) as exc:
            print(f"Keeping deployment backup protected ({exc})", file=sys.stderr)
    output = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "commit": commit(),
        "image": compose("images", "-q", "web", capture=True),
        "previous_image": previous_image,
    }
    directory = root / "releases"
    directory.mkdir(exist_ok=True, parents=True)
    with (directory / "deployments.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(output) + "\n")
    print("Deployed Ruslex successfully; shared Caddy was not restarted")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command", choices=("preflight", "build", "migrate", "deploy", "health")
    )
    parser.add_argument("--allow-dirty", action="store_true")
    args = parser.parse_args()
    if args.command == "preflight":
        root = preflight(allow_dirty=args.allow_dirty)
        check_space(root, "deploy")
        print(root)
    elif args.command == "build":
        check_space(preflight(allow_dirty=True), "build")
        build()
    elif args.command == "migrate":
        raise RuntimeError(
            "Use ./manage.sh deploy for the coordinated database upgrade"
        )
    elif args.command == "deploy":
        deploy(allow_dirty=args.allow_dirty)
    else:
        healthcheck()


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        sys.exit(f"ERROR: {exc}")
