"""U-HUB-device-api (state, ADR-1191): `GET /v1/device/state` sends the questions its device asked before in one pipeline
(`agent_hub.db.ahead`) - the answer stays that of the request's own snapshot, and a question asked ahead that fails is not
asked ahead again."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.db import ahead
from agent_hub.http import timing
from tests.platform.hub.device.varied_state import Varied
from tests.platform.hub.orgs.support import World

MOST = 30
"""The most round trips of a repeated request, its signature check and its transaction included."""


@pytest.fixture(autouse=True)
def forgotten() -> Iterator[None]:
    ahead._kept.clear()
    yield
    ahead._kept.clear()


@pytest.fixture
def varied(world: World) -> Varied:
    return Varied(world)


def _trips(varied: Varied, device: Any, monkeypatch: pytest.MonkeyPatch) -> int:
    """How often the connection waits for the server in one request; what a pipeline only queues is no wait."""
    seen = []
    wait = timing.TimedConnection.wait

    def counted(self: Any, *args: Any, **kwargs: Any) -> Any:
        owner = timing.CURRENT.get()
        if owner is not None and owner.name.endswith("/v1/device/state"):
            if not (self.inside_statement and self.pipeline_on()):
                seen.append(1)
        return wait(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(timing.TimedConnection, "wait", counted)
        varied.state(device)
    return len(seen)


def test_a_repeated_request_needs_few_round_trips_and_answers_the_same(
    varied: Varied, monkeypatch: pytest.MonkeyPatch
) -> None:
    varied.grow(4)
    for device in varied.devices.values():
        varied.state(device)  # closes the bookings that passed and keeps the questions
        first, repeated = varied.state(device), varied.state(device)
        ahead._kept.clear()
        assert repeated == first == varied.state(device)
        assert _trips(varied, device, monkeypatch) <= MOST


def test_what_changed_since_the_last_request_is_in_the_answer(varied: Varied) -> None:
    varied.grow(1)
    varied.state(varied.runner)
    varied.state(varied.runner)
    varied.grow(1)
    answer = varied.state(varied.runner)
    ahead._kept.clear()
    assert answer == varied.state(varied.runner)


def test_a_question_is_answered_from_the_transaction_and_its_clock(varied: Varied) -> None:
    now = varied.world.hub.clock()
    text = "SELECT %s::timestamptz, (SELECT count(*) FROM hub.org)"

    def asked(at: datetime) -> list[Any]:
        with varied.connection() as connection, ahead.reading(connection, "key", at) as reads:
            reads.execute("SELECT 1").fetchall()
            return list(reads.execute(text, (at + timedelta(seconds=5),)).fetchall())

    [(first, few)] = asked(now)
    varied.grow(1)
    [(second, more)] = asked(now + timedelta(seconds=30))
    assert (first, second) == (now + timedelta(seconds=5), now + timedelta(seconds=35))
    assert more > few


def test_nothing_sent_ahead_is_given_after_a_statement_that_may_write(varied: Varied) -> None:
    now, setting = varied.world.hub.clock(), "SELECT current_setting('hub.held', true)"
    with varied.connection() as connection:
        for value in ("one", "two", "three"):
            with ahead.reading(connection, "key", now) as reads:
                reads.execute(setting).fetchone()
                reads.execute("SELECT set_config('hub.held', %s, true)", (value,))
                assert reads.execute(setting).fetchone() == (value,)


def test_questions_that_failed_are_not_asked_ahead_again(varied: Varied) -> None:
    now = varied.world.hub.clock()
    ahead._kept["key"] = (ahead._Question("SELECT 1", None), ahead._Question("SELECT 1 / 0", None))
    with varied.connection() as connection, pytest.raises(psycopg.errors.DivisionByZero):
        with connection.transaction(), ahead.reading(connection, "key", now):
            pass
    with varied.connection() as connection, ahead.reading(connection, "key", now) as reads:
        assert reads.execute("SELECT 2").fetchone() == (2,)


@pytest.mark.parametrize(
    ("query", "reads"),
    [
        ("SELECT 1", True),
        (" WITH a AS (SELECT 1) SELECT * FROM a", True),
        ("SELECT 1 FROM hub.org FOR SHARE", False),
        ("SELECT 1 FROM hub.org FOR UPDATE", False),
        ("WITH a AS (DELETE FROM hub.org RETURNING 1) SELECT * FROM a", False),
        ("INSERT INTO hub.org DEFAULT VALUES", False),
        ("SET LOCAL jit = off", False),
        ("SELECT set_config('jit', 'off', true)", False),
        ("SELECT pg_advisory_xact_lock(1)", False),
    ],
)
def test_only_a_read_without_a_lock_is_kept(query: str, reads: bool) -> None:
    assert ahead._reads(query) is reads
