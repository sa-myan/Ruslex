#!/usr/bin/env python3
"""List processing containers or mirror an older full rebuild to Processing."""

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

from processing.job_logs import TASKS, option, task
from processing import monitor

INSPECT = (
    '{"id":{{json .Id}},"name":{{json .Name}},"command":{{json .Config.Cmd}},'
    '"entrypoint":{{json .Config.Entrypoint}},'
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


ENTRY = re.compile(r"(\d+)/(\d+) · (\d+) calls · (\d+) reused")


def stage_progress(line):
    # Whitelist numeric terminal formats. Never forward raw container output.
    start = re.fullmatch(r"full · (\d+) entries · .+", line)
    if start:
        return "Learner entries", 0, int(start[1])
    entry = ENTRY.fullmatch(line)
    if entry:
        return "Learner entries", int(entry[1]), int(entry[2])
    batch = re.fullmatch(r"Checking (\d+) expression batches…", line)
    if batch:
        return "Expression checks", 0, int(batch[1])
    expression = re.fullmatch(r"(Expression checks|Expression cards) (\d+)/(\d+)", line)
    if expression:
        return expression[1], int(expression[2]), int(expression[3])
    pages = re.match(r"^(\d+)/(\d+) pages processed · ", line)
    if pages:
        return "Proofreading pages", int(pages[1]), int(pages[2])
    return None


def rebuild_history(output, *, events=None):
    """Read Docker UTC timestamps, retaining only contiguous stage counts."""
    lines, points = [], []
    current = None
    for line in output.splitlines():
        match = re.match(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?Z (.*)$", line)
        if not match:
            lines.append(line)
            continue
        line = match[2]
        lines.append(line)
        try:
            timestamp = datetime.fromisoformat(match[1] + "+00:00").timestamp()
        except ValueError:
            continue
        counts = stage_progress(line)
        if counts:
            stage, completed, total = counts
            if current != (stage, total):
                current = (stage, total)
                points.clear()
            entry = ENTRY.fullmatch(line)
            if entry and int(entry[3]) == 0:
                # Replaying the cache on restart is much faster than new work.
                points.clear()
            points.append((timestamp, completed))
            if events is not None:
                message = f"{completed:,}/{total:,} · {stage}"
                if entry:
                    message += f" · {int(entry[3]):,} calls · {int(entry[4]):,} reused"
                events.append(dict(at=timestamp, message=message))
    return "\n".join(lines), points


def log_progress(output):
    """Extract only structured progress, never echo prompts or full model responses."""
    result = {"stage": None, "completed": None, "total": None, "retry_at": 0}
    for line in output.splitlines():
        counts = stage_progress(line)
        if counts:
            stage, completed, total = counts
            result.update(stage=stage, completed=completed, total=total, retry_at=0)
            continue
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


def containers(project, run):
    listing = run(
        "ps",
        "--all",
        "--quiet",
        "--filter",
        f"label=com.docker.compose.project={project}",
    )
    if listing.returncode:
        raise RuntimeError(
            "Cannot list processing jobs. Check Docker access and whether the Docker daemon is running."
        )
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
        yield container


def collect(*, project="ruslex-processing", run=docker):
    jobs, warnings = [], []
    for container in containers(project, run):
        logs = run("logs", "--tail", "100", container["id"])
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


def watch_rebuild(project, root, *, run=docker, wait=subprocess.Popen):
    """Observe a pre-monitor rebuild. No exec, attach, worker signals or model calls."""
    targets = [
        c
        for c in containers(project, run)
        if c["state"] == "running"
        and c["command"][2:4] == ["processing.learner_senses", "full"]
        and any(
            m["Destination"] == "/work"
            and m["Type"] == "bind"
            and Path(m["Source"]).resolve() == root.resolve()
            for m in c["mounts"]
        )
    ]
    if len(targets) != 1:
        raise RuntimeError(
            f"Expected one running full rebuild for this installation, found {len(targets)}. Check ./process.sh jobs."
        )
    target = targets[0]
    if "processing.launch" in (target.get("entrypoint") or []):
        print("This worker already reports directly to Processing.")
        return
    cid = target["id"]
    if not re.fullmatch(r"[0-9a-f]{64}", cid):
        raise ValueError("Invalid Docker container ID")
    os.environ["RUSLEX_STATUS_DIR"] = str(root / "status")
    # Docker emits nanoseconds. Python 3.10 accepts at most microseconds.
    stamp = datetime.fromisoformat(target["started_at"][:19] + "+00:00")
    run_id = stamp.strftime("%Y%m%dT%H%M%S.%fZ-") + cid[:12]
    info = task(target["command"])
    workers = option(target["command"][4:], "--workers") or "2"
    monitor.start(run_id, info)
    if workers in {"1", "2", "3"}:
        monitor.publish(workers=int(workers))
    monitor.event("Following terminal progress from an older worker")
    print("Reporting to Processing. Ctrl+C stops only the watcher.", flush=True)
    # Register before reading logs so --rm cannot hide a normal exit code.
    waiter = wait(["docker", "wait", cid], stdout=subprocess.PIPE, text=True)
    try:
        while True:
            logs = run("logs", "--timestamps", "--tail", "100", cid)
            if logs.returncode == 0:
                events = []
                output, points = rebuild_history(
                    logs.stdout + "\n" + logs.stderr, events=events
                )
                job = describe(target, output, now=time.time())
                retry = job["provider_retry_at"]
                changes = dict(
                    state="waiting" if retry else "running",
                    next=None,
                    retry_at=(
                        datetime.fromisoformat(retry).timestamp() if retry else None
                    ),
                )
                if job["completed"] is not None:
                    changes.update({k: job[k] for k in ("stage", "completed", "total")})
                if events:
                    changes["events"] = events[-30:]
                monitor.publish(checkpoints=points, **changes)
            else:
                monitor.publish(
                    next="Progress unavailable. Check the original terminal."
                )
            try:
                output, _ = waiter.communicate(timeout=10)
                break
            except subprocess.TimeoutExpired:
                continue
        if waiter.returncode or not output.strip().isdigit():
            raise RuntimeError(
                "Could not verify the rebuild exit. Check the original terminal."
            )
        code = int(output)
        if code == 0:
            # Old workers log every 20 items and may omit the final partial batch.
            monitor.stage("Comparison ready")
        monitor.finish(code)
        if code == 0:
            monitor.publish(next="Open Review inbox → Sense comparison.")
    except BaseException:
        monitor.publish(
            state="stopped_or_unreachable",
            next="Watcher stopped. Check the original rebuild terminal.",
        )
        raise
    finally:
        if waiter.poll() is None:
            waiter.terminate()  # Local docker wait client only.
            waiter.communicate()


def clean(value):
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", str(value))


def format_jobs(report):
    if not report["jobs"]:
        return "No active Ruslex processing jobs."
    lines = [f"Active Ruslex processing jobs: {report['active_jobs']}"]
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
        if job["model"] and not job["cooldown_readable"]:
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
    parser.add_argument(
        "--watch-rebuild",
        action="store_true",
        help="Mirror an older full rebuild to Processing until it exits",
    )
    args = parser.parse_args(argv)
    try:
        if args.watch_rebuild:
            from scripts.processing_logs import configured_root

            return watch_rebuild(args.project, configured_root().parent)
        report = collect(project=args.project)
        print(
            json.dumps(report, indent=2, ensure_ascii=False)
            if args.json
            else format_jobs(report)
        )
    except KeyboardInterrupt:
        parser.exit(130, "Stopped observing. The worker is unaffected.\n")
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f"ERROR: {exc}\n")


if __name__ == "__main__":
    main()
