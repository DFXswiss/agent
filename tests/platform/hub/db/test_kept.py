"""U-HUB-db (`agent_hub.db.kept`, ADR-1191): a read kept for one snapshot or for one registration runs once per key on
its connection, the two never serve each other, and outside of their blocks every read runs."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from agent_hub.db import kept


def _reader() -> tuple[list[int], Callable[[], int]]:
    runs: list[int] = []

    def read() -> int:
        runs.append(len(runs))
        return len(runs)

    return runs, read


def test_a_registration_reads_once_per_key_and_only_on_its_connection() -> None:
    connection, other = object(), object()
    runs, read = _reader()
    assert [kept.once_registered(connection, "row", read) for _ in range(2)] == [1, 2]  # no block: every read runs
    with kept.registration(connection):
        assert [kept.once_registered(connection, "row", read) for _ in range(3)] == [3, 3, 3]
        assert kept.once_registered(connection, "another row", read) == 4
        assert [kept.once_registered(other, "row", read) for _ in range(2)] == [5, 6]
    with kept.registration(connection):  # the next registration starts with nothing kept
        assert kept.once_registered(connection, "row", read) == 7
    assert kept.once_registered(connection, "row", read) == 8
    assert len(runs) == 8


def test_a_snapshot_and_a_registration_never_serve_each_other() -> None:
    """A registration writes rows a reader of `once` keeps (the head of the platform log), so it must not keep them."""
    connection = object()
    _runs, read = _reader()
    with kept.registration(connection):
        assert [kept.once(connection, "head", read) for _ in range(2)] == [1, 2]
    with kept.snapshot(connection):
        assert [kept.once(connection, "head", read) for _ in range(2)] == [3, 3]
        assert [kept.once_registered(connection, "head", read) for _ in range(2)] == [4, 5]


def test_an_absent_row_is_kept_and_a_failed_read_is_not() -> None:
    connection = object()
    answers: list[None] = []

    def failing() -> None:
        raise RuntimeError("no answer")

    with kept.registration(connection):
        for _ in range(2):
            assert kept.once_registered(connection, "absent", lambda: answers.append(None)) is None
        assert answers == [None]
        with pytest.raises(RuntimeError):
            kept.once_registered(connection, "row", failing)
        assert kept.once_registered(connection, "row", lambda: "read") == "read"
