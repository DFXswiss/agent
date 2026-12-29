"""U-HUB-cistart (ADR-4405): the starts of checks an admin of the organization gives, and those of a pull request
outside the core repositories, through the routes on a real PostgreSQL:

- an admin starts the checks of a head without its Review 1 with `past_review`, stored and audited as passed over and
  read by the device in a list of its own; nobody else does, no session does, and the other conditions hold;
- an admin starts and reads the starts of a workgroup of the organization they hold no grant in, unless it is archived,
  and the audit marks a start given that way;
- a start of a head the hub does not keep yet is stored and waits for the hub's next observation, which starts it or
  ends it `not_the_head`;
- a pull request in a repository the organization does not list is judged by its row of `hub.pull_record_pull`;
- each start there is given in the workgroup whose session created the pull request, which bears its checks, and in
  another one refused `other_workgroup`; where no session created it the controller judges the workgroup.

Red on the old state: `review1_missing` for everybody, `403` for an admin without a grant, and `404` for every pull
request outside the core repositories."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from agent_hub.cistart import jobs, store
from tests.platform.hub.cistart.support import ask, device_end, device_open, listed, review_row, reviewed
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.contexts.test_pr_watch_outcomes import context_of
from tests.platform.hub.merging.support import (
    HEAD,
    hosted_client,
    local_client,
    pull,
    repo_id,
    session_client,
    set_pull,
)
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows

TAKEN = {"state": "taken", "automatic": False}
OUTSIDE = "example-org/outside"
NEWER = "e" * 40


def _refusal(reason: str) -> tuple[int, dict[str, object]]:
    return 409, {"error": "conflict", "detail": {"reason": reason}}


def _audited(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    rows = audit_rows(checkpoints.outbox.desk, store.AUDIT)
    return [(row[3]["event"], row[3]["reason"], row[3].get("passed_over")) for row in rows]


def test_an_admin_starts_the_checks_past_a_missing_review_1(checkpoints: Checkpoints) -> None:
    admin, writer = checkpoints.scene.admin, checkpoints.scene.writer
    pull(checkpoints, 42)
    assert ask(checkpoints, admin, 42) == _refusal("review1_missing")  # never without asking for it
    status, made = ask(checkpoints, admin, 42, checks=["e2e"], past_review=True)
    assert (status, made["past_review"], made["state"], made["actor_id"]) == (200, True, "open", admin.id), made
    assert ask(checkpoints, admin, 42, past_review=True) == _refusal("duplicate")
    assert _audited(checkpoints) == [
        ("refused", "review1_missing", None),
        ("requested", None, "review1_missing"),
        ("refused", "duplicate", None),
    ]
    assert [item["past_review"] for item in listed(checkpoints, writer, 42)[1]["starts"]] == [True]
    # the device reads it apart, so a controller from before the list never takes it and holds its checks
    status, found = device_open(checkpoints)
    assert (status, found["starts"], found["reruns"], found["automatic"]) == (200, [], [], [])
    named = {"id": made["id"], "wg_id": str(checkpoints.scene.wg), "head_sha": HEAD, "checks": ["e2e"]}
    assert [{key: item[key] for key in named} for item in found["past_review"]] == [named]
    assert device_end(checkpoints, made["id"], "taken") == (200, TAKEN)
    assert device_open(checkpoints)[1]["past_review"] == []


@pytest.mark.parametrize("client", [local_client, hosted_client], ids=["local agent", "hosted orchestrator"])
def test_only_an_admin_passes_the_review_rule_and_never_a_session(checkpoints: Checkpoints, client: Any) -> None:
    """The admin's own local agent and hosted orchestrator carry the order (ADR-1528), and the audit names the admin and
    the agent; an agent acting as a session of the admin does not."""
    admin, writer = checkpoints.scene.admin, checkpoints.scene.writer
    pull(checkpoints, 43)
    assert ask(checkpoints, writer, 43, past_review=True) == (403, {"error": "forbidden"})
    as_session = session_client(checkpoints, admin.id)
    assert ask(checkpoints, as_session, 43, past_review=True) == (403, {"error": "mode_needs_instruction"})
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.ci_start") == [(0,)]
    status, made = ask(checkpoints, client(checkpoints, admin.id), 43, past_review=True)
    assert (status, made["past_review"]) == (200, True), made
    [row] = checkpoints.outbox.desk.rows(
        "SELECT actor_id::text, agent_id IS NOT NULL, detail->>'passed_over' FROM hub.audit WHERE action = %s",
        store.AUDIT,
    )
    assert row == (admin.id, True, "review1_missing")


def test_the_other_conditions_hold_an_admin_as_well(checkpoints: Checkpoints) -> None:
    admin = checkpoints.scene.admin
    pull(checkpoints, 44)
    set_pull(checkpoints, 44, state="closed")
    assert ask(checkpoints, admin, 44, past_review=True) == _refusal("not_open")
    assert ask(checkpoints, admin, 45, past_review=True) == (404, {"error": "not_found"})
    status, body = ask(checkpoints, admin, 44, checks=["e2e"], past_review=True, rerun=True)
    assert (status, body["error"]) == (400, "request_invalid")


def test_a_review_1_that_is_there_is_not_passed_over(checkpoints: Checkpoints) -> None:
    reviewed(checkpoints, 46)
    status, made = ask(checkpoints, checkpoints.scene.admin, 46, past_review=True)
    assert (status, made["past_review"]) == (200, False), made
    assert _audited(checkpoints) == [("requested", None, None)]
    assert [item["id"] for item in device_open(checkpoints)[1]["starts"]] == [made["id"]]


def test_a_start_that_waits_for_the_review_does_not_hold_the_admins_one_up(checkpoints: Checkpoints) -> None:
    """The review of the head was withdrawn after a writer's start: that one waits at the controller, so the admin's is
    no duplicate of it; a writer's start is a duplicate of the admin's."""
    admin, writer = checkpoints.scene.admin, checkpoints.scene.writer
    reviewed(checkpoints, 47)
    assert ask(checkpoints, writer, 47)[0] == 200
    set_pull(checkpoints, 47, review1_result="defects")
    assert ask(checkpoints, admin, 47, past_review=True)[0] == 200
    set_pull(checkpoints, 47, review1_result="no_defect")
    assert ask(checkpoints, writer, 47) == _refusal("duplicate")


def _elsewhere(checkpoints: Checkpoints) -> str:
    """Another workgroup of the organization, without a grant of the admin (nobody holds one)."""
    wg = new_id()
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, false, 0)",
        wg,
        str(checkpoints.scene.org),
    )
    return wg


def test_an_admin_reaches_every_workgroup_of_the_organization(checkpoints: Checkpoints) -> None:
    desk, admin, writer = checkpoints.outbox.desk, checkpoints.scene.admin, checkpoints.scene.writer
    task = reviewed(checkpoints, 48)
    wg = _elsewhere(checkpoints)
    desk.execute("UPDATE hub.task SET wg_id = %s WHERE id = %s", wg, task)
    path = f"/v1/workgroups/{wg}/ci-starts"
    body = {"repo": "dfxswiss/agent", "number": 48, "head_sha": HEAD, "checks": []}
    query = {"repo": "dfxswiss/agent", "number": "48"}
    clock = checkpoints.outbox.hub.clock
    clock.advance(1)
    assert error(writer.browser.post(path, json=body)) == (403, {"error": "forbidden"})
    assert error(writer.browser.get(path, params=query))[0] == 404
    clock.advance(1)
    status, made = error(admin.browser.post(path, json=body))
    assert (status, made["state"]) == (200, "open"), made
    status, page = error(admin.browser.get(path, params=query))
    assert (status, [item["id"] for item in page["starts"]]) == (200, [made["id"]])
    assert audit_rows(desk, store.AUDIT)[-1][3]["by_admin"] is True
    clock.advance(1)
    assert error(admin.browser.post(path, json=body)) == _refusal("duplicate")
    assert audit_rows(desk, store.AUDIT)[-1][3]["by_admin"] is True
    clock.advance(1)
    desk.execute("UPDATE hub.wg SET archived_seq = 1 WHERE id = %s", wg)
    assert error(admin.browser.post(path, json=body)) == (403, {"error": "forbidden"})
    assert error(admin.browser.get(path, params=query)) == (404, {"error": "not_found"})
    unknown = f"/v1/workgroups/{new_id()}/ci-starts"
    clock.advance(1)
    assert error(admin.browser.post(unknown, json=body)) == (404, {"error": "not_found"})
    assert error(admin.browser.get(unknown, params=query)) == (404, {"error": "not_found"})


def test_a_reader_keeps_the_starts_of_their_own_archived_workgroup(checkpoints: Checkpoints) -> None:
    """The archive closes the way of the admin role alone: a grant in the workgroup reads as before, and a start given
    with write rights there is no admin's in the audit."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    reviewed(checkpoints, 49)
    made = ask(checkpoints, scene.writer, 49)[1]
    assert "by_admin" not in audit_rows(desk, store.AUDIT)[-1][3]
    before = listed(checkpoints, scene.reader, 49)
    assert (before[0], [item["id"] for item in before[1]["starts"]]) == (200, [made["id"]])
    desk.execute("UPDATE hub.wg SET archived_seq = 1 WHERE id = %s", str(scene.wg))
    assert listed(checkpoints, scene.reader, 49) == before


