"""The agent tool's sprint, backlog and planning commands (ADR-906 section 4; work package WM-07;
`agent_platform.sprints`) against a scripted hub: the paths the real-hub tests cannot reach - answers out of form,
profiles that are locked or out of form, arguments out of form, a refusal of the hub with and without a reason of its
own, a change that keeps the stored days, and lists over several pages."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from agent_hub.workplan import store
from agent_platform import boards, querydays, sprints, taskkeys
from agent_platform.errors import PlatformError

ORG = "0193a000-0000-7000-8000-000000000001"
BOARD = "0193a000-0000-7000-8000-000000000051"
SPRINT = "0193a000-0000-7000-8000-000000000071"
NEXT = "0193a000-0000-7000-8000-000000000072"
TASK = "0193a000-0000-7000-8000-000000000081"


class Hub:
    """A scripted hub: path prefix -> answer (a callable gets the body; a `PlatformError` is raised)."""

    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, str, Any]] = []

    def keys(self, org: str) -> object:
        return object()

    def call(self, method: str, path: str, body: Any = None) -> Any:
        self.calls.append((method, path, body))
        for prefix, answer in self.answers.items():
            if f"{method} {path}".startswith(prefix):
                if isinstance(answer, PlatformError):
                    raise answer
                return answer(body) if isinstance(answer, Callable) else answer  # type: ignore[arg-type]
        raise AssertionError(f"{method} {path}")


def _events(monkeypatch: pytest.MonkeyPatch, opened: list[Any]) -> list[Any]:
    """The organization's `sprint.profile` events as `open_item` answers them; the list of the profiles posted."""
    posted: list[Any] = []
    monkeypatch.setattr(sprints, "scope_events", lambda _account, _org, _query: list(range(len(opened))))
    monkeypatch.setattr(sprints, "open_item", lambda _account, _org, _scope, item, ring: opened[item])
    monkeypatch.setattr(sprints, "seal", lambda _account, _org, _scope, kind, body, ref: (kind, body, ref))
    monkeypatch.setattr(sprints, "post_event", lambda _account, event: posted.append(event))
    return posted


