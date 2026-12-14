"""U-HUB-operations: the session operations of milestones (ADR-1049 section 8). The hub does the work when it accepts
the registration, from its clear fields (`milestone_query`, `milestone_link`), as the task owner; a session links only
link rows of its own task and only its own task; the types are unknown while the feature is off."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.milestones import service
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.events.support import Json
from tests.platform.hub.milestones.support import Board, tag
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id


def _register(ops: Ops, session: str, op_type: str, **fields: Any) -> tuple[Json, Json]:
    body = ops.request(session, op_type)
    body.update(fields)
    response = ops.register(body)
    assert response.status_code == 200, response.text
    return body, dict(response.json())


def _board(ops: Ops) -> Board:
    return Board(ops.scene)


def test_list_names_the_milestones_the_owner_reads_and_whether_the_task_is_in_them(ops: Ops) -> None:
    board = _board(ops)
    task, session = ops.session()
    linked = board.created(day="2026-12-01")
    other = board.created(day="2026-12-05")
    hidden_wg = board.second_wg()
    board.created(board.scene.admin, wg=hidden_wg)
    assert board.add_task(board.scene.writer, linked, task).status_code == 200
    body, answer = _register(ops, session, "milestone.list", milestone_query={})
    assert answer["state"] == "accepted"
    found = answer["milestone"]["milestones"]
    assert [(item["id"], item["linked"]) for item in found] == [(linked, True), (other, False)]
    assert set(found[0]) == {"id", "wg_id", "due_at", "target", "state", "reasons", "figures", "linked"}
    assert ops.state(body["operation_id"]) == "accepted"
    assert board.cancel(board.scene.admin, other).status_code == 200
    _, ended = _register(ops, session, "milestone.list", milestone_query={"state": "ended"})
    assert [item["id"] for item in ended["milestone"]["milestones"]] == [other]


def test_show_names_the_own_link_rows(ops: Ops) -> None:
    board = _board(ops)
    task, session = ops.session()
    milestone = board.created()
    own = board.link(task, number=1)
    foreign = board.link(number=2)
    for link in (own, foreign):
        assert board.add_pr(board.scene.writer, milestone, link).status_code == 200
        board.hub.clock.advance(1)  # listed by the time added
    item = board.item(board.scene.writer, milestone)
    hidden_task = board.task(board.second_wg())
    assert board.add_task(board.scene.admin, milestone, hidden_task).status_code == 200
    _, answer = _register(ops, session, "milestone.show", milestone_query={"milestone_id": milestone})
    shown = answer["milestone"]
    assert shown["milestone"]["id"] == milestone
    assert [(pr["task_id"], pr["state"], pr["own"]) for pr in shown["prs"]] == [
        (own.task, "open", True),
        (foreign.task, "open", False),
    ]
    assert shown["items"] == [{"id": item, "position": 1, "done": False}]
    assert shown["hidden"] == {"prs": 0, "tasks": 1}
    _, unknown = _register(ops, session, "milestone.show", milestone_query={"milestone_id": new_id()})
    assert unknown["milestone"] == {"error": "not_found"}
    # a repeated read reads again as of now and writes nothing
    body = ops.request(session, "milestone.show")
    body["milestone_query"] = {"milestone_id": milestone}
    assert ops.register(body).status_code == 200
    assert board.end_item(board.scene.writer, milestone, item).status_code == 200
    again = ops.register(body)
    assert again.status_code == 200, again.text
    assert (again.json()["replayed"], again.json()["milestone"]["items"]) == (True, [])


def _replayed(ops: Ops, body: Json) -> Json:
    again = ops.register(body)
    assert again.status_code == 200, again.text
    assert again.json()["replayed"] is True
    return dict(again.json()["milestone"])


def test_a_replay_after_a_person_unlinked_links_nothing(ops: Ops) -> None:
    board = _board(ops)
    task, session = ops.session()
    milestone = board.created(day="2027-06-01")
    body, answer = _register(ops, session, "milestone.link_task", milestone_link={"milestone_id": milestone})
    first = answer["milestone"]
    assert board.end_task(board.scene.writer, milestone, first["link_id"]).status_code == 200
    assert _replayed(ops, body) == first
    rows = board.rows("SELECT ended_at IS NOT NULL FROM hub.milestone_task WHERE task_id = %s", task)
    assert rows == [(True,)]  # the ended row only: no new live link
    assert len(board.audit("milestone.task_link")) == 1


def test_a_replay_after_the_milestone_was_cancelled_answers_the_link(ops: Ops) -> None:
    board = _board(ops)
    task, session = ops.session()
    milestone = board.created(day="2027-06-01")
    link = board.link(task)
    fields = {"milestone_link": {"milestone_id": milestone, "epoch": 1, "tag": link.tag}}
    body, answer = _register(ops, session, "milestone.link_pr", **fields)
    first = answer["milestone"]
    assert first["created"] is True
    assert board.cancel(board.scene.admin, milestone).status_code == 200
    # the work succeeded: the repetition answers it, not milestone_ended
    assert _replayed(ops, body) == first
    assert board.rows("SELECT count(*) FROM hub.milestone_pr") == [(1,)]


def test_a_replay_of_a_refused_link_answers_its_refusal_and_writes_nothing(ops: Ops) -> None:
    board = _board(ops)
    task, session = ops.session()
    milestone = board.created(day="2027-06-01")
    fields = {"milestone_link": {"milestone_id": milestone, "epoch": 1, "tag": tag(8)}}
    body, answer = _register(ops, session, "milestone.link_pr", **fields)
    assert answer["milestone"] == {"error": "params_invalid", "reason": "pr_not_linked"}
    board.link(task, number=8)  # the link row exists now: a new registration could link it, the repetition does not
    assert _replayed(ops, body) == {"error": "params_invalid", "reason": "pr_not_linked"}
    assert board.rows("SELECT count(*) FROM hub.milestone_pr") == [(0,)]


def test_link_the_own_pull_request_once(ops: Ops) -> None:
    board = _board(ops)
    task, session = ops.session()
    milestone = board.created(day="2027-06-01")
    link = board.link(task)
    fields = {"milestone_link": {"milestone_id": milestone, "epoch": 1, "tag": link.tag}}
    body, answer = _register(ops, session, "milestone.link_pr", **fields)
    found = answer["milestone"]
    assert (found["milestone_id"], found["created"], found["state"]) == (milestone, True, "open")
    row = board.rows(
        "SELECT added_by::text, session_id::text, task_id::text FROM hub.milestone_pr WHERE id = %s", found["link_id"]
    )
    assert row == [(board.scene.writer.id, session, task)]
    (audited,) = board.audit("milestone.pr_link")
    assert (audited[0], audited[1], audited[4]["session_id"]) == ("main_agent", session, session)
    # open before and after (empty, then prs_open): no transition, nobody notified
    assert board.notifications(milestone) == []
    # a repeated registration answers the first answer and writes nothing
    again = ops.register(body)
    assert again.status_code == 200, again.text
    assert again.json()["replayed"] is True
    assert again.json()["milestone"] == found
    assert len(board.audit("milestone.pr_link")) == 1
    # the same live link from a second operation
    _, second = _register(ops, session, "milestone.link_pr", **fields)
    assert second["milestone"]["created"] is False


def test_a_session_links_no_link_row_of_another_task(ops: Ops) -> None:
    board = _board(ops)
    _task, session = ops.session()
    milestone = board.created()
    other = board.link(number=7)
    fields = {"milestone_link": {"milestone_id": milestone, "epoch": 1, "tag": other.tag}}
    _, answer = _register(ops, session, "milestone.link_pr", **fields)
    assert answer["milestone"] == {"error": "params_invalid", "reason": "pr_not_linked"}
    unknown = {"milestone_link": {"milestone_id": milestone, "epoch": 1, "tag": tag(8)}}
    assert _register(ops, session, "milestone.link_pr", **unknown)[1]["milestone"]["reason"] == "pr_not_linked"
    assert board.rows("SELECT count(*) FROM hub.milestone_pr") == [(0,)]


def test_link_the_own_task_also_from_a_subagent(ops: Ops) -> None:
    board = _board(ops)
    task, session = ops.session()
    milestone = board.created(day="2027-06-01")
    child = new_id()
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, 'working', now())",
        child,
        task,
        ops.desk.org,
        ops.desk.wg,
        ops.scene.writer.id,
        ops.device.id,
        session,
    )
    ops.scene.sessions[child] = (task, ops.desk.wg)
    _, answer = _register(ops, child, "milestone.link_task", milestone_link={"milestone_id": milestone})
    assert answer["milestone"]["created"] is True
    (audited,) = board.audit("milestone.task_link")
    assert (audited[0], audited[1], audited[3]) == ("subagent", child, task)
    _, again = _register(ops, session, "milestone.link_task", milestone_link={"milestone_id": milestone})
    assert again["milestone"]["created"] is False


@pytest.mark.parametrize("case", ["ended", "other_workgroup", "unreadable", "not_contributor", "bound"])
def test_a_refused_link_writes_nothing(ops: Ops, case: str, monkeypatch: pytest.MonkeyPatch) -> None:
    board = _board(ops)
    _task, session = ops.session()
    scene = board.scene
    expected: Json
    if case == "ended":
        milestone = board.created()
        assert board.cancel(scene.admin, milestone).status_code == 200
        expected = {"error": "params_invalid", "reason": "milestone_ended"}
    elif case == "other_workgroup":
        other = board.second_wg(scene.writer)
        milestone = board.created(scene.writer, wg=other)
        expected = {"error": "params_invalid", "reason": "other_workgroup"}
    elif case == "unreadable":
        milestone = board.created(scene.admin, wg=board.second_wg())
        expected = {"error": "not_found"}
    elif case == "not_contributor":
        other = board.second_wg()
        scene.draft.add("grant", scene.admin, subject=scene.writer.id, wg=other, access="read")
        assert (
            scene.draft.post(scene.admin, scene.draft.wraps(scene.admin, "wg", other, 1, [scene.writer])).status_code
            == 200
        )
        milestone = board.created(scene.admin, wg=other)
        expected = {"error": "rights_denied"}
    else:
        monkeypatch.setattr(service, "TASKS_MAX", 0)
        milestone = board.created()
        expected = {"error": "limit_exceeded"}
    _, answer = _register(ops, session, "milestone.link_task", milestone_link={"milestone_id": milestone})
    assert answer["milestone"] == expected
    assert board.rows("SELECT count(*) FROM hub.milestone_task") == [(0,)]


@pytest.mark.parametrize(
    ("op_type", "fields"),
    [
        ("milestone.list", {}),
        ("milestone.list", {"milestone_query": {"milestone_id": "01a26af0-0000-7000-8000-000000000001"}}),
        (
            "milestone.list",
            {"milestone_query": {}, "milestone_link": {"milestone_id": "01a26af0-0000-7000-8000-000000000001"}},
        ),
        ("milestone.show", {"milestone_query": {}}),
        (
            "milestone.show",
            {"milestone_query": {"milestone_id": "01a26af0-0000-7000-8000-000000000001", "state": "open"}},
        ),
        ("milestone.link_pr", {"milestone_link": {"milestone_id": "01a26af0-0000-7000-8000-000000000001"}}),
        ("milestone.link_pr", {"milestone_query": {}}),
        (
            "milestone.link_task",
            {"milestone_link": {"milestone_id": "01a26af0-0000-7000-8000-000000000001", "epoch": 1, "tag": tag(1)}},
        ),
        ("milestone.link_task", {}),
    ],
)
def test_a_registration_without_its_clear_field_is_rejected(ops: Ops, op_type: str, fields: Json) -> None:
    _task, session = ops.session()
    body, answer = _register(ops, session, op_type, **fields)
    assert answer == {"state": "rejected", "error_code": "params_invalid"}
    assert ops.state(body["operation_id"]) == "rejected"


@switched_off
def test_the_types_are_unknown_while_the_feature_is_off(ops: Ops) -> None:
    _task, session = ops.session()
    for op_type, fields in (
        ("milestone.list", {"milestone_query": {}}),
        ("milestone.link_task", {"milestone_link": {"milestone_id": new_id()}}),
    ):
        _, answer = _register(ops, session, op_type, **fields)
        assert answer == {"state": "rejected", "error_code": "unknown_type"}
