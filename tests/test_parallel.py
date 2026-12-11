import threading

import pytest

from paper2epub.parallel import map_parallel, resolve_workers


def test_order_is_preserved():
    assert map_parallel(lambda number: number * 2, range(50), workers=8) == [
        number * 2 for number in range(50)
    ]


def test_empty_input_returns_empty_list():
    assert map_parallel(lambda number: number, []) == []


def test_one_worker_runs_inline():
    assert map_parallel(lambda number: number + 1, [1, 2, 3], workers=1) == [2, 3, 4]


def test_worker_count_is_bounded_by_the_items():
    assert resolve_workers(16, 2) == 2
    assert resolve_workers(1, 1000) == 1
    assert resolve_workers(0, 3) == 1  # 0 means serial
    assert resolve_workers(-4, 3) == 1


def test_exceptions_propagate():
    with pytest.raises(ValueError):
        map_parallel(int, ["1", "nope", "3"], workers=2)


def test_items_really_run_concurrently():
    barrier = threading.Barrier(2, timeout=5)

    def rendezvous(number: int) -> int:
        barrier.wait()  # only returns if two workers are alive at the same time
        return number

    assert map_parallel(rendezvous, [1, 2], workers=2) == [1, 2]