def _reconciled(checkpoints: Checkpoints) -> None:
    """The reader completes a reconciliation of the repository now, on its own schedule."""
    clock = checkpoints.outbox.hub.clock
    clock.advance(1)
    query = "UPDATE hub.core_repo SET reconciled_at = %s WHERE id = %s"
    checkpoints.outbox.desk.execute(query, clock(), repo_id(checkpoints))
    clock.advance(1)


@pytest.mark.parametrize("how", ["member", "past review", "rerun"])
def test_a_start_of_a_head_the_hub_does_not_keep_yet_waits_for_it(checkpoints: Checkpoints, how: str) -> None:
    """The kept head lags behind GitHub's: the start is stored and audited, no device reads it and nothing ends it,
    until the reader's next pass names the head. Red on the old state: `409 not_the_head` at once."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    pull(checkpoints, 50)
    _reconciled(checkpoints)
    if how == "member":
        assert ask(checkpoints, scene.writer, 50, head_sha=NEWER) == _refusal("review1_missing")
        review_row(checkpoints, 50, head=NEWER)
    asked: dict[str, Any] = {"past review": {"past_review": True}, "rerun": {"rerun": True}}.get(how, {})
    actor = scene.admin if how == "past review" else scene.writer
    status, made = ask(checkpoints, actor, 50, head_sha=NEWER, checks=["e2e"], **asked)
    assert (status, made["state"], made["awaits_head"], made["head_sha"]) == (200, "open", True, NEWER), made
    assert audit_rows(desk, store.AUDIT)[-1][3]["awaits_head"] is True
    name = {"past review": "past_review", "rerun": "reruns"}.get(how, "starts")
    assert device_open(checkpoints)[1][name] == []
    assert jobs.end_outdated(context_of(checkpoints)) == 0
    [shown] = listed(checkpoints, scene.writer, 50)[1]["starts"]
    assert (shown["state"], shown["awaits_head"]) == ("open", True)
    set_pull(checkpoints, 50, head_sha=NEWER)
    _reconciled(checkpoints)
    assert [item["id"] for item in device_open(checkpoints)[1][name]] == [made["id"]]
    [shown] = listed(checkpoints, scene.writer, 50)[1]["starts"]
    assert (shown["state"], shown["awaits_head"]) == ("open", False)
    assert device_end(checkpoints, made["id"], "taken") == (200, TAKEN)


@pytest.mark.parametrize("why", ["observed", "never observed"])
def test_a_start_of_a_head_that_is_not_the_head_ends(checkpoints: Checkpoints, why: str) -> None:
    """An observation after the start that still names the other head ends it `not_the_head`, an hour without any
    `expired`."""
    pull(checkpoints, 51)
    _reconciled(checkpoints)
    status, made = ask(checkpoints, checkpoints.scene.admin, 51, head_sha=NEWER, past_review=True)
    assert (status, made["awaits_head"]) == (200, True)
    if why == "observed":
        _reconciled(checkpoints)
        state = "not_the_head"
    else:
        checkpoints.outbox.desk.execute(
            "UPDATE hub.ci_start SET created_at = created_at - %s", timedelta(seconds=store.OPEN_FOR_S + 1)
        )
        checkpoints.outbox.desk.execute("UPDATE hub.core_repo SET reconciled_at = NULL")
        state = "expired"
    [shown] = listed(checkpoints, checkpoints.scene.admin, 51)[1]["starts"]
    assert (shown["state"], shown["awaits_head"]) == (state, False)
    assert jobs.end_outdated(context_of(checkpoints)) == 1
    rows = checkpoints.outbox.desk.rows("SELECT state FROM hub.ci_start WHERE id = %s", made["id"])
    assert rows == [(state,)]


def outside(
    checkpoints: Checkpoints,
    number: int,
    *,
    reviewed: bool = False,
    blockers: int = 0,
    recorded: str = HEAD,
    created: str | None = None,
) -> str:
    """Pull request `number` of `OUTSIDE`, which the organization does not list, kept for a task of the scene; with
    `reviewed` a Review 1 record of the head `recorded`; `created` the workgroup whose session created it, None when
    the hub knows none; its row."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    task, session = checkpoints.outbox.session()
    row, now = new_id(), checkpoints.outbox.hub.clock()
    desk.execute(
        "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,"
        " updated_at, created_wg_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        *(row, str(scene.org), str(scene.wg), OUTSIDE, number, HEAD, task, now, now, now, created),
    )
    if reviewed:
        desk.execute(
            "INSERT INTO hub.pull_record (id, org_id, wg_id, pull_id, number, kind, head_sha, session_id, task_id, at,"
            " run, passes, models, blockers, todos, hints) VALUES (%s, %s, %s, %s, %s, 'review', %s, %s, %s, %s, 1, 1,"
            " ARRAY['model-one'], %s, 0, 0)",
            *(new_id(), str(scene.org), str(scene.wg), row, number, recorded, session, task, now, blockers),
        )
    return row


