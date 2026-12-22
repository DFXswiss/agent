"""The agent tool's `task subtasks-follow` (ADR-906 section 2; inventory V39): the follow of a moved task's sub-tasks
as the hub answers it, the wait while it runs, and every answer of the hub that does not fit refused instead of shown.
The account
is a stand-in that answers the hub's routes (`/v1/config` with the feature, the task's follow) and the task's link is
the one `agent_platform.weblinks.of_task` gives, taken as given here."""

from __future__ import annotations

from typing import Any

import pytest

from agent_platform import follow, weblinks
from agent_platform.errors import NEXT_FOR_REASON, PlatformError
from agent_runner.crypto.ids import uuid7

TASK, TOPIC = uuid7(), uuid7()
URL = f"https://agent.test/o/org/t/{TASK}"
Json = dict[str, Any]


def _follow(**fields: Any) -> Json:
    return {
        "state": "running",
        "topic_id": TOPIC,
        "requested_at": "2026-12-22T12:00:00.000Z",
        "finished_at": None,
        "attempts": 0,
        "reason": None,
        "subtasks": 3,
        "pending": 2,
        **fields,
    }


class Hub:
    """The account of a command: the answers of the follow in turn (the last one again), the feature switched on."""

    def __init__(self, *answers: Json) -> None:
        self.answers = list(answers)
        self.asked: list[str] = []

    def call(self, method: str, path: str, body: Any = None) -> Json:
        self.asked.append(f"{method} {path}")
        if path == "/v1/config":
            return {"features": {"work_management": True}}
        assert path == f"/v1/tasks/{TASK}/follow"
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


@pytest.fixture(autouse=True)
def link(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(weblinks, "of_task", lambda account, task: {"url": URL})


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
    return follow.state(hub, TASK, **options)  # type: ignore[arg-type]


def test_the_follow_as_the_hub_answers_it() -> None:
    assert _state(Hub({"task_id": TASK, "follow": _follow()})) == {
        "task_id": TASK,
        "url": URL,
        "follow": _follow(),
        "outcome": "running",
        "timed_out": False,
    }
    never = _state(Hub({"task_id": TASK, "follow": None}))
    assert (never["follow"], never["outcome"]) == (None, None)
    failed = _follow(state="failed", reason="keys_exhausted", finished_at="2026-12-22T12:00:02.000Z")
    found = _state(Hub({"task_id": TASK, "follow": failed}))
    assert (found["follow"], found["outcome"]) == (failed, "failed")


@pytest.mark.parametrize(
    ("fields", "outcome"),
    [
        ({"state": "done", "pending": 0}, "done"),
        ({"state": "running", "pending": 0}, "running"),
        # every sub-task a failed follow left behind was written to the task's topic since: nothing is left
        ({"state": "failed", "reason": "attempts_exhausted", "pending": 0}, "done"),
        ({"state": "failed", "reason": "keys_exhausted", "pending": 1}, "failed"),
        # a follow said done while sub-tasks are without the task's topic: never shown as done
        ({"state": "done", "pending": 2}, "pending"),
    ],
)
def test_the_outcome_says_what_is_left(fields: Json, outcome: str) -> None:
    assert _state(Hub({"task_id": TASK, "follow": _follow(**fields)}))["outcome"] == outcome


def test_it_waits_while_the_follow_runs() -> None:
    done = _follow(state="done", pending=0, finished_at="2026-12-22T12:00:03.000Z")
    running = {"task_id": TASK, "follow": _follow()}
    hub = Hub(running, running, {"task_id": TASK, "follow": done})
    clock = Clock()
    found = _state(hub, wait=60, clock=clock, sleep=clock.sleep)
    assert (found["follow"], found["timed_out"], clock.slept) == (done, False, [1.0, 1.0])
    # still running when the wait ends: said so
    clock = Clock()
    found = _state(Hub(running), wait=3, clock=clock, sleep=clock.sleep)
    assert (found["follow"]["state"], found["timed_out"], clock.slept) == ("running", True, [1.0, 1.0, 1.0])
    # no wait: one read, with the process's own clock
    hub = Hub(running)
    assert _state(hub)["timed_out"] is False
    assert len(hub.asked) == 1


def test_a_wait_out_of_range_and_a_task_that_is_no_id_ask_nothing() -> None:
    hub = Hub({"task_id": TASK, "follow": None})
    for wait in (-1, follow.WAIT_MAX + 1):
        with pytest.raises(PlatformError) as error:
            _state(hub, wait=wait)
        assert (error.value.code, error.value.fields.get("reason")) == ("invalid_argument", "follow_wait")
    assert NEXT_FOR_REASON[("invalid_argument", "follow_wait")]
    with pytest.raises(PlatformError) as error:
        follow.state(hub, "no-task")  # type: ignore[arg-type]
    assert error.value.code == "invalid_argument"
    assert hub.asked == []


@pytest.mark.parametrize(
    "answer",
    [
        {"follow": None},
        {"task_id": uuid7(), "follow": None},
        {"task_id": TASK},
        {"task_id": TASK, "follow": "running"},
        {"task_id": TASK, "follow": {**_follow(), "requested_by": TOPIC}},
        {"task_id": TASK, "follow": _follow(state="paused")},
        {"task_id": TASK, "follow": _follow(reason="deadlock")},
        {"task_id": TASK, "follow": _follow(state="failed")},
        {"task_id": TASK, "follow": _follow(reason="keys_exhausted")},
        {"task_id": TASK, "follow": _follow(pending=-1)},
        {"task_id": TASK, "follow": _follow(subtasks=True)},
        {"task_id": TASK, "follow": _follow(requested_at=None)},
        {"task_id": TASK, "follow": _follow(finished_at=7)},
        {"task_id": TASK, "follow": _follow(topic_id=7)},
    ],
)
def test_an_answer_that_does_not_fit_is_refused(answer: Json) -> None:
    with pytest.raises(PlatformError) as error:
        _state(Hub(answer))
    assert (error.value.code, error.value.fields.get("reason")) == ("hub_refused", "response_invalid")


def test_the_command_is_one_of_work_management() -> None:
    """Run through its command: the hub is asked first whether the feature is on, and a hub that has it off ends the
    command before the route is asked."""

    class Args:
        task, wait = TASK, 0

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
    follow.register(tree)  # type: ignore[arg-type]
    work, writes = tree.found["task subtasks-follow"]
    assert (writes, tree.arguments) == (False, ["--task", "--wait"])
    hub = Hub({"task_id": TASK, "follow": None})
    assert work(hub, Args(), None)["follow"] is None
    assert hub.asked == ["GET /v1/config", f"GET /v1/tasks/{TASK}/follow"]

    class Off(Hub):
        def call(self, method: str, path: str, body: Any = None) -> Json:
            self.asked.append(f"{method} {path}")
            return {"features": {"work_management": False}}

    off = Off()
    with pytest.raises(PlatformError) as error:
        work(off, Args(), None)
    assert error.value.fields.get("reason") == "work_management_off"
    assert off.asked == ["GET /v1/config"]
