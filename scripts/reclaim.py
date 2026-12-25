"""Reviewed archival of old database copies and selective Ruslex image removal."""

import argparse
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import retired_images as images
from scripts.archive_backups import archive_plan, compact
from scripts.backup import data_root
from scripts.storage import RECLAIM, digest, locked, reclaim_enabled, operate
from lexicon_core.disk_space import MIB, volume


def preview(archives, removals, retired, token):
    for group in ("historical", "repair"):
        rows = [r for r in archives if r["group"] == group]
        print(
            f"Compress {len(rows)} {group} copies ({sum(r['size'] for r in rows)/MIB:.1f} MiB before compression)"
        )
        for row in rows:
            print("  ", row["source"])
    print("Images to remove:", len(removals))
    for row in removals:
        print("  ", row["name"], row["id"])
    for prefix in retired:
        if not any(row["id"][7:].startswith(prefix) for row in removals):
            print("Missing, protected or in use:", prefix)
    print("One-time actions include historical copies and selected retired checks.")
    print(
        "Automatic maintenance covers older repair copies and tracked untagged builds only."
    )
    print(
        "./manage.sh storage reclaim enable --confirm",
        token,
        *(["--retired", *retired] if retired else []),
    )


def reclaim(root, action, retired=(), confirm=None, build=None):
    folder = root / "backups"
    if action == "maintain" and not reclaim_enabled(folder):
        return
    with locked(folder):
        if action == "disable":
            if reclaim_enabled(folder):
                (folder / RECLAIM).unlink()
            return
        if action == "maintain":
            if not reclaim_enabled(folder):
                return
            if build:
                images.record(root, build)
        manual = action in {"plan", "enable", "apply"}
        if not manual and retired:
            raise ValueError("Retired image IDs require an explicit preview")
        archives = archive_plan(root, historical=manual)
        removals = images.plan(root, retired)
        token = digest(["reclaim-v1", str(root), archives, removals, retired])
        if action == "plan":
            preview(archives, removals, retired, token)
            return
        if manual and token != confirm:
            raise RuntimeError("Missing or stale confirmation. Preview again.")
        if not manual and action != "maintain":
            raise ValueError("Unknown action")
        before = volume(folder)[1]["free"]
        images.remove(root, removals)
        savings = 0
        for row in archives:
            saved = compact(row)
            savings += saved
            if saved:
                print(
                    f"Archived {row['source']} (saved {saved/MIB:.1f} MiB)", flush=True
                )
        if action == "enable" and not reclaim_enabled(folder):
            (folder / RECLAIM).touch(mode=0o600, exist_ok=False)
        if manual or archives or removals:
            print(
                f"Compressed backups saved {savings/MIB:.1f} MiB. Backup filesystem free space change {(volume(folder)[1]['free']-before)/MIB:+.1f} MiB."
            )
    if manual or archives or removals:
        operate(root, "refresh")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "action", choices=("plan", "enable", "apply", "disable", "maintain")
    )
    cli.add_argument("--retired", nargs="+", default=[])
    cli.add_argument("--confirm")
    cli.add_argument("--build", choices=tuple(images.CURRENT))
    args = cli.parse_args()
    try:
        reclaim(data_root(), args.action, args.retired, args.confirm, args.build)
    except (
        OSError,
        ValueError,
        RuntimeError,
        sqlite3.Error,
        zipfile.BadZipFile,
        subprocess.SubprocessError,
    ) as exc:
        sys.exit(f"Storage maintenance stopped: {exc}")
