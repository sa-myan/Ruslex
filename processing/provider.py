"""Isolated AI calls with shared, persistent provider-limit cooldowns."""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import errno
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time

from .storage import atomic_json
from . import monitor, antigravity


class ProviderLimit(RuntimeError):
    def __init__(self, retry_after: float | None = None):
        super().__init__("AI provider rate or quota limit reached")
        self.retry_after = retry_after


class ModelResponseError(ValueError):
    """The model response is malformed, rather than a provider/config failure."""


class ContextLimit(RuntimeError):
    """This input needs a smaller batch, rather than a provider cooldown."""


def _error(value, provider_name="OpenCode") -> RuntimeError:
    """Recognize structured and textual limits without retrying invalid credentials."""
    text = (
        json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
    )
    lower = text.lower()
    # Context size and output token caps cannot recover by waiting.
    if re.search(
        r"context.{0,25}(?:length|window|limit)|maximum.{0,15}context|prompt.{0,15}too (?:long|large)",
        lower,
    ):
        return ContextLimit(
            "AI context/token-size limit reached. Saved batches are retained; reduce the input batch size or use a model with a larger context."
        )
    limited = bool(
        re.search(
            r"\b(?:429|529)\b|rate[_ -]?limit|quota.{0,35}(?:exceed|exhaust|reach)|resource.{0,25}exhaust|usage[_ -]?limit|too[_ -]?many[_ -]?requests|insufficient_quota|overloaded_error|server.{0,20}overloaded|(?:daily|hourly|weekly|monthly|request|token).{0,20}limit.{0,20}(?:exceed|reach|hit)",
            lower,
        )
    )
    if not limited:
        return RuntimeError(provider_name + " error: " + text[:1000])
    delay = None

    # Retry-After may be seconds, an HTTP date, or a provider retryDelay duration.
    def walk(obj):
        nonlocal delay
        if isinstance(obj, dict):
            for key, val in obj.items():
                name = re.sub(r"[-_]", "", key).lower()
                if name in {"retryafter", "retrydelay", "retryafterms"}:
                    raw = str(val).strip()
                    try:
                        seconds = float(raw.rstrip("s")) / (
                            1000 if name == "retryafterms" else 1
                        )
                    except ValueError:
                        try:
                            date = parsedate_to_datetime(raw)
                            seconds = date.timestamp() - time.time()
                        except (ValueError, TypeError, OverflowError):
                            seconds = 0
                    if seconds > 0:
                        delay = max(delay or 0, seconds)
                walk(val)
        elif isinstance(obj, list):
            for child in obj:
                walk(child)
        elif isinstance(obj, str) and obj.lstrip().startswith(("{", "[")):
            try:
                nested = json.loads(obj)
            except json.JSONDecodeError:
                return
            walk(nested)

    walk(value)
    match = re.search(
        r'(?:retry (?:in|after)|retry-after[\s:"=]+)\s*(\d+(?:\.\d+)?)\s*(ms|seconds?|secs?|s|minutes?|mins?|m|hours?|h)?',
        lower,
    )
    if match:
        unit = match[2] or "s"
        multiplier = (
            0.001
            if unit == "ms"
            else 3600 if unit.startswith("h") else 60 if unit.startswith("m") else 1
        )
        delay = max(delay or 0, float(match[1]) * multiplier)
    duration = re.search(
        r"(?:try again in|resets? in)\s+([\d.\s]*(?:hours?|minutes?|seconds?|h|m|s)[\d.\s\w]*)",
        lower,
    )
    if duration:
        seconds = sum(
            float(number)
            * (3600 if unit.startswith("h") else 60 if unit.startswith("m") else 1)
            for number, unit in re.findall(
                r"(\d+(?:\.\d+)?)\s*(hours?|minutes?|seconds?|h|m|s)(?![a-z])",
                duration[1],
            )
        )
        if seconds:
            delay = max(delay or 0, seconds)
    return ProviderLimit(delay)


def model_response(stdout: str):
    chunks = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type") == "text":
            part = event.get("part") or {}
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                chunks.append(part["text"])
        if isinstance(event, dict) and event.get("type") == "error":
            raise _error(event.get("error"))
    raw = "".join(chunks).strip() if chunks else stdout.strip()
    return _parse_model_json(raw, "OpenCode", inspect_errors=not chunks)


