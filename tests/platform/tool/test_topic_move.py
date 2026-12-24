"""The agent tool's `topic move` (ADR-906 section 1; inventory V-PR2190-b): the move of a topic's tasks after a change
of its workflow as the hub answers it, the wait while it runs, and every answer of the hub that does not fit refused
instead of shown; and `topic move-retry`, the retry of a failed move, with the same answer and wait. The account is a
stand-in that answers the hub's routes (`/v1/config` with the feature, the topic's move)."""

from __future__ import annotations

from typing import Any

import pytest

from agent_platform import topicmove
from agent_platform.errors import NEXT_FOR_REASON, PlatformError
from agent_runner.crypto.ids import uuid7

ORG, TOPIC = uuid7(), uuid7()
PATH = f"/v1/orgs/{ORG}/topics/{TOPIC}/workflow/move"
Json = dict[str, Any]


def _move(**fields: Any) -> Json:
    return {
        "state": "running",
        "requested_at": "2026-12-23T12:00:00.000Z",
        "finished_at": None,
        "attempts": 0,
        "reason": None,
        "moved": 200,
        "pending": 80,
        "pending_more": False,
        "reconciled": False,
        **fields,
    }


class Hub:
    """The account of a command: the answers of the move in turn (the last one again), the feature switched on."""

    def __init__(self, *answers: Json) -> None:
        self.answers = list(answers)
        self.asked: list[str] = []

    def call(self, method: str, path: str, body: Any = None) -> Json:
        self.asked.append(f"{method} {path}")
        if path == "/v1/config":
            return {"features": {"work_management": True}}
        assert path == PATH
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


class Clock:
    """The time of a wait: `sleep` moves it on."""

    def __init__(self) -> None:
        self.now = 100.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def _state(hub: Hub, **options: Any) -> Json:
    return topicmove.state(hub, ORG, TOPIC, **options)  # type: ignore[arg-type]


def test_the_move_as_the_hub_answers_it() -> None:
    assert _state(Hub({"topic_id": TOPIC, "move": _move()})) == {
        "org_id": ORG,
        "topic_id": TOPIC,
        "move": _move(),
        "outcome": "running",
        "timed_out": False,
    }
    never = _state(Hub({"topic_id": TOPIC, "move": None}))
    assert (never["move"], never["outcome"]) == (None, None)
    failed = _move(state="failed", reason="attempts_exhausted", finished_at="2026-12-23T12:00:09.000Z", attempts=5)
    found = _state(Hub({"topic_id": TOPIC, "move": failed}))
    assert (found["move"], found["outcome"]) == (failed, "failed")


@pytest.mark.parametrize(
    ("fields", "outcome"),
    [
        ({"state": "done", "pending": 0, "reconciled": True}, "done"),
        # done, but the job's round over every topic has not looked at the topic since the move's last change: a task
        # may still hold a status no move names (the previous code's write during a rollout)
        ({"state": "done", "pending": 0}, "reconciling"),
        ({"state": "running", "pending": 0}, "running"),
        ({"state": "running", "pending": 0, "reconciled": True}, "running"),
        # every task a failed move left was moved since (a person, a later change): nothing is left
        ({"state": "failed", "reason": "attempts_exhausted", "pending": 0, "reconciled": True}, "done"),
        ({"state": "failed", "reason": "attempts_exhausted", "pending": 0}, "reconciling"),
        ({"state": "failed", "reason": "attempts_exhausted", "pending": 1}, "failed"),
        # a move said done while tasks are left: never shown as done
        ({"state": "done", "pending": 2}, "pending"),
    ],
)
def test_the_outcome_says_what_is_left(fields: Json, outcome: str) -> None:
    assert _state(Hub({"topic_id": TOPIC, "move": _move(**fields)}))["outcome"] == outcome


def test_it_waits_while_the_move_runs() -> None:
    done = _move(state="done", pending=0, finished_at="2026-12-23T12:00:03.000Z")
    running = {"topic_id": TOPIC, "move": _move()}
    hub = Hub(running, running, {"topic_id": TOPIC, "move": done})
    clock = Clock()
    found = _state(hub, wait=60, clock=clock, sleep=clock.sleep)
    assert (found["move"], found["timed_out"], clock.slept) == (done, False, [1.0, 1.0])
    clock = Clock()
    found = _state(Hub(running), wait=3, clock=clock, sleep=clock.sleep)
    assert (found["move"]["state"], found["timed_out"], clock.slept) == ("running", True, [1.0, 1.0, 1.0])
    hub = Hub(running)
    assert _state(hub)["timed_out"] is False
    assert len(hub.asked) == 1


