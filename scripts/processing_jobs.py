#!/usr/bin/env python3
"""Read-only inventory of Ruslex AI containers, including already-running jobs."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from processing.provider import cooldown_deadline

TASKS = {
    ("book-run",): "Book processing",
    ("book-stress-run",): "Book stress / yo review",
    ("enrich-run",): "Lexical enrichment",
    ("resolve",): "OCR word review",
    ("paronyms", "run"): "Paronym audit",
    ("stress", "ai-run"): "Stress / yo review",
    ("constructions", "scan"): "Construction extraction",
    ("sense-cleanup", "suggest"): "Meaning review",
}
INSPECT = (
    '{"id":{{json .Id}},"name":{{json .Name}},"command":{{json .Config.Cmd}},'
    '"state":{{json .State.Status}},"started_at":{{json .State.StartedAt}},'
    '"mounts":{{json .Mounts}}}'
)


def docker(*args):
    return subprocess.run(
        ["docker", *args],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=15,
        check=False,
    )


def option(args, name):
    for index, value in enumerate(args):
        if value.startswith(name + "="):
            return value.split("=", 1)[1]
        if value == name and index + 1 < len(args):
            return args[index + 1]
    return None


def task(command):
    """Recognize analysis commands, excluding auth, plans and offline promotion."""
    if not isinstance(command, list):
        return None
    for index in range(len(command) - 1):
        if command[index : index + 2] == ["-m", "processing.cli"]:
            args = command[index + 2 :]
            for prefix, label in TASKS.items():
                if args[: len(prefix)] == list(prefix):
                    tail = args[len(prefix) :]
                    workspace = (
                        tail[0] if tail and not tail[0].startswith("-") else None
                    )
                    return {
                        "processing": label,
                        "workspace": workspace,
                        "book": option(tail, "--book"),
                        "model": option(tail, "--model"),
                        "verify_model": option(tail, "--verify-model"),
                        "dry_run": "--dry-run" in tail,
                    }
    return None


def log_progress(output):
    """Extract only structured progress, never echo prompts or full model responses."""
    result = {"stage": None, "completed": None, "total": None, "retry_at": 0}
    for line in output.splitlines():
        limit = re.match(r"^\[AI provider\].*?waiting until ([0-9T:+-]+)", line)
        if limit:
            try:
                result["retry_at"] = datetime.fromisoformat(limit[1]).timestamp()
            except ValueError:
                pass
        event = re.match(r"^\[AI ([a-zA-Z0-9_-]+)\] (.*)", line)
        if not event or event[1] == "provider":
            continue
        if result["stage"] != event[1]:
            result.update(stage=event[1], completed=None, total=None)
        result["retry_at"] = 0
        count = re.match(
            r"(?:start:|saved:|complete:|paused:|failed after)\s*(\d+)/(\d+)", event[2]
        )
        if count:
            result.update(completed=int(count[1]), total=int(count[2]))
    return result


def describe(container, logs, *, now):
    info = task(container.get("command"))
    if info is None:
        return None
    mounts = {
        m["Destination"]: Path(m["Source"])
        for m in container.get("mounts", [])
        if m.get("Type") == "bind"
    }
    workspace = info["workspace"]
    # book-run remembers its model/book, so the current argv may omit them.
    if "/work" in mounts and workspace and re.fullmatch(r"[a-zA-Z0-9_-]+", workspace):
        try:
            settings = json.loads(
                (mounts["/work"] / workspace / "book-run-settings.json").read_text()
            )
            for field in ("model", "verify_model", "book"):
                if not info[field] and isinstance(settings.get(field), str):
                    info[field] = settings[field]
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    progress = log_progress(logs)
    deadline = progress.pop("retry_at")
    state_root = mounts.get("/state")
    cooldown_readable = state_root is not None and bool(
        info["model"] or info["verify_model"]
    )
    if state_root:
        for model in (info["model"], info["verify_model"]):
            if model:
                try:
                    deadline = max(
                        deadline,
                        cooldown_deadline(model, state_root / "data/ruslex-ai"),
                    )
                except (OSError, ValueError, KeyError, TypeError):
                    cooldown_readable = False
    state = container["state"]
    waiting = state == "running" and deadline > now
    return {
        "container": container["name"].lstrip("/"),
        "state": "provider_cooldown" if waiting else state,
        "started_at": container["started_at"],
        **info,
        **progress,
        "provider_retry_at": (
            datetime.fromtimestamp(deadline, timezone.utc).isoformat(timespec="seconds")
            if waiting
            else None
        ),
        "cooldown_readable": cooldown_readable,
    }


def collect(*, project="ruslex-processing", run=docker):
    listing = run(
        "ps",
        "--all",
        "--quiet",
        "--filter",
        f"label=com.docker.compose.project={project}",
        "--filter",
        "label=com.docker.compose.service=worker",
    )
    if listing.returncode:
        raise RuntimeError(
            "Cannot list processing jobs. Check Docker access and whether the Docker daemon is running."
        )
    jobs, warnings = [], []
    for cid in listing.stdout.split():
        inspected = run("inspect", "--format", INSPECT, cid)
        if inspected.returncode:
            if "no such" in inspected.stderr.lower():
                continue  # --rm containers can finish during a status refresh.
            raise RuntimeError(
                "Docker could not inspect a processing container; retry the status command."
            )
        container = json.loads(inspected.stdout)
        if container["state"] not in {
            "running",
            "paused",
            "restarting",
            "created",
        } or not task(container.get("command")):
            continue
        logs = run("logs", "--tail", "100", cid)
        if logs.returncode:
            warnings.append(
                f"Batch progress unavailable for {container['name'].lstrip('/')}"
            )
        job = describe(
            container,
            (logs.stdout + "\n" + logs.stderr) if logs.returncode == 0 else "",
            now=time.time(),
        )
        jobs.append(job)
    return {
        "active_jobs": len(jobs),
        "jobs": sorted(jobs, key=lambda j: j["container"]),
        "warnings": warnings,
    }


def clean(value):
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", str(value))


def format_jobs(report):
    if not report["jobs"]:
        return "No active Ruslex AI processing jobs."
    lines = [f"Active Ruslex AI jobs: {report['active_jobs']}"]
    for job in report["jobs"]:
        lines.extend(
            [
                "",
                f"{clean(job['container'])} | {job['state'].replace('_', ' ')}",
                f"  Processing: {job['processing']}"
                + (f" / {job['stage']}" if job["stage"] else ""),
                f"  Workspace: {clean(job['workspace'] or 'unknown')}"
                + (f" | Book: {clean(job['book'])}" if job["book"] else ""),
                f"  Model: {clean(job['model'] or 'not available')}"
                + (
                    f" | Verifier: {clean(job['verify_model'])}"
                    if job["verify_model"]
                    else ""
                ),
            ]
        )
        if job["total"] is not None:
            percent = 100 * job["completed"] / job["total"] if job["total"] else 100
            lines.append(
                f"  Latest stage progress: {job['completed']:,}/{job['total']:,} ({percent:.1f}%)"
            )
        if job["dry_run"]:
            lines.append("  Mode: dry run")
        if job["provider_retry_at"]:
            lines.append(f"  Provider cooldown until (UTC): {job['provider_retry_at']}")
        if not job["cooldown_readable"]:
            lines.append(
                "  Provider state unavailable; quota waits shown only when present in recent logs"
            )
        lines.append(f"  Started (UTC): {clean(job['started_at'])}")
    lines.extend("Warning: " + clean(w) for w in report["warnings"])
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--json", action="store_true", help="Machine-readable job summaries"
    )
    parser.add_argument(
        "--project", default=os.environ.get("COMPOSE_PROJECT_NAME", "ruslex-processing")
    )
    args = parser.parse_args(argv)
    try:
        report = collect(project=args.project)
        print(
            json.dumps(report, indent=2, ensure_ascii=False)
            if args.json
            else format_jobs(report)
        )
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f"ERROR: {exc}\n")


if __name__ == "__main__":
    main()
