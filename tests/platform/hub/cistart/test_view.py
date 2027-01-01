"""The answer form of one start (`agent_hub.cistart.store.view`) from its row alone; no database."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from agent_hub.cistart import store
from agent_hub.cistart.age import KEEP_S, Taken, steady

NOW = datetime(2026, 12, 30, 12, tzinfo=UTC)
IDENT = UUID("01a2c56f-1ed4-782b-a090-2f1dff737a6c")
LATER = UUID("01a2c56f-1ed4-782b-a090-2f1dff737a6d")
HEAD = "a" * 40


@pytest.mark.parametrize(("stored", "shown"), [("head_not_synced",) * 2, ("archive_not_synced", None), (None, None)])
def test_a_reason_the_contract_took_back_is_not_shown(stored: str | None, shown: str | None) -> None:
    """A row may still hold what a controller of the first form of ADR-4463 reported; the answer's contract knows it no
    more, so the start reads as one nothing is known to be missing for."""
    start = (IDENT, IDENT, IDENT, "example-org/example-repo", 7, HEAD, ["unit"], IDENT, "open", None, NOW, None, None)
    facts = ("open", HEAD, False, True, False, stored)
    assert store.view((*start, *facts), NOW)["waiting"] == shown


@pytest.mark.parametrize(
    ("wall", "steadily", "age"),
    [
        (timedelta(0), 0.0, 0),
        (timedelta(microseconds=1), 0.0, 1),
        (timedelta(milliseconds=5), 0.0, 5),
        (timedelta(milliseconds=5, microseconds=1), 0.0, 6),
        (timedelta(0), 0.0001, 1),
        (timedelta(hours=1), 3600.0, 3_600_000),
        (timedelta(seconds=10), 20.0, 20_000),  # set back by ten seconds between the start and the answer
        (timedelta(seconds=30), 20.0, 30_000),  # the other clock stood still for a while
        (timedelta(seconds=-5), 10.0, None),  # it stood still for 30 s of 40, and the wall clock was set back by 45 s
        (timedelta(microseconds=-1), 20.0, None),
        (timedelta(hours=-1), 20.0, None),
    ],
)
def test_the_age_of_a_start_is_never_said_too_low(wall: timedelta, steadily: float, age: int | None) -> None:
    """A CI controller takes a start for one given after a closure by it, so a part of a millisecond counts as a whole
    one, and a wall clock set back alone makes no start younger. Behind the start it was surely set back, and what else
    happened then nobody knows: no age, whatever the other clock says."""
    clock = [0.0]
    taken = Taken(clock=lambda: clock[0])
    taken.note(IDENT, 0.0)
    clock[0] = steadily
    assert taken.age_ms(IDENT, NOW, NOW + wall) == age


def test_the_noted_clock_goes_on_while_the_host_is_suspended(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #4658: Linux stops `CLOCK_MONOTONIC` while the host is suspended and lets `CLOCK_BOOTTIME` go on. A
    system without that one, or one that refuses it, gives the monotonic clock."""
    refuses: list[OSError] = []

    def gettime(clock: int) -> float:
        for error in refuses:
            raise error
        return {7: 42.0}[clock]

    with monkeypatch.context() as patched:
        patched.setattr(time, "CLOCK_BOOTTIME", 7, raising=False)
        patched.setattr(time, "clock_gettime", gettime, raising=False)
        found = steady()()
        refuses.append(OSError("not here"))
        refused = steady()
        patched.delattr(time, "CLOCK_BOOTTIME")
        absent = steady()
    assert (found, refused, absent) == (42.0, time.monotonic, time.monotonic)


def test_a_start_another_process_took_has_no_age() -> None:
    """The hub started again since: its new process cannot tell how long that took, so it says no age, and the
    controller ends the start."""
    assert Taken().age_ms(IDENT, NOW, NOW + timedelta(seconds=1)) is None


def test_a_noted_start_is_forgotten_after_the_time_it_can_stay_open() -> None:
    clock = [0.0]
    taken = Taken(clock=lambda: clock[0])
    taken.note(IDENT, 0.0)
    clock[0] = KEEP_S - 1.0
    taken.note(LATER, clock[0])
    assert taken.age_ms(IDENT, NOW, NOW) == 7_199_000
    clock[0] = KEEP_S
    taken.note(LATER, clock[0])
    assert (taken.age_ms(IDENT, NOW, NOW), taken.age_ms(LATER, NOW, NOW)) == (None, 0)
    assert KEEP_S > store.OPEN_FOR_S
