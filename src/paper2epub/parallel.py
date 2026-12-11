"""Bounded thread pool for the independent parts of the build.

Threads only pay off when the work blocks on I/O (slow disks, network volumes);
for the CPU-bound rendering that dominates a local build they mostly add
overhead, so the default is serial. ``[pipeline] workers`` opts in.

Order is always preserved, so the output stays deterministic either way.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from typing import TypeVar

T = TypeVar("T")
R = TypeVar("R")


def resolve_workers(configured: int, items: int) -> int:
    """Workers to use for ``items`` tasks; 0 or less means "run inline"."""
    workers = configured if configured > 0 else 1
    return max(1, min(workers, items))


def map_parallel(
    function: Callable[[T], R],
    items: Iterable[T],
    *,
    workers: int = 0,
) -> list[R]:
    """Apply ``function`` to every item and return the results in input order."""
    batch = list(items)
    if not batch:
        return []
    count = resolve_workers(workers, len(batch))
    if count == 1:
        return [function(item) for item in batch]
    with ThreadPoolExecutor(max_workers=count, thread_name_prefix="paper2epub") as pool:
        return list(pool.map(function, batch))
