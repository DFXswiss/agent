"""U-TOOL-workflows (ADR-906 section 1, work package WM-02; `agent_platform.workflows`): what the commands do with a
workflow file and with answers and refusals of the hub that the real hub does not give in the happy path - a file out
of form, a name that names no status, an answer that does not fit its request, a write whose answer was lost. The
commands against the real hub are `tests/platform/tool/realhub/test_workflows_realhub.py`."""

from __future__ import annotations

import json
import re
from pathlib import Path
from random import Random
from typing import Any

import pytest

from agent_platform import customfields, labels, queryplan, tasksearch, tickets, workflows
from agent_platform.errors import PlatformError

ORG = "01930000-0000-7000-8000-0000000000a1"
FLOW = "01930000-0000-7000-8000-0000000000b1"
OPEN, DOING, DONE, REVIEW = (f"01930000-0000-7000-8000-0000000000c{n}" for n in range(1, 5))
EDGE = "01930000-0000-7000-8000-0000000000d1"
TASK = "01930000-0000-7000-8000-0000000000e1"
TOPIC = "01930000-0000-7000-8000-0000000000f1"
RESOLUTION = "01930000-0000-7000-8000-000000000011"
SPEC: dict[str, Any] = {
    "name": "Support",
    "statuses": [
        {"name": "Open", "category": "todo", "default": True},
        {"name": "Doing", "category": "inProgress", "default": True},
        {"name": "Done", "category": "completed", "default": True},
    ],
    "transitions": [{"from": "Open", "to": "Doing"}],
}


class _Hub:
    """An account whose hub answers what the test scripted: `(method, path)` -> an answer, or an error to raise."""

    origin = "https://hub.example"
    """The address the account signs in with: the origin of the tasks' links (`agent_platform.weblinks`)."""

    def __init__(self, answers: dict[tuple[str, str], Any]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, str, Any]] = []

    def unique_name(self, _org: str) -> None:
        """No unique name: the links carry the organization's ID."""

    def call(self, method: str, path: str, body: Any = None) -> Any:
        self.calls.append((method, path, body))
        found = self.answers[method, path]
        if isinstance(found, Exception):
            raise found
        return found


def Hub(answers: dict[tuple[str, str], Any]) -> Any:
    """A scripted hub in the place of an `Account` (the commands only call it)."""
    return _Hub(answers)


