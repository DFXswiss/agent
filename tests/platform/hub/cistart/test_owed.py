"""U-HUB-cistart (ADR-3419): a reviewed head whose light checks the CI controller never started gets its start from the
hub, and gets it again until the checks are there.

The case is DFXswiss/backend#7269 of 2026-12-27: Review 1 clean and carried to the head, no conflict, no status of the
checks, no start; the hub named the head late and ordered nothing until a person did.

Red on the old state: no job orders a start, so `hub.ci_start` stays empty in every case that expects one."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.cistart import jobs, store
from agent_hub.coordinator import light
from agent_hub.db.pool import transaction
from tests.platform.hub.cistart.support import RECORD_ROW, REVIEW_ROW, device_end, device_open
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.contexts.test_pr_watch_outcomes import context_of
from tests.platform.hub.merging.support import HEAD, pull, repo_id
from tests.platform.hub.tasks.support import audit_rows

BACKEND, AGENT = "dfxswiss/backend", "dfxswiss/agent"
NAMES = ["checks", "format"]
NUMBER = 7269
CARRIED = (
    "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run,"
    " passes, models, blockers, todos, hints, carried_from, carried_head, carried_proof) SELECT gen_random_uuid(),"
    " r.org_id, r.wg_id, r.repo_id, r.number, 'carried_review', %s, r.session_id, r.task_id, now(), r.run, r.passes,"
    " r.models, 0, 0, 0, r.id, r.head_sha, 'lists' FROM hub.pull_record r WHERE r.id = %s RETURNING id"
)
"""The copy of a clean review for a later head, as `records.store.INSERT_CARRIED` writes it."""


def _scene(checkpoints: Checkpoints, *, repo: str = BACKEND, carried: bool = False, age: int = 180) -> str:
    """Pull request `NUMBER` of `repo` open at `HEAD`, its clean Review 1 `age` seconds old, recorded for the head or
    carried to it from another one; the repository's row."""
    desk = checkpoints.outbox.desk
    pull(checkpoints, NUMBER, name=repo)
    ident = repo_id(checkpoints, name=repo)
    record = desk.rows(RECORD_ROW, "9" * 40 if carried else HEAD, 0, ident, NUMBER)[0][0]
    if carried:
        record = desk.rows(CARRIED, HEAD, record)[0][0]
    desk.execute(REVIEW_ROW, None, record, HEAD, "no_defect", 0, ident, NUMBER)
    at = checkpoints.outbox.hub.clock() - timedelta(seconds=age)
    desk.execute("UPDATE hub.core_review SET at = %s WHERE repo_id = %s AND number = %s", at, ident, NUMBER)
    _set(checkpoints, ident, review1_result="no_defect", review1_head_sha=HEAD, review1_count=1)
    return ident


def _set(checkpoints: Checkpoints, repo: str, **values: Any) -> None:
    for column, value in values.items():
        checkpoints.outbox.desk.execute(
            f"UPDATE hub.core_pull SET {column} = %s WHERE repo_id = %s AND number = %s", value, repo, NUMBER
        )


def _status(checkpoints: Checkpoints, repo: str, name: str) -> None:
    """The status `name` of the head, as GitHub's delivery brings it."""
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, github_id, read_at)"
        " SELECT gen_random_uuid(), org_id, id, %s, 'status', %s, 'pending', 5, now() FROM hub.core_repo WHERE id = %s",
        HEAD,
        name,
        repo,
    )


def _pass(checkpoints: Checkpoints, after: int = 0) -> int:
    """One pass of the job `after` seconds later."""
    checkpoints.outbox.hub.clock.advance(after)
    return jobs.sweep(context_of(checkpoints))


