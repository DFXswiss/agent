"""The agent tool's commands of watchers, mentions and notification preferences (ADR-906 section 9, work package
WM-16a) against the hub double: what each sends, the refusals it gives a reason, and that an answer of the hub which
does not fit is refused instead of shown. The commands against the real hub: `realhub/test_watchers_realhub.py`."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest

from agent_platform import watchers
from agent_platform.account import Account
from agent_platform.errors import NEXT_FOR_REASON, PlatformError
from agent_platform.state import Home
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .hubfake import HubFake, Json, Request, User

TASK, BOB, CAROL, EVENT, ORG, WG = uuid7(), uuid7(), uuid7(), uuid7(), uuid7(), uuid7()
REASONS = ("watcher_limit", "watcher_not_reader", "mention_event", "mention_arguments", "preference_unknown")


class Double:
    """The five routes of the feature on the hub double: each answers what the test set, and records its body; the
    task's row names its organization, the origin of its link (`agent_platform.weblinks.of_task`)."""

    def __init__(self, hub: HubFake) -> None:
        self.answers: dict[str, tuple[int, Json]] = {}
        self.bodies: list[tuple[str, str, Any]] = []
        self.url = f"{hub.origin}/o/{ORG}/t/{TASK}"
        row = {"task_id": TASK, "wg_id": WG, "org_id": ORG}
        hub.hooks[("GET", f"/v1/tasks/{TASK}")] = lambda body, request: (200, {"task": row})
        for method, tail in (
            ("PUT", "watch"),
            ("DELETE", "watch"),
            ("GET", "watchers"),
            ("POST", "watchers"),
            ("POST", "mentions"),
        ):
            hub.add_route(method, rf"/v1/tasks/{TASK}/{tail}", self.handler(f"{method} {tail}"))

    def handler(self, name: str) -> Any:
        def handle(request: Request, body: Any) -> tuple[int, Json]:
            self.bodies.append((name, "&".join(f"{k}={v}" for k, v in sorted(request.query.items())), body))
            return self.answers[name]

        return handle


@pytest.fixture
def paired(tool: Tool, hub: HubFake, account: User) -> Iterator[Account]:
    found = Account.open(Home.from_env(tool.env))
    try:
        yield found
    finally:
        found.close()


@pytest.fixture
def double(hub: HubFake) -> Double:
    return Double(hub)


def refusal(error: pytest.ExceptionInfo[PlatformError]) -> tuple[str, Any]:
    return error.value.code, error.value.fields.get("reason")


class _Recorder:
    """A stand-in of the command tree that records whether each command is registered as writing."""

    def __init__(self) -> None:
        self.writes: dict[str, bool] = {}

    def group(self, name: str, _help: str) -> str:
        return name

    def command(self, group: str, name: str, *_args: Any, writes: bool = False, **_options: Any) -> Any:
        self.writes[f"{group} {name}"] = writes
        return self

    def add_argument(self, *_args: Any, **_options: Any) -> None:
        return None


def test_every_command_that_can_write_runs_as_a_writing_command() -> None:
    """`task watchers --add` and `notifications settings --set` write like the other three: each runs inside the
    tree's `around` (`commands.Tree.command`, `writes=True`)."""
    recorder = _Recorder()
    watchers.register(recorder)  # type: ignore[arg-type]
    assert recorder.writes == {
        "task watch": True,
        "task unwatch": True,
        "task watchers": True,
        "task mention": True,
        "notifications settings": True,
    }


def test_every_reason_has_its_next_step() -> None:
    codes = {"watcher_limit": "hub_refused"}
    for reason in REASONS:
        assert NEXT_FOR_REASON[(codes.get(reason, "invalid_argument"), reason)]


def test_watch_and_unwatch(paired: Account, double: Double) -> None:
    double.answers["PUT watch"] = (200, {"task_id": TASK, "watching": True})
    double.answers["DELETE watch"] = (200, {"task_id": TASK, "watching": False})
    assert watchers.watch(paired, TASK, True) == {"task_id": TASK, "url": double.url, "watching": True}
    assert watchers.watch(paired, TASK, False) == {"task_id": TASK, "url": double.url, "watching": False}
    assert [(name, body) for name, _query, body in double.bodies] == [("PUT watch", {}), ("DELETE watch", None)]
    # an answer that does not say what was asked is refused, not shown
    for answer in ({"task_id": TASK, "watching": False}, {"task_id": BOB, "watching": True}, {"task_id": TASK}):
        double.answers["PUT watch"] = (200, answer)
        with pytest.raises(PlatformError) as error:
            watchers.watch(paired, TASK, True)
        assert refusal(error) == ("hub_refused", "response_invalid")
    with pytest.raises(PlatformError) as error:
        watchers.watch(paired, "no-task", True)
    assert error.value.code == "invalid_argument"
    # the link is read before the change: a task the hub does not name changes nothing
    sent = len(double.bodies)
    with pytest.raises(PlatformError) as error:
        watchers.watch(paired, uuid7(), True)
    assert (error.value.fields.get("hub_error"), len(double.bodies)) == ("not_found", sent)