@pytest.fixture(autouse=True)
def _plain(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cards as the rows came, and no key lookup."""
    monkeypatch.setattr(taskkeys, "Keys", lambda _account: None)
    monkeypatch.setattr(boards, "_cards", lambda _keys, _org, rows: [dict(row) for row in rows])
    monkeypatch.setattr(querydays, "machine_zone", lambda: "Europe/Zurich")


def _sprint(**fields: Any) -> dict[str, Any]:
    return {"sprint_id": SPRINT, "board_id": BOARD, "number": 1, "state": "planned"} | fields


def _hub_refusal(code: str, status: int, **detail: object) -> PlatformError:
    error = PlatformError("hub_refused", hub_error=code, status=status)
    error.detail = dict(detail)
    return error


def _refused(work: Callable[[], Any]) -> tuple[str, Any]:
    with pytest.raises(PlatformError) as refused:
        work()
    return refused.value.code, refused.value.fields.get("reason")


def test_the_points_bound_is_the_hubs() -> None:
    assert sprints.POINTS_MAX == store.POINTS_MAX
    assert sprints.STATES == store.STATES


def test_an_answer_out_of_form_is_response_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    _events(monkeypatch, [])
    hub = Hub({"GET /v1/orgs/": ["no", "object"]})
    assert _refused(lambda: sprints.sprint_list(hub, ORG, BOARD))[1] == "response_invalid"  # type: ignore[arg-type]
    hub = Hub({"GET /v1/orgs/": {"sprint": "no object"}})
    assert _refused(lambda: sprints.sprint_show(hub, ORG, SPRINT))[1] == "response_invalid"  # type: ignore[arg-type]


def test_profiles_that_are_locked_unopened_or_out_of_form(monkeypatch: pytest.MonkeyPatch) -> None:
    _events(
        monkeypatch,
        [
            None,
            {"ref": SPRINT, "locked": True, "body": None},
            {"ref": NEXT, "body": {"name": "Sprint 2", "goal": "Ship", "colour": "red"}},
            {"ref": BOARD, "body": {"name": "Sprint 3", "goal": ""}},
            {"ref": TASK, "body": {"name": "x\ny"}},
            {"ref": ORG, "body": "no object"},
        ],
    )
    assert sprints.profiles(Hub({}), ORG) == {SPRINT: None, NEXT: None, BOARD: None, TASK: None, ORG: None}  # type: ignore[arg-type]
    _events(
        monkeypatch, [{"ref": SPRINT, "body": {"name": "Sprint 1"}}, {"ref": NEXT, "body": {"name": "B", "goal": "G"}}]
    )
    found = sprints.profiles(Hub({}), ORG)  # type: ignore[arg-type]
    assert found == {SPRINT: {"name": "Sprint 1"}, NEXT: {"name": "B", "goal": "G"}}
    assert sprints.named({"sprint_id": SPRINT}, found) == {
        "sprint_id": SPRINT,
        "name": "Sprint 1",
        "goal": None,
        "names_locked": False,
    }
    assert sprints.named({"sprint_id": TASK}, {TASK: None})["names_locked"] is True
    assert sprints.named({"sprint_id": TASK}, {})["names_locked"] is False


def test_a_list_over_several_pages_with_its_filters(monkeypatch: pytest.MonkeyPatch) -> None:
    _events(monkeypatch, [{"ref": SPRINT, "body": {"name": "One"}}])
    pages = iter(
        [
            {"sprints": [_sprint(number=2, sprint_id=NEXT)], "total": 2, "next_before": 2},
            {"sprints": [_sprint()], "total": 2, "next_before": None},
        ]
    )
    hub = Hub({"GET /v1/orgs/": lambda _body: next(pages)})
    found = sprints.sprint_list(hub, ORG, BOARD, state="planned", archived=True)  # type: ignore[arg-type]
    assert [(row["number"], row["name"]) for row in found["sprints"]] == [(2, None), (1, "One")]
    assert found["total"] == 2
    assert [path.split("?")[1] for _method, path, _body in hub.calls] == [
        "limit=200&state=planned&archived=true",
        "limit=200&state=planned&archived=true&before=2",
    ]


def test_the_lists_read_at_most_pages_max_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    _events(monkeypatch, [])
    monkeypatch.setattr(sprints, "PAGES_MAX", 2)
    hub = Hub({"GET /v1/orgs/": {"sprints": [_sprint()], "total": 9, "next_before": 5}})
    assert len(sprints.sprint_list(hub, ORG, BOARD)["sprints"]) == 2  # type: ignore[arg-type]
    assert len(hub.calls) == 2
    hub = Hub({"GET /v1/orgs/": {"tasks": [{"task_id": TASK}], "total": 9, "estimate": 9, "next_cursor": "c"}})
    assert len(sprints.board_backlog(hub, ORG, BOARD, rest=True)["tasks"]) == 2  # type: ignore[arg-type]
    assert len(hub.calls) == 2


def test_a_start_without_an_end_is_the_hubs_to_refuse(monkeypatch: pytest.MonkeyPatch) -> None:
    _events(monkeypatch, [])
    hub = Hub({"PUT /v1/orgs/": lambda body: {"sprint": _sprint(**body)}})
    sprints.sprint_save(hub, ORG, sprint=SPRINT, start="2026-12-14")  # type: ignore[arg-type]
    assert hub.calls[0][2] == {"start_date": "2026-12-14", "end_date": None}


def test_a_board_view_names_its_sprint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(boards, "profiles", lambda _account, _org: {})
    hub = Hub({"GET /v1/orgs/": {"tasks": [], "total": 0, "next_cursor": None}})
    boards.board_view(hub, ORG, BOARD, column=TASK, sprint=SPRINT)  # type: ignore[arg-type]
    assert hub.calls[0][1].endswith(f"/columns/{TASK}/cards?sprint={SPRINT}&limit=200")


def test_show_reads_the_health_on_this_machines_day(monkeypatch: pytest.MonkeyPatch) -> None:
    _events(monkeypatch, [])
    hub = Hub(
        {
            f"GET /v1/orgs/{ORG}/sprints/{SPRINT}/health": {"health": {"days": {"total": 14}}},
            f"GET /v1/orgs/{ORG}/sprints/{SPRINT}": {"sprint": _sprint()},
        }
    )
    found = sprints.sprint_show(hub, ORG, SPRINT)  # type: ignore[arg-type]
    assert (found["health"], found["tz"], found["sprint"]["names_locked"]) == (
        {"days": {"total": 14}},
        "Europe/Zurich",
        False,
    )
    assert hub.calls[1][1].endswith("/health?tz=Europe%2FZurich")


@pytest.mark.parametrize("text", ["2026-13-01", "26-12-01", "2026-1-01", "1899-12-31", "3000-01-01", "soon"])
def test_a_day_out_of_form_is_refused(text: str) -> None:
    assert _refused(lambda: sprints._day(text, "--start")) == ("invalid_argument", "day_invalid")


def test_save_needs_a_board_and_a_name_for_a_new_sprint() -> None:
    hub = Hub({})
    for fields in ({"board": BOARD}, {"name": "One"}, {}):
        assert _refused(lambda fields=fields: sprints.sprint_save(hub, ORG, **fields)) == (  # type: ignore[arg-type,misc]
            "invalid_argument",
            "sprint_needs_board_and_name",
        )
    assert hub.calls == []


def test_save_creates_a_sprint_and_seals_its_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    posted = _events(monkeypatch, [])
    hub = Hub({"PUT /v1/orgs/": lambda body: {"sprint": _sprint(**body)}})
    found = sprints.sprint_save(
        hub,  # type: ignore[arg-type]
        ORG,
        board=BOARD,
        name="Sprint 1",
        goal="Ship it",
        start="2026-12-14",
        end="2026-12-27",
    )
    ((_method, path, body),) = hub.calls
    ref = path.rsplit("/", 1)[1]
    assert body == {"board_id": BOARD, "start_date": "2026-12-14", "end_date": "2026-12-27"}
    assert posted == [("sprint.profile", {"name": "Sprint 1", "goal": "Ship it"}, ref)]
    assert found["org_id"] == ORG


def test_a_change_without_days_keeps_the_stored_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    posted = _events(monkeypatch, [{"ref": SPRINT, "body": {"name": "Sprint 1", "goal": "Old"}}])
    stored = _sprint(start_date="2026-12-14", end_date="2026-12-27")
    hub = Hub({"GET /v1/orgs/": {"sprint": stored}, "PUT /v1/orgs/": lambda body: {"sprint": stored | body}})
    sprints.sprint_save(hub, ORG, sprint=SPRINT, goal="New")  # type: ignore[arg-type]
    assert hub.calls[1][2] == {"start_date": "2026-12-14", "end_date": "2026-12-27"}
    # a goal alone keeps the stored name
    assert posted == [("sprint.profile", {"name": "Sprint 1", "goal": "New"}, SPRINT)]
    # `--start none` clears both days; no name and no goal seal nothing
    hub = Hub({"PUT /v1/orgs/": lambda body: {"sprint": stored | body}})
    sprints.sprint_save(hub, ORG, sprint=SPRINT, start="none")  # type: ignore[arg-type]
    assert hub.calls[0][2] == {"start_date": None, "end_date": None}
    assert len(posted) == 1


def test_a_name_alone_keeps_the_stored_goal(monkeypatch: pytest.MonkeyPatch) -> None:
    """The newest profile is the whole profile: a new name of a sprint with a goal seals the goal again, a sprint
    without one gets none, and a new sprint reads no profile."""
    posted = _events(monkeypatch, [{"ref": SPRINT, "body": {"name": "Sprint 1", "goal": "Ship"}}])
    stored = _sprint(start_date="2026-12-14", end_date="2026-12-27")
    hub = Hub({"PUT /v1/orgs/": lambda body: {"sprint": stored | body}})
    sprints.sprint_save(hub, ORG, sprint=SPRINT, name="Sprint One", start="none")  # type: ignore[arg-type]
    assert posted == [("sprint.profile", {"name": "Sprint One", "goal": "Ship"}, SPRINT)]
    posted = _events(monkeypatch, [{"ref": SPRINT, "body": {"name": "Sprint 1"}}])
    sprints.sprint_save(hub, ORG, sprint=SPRINT, name="Sprint One", start="none")  # type: ignore[arg-type]
    assert posted == [("sprint.profile", {"name": "Sprint One"}, SPRINT)]
    read: list[str] = []

    def profiles(_account: Any, org: str) -> dict[str, Any]:
        read.append(org)
        return {}

    monkeypatch.setattr(sprints, "profiles", profiles)
    sprints.sprint_save(hub, ORG, board=BOARD, name="Sprint 2", start="none")  # type: ignore[arg-type]
    # the only read of the profiles is the answer's own, after the seal
    assert read == [ORG]


@pytest.mark.parametrize(
    ("opened", "fields", "reason"),
    [
        ([], {"goal": "New"}, "sprint_name_required"),
        ([{"ref": SPRINT, "locked": True, "body": None}], {"goal": "New"}, "sprint_name_required"),
        ([], {"name": ""}, "sprint_name"),
        ([], {"name": "x" * 61}, "sprint_name"),
        ([], {"name": "a\nb"}, "sprint_name"),
        ([], {"name": "One", "goal": ""}, "sprint_goal"),
        ([], {"name": "One", "goal": "g" * 1001}, "sprint_goal"),
    ],
)
def test_a_profile_out_of_form_is_refused(
    monkeypatch: pytest.MonkeyPatch, opened: list[Any], fields: dict[str, str], reason: str
) -> None:
    posted = _events(monkeypatch, opened)
    hub = Hub({"PUT /v1/orgs/": {"sprint": _sprint()}})
    assert _refused(lambda: sprints.sprint_save(hub, ORG, sprint=SPRINT, start="none", **fields)) == (  # type: ignore[arg-type]
        "invalid_argument",
        reason,
    )
    assert posted == []


def test_start_complete_archive_and_unarchive(monkeypatch: pytest.MonkeyPatch) -> None:
    _events(monkeypatch, [])
    hub = Hub(
        {
            "POST /v1/orgs/": lambda body: {"sprint": _sprint(state="active"), "moved": 2, "to_backlog": 1},
        }
    )
    assert sprints.sprint_start(hub, ORG, SPRINT, start="2026-12-14", end="2026-12-27")["sprint"]["state"] == "active"  # type: ignore[arg-type]
    done = sprints.sprint_complete(hub, ORG, SPRINT, to=NEXT)  # type: ignore[arg-type]
    assert (done["moved"], done["to_backlog"]) == (2, 1)
    sprints.sprint_complete(hub, ORG, SPRINT)  # type: ignore[arg-type]
    assert sprints.sprint_archive(hub, ORG, SPRINT)["to_backlog"] == 1  # type: ignore[arg-type]
    sprints.sprint_archive(hub, ORG, SPRINT, archived=False)  # type: ignore[arg-type]
    assert [(path.rsplit("/", 1)[1], body) for _method, path, body in hub.calls] == [
        ("start", {"start_date": "2026-12-14", "end_date": "2026-12-27"}),
        ("complete", {"to_sprint_id": NEXT}),
        ("complete", {}),
        ("archive", {}),
        ("unarchive", {}),
    ]


@pytest.mark.parametrize(
    ("refusal", "expected"),
    [
        (_hub_refusal("conflict", 409, reason="sprint_active"), ("hub_refused", "sprint_active")),
        (_hub_refusal("conflict", 409, reason="sprint_tasks"), ("hub_refused", "sprint_tasks")),
        (_hub_refusal("conflict", 409, reason="board_not_scrum"), ("hub_refused", "board_not_scrum")),
        (_hub_refusal("conflict", 409, reason="state"), ("hub_refused", "sprint_state")),
        (_hub_refusal("conflict", 409, reason="closed"), ("hub_refused", "sprint_closed")),
        (_hub_refusal("conflict", 409, reason="archived"), ("hub_refused", "sprint_archived")),
        (_hub_refusal("quota_exceeded", 413, quota={"scope": "sprint"}), ("hub_refused", "sprint_full")),
        # a refusal without a reason of its own keeps its form
        (_hub_refusal("conflict", 409, reason="version"), ("hub_refused", None)),
        (_hub_refusal("conflict", 409, reason=3), ("hub_refused", None)),
        (_hub_refusal("quota_exceeded", 413, quota={"scope": "org"}), ("hub_refused", None)),
        (_hub_refusal("quota_exceeded", 413, quota="sprint"), ("hub_refused", None)),
        (_hub_refusal("not_found", 404), ("hub_refused", None)),
    ],
)
def test_the_hubs_refusals(refusal: PlatformError, expected: tuple[str, Any]) -> None:
    hub = Hub({"POST /v1/orgs/": refusal})
    assert _refused(lambda: sprints.sprint_start(hub, ORG, SPRINT, start="2026-12-14", end="2026-12-27")) == expected  # type: ignore[arg-type]


def test_a_full_sprint_names_the_hubs_bound() -> None:
    """The tool keeps no copy of the capacity: the refusal names the `limit` the hub sends, and none for an answer
    without one."""
    for quota, limit in (
        ({"scope": "sprint", "limit": 50, "used": 51}, 50),
        ({"scope": "sprint", "limit": "x"}, None),
    ):
        hub = Hub({"POST /v1/orgs/": _hub_refusal("quota_exceeded", 413, quota=quota)})
        with pytest.raises(PlatformError) as refused:
            sprints.sprint_start(hub, ORG, SPRINT, start="2026-12-14", end="2026-12-27")  # type: ignore[arg-type]
        assert refused.value.to_json()["limit"] == limit
        assert "`limit`" in str(refused.value.to_json()["next"])


@pytest.mark.parametrize(
    ("refusal", "expected"),
    [
        (_hub_refusal("conflict", 409, reason="sprint_active"), "sprint_active"),
        (_hub_refusal("conflict", 409, reason="sprint_tasks"), "sprint_tasks"),
        # a board's own conflict keeps its form: `archived` names the board there, not a sprint
        (_hub_refusal("conflict", 409, reason="archived"), None),
        (_hub_refusal("conflict", 409, reason="state"), None),
    ],
)
def test_a_board_command_names_the_sprints_reasons_of_its_route(refusal: PlatformError, expected: Any) -> None:
    hub = Hub({"POST /v1/orgs/": refusal})
    assert _refused(lambda: boards.board_archive(hub, ORG, BOARD, True)) == ("hub_refused", expected)  # type: ignore[arg-type]


def test_the_backlog_and_its_parts_page_by_page(monkeypatch: pytest.MonkeyPatch) -> None:
    _events(monkeypatch, [{"ref": SPRINT, "body": {"name": "Sprint 1"}}])
    answer = {
        "board": {"board_id": BOARD, "estimate_unit": "points"},
        "sprints": [
            {"sprint": _sprint(), "count": 1, "estimate": 3, "tasks": [{"task_id": TASK}]},
            "no object",
            {"sprint": _sprint(sprint_id=NEXT), "count": 0, "estimate": 0, "tasks": None},
        ],
        "backlog": {"count": 0, "estimate": 0, "tasks": None},
        "sprints_planned": 2,
    }
    hub = Hub({f"GET /v1/orgs/{ORG}/boards/{BOARD}/backlog": answer})
    found = sprints.board_backlog(hub, ORG, BOARD)  # type: ignore[arg-type]
    assert [(part["sprint"]["name"], part["tasks"]) for part in found["sprints"]] == [
        ("Sprint 1", [{"task_id": TASK}]),
        (None, []),
    ]
    assert (found["estimate_unit"], found["backlog"]["tasks"], found["sprints_planned"]) == ("points", [], 2)
    pages = iter(
        [
            {"tasks": [{"task_id": TASK}], "total": 2, "estimate": 5, "next_cursor": "c1"},
            {"tasks": None, "total": 2, "estimate": 5, "next_cursor": None},
        ]
    )
    hub = Hub({"GET /v1/orgs/": lambda _body: next(pages)})
    part = sprints.board_backlog(hub, ORG, f"default-{BOARD}", sprint=SPRINT)  # type: ignore[arg-type]
    assert (part["tasks"], part["total"], part["estimate"], part["sprint_id"]) == ([{"task_id": TASK}], 2, 5, SPRINT)
    assert [path.split("?")[1] for _method, path, _body in hub.calls] == [
        f"sprint={SPRINT}&limit=200",
        f"sprint={SPRINT}&limit=200&cursor=c1",
    ]
    hub = Hub({"GET /v1/orgs/": {"tasks": [], "total": 0, "estimate": None, "next_cursor": None}})
    rest = sprints.board_backlog(hub, ORG, BOARD, rest=True)  # type: ignore[arg-type]
    assert (rest["sprint_id"], hub.calls[0][1].split("?")[1]) == (None, "limit=200")


@pytest.mark.parametrize(
    ("fields", "body"),
    [
        ({"sprint": SPRINT}, {"sprint_id": SPRINT}),
        ({"backlog": True}, {"sprint_id": None}),
        ({"points": "5"}, {"points": 5}),
        ({"points": "0", "sprint": SPRINT}, {"sprint_id": SPRINT, "points": 0}),
        ({"points": "999"}, {"points": 999}),
        ({"points": " None "}, {"points": None}),
    ],
)
def test_plan_writes_the_named_fields(fields: dict[str, Any], body: dict[str, Any]) -> None:
    hub = Hub({"PUT /v1/tasks/": lambda sent: {"task": {"task_id": TASK, "org_id": ORG, **sent}}})
    found = sprints.task_plan(hub, TASK, **fields)  # type: ignore[arg-type]
    assert hub.calls == [("PUT", f"/v1/tasks/{TASK}/fields", body)]
    assert (found["sprint_id"], found["points"]) == (body.get("sprint_id"), body.get("points"))


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"sprint": SPRINT, "backlog": True}, "plan_sprint_or_backlog"),
        ({}, "plan_nothing"),
        ({"points": "1000"}, "points_out_of_range"),
        ({"points": "-1"}, "points_out_of_range"),
        ({"points": "2.5"}, "points_out_of_range"),
        ({"points": "many"}, "points_out_of_range"),
        ({"points": "²"}, "points_out_of_range"),
        ({"points": chr(0xFF15)}, "points_out_of_range"),  # a full-width five
    ],
)
def test_plan_arguments_out_of_form_are_refused(fields: dict[str, Any], reason: str) -> None:
    hub = Hub({})
    assert _refused(lambda: sprints.task_plan(hub, TASK, **fields)) == ("invalid_argument", reason)  # type: ignore[arg-type]
    assert hub.calls == []
