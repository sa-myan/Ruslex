"""Space budgets shared by the host, worker and web image. No writes."""

import os
from pathlib import Path

MIB = 1 << 20
RESERVE = 512 * MIB
MIN_INODES = 1000


def database_bytes(path):
    total = 0
    for file in (path, Path(str(path) + "-wal")):
        try:
            total += file.stat().st_size
        except FileNotFoundError:
            pass
    return total


def volume(path):
    while True:
        try:
            device = path.stat().st_dev
            fs = os.statvfs(path)
            return device, {
                "free": fs.f_bavail * fs.f_frsize,
                "total": fs.f_blocks * fs.f_frsize,
                "inodes": fs.f_favail if fs.f_files else None,
            }
        except FileNotFoundError:
            if path == path.parent:
                raise
            path = path.parent


def require_space(action, needs):
    # Bind mounts on the same partition compete for the same bytes.
    budgets = {}
    for path, size in needs:
        device, stats = volume(path)
        item = budgets.setdefault(device, dict(stats, path=path, needed=RESERVE))
        item["needed"] += size
    for item in budgets.values():
        nodes = item["inodes"]
        if item["free"] < item["needed"] or (nodes is not None and nodes < MIN_INODES):
            raise RuntimeError(
                f"Insufficient disk space for {action} on {item['path']}. "
                f"Available {item['free'] // MIB} MiB, need at least "
                f"{(item['needed'] + MIB - 1) // MIB} MiB including reserve. "
                f"Free inodes {nodes}, minimum {MIN_INODES}. "
                "Run ./manage.sh storage plan on the host."
            )


def docker_needs(size):
    seen = set()
    for path in (
        Path("/var/lib/containerd"),
        Path("/var/lib/docker"),
        Path(os.getenv("DOCKER_DATA_ROOT") or "/var/lib/docker"),
    ):
        device, _ = volume(path)
        if device not in seen:
            seen.add(device)
            yield path, size


def preflight(root, action):
    lex = root / "lexicon"
    admin = root / "admin"
    backups = root / "backups"
    size = database_bytes(lex / "lexicon.db")
    auth = database_bytes(admin / "admin.sqlite3")
    needs = []
    if action in {"build", "deploy", "test", "repair"}:
        needs.append((Path(os.getenv("TMPDIR") or "/tmp"), 32 * MIB))
        needs.extend(
            docker_needs(
                {
                    "build": 1536 * MIB,
                    "deploy": 1536 * MIB,
                    "test": 4 * size + 128 * MIB,
                    "repair": 2 * size,
                }[action]
            )
        )
    if action in {"migration", "after-backup"}:
        needs.extend(docker_needs(32 * MIB))
        needs.append((Path(os.getenv("TMPDIR") or "/tmp"), 32 * MIB))
    if action in {"backup", "deploy", "migration"}:
        needs.append((backups, size + auth))
    if action in {"deploy", "migration", "after-backup", "repair"}:
        needs.extend([(lex, 2 * size), (admin, auth + 32 * MIB)])
    if action in {"promoter", "worker"}:
        needs.append((root / "processing", max(size, 256 * MIB)))
        needs.extend(docker_needs(32 * MIB))
    if action == "promoter":
        needs.extend([(lex, size), (backups, size), (root / "source-media", 32 * MIB)])
    if not needs:
        raise ValueError(f"Unknown storage action {action}")
    require_space(action, needs)