def test_the_bound_of_a_tasks_watchers_has_its_reason(paired: Account, double: Double) -> None:
    quota = {"quota": {"scope": "task", "limit": 200, "used": 200}}
    double.answers["PUT watch"] = (413, {"error": "quota_exceeded", "detail": quota})
    double.answers["POST watchers"] = (413, {"error": "quota_exceeded", "detail": quota})
    with pytest.raises(PlatformError) as own:
        watchers.watch(paired, TASK, True)
    with pytest.raises(PlatformError) as other:
        watchers.add_watcher(paired, TASK, BOB)
    for error in (own, other):
        assert refusal(error) == ("hub_refused", "watcher_limit")
        assert error.value.fields["hub_error"] == "quota_exceeded"
    # another quota, and another refusal, stay what the hub said
    for answer in (
        (413, {"error": "quota_exceeded", "detail": {"quota": {"scope": "org", "limit": 1, "used": 1}}}),
        (413, {"error": "quota_exceeded"}),
        (403, {"error": "forbidden"}),
    ):
        double.answers["PUT watch"] = answer
        with pytest.raises(PlatformError) as error:
            watchers.watch(paired, TASK, True)
        assert refusal(error) == ("hub_refused", None)
        assert error.value.fields["hub_error"] == answer[1]["error"]


def test_the_list_is_the_hubs_page(paired: Account, double: Double) -> None:
    rows = [{"user_id": BOB, "since": "2026-12-11T10:00:00.000Z", "source": "manual", "more": 1}]
    double.answers["GET watchers"] = (200, {"watchers": rows, "next_before": "c1", "total": 7})
    listed = watchers.watchers(paired, TASK)
    assert listed == {
        "task_id": TASK,
        "url": double.url,
        "watchers": [{"user_id": BOB, "since": "2026-12-11T10:00:00.000Z", "source": "manual"}],
        "total": 7,
        "next_before": "c1",
    }
    watchers.watchers(paired, TASK, limit=10, before="c1")
    assert [query for _name, query, _body in double.bodies] == ["", "before=c1&limit=10"]
    for answer in (
        {"watchers": rows, "next_before": None},
        {"watchers": rows, "next_before": None, "total": True},
        {"watchers": rows, "next_before": None, "total": "7"},
        {"watchers": [{"user_id": "bob"}], "next_before": None, "total": 1},
        {"watchers": "none", "next_before": None, "total": 0},
    ):
        double.answers["GET watchers"] = (200, answer)
        with pytest.raises(PlatformError) as error:
            watchers.watchers(paired, TASK)
        assert refusal(error) == ("hub_refused", "response_invalid")


def test_another_person_is_added(paired: Account, double: Double) -> None:
    double.answers["POST watchers"] = (200, {"task_id": TASK, "user_id": BOB, "watching": True})
    added = watchers.add_watcher(paired, TASK, BOB)
    assert added == {"task_id": TASK, "url": double.url, "user_id": BOB, "watching": True}
    assert double.bodies[-1] == ("POST watchers", "", {"user_id": BOB})
    double.answers["POST watchers"] = (200, {"task_id": TASK, "user_id": CAROL, "watching": True})
    with pytest.raises(PlatformError) as error:
        watchers.add_watcher(paired, TASK, BOB)
    assert refusal(error) == ("hub_refused", "response_invalid")
    double.answers["POST watchers"] = (400, {"error": "request_invalid", "detail": {"pointers": ["/user_id"]}})
    with pytest.raises(PlatformError) as error:
        watchers.add_watcher(paired, TASK, BOB)
    assert refusal(error) == ("invalid_argument", "watcher_not_reader")
    # a refusal without that pointer stays what the hub said
    for detail in ({"pointers": [""]}, {"pointers": "/user_id"}, {}):
        double.answers["POST watchers"] = (400, {"error": "request_invalid", "detail": detail})
        with pytest.raises(PlatformError) as error:
            watchers.add_watcher(paired, TASK, BOB)
        assert refusal(error) == ("hub_refused", None)
    with pytest.raises(PlatformError) as error:
        watchers.add_watcher(paired, TASK, "bob")
    assert error.value.code == "invalid_argument"


