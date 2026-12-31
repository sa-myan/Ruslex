"""Host orchestration for PDF checks. Mount only the selected input files."""

import argparse
from pathlib import Path
import re
import subprocess
import sys


def mount(source, target):
    path = source.expanduser().resolve(strict=True)
    if not path.is_file() or ":" in str(path):
        raise ValueError("Expected a regular input file")
    return ["-v", f"{path}:{target}:ro"]


def incoming(argv):
    mode, *values = argv
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    if mode == "book-start":
        parser.add_argument("--input", type=Path)
    else:
        parser.add_argument("input", type=Path, nargs="?")
    parser.add_argument("--book", "--title", dest="title")
    parser.add_argument("--edition", default="")
    parser.add_argument("--shift", "--page-shift", type=int, default=0)
    parser.add_argument("--offset", type=int)
    parser.add_argument("--first", type=int)
    parser.add_argument("--last", type=int)
    parser.add_argument("--model")
    parser.add_argument("--verify-model")
    parser.add_argument("--workers")
    parser.add_argument("--ask")
    args, _ = parser.parse_known_args(values)
    if not args.input or not args.title or "--help" in values:
        return
    source = args.input
    if mode == "book-start":
        if not source.is_relative_to("/ocr") or ".." in source.parts:
            return
        data = dict(
            s.split("=", 1) for s in Path(".env").read_text().splitlines() if "=" in s
        )
        source = Path(data["DATA_ROOT"]) / "ocr" / source.relative_to("/ocr")
    pdf = source.with_suffix(".proof.pdf")
    if (
        not pdf.is_file()
        or pdf.is_symlink()
        or not source.is_file()
        or source.suffix.lower() not in (".zip", ".md", ".json")
    ):
        return
    name = "/incoming" + source.suffix.lower()
    flags = [
        "--source",
        name,
        "--pdf",
        "/original.pdf",
        "--title",
        args.title.strip(),
        "--edition",
        args.edition.strip(),
        "--shift",
        str(args.shift),
    ]
    for key in ("first", "last"):
        if getattr(args, key) is not None:
            flags.extend(["--" + key, str(getattr(args, key))])
    print(
        "Matching PDF supplied. Checking the new OCR before vocabulary extraction.",
        file=sys.stderr,
    )
    launch(mount(source, name) + mount(pdf, "/original.pdf"), flags, automatic=True)


def launch(mounts, flags, *, automatic=False, preview=False):
    def call(service, *args):
        cmd = [
            "docker",
            "compose",
            "-f",
            "docker-compose.processing.yml",
            "run",
            "--rm",
            "--no-deps",
            "-T",
            *mounts,
            service,
            "python",
            "-m",
            "processing.proofread",
            *args,
            *flags,
        ]
        return subprocess.run(
            cmd, check=True, stdout=subprocess.PIPE, text=True
        ).stdout.strip()

    subprocess.run(
        ["python3", "-B", "scripts/storage.py", "check", "worker"],
        check=True,
        stdout=sys.stderr,
    )
    receipt = call("worker", "preview")
    if receipt == "-":
        return
    if not re.fullmatch("[0-9a-f]{64}", receipt):
        raise ValueError("Invalid proofreading receipt")
    if preview or (not automatic and not sys.stdin.isatty()):
        print("Preview only. No corrected readings published.")
        return
    if not automatic:
        while True:
            try:
                answer = input(
                    "Type SAVE READINGS to publish the verified edits, or Enter to stop > "
                )
            except EOFError:
                return
            if not answer:
                return
            if answer == "SAVE READINGS":
                break
            print("Confirmation did not match.")
    call("rehearsal", "activate", "--receipt", receipt)


def main(argv):
    if argv and argv[0] in ("book-import", "book-start"):
        return incoming(argv)
    parser = argparse.ArgumentParser(prog="./process.sh proofread")
    parser.add_argument(
        "bundle", type=Path, nargs="?", default=Path.home() / "ruslex-originals.zip"
    )
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--sample", action="store_true")
    parser.add_argument("--details", action="store_true")
    parser.add_argument("--workers", type=int, choices=[1, 2], default=1)
    parser.add_argument("--model", default="openai/gpt-6.3-astra")
    opts = parser.parse_args(argv)
    flags = ["--workers", str(opts.workers), "--model", opts.model]
    if opts.sample:
        flags.append("--sample")
    if opts.details:
        flags.append("--details")
    launch(
        mount(opts.bundle, "/originals.zip"), flags, preview=opts.preview or opts.sample
    )


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
