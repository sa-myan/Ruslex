"""Measure actual CLI overhead with synthetic entries and an isolated loopback model."""

import argparse
from contextlib import contextmanager, nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import resource
import statistics
import subprocess
import tempfile
import threading
import time

from . import opencode_runtime as oc, provider
from .parallel import process_batches


def fixture(i):
    word, gloss = [("слушать", "listen"), ("реактор", "reactor"), ("любовь", "love")][
        i % 3
    ]
    expected = {"id": i, "meaning": gloss}
    prompt = (
        f"Ruslex case {i}. Translate {word}. For this transport test return exactly "
        f"this JSON without tools or commentary: {json.dumps(expected)}"
    )
    return prompt, expected


class LocalModel(BaseHTTPRequestHandler):
    """Small SSE fixture for OpenCode Chat Completions and Codex Responses."""

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        responses = self.path == "/v1/responses"
        if not responses and self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        ids = set(
            re.findall(
                r"Ruslex case (\d+)\.",
                json.dumps(body.get("input" if responses else "messages")),
            )
        )
        if len(ids) != 1:
            self.send_error(400, "Missing or mixed test cases")
            return
        case = int(ids.pop())
        text = json.dumps(fixture(case)[1])
        self.server.cases.append(case)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if responses:
            message = dict(
                id="msg_1",
                type="message",
                role="assistant",
                status="completed",
                content=[dict(type="output_text", text=text, annotations=[])],
            )
            for event in [
                dict(type="response.created", response=dict(id="resp_1")),
                dict(type="response.output_item.done", item=message, output_index=0),
                dict(
                    type="response.completed",
                    response=dict(id="resp_1", status="completed", output=[message]),
                ),
            ]:
                self.wfile.write(
                    f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode()
                )
        else:
            for delta, reason in [
                ({"role": "assistant", "content": text}, None),
                ({}, "stop"),
            ]:
                chunk = dict(
                    id="chatcmpl_1",
                    object="chat.completion.chunk",
                    created=1,
                    model="sample",
                    choices=[dict(index=0, delta=delta, finish_reason=reason)],
                )
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")


@contextmanager
def loopback():
    with ThreadingHTTPServer(("127.0.0.1", 0), LocalModel) as server:
        server.cases = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", server.cases
        finally:
            server.shutdown()
            thread.join()


class Sessions:
    def __init__(self):
        self.seen = set()
        self.lock = threading.Lock()

    def check(self, stdout):
        ids = set()
        for line in stdout.splitlines():
            if not line.strip():
                continue
            event = json.loads(line)
            if event.get("type") in {"tool_use", "tool_call"} or event.get(
                "item", {}
            ).get("type") in {"command_execution", "mcp_tool_call", "file_change"}:
                raise ValueError("Unexpected tool call")
            if event.get("sessionID"):
                ids.add(event["sessionID"])
            if event.get("thread_id"):
                ids.add(event["thread_id"])
        with self.lock:
            if len(ids) != 1 or ids & self.seen:
                raise ValueError("Missing or reused session ID")
            self.seen.update(ids)


def codex_once(env, prompt, url, sessions):
    # Experimental local protocol test. No Codex login or production routing.
    config = f'model_providers.ruslex={{name="ruslex",base_url="{url}",wire_api="responses"}}'
    command = [
        "codex",
        "exec",
        "--disable",
        "plugins",
        "--disable",
        "apps",
        "-c",
        "analytics.enabled=false",
        "--ephemeral",
        "--ignore-user-config",
        "--skip-git-repo-check",
        "--sandbox",
        "read-only",
        "-c",
        "project_doc_max_bytes=0",
        "-c",
        'model_provider="ruslex"',
        "-c",
        config,
        "-m",
        "gpt-6.3-astra",
        "--json",
        "-",
    ]
    result = subprocess.run(
        command,
        cwd=env["HOME"],
        env=env,
        capture_output=True,
        text=True,
        input=prompt,
        timeout=90,
        check=True,
    )
    sessions.check(result.stdout)
    messages = [json.loads(line).get("item", {}) for line in result.stdout.splitlines()]
    answers = [item["text"] for item in messages if item.get("type") == "agent_message"]
    if len(answers) != 1:
        raise ValueError("Expected a single Codex answer")
    return json.loads(answers[0])


def child_cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def measure(mode, count, workers, url, cases):
    live = url is None
    if live and mode == "codex":
        raise ValueError("Codex is only supported with the local fixture")
    sessions = Sessions()
    with tempfile.TemporaryDirectory(prefix="ruslex-probe-") as tmp:
        env = dict(
            PATH=os.environ["PATH"],
            HOME=tmp,
            PWD=tmp,
            XDG_CONFIG_HOME=tmp + "/config",
            XDG_DATA_HOME=tmp + "/data",
            XDG_CACHE_HOME=tmp + "/cache",
            CODEX_HOME=tmp + "/codex",
            NO_PROXY="localhost,127.0.0.1",
        )
        Path(env["CODEX_HOME"]).mkdir()
        config = dict(
            bench=dict(
                package="@opencode/ai/providers/openai-compatible",
                settings=dict(baseURL=url, apiKey="fixture"),
                models=dict(sample=dict(modelID="sample")),
            )
        )
        if live:
            env.update(
                HOME="/state",
                XDG_DATA_HOME="/state/data",
                XDG_CONFIG_HOME="/state/config",
                XDG_CACHE_HOME="/state/cache",
            )
            config = None

        def call(i):
            prompt, expected = fixture(i)
            then = time.monotonic()
            if mode == "codex":
                value = codex_once(env, prompt, url, sessions)
            else:
                value = provider._opencode_once(
                    prompt,
                    "openai/gpt-6.3-astra" if live else "bench/sample",
                    "opencode",
                    90,
                )
            if value != expected:
                raise ValueError("Incorrect benchmark response")
            return time.monotonic() - then

        cases.clear()
        samples = []
        cpu = child_cpu()
        with oc.runtime(
            mode if mode != "codex" else "standalone",
            env=env,
            providers=config,
            observe=sessions.check,
        ):
            cold = call(0)
            begin = time.monotonic()
            process_batches(
                range(1, count + 1),
                workers=workers,
                produce=call,
                save=lambda _, elapsed: samples.append(elapsed),
            )
            wall = time.monotonic() - begin
        cpu = child_cpu() - cpu
        if (not live and set(cases) != set(range(count + 1))) or len(
            sessions.seen
        ) != count + 1:
            raise ValueError("Missing model request or session")
        return dict(
            mode=mode,
            workers=workers,
            model="openai/gpt-6.3-astra" if live else "loopback",
            cold_s=round(cold, 3),
            median_s=round(statistics.median(samples), 3),
            warm_wall_s=round(wall, 3),
            warm_per_min=round(count * 60 / wall, 2),
            total_child_cpu_s=round(cpu, 3),
            sessions=len(sessions.seen),
            local_requests=None if live else len(cases),
            samples_s=[round(x, 3) for x in samples],
        )