def test_a_pull_request_outside_the_core_repositories_starts_its_checks(checkpoints: Checkpoints) -> None:
    desk, writer = checkpoints.outbox.desk, checkpoints.scene.writer
    row = outside(checkpoints, 544, reviewed=True)
    named = {"repo": OUTSIDE}
    assert ask(checkpoints, writer, 544, **named, head_sha=NEWER) == _refusal("review1_missing")
    status, made = ask(checkpoints, writer, 544, **named, checks=["ci"])
    assert (status, made["repo"], made["state"], made["past_review"]) == (200, OUTSIDE, "open", False), made
    assert ask(checkpoints, writer, 544, **named) == _refusal("duplicate")
    # with its workgroup and apart, so a controller that does not compare the workgroup never takes it
    found = device_open(checkpoints)[1]
    [item] = found["outside"]
    assert (item["id"], item["repo"], item["checks"]) == (made["id"], OUTSIDE, ["ci"])
    assert (item["wg_id"], found["starts"]) == (str(checkpoints.scene.wg), [])
    # the head pushed over: the start reads so, and its end names it, from the row
    desk.execute("UPDATE hub.pull_record_pull SET head_sha = %s WHERE id = %s", NEWER, row)
    assert device_open(checkpoints)[1]["outside"] == []
    assert listed(checkpoints, writer, 544, repo=OUTSIDE)[1]["starts"][0]["state"] == "not_the_head"
    assert device_end(checkpoints, made["id"], "taken") == _refusal("not_the_head")
    desk.execute("UPDATE hub.pull_record_pull SET head_sha = %s WHERE id = %s", HEAD, row)
    assert device_end(checkpoints, made["id"], "taken") == (200, TAKEN)
    desk.execute("UPDATE hub.pull_record_pull SET state = 'closed' WHERE id = %s", row)
    assert ask(checkpoints, writer, 544, **named) == _refusal("not_open")


