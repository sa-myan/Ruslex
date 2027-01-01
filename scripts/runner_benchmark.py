"""Queue a disposable, resource-limited worker without touching the rebuild."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from processing import monitor
from scripts.backup import data_root
from lexicon_core.disk_space import preflight

CODEX_TAG = "ruslex-codex-benchmark:0.180.0"


def wait_for_idle(wait):
    printed = False
    while True:
        active = subprocess.run(
            [
                "docker",
                "ps",
                "-q",
                "--filter",
                "label=com.docker.compose.project=ruslex-processing",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        if not active.stdout.strip():
            return
        if not wait:
            raise ValueError("Processing is active. Use --wait to queue the benchmark.")
        if not printed:
            print(
                "Waiting for processing to finish. Ctrl+C cancels only this queue.",
                flush=True,
            )
            printed = True
        time.sleep(30)


def docker_command(args, image, folder):
    cmd = [
        "docker",
        "run",
        "--rm",
        "--init",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--memory=1152m",
        "--cpus=1",
        "--tmpfs=/tmp:rw,nosuid,nodev,size=256m",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
    ]
    if args.live or args.login or args.tune:
        state = folder / "isolated-login"
        state.mkdir(mode=0o700, exist_ok=True)
        if state.is_symlink():
            raise ValueError("Unsafe benchmark login directory")
        cmd += ["-v", f"{state}:/state"]
    else:
        cmd += ["--network=none"]
    if args.login:
        return cmd + ["-it", "--entrypoint", "opencode", image, "auth", "login"]
    # Run checkout code on the installed image even if it predates this command.
    for name in ("processing", "lexicon_core"):
        cmd += ["-v", f"{ROOT / name}:/app/{name}:ro"]
    cmd += [
        "--entrypoint",
        "python",
        image,
        "-B",
        "-m",
        "processing.runner_benchmark",
        "--workers",
        str(args.workers),
        "--samples",
        str(args.samples),
    ]
    if args.tune == "high":
        cmd.extend(["--tune-high", str(args.six_rate)])
    elif args.tune:
        cmd.append("--tune-wide" if args.tune == "wide" else "--tune")
    if args.codex:
        cmd.append("--codex")
    if args.live:
        cmd.append("--live")
    return cmd


def report_tuning(row):
    if row["mode"] == "tune":
        message = f"{row['workers']} worker(s) · {row['valid']}/{row['count']} valid · {60*row['valid']/row['wall_s']:.2f} valid/min · median {row['median_s']} s"
        if "p95_s" in row:
            message += f" · p95 {row['p95_s']} s · slowest {row['slowest_s']} s"
        if row.get("peak_mib") is not None:
            message += f" · peak {row['peak_mib']} MiB"
        if row.get("cpu_pct") is not None:
            message += f" · CPU {row['cpu_pct']}%"
        if row.get("swap_growth_mib") is not None:
            message += f" · swap +{row['swap_growth_mib']} MiB"
        print(message, flush=True)
        monitor.event(message)
        return
    if row["mode"] != "recommendation":
        raise ValueError("Unexpected tuning result")
    scores = []
    if row["baseline"] == 6:
        scores.append(
            f"Historical baseline · 6 workers · {row['baseline_rate']} valid/min"
        )
    for w, rate in row["measured_per_min"].items():
        reference = row["baseline_rate"]
        change = (
            f" · {rate/reference:.2f}× {row['baseline']} workers" if reference else ""
        )
        exclude = row["excluded"].get(w)
        warning = f" · excluded ({exclude})" if exclude else ""
        scores.append(f"{w} worker(s) · {rate} valid/min{change}{warning}")
    if row["fastest"]:
        scores.append(f"Highest measured throughput · {row['fastest']} worker(s)")
    if not row["cpu_checked"]:
        scores.append("CPU metrics unavailable")
    if not row["memory_checked"]:
        scores.append("Memory or swap metrics unavailable")
    pick = row["workers"]
    scores.append(
        f"Recommended · RUSLEX_OPENCODE_MODE=server · --workers {pick}"
        if pick
        else "No reliable recommendation"
    )
    for message in scores:
        print(message, flush=True)
        monitor.event(message)


def six_baseline(folder):
    """Only accept a completed matching wide test. Never launch smaller batches."""
    from processing import worker_tuning as tuning

    for path in sorted(folder.glob("*.jsonl"), reverse=True):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            records = [json.loads(line) for line in path.read_text().splitlines()]
            if len(records) != 13 or any(r["model"] != tuning.MODEL for r in records):
                continue
            if records[-1]["mode"] != "recommendation" or any(
                r["mode"] != "tune" for r in records[:-1]
            ):
                continue
            report = tuning.recommend(records[:-1], wide=True)
            rate = report["valid_per_min"].get(6)
            if rate and records[-1]["valid_per_min"].get("6") == rate:
                return path.name, rate
        except (KeyError, ValueError, TypeError, AttributeError):
            continue
    raise ValueError(
        "No usable six-worker result in the saved wide benchmarks. Restore the previous JSONL before continuing."
    )


def check_resume(root, revision):
    from processing import learner_senses, worker_tuning

    if not re.fullmatch("[a-f0-9]{12,64}", revision):
        raise ValueError("Expected the original pilot revision.")
    pilot = learner_senses.approved(
        root / "status" / "learner" / "pilot.json", revision, "pilot"
    )
    if (
        pilot["strategy"] != "corpus"
        or pilot["model"] != worker_tuning.MODEL
        or not pilot["ready"]
    ):
        raise ValueError("Expected the approved Astra corpus pilot.")
    if not any((root / "audits" / "learner" / "answers").glob("*/*.json")):
        raise ValueError(
            "No learner checkpoints found. Check DATA_ROOT before resuming."
        )
    return pilot["revision"]


def resume(root, revision, workers):
    from processing.worker_tuning import MODEL

    if type(workers) is not int or not 6 <= workers <= 12:
        raise ValueError(
            "No eligible high-concurrency recommendation. Rebuild remains paused."
        )
    wait_for_idle(False)
    check_resume(root, revision)
    command = [
        "./process.sh",
        "senses",
        "full",
        "--strategy",
        "corpus",
        "--model",
        MODEL,
        "--approve",
        revision,
        "--workers",
        str(workers),
    ]
    print("Resuming · RUSLEX_OPENCODE_MODE=server", *command, flush=True)
    os.chdir(ROOT)
    os.execve(command[0], command, dict(os.environ, RUSLEX_OPENCODE_MODE="server"))


def run(args):
    values = dict(
        line.split("=", 1)
        for line in (ROOT / ".env").read_text().splitlines()
        if "=" in line
    )
    if os.getuid() == 0 or str(os.getuid()) != values.get("PUID"):
        raise ValueError("Use the Ruslex deployment account.")
    image = (
        os.getenv("PROCESSING_IMAGE")
        or values.get("PROCESSING_IMAGE")
        or "ruslex-processing:local"
    )
    if not re.fullmatch(r"[a-z0-9][a-zA-Z0-9./:_-]*", image):
        raise ValueError("Invalid processing image name")
    root = data_root() / "processing"
    folder = root / "benchmarks"
    folder.mkdir(mode=0o700, exist_ok=True)
    with (folder / "runner.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        wait_for_idle(args.wait)
        revision = None
        if args.tune == "high":
            source, args.six_rate = six_baseline(folder)
            print(
                f"Saved six-worker baseline · {args.six_rate} valid/min · {source}",
                flush=True,
            )
            if args.resume_rebuild:
                revision = check_resume(root, args.resume_rebuild)
        if args.codex:
            preflight(root.parent, "build")
            recipe = f"FROM {image}\nRUN npm install -g --ignore-scripts --no-audit --no-fund @openai/codex@0.180.0\n"
            subprocess.run(
                ["docker", "build", "-t", CODEX_TAG, "-"],
                input=recipe,
                text=True,
                check=True,
            )
            image = CODEX_TAG
            wait_for_idle(args.wait)
        cmd = docker_command(args, image, folder)
        if args.login:
            subprocess.run(cmd, check=True)
            return
        title = "Astra benchmark" if args.live else "Offline runner benchmark"
        if args.tune:
            title = "Astra worker comparison"
        with monitor.controller(root / "status", title):
            name = monitor.identity()["id"] + ".jsonl"
            path = folder / name
            print("Results", path, flush=True)
            baseline = None
            winner = None
            trials = []
            if args.tune == "high":
                monitor.event(f"Saved six-worker baseline · {args.six_rate} valid/min")
            with path.open("x", encoding="utf-8") as output, subprocess.Popen(
                cmd, stdout=subprocess.PIPE, text=True
            ) as proc:
                for line in proc.stdout:
                    if not line.startswith("{"):
                        print(line.rstrip(), flush=True)
                    if line.startswith("Testing "):
                        monitor.stage(line.strip())
                    elif line.startswith("{"):
                        row = json.loads(line)
                        if args.tune == "high":
                            from processing import worker_tuning as tuning

                            if row["model"] != tuning.MODEL or winner is not None:
                                raise ValueError("Unexpected benchmark output")
                            if row["mode"] == "tune":
                                trials.append(row)
                            elif row["mode"] == "recommendation":
                                verified = tuning.recommend(
                                    trials, baseline_six=args.six_rate
                                )
                                if row["workers"] != verified["workers"]:
                                    raise ValueError(
                                        "Inconsistent worker recommendation"
                                    )
                                row["baseline_source"] = source
                                winner = verified["workers"]
                        output.write(json.dumps(row) + "\n")
                        output.flush()
                        if args.tune:
                            report_tuning(row)
                            continue
                        if row["mode"] == "standalone":
                            baseline = row["warm_per_min"]
                        summary = f"{row['mode']} · median {row['median_s']} s · {row['warm_per_min']} requests/min · {row['total_child_cpu_s']} CPU s"
                        if baseline:
                            summary += (
                                f" · {row['warm_per_min']/baseline:.2f}× baseline"
                            )
                        if row.get("peak_mib") is not None:
                            summary += f" · {row['peak_mib']} MiB peak"
                        print(summary, flush=True)
                        monitor.event(summary)
                if proc.wait() or (args.tune == "high" and winner is None):
                    raise RuntimeError(
                        "Benchmark incomplete. Only completed measurements were saved."
                    )

        if revision:
            resume(root, revision, winner)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--tune-high",
        dest="tune",
        action="store_const",
        const="high",
        help="Compare only 7–12 workers against the saved six-worker result (433 Astra prompts)",
    )
    parser.add_argument(
        "--resume-rebuild",
        metavar="PILOT_REVISION",
        help="Resume the matching corpus rebuild after a successful --tune-high",
    )
    mode.add_argument(
        "--tune-wide",
        dest="tune",
        action="store_const",
        const="wide",
        help="Compare 1 to 6 workers twice on live Astra (145 prompts)",
    )
    mode.add_argument(
        "--tune",
        action="store_true",
        help="Compare 1, 2 and 3 workers on Astra using the separate login (37 live prompts)",
    )
    mode.add_argument(
        "--live",
        action="store_true",
        help="Use the separate benchmark login and real Astra quota",
    )
    mode.add_argument(
        "--login",
        action="store_true",
        help="Sign into OpenCode for the isolated live benchmark",
    )
    mode.add_argument(
        "--codex",
        action="store_true",
        help="Build an isolated test image and include Codex in the offline comparison",
    )
    parser.add_argument("--samples", type=int, choices=range(1, 21))
    parser.add_argument("--workers", type=int, choices=(1, 2))
    parser.add_argument("--wait", action="store_true")
    try:
        args = parser.parse_args()
        if args.resume_rebuild is not None and (
            args.tune != "high" or not args.resume_rebuild
        ):
            parser.error("--resume-rebuild requires --tune-high")
        if args.tune and (args.samples or args.workers):
            parser.error("--tune controls both worker counts and sample size")
        args.samples = args.samples or 5
        args.workers = args.workers or 1
        run(args)
    except BlockingIOError:
        parser.exit(1, "Another benchmark is queued or running.\n")
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
