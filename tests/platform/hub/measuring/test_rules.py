"""The states of a measuring run (`agent_hub.measuring.rules`, ADR-2852)."""

from __future__ import annotations

import pytest

from agent_hub.measuring import rules


def test_a_lost_vm_is_repeated_once() -> None:
    assert [rules.after_loss(attempts, complete=False) for attempts in (1, 2)] == ["waiting", "unfinished"]


def test_a_vm_lost_after_its_last_row_has_nothing_to_repeat() -> None:
    assert [rules.after_loss(attempts, complete=True) for attempts in (1, 2)] == ["done", "done"]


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