def test_a_start_outside_waits_for_the_hubs_own_read_of_the_row(checkpoints: Checkpoints) -> None:
    """The record of the head came before the hub kept it (`agent_hub.operations.review_records`): the start counts it
    and waits, and the next read of the row lets the device take it or ends it."""
    desk, writer = checkpoints.outbox.desk, checkpoints.scene.writer
    row = outside(checkpoints, 547, reviewed=True, recorded=NEWER)
    status, made = ask(checkpoints, writer, 547, repo=OUTSIDE, head_sha=NEWER)
    assert (status, made["awaits_head"]) == (200, True), made
    assert device_open(checkpoints)[1]["outside"] == []
    checkpoints.outbox.hub.clock.advance(1)
    now = checkpoints.outbox.hub.clock()
    desk.execute("UPDATE hub.pull_record_pull SET head_read_at = %s WHERE id = %s", now, row)
    assert listed(checkpoints, writer, 547, repo=OUTSIDE)[1]["starts"][0]["state"] == "not_the_head"
    desk.execute("UPDATE hub.pull_record_pull SET head_sha = %s WHERE id = %s", NEWER, row)
    assert [item["id"] for item in device_open(checkpoints)[1]["outside"]] == [made["id"]]


@pytest.mark.parametrize("recorded", [False, True], ids=["no-record", "merge-blocker"])
def test_an_admin_passes_the_review_rule_outside_too(checkpoints: Checkpoints, recorded: bool) -> None:
    outside(checkpoints, 545, reviewed=recorded, blockers=1)
    named = {"repo": OUTSIDE}
    assert ask(checkpoints, checkpoints.scene.writer, 545, **named) == _refusal("review1_missing")
    status, made = ask(checkpoints, checkpoints.scene.admin, 545, **named, past_review=True)
    assert (status, made["past_review"]) == (200, True), made
    assert [item["id"] for item in device_open(checkpoints)[1]["past_review"]] == [made["id"]]


