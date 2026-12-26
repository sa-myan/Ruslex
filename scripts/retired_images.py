"""Select explicitly retired checks or obsolete, labeled Ruslex builds by full ID."""

import json
import os
import re
import subprocess
import time
from datetime import datetime

LABEL = "io.ruslex.storage.role"
CURRENT = {"web": "ruslex:local", "worker": "ruslex-processing:local"}
RETIRED = {
    "ruslex-book-check-web:local",
    "ruslex-book-check-processing:local",
    "ruslex-ai-check:local",
    "ruslex-consensus-check:local",
    "ruslex-pronunciation-processing-check:local",
    "ruslex-pronunciation-check:local",
    "ruslex-v4-rebuilt:local",
}
FULL_ID = re.compile(r"sha256:[0-9a-f]{64}")


def docker(*args):
    result = subprocess.run(
        ["docker", *args], text=True, stdout=subprocess.PIPE, check=True, timeout=120
    )
    return result.stdout.splitlines()


def normalize(reference):
    return reference.removeprefix("docker.io/library/")


def full_id(value):
    return "sha256:" + value if re.fullmatch(r"[a-f0-9]{64}", value) else value


def references():
    # Include stopped containers. Protect both the pinned ID and the configured tag.
    protected = set(
        docker("compose", "-f", "docker-compose.processing.yml", "config", "--images")
    )
    if not protected:
        raise RuntimeError("Could not identify the configured processing images")
    protected.update(CURRENT.values())
    protected.add("ruslex:previous")
    ids = docker("container", "ls", "-aq", "--no-trunc")
    if ids:
        refs = docker(
            "container", "inspect", "--format", "{{.Image}} {{.Config.Image}}", *ids
        )
        if len(refs) != len(ids):
            raise RuntimeError("Incomplete container inventory")
        for line in refs:
            pinned, tag = line.split()
            protected.update((pinned, tag))
    return {normalize(value) for value in protected}


def inspect_image(image):
    # Docker omits empty fields on some versions. Parse its native JSON so a
    # missing optional field cannot abort a preview during template evaluation.
    # Keep the raw metadata local to this call and never log it.
    records = json.loads("\n".join(docker("image", "inspect", image)))
    if (
        not isinstance(records, list)
        or len(records) != 1
        or not isinstance(records[0], dict)
    ):
        raise ValueError("Expected exactly one Docker image")
    info = records[0]
    image_id = info.get("Id")
    if not isinstance(image_id, str) or not FULL_ID.fullmatch(full_id(image_id)):
        raise ValueError("Invalid Docker image ID")
    config = info.get("Config") or {}
    if not isinstance(config, dict):
        raise ValueError("Invalid Docker image configuration")
    labels = config.get("Labels") or {}
    if not isinstance(labels, dict):
        raise ValueError("Invalid Docker image labels")
    return (
        full_id(image_id),
        [normalize(tag) for tag in info.get("RepoTags") or []],
        [normalize(d) for d in info.get("RepoDigests") or []],
        info.get("Created"),
        labels.get(LABEL),
    )


def local_daemon():
    host = os.getenv("DOCKER_HOST")
    if not host or os.getenv("DOCKER_CONTEXT"):
        (host,) = docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    if not host.startswith("unix://"):
        raise RuntimeError("Only local Docker image maintenance is supported")


def record(root, role):
    local_daemon()
    if role == "worker" and CURRENT[role] not in docker(
        "compose", "-f", "docker-compose.processing.yml", "config", "--images"
    ):
        return
    image, tags, _, _, label = inspect_image(CURRENT[role])
    if (
        not FULL_ID.fullmatch(image)
        or label != role
        or CURRENT[role] not in (tags or [])
    ):
        return
    directory = root / "releases" / "managed-images"
    if directory.is_symlink() or directory.parent.is_symlink():
        raise RuntimeError("Untrusted image history path")
    directory.mkdir(parents=True, exist_ok=True)
    (directory / (role + "-" + image[7:])).touch(mode=0o600, exist_ok=True)


def recorded(root, role, image):
    directory = root / "releases" / "managed-images"
    marker = directory / (role + "-" + image[7:])
    return (
        not directory.is_symlink()
        and not directory.parent.is_symlink()
        and not marker.is_symlink()
        and marker.is_file()
        and marker.stat().st_size == 0
        and marker.stat().st_uid == os.geteuid()
    )


def plan(root, retired):
    local_daemon()
    if any(not re.fullmatch(r"[a-f0-9]{12,64}", prefix) for prefix in retired):
        raise ValueError("Expected 12 to 64 hex digits per retired image ID")
    protected = references()
    tagged = {}
    for line in docker(
        "image", "ls", "--no-trunc", "--format", "{{.ID}} {{.Repository}}:{{.Tag}}"
    ):
        image, tag = line.split()
        tagged.setdefault(full_id(image), set()).add(normalize(tag))
    legacy = set()
    for prefix in retired:
        matches = [i for i in tagged if i.startswith("sha256:" + prefix)]
        if not matches:
            continue
        if len(matches) != 1:
            raise RuntimeError(f"Ambiguous image {prefix}. Check the local inventory.")
        image = matches[0]
        if len(tagged[image]) == 1 and tagged[image] <= RETIRED:
            legacy.add(image)
    dangling = set(
        docker(
            "image",
            "ls",
            "--no-trunc",
            "-q",
            "--filter",
            "dangling=true",
            "--filter",
            "label=" + LABEL,
        )
    )
    rows = []
    for image in sorted(legacy | {full_id(i) for i in dangling}):
        if not FULL_ID.fullmatch(image) or image in protected:
            continue
        if image not in legacy and not any(
            recorded(root, role, image) for role in CURRENT
        ):
            continue
        actual, tags, digests, created, role = inspect_image(image)
        if (
            actual != image
            or set(tags or []) & protected
            or set(digests or []) & protected
            or any(t.endswith("@" + image) or t == image[7:] for t in protected)
        ):
            continue
        if image in legacy:
            if set(tags or []) != tagged[image] or any(
                d.split("@")[0] != tags[0].split(":")[0] for d in (digests or [])
            ):
                continue
            rows.append(dict(id=image, name=tags[0], kind="retired"))
        elif (
            not tags
            and not digests
            and tagged.get(image, set()) <= {"<none>:<none>"}
            and isinstance(created, str)
            and role in CURRENT
            and recorded(root, role, image)
            and any(CURRENT[role] in t for t in tagged.values())
        ):
            created = re.sub(r"\.\d+(?=Z|[+-]\d\d:)", "", created)
            stamp = datetime.fromisoformat(created.replace("Z", "+00:00")).timestamp()
            rows.append(dict(id=image, name=role, kind="obsolete", stamp=stamp))
    # Preserve a spare untagged build in each family as well as all tagged images.
    for role in CURRENT:
        group = [r for r in rows if r["name"] == role]
        if group:
            rows.remove(max(group, key=lambda r: r["stamp"]))
    return [
        r for r in rows if r["kind"] == "retired" or time.time() - r["stamp"] >= 86400
    ]


def remove(root, rows):
    for row in rows:
        # Recheck tags, labels, replacement, age and container usage immediately
        # before deletion. A failed Docker check stops the pass.
        if row not in plan(root, [row["id"][7:]] if row["kind"] == "retired" else []):
            raise RuntimeError("Image inventory changed. Preview again.")
        docker("image", "rm", "--no-prune", row["id"])
        print("Removed", row["name"], row["id"][:19])
