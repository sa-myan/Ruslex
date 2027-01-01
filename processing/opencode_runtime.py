"""Optional job-local OpenCode server. Never attach to a user's shared service."""

from contextlib import contextmanager, ExitStack
from contextvars import ContextVar
import json
import os
from pathlib import Path
import re
import secrets
import time
import selectors
import subprocess
import tempfile
import threading

_active = ContextVar("opencode_runtime", default=None)
MODES = ("standalone", "titled", "server")


def configure(work, env, providers=None):
    denied = [{"action": "*", "resource": "*", "effect": "deny"}]
    config = {
        "$schema": "https://opencode.ai/config.json",
        "permissions": denied,
        "policies": [{"action": "tool.use", "resource": "*", "effect": "deny"}],
        "agents": {
            "lexicon-enricher": {"mode": "primary", "steps": 1, "permissions": denied}
        },
    }
    if providers:
        config["providers"] = providers
    (work / "opencode.json").write_text(json.dumps(config), encoding="utf-8")
    env = env.copy()
    for key in ("OPENCODE_CONFIG", "OPENCODE_CONFIG_CONTENT", "OPENCODE_PASSWORD"):
        env.pop(key, None)
    env["PWD"] = str(work)
    return env


def drain(pipe):
    # Never let a long-running job block on a full server output pipe.
    while pipe.read(8192):
        pass


def stop(server):
    if server.poll() is None:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()
    server.stdout.close()


class Runtime:
    def __init__(self, mode, stack, env, providers, observe):
        self.mode = mode
        self.stack = stack
        self.env = env
        self.providers = providers
        self.observe = observe
        self.lock = threading.Lock()
        self.server = None
        self.url = None

    def connect(self, executable):
        with self.lock:
            if self.server is not None:
                if not self.url or self.server.poll() is not None:
                    raise RuntimeError(
                        "Private OpenCode server stopped. Resume the job."
                    )
                return self.work, self.settings, self.url
            self.work = Path(
                self.stack.enter_context(
                    tempfile.TemporaryDirectory(prefix="ruslex-server-")
                )
            )
            self.settings = configure(self.work, self.env, self.providers)
            self.settings["OPENCODE_PASSWORD"] = secrets.token_urlsafe(32)
            self.server = subprocess.Popen(
                [executable, "serve", "--hostname", "127.0.0.1", "--port", "0"],
                cwd=self.work,
                env=self.settings,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            self.stack.callback(stop, self.server)
            with selectors.DefaultSelector() as ready:
                ready.register(self.server.stdout, selectors.EVENT_READ)
                deadline = time.monotonic() + 30
                buf = b""
                while ready.select(max(0, deadline - time.monotonic())):
                    chunk = os.read(self.server.stdout.fileno(), 512)
                    if not chunk:
                        break
                    buf += chunk
                    match = re.search(
                        rb"(?:^|\n)server listening on (http://127\.0\.0\.1:[0-9]+)\r?\n",
                        buf,
                    )
                    if match:
                        self.url = match[1].decode("ascii")
                        threading.Thread(
                            target=drain, args=(self.server.stdout,), daemon=True
                        ).start()
                        return self.work, self.settings, self.url
                    if len(buf) > 8192:
                        break
            raise RuntimeError(
                "Could not start the private OpenCode server on loopback."
            )


@contextmanager
def runtime(mode, *, env=None, providers=None, observe=None):
    if mode not in MODES:
        raise ValueError("Use standalone, titled or server for RUSLEX_OPENCODE_MODE")
    with ExitStack() as stack:
        client = Runtime(
            mode, stack, os.environ if env is None else env, providers, observe
        )
        token = _active.set(client)
        try:
            yield client
        finally:
            _active.reset(token)


@contextmanager
def request(executable, *, image=False):
    client = _active.get()
    mode = client.mode if client and not image else "standalone"
    # A separate run with no --continue or --session always starts a fresh session.
    flags = ["--title", "Ruslex"] if mode != "standalone" else []
    if mode == "server":
        work, env, url = client.connect(executable)
        yield work, env, [executable, "--server", url, "run", *flags]
    else:
        with tempfile.TemporaryDirectory(prefix="lexicon-enrichment-") as temp:
            work = Path(temp)
            env = configure(
                work,
                client.env if client else os.environ,
                client.providers if client else None,
            )
            yield work, env, [executable, "--standalone", "run", *flags]


def server_active():
    client = _active.get()
    return client is not None and client.mode == "server"


def observe(stdout):
    client = _active.get()
    if client and client.observe:
        client.observe(stdout)


def cancel_server(*, image):
    # A CLI timeout can leave an in-flight request running on the server.
    client = _active.get()
    if client and not image and client.mode == "server":
        with client.lock:
            if client.server:
                stop(client.server)
