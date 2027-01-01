"""U-HUB-glance-route: `GET /v1/tasks/{task}/glance` (TASK-GLANCE; `agent_hub.glance.routes`, `agent_hub.glance.read`)
against the real hub and PostgreSQL; every answer is checked against `contracts/api/task-glance.response.json` by the
test client."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.glance import read
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.glance.core import SHA_A, SHA_B, SHA_D, Core, minutes
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows


def _glance(ops: Ops, task: str, client: Any = None) -> Any:
    return (client or ops.scene.writer.browser).get(f"/v1/tasks/{task}/glance")


def _ok(ops: Ops, task: str) -> dict[str, Any]:
    response = _glance(ops, task)
    assert response.status_code == 200, response.text
    return dict(response.json()["glance"])


def _scene(ops: Ops) -> tuple[str, Core]:
    task, _session = ops.session()
    [(org,)] = ops.desk.rows("SELECT org_id FROM hub.task WHERE id = %s", task)
    return task, Core(ops.desk, str(org))


def _pull(glance: dict[str, Any], number: int) -> dict[str, Any]:
    [found] = [pull for pull in glance["pulls"] if pull["number"] == number]
    return dict(found)


def test_a_task_without_a_pull_request(ops: Ops) -> None:
    task, _core = _scene(ops)
    glance = _ok(ops, task)
    assert glance["pulls"] == []
    assert glance["pulls_total"] == 0
    assert glance["task"]["task_id"] == task
    assert glance["state"] == "working"
    attention = glance["attention"] or {"subagents_active": 0, "subagents_total": 0}
    assert glance["subagents"] == {"active": attention["subagents_active"], "total": attention["subagents_total"]}
    assert glance["model_id"] is None or isinstance(glance["model_id"], str)
    assert audit_rows(ops.desk, "read.task.glance")


def test_only_a_reader_of_the_task_sees_it(ops: Ops) -> None:
    task, _core = _scene(ops)
    assert _glance(ops, task, ops.scene.reader.browser).status_code == 200
    stranger = _glance(ops, task, ops.scene.stranger.browser)
    assert stranger.status_code == 404
    assert stranger.json()["error"] == "not_found"
    assert _glance(ops, new_id()).status_code == 404


@switched_off
def test_the_route_does_not_exist_while_the_feature_is_off(ops: Ops) -> None:
    task, _core = _scene(ops)
    response = _glance(ops, task)
    assert response.status_code == 404
    assert response.json()["error"] == "not_found"


def test_one_open_pull_request_with_its_state(ops: Ops) -> None:
    task, core = _scene(ops)
    repo = core.repo()
    core.pull(
        repo,
        7,
        draft=True,
        ci="pending",
        mergeable="conflict",
        mergeable_current=True,
        review1_count=1,
        review1_result="no_defect",
        review1_head_sha=SHA_A,
        review1_on_head=True,
        review2_count=1,
        review2_result="defects",
        review2_head_sha=SHA_A,
        review2_on_head=True,
    )
    core.link(repo, 7, task)
    glance = _ok(ops, task)
    assert glance["pulls_total"] == 1
    pull = _pull(glance, 7)
    assert pull["state"] == "draft"
    assert pull["link"] == "operation"
    assert pull["url"] == "https://github.com/dfxswiss/agent/pull/7"
    assert pull["ci"] == "pending"
    assert pull["mergeable"] == "conflict"
    assert pull["review1"]["done"] is True
    assert pull["review2"]["done"] is False
    assert pull["stages"] == []
    assert pull["reverted_by"] is None


@pytest.mark.parametrize(
    ("fields", "shown"),
    [
        ({"ci": "success", "mergeable": "clean", "mergeable_current": True}, ("open", "success", "clean", False)),
        ({"ci": "failure", "mergeable": "clean", "mergeable_current": False}, ("open", "failure", "unknown", False)),
        ({"state": "closed", "closed_at": minutes(9)}, ("closed", "none", "unknown", False)),
        (
            {"review1_count": 2, "review1_result": "no_defect", "review1_head_sha": SHA_D, "review1_on_head": False},
            ("open", "none", "unknown", False),
        ),
    ],
)
def test_the_states_of_a_pull_request(ops: Ops, fields: dict[str, Any], shown: tuple[str, str, str, bool]) -> None:
    """(state, ci, mergeable, review 1 done) of a pull request as the hub stores it."""
    task, core = _scene(ops)
    repo = core.repo()
    core.pull(repo, 3, **fields)
    core.link(repo, 3, task)
    pull = _pull(_ok(ops, task), 3)
    assert (pull["state"], pull["ci"], pull["mergeable"], pull["review1"]["done"]) == shown


def test_several_pull_requests_newest_first_by_link_and_title(ops: Ops) -> None:
    task, core = _scene(ops)
    other, _session = ops.session()
    repo, app = core.repo(), core.repo("dfxswiss/app")
    core.pull(repo, 1)
    core.link(repo, 1, task)
    core.pull(app, 2)
    core.link(app, 2, task, "adopted")
    # another task created it; this task only pushed to it
    core.pull(repo, 3)
    core.link(repo, 3, other, "created", at=1)
    core.link(repo, 3, task, "pushed", at=2)
    # this task created it, a newer row of another task does not change that
    core.pull(repo, 4)
    core.link(repo, 4, task, "created", at=1)
    core.link(repo, 4, other, "pushed", at=3)
    # a title row of this task without an operation row
    core.pull(repo, 5)
    core.link(repo, 5, task, None)
    glance = _ok(ops, task)
    assert [(p["repo"], p["number"], p["link"]) for p in glance["pulls"]] == [
        ("dfxswiss/agent", 5, "title"),
        ("dfxswiss/agent", 4, "operation"),
        ("dfxswiss/app", 2, "operation"),
        ("dfxswiss/agent", 1, "operation"),
    ]
    assert glance["pulls_total"] == 4
    assert [p["number"] for p in _ok(ops, other)["pulls"]] == [3]


def test_the_list_is_cut_at_its_limit_and_the_total_counts_every_pull_request(ops: Ops) -> None:
    """A task with more pull requests than one answer lists: the newest `read.LIMIT` of them, and how many there are."""
    task, core = _scene(ops)
    repo = core.repo()
    newest = read.LIMIT + 2
    for number in range(1, newest + 1):
        core.pull(repo, number)
        core.link(repo, number, task)
    glance = _ok(ops, task)
    assert [pull["number"] for pull in glance["pulls"]] == list(range(newest, newest - read.LIMIT, -1))
    assert glance["pulls_total"] == newest


def test_an_open_worker_next_to_a_closed_creator_has_the_pull_request(ops: Ops) -> None:
    """ADR-1137 section 6: the closed creator gives way to the newest open task with a working row."""
    creator, core = _scene(ops)
    worker, _session = ops.session()
    repo = core.repo()
    core.pull(repo, 1)
    core.link(repo, 1, creator, "created", at=0)
    core.link(repo, 1, worker, "pushed", at=1)
    ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = state_at WHERE id = %s", creator)
    assert [(p["number"], p["link"]) for p in _ok(ops, worker)["pulls"]] == [(1, "operation")]
    closed = _ok(ops, creator)
    assert (closed["pulls"], closed["pulls_total"]) == ([], 0)


def test_a_newer_read_row_does_not_take_the_pull_request(ops: Ops) -> None:
    """ADR-1137 section 6: a `read` row alone never makes a task responsible, also when it is the newest row."""
    pusher, core = _scene(ops)
    reader, _session = ops.session()
    repo = core.repo()
    core.pull(repo, 1)
    core.link(repo, 1, pusher, "pushed", at=0)
    core.link(repo, 1, reader, "read", at=1)
    assert [p["number"] for p in _ok(ops, pusher)["pulls"]] == [1]
    assert _ok(ops, reader)["pulls"] == []


def test_a_pull_request_linked_by_its_title_unless_two_tasks_share_the_prefix(ops: Ops) -> None:
    task, core = _scene(ops)
    repo = core.repo()
    core.pull(repo, 2, title=f"{task[:8]} - Shared prefix")
    assert [p["number"] for p in _ok(ops, task)["pulls"]] == [2]
    # a second task of the organization whose ID starts with the same eight hex digits
    twin = f"{task[:8]}-ffff-7fff-bfff-ffffffffffff"
    columns = [
        str(row[0])
        for row in ops.desk.rows(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'hub' AND table_name = 'task'"
            " ORDER BY ordinal_position"
        )
    ]
    # the copy takes a rank of its own (the trigger `task_rank_assign`): a copied rank breaks `task_rank_unique` of
    # migration `20261214072649_boards`
    copied = ", ".join(
        "%s" if c == "id" else "number + 100000" if c == "number" else "NULL" if c == "rank" else c for c in columns
    )
    ops.desk.execute(
        f"INSERT INTO hub.task ({', '.join(columns)}) SELECT {copied} FROM hub.task WHERE id = %s", twin, task
    )
    assert _ok(ops, task)["pulls"] == []
    assert read.title_prefix is not None


def test_a_merged_pull_request_shows_its_stages(ops: Ops) -> None:
    task, core = _scene(ops)
    repo = core.repo()
    core.pull(repo, 10, state="merged")
    core.link(repo, 10, task)
    core.pull(repo, 11, state="merged", release=True, base="staging", head="develop", **{"class": "release"})
    core.pull(repo, 12, state="open", release=True, base="main", head="staging", **{"class": "release"})
    core.stage(repo, 10, "staging", "reached", via="release_pull", release_number=11, reached_at=minutes(20))
    core.stage(repo, 10, "main", "outstanding")
    pull = _pull(_ok(ops, task), 10)
    develop, staging, main = pull["stages"]
    assert develop == {
        "branch": "develop",
        "state": "reached",
        "via": "merge",
        "at": pull["merged_at"],
        "reason": None,
        "release_pull": None,
        "checked_at": None,
    }
    assert staging["state"] == "reached"
    assert staging["via"] == "release_pull"
    assert staging["release_pull"] == {
        "number": 11,
        "url": "https://github.com/dfxswiss/agent/pull/11",
        "state": "merged",
        "merged_at": staging["release_pull"]["merged_at"],
    }
    assert main["state"] == "outstanding"
    assert main["release_pull"]["number"] == 12
    assert main["release_pull"]["state"] == "open"
    assert main["checked_at"] is not None


def test_a_change_on_production(ops: Ops) -> None:
    task, core = _scene(ops)
    repo = core.repo()
    core.pull(repo, 10, state="merged")
    core.link(repo, 10, task)
    core.stage(repo, 10, "staging", "reached")
    core.stage(repo, 10, "main", "reached")
    states = [(s["branch"], s["state"], s["via"]) for s in _pull(_ok(ops, task), 10)["stages"]]
    assert states == [
        ("develop", "reached", "merge"),
        ("staging", "reached", "ancestor"),
        ("main", "reached", "ancestor"),
    ]


def test_an_outstanding_stage_without_an_open_release(ops: Ops) -> None:
    task, core = _scene(ops)
    repo = core.repo()
    core.pull(repo, 10, state="merged")
    core.link(repo, 10, task)
    core.stage(repo, 10, "staging", "outstanding")
    core.stage(repo, 10, "main", "unknown", reason="compare_failed")
    _develop, staging, main = _pull(_ok(ops, task), 10)["stages"]
    assert staging["state"] == "outstanding"
    assert staging["release_pull"] is None
    assert (main["state"], main["reason"]) == ("unknown", "compare_failed")


@pytest.mark.parametrize(
    ("reader", "read_error", "reason"),
    [
        ("not_configured", None, "reader_not_configured"),
        ("throttled", None, "throttled"),
        ("ok", None, "not_checked"),
        ("ok", "not_installed", "not_installed"),
        ("ok", "forbidden", "forbidden"),
    ],
)
def test_an_unchecked_stage_says_why(ops: Ops, reader: str, read_error: str | None, reason: str) -> None:
    task, core = _scene(ops)
    repo = core.repo(reader=reader, read_error=read_error)
    core.pull(repo, 10, state="merged")
    core.link(repo, 10, task)
    stages = _pull(_ok(ops, task), 10)["stages"]
    assert [(s["branch"], s["state"], s["reason"]) for s in stages] == [
        ("develop", "reached", None),
        ("staging", "unknown", reason),
        ("main", "unknown", reason),
    ]


def test_a_repository_with_develop_and_main_and_one_with_main_only(ops: Ops) -> None:
    task, core = _scene(ops)
    docs, agent = core.repo("dfxswiss/docs"), core.repo()
    core.pull(docs, 1, state="merged")
    core.link(docs, 1, task)
    core.pull(agent, 2, state="merged", base="main")
    core.link(agent, 2, task)
    glance = _ok(ops, task)
    assert [s["branch"] for s in _pull(glance, 1)["stages"]] == ["develop", "main"]
    assert [s["branch"] for s in _pull(glance, 2)["stages"]] == ["main"]


def test_a_base_outside_the_flow(ops: Ops) -> None:
    task, core = _scene(ops)
    repo = core.repo()
    core.pull(repo, 10, state="merged", base="feature/parent")
    core.link(repo, 10, task)
    stages = _pull(_ok(ops, task), 10)["stages"]
    assert [(s["branch"], s["state"], s["reason"]) for s in stages] == [
        ("feature/parent", "reached", None),
        ("develop", "unknown", "base_not_listed"),
        ("staging", "unknown", "base_not_listed"),
        ("main", "unknown", "base_not_listed"),
    ]


def test_a_reverted_change_names_its_revert_unless_that_was_reverted(ops: Ops) -> None:
    task, core = _scene(ops)
    repo = core.repo()
    core.pull(repo, 10, state="merged")
    core.link(repo, 10, task)
    core.pull(repo, 20, state="merged", title='Revert "Pull 10"', head_sha=SHA_B)
    core.revert(repo, 10, 20)
    reverted = _pull(_ok(ops, task), 10)["reverted_by"]
    assert reverted == {
        "number": 20,
        "url": "https://github.com/dfxswiss/agent/pull/20",
        "merged_at": reverted["merged_at"],
    }
    core.pull(repo, 30, state="merged", title='Revert "Revert "Pull 10""')
    core.revert(repo, 20, 30)
    assert _pull(_ok(ops, task), 10)["reverted_by"] is None


def test_a_closed_task_is_done_and_a_failed_one_failed(ops: Ops) -> None:
    task, _core = _scene(ops)
    ops.desk.execute("UPDATE hub.task SET state = 'failed' WHERE id = %s", task)
    assert _ok(ops, task)["state"] == "failed"
    ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = state_at WHERE id = %s", task)
    assert _ok(ops, task)["state"] == "done"


def test_a_task_that_goes_on_by_itself_names_its_cause_and_beginning(ops: Ops) -> None:
    task, session = ops.session()
    working = _ok(ops, task)
    assert (working["state_word"], working["wait"]) == ("working", None)
    operation, _answer = ops.decide(session, "github.comment")
    ops.hub.clock.advance(1)
    ops.desk.transition(session, "idle")
    [(begun,)] = ops.desk.rows("SELECT state_at FROM hub.task WHERE id = %s", task)
    glance = _ok(ops, task)
    assert (glance["state"], glance["state_word"]) == ("waiting", "pending")
    assert glance["wait"] == {"cause": "operation", "since": format_time(begun)}
    assert glance["last_step"]["operation_id"] == operation


def test_a_waiting_question_names_its_operation(ops: Ops) -> None:
    task, session = ops.session()
    operation = ops.asked(session)
    [(params,)] = ops.desk.rows("SELECT params_event_id FROM hub.operation WHERE id = %s", operation)
    ops.desk.execute(
        "UPDATE hub.task_attention SET category = 'needs_decision', reason = 'question', ref_kind = 'operation',"
        " ref_id = %s WHERE task_id = %s",
        operation,
        task,
    )
    glance = _ok(ops, task)
    assert glance["state"] == "waiting"
    assert glance["waiting"]["operation_id"] == operation
    assert glance["waiting"]["operation_type"] == "human.question"
    assert glance["waiting"]["params_event_id"] == (None if params is None else str(params))
    assert glance["last_step"]["operation_id"] == operation
    assert glance["last_step"]["type"] == "human.question"
