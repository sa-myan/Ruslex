"""Single-user VPS dispatcher. No shell evaluation or web access to Docker."""

import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
UNIT = "ruslex-review.service"
UID = re.compile(r"[0-9a-f]{24}")


def run(*args, **kwargs):
    return subprocess.run(args, cwd=ROOT, check=True, **kwargs)


def command(uid, event):
    result = run(
        "docker",
        "compose",
        "exec",
        "-T",
        "web",
        "python",
        "manage.py",
        "intelligent_review",
        uid,
        event,
        stdout=subprocess.PIPE,
        text=True,
    )
    return json.loads(result.stdout.splitlines()[-1])


def advance(uid):
    if not UID.fullmatch(uid):
        raise ValueError("Invalid review ID")
    event = "start"
    while True:
        next_step = command(uid, event)
        if not next_step:
            return
        phase = next_step["phase"]
        if phase == "publish":
            workers = next_step["workers"]
            stamp = next_step["revision"]
            if workers not in (1, 2, 3) or not re.fullmatch("[a-f0-9]{64}", stamp):
                raise ValueError("Invalid approval")
            run(
                "./process.sh",
                "book-finish",
                "web_" + uid,
                "--confirm",
                "--workers",
                str(workers),
                env={**os.environ, "RUSLEX_REVIEWED_BOOK": stamp},
            )
        elif phase in ("stage", "infer", "rehearse"):
            run("./process.sh", "intelligent-worker", uid, phase)
        else:
            raise ValueError("Unknown phase")
        event = "done"


def serve():
    values = dict(
        line.split("=", 1)
        for line in (ROOT / ".env").read_text().splitlines()
        if "=" in line and not line.startswith("#")
    )
    data = Path(values["DATA_ROOT"])
    if not data.is_absolute() or os.getuid() != int(values["PUID"]) or not os.getuid():
        raise RuntimeError(
            "Run the coordinator as the same non-root account that installed RusLex."
        )
    jobs = data / "admin" / "intelligent"
    jobs.mkdir(mode=0o700, exist_ok=True)
    with (jobs / "runner.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def beat():
            while True:
                (jobs / "heartbeat").touch()
                time.sleep(15)

        threading.Thread(target=beat, daemon=True).start()
        # If a host reboot interrupted a phase, require an explicit resume.
        for folder in jobs.iterdir():
            if UID.fullmatch(folder.name) and (folder / "state.json").is_file():
                if (
                    json.loads((folder / "state.json").read_text()).get("status")
                    == "running"
                ):
                    command(folder.name, "failed")
        while True:
            for marker in sorted(jobs.glob("*/queued"), key=lambda p: p.parent.name):
                uid = marker.parent.name
                if not UID.fullmatch(uid) or marker.parent.is_symlink():
                    continue
                try:
                    advance(uid)
                except (
                    ValueError,
                    OSError,
                    KeyError,
                    subprocess.SubprocessError,
                ) as exc:
                    print(
                        "Review paused",
                        uid,
                        str(exc)[:300],
                        file=sys.stderr,
                        flush=True,
                    )
                    command(uid, "failed")
            time.sleep(4)


def install():
    if os.getuid() == 0 or not re.fullmatch(r"/[a-zA-Z0-9_./-]+", str(ROOT)):
        raise ValueError(
            "Use the non-root installation account and a simple absolute repository path"
        )
    path = Path.home() / ".config/systemd/user" / UNIT
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"""[Unit]
Description=RusLex review queue
[Service]
Type=simple
WorkingDirectory={ROOT}
ExecStart=/usr/bin/python3 -B {ROOT}/scripts/review_runner.py serve
Restart=on-failure
RestartSec=15s
UMask=0077
[Install]
WantedBy=default.target
""")
    run("systemctl", "--user", "daemon-reload")
    run("systemctl", "--user", "enable", "--now", UNIT)


if __name__ == "__main__":
    if sys.argv[1:] == ["serve"]:
        serve()
    elif sys.argv[1:] == ["enable"]:
        install()
    elif sys.argv[1:] in (["status"], ["disable"], ["restart"]):
        run(
            "systemctl",
            "--user",
            sys.argv[1],
            *(["--now"] if sys.argv[1] == "disable" else []),
            UNIT,
        )
    else:
        sys.exit("Use ./manage.sh automation enable|status|restart|disable|serve")
