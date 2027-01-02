"""U-HUB-models (ADR-1027 section 5, ADR-818 section 4): a program choice and a placement that run at the same time.

The choice of the program of a new task (`agent_hub.agents.choice`) counts the sessions the access decision places, and
the access decision (`agent_hub.models.access`) counts the tasks the choice assigned. Whichever of the two comes first,
the other one sees what it assigned (`access.lock_placements`). Each test holds the first one right before its commit,
starts the second one, and lets the first one go on once the second one waits for it or is done. A placement is that of
a subagent with its registration, or that of a waiting session by the scheduler, which never holds the audit lock."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import pinning
from agent_hub.models import access as decision
from agent_hub.scheduler import occupancy, reschedule
from agent_hub.scheduler import signals as scheduler_signals
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _settings
from tests.platform.hub.models.test_pinned import _desk, _order
from tests.platform.hub.models.test_program_choice import (
    FAMILY,
    OTHER,
    PROGRAM,
    _combination,
    _decided,
    _holds,
    _new,
    _no_relay,
    _pin,
    _shared,
    _subagent,
    _working,
    ready,
)
from tests.platform.hub.models.test_review_child import ROOM
from tests.platform.kind_cases import each_kind

__all__ = ("_no_relay", "ready")  # the fixtures of the choice's suite: its scene, and no central relay

WAIT_S = 30.0
"""How long a scene waits for a step of the other thread before it fails."""
WAITS = (
    "SELECT count(*) FROM pg_catalog.pg_locks l JOIN pg_catalog.pg_database d ON d.oid = l.database"
    " WHERE d.datname = pg_catalog.current_database() AND l.locktype = 'advisory' AND NOT l.granted"
)
ways = pytest.mark.parametrize("way", ["subagent", "waiting"])


def _meet[First, Second](
    keys: Keys,
    monkeypatch: pytest.MonkeyPatch,
    at: tuple[Any, str],
    first: Callable[[], First],
    second: Callable[[], Second],
) -> tuple[First, Second]:
    """What both give when `second` begins after `first` returned from the function `at` and before it commits."""
    scheduler_signals.wait()  # no placement of the scene is left that could reach `at`
    monkeypatch.setattr(occupancy, "TRY_WAIT_MS", int(WAIT_S * 1000))  # the scheduler waits as long as the scene does
    module, name = at
    real = getattr(module, name)
    reached, go_on = threading.Event(), threading.Event()
    given: dict[str, Any] = {}
    errors: list[BaseException] = []

    def paused(*args: Any, **kwargs: Any) -> Any:
        found = real(*args, **kwargs)
        if not reached.is_set():
            reached.set()
            assert go_on.wait(WAIT_S)
        return found

    def run(label: str, act: Callable[[], Any]) -> None:
        try:
            given[label] = act()
        except BaseException as error:
            errors.append(error)

    monkeypatch.setattr(module, name, paused)
    threads = [threading.Thread(target=run, args=item) for item in (("first", first), ("second", second))]
    threads[0].start()
    try:
        assert reached.wait(WAIT_S), errors
        threads[1].start()
        ends = time.monotonic() + WAIT_S
        while threads[1].is_alive() and keys.rows(WAITS) == [(0,)]:
            assert time.monotonic() < ends, "the second one neither waited nor ended"
            time.sleep(0.005)
    finally:
        go_on.set()
        for thread in threads:
            if thread.ident is not None:
                thread.join(WAIT_S)
    assert errors == []
    assert not any(thread.is_alive() for thread in threads)
    return given["first"], given["second"]


def _placement(keys: Keys, way: str, parent: str, **named: str) -> Callable[[], str]:
    """A placement on the program of `parent`'s task that is ready to run; it gives the session it placed."""
    if way == "subagent":
        return lambda: str(_subagent(keys, parent)["child_session_id"])
    _desk(keys).offline(keys.device)
    _task, session = _new(keys, **named)
    scheduler_signals.wait()
    _desk(keys).online(keys.device, ROOM)

    def place() -> str:
        reschedule.reschedule(keys.hub.app.state.hub, [UUID(_desk(keys).wg)])
        return session

    return place


@each_kind()
@ways
def test_a_choice_counts_the_placement_that_runs(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, subscription_kind: str, way: str
) -> None:
    """The freest subscription carries the parent and ranks first; with the placed session as well the one of the other
    program does."""
    kind = subscription_kind
    taken = _shared(keys, kind, 10)
    _task, parent = _new(keys, **_combination(kind))
    _working(keys, parent)
    _shared(keys, OTHER[kind], 60)
    place = _placement(keys, way, parent, **_combination(kind))
    assert _decided(keys)[0] == PROGRAM[kind]
    session, (task, _main) = _meet(keys, monkeypatch, (decision, "record"), place, lambda: _new(keys))
    assert _order(keys, session)[2] == taken
    assert _pin(keys, task) == (PROGRAM[OTHER[kind]], "subscription", True)


@each_kind()
@ways
def test_a_placement_counts_the_choice_that_runs(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, subscription_kind: str, way: str
) -> None:
    """The same with the choice first: its task takes the subscription that ranks first, so the placement takes the
    other one of the program."""
    kind = subscription_kind
    taken = _shared(keys, kind, 10)
    _task, parent = _new(keys, **_combination(kind))
    _working(keys, parent)
    spare = _shared(keys, kind, 60)
    _shared(keys, OTHER[kind], 95)
    place = _placement(keys, way, parent, **_combination(kind))
    (task, _main), session = _meet(keys, monkeypatch, (pinning, "for_new_task"), lambda: _new(keys), place)
    assert keys.rows("SELECT access_key FROM hub.task_combination WHERE task_id = %s", task) == [(taken,)]
    assert _order(keys, session)[2] == spare


@each_kind()
@ways
def test_a_choice_between_api_keys_counts_the_placement_that_runs(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, subscription_kind: str, way: str
) -> None:
    """Of two own API keys with equal sessions the one with the smaller ID wins; the placed session makes it the other
    one. A placement compares no API keys, so there is no second order of the two."""
    kind = subscription_kind
    named = {"agent_program": PROGRAM[kind], "provider_family": FAMILY[kind], "access_kind": "api_key"}
    _settings(keys, "api_key")
    _holds(keys, kind, "api_key")
    time.sleep(0.002)  # the ID of the next record is of a later millisecond
    _holds(keys, OTHER[kind], "api_key")
    _task, parent = _new(keys, **named)
    _working(keys, parent)
    _new(keys, **{**named, "agent_program": PROGRAM[OTHER[kind]], "provider_family": FAMILY[OTHER[kind]]})
    assert _decided(keys) == (PROGRAM[kind], "api_key")
    place = _placement(keys, way, parent, **named)
    session, (task, _main) = _meet(keys, monkeypatch, (decision, "record"), place, lambda: _new(keys))
    assert _order(keys, session)[:2] == ("api_key", "own")
    assert _pin(keys, task) == (PROGRAM[OTHER[kind]], "api_key", True)