def _starts(checkpoints: Checkpoints) -> int:
    return int(checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.ci_start")[0][0])


@pytest.mark.parametrize("carried", [False, True], ids=["recorded", "carried"])
def test_a_reviewed_head_without_its_light_checks_gets_their_start(checkpoints: Checkpoints, carried: bool) -> None:
    """The start names the light checks, stands in the workgroup of the responsible task, is audited as the hub's own,
    and the controller takes it like a member's; the Agent API shows it without an actor."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    _scene(checkpoints, carried=carried)
    assert _pass(checkpoints) == 1
    assert desk.rows(
        "SELECT wg_id::text, repo, number, head_sha, checks, actor_id, state FROM hub.ci_start",
    ) == [(str(scene.wg), BACKEND, NUMBER, HEAD, NAMES, None, "open")]
    assert audit_rows(desk, store.AUDIT)[0][3] == {"event": "requested", "state": "open", "reason": None, "checks": 2}
    assert desk.rows("SELECT actor_kind, actor_id FROM hub.audit WHERE action = %s", store.AUDIT) == [("hub", None)]
    status, page = device_open(checkpoints)
    assert (status, [item["checks"] for item in page["starts"]]) == (200, [NAMES])
    assert device_end(checkpoints, page["starts"][0]["id"], "taken") == (200, {"state": "taken"})
    query = {"repo": BACKEND, "number": str(NUMBER)}
    checkpoints.outbox.hub.clock.advance(1)
    status, page = error(scene.reader.browser.get(f"/v1/workgroups/{scene.wg}/ci-starts", params=query))
    assert (status, page["starts"][0]["actor_id"], page["starts"][0]["state"]) == (200, None, "taken")


def test_the_start_is_ordered_again_until_the_checks_are_there(checkpoints: Checkpoints) -> None:
    """One order at a time: a start nobody takes is ordered again after it expired, a taken one that brought no status
    after `AGAIN_AFTER_S`, a refused one after an hour; the status `agent/ci` ends it."""
    repo = _scene(checkpoints)
    assert [_pass(checkpoints), _pass(checkpoints, 60), _pass(checkpoints, store.OPEN_FOR_S - 120)] == [1, 0, 0]
    assert _pass(checkpoints, 120) == 1  # expired: nobody took it
    ident = device_open(checkpoints)[1]["starts"][0]["id"]
    assert device_end(checkpoints, ident, "taken")[0] == 200
    assert [_pass(checkpoints, 60), _pass(checkpoints, jobs.AGAIN_AFTER_S)] == [0, 1]  # taken without a status
    ident = device_open(checkpoints)[1]["starts"][0]["id"]
    assert device_end(checkpoints, ident, "refused", "unknown_check")[0] == 200
    assert [_pass(checkpoints, jobs.AGAIN_AFTER_S + 60), _pass(checkpoints, store.OPEN_FOR_S)] == [0, 1]
    _status(checkpoints, repo, light.STATUS)
    assert _pass(checkpoints, 2 * store.OPEN_FOR_S) == 0
    assert _starts(checkpoints) == 4


def test_a_push_brings_the_new_head_its_own_start_and_the_old_one_none(checkpoints: Checkpoints) -> None:
    repo = _scene(checkpoints)
    assert _pass(checkpoints) == 1
    _set(checkpoints, repo, head_sha="c" * 40)
    assert _pass(checkpoints, 2 * store.OPEN_FOR_S) == 0  # no Review 1 of the new head yet
    assert device_open(checkpoints)[1]["starts"] == []


def _conflict(checkpoints: Checkpoints, repo: str) -> None:
    _set(checkpoints, repo, mergeable_head_sha=HEAD, mergeable_current=True, mergeable="conflict")


def _member_asked(checkpoints: Checkpoints, _repo: str) -> None:
    body = {"repo": BACKEND, "number": NUMBER, "head_sha": HEAD, "checks": NAMES}
    checkpoints.outbox.hub.clock.advance(1)
    status, _body = error(
        checkpoints.scene.writer.browser.post(f"/v1/workgroups/{checkpoints.scene.wg}/ci-starts", json=body)
    )
    assert status == 200


def _uncoordinated(checkpoints: Checkpoints, repo: str) -> None:
    checkpoints.outbox.desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", repo)


def _unlisted(checkpoints: Checkpoints, repo: str) -> None:
    checkpoints.outbox.desk.execute("UPDATE hub.core_repo SET unlisted_at = now() WHERE id = %s", repo)


NONE: dict[str, Callable[[Checkpoints, str], None]] = {
    "the checks run": lambda checkpoints, repo: _status(checkpoints, repo, light.STATUS),
    "conflict": _conflict,
    "closed": lambda checkpoints, repo: _set(checkpoints, repo, state="closed"),
    "defects": lambda checkpoints, repo: _set(checkpoints, repo, review1_result="defects"),
    "review of another head": lambda checkpoints, repo: _set(checkpoints, repo, review1_head_sha="d" * 40),
    "a member asked": _member_asked,
    "not coordinated": _uncoordinated,
    "not listed": _unlisted,
}


@pytest.mark.parametrize("name", list(NONE))
def test_no_start_where_none_is_owed(checkpoints: Checkpoints, name: str) -> None:
    repo = _scene(checkpoints)
    NONE[name](checkpoints, repo)
    before = _starts(checkpoints)
    assert (_pass(checkpoints), _starts(checkpoints)) == (0, before)


def test_another_status_and_a_conflict_of_an_earlier_head_hold_nothing(checkpoints: Checkpoints) -> None:
    repo = _scene(checkpoints)
    _status(checkpoints, repo, "agent/hub")
    _set(checkpoints, repo, mergeable_head_sha="d" * 40, mergeable_current=True, mergeable="conflict")
    assert _pass(checkpoints) == 1


def test_the_controller_has_two_minutes_and_github_starts_its_own_checks(checkpoints: Checkpoints) -> None:
    _scene(checkpoints, age=60)
    _scene(checkpoints, repo=AGENT)  # its light checks are GitHub workflows (`prflow.dispatch`)
    assert [_pass(checkpoints), _pass(checkpoints, 61)] == [0, 1]
    assert checkpoints.outbox.desk.rows("SELECT repo FROM hub.ci_start") == [(BACKEND,)]


def test_a_start_opened_meanwhile_is_not_doubled(checkpoints: Checkpoints) -> None:
    """The order looks again under the pull request's lock (`store.order`), so two hub processes order one start."""
    _scene(checkpoints)
    hub, scene = checkpoints.outbox.hub, checkpoints.scene
    org, wg = UUID(str(scene.org)), UUID(str(scene.wg))
    head: dict[str, Any] = {"org": org, "wg": wg, "repo": BACKEND, "number": NUMBER, "head_sha": HEAD}
    made = []
    for _process in range(2):
        with transaction(hub.pool) as connection:
            made.append(store.order(connection, **head, checks=NAMES, now=hub.clock()))
    assert (made, _starts(checkpoints)) == ([True, False], 1)


def test_the_failure_of_one_head_does_not_stop_the_next(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scene(checkpoints)
    desk, order = checkpoints.outbox.desk, store.order
    other = NUMBER + 1
    pull(checkpoints, other, name=BACKEND, head="c" * 40)
    ident = repo_id(checkpoints, name=BACKEND)
    record = desk.rows(RECORD_ROW, "c" * 40, 0, ident, other)[0][0]
    desk.execute(REVIEW_ROW, None, record, "c" * 40, "no_defect", 0, ident, other)
    desk.execute(
        "UPDATE hub.core_pull SET review1_result = 'no_defect', review1_head_sha = head_sha, review1_count = 1"
        " WHERE repo_id = %s AND number = %s",
        ident,
        other,
    )
    at = checkpoints.outbox.hub.clock() - timedelta(minutes=3)
    desk.execute("UPDATE hub.core_review SET at = %s", at)

    def failing(connection: Any, **values: Any) -> bool:
        if values["number"] == NUMBER:
            raise RuntimeError("invented")
        return order(connection, **values)

    monkeypatch.setattr(store, "order", failing)
    assert _pass(checkpoints) == 1
    assert desk.rows("SELECT number FROM hub.ci_start") == [(other,)]