def test_the_mentions_of_a_text_written_before(paired: Account, double: Double) -> None:
    double.answers["POST mentions"] = (200, {"mentioned": [BOB], "skipped": [CAROL]})
    named = watchers.mention(paired, TASK, [BOB, CAROL, BOB], event=EVENT)
    assert named == {"task_id": TASK, "url": double.url, "event_id": EVENT, "mentioned": [BOB], "skipped": [CAROL]}
    assert double.bodies[-1] == ("POST mentions", "", {"event_id": EVENT, "user_ids": [BOB, CAROL]})
    for answer in (
        {"mentioned": [BOB], "skipped": []},
        {"mentioned": [BOB, CAROL]},
        {"mentioned": "all", "skipped": []},
        {"mentioned": [BOB], "skipped": "none"},
    ):
        double.answers["POST mentions"] = (200, answer)
        with pytest.raises(PlatformError) as error:
            watchers.mention(paired, TASK, [BOB, CAROL], event=EVENT)
        assert refusal(error) == ("hub_refused", "response_invalid")
    double.answers["POST mentions"] = (400, {"error": "request_invalid", "detail": {"pointers": ["/event_id"]}})
    with pytest.raises(PlatformError) as error:
        watchers.mention(paired, TASK, [BOB], event=EVENT)
    assert refusal(error) == ("invalid_argument", "mention_event")
    double.answers["POST mentions"] = (403, {"error": "forbidden"})
    with pytest.raises(PlatformError) as error:
        watchers.mention(paired, TASK, [BOB], event=EVENT)
    assert refusal(error) == ("hub_refused", None)
    # one to twenty people, and exactly one of the event and the text: refused before anything is sent
    sent = len(double.bodies)
    for users, options in (
        ([], {"event": EVENT}),
        ([uuid7() for _ in range(21)], {"event": EVENT}),
        ([BOB], {}),
        ([BOB], {"event": EVENT, "text": "x"}),
    ):
        with pytest.raises(PlatformError) as error:
            watchers.mention(paired, TASK, users, **options)
        assert refusal(error) == ("invalid_argument", "mention_arguments")
    for users, task, event in ((["bob"], TASK, EVENT), ([BOB], "task", EVENT), ([BOB], TASK, "event")):
        with pytest.raises(PlatformError) as error:
            watchers.mention(paired, task, users, event=event)
        assert refusal(error) == ("invalid_argument", None)
    assert len(double.bodies) == sent


def test_the_preferences_are_read_and_set_with_the_settings(hub: HubFake, paired: Account, account: User) -> None:
    stored = {"assigned": True, "changed": True, "mentioned": True, "status": True}
    account.settings = {"model_access": "subscription", "model_id": None, "locale": "de", "work_notifications": stored}
    assert watchers.preferences(paired) == {"work_notifications": stored}
    assert watchers.preferences(paired, []) == {"work_notifications": stored}
    puts: list[Json] = []

    def put(request: Request, body: Json) -> tuple[int, Json]:
        puts.append(body)
        merged = {**stored, **body["work_notifications"]}
        return 200, {**{key: body[key] for key in ("model_access", "model_id", "locale")}, "work_notifications": merged}

    hub.override("r_settings", put)
    changed = watchers.preferences(paired, ["status=off", "changed=on"])
    assert changed == {"work_notifications": {**stored, "status": False}}
    # the other settings are sent back as they are stored
    assert puts == [
        {
            "model_access": "subscription",
            "model_id": None,
            "locale": "de",
            "work_notifications": {"status": False, "changed": True},
        }
    ]
    for change in ("due=off", "status=never", "status", "=off"):
        with pytest.raises(PlatformError) as error:
            watchers.preferences(paired, [change])
        assert refusal(error) == ("invalid_argument", "preference_unknown")
    assert len(puts) == 1
    # an answer that did not take the change is refused, not shown
    for answer in (
        {"work_notifications": stored},
        {"work_notifications": "all"},
        {},
        # the change taken, another preference not a boolean
        {"work_notifications": {**stored, "status": False, "changed": "on"}},
    ):
        hub.override("r_settings", lambda request, body, answer=answer: (200, answer))
        with pytest.raises(PlatformError) as error:
            watchers.preferences(paired, ["status=off"])
        assert refusal(error) == ("hub_refused", "response_invalid")
    hub.restore("r_settings")


@pytest.mark.parametrize("settings", [{"model_access": "auto"}, None])
def test_a_hub_without_preferences_has_the_feature_off(paired: Account, account: User, settings: Any) -> None:
    """The settings of a hub that has work management off, or does not know it, carry no preferences."""
    account.settings = settings
    with pytest.raises(PlatformError) as error:
        watchers.preferences(paired)
    assert refusal(error) == ("hub_refused", "work_management_off")


@pytest.mark.parametrize("stored", [{"status": "on"}, "all", [], {"status": True, "changed": None}])
def test_preferences_of_another_shape_are_refused(paired: Account, account: User, stored: Any) -> None:
    """Preferences the settings carry in another shape are an answer that does not fit, not a hub with the feature
    off."""
    account.settings = {"model_access": "auto", "model_id": None, "locale": "en", "work_notifications": stored}
    with pytest.raises(PlatformError) as error:
        watchers.preferences(paired)
    assert refusal(error) == ("hub_refused", "response_invalid")