def test_a_wait_out_of_range_and_ids_that_are_no_ids_ask_nothing() -> None:
    hub = Hub({"topic_id": TOPIC, "move": None})
    for wait in (-1, topicmove.WAIT_MAX + 1):
        with pytest.raises(PlatformError) as error:
            _state(hub, wait=wait)
        assert (error.value.code, error.value.fields.get("reason")) == ("invalid_argument", "move_wait")
    assert NEXT_FOR_REASON[("invalid_argument", "move_wait")]
    for org, topic in (("no-org", TOPIC), (ORG, "no-topic")):
        with pytest.raises(PlatformError) as error:
            topicmove.state(hub, org, topic)  # type: ignore[arg-type]
        assert error.value.code == "invalid_argument"
    assert hub.asked == []


@pytest.mark.parametrize(
    "answer",
    [
        {"move": None},
        {"topic_id": uuid7(), "move": None},
        {"topic_id": TOPIC},
        {"topic_id": TOPIC, "move": "running"},
        {"topic_id": TOPIC, "move": {**_move(), "statuses": []}},
        {"topic_id": TOPIC, "move": _move(state="paused")},
        {"topic_id": TOPIC, "move": _move(reason="deadlock")},
        {"topic_id": TOPIC, "move": _move(state="failed")},
        {"topic_id": TOPIC, "move": _move(reason="attempts_exhausted")},
        {"topic_id": TOPIC, "move": _move(pending=-1)},
        {"topic_id": TOPIC, "move": _move(pending=101)},
        {"topic_id": TOPIC, "move": _move(pending_more=None)},
        # a move always carries its figures: an account that does not read every workgroup gets no move at all
        {"topic_id": TOPIC, "move": _move(pending=None)},
        {"topic_id": TOPIC, "move": _move(moved=None, pending=None)},
        {"topic_id": TOPIC, "move": _move(moved=None, pending=None, pending_more=None)},
        {
            "topic_id": TOPIC,
            "move": _move(state="failed", reason="attempts_exhausted", moved=None, pending=None, pending_more=None),
        },
        {"topic_id": TOPIC, "move": _move(moved=True)},
        # the failed steps in a row end at five (`attempts_exhausted`): six is no answer of the hub
        {"topic_id": TOPIC, "move": _move(attempts=6)},
        {"topic_id": TOPIC, "move": _move(attempts=-1)},
        {
            "topic_id": TOPIC,
            "move": _move(
                state="failed", reason="attempts_exhausted", attempts=6, finished_at="2026-12-23T12:00:09.000Z"
            ),
        },
        {"topic_id": TOPIC, "move": _move(requested_at=None)},
        {"topic_id": TOPIC, "move": _move(reconciled=None)},
        {"topic_id": TOPIC, "move": {key: value for key, value in _move().items() if key != "reconciled"}},
        {"topic_id": TOPIC, "move": _move(finished_at=7)},
    ],
)
def test_an_answer_that_does_not_fit_is_refused(answer: Json) -> None:
    with pytest.raises(PlatformError) as error:
        _state(Hub(answer))
    assert (error.value.code, error.value.fields.get("reason")) == ("hub_refused", "response_invalid")


class Retried(Hub):
    """The account of a retry: the answer of the retry first, then the reads of the move in turn (`Hub`)."""

    def __init__(self, retried: Json | PlatformError, *reads: Json) -> None:
        super().__init__(*(reads or ({},)))
        self.retried = retried
        self.bodies: list[Any] = []

    def call(self, method: str, path: str, body: Any = None) -> Json:
        if method == "POST":
            self.asked.append(f"{method} {path}")
            self.bodies.append(body)
            assert path == f"{PATH}/retry"
            if isinstance(self.retried, PlatformError):
                raise self.retried
            return self.retried
        return super().call(method, path, body)


def _refused(code: str, **detail: Any) -> PlatformError:
    error = PlatformError("hub_refused", hub_error=code, status=409 if code == "conflict" else 404)
    error.detail = dict(detail)
    return error


