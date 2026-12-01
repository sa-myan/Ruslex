"""Bounded AI-only fanout with a single serial, checkpointing coordinator.

At most 'workers' model subprocesses are in flight. Batch outputs are
validated by callers; only the coordinator saves them. If a request fails,
stop scheduling new requests, drain other in-flight requests and save any
successful responses before raising so that paid results can be resumed.
"""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from typing import Callable, Iterable, TypeVar

T = TypeVar("T")
R = TypeVar("R")
MAX_WORKERS = 3


def process_batches(tasks: Iterable[T], *, workers: int,
                    produce: Callable[[T], R],
                    save: Callable[[T, R], None]) -> int:
    if type(workers) is not int or not 1 <= workers <= MAX_WORKERS:
        raise ValueError(f"workers must be 1..{MAX_WORKERS}")
    todo = iter(tasks)
    if workers == 1:
        count = 0
        for task in todo:
            save(task, produce(task))
            count += 1
        return count

    count = 0
    failed: Exception | None = None
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ruslex-ai") as pool:
        pending = {}

        def submit_one() -> bool:
            try:
                task = next(todo)
            except StopIteration:
                return False
            pending[pool.submit(produce, task)] = task
            return True

        for _ in range(workers):
            if not submit_one():
                break
        while pending:
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                task = pending.pop(future)
                try:
                    result = future.result()
                    save(task, result)
                    count += 1
                except Exception as exc:
                    if failed is None:
                        failed = exc
            if failed is None:
                while len(pending) < workers and submit_one():
                    pass
    if failed is not None:
        raise failed
    return count
