"""The agent tool's commands of issue types and keys (ADR-906 section 2; work package WM-03;
`agent_platform.issuetypes`, `agent_platform.taskkeys`) against a scripted hub: the paths the real-hub tests cannot
reach - answers out of form, names that are locked or out of form, a key that names nothing among others, a type
named by its ID, a name changed alone, a locked prefix, and lists over several pages."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from agent_platform import issuetypes, taskkeys
from agent_platform.errors import PlatformError

ORG = "0193a000-0000-7000-8000-000000000001"
TOPIC = "0193a000-0000-7000-8000-000000000018"
TYPE = "0193a000-0000-7000-8000-000000000031"
TASK = "0193a000-0000-7000-8000-000000000041"
CHILD = "0193a000-0000-7000-8000-000000000042"
WG = "0193a000-0000-7000-8000-0000000000a1"


class Hub:
    """A scripted hub: path -> answer (a callable gets the body)."""

    origin = "https://hub.example"
    """The address the account signs in with: the origin of the tasks' links (`agent_platform.weblinks`)."""

    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, str, Any]] = []

    def unique_name(self, _org: str) -> None:
        """No unique name: the links carry the organization's ID."""

    def keys(self, org: str) -> object:
        return object()

    def call(self, method: str, path: str, body: Any = None) -> Any:
        self.calls.append((method, path, body))
        for prefix, answer in self.answers.items():
            if path.startswith(prefix):
                return answer(body) if isinstance(answer, Callable) else answer  # type: ignore[arg-type]
        raise AssertionError(path)


def _events(monkeypatch: pytest.MonkeyPatch, module: Any, opened: list[Any]) -> None:
    monkeypatch.setattr(module, "scope_events", lambda _account, _org, _query: list(range(len(opened))))
    monkeypatch.setattr(module, "open_item", lambda _account, _org, _scope, item, ring: opened[item])


def test_an_answer_out_of_form_is_response_invalid() -> None:
    with pytest.raises(PlatformError) as refused:
        issuetypes.type_list(Hub({"/v1/orgs/": {"types": "none"}}), ORG)  # type: ignore[arg-type]
    assert refused.value.fields.get("reason") == "response_invalid"
    with pytest.raises(PlatformError):
        issuetypes.type_list(Hub({"/v1/orgs/": ["no", "object"]}), ORG)  # type: ignore[arg-type]


def test_names_that_are_locked_or_out_of_form(monkeypatch: pytest.MonkeyPatch) -> None:
    _events(
        monkeypatch,
        issuetypes,
        [
            None,
            {"ref": TYPE, "locked": True},
            {"ref": TASK, "body": {"name": "Feature"}},
            {"ref": CHILD, "body": {"name": "two\nlines"}},
        ],
    )
    assert issuetypes._type_names(Hub({}), ORG) == {TYPE: None, TASK: "Feature"}  # type: ignore[arg-type]
    _events(monkeypatch, taskkeys, [None, {"ref": TOPIC, "locked": True}, {"ref": TASK, "body": {"key": "x"}}])
    assert taskkeys.topic_keys(Hub({}), ORG) == {TOPIC: None}  # type: ignore[arg-type]


def test_the_keys_a_query_writes_resolve_or_are_left_out(monkeypatch: pytest.MonkeyPatch) -> None:
    def resolve(_account: Any, key: str, _org: str) -> str:
        if key == "SEC-9":
            raise PlatformError("not_found", reason="key_unknown")
        if key == "SEC-8":
            raise PlatformError("hub_refused", hub_error="forbidden")
        return TASK

    monkeypatch.setattr(taskkeys, "resolve", resolve)
    assert issuetypes.task_keys(Hub({}), ORG, ["#12", "SEC-1", "SEC-9"]) == {TASK: "SEC-1"}  # type: ignore[arg-type]
    with pytest.raises(PlatformError):
        issuetypes.task_keys(Hub({}), ORG, ["SEC-8"])  # type: ignore[arg-type]


def test_a_type_by_its_id_and_a_name_changed_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    assert issuetypes._own_type(Hub({}), ORG, TYPE) == TYPE  # type: ignore[arg-type]
    posted: list[Any] = []
    monkeypatch.setattr(issuetypes, "seal", lambda *args, **kwargs: {"sealed": args[4]})
    monkeypatch.setattr(issuetypes, "post_event", lambda _account, event: posted.append(event))
    stored = {"type_id": TYPE, "level": "epic", "icon": "epic", "color": None}
    hub = Hub({f"/v1/orgs/{ORG}/issue-types": {"types": ["broken", stored]}})
    renamed = issuetypes.type_save(hub, ORG, type_id=TYPE, level=None, icon=None, color=None, name="Theme")  # type: ignore[arg-type]
    assert (renamed["type"]["name"], posted) == ("Theme", [{"sealed": {"name": "Theme"}}])
    assert [method for method, _path, _body in hub.calls] == ["GET"]
    empty: Any = Hub({"/v1/orgs/": {"types": []}})
    with pytest.raises(PlatformError) as gone:
        issuetypes.type_save(empty, ORG, type_id=TYPE, level=None, icon=None, color=None, name="X")
    assert gone.value.code == "not_found"