def test_a_retry_answers_the_move_it_started_and_waits_for_it() -> None:
    hub = Retried({"topic_id": TOPIC, "move": _move(moved=0)})
    assert _state(hub, retry=True) == {
        "org_id": ORG,
        "topic_id": TOPIC,
        "move": _move(moved=0),
        "outcome": "running",
        "timed_out": False,
        "retried": True,
    }
    assert (hub.asked, hub.bodies) == ([f"POST {PATH}/retry"], [{}])
    done = _move(state="done", pending=0, finished_at="2026-12-23T12:00:03.000Z")
    hub = Retried({"topic_id": TOPIC, "move": _move()}, {"topic_id": TOPIC, "move": done})
    clock = Clock()
    found = _state(hub, retry=True, wait=60, clock=clock, sleep=clock.sleep)
    assert (found["move"], found["retried"], clock.slept) == (done, True, [1.0])
    assert hub.asked == [f"POST {PATH}/retry", f"GET {PATH}"]


def test_a_retry_of_a_move_that_did_not_fail_is_said_so() -> None:
    with pytest.raises(PlatformError) as error:
        _state(Retried(_refused("conflict", reason="move_not_failed")), retry=True)
    assert (error.value.code, error.value.fields.get("reason"), error.value.fields.get("hub_error")) == (
        "hub_refused",
        "move_not_failed",
        "conflict",
    )
    assert NEXT_FOR_REASON[("hub_refused", "move_not_failed")]
    for other in (_refused("not_found"), _refused("conflict", reason="moving")):
        with pytest.raises(PlatformError) as error:
            _state(Retried(other), retry=True)
        assert error.value is other
    for answer in (
        {"topic_id": TOPIC, "move": None},
        {"topic_id": uuid7(), "move": _move()},
        {"topic_id": TOPIC, "move": _move(attempts=6)},
    ):
        with pytest.raises(PlatformError) as error:
            _state(Retried(answer), retry=True)
        assert error.value.fields.get("reason") == "response_invalid"
    # a retry answered right, then a read of the wait that does not fit
    hub = Retried({"topic_id": TOPIC, "move": _move()}, {"topic_id": TOPIC, "move": _move(attempts=6)})
    clock = Clock()
    with pytest.raises(PlatformError) as error:
        _state(hub, retry=True, wait=60, clock=clock, sleep=clock.sleep)
    assert error.value.fields.get("reason") == "response_invalid"


def test_the_commands_are_of_work_management() -> None:
    """Run through their commands: the hub is asked first whether the feature is on, and a hub that has it off ends
    the command before the route is asked."""

    class Args:
        org, topic, wait = ORG, TOPIC, 0

    class Tree:
        def __init__(self) -> None:
            self.found: dict[str, Any] = {}
            self.arguments: list[str] = []

        def group(self, name: str, _help: str) -> str:
            return name

        def command(self, group: str, name: str, work: Any, *_args: Any, **options: Any) -> Any:
            self.found[f"{group} {name}"] = (work, options.get("writes", False))
            return self

        def add_argument(self, name: str, **_options: Any) -> None:
            self.arguments.append(name)

    tree = Tree()
    topicmove.register(tree)  # type: ignore[arg-type]
    work, writes = tree.found["topic move"]
    retry, retry_writes = tree.found["topic move-retry"]
    assert (writes, retry_writes) == (False, True)
    assert tree.arguments == ["--org", "--topic", "--wait"] * 2
    hub = Hub({"topic_id": TOPIC, "move": None})
    assert work(hub, Args(), None)["move"] is None
    assert hub.asked == ["GET /v1/config", f"GET {PATH}"]
    hub = Retried({"topic_id": TOPIC, "move": _move(state="done", pending=0)})
    assert retry(hub, Args(), None)["retried"] is True
    assert hub.asked == ["GET /v1/config", f"POST {PATH}/retry"]

    class Off(Hub):
        def call(self, method: str, path: str, body: Any = None) -> Json:
            self.asked.append(f"{method} {path}")
            return {"features": {"work_management": False}}

    for each in (work, retry):
        off = Off()
        with pytest.raises(PlatformError) as error:
            each(off, Args(), None)
        assert error.value.fields.get("reason") == "work_management_off"
        assert off.asked == ["GET /v1/config"]
