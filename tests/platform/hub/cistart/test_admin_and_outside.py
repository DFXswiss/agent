"""U-HUB-cistart (ADR-4405): the starts of checks an admin of the organization gives, and those of a pull request
outside the core repositories, through the routes on a real PostgreSQL:

- an admin starts the checks of a head without its Review 1 with `past_review`, stored and audited as passed over and
  read by the device in a list of its own; nobody else does, no session does, and the other conditions hold;
- an admin starts and reads the starts of a workgroup of the organization they hold no grant in, unless it is archived;
- a pull request in a repository the organization does not list is judged by its row of `hub.pull_record_pull`.

Red on the old state: `review1_missing` for everybody, `403` for an admin without a grant, and `404` for every pull
request outside the core repositories."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.cistart import store
from tests.platform.hub.cistart.support import ask, device_end, device_open, listed, reviewed
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import HEAD, local_client, pull, session_client, set_pull
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows

TAKEN = {"state": "taken", "automatic": False}
OUTSIDE = "example-org/outside"
NEWER = "e" * 40


def _refusal(reason: str, **named: str) -> tuple[int, dict[str, object]]:
    return 409, {"error": "conflict", "detail": {"reason": reason, **named}}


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
    assert [(item["id"], item["head_sha"], item["checks"]) for item in found["past_review"]] == [
        (made["id"], HEAD, ["e2e"])
    ]
    assert device_end(checkpoints, made["id"], "taken") == (200, TAKEN)
    assert device_open(checkpoints)[1]["past_review"] == []


def test_only_an_admin_passes_the_review_rule_and_never_a_session(checkpoints: Checkpoints) -> None:
    """The person's own local agent carries the order; an agent acting as a session of the admin does not."""
    admin, writer = checkpoints.scene.admin, checkpoints.scene.writer
    pull(checkpoints, 43)
    assert ask(checkpoints, writer, 43, past_review=True) == (403, {"error": "forbidden"})
    as_session = session_client(checkpoints, admin.id)
    assert ask(checkpoints, as_session, 43, past_review=True) == (403, {"error": "mode_needs_instruction"})
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.ci_start") == [(0,)]
    status, made = ask(checkpoints, local_client(checkpoints, admin.id), 43, past_review=True)
    assert (status, made["past_review"]) == (200, True), made


def test_the_other_conditions_hold_an_admin_as_well(checkpoints: Checkpoints) -> None:
    admin = checkpoints.scene.admin
    pull(checkpoints, 44)
    assert ask(checkpoints, admin, 44, past_review=True, head_sha=NEWER) == _refusal("not_the_head", head_sha=HEAD)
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
        "INSERT INTO hub.workgroup SELECT (jsonb_populate_record(w, jsonb_build_object('id', %s::text))).*"
        " FROM hub.workgroup w WHERE w.id = %s",
        wg,
        str(checkpoints.scene.wg),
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
    clock.advance(1)
    desk.execute("UPDATE hub.workgroup SET archived_at = %s WHERE id = %s", clock(), wg)
    assert error(admin.browser.post(path, json=body)) == (403, {"error": "forbidden"})
    unknown = f"/v1/workgroups/{new_id()}/ci-starts"
    clock.advance(1)
    assert error(admin.browser.post(unknown, json=body)) == (404, {"error": "not_found"})
    assert error(admin.browser.get(unknown, params=query)) == (404, {"error": "not_found"})


def outside(checkpoints: Checkpoints, number: int, *, reviewed: bool = False, blockers: int = 0) -> str:
    """Pull request `number` of `OUTSIDE`, which the organization does not list, kept for a task of the scene; with
    `reviewed` a Review 1 record of its head; its row."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    task, session = checkpoints.outbox.session()
    row, now = new_id(), checkpoints.outbox.hub.clock()
    desk.execute(
        "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,"
        " updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        *(row, str(scene.org), str(scene.wg), OUTSIDE, number, HEAD, task, now, now, now),
    )
    if reviewed:
        desk.execute(
            "INSERT INTO hub.pull_record (id, org_id, wg_id, pull_id, number, kind, head_sha, session_id, task_id, at,"
            " run, passes, models, blockers, todos, hints) VALUES (%s, %s, %s, %s, %s, 'review', %s, %s, %s, %s, 1, 1,"
            " ARRAY['model-one'], %s, 0, 0)",
            *(new_id(), str(scene.org), str(scene.wg), row, number, HEAD, session, task, now, blockers),
        )
    return row


def test_a_pull_request_outside_the_core_repositories_starts_its_checks(checkpoints: Checkpoints) -> None:
    desk, writer = checkpoints.outbox.desk, checkpoints.scene.writer
    row = outside(checkpoints, 544, reviewed=True)
    named = {"repo": OUTSIDE}
    assert ask(checkpoints, writer, 544, **named, head_sha=NEWER) == _refusal("not_the_head", head_sha=HEAD)
    status, made = ask(checkpoints, writer, 544, **named, checks=["ci"])
    assert (status, made["repo"], made["state"], made["past_review"]) == (200, OUTSIDE, "open", False), made
    assert ask(checkpoints, writer, 544, **named) == _refusal("duplicate")
    [item] = device_open(checkpoints)[1]["starts"]
    assert (item["id"], item["repo"], item["checks"]) == (made["id"], OUTSIDE, ["ci"])
    # the head pushed over: the start reads so, and its end names it, from the row
    desk.execute("UPDATE hub.pull_record_pull SET head_sha = %s WHERE id = %s", NEWER, row)
    assert device_open(checkpoints)[1]["starts"] == []
    assert listed(checkpoints, writer, 544, repo=OUTSIDE)[1]["starts"][0]["state"] == "not_the_head"
    assert device_end(checkpoints, made["id"], "taken") == _refusal("not_the_head")
    desk.execute("UPDATE hub.pull_record_pull SET head_sha = %s WHERE id = %s", HEAD, row)
    assert device_end(checkpoints, made["id"], "taken") == (200, TAKEN)
    desk.execute("UPDATE hub.pull_record_pull SET state = 'closed' WHERE id = %s", row)
    assert ask(checkpoints, writer, 544, **named) == _refusal("not_open")


@pytest.mark.parametrize("recorded", [False, True], ids=["no-record", "merge-blocker"])
def test_an_admin_passes_the_review_rule_outside_too(checkpoints: Checkpoints, recorded: bool) -> None:
    outside(checkpoints, 545, reviewed=recorded, blockers=1)
    named = {"repo": OUTSIDE}
    assert ask(checkpoints, checkpoints.scene.writer, 545, **named) == _refusal("review1_missing")
    status, made = ask(checkpoints, checkpoints.scene.admin, 545, **named, past_review=True)
    assert (status, made["past_review"]) == (200, True), made
    assert [item["id"] for item in device_open(checkpoints)[1]["past_review"]] == [made["id"]]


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