@pytest.fixture
def sealed(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """No crypto: sealing answers the body, posting records it, and the opened names are those of the test."""
    posted: list[Any] = []
    monkeypatch.setattr(workflows, "seal", lambda account, org, scope, kind, body, ref: {"kind": kind, "body": body})

    def post(account: Any, event: Any) -> int:
        posted.append(event)
        return 1

    monkeypatch.setattr(workflows, "post_event", post)
    monkeypatch.setattr(workflows, "_newest", lambda account, org, kind: {})
    return posted


def _reason(error: pytest.ExceptionInfo[PlatformError]) -> tuple[str, object]:
    return error.value.code, error.value.fields.get("reason")


def _refused(reason: str | None, work: Any, *args: Any) -> PlatformError:
    with pytest.raises(PlatformError) as error:
        work(*args)
    assert error.value.fields.get("reason") == reason, error.value.fields
    return error.value


def _hub_error(code: str | None = "conflict", **detail: Any) -> PlatformError:
    error = PlatformError("hub_refused", hub_error=code, status=409) if code else PlatformError("hub_unreachable")
    error.detail = detail
    return error


# ------------------------------------------------------------------------------------------------- the workflow file


def test_a_name_is_one_line_of_at_most_sixty_characters() -> None:
    assert workflows.checked_name("  In review ") == "In review"
    assert workflows.checked_name("N" * 60) == "N" * 60
    for bad in ("", "   ", "N" * 61, "two\nlines", 5, None):
        _refused("name_invalid", workflows.checked_name, bad)
    _refused("status_name_invalid", workflows.checked_name, "", "status_name_invalid")


def test_the_file_is_a_json_object(tmp_path: Path) -> None:
    good = tmp_path / "workflow.json"
    good.write_text(json.dumps(SPEC), encoding="utf-8")
    assert workflows.read_spec(str(good)) == SPEC
    missing = _refused("file_unreadable", workflows.read_spec, str(tmp_path / "missing.json"))
    # the refusal names the file, which the next step of `file_unreadable` speaks of
    assert missing.fields["file"] == str(tmp_path / "missing.json")
    for name, content in (("text.json", b"{name"), ("list.json", b"[]")):
        (tmp_path / name).write_bytes(content)
        _refused("file_invalid", workflows.read_spec, str(tmp_path / name))
    (tmp_path / "binary.json").write_bytes(b"\xff\xfe")
    _refused("file_unreadable", workflows.read_spec, str(tmp_path / "binary.json"))
    (tmp_path / "large.json").write_bytes(b" " * (workflows.FILE_MAX + 1))
    _refused("file_invalid", workflows.read_spec, str(tmp_path / "large.json"))


def test_a_new_workflow_draws_its_ids_and_names_statuses_by_name() -> None:
    spec = {
        **SPEC,
        "statuses": [*SPEC["statuses"], {"name": "In review", "category": "inProgress", "id": REVIEW}],
        "transitions": [
            {"from": None, "to": "in REVIEW", "name": " Review ", "conditions": ["assignee_required"], "id": EDGE},
            {"from": REVIEW, "to": "Done"},
        ],
    }
    body, profile = workflows.plan(spec, None, None)
    ids = [row["status_id"] for row in body["statuses"]]
    assert (body["expected_version"], ids[3], len(set(ids))) == (0, REVIEW, 4)
    assert [row.get("category_default", False) for row in body["statuses"]] == [True, True, True, False]
    assert body["transitions"][0] == {
        "transition_id": EDGE,
        "from_status_id": None,
        "to_status_id": REVIEW,
        "conditions": ["assignee_required"],
    }
    assert (body["transitions"][1]["from_status_id"], body["transitions"][1]["to_status_id"]) == (REVIEW, ids[2])
    assert profile == {
        "name": "Support",
        "statuses": dict(zip(ids, ["Open", "Doing", "Done", "In review"], strict=True)),
        "transitions": {EDGE: "Review"},
    }


def test_the_next_version_finds_what_is_stored() -> None:
    stored = {
        "version": 3,
        "transitions": [
            {"transition_id": EDGE, "from_status_id": OPEN, "to_status_id": DOING, "archived_at": None},
            {"transition_id": RESOLUTION, "from_status_id": DOING, "to_status_id": DONE, "archived_at": "2026"},
            "junk",
        ],
    }
    names = {"name": "Support", "statuses": {OPEN: "Open", DOING: "Doing", DONE: "Done", REVIEW: 5}}
    spec = {
        "name": "Support desk",
        "statuses": [
            *SPEC["statuses"],
            {"name": "Parked", "category": "todo", "archived": True, "move_to": "open"},
        ],
        "transitions": [{"from": "Open", "to": "Doing"}, {"from": "Doing", "to": "Done", "archived": True}],
    }
    body, profile = workflows.plan(spec, stored, names)
    assert body["expected_version"] == 3
    assert [row["status_id"] for row in body["statuses"]][:3] == [OPEN, DOING, DONE]
    parked = body["statuses"][3]
    assert (parked["archived"], parked["move_to"]) == (True, OPEN)
    # the stored live transition of the two ends is found; an archived one is not taken for a new one of its ends
    assert body["transitions"][0]["transition_id"] == EDGE
    assert body["transitions"][1]["transition_id"] not in (EDGE, RESOLUTION)
    assert body["transitions"][1]["archived"] is True
    assert (profile["name"], profile["transitions"]) == ("Support desk", {})


@pytest.mark.parametrize(
    ("spec", "reason"),
    [
        ({**SPEC, "color": "red"}, "file_invalid"),
        ({**SPEC, "statuses": {}}, "file_invalid"),
        ({**SPEC, "statuses": ["Open"]}, "file_invalid"),
        ({**SPEC, "statuses": [{"name": "Open", "category": "todo", "colour": "red"}]}, "file_invalid"),
        ({**SPEC, "statuses": [{"name": "Open", "category": "todo", "default": "yes"}]}, "file_invalid"),
        ({**SPEC, "statuses": [{"name": "Open", "category": "todo", "id": "open"}]}, "file_invalid"),
        ({**SPEC, "statuses": [{"name": "", "category": "todo"}]}, "status_name_invalid"),
        ({**SPEC, "statuses": [*SPEC["statuses"], {"name": "OPEN", "category": "todo"}]}, "status_name_twice"),
        ({**SPEC, "statuses": [{"name": "Open", "category": "todo", "move_to": "Nowhere"}]}, "status_unknown"),
        ({**SPEC, "transitions": [{"from": "Open", "to": "Nowhere"}]}, "status_unknown"),
        ({**SPEC, "transitions": [{"from": "Nowhere", "to": "Open"}]}, "status_unknown"),
        ({**SPEC, "transitions": [{"from": "Open"}]}, "status_unknown"),
        ({**SPEC, "transitions": [{"from": "Open", "to": "Doing", "id": 7}]}, "file_invalid"),
        ({**SPEC, "transitions": [{"from": "Open", "to": "Doing", "conditions": "assignee_required"}]}, "file_invalid"),
        ({**SPEC, "transitions": [{"from": "Open", "to": "Doing", "conditions": [1]}]}, "file_invalid"),
        ({**SPEC, "transitions": [{"from": "Open", "to": "Doing", "archived": 1}]}, "file_invalid"),
        ({**SPEC, "transitions": [{"from": "Open", "to": "Doing", "name": "\n"}]}, "transition_name_invalid"),
        ({**SPEC, "name": ""}, "name_invalid"),
        ({"statuses": SPEC["statuses"]}, "name_invalid"),
    ],
)
def test_a_file_out_of_form_is_refused_before_anything_is_written(spec: dict[str, Any], reason: str) -> None:
    _refused(reason, workflows.plan, spec, None, None)


# ------------------------------------------------------------------------------------------ answers that do not fit


def _spec_file(tmp_path: Path) -> str:
    path = tmp_path / "workflow.json"
    path.write_text(json.dumps(SPEC), encoding="utf-8")
    return str(path)


def test_a_saved_workflow_must_be_the_one_that_was_written(
    tmp_path: Path, sealed: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workflows, "uuid7", lambda: FLOW)
    path = f"/v1/orgs/{ORG}/workflows/{FLOW}"
    answers: list[dict[str, Any]] = [{}, {"workflow": []}, {"workflow": {"workflow_id": OPEN}}]
    for answer in answers:
        _refused("response_invalid", workflows.workflow_save, Hub({("PUT", path): answer}), ORG, _spec_file(tmp_path))
    assert sealed == []
    # a lost answer names the workflow, so the next run writes under the same ID; a refusal of the hub does not
    lost = _refused(None, workflows.workflow_save, Hub({("PUT", path): _hub_error(None)}), ORG, _spec_file(tmp_path))
    assert (lost.code, lost.fields["workflow_id"]) == ("hub_unreachable", FLOW)
    refused = _refused(None, workflows.workflow_save, Hub({("PUT", path): _hub_error()}), ORG, _spec_file(tmp_path))
    assert "workflow_id" not in refused.fields
    # the structure is written and the names are not: the failure names the workflow

    def fail(account: Any, event: Any) -> int:
        raise PlatformError("hub_unreachable")

    monkeypatch.setattr(workflows, "post_event", fail)
    hub = Hub({("PUT", path): {"workflow": {"workflow_id": FLOW, "version": 1}}})
    unnamed = _refused(None, workflows.workflow_save, hub, ORG, _spec_file(tmp_path))
    assert unnamed.fields["workflow_id"] == FLOW
    # a stored workflow that is not the one asked for
    get = Hub({("GET", path): {"workflow": {"workflow_id": OPEN}}})
    _refused("response_invalid", workflows.workflow_save, get, ORG, _spec_file(tmp_path), FLOW)
    _refused("response_invalid", workflows.workflow_show, Hub({("GET", path): {"workflow": None}}), ORG, FLOW)


def test_an_archive_reports_only_a_workflow_in_use_in_its_own_words(sealed: list[Any]) -> None:
    path = f"/v1/orgs/{ORG}/workflows/{FLOW}/archive"
    in_use = _refused(
        "workflow_in_use", workflows.workflow_archive, Hub({("POST", path): _hub_error(reason="in_use")}), ORG, FLOW
    )
    assert (in_use.code, in_use.fields["hub_error"], in_use.fields["status"]) == ("hub_refused", "conflict", 409)
    for other in (_hub_error(reason="archived"), _hub_error("forbidden", reason="in_use"), _hub_error(None)):
        assert _refused(None, workflows.workflow_archive, Hub({("POST", path): other}), ORG, FLOW) is other
    for answer in ({}, {"workflow": {"workflow_id": OPEN}}):
        _refused("response_invalid", workflows.workflow_archive, Hub({("POST", path): answer}), ORG, FLOW)
    restore = f"/v1/orgs/{ORG}/workflows/{FLOW}/unarchive"
    hub = Hub({("POST", restore): {"workflow": {"workflow_id": FLOW, "archived_at": None}}})
    assert workflows.workflow_archive(hub, ORG, FLOW, False)["workflow"]["name"] is None


def test_a_resolution_is_saved_whole_or_named(sealed: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workflows, "uuid7", lambda: RESOLUTION)
    path = f"/v1/orgs/{ORG}/resolutions/{RESOLUTION}"
    listing = ("GET", f"/v1/orgs/{ORG}/resolutions")
    # nothing to do: neither a name for a new one nor a change of a stored one
    for args in ((None, None, None), (None, None, 3), (None, RESOLUTION, None)):
        with pytest.raises(PlatformError) as error:
            workflows.resolution_save(Hub({}), ORG, *args)
        assert _reason(error) == ("invalid_argument", None)
    _refused("name_invalid", workflows.resolution_save, Hub({}), ORG, "\n")
    # a new one stands at the end of the list
    row = {"resolution_id": RESOLUTION, "position": 2}
    # a listed resolution without an ID of its form is an answer out of form
    for odd in ({}, {"resolution_id": "x"}, {"resolution_id": OPEN, "position": "1"}):
        _refused("response_invalid", workflows.resolution_list, Hub({listing: {"resolutions": [odd]}}), ORG)
    two = [{"resolution_id": OPEN}, {"resolution_id": DOING}]
    hub = Hub({listing: {"resolutions": two}, ("PUT", path): {"resolution": row}})
    assert workflows.resolution_save(hub, ORG, "Fixed")["resolution"] == {**row, "name": "Fixed", "names_locked": False}
    assert hub.calls[1] == ("PUT", path, {"position": 2})
    assert [event["body"] for event in sealed] == [{"name": "Fixed"}]
    # a stored one moved without a name: its name is read from the events
    monkeypatch.setattr(workflows, "_newest", lambda account, org, kind: {RESOLUTION: {"name": "Solved"}})
    moved = workflows.resolution_save(Hub({("PUT", path): {"resolution": row}}), ORG, None, RESOLUTION, 2)
    assert moved["resolution"]["name"] == "Solved"
    for answer in ({}, {"resolution": {"resolution_id": OPEN}}):
        hub = Hub({listing: {"resolutions": []}, ("PUT", path): answer})
        _refused("response_invalid", workflows.resolution_save, hub, ORG, "Fixed")
    lost = _refused(None, workflows.resolution_save, Hub({("PUT", path): _hub_error(None)}), ORG, "Fixed", None, 0)
    assert lost.fields["resolution_id"] == RESOLUTION
    refused = _refused(None, workflows.resolution_save, Hub({("PUT", path): _hub_error()}), ORG, "Fixed", None, 0)
    assert "resolution_id" not in refused.fields

    def fail(account: Any, event: Any) -> int:
        raise PlatformError("hub_unreachable")

    monkeypatch.setattr(workflows, "post_event", fail)
    unnamed = _refused(
        None, workflows.resolution_save, Hub({("PUT", path): {"resolution": row}}), ORG, "Fixed", None, 0
    )
    assert unnamed.fields["resolution_id"] == RESOLUTION
    for answer in ({}, {"resolution": {"resolution_id": OPEN}}):
        hub = Hub({("POST", f"{path}/archive"): answer})
        _refused("response_invalid", workflows.resolution_archive, hub, ORG, RESOLUTION)


def test_the_topics_are_read_page_by_page(sealed: list[Any]) -> None:
    def topic(index: int) -> dict[str, Any]:
        return {"topic_id": f"01930000-0000-7000-8000-{index:012x}", "workflow_id": FLOW}

    first = [topic(index) for index in range(300, 100, -1)]
    last = [topic(100)]
    base = f"/v1/orgs/{ORG}/topics/work"
    hub = Hub(
        {
            ("GET", f"{base}?workflow={FLOW}&limit=200"): {"topics": first, "total": 201},
            ("GET", f"{base}?workflow={FLOW}&before={first[-1]['topic_id']}&limit=200"): {"topics": last, "total": 201},
        }
    )
    found = workflows.topic_work(hub, ORG, None, FLOW)
    assert (len(found["topics"]), found["topics"][-1], found["total"]) == (201, last[0], 201)
    # a full page whose last row names no topic of this hub's form ends the reading instead of asking for the same
    # page again; a row that names no topic at all is an answer out of form
    v4 = {"topic_id": "01930000-0000-4000-8000-000000000001", "workflow_id": None}
    odd = Hub({("GET", f"{base}?limit=200"): {"topics": [*first[:199], v4], "total": 500}})
    assert len(workflows.topic_work(odd, ORG)["topics"]) == 200
    broken = Hub({("GET", f"{base}?limit=200"): {"topics": [*first[:199], {"topic_id": "x"}], "total": 500}})
    _refused("response_invalid", workflows.topic_work, broken, ORG)
    untotalled = Hub({("GET", f"{base}?limit=200"): {"topics": [], "total": "500"}})
    _refused("response_invalid", workflows.topic_work, untotalled, ORG)
    one = f"/v1/orgs/{ORG}/topics/{TOPIC}/work"
    for answer in ({}, {"topic": {"topic_id": OPEN}}):
        _refused("response_invalid", workflows.topic_work, Hub({("GET", one): answer}), ORG, TOPIC)
    _refused("response_invalid", workflows.topic_work, Hub({("GET", f"{base}?limit=200"): {"topics": {}}}), ORG)


def test_a_status_is_named_by_its_id_or_by_one_name() -> None:
    names = {OPEN: "Open", DOING: "Doing", DONE: "doing"}
    assert workflows._status_ref(REVIEW, names, "status_unknown") == REVIEW
    assert workflows._status_ref(" open ", names, "status_unknown") == OPEN
    for bad in ("Doing", "Nowhere", ""):
        _refused("status_unknown", workflows._status_ref, bad, names, "status_unknown")


def test_a_refused_move_keeps_what_the_hub_said() -> None:
    blocked = workflows.refused_move(_hub_error(reason="condition", conditions=["assignee_required", 5]))
    assert (blocked.code, blocked.fields) == (
        "hub_refused",
        {"hub_error": "conflict", "status": 409, "reason": "condition_failed", "conditions": ["assignee_required"]},
    )
    none = workflows.refused_move(_hub_error(reason="transition"))
    assert none.fields == {"hub_error": "conflict", "status": 409, "reason": "transition_not_allowed"}
    for other in (_hub_error(reason="archived"), _hub_error("forbidden", reason="transition"), _hub_error(None)):
        assert workflows.refused_move(other) is other


def test_the_moves_and_the_moved_task_must_be_the_tasks(sealed: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workflows, "task_row", lambda account, task: {"task_id": task, "wg_id": TOPIC})
    monkeypatch.setattr(workflows, "find_org", lambda account, wg: ORG)
    moves = ("GET", f"/v1/tasks/{TASK}/transitions")
    put = ("PUT", f"/v1/tasks/{TASK}/fields")
    _refused("response_invalid", workflows.task_transitions, Hub({moves: {"task_id": OPEN}}), TASK)
    built_in: dict[str, Any] = {"task_id": TASK, "workflow_id": None, "status_id": None, "transitions": []}
    for answer in ({}, {"task": {"task_id": OPEN}}):
        _refused("response_invalid", workflows.task_move, Hub({moves: built_in, put: answer}), TASK, REVIEW)
    other = _hub_error("forbidden")
    assert _refused(None, workflows.task_move, Hub({moves: built_in, put: other}), TASK, REVIEW) is other
    hub = Hub({moves: built_in, put: {"task": {"task_id": TASK, "status": "inProgress", "status_id": REVIEW}}})
    moved = workflows.task_move(hub, TASK, REVIEW, RESOLUTION)
    assert hub.calls[-1] == ("PUT", f"/v1/tasks/{TASK}/fields", {"status_id": REVIEW, "resolution_id": RESOLUTION})
    assert (moved["status_id"], moved["status_name"], moved["resolution_id"]) == (REVIEW, None, None)
    # the moved task and the task of its moves with the link of its page (`agent_platform.weblinks`)
    url = f"https://hub.example/o/{ORG}/t/{TASK}"
    assert list(moved)[:2] == ["task_id", "url"]
    assert moved["url"] == url
    assert workflows.task_transitions(Hub({moves: built_in}), TASK)["url"] == url


class _Keys:
    def keys(self, org: str) -> str:
        return "ring"


def _events(monkeypatch: pytest.MonkeyPatch, opened: list[Any]) -> None:
    """The scope's events of a kind, already opened: `None` for one that does not verify."""
    monkeypatch.setattr(workflows, "scope_events", lambda account, org, query: list(range(len(opened))))
    monkeypatch.setattr(workflows, "open_item", lambda account, org, scope, item, ring: opened[item])


def test_only_a_verified_body_of_the_contract_names_something(monkeypatch: pytest.MonkeyPatch) -> None:
    """A profile that does not verify or does not fit the contract of its kind is no profile; the newest that does
    wins, and a locked newest one locks the names - an older readable one is no answer for it."""
    flow = {"name": "Support", "statuses": {OPEN: "Open"}}
    bad_bodies: list[Any] = [
        "Support",
        {"statuses": {}},
        {"name": "Support"},
        {"name": "", "statuses": {}},
        {"name": "a\nb", "statuses": {}},
        {"name": "x" * 61, "statuses": {}},
        {"name": 5, "statuses": {}},
        {**flow, "color": "red"},
        {**flow, "statuses": []},
        {**flow, "statuses": {"open": "Open"}},
        {**flow, "statuses": {OPEN: ""}},
        {**flow, "statuses": {f"01930000-0000-7000-8000-{index:012x}": "S" for index in range(101)}},
        {**flow, "transitions": {EDGE: 5}},
    ]
    opened: list[Any] = [
        None,
        {"ref": FLOW, "body": {**flow, "name": "Old"}},
        {"ref": FLOW, "body": flow},
        *({"ref": FLOW, "body": body} for body in bad_bodies),
        {"ref": DONE, "body": {"name": "Done", "statuses": {}}},
        {"ref": DONE, "locked": True},
        {"ref": REVIEW, "locked": True},
        {"ref": REVIEW, "body": {"name": "Review", "statuses": {}, "transitions": {EDGE: "Go"}}},
    ]
    _events(monkeypatch, opened)
    found = workflows._newest(_Keys(), ORG, workflows.WORKFLOW_KIND)  # type: ignore[arg-type]
    assert found == {FLOW: flow, DONE: None, REVIEW: {"name": "Review", "statuses": {}, "transitions": {EDGE: "Go"}}}
    _events(monkeypatch, [{"ref": RESOLUTION, "body": {"name": "Fixed"}}, {"ref": OPEN, "body": {"name": "x", "y": 1}}])
    assert workflows._newest(_Keys(), ORG, workflows.RESOLUTION_KIND) == {RESOLUTION: {"name": "Fixed"}}  # type: ignore[arg-type]


def test_names_that_cannot_be_opened_are_locked_never_empty(
    sealed: list[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-906 section 6: a workflow or a resolution whose newest profile is locked says so (`names_locked`), its
    names are unknown, and the next version of such a workflow is not written over them."""
    newest: dict[str, Any] = {FLOW: None, RESOLUTION: None}
    monkeypatch.setattr(workflows, "_newest", lambda account, org, kind: newest)
    open_row = {"status_id": OPEN, "category": "todo", "category_default": True, "archived_at": None}
    stored = {"workflow_id": FLOW, "version": 2, "statuses": [open_row], "transitions": []}
    path = f"/v1/orgs/{ORG}/workflows/{FLOW}"
    shown = workflows.workflow_show(Hub({("GET", path): {"workflow": stored}}), ORG, FLOW)["workflow"]
    assert (shown["name"], shown["names_locked"], shown["statuses"][0]["name"]) == (None, True, None)
    listed = workflows.workflow_list(Hub({("GET", f"/v1/orgs/{ORG}/workflows"): {"workflows": [stored]}}), ORG)
    assert listed["workflows"][0]["names_locked"] is True
    _refused(
        "names_locked",
        workflows.workflow_save,
        Hub({("GET", path): {"workflow": stored}}),
        ORG,
        _spec_file(tmp_path),
        FLOW,
    )
    assert sealed == []
    rows = {"resolutions": [{"resolution_id": RESOLUTION}, {"resolution_id": OPEN}]}
    resolutions = workflows.resolution_list(Hub({("GET", f"/v1/orgs/{ORG}/resolutions"): rows}), ORG)["resolutions"]
    assert [(row["name"], row["names_locked"]) for row in resolutions] == [(None, True), (None, False)]
    assert workflows.resolution_names(Hub({}), ORG) == {}
    # the moves of a task in a workflow with locked names
    monkeypatch.setattr(workflows, "task_row", lambda account, task: {"task_id": task, "wg_id": TOPIC})
    monkeypatch.setattr(workflows, "find_org", lambda account, wg: ORG)
    moves = {"task_id": TASK, "workflow_id": FLOW, "status_id": OPEN, "transitions": [{"to_status_id": DOING}]}
    answer = workflows.task_transitions(Hub({("GET", f"/v1/tasks/{TASK}/transitions"): moves}), TASK)
    assert (answer["status_name"], answer["names_locked"], answer["transitions"][0]["name"]) == (None, True, None)


def test_the_names_a_query_resolves(monkeypatch: pytest.MonkeyPatch) -> None:
    """`status_names`: the statuses of the live workflows that are no default status, named by their newest
    profiles; a default status and a status without a readable name name nothing. An answer of the hub that is not
    of its form - also one entry of it - ends the search with `response_invalid`. `resolution_names`: every
    readable resolution."""
    second = "01930000-0000-7000-8000-0000000000b2"
    newest: dict[str, Any] = {
        FLOW: {"name": "Support", "statuses": {OPEN: "Open", REVIEW: "In review", DONE: "Done"}},
        second: None,
        RESOLUTION: {"name": "Fixed"},
    }
    monkeypatch.setattr(workflows, "_newest", lambda account, org, kind: newest)
    listing = ("GET", f"/v1/orgs/{ORG}/workflows")

    def row(status_id: Any, default: Any, category: str = "inProgress") -> Any:
        return {"status_id": status_id, "category": category, "category_default": default, "archived_at": None}

    statuses = [row(OPEN, True, "todo"), row(REVIEW, False), row(DONE, True, "completed"), row(DOING, False)]

    def hub_with(found: list[Any]) -> Any:
        return Hub(
            {
                listing: {"workflows": [{"workflow_id": FLOW}, {"workflow_id": second}]},
                ("GET", f"/v1/orgs/{ORG}/workflows/{FLOW}"): {"workflow": {"workflow_id": FLOW, "statuses": found}},
                ("GET", f"/v1/orgs/{ORG}/workflows/{second}"): {
                    "workflow": {"workflow_id": second, "statuses": [row(EDGE, False)]}
                },
            }
        )

    assert workflows.status_names(hub_with(statuses), ORG) == {REVIEW: "In review"}
    for entry in ("junk", row(5, False), row(REVIEW, None), row(REVIEW, False, "begun")):
        _refused("response_invalid", workflows.status_names, hub_with([*statuses, entry]), ORG)
    no_statuses = Hub(
        {
            listing: {"workflows": [{"workflow_id": FLOW}]},
            ("GET", f"/v1/orgs/{ORG}/workflows/{FLOW}"): {"workflow": {"workflow_id": FLOW}},
        }
    )
    _refused("response_invalid", workflows.status_names, no_statuses, ORG)
    assert workflows.status_names(Hub({listing: {"workflows": []}}), ORG) == {}
    odd: list[dict[str, Any]] = [{"workflows": [{"workflow_id": "x"}]}, {"workflows": [{}]}]
    for answer in odd:
        _refused("response_invalid", workflows.status_names, Hub({listing: answer}), ORG)
    no_list = Hub(
        {
            listing: {"workflows": [{"workflow_id": FLOW}]},
            ("GET", f"/v1/orgs/{ORG}/workflows/{FLOW}"): {"workflow": {"workflow_id": FLOW, "statuses": {}}},
        }
    )
    _refused("response_invalid", workflows.status_names, no_list, ORG)
    assert workflows.resolution_names(Hub({}), ORG) == {RESOLUTION: "Fixed", FLOW: "Support"}


# ----------------------------------------------------------------------------------- answers of any shape of the hub


def _summary(workflow: str = FLOW) -> dict[str, Any]:
    return {"workflow_id": workflow, "version": 2, "created_by": ORG, "archived_at": None, "live_statuses": 3}


def _full(workflow: str = FLOW) -> dict[str, Any]:
    return {
        **_summary(workflow),
        "statuses": [
            {"status_id": OPEN, "category": "todo", "category_default": True, "archived_at": None},
            {"status_id": REVIEW, "category": "inProgress", "category_default": False, "archived_at": None},
        ],
        "transitions": [
            {
                "transition_id": EDGE,
                "from_status_id": None,
                "to_status_id": REVIEW,
                "conditions": [],
                "archived_at": None,
            }
        ],
    }


def _valid(method: str, path: str) -> Any:  # noqa: PLR0911 - one answer per route
    """What the hub answers to a request of the commands, by its path."""
    tail = path.split("?", 1)[0]
    ref = tail.rstrip("/").split("/")
    if re.search(r"/workflows$", tail):
        return {"workflows": [_summary()]}
    if "/workflows/" in tail:
        return {"workflow": _full(ref[ref.index("workflows") + 1])}
    if re.search(r"/resolutions$", tail):
        return {"resolutions": [{"resolution_id": RESOLUTION, "position": 0, "archived_at": None}]}
    if "/resolutions/" in tail:
        return {"resolution": {"resolution_id": ref[ref.index("resolutions") + 1], "position": 1, "archived_at": None}}
    if tail.endswith("/topics/work"):
        return {"topics": [{"topic_id": TOPIC, "workflow_id": FLOW}], "total": 1}
    if "/topics/" in tail:
        return {"topic": {"topic_id": TOPIC, "workflow_id": FLOW}}
    if tail.endswith("/transitions"):
        moves = [{"transition_id": EDGE, "to_status_id": REVIEW, "category": "inProgress", "blocked_by": []}]
        return {"task_id": TASK, "workflow_id": FLOW, "category": "todo", "status_id": OPEN, "transitions": moves}
    if tail.endswith("/fields"):
        return {"task": {"task_id": TASK, "status": "inProgress", "status_id": REVIEW, "resolution_id": None}}
    raise AssertionError((method, path))


def _shape(random: Random, depth: int = 0) -> Any:
    choice = random.randrange(8 if depth < 3 else 5)
    scalars: list[Any] = [None, True, 5, -1.5, "x", "", OPEN]
    if choice < 5:
        return random.choice(scalars)
    if choice < 7:
        return [_shape(random, depth + 1) for _ in range(random.randrange(3))]
    keys = ("workflow_id", "statuses", "transitions", "status_id", "task_id", "topic_id", "total", "x")
    return {random.choice(keys): _shape(random, depth + 1) for _ in range(random.randrange(3))}


def _mutated(random: Random, value: Any) -> Any:
    """`value` with one place at any depth replaced by a value of any shape, removed, or one key added."""
    if isinstance(value, dict) and value and random.random() < 0.8:
        found = dict(value)
        key = random.choice(sorted(found))
        action = random.randrange(3)
        if action == 0:
            del found[key]
        elif action == 1:
            found[key] = _mutated(random, found[key])
        else:
            found["extra"] = _shape(random)
        return found
    if isinstance(value, list) and value and random.random() < 0.8:
        found_list = list(value)
        index = random.randrange(len(found_list))
        found_list[index] = _mutated(random, found_list[index])
        return found_list
    return _shape(random)


class _AnyHub:
    """A hub that answers every request with its valid answer or, by chance, with that answer changed at one place."""

    origin = "https://hub.example"

    def __init__(self, random: Random) -> None:
        self.random = random

    def unique_name(self, _org: str) -> None:
        """No unique name: the links carry the organization's ID."""

    def call(self, method: str, path: str, body: Any = None) -> Any:
        valid = _valid(method, path)
        return _mutated(self.random, valid) if self.random.random() < 0.6 else valid


def test_an_answer_of_any_shape_ends_a_command_with_the_tools_own_refusal(
    sealed: list[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A seeded fuzz over every answer the commands of workflows, resolutions, topics and the status of a task read:
    each command answers its result or a refusal of the tool (`PlatformError`), never another exception."""
    monkeypatch.setattr(workflows, "task_row", lambda account, task: {"task_id": task, "wg_id": TOPIC})
    monkeypatch.setattr(workflows, "find_org", lambda account, wg: ORG)
    monkeypatch.setattr(
        workflows,
        "_newest",
        lambda account, org, kind: {FLOW: {"name": "Support", "statuses": {OPEN: "Open", REVIEW: "Review"}}},
    )
    spec = _spec_file(tmp_path)
    commands: list[tuple[Any, tuple[Any, ...]]] = [
        (workflows.workflow_list, (ORG,)),
        (workflows.workflow_show, (ORG, FLOW)),
        (workflows.workflow_save, (ORG, spec)),
        (workflows.workflow_save, (ORG, spec, FLOW)),
        (workflows.workflow_archive, (ORG, FLOW)),
        (workflows.workflow_archive, (ORG, FLOW, False)),
        (workflows.status_names, (ORG,)),
        (workflows.resolution_list, (ORG,)),
        (workflows.resolution_save, (ORG, "Fixed")),
        (workflows.resolution_save, (ORG, None, RESOLUTION, 2)),
        (workflows.resolution_archive, (ORG, RESOLUTION)),
        (workflows.topic_work, (ORG, TOPIC)),
        (workflows.topic_work, (ORG,)),
        (workflows.topic_workflow, (ORG, TOPIC, FLOW, ["Open=Review"])),
        (workflows.topic_workflow, (ORG, TOPIC, "default")),
        (workflows.task_transitions, (TASK,)),
        (workflows.task_move, (TASK, "Review")),
    ]
    random = Random(906_02)
    outcomes = {"result": 0, "refused": 0}
    monkeypatch.setattr(workflows, "uuid7", lambda: RESOLUTION)
    for _round in range(60):
        for command, args in commands:
            try:
                found = command(_AnyHub(random), *args)
            except PlatformError:
                outcomes["refused"] += 1
            else:
                assert isinstance(found, dict)
                outcomes["result"] += 1
    assert outcomes["result"] > 100, outcomes
    assert outcomes["refused"] > 100, outcomes


@pytest.mark.parametrize(
    ("command", "answer"),
    [
        ("save", {"workflow": {**_full(), "transitions": 5}}),
        ("save", {"workflow": {**_full(), "transitions": [5]}}),
        ("save", {"workflow": {**_full(), "statuses": [5]}}),
        ("show", {"workflow": {**_full(), "transitions": [5]}}),
        ("show", {"workflow": {**_full(), "statuses": [5]}}),
        ("show", {"workflow": {**_full(), "transitions": [{**_full()["transitions"][0], "conditions": 5}]}}),
        ("list", {"workflows": [{**_summary(), "statuses": [5]}]}),
    ],
)
def test_the_reviewers_answers_are_refused_as_out_of_form(
    sealed: list[Any], tmp_path: Path, command: str, answer: dict[str, Any]
) -> None:
    path = f"/v1/orgs/{ORG}/workflows/{FLOW}"
    if command == "save":
        hub = Hub({("GET", path): answer})
        _refused("response_invalid", workflows.workflow_save, hub, ORG, _spec_file(tmp_path), FLOW)
    elif command == "show":
        _refused("response_invalid", workflows.workflow_show, Hub({("GET", path): answer}), ORG, FLOW)
    else:
        _refused("response_invalid", workflows.workflow_list, Hub({("GET", f"/v1/orgs/{ORG}/workflows"): answer}), ORG)


def test_a_change_that_waits_for_earlier_moves_says_so(
    sealed: list[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workflows, "uuid7", lambda: FLOW)
    waiting = _hub_error(reason="moving")
    path = f"/v1/orgs/{ORG}/workflows/{FLOW}"
    refused = _refused(
        "moves_pending", workflows.workflow_save, Hub({("PUT", path): waiting}), ORG, _spec_file(tmp_path)
    )
    assert (refused.code, refused.fields["hub_error"]) == ("hub_refused", "conflict")
    topic_path = f"/v1/orgs/{ORG}/topics/{TOPIC}/workflow"
    _refused("moves_pending", workflows.topic_workflow, Hub({("PUT", topic_path): waiting}), ORG, TOPIC, "default")
    other = _hub_error("forbidden")
    assert _refused(None, workflows.topic_workflow, Hub({("PUT", topic_path): other}), ORG, TOPIC, "default") is other


def test_a_search_reads_the_names_of_statuses_and_resolutions_only_when_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    """`tasksearch.names_of`: the tables of statuses and resolutions are read on the first look into them, once."""
    asked: list[str] = []

    class Account:
        def names(self, org: str) -> Any:
            return type("Names", (), {"workgroups": {}})()

    def reader(table: str, found: dict[str, str]) -> Any:
        def read(account: Any, org: str) -> dict[str, str]:
            asked.append(table)
            return found

        return read

    monkeypatch.setattr(tickets, "topics", lambda account, org: {})
    monkeypatch.setattr(tickets, "person_names", lambda account, org: {})
    monkeypatch.setattr(labels, "labels", lambda account, org: {})
    monkeypatch.setattr(customfields, "definitions", lambda account, org: {})
    monkeypatch.setattr(workflows, "status_names", reader("statuses", {REVIEW: "Review"}))
    monkeypatch.setattr(workflows, "resolution_names", reader("resolutions", {}))
    names = tasksearch.names_of(Account(), ORG)  # type: ignore[arg-type]
    tables = names.tables
    # with the own types and the tasks of written keys (ADR-906 section 2, WM-03), likewise read on demand
    assert (len(tables), sorted(tables), asked) == (8, sorted(tables), [])
    assert names.id_of("statuses", "review", "workflow_status") == REVIEW
    assert names.id_of("statuses", REVIEW, "workflow_status") == REVIEW
    assert tables.get("nothing") is None
    assert asked == ["statuses"]
    with pytest.raises(queryplan.PlanError):
        names.id_of("resolutions", "Fixed", "resolution")
    assert asked == ["statuses", "resolutions"]