def test_a_level_changed_alone_keeps_the_name_and_a_prefix_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(issuetypes, "_type_names", lambda _account, _org: {TYPE: "Theme"})
    stored = {"type_id": TYPE, "level": "epic", "icon": "epic", "color": None}
    saved = {"type_id": TYPE, "level": "story", "icon": "epic", "color": None}
    hub: Any = Hub(
        {f"/v1/orgs/{ORG}/issue-types/": {"type": saved}, f"/v1/orgs/{ORG}/issue-types": {"types": [stored]}}
    )
    changed = issuetypes.type_save(hub, ORG, type_id=TYPE, level="story", icon=None, color=None, name=None)
    assert (changed["type"]["level"], changed["type"]["name"]) == ("story", "Theme")
    assert hub.calls[-1] == (
        "PUT",
        f"/v1/orgs/{ORG}/issue-types/{TYPE}",
        {"level": "story", "icon": "epic", "color": None},
    )
    monkeypatch.setattr(taskkeys, "topic_keys", lambda _account, _org: {TOPIC: {"key": "SEC", "former_keys": ["OPS"]}})
    work: Any = Hub({f"/v1/orgs/{ORG}/topics/": {"topic": {"keys": {"last": 3}}}})
    read = issuetypes.topic_key(work, ORG, TOPIC)
    assert (read["key"], read["former_keys"], read["keys"], [call[0] for call in work.calls]) == (
        "SEC",
        ["OPS"],
        {"last": 3},
        ["GET"],
    )


def test_an_offer_names_the_version_of_the_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """`topic types --offer` sends the version given, else the one the hub answers right before the write; a version
    out of form, given or answered, refuses before anything is written, and a version without `--offer` too."""
    monkeypatch.setattr(issuetypes, "_type_names", lambda _account, _org: {})
    path = f"/v1/orgs/{ORG}/topics/{TOPIC}/types"

    def hub(version: Any) -> Any:
        return Hub({path: lambda body: {"topic": {"types": [], "version": version if body is None else 5}}})

    given = hub(4)
    assert issuetypes.topic_types(given, ORG, TOPIC, "story", 4)["topic"]["version"] == 5
    assert [(method, body) for method, _path, body in given.calls] == [
        ("PUT", {"types": [{"issue_type": "story", "hidden": False}], "expected_version": 4})
    ]
    read = hub(3)
    issuetypes.topic_types(read, ORG, TOPIC, "-bug,story")
    assert [method for method, _path, _body in read.calls] == ["GET", "PUT"]
    assert read.calls[-1][2]["expected_version"] == 3
    for version in (None, False, "3", -1, 2**31):
        broken = hub(version)
        with pytest.raises(PlatformError) as refused:
            issuetypes.topic_types(broken, ORG, TOPIC, "story")
        assert refused.value.fields.get("reason") == "response_invalid"
        assert [method for method, _path, _body in broken.calls] == ["GET"]
    for offer, version, reason in (("story", -1, "expected_version"), (None, 1, "expected_version_needs_offer")):
        nothing = hub(1)
        with pytest.raises(PlatformError) as refused:
            issuetypes.topic_types(nothing, ORG, TOPIC, offer, version)
        assert (refused.value.fields.get("reason"), nothing.calls) == (reason, [])


def test_a_locked_prefix_is_not_overwritten(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(taskkeys, "topic_keys", lambda _account, _org: {TOPIC: None})
    with pytest.raises(PlatformError) as locked:
        issuetypes.topic_key(Hub({}), ORG, TOPIC, "SEC")  # type: ignore[arg-type]
    assert locked.value.fields.get("reason") == "key_locked"


def test_the_lists_are_read_page_by_page(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = iter(
        [
            {"tasks": [{"task_id": TASK, "number": 1}, "broken"], "next_before": "cursor"},
            {"tasks": [{"task_id": CHILD, "number": 2}], "next_before": None},
        ]
    )
    hub = Hub({"/v1/workgroups/": lambda _body: next(pages)})
    assert issuetypes._topic_tasks(hub, WG, TOPIC) == [TASK, CHILD]  # type: ignore[arg-type]
    assert "before=cursor" in hub.calls[1][1]
    children = iter(
        [
            {"tasks": [{"task_id": CHILD, "number": 2}, "broken"], "next_before": "cursor"},
            {"tasks": [], "next_before": None},
        ]
    )
    row = {"task_id": TASK, "number": 1, "wg_id": WG, "org_id": ORG}
    hub = Hub({"/v1/tasks/": {"task": row}, "/v1/workgroups/": lambda _body: next(children)})
    found = issuetypes.task_children(hub, TASK)  # type: ignore[arg-type]
    assert ([child["task_id"] for child in found["children"]], found["task"]["handle"]) == ([CHILD], "#1")
    assert found["progress"] is None