KINDS: dict[str, tuple[str, dict[str, Any]]] = {
    "ordinary": ("outside", {}),
    "past review": ("past_review", {"past_review": True}),
    "rerun": ("reruns", {"rerun": True}),
}
"""The list of the device's read and the fields of each kind of start."""


@pytest.mark.parametrize("kind", list(KINDS))
def test_a_start_outside_is_given_in_the_workgroup_that_bears_the_checks(checkpoints: Checkpoints, kind: str) -> None:
    """A session of workgroup A created the pull request and one of B pushed to it: the row is B's, the checks are
    charged to A's session. Red on the old state: the start of B was stored and charged A."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    name, fields = KINDS[kind]
    actor = scene.admin if kind == "past review" else scene.writer
    elsewhere = _elsewhere(checkpoints)
    row = outside(checkpoints, 548, reviewed=kind == "ordinary", created=elsewhere)
    asked = {"repo": OUTSIDE, "checks": ["ci"], **fields}
    assert ask(checkpoints, actor, 548, **asked) == _refusal("other_workgroup")
    assert desk.rows("SELECT count(*) FROM hub.ci_start") == [(0,)]
    assert _audited(checkpoints) == [("refused", "other_workgroup", None)]
    # the other direction: the scene's workgroup created it, and the row moved to the other one with a push
    desk.execute(
        "UPDATE hub.pull_record_pull SET created_wg_id = %s, wg_id = %s WHERE id = %s", str(scene.wg), elsewhere, row
    )
    status, made = ask(checkpoints, actor, 548, **asked)
    assert status == 200, made
    [item] = device_open(checkpoints)[1][name]
    assert (item["id"], item["wg_id"]) == (made["id"], str(scene.wg))


def test_the_controller_refuses_a_start_outside_whose_workgroup_does_not_bear_the_checks(
    checkpoints: Checkpoints,
) -> None:
    """No session created the pull request: the hub stores the start for the row's workgroup, and the controller, which
    alone knows the bearer, ends it with its reason, which the person reads."""
    writer = checkpoints.scene.writer
    outside(checkpoints, 549, reviewed=True)
    made = ask(checkpoints, writer, 549, repo=OUTSIDE, checks=["ci"])[1]
    ended = {"state": "refused", "automatic": False}
    assert device_end(checkpoints, made["id"], "refused", "other_workgroup") == (200, ended)
    [shown] = listed(checkpoints, writer, 549, repo=OUTSIDE)[1]["starts"]
    assert (shown["state"], shown["reason"]) == ("refused", "other_workgroup")
    assert _audited(checkpoints)[-1] == ("refused", "other_workgroup", None)


def test_an_outside_pull_request_of_another_workgroup_or_a_listed_repository_is_unknown(
    checkpoints: Checkpoints,
) -> None:
    desk, writer = checkpoints.outbox.desk, checkpoints.scene.writer
    row = outside(checkpoints, 546, reviewed=True)
    desk.execute("UPDATE hub.pull_record_pull SET wg_id = %s WHERE id = %s", checkpoints.scene.draft.default_wg, row)
    assert ask(checkpoints, writer, 546, repo=OUTSIDE) == (404, {"error": "not_found"})
    desk.execute("UPDATE hub.pull_record_pull SET wg_id = %s WHERE id = %s", str(checkpoints.scene.wg), row)
    desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, coordinated) VALUES (%s, %s, %s, now(), false)",
        new_id(),
        str(checkpoints.scene.org),
        OUTSIDE,
    )
    assert ask(checkpoints, writer, 546, repo=OUTSIDE) == (404, {"error": "not_found"})