def _parse_model_json(raw: str, provider_name: str, *, inspect_errors=False):
    raw = raw.strip()
    if raw.startswith("```"):
        raw = re.sub(r"\A```(?:json)?\s*|\s*```\Z", "", raw)
    try:
        parsed = json.loads(raw)
        if inspect_errors and isinstance(parsed, dict) and parsed.get("error"):
            problem = _error(parsed["error"])
            if isinstance(problem, ProviderLimit):
                raise problem
        return parsed
    except json.JSONDecodeError as exc:
        if inspect_errors:
            problem = _error(raw)
            if isinstance(problem, ProviderLimit):
                raise problem from exc
        raise ModelResponseError(
            f"{provider_name} returned incomplete or invalid JSON ({len(raw)} characters; {exc.msg} at line {exc.lineno}, column {exc.colno})."
        ) from exc


def _error_events(output: str) -> list:
    errors = []
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type") in {"error", "retry"}:
            errors.append(event.get("error") or event)
    return errors


_guard = threading.Lock()
_deadlines: dict[str, float] = {}
_probe_locks: dict[str, threading.Lock] = {}
_cancellation = threading.local()


@contextmanager
def cancellation_scope(event: threading.Event):
    previous = getattr(_cancellation, "event", None)
    _cancellation.event = event
    try:
        yield
    finally:
        _cancellation.event = previous


def _scope(model: str) -> str:
    return model.split("/", 1)[0]


def _cooldown_file(scope: str) -> Path | None:
    root = os.environ.get("RUSLEX_AI_STATE_DIR")
    if not root:
        return None
    return Path(root) / (hashlib.sha256(scope.encode()).hexdigest()[:24] + ".json")


def cooldown_deadline(model: str, state_dir: Path | None = None) -> float:
    """Read a saved provider cooldown without creating or changing any state."""
    path = (
        state_dir / (hashlib.sha256(_scope(model).encode()).hexdigest()[:24] + ".json")
        if state_dir is not None
        else _cooldown_file(_scope(model))
    )
    if path is None:
        return 0
    try:
        return float(json.loads(path.read_text(encoding="utf-8"))["retry_at"])
    except FileNotFoundError:
        return 0  # Successful recovery can remove the file while it is being read.


