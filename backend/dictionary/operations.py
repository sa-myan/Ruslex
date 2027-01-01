"""Bounded reads of sanitized worker snapshots; no worker or Docker access."""

import json
import time
from pathlib import Path
from django.conf import settings
from lexicon_core.disk_space import volume, MIN_INODES, RESERVE


def storage_report(root):
    result = {"reserve": RESERVE, "backups": None, "disk": None}
    try:
        _, disk = volume(root.parent / "lexicon")
        disk["low"] = disk["free"] < 4 * RESERVE or (
            disk["inodes"] is not None and disk["inodes"] < MIN_INODES
        )
        result["disk"] = disk
    except OSError:
        pass
    try:
        path = root / "storage-summary"
        if path.is_symlink() or not path.is_file():
            return result
        with path.open("rb") as file:
            data = file.read(4097)
        if len(data) > 4096:
            return result
        raw = json.loads(data)
        keys = ("count", "size", "eligible", "eligible_bytes", "updated_at", "free")
        if (
            isinstance(raw, dict)
            and type(raw.get("enabled")) is bool
            and all(type(raw.get(k)) is int and 0 <= raw[k] <= 2**53 - 1 for k in keys)
            and raw["updated_at"] <= time.time() + 60
        ):
            result["backups"] = {k: raw[k] for k in (*keys, "enabled")}
    except (OSError, ValueError, RecursionError):
        pass
    return result


def report():
    root = Path(settings.DATA_DIR) / "processing-status"
    result = []
    for file in sorted(root.glob("*.json"), reverse=True)[:100]:
        try:
            if file.is_symlink() or file.stat().st_size > 50_000:
                continue
            row = json.loads(file.read_text())
        except (ValueError, OSError):
            continue
        if not isinstance(row, dict):
            continue
        allowed = {
            k: row.get(k)
            for k in (
                "id",
                "task",
                "workspace",
                "model",
                "active_model",
                "requested_model",
                "state",
                "completed",
                "total",
                "stage",
                "updated_at",
                "retry_at",
                "events",
                "next",
            )
        }
        if (
            allowed["state"] in {"running", "waiting"}
            and time.time() - float(allowed["updated_at"] or 0) > 45
        ):
            allowed["state"] = "stopped_or_unreachable"
            allowed["next"] = "Inspect persistent logs, then resume the same audit."
        result.append(allowed)
    return {
        "runs": result,
        "storage": storage_report(root),
        "note": "Scan, proposal staging, and saved dictionary changes are separate steps.",
    }
