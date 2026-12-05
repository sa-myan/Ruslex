#!/usr/bin/env python3
"""Read persisted processing logs without needing a running container."""

from __future__ import annotations

import argparse
from collections import deque
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from processing.job_logs import records, segments, active


def configured_root():
    if os.environ.get("RUSLEX_JOB_LOG_DIR"):
        return Path(os.environ["RUSLEX_JOB_LOG_DIR"])
    data_root = os.environ.get("DATA_ROOT")
    if not data_root:
        for line in (ROOT / ".env").read_text().splitlines():
            if line.startswith("DATA_ROOT="):
                data_root = line.split("=", 1)[1].strip().strip("\"'")
    if not data_root or not Path(data_root).is_absolute():
        raise ValueError("Configure an absolute DATA_ROOT in .env before reading logs")
    return Path(data_root) / "processing/logs"


def snapshot(path, count):
    lines, positions = deque(maxlen=count), {}
    for part in segments(path):
        try:
            with part.open("rb") as stream:
                lines.extend(stream)
                positions[os.fstat(stream.fileno()).st_ino] = stream.tell()
        except FileNotFoundError:
            continue  # The worker may have rotated the file meanwhile.
    return b"".join(lines).decode("utf-8", errors="replace"), positions


def follow(path, positions):
    def print_new():
        for part in segments(path):
            try:
                with part.open("rb") as stream:
                    inode = os.fstat(stream.fileno()).st_ino
                    stream.seek(positions.get(inode, 0))
                    chunk = stream.read()
                    positions[inode] = stream.tell()
            except FileNotFoundError:
                continue
            if chunk:
                print(chunk.decode("utf-8", errors="replace"), end="", flush=True)

    while True:
        print_new()
        if not active(path):
            print_new()  # Drain the final error/footer after the run lock is released.
            return
        time.sleep(0.25)


def main(argv=None, *, root=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", nargs="?")
    parser.add_argument("--task", help="Filter by command, e.g. paronyms or book-run")
    parser.add_argument(
        "--runs",
        action="store_true",
        help="List recent runs instead of showing log text",
    )
    parser.add_argument("--run", help="Read a particular run ID from --runs")
    parser.add_argument("--tail", type=int, default=100)
    parser.add_argument("--follow", "-f", action="store_true")
    args = parser.parse_args(argv)
    if not 1 <= args.tail <= 10000:
        parser.error("--tail must be between 1 and 10000")
    try:
        root = configured_root() if root is None else root
        runs = records(root, args.task, args.workspace)
        if args.run:
            runs = [r for r in runs if r["id"] == args.run]
        if not runs:
            print(
                "No persisted logs found. Only runs started with the updated processing image are recorded."
            )
            return
        if args.runs or (args.workspace is None and args.run is None):
            for run in runs[:20]:
                code = run["exit_code"] if run["exit_code"] is not None else "unknown"
                print(
                    f"{run['id']} | {run['task']} | {run['workspace']} | {run['state']} | exit {code}"
                )
            return
        run = runs[0]
        path = Path(run["path"])
        print(
            f"Run: {run['id']} | {run['task']} | {run['workspace']} | {run['state']} | exit {run['exit_code']}",
            flush=True,
        )
        text, positions = snapshot(path, args.tail)
        print(text, end="", flush=True)
        if args.follow:
            follow(path, positions)
    except KeyboardInterrupt:
        return  # Ctrl+C stops reading; it never signals the worker.
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"ERROR: {exc}\n")


if __name__ == "__main__":
    main()
