"""Bounded reads of sanitized worker snapshots; no worker or Docker access."""

import json
import time
from pathlib import Path
from django.conf import settings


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
        "note": "Scan, proposal staging, and saved dictionary changes are separate steps.",
    }
