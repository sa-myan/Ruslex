"""Bounded AI-only fanout with a single serial, checkpointing coordinator.

At most 'workers' model subprocesses are in flight. Batch outputs are
validated by callers; only the coordinator saves them. If a request fails,
stop scheduling new requests, drain other in-flight requests and save any
successful responses before raising when safe. Ordered mode deliberately avoids\napplying later batches past a missing or failed earlier batch.
"""
from __future__ import annotations

from contextvars import copy_context
from contextlib import contextmanager
import fcntl
from pathlib import Path
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from typing import Callable, Iterable, TypeVar
import threading

from .provider import cancellation_scope, MAX_AI_REQUESTS, worker_limit

T = TypeVar("T")
R = TypeVar("R")
MAX_WORKERS = MAX_AI_REQUESTS


def process_batches(tasks: Iterable[T], *, workers: int,
                    produce: Callable[[T], R],
                    save: Callable[[T, R], None],
                    ordered_saves: bool = False) -> int:
    limit = worker_limit()
    if type(workers) is not int or not 1 <= workers <= limit:
        raise ValueError(f"workers must be 1..{limit}")
    todo = iter(tasks)
    if workers == 1:
        count = 0
        for task in todo:
            save(task, produce(task))
            count += 1
        return count

    count = 0
    failed: Exception | None = None
    # OCR lexeme identity IDs must not depend on which API request finishes first.
    # Other AI stages may save disjoint batch files in completion order.
    cancelled = threading.Event()

    def produce_one(task):
        with cancellation_scope(cancelled, workers=workers):
            return produce(task)

    next_submit = 0
    next_save = 0
    ready: dict[int, tuple[T, R]] = {}
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ruslex-ai") as pool:
        pending = {}

        try:
            def submit_one() -> bool:
                try:
                    task = next(todo)
                except StopIteration:
                    return False
                nonlocal next_submit
                pending[pool.submit(copy_context().run, produce_one, task)] = (next_submit, task)
                next_submit += 1
                return True

            for _ in range(workers):
                if not submit_one():
                    break
            while pending:
                done, _ = wait(pending, return_when=FIRST_COMPLETED)
                for future in done:
                    seq, task = pending.pop(future)
                    try:
                        result = future.result()
                        if ordered_saves:
                            ready[seq] = (task, result)
                        else:
                            save(task, result)
                            count += 1
                    except Exception as exc:
                        if failed is None:
                            failed = exc
                        cancelled.set()
                if ordered_saves:
                    while next_save in ready:
                        task, result = ready.pop(next_save)
                        try:
                            save(task, result)
                            count += 1
                        except Exception as exc:
                            if failed is None:
                                failed = exc
                            cancelled.set()
                            break
                        next_save += 1
                if failed is None:
                    while len(pending) + (len(ready) if ordered_saves else 0) < workers and submit_one():
                        pass
        except BaseException:
            cancelled.set()
            raise
    if failed is not None:
        raise failed
    return count


def checkpointed_batches(tasks: Iterable[T], *, workers: int,
                         run: Callable[[T], None]) -> int:
    """Run disjoint file-only audit tasks under the same bounded scheduler.

    Each task owns its immutable input and unique atomic checkpoint paths.
    A recursive repair/split can checkpoint successful children immediately
    without nesting another pool. Never use this for SQLite writes or shared
    mutable audit state: use process_batches with a serial save callback there.
    """
    return process_batches(tasks, workers=workers, produce=run,
                           save=lambda task, result: None)


@contextmanager
def workspace_writer(workspace: Path):
    """Exclude overlapping mutation/analysis commands for one book workspace."""
    if not workspace.is_dir():
        raise FileNotFoundError(workspace)
    with (workspace / ".workspace-writer.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("Another command is already working on this book workspace; resume it instead") from exc
        yield