FUZZ_ATOMS: tuple[Any, ...] = (
    None, True, False, 0, -1, 7, 1.5, "", "x", TASK, BOB, CAROL, "2026-12-11T10:00:00.000Z", "manual", "rule", [], {},
)  # fmt: skip
FUZZ_KEYS: tuple[str, ...] = (
    *("task_id", "user_id", "watching", "watchers", "since", "source", "total", "next_before", "mentioned"),
    *("skipped", "work_notifications", "status", "changed", "model_access", "x"),
)
WATCHER = {"user_id": BOB, "since": "2026-12-11T10:00:00.000Z", "source": "manual"}
VALID: dict[str, Json] = {
    "PUT watch": {"task_id": TASK, "watching": True},
    "DELETE watch": {"task_id": TASK, "watching": False},
    "GET watchers": {"watchers": [WATCHER], "next_before": None, "total": 1},
    "POST watchers": {"task_id": TASK, "user_id": BOB, "watching": True},
    "POST mentions": {"mentioned": [BOB], "skipped": [CAROL]},
}
"""An answer of each route that fits; the fuzz changes one part of it, or draws a whole answer."""


def _fuzzed(random: Any, depth: int = 0) -> Any:
    choice = random.random()
    if depth > 3 or choice < 0.4:
        return random.choice(FUZZ_ATOMS)
    if choice < 0.6:
        return [_fuzzed(random, depth + 1) for _item in range(random.randint(0, 3))]
    return {random.choice(FUZZ_KEYS): _fuzzed(random, depth + 1) for _key in range(random.randint(0, 5))}


def test_an_answer_of_any_shape_is_taken_or_refused_as_not_fitting(
    hub: HubFake, paired: Account, account: User, double: Double
) -> None:
    """A seeded fuzz of every answer the commands read: each command answers, or ends with a refusal of the tool -
    never with another exception (which the tool would report as `internal`). What it answers has the shape it
    states."""
    import random as randomness  # noqa: PLC0415 - only this test draws

    random = randomness.Random(1612)
    shapes: tuple[tuple[str, Callable[[], dict[str, Any]]], ...] = (
        ("PUT watch", lambda: watchers.watch(paired, TASK, True)),
        ("DELETE watch", lambda: watchers.watch(paired, TASK, False)),
        ("GET watchers", lambda: watchers.watchers(paired, TASK)),
        ("POST watchers", lambda: watchers.add_watcher(paired, TASK, BOB)),
        ("POST mentions", lambda: watchers.mention(paired, TASK, [BOB, CAROL], event=EVENT)),
    )
    stored_ok = {"assigned": True, "changed": True, "mentioned": True, "status": True}
    taken, refused = 0, set()

    def answered(work: Callable[[], dict[str, Any]]) -> dict[str, Any] | None:
        try:
            return work()
        except PlatformError as error:
            refused.add(error.code)
            return None

    def drawn(valid: Json) -> Json:
        """A whole drawn answer, or the valid one with one part drawn (also inside a list of rows)."""
        if random.random() < 0.3:
            found = _fuzzed(random)
            return found if isinstance(found, dict) else {"x": found}
        key = random.choice(sorted(valid))
        if key == "watchers" and random.random() < 0.5:
            return {**valid, "watchers": [{**WATCHER, random.choice(sorted(WATCHER)): _fuzzed(random)}]}
        return {**valid, key: _fuzzed(random)}

    for _round in range(400):
        for name, command in shapes:
            double.answers[name] = (200, drawn(VALID[name]))
            found = answered(command)
            if found is None:
                continue
            taken += 1
            if name == "GET watchers":
                assert all(isinstance(row["since"], str) for row in found["watchers"]), found
                assert all(row["source"] in watchers.SOURCES for row in found["watchers"]), found
                assert all(isinstance(row["user_id"], str) for row in found["watchers"]), found
                assert found["next_before"] is None or isinstance(found["next_before"], str), found
        stored = drawn(stored_ok)
        account.settings = {"model_access": "auto", "model_id": None, "locale": "en", "work_notifications": stored}
        reply = drawn({"work_notifications": {**stored_ok, "status": False}})
        hub.override("r_settings", lambda request, body, reply=reply: (200, reply))
        for changes in (None, ["status=off"]):

            def asked(changes: list[str] | None = changes) -> dict[str, Any]:
                return watchers.preferences(paired, changes)

            shown = answered(asked)
            if shown is not None:
                taken += 1
                assert all(isinstance(value, bool) for value in shown["work_notifications"].values()), shown
    hub.restore("r_settings")
    assert refused <= {"hub_refused", "invalid_argument"}
    assert taken > 50
