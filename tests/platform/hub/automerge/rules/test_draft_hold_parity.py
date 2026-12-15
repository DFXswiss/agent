"""Parity of the hub's draft hold (`agent_hub.automerge.rules.draft_hold`, ADR-1316 P5) with the originals
(`agent_cli.a38_guard.load_draft_hold` and `agent_runner.github.automerge.hold_state`), as ADR-1137 section 5 does for
`pulls.a38_reviews`: the same timelines - every kind of draft and ready event by people, bots, the guard itself and
malformed actors, newest first - give the same hold and the same fact."""

from __future__ import annotations

import itertools
import random
from typing import Any

import pytest

from agent_cli import a38_guard as guard
from agent_cli.a38_errors import GuardError, RateLimitError
from agent_hub.automerge.rules import draft_hold as hub
from agent_hub.automerge.rules.guard_reviews import RateLimited
from agent_runner.github import automerge as device

GUARD = 99
HEAD = "a" * 40
ACTORS: list[Any] = [
    {"type": "User", "login": "person", "id": 5},
    {"type": "User", "login": "guard", "id": GUARD},
    {"type": "Bot", "login": "bot[bot]", "id": 6},
    {"type": "User", "login": "", "id": 5},
    {"type": "User", "login": "person", "id": "5"},
    {"type": "", "login": "x", "id": 5},
    {"login": "x", "id": 5},
    "not an actor",
    None,
]
KINDS = ("convert_to_draft", "ready_for_review", "labeled", "", 5, None)
TIMES = ("2026-12-15T10:00:00Z", "2026-12-15T12:00:00Z", 5, None)
FIRSTS = (
    (HEAD, "2026-12-15T11:00:00Z"),
    (HEAD, "2026-12-15T13:00:00Z"),
    ("b" * 40, "2026-12-15T13:00:00Z"),
    ("", ""),
    (HEAD, ""),
)
"""The head and time of the counted first run: newer or older than a hold at 12:00, of another head, none."""


def event(rng: random.Random) -> Any:
    if rng.random() < 0.03:
        return "not an event"
    return {
        "event": rng.choice(KINDS),
        "actor": rng.choice(ACTORS),
        "created_at": rng.choice(TIMES),
        "id": rng.choice((1, 2, "3", None)),
    }


class Api:
    """The guard's `iter_pages_newest_first` over a fixed timeline (an exception after it, when given)."""

    def __init__(self, events: list[Any], error: Exception | None = None) -> None:
        self.events = events
        self.error = error

    def iter_pages_newest_first(self, path: str, **_: Any) -> Any:
        yield from self.events
        if self.error is not None:
            raise self.error


def hub_events(events: list[Any], error: bool) -> Any:
    yield from events
    if error:
        raise hub.TimelineUnavailable


def test_the_holds_agree() -> None:
    rng = random.Random(1)
    for _ in range(3000):
        events = [event(rng) for _ in range(rng.randint(0, 4))]
        broken = rng.random() < 0.1
        api: Any = Api(events, GuardError("API denied (403)") if broken else None)
        expected_status, expected_hold = guard.load_draft_hold(api, "o/r", 1, guard_user_id=GUARD)
        status, hold = hub.load_draft_hold(hub_events(events, broken), guard_user_id=GUARD)
        assert (status, None if hold is None else (hold.actor_id, hold.login, hold.created_at)) == (
            expected_status,
            None if expected_hold is None else (expected_hold.actor_id, expected_hold.login, expected_hold.created_at),
        )
        for draft, (first_head, first_at) in itertools.product((True, False), FIRSTS):
            assert hub.hold_state(
                status, hold, draft=draft, head=HEAD, first_head=first_head, first_created_at=first_at
            ) == device.hold_state(
                expected_status,
                expected_hold,
                draft=draft,
                head=HEAD,
                first_head=first_head,
                first_created_at=first_at,
            )
            assert hub.draft_hold(
                hub_events(events, broken),
                guard_user_id=GUARD,
                draft=draft,
                head=HEAD,
                first_head=first_head,
                first_created_at=first_at,
            ) == device.hold_state(
                expected_status,
                expected_hold,
                draft=draft,
                head=HEAD,
                first_head=first_head,
                first_created_at=first_at,
            )


def test_a_hold_of_an_unreadable_time_is_held() -> None:
    hold = hub.DraftHold(5, "person", "yesterday")
    expected = guard.DraftHold(actor_id=5, login="person", created_at="yesterday")
    args: dict[str, Any] = {"draft": True, "head": HEAD, "first_head": HEAD, "first_created_at": "2026-12-15T13:00:00Z"}
    assert hub.hold_state("ok", hold, **args) == device.hold_state("ok", expected, **args) == "held"
    assert hub.hold_state("unavailable", None, **args) == device.hold_state("unavailable", None, **args)


def test_a_timeline_the_code_fails_on_and_a_rate_limit() -> None:
    def odd() -> Any:
        yield {"event": "labeled"}
        raise ValueError("odd")

    class Limited:
        """A timeline whose first page hits the rate limit."""

        def __iter__(self) -> Limited:
            return self

        def __next__(self) -> Any:
            raise RateLimited

    args: dict[str, Any] = {
        "guard_user_id": GUARD,
        "draft": True,
        "head": HEAD,
        "first_head": "",
        "first_created_at": "",
    }
    assert hub.draft_hold(odd(), **args) == "unavailable"
    with pytest.raises(RateLimited):
        hub.draft_hold(Limited(), **args)
    api: Any = Api([], RateLimitError("rate limit", retry_at=None))
    with pytest.raises(RateLimitError):
        guard.load_draft_hold(api, "o/r", 1, guard_user_id=GUARD)
