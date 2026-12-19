"""Optional Google Antigravity CLI installation and private worker profile."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from .storage import atomic_json


INSTALLER = "https://antigravity.google/cli/install.sh"
DENY = [
    f"{action}(*)"
    for action in (
        "read_file", "write_file", "command", "read_url", "execute_url",
        "download_url", "mcp",
    )
]


def prepare():
    # The setup service and the worker share this dedicated profile. Never
    # read/write the OpenCode config, and never enable an agent's tools.
    home = Path(
        os.environ.get("RUSLEX_ANTIGRAVITY_HOME", str(Path.home() / "antigravity"))
    )
    home = home.resolve()
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    settings = home / ".gemini" / "antigravity-cli" / "settings.json"
    try:
        cfg = json.loads(settings.read_text(encoding="utf-8"))
    except FileNotFoundError:
        cfg = {}
    required = {
        "agentMode": "",
        "toolPermission": "request-review",
        "permissions": {"allow": [], "ask": [], "deny": DENY},
    }
    if any(cfg.get(key) != value for key, value in required.items()):
        cfg.update(required)
        atomic_json(settings, cfg)

    executable = str(home / ".local" / "bin" / "agy")
    env = dict(os.environ)
    env.update(
        HOME=str(home),
        XDG_CONFIG_HOME=str(home / "config"),
        XDG_DATA_HOME=str(home / "data"),
        XDG_CACHE_HOME=str(home / "cache"),
        PATH=f"{home / '.local' / 'bin'}:{env.get('PATH', '')}",
    )
    # RusLex's optional Google route uses the authenticated subscription, not
    # an accidentally inherited billable Gemini API key.
    for key in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS"):
        env.pop(key, None)
    return executable, env


def main():
    command, *args = sys.argv[1:] or ["help"]
    commands = {
        "auth": ["login", "--no-browser"],
        "status": ["login", "--status"],
        "models": ["models"],
        "version": ["--version"],
    }
    if command not in {"install", *commands} or args:
        raise SystemExit("Usage: ./process.sh antigravity {install|auth|status|models|version}")
    executable, env = prepare()
    # The installer may download a large archive; use the private persistent
    # filesystem, not the worker's small RAM-backed /tmp.
    install_dir = env["HOME"] if command == "install" else None
    with tempfile.TemporaryDirectory(prefix="ruslex-antigravity-", dir=install_dir) as work:
        env["PWD"] = work
        if command == "install":
            # Explicit installation only; Google is not contacted by a normal
            # worker build or an OpenCode-only processing run.
            script = str(Path(work) / "install.sh")
            install_env = dict(env, TMPDIR=work)
            subprocess.run(
                ["curl", "-fsSL", INSTALLER, "-o", script],
                check=True, env=install_env, cwd=work,
            )
            subprocess.run(["bash", script], check=True, env=install_env, cwd=work)
            command = "version"
        if not Path(executable).is_file():
            raise SystemExit("Antigravity is not installed; run ./process.sh antigravity install")
        return subprocess.call([executable, *commands[command]], env=env, cwd=work)


if __name__ == "__main__":
    raise SystemExit(main())