def cpu_seconds():
    # The isolated benchmark container is limited to one core.
    try:
        lines = Path("/sys/fs/cgroup/cpu.stat").read_text().splitlines()
        return int(dict(line.split() for line in lines)["usage_usec"]) / 1_000_000
    except (OSError, ValueError, KeyError):
        return None


@contextmanager
def container_memory():
    """Sample this Docker cgroup, including child processes and filesystem cache."""
    current = Path("/sys/fs/cgroup/memory.current")
    swap = current.with_name("memory.swap.current")

    def swap_mib():
        try:
            return int(swap.read_text()) / (1024 * 1024)
        except (ValueError, OSError):
            return None

    initial = swap_mib()
    peak = {"peak_mib": None, "swap_growth_mib": None}
    stop = threading.Event()

    def sample():
        while not stop.is_set():
            try:
                mib = int(current.read_text()) / (1024 * 1024)
            except (OSError, ValueError):
                return
            peak["peak_mib"] = max(peak["peak_mib"] or 0, round(mib, 1))
            used = swap_mib()
            if initial is not None and used is not None:
                peak["swap_growth_mib"] = max(
                    peak["swap_growth_mib"] or 0, round(used - initial, 1)
                )
            stop.wait(0.2)

    cpu_start = cpu_seconds()
    then = time.monotonic()
    thread = threading.Thread(target=sample, daemon=True)
    thread.start()
    try:
        yield peak
    finally:
        cpu_end = cpu_seconds()
        wall = time.monotonic() - then
        if cpu_start is not None and cpu_end is not None and wall > 0:
            peak["cpu_pct"] = round(100 * (cpu_end - cpu_start) / wall, 1)
        stop.set()
        thread.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, choices=range(1, 21), default=5)
    parser.add_argument("--workers", type=int, choices=(1, 2), default=1)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--codex", action="store_true")
    group.add_argument("--live", action="store_true")
    group.add_argument("--tune", action="store_true")
    group.add_argument("--tune-wide", action="store_true")
    group.add_argument("--tune-high", type=float, metavar="SAVED_SIX_RATE")
    args = parser.parse_args()
    if args.tune or args.tune_wide or args.tune_high is not None:
        from . import worker_tuning

        env = dict(
            PATH=os.environ["PATH"],
            HOME="/state",
            XDG_DATA_HOME="/state/data",
            XDG_CONFIG_HOME="/state/config",
            XDG_CACHE_HOME="/state/cache",
            NO_PROXY="localhost,127.0.0.1",
        )
        try:
            recommendation = worker_tuning.run(
                env,
                Sessions(),
                container_memory,
                wide=args.tune_wide,
                baseline_six=args.tune_high,
            )
        except provider.ProviderLimit:
            raise SystemExit(
                "Astra rate or quota limit. No recommendation. Retry after cooldown."
            ) from None
        except (ValueError, RuntimeError, subprocess.SubprocessError, OSError) as exc:
            raise SystemExit(
                f"Astra comparison stopped ({type(exc).__name__}). Check benchmark login and availability. No recommendation."
            ) from None
        print(json.dumps(recommendation), flush=True)
        if not recommendation["workers"]:
            raise SystemExit("No worker count passed the checks.")
        return
    modes = list(oc.MODES)
    if args.codex:
        modes.append("codex")
    label = (
        "Live Astra · consumes model quota"
        if args.live
        else "Loopback fixture · no live AI"
    )
    print(
        f"{label} · {args.workers} worker(s) · 1 cold + {args.samples} warm per mode",
        flush=True,
    )
    failed = []
    with nullcontext((None, [])) if args.live else loopback() as (url, cases):
        for mode in modes:
            print("Testing", mode, flush=True)
            try:
                with container_memory() as memory:
                    row = measure(mode, args.samples, args.workers, url, cases)
                row.update(memory)
                print(json.dumps(row), flush=True)
            except (
                ValueError,
                RuntimeError,
                subprocess.SubprocessError,
                OSError,
            ) as exc:
                failed.append(mode)
                print(
                    f"{mode} failed ({type(exc).__name__}). No result for this mode.",
                    flush=True,
                )
                if args.live:
                    break
    if failed:
        raise SystemExit("Incomplete benchmark: " + ", ".join(failed))


if __name__ == "__main__":
    main()
