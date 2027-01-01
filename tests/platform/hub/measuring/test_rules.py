"""The states of a measuring run (`agent_hub.measuring.rules`, ADR-2852)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from agent_hub.measuring import rules

NOW = datetime(2026, 12, 27, 1, 0, tzinfo=UTC)


def test_a_lost_vm_is_repeated_once() -> None:
    assert [rules.after_loss(losses, complete=False) for losses in (1, 2)] == ["waiting", "unfinished"]


def test_a_vm_lost_after_its_last_row_has_nothing_to_repeat() -> None:
    assert [rules.after_loss(losses, complete=True) for losses in (1, 2)] == ["done", "done"]


@pytest.mark.parametrize(
    ("placed", "started", "offline", "expected"),
    [
        (14, None, None, None),
        (15, None, None, "not_started"),
        (15, None, 60, "not_started"),  # a VM that never existed is not lost
        (200, 119, None, None),
        (200, 120, None, "vm_silent"),
        (60, 50, 14, None),
        (60, 50, 15, "device_lost"),
        (60, 10, 30, None),  # it started the VM after the connection the hub knows of
    ],
)
def test_how_long_a_placed_vm_is_waited_for(
    placed: int, started: int | None, offline: int | None, expected: str | None
) -> None:
    def ago(minutes: int | None) -> datetime | None:
        return None if minutes is None else NOW - timedelta(minutes=minutes)

    since = rules.silent(NOW, placed_at=NOW - timedelta(minutes=placed), started_at=ago(started), offline=ago(offline))
    assert since == expected


@pytest.mark.parametrize("odd", ["", "\ra,1", "a,1\r", "a\nb", "a\x00", "a\x85", "a\u2029", "a\udcff", "a" * 4097])
def test_only_two_whole_lines_are_kept_of_a_changed_row(odd: str) -> None:
    good = "ü, 1"
    assert rules.replaces(good, "a" * 4096)
    assert [rules.replaces(odd, good), rules.replaces(good, odd)] == [False, False]


@pytest.mark.parametrize(
    ("state", "jobs", "measured", "expected"),
    [
        ("listing", [], False, ("listing", None)),  # the hub plans it (`store.planned`)
        ("measuring", [("test", "done"), ("time", "placed")], True, ("measuring", None)),
        ("measuring", [("test", "done"), ("time", "waiting")], True, ("measuring", None)),
        ("measuring", [("test", "done"), ("time", "unfinished")], True, ("entering", None)),
        ("measuring", [("test", "unfinished")], False, ("failed", "nothing_measured")),
        ("entering", [("test", "done"), ("enter", "waiting")], True, ("entering", None)),
        ("entering", [("test", "done"), ("enter", "done")], True, ("publishing", None)),
        ("entering", [("test", "done"), ("enter", "unfinished")], True, ("failed", "enter_unfinished")),
        ("publishing", [("enter", "done")], True, ("publishing", None)),
    ],
)
def test_the_jobs_of_a_run_move_it_on(
    state: str, jobs: list[tuple[str, str]], measured: bool, expected: tuple[str, str | None]
) -> None:
    assert rules.following(state, jobs, measured=measured) == expected