@contextmanager
def _state_lock(scope: str):
    with _guard:
        path = _cooldown_file(scope)
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.with_suffix(".lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                yield path
        else:
            yield None


def _deadline(scope: str) -> float:
    with _state_lock(scope) as path:
        result = _deadlines.get(scope, 0)
        if path and path.exists():
            record = json.loads(path.read_text(encoding="utf-8"))
            result = max(result, float(record["retry_at"]))
        return result


def _pause(scope: str, seconds: float) -> None:
    with _state_lock(scope) as path:
        deadline = max(_deadlines.get(scope, 0), time.time() + max(1, seconds))
        if path and path.exists():
            deadline = max(
                deadline,
                float(json.loads(path.read_text(encoding="utf-8"))["retry_at"]),
            )
        _deadlines[scope] = deadline
        if path:
            atomic_json(path, {"retry_at": deadline})
    when = datetime.fromtimestamp(deadline, timezone.utc).isoformat(timespec="seconds")
    print(
        f"[AI provider] Limit reached; waiting until {when}. The current batch will retry automatically; saved batches are retained.",
        file=sys.stderr,
        flush=True,
    )


def _wait(scope: str) -> None:
    while True:
        cancellation = getattr(_cancellation, "event", None)
        if cancellation is not None and cancellation.is_set():
            raise RuntimeError("AI request cancelled; saved batches are retained")
        remaining = _deadline(scope) - time.time()
        if remaining <= 0:
            return
        # Short sleeps make Ctrl+C responsive even for a daily quota reset.
        if cancellation is None:
            time.sleep(min(30, remaining))
        else:
            cancellation.wait(min(30, remaining))


def _clear(scope: str, previous_deadline: float) -> None:
    with _state_lock(scope) as path:
        # A different request may have received a newer limit meanwhile.
        if _deadlines.get(scope, 0) > previous_deadline:
            return
        _deadlines.pop(scope, None)
        if path and path.exists():
            if (
                float(json.loads(path.read_text(encoding="utf-8"))["retry_at"])
                <= previous_deadline
            ):
                path.unlink()


# Linux can reject a single argument at about 128 KiB (including its NUL
# terminator), independently of the overall argv/environment limit. Leave
# headroom and measure bytes, not characters: Russian text is multibyte.
_ARG_PROMPT_BYTES = 64 * 1024


def _run_prompt(command, prompt, *, pipe_command, pipe_input, **kwargs):
    """Keep normal CLI calls unchanged; deliver large prompts over stdin."""
    if len(os.fsencode(prompt)) < _ARG_PROMPT_BYTES:
        try:
            return subprocess.run(command, stdin=subprocess.DEVNULL, **kwargs), False
        except OSError as exc:
            if exc.errno != errno.E2BIG:
                raise
            # exec failed before the provider started. Retrying cannot repeat
            # a paid request. A smaller platform/environment limit can bite
            # even below our conservative byte threshold.
    try:
        return subprocess.run(pipe_command, input=pipe_input, **kwargs), True
    except OSError as exc:
        if exc.errno != errno.E2BIG:
            raise
        raise RuntimeError(
            "AI CLI could not start even without a prompt argument (OS argument/environment "
            "size limit). Saved batches are retained; check the worker environment."
        ) from exc


def _opencode_once(prompt: str, model: str, executable: str, timeout: int):
    denied = [{"action": "*", "resource": "*", "effect": "deny"}]
    cfg = {
        "$schema": "https://opencode.ai/config.json",
        "permissions": denied,
        "policies": [{"action": "tool.use", "resource": "*", "effect": "deny"}],
        "agents": {
            "lexicon-enricher": {"mode": "primary", "steps": 1, "permissions": denied}
        },
    }
    with tempfile.TemporaryDirectory(prefix="lexicon-enrichment-") as temp:
        work = Path(temp)
        (work / "opencode.json").write_text(json.dumps(cfg), encoding="utf-8")
        env = dict(os.environ)
        env.pop("OPENCODE_CONFIG", None)
        env.pop("OPENCODE_CONFIG_CONTENT", None)
        env["PWD"] = str(work)
        command = [
            executable,
            "--standalone",
            "run",
            "--format",
            "json",
            "--agent",
            "lexicon-enricher",
            "--model",
            model,
            prompt,
        ]
        try:
            result, _ = _run_prompt(
                command, prompt,
                pipe_command=command[:-1],
                pipe_input=prompt,
                cwd=work,
                env=env,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise RuntimeError("OpenCode is not installed on this machine") from exc
        except subprocess.TimeoutExpired as exc:
            # OpenCode may itself keep retrying a 429 until our request timeout.
            raw = "\n".join(
                x.decode(errors="replace") if isinstance(x, bytes) else x or ""
                for x in (exc.stdout, exc.stderr)
            )
            problem = _error(_error_events(raw) or raw)
            if isinstance(problem, (ProviderLimit, ContextLimit)):
                raise problem from exc
            raise RuntimeError(
                "AI request timed out. Saved batches are retained for resumption."
            ) from exc
        if result.returncode:
            errors = _error_events(result.stdout)
            raise _error(errors or (result.stdout + "\n" + result.stderr)[-3000:])
        return model_response(result.stdout)


def _antigravity_once(prompt: str, model: str, timeout: int):
    slug = model.partition("/")[2]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", slug):
        raise ValueError("Use antigravity/<slug from agy models>")
    executable, env = antigravity.prepare()
    with tempfile.TemporaryDirectory(prefix="lexicon-enrichment-") as temp:
        env["PWD"] = temp
        try:
            result, streamed = _run_prompt(
                [
                    executable,
                    "--print", prompt,
                    "--model", slug,
                    "--output-format", "json",
                    "--print-timeout", f"{timeout}s",
                ],
                prompt,
                pipe_command=[
                    executable,
                    "--input-format", "stream-json",
                    "--output-format", "stream-json",
                    "--model", slug,
                    "--print-timeout", f"{timeout}s",
                ],
                # Exactly one turn over the documented NDJSON protocol.
                pipe_input=json.dumps(
                    {"event": "user", "message": {"content": prompt}},
                    ensure_ascii=False,
                ) + "\n",
                cwd=temp,
                env=env,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout + 5,
                check=False,
            )
        except FileNotFoundError as exc:
            raise RuntimeError(
                "Antigravity is not installed; run ./process.sh antigravity install"
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raw = "\n".join(
                x.decode(errors="replace") if isinstance(x, bytes) else x or ""
                for x in (exc.stdout, exc.stderr)
            )
            problem = _error(raw, "Antigravity")
            if isinstance(problem, (ProviderLimit, ContextLimit)):
                raise problem from exc
            raise RuntimeError(
                "Antigravity request timed out. Saved batches are retained for resumption."
            ) from exc
    if streamed:
        # Only the final result envelope is authoritative; intermediate
        # text deltas and progress events are not complete model answers.
        envelopes = []
        for line in result.stdout.splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict) and event.get("event") == "result":
                envelopes.append(event.get("result"))
        envelope = envelopes[0] if len(envelopes) == 1 else None
    else:
        try:
            envelope = json.loads(result.stdout)
        except json.JSONDecodeError:
            envelope = None
    if isinstance(envelope, dict) and envelope.get("status"):
        if result.returncode or envelope["status"] != "SUCCESS" or envelope.get("error"):
            # Never inspect successful model text for rate-limit keywords.
            failure = {
                "status": envelope["status"],
                "error": envelope.get("error"),
                "stderr": result.stderr[-2000:],
            }
            raise _error(failure, "Antigravity")
        response = envelope.get("response")
        if not isinstance(response, str):
            raise ModelResponseError("Antigravity returned no textual response.")
        return _parse_model_json(response, "Antigravity")
    if result.returncode:
        raise _error((result.stdout + "\n" + result.stderr)[-3000:], "Antigravity")
    # A CLI-level error may be printed without a complete envelope.
    problem = _error(result.stderr, "Antigravity")
    if isinstance(problem, (ProviderLimit, ContextLimit)):
        raise problem
    raise ModelResponseError("Antigravity returned an invalid JSON envelope.")


def opencode(prompt: str, model: str, executable: str, timeout: int):
    """Call the selected model; legacy name kept for existing workflow callers."""
    scope = _scope(model)
    provider_name = "Antigravity" if scope == "antigravity" else "OpenCode"
    with _guard:
        probe_lock = _probe_locks.setdefault(scope, threading.Lock())
    attempts = 0
    invalid_responses = 0
    request_prompt = prompt
    while True:
        prior = _deadline(scope)
        # While recovering, one request probes the provider before parallel work resumes.
        with probe_lock if prior else nullcontext():
            _wait(scope)
            observed = _deadline(scope)
            try:
                if scope == "antigravity":
                    response = _antigravity_once(request_prompt, model, timeout)
                else:
                    response = _opencode_once(request_prompt, model, executable, timeout)
            except ProviderLimit as exc:
                monitor.publish(
                    state="waiting",
                    retry_at=time.time() + (exc.retry_after or 60),
                    next="Wait; this audit resumes automatically when provider limits allow.",
                )
                attempts += 1
                _pause(
                    scope, exc.retry_after or min(900, 60 * 2 ** min(attempts - 1, 4))
                )
                monitor.publish(state="waiting", retry_at=_deadline(scope))
                continue
            except ModelResponseError as exc:
                if observed:
                    _clear(scope, observed)
                invalid_responses += 1
                if invalid_responses >= 3:
                    raise ModelResponseError(
                        f"{provider_name} returned incomplete or invalid JSON after 3 attempts ({exc}); saved batches are retained."
                    ) from exc
                print(
                    f"[AI provider] {exc} Retry {invalid_responses}/2 with a complete, concise response.",
                    file=sys.stderr,
                    flush=True,
                )
                request_prompt = prompt + (
                    "\nThe previous response was incomplete or invalid JSON. Return ONLY one complete JSON object "
                    "matching the requested schema. Keep explanations concise. Include every requested input ID."
                )
                continue
            if observed:
                _clear(scope, observed)
            monitor.publish(state="running", retry_at=None)
            return response
