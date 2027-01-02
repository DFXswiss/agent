"""U-HUB-cistart (ADR-4463): the starts of checks an admin of the organization gives, and those of a pull request
outside the core repositories, through the routes on a real PostgreSQL:

- an admin starts the checks of a head without its Review 1 with `past_review`, stored and audited as passed over and
  read by the device in a list of its own; nobody else does, no session does, and the other conditions hold;
- a head the hub does not keep is refused `not_the_head` for an admin too, and nothing is stored;
- an admin starts and reads the starts of a workgroup of the organization they hold no grant in, unless it is archived,
  and the audit marks a start given that way;
- a pull request in a repository the organization does not list is judged by its row of `hub.pull_record_pull`;
- each start there is given in the workgroup whose session created the pull request, which bears its checks, and in
  another one refused `other_workgroup`; where the hub knows no creation, in the workgroup of the row's task, or in the
  one an admin of the organization names, whose start is the role's alone;
- a pull request the hub keeps is never `404`: the refusal names what is wrong;
- the device reads a start the hub refused before ADR-4463 in `past_review` or `poll_only` alone, a start that waits for
  the controller to follow its head says so, and one whose pull request the controller saw leave has ended for good;
- such a start holds up no start the hub took before, neither a member's nor the hub's own;
- a duplicate names the workgroup of the open start to its readers alone;
- a CI controller that does not serve the repository says so, and the start stays open for another one;
- the hub before this change starts, reads and ends beside these rows (`BEFORE`, its own statements).

Red on the old state: `review1_missing` for everybody, `403` for an admin without a grant, and `404` for every pull
request outside the core repositories."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.cistart import age, jobs, store
from tests.platform.hub.cistart.support import ask, device_end, device_open, listed, review_row, reviewed, unled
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
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.tasks.support import audit_rows

TAKEN = {"state": "taken", "automatic": False}
OUTSIDE = "example-org/outside"
NEWER = "e" * 40


def _refusal(reason: str, **detail: str) -> tuple[int, dict[str, object]]:
    return 409, {"error": "conflict", "detail": {"reason": reason, **detail}}


def _duplicate(checkpoints: Checkpoints, wg: str | None = None) -> tuple[int, dict[str, object]]:
    """The refusal of a second start by whoever may read the workgroup of the first one."""
    return _refusal("duplicate", wg_id=wg or str(checkpoints.scene.wg))


def _forbidden(reason: str) -> tuple[int, dict[str, object]]:
    return 403, {"error": "forbidden", "detail": {"reason": reason}}


def _audited(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    rows = audit_rows(checkpoints.outbox.desk, store.AUDIT)
    return [(row[3]["event"], row[3]["reason"], row[3].get("passed_over")) for row in rows]


def test_an_admin_starts_the_checks_past_a_missing_review_1(checkpoints: Checkpoints) -> None:
    admin, writer = checkpoints.scene.admin, checkpoints.scene.writer
    pull(checkpoints, 42)
    assert ask(checkpoints, admin, 42) == _refusal("review1_missing")  # never without asking for it
    status, made = ask(checkpoints, admin, 42, checks=["e2e"], past_review=True)
    assert (status, made["past_review"], made["state"], made["actor_id"]) == (200, True, "open", admin.id), made
    assert ask(checkpoints, admin, 42, past_review=True) == _duplicate(checkpoints)
    assert _audited(checkpoints) == [
        ("refused", "review1_missing", None),
        ("requested", None, "review1_missing"),
        ("refused", "duplicate", None),
    ]
    assert [item["past_review"] for item in listed(checkpoints, writer, 42)[1]["starts"]] == [True]
    # the device reads it apart, so a controller from before the list never takes it and holds its checks
    checkpoints.outbox.hub.clock.advance(7)
    status, found = device_open(checkpoints)
    assert (status, found["starts"], found["reruns"], found["automatic"]) == (200, [], [], [])
    # the 7 s, and the second before each of the three requests since: the duplicate, the list and this one
    aged = 10_000
    named = {"id": made["id"], "wg_id": str(checkpoints.scene.wg), "head_sha": HEAD, "checks": ["e2e"], "age_ms": aged}
    assert [{key: item[key] for key in named} for item in found["past_review"]] == [named]
    assert device_end(checkpoints, made["id"], "taken") == (200, TAKEN)
    assert device_open(checkpoints)[1]["past_review"] == []


def test_the_age_of_a_start_does_not_go_back_with_the_hubs_clock(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4562, a security defect at `48174130`: the hub's clock was set back between the start and the
    answer, and the age was too low by as much. The process that took the start says its age by a clock nobody sets
    back: here the wall clock says that no time passed, and twenty seconds did. A hub that started again says none."""
    pull(checkpoints, 48)
    status, made = ask(checkpoints, checkpoints.scene.admin, 48, past_review=True)
    assert (status, made["past_review"]) == (200, True), made
    before = age.TAKEN.clock
    monkeypatch.setattr(age.TAKEN, "clock", lambda: before() + 20.0)
    [item] = device_open(checkpoints)[1]["past_review"]
    assert 20_000 <= item["age_ms"] < 80_000
    monkeypatch.setattr(store, "TAKEN", age.Taken())
    [item] = device_open(checkpoints)[1]["past_review"]
    assert (item["id"], item["age_ms"]) == (made["id"], None)


@pytest.mark.parametrize("client", [local_client, hosted_client], ids=["local agent", "hosted orchestrator"])
def test_only_an_admin_passes_the_review_rule_and_never_a_session(checkpoints: Checkpoints, client: Any) -> None:
    """The admin's own local agent and hosted orchestrator carry the order (ADR-1528), and the audit names the admin and
    the agent; an agent acting as a session of the admin does not."""
    admin, writer = checkpoints.scene.admin, checkpoints.scene.writer
    pull(checkpoints, 43)
    assert ask(checkpoints, writer, 43, past_review=True) == _forbidden("org_admin")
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
    no duplicate of it."""
    admin, writer = checkpoints.scene.admin, checkpoints.scene.writer
    reviewed(checkpoints, 47)
    assert ask(checkpoints, writer, 47)[0] == 200
    set_pull(checkpoints, 47, review1_result="defects")
    assert ask(checkpoints, admin, 47, past_review=True)[0] == 200


@pytest.mark.parametrize("kind", ["past review", "by admin", "a rerun by admin"])
def test_a_start_the_hub_refused_before_holds_up_no_member(checkpoints: Checkpoints, kind: str) -> None:
    """It may wait for an hour until the controller follows its head, and the member's start is one the hub took before
    ADR-4463: both are stored, both reach the device, each with its own audit, and the hub orders its own light checks
    beside it. A second one of either kind is a duplicate as before. Red at `c7e3b180`: `duplicate` for the member."""
    desk, admin, writer = checkpoints.outbox.desk, checkpoints.scene.admin, checkpoints.scene.writer
    asked: dict[str, Any] = {"checks": ["e2e"]} | ({"rerun": True} if "rerun" in kind else {})
    if kind == "past review":
        pull(checkpoints, 47)
        first = ask(checkpoints, admin, 47, past_review=True, **asked)
        set_pull(checkpoints, 47, review1_result="no_defect", review1_head_sha=HEAD)
        review_row(checkpoints, 47)
    else:
        reviewed(checkpoints, 47)
        first = ask(checkpoints, admin, 47, **asked)
        desk.execute("UPDATE hub.ci_start SET by_admin = true")
    assert first[0] == 200, first
    assert device_end(checkpoints, first[1]["id"], "refused", store.WAITING[0])[0] == 200
    second = ask(checkpoints, writer, 47, **asked)
    assert second[0] == 200, second
    assert ask(checkpoints, writer, 47, **asked) == _duplicate(checkpoints)
    found = device_open(checkpoints)[1]
    added = found["past_review"] or found["poll_only"]
    usual = found["reruns"] or found["starts"]
    assert ([item["id"] for item in added], [item["id"] for item in usual]) == ([first[1]["id"]], [second[1]["id"]])
    rows = [row for row in audit_rows(desk, store.AUDIT) if row[3]["event"] == "requested"]
    assert [row[3].get("passed_over") for row in rows] == ["review1_missing" if kind == "past review" else None, None]
    for made in (second, first):
        assert device_end(checkpoints, made[1]["id"], "taken") == (200, TAKEN)


def test_the_starts_that_may_wait_keep_nobody_from_the_page(checkpoints: Checkpoints) -> None:
    """More of them wait than the page holds: the members' starts come first, the hub's own keep a half of the rest, and
    one no controller has seen stands before those that wait."""
    desk, writer = checkpoints.outbox.desk, checkpoints.scene.writer
    made = []
    for number in range(80, 80 + store.DEVICE_SHOWN + 8):
        reviewed(checkpoints, number)
        made.append(ask(checkpoints, writer, number)[1]["id"])
        checkpoints.outbox.hub.clock.advance(1)
    member, own, added = made[-2:], made[-8:-2], made[:-8]
    desk.execute("UPDATE hub.ci_start SET by_admin = true WHERE id = ANY(%s::uuid[])", added)
    desk.execute("UPDATE hub.ci_start SET waiting = %s WHERE id = ANY(%s::uuid[])", store.WAITING[0], added[:-1])
    desk.execute("UPDATE hub.ci_start SET actor_id = NULL WHERE id = ANY(%s::uuid[])", own)
    page = device_open(checkpoints)[1]
    automatic = [item["id"] for item in page["automatic"]]
    left = store.DEVICE_SHOWN - len(member)
    assert [item["id"] for item in page["starts"]] == member + automatic
    assert (len(automatic), set(automatic) <= set(own), page["cut"]) == (left // 4, True, True)
    polled = [item["id"] for item in page["poll_only"]]
    assert polled == [added[-1], *added[: left - 2 * len(automatic) - 1]]


@pytest.mark.parametrize("many", ["the hub's own", "the admitted"])
def test_many_starts_of_one_kind_hide_none_of_another(checkpoints: Checkpoints, many: str) -> None:
    """More of one kind are open than the statement reads. Red on the old state for the hub's own: it read 100 rows in
    all, the hub's own before the admitted ones, so none of these reached the page."""
    desk, writer = checkpoints.outbox.desk, checkpoints.scene.writer
    made = {}
    for kind, number in (("the hub's own", 120), ("the admitted", 121)):
        reviewed(checkpoints, number)
        made[kind] = ask(checkpoints, writer, number)[1]["id"]
        checkpoints.outbox.hub.clock.advance(1)
    desk.execute("UPDATE hub.ci_start SET actor_id = NULL WHERE id = %s", made["the hub's own"])
    desk.execute("UPDATE hub.ci_start SET by_admin = true WHERE id = %s", made["the admitted"])
    desk.execute(
        f"INSERT INTO hub.ci_start SELECT (jsonb_populate_record(s, jsonb_build_object('id', {V7},"
        " 'created_at', s.created_at - interval '1 minute'))).* FROM hub.ci_start s, generate_series(1, %s)"
        " WHERE s.id = %s",
        store.DEVICE_READ + 20,
        made[many],
    )
    page = device_open(checkpoints)[1]
    assert (page["automatic"] != [], page["poll_only"] != [], page["cut"]) == (True, True, True)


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
    body = {"repo": "dfxswiss/agent", "number": 48, "head_sha": HEAD, "checks": ["unit"]}
    query = {"repo": "dfxswiss/agent", "number": "48"}
    clock = checkpoints.outbox.hub.clock
    clock.advance(1)
    assert error(writer.browser.post(path, json=body)) == _forbidden("wg_write")
    assert error(writer.browser.get(path, params=query))[0] == 404
    clock.advance(1)
    status, made = error(admin.browser.post(path, json=body))
    assert (status, made["state"]) == (200, "open"), made
    status, page = error(admin.browser.get(path, params=query))
    assert (status, [item["id"] for item in page["starts"]]) == (200, [made["id"]])
    assert audit_rows(desk, store.AUDIT)[-1][3]["by_admin"] is True
    assert desk.rows("SELECT by_admin FROM hub.ci_start") == [(True,)]
    clock.advance(1)
    assert error(admin.browser.post(path, json=body)) == _duplicate(checkpoints, wg)
    assert audit_rows(desk, store.AUDIT)[-1][3]["by_admin"] is True
    clock.advance(1)
    desk.execute("UPDATE hub.wg SET archived_seq = 1 WHERE id = %s", wg)
    assert error(admin.browser.post(path, json=body)) == _forbidden("wg_archived")
    assert error(admin.browser.get(path, params=query)) == (404, {"error": "not_found"})
    unknown = f"/v1/workgroups/{new_id()}/ci-starts"
    clock.advance(1)
    assert error(admin.browser.post(unknown, json=body)) == (404, {"error": "not_found"})
    assert error(admin.browser.get(unknown, params=query)) == (404, {"error": "not_found"})


def test_the_device_reads_a_start_by_the_role_of_the_organization_apart(checkpoints: Checkpoints) -> None:
    """The hub refused it before ADR-4463, so the controller must not read GitHub for it: it stands in `poll_only`
    alone, which no controller from before knows. One given with a grant in the workgroup stays an ordinary one."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    reviewed(checkpoints, 71)
    made = ask(checkpoints, scene.writer, 71, checks=["e2e"])[1]
    found = device_open(checkpoints)[1]
    assert ([item["id"] for item in found["starts"]], found["poll_only"]) == ([made["id"]], [])
    desk.execute("UPDATE hub.ci_start SET by_admin = true")
    for rerun in (False, True):
        desk.execute("UPDATE hub.ci_start SET rerun = %s", rerun)
        found = device_open(checkpoints)[1]
        assert (found["starts"], found["reruns"], found["automatic"]) == ([], [], [])
        [item] = found["poll_only"]
        assert (item["id"], item["rerun"], item["by_admin"], item["outside"]) == (made["id"], rerun, True, False)


def test_a_duplicate_names_the_workgroup_of_the_open_start_to_its_readers_alone(checkpoints: Checkpoints) -> None:
    """The pull request is linked to tasks of two workgroups, and the start was given in the other one: the refusal
    names that workgroup, whose list shows the start, to an admin, and tells a writer without a grant there nothing of
    it. Red on the old state: neither answer said where the start stands."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    reviewed(checkpoints, 72)
    assert ask(checkpoints, scene.writer, 72)[0] == 200
    elsewhere = _elsewhere(checkpoints)
    desk.execute("UPDATE hub.ci_start SET wg_id = %s", elsewhere)
    assert ask(checkpoints, scene.writer, 72) == _refusal("duplicate")
    assert ask(checkpoints, scene.admin, 72) == _duplicate(checkpoints, elsewhere)


def test_a_member_learns_that_the_archive_holds_their_start(checkpoints: Checkpoints) -> None:
    """A member with a write grant is told `wg_archived`; one who only reads still `wg_write`."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    reviewed(checkpoints, 73)
    desk.execute("UPDATE hub.wg SET archived_seq = 1 WHERE id = %s", str(scene.wg))
    assert ask(checkpoints, scene.writer, 73) == _forbidden("wg_archived")
    assert ask(checkpoints, scene.reader, 73) == _forbidden("wg_write")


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


def test_a_head_the_hub_does_not_keep_stores_no_start_for_anybody(checkpoints: Checkpoints) -> None:
    """The defect of the earlier attempt: an admin's start past the review rule at such a head was stored as an ordinary
    one that waited. Nobody can judge that head, so nothing is stored, also with a clean Review 1 record of it."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    pull(checkpoints, 50)
    review_row(checkpoints, 50, head=NEWER)
    outside(checkpoints, 550, reviewed=True, recorded=NEWER)
    named: dict[str, Any] = {"head_sha": NEWER, "checks": ["e2e"]}
    places: dict[int, dict[str, Any]] = {50: {}, 550: {"repo": OUTSIDE}}
    for number, place in places.items():
        for actor, asked in (
            (scene.admin, {"past_review": True}),
            (scene.admin, {}),
            (scene.writer, {}),
            (scene.writer, {"rerun": True}),
        ):
            assert ask(checkpoints, actor, number, **named, **place, **asked) == _refusal("not_the_head")
    assert desk.rows("SELECT count(*) FROM hub.ci_start") == [(0,)]
    assert set(_audited(checkpoints)) == {("refused", "not_the_head", None)}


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
    `reviewed` a Review 1 record of the head `recorded`; `created` the workgroup whose session created it as its device
    names it (`creation`), None when the hub knows none; its row."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    task, session = checkpoints.outbox.session()
    row, now = new_id(), checkpoints.outbox.hub.clock()
    desk.execute(
        "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,"
        " updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        *(row, str(scene.org), str(scene.wg), OUTSIDE, number, HEAD, task, now, now, now),
    )
    if created is not None:
        creation(checkpoints, number, created, task)
    if reviewed:
        desk.execute(
            "INSERT INTO hub.pull_record (id, org_id, wg_id, pull_id, number, kind, head_sha, session_id, task_id, at,"
            " run, passes, models, blockers, todos, hints) VALUES (%s, %s, %s, %s, %s, 'review', %s, %s, %s, %s, 1, 1,"
            " ARRAY['model-one'], %s, 0, 0)",
            *(new_id(), str(scene.org), str(scene.wg), row, number, recorded, session, task, now, blockers),
        )
    return row


def creation(checkpoints: Checkpoints, number: int, wg: str, task: str, *, source: str = "device") -> None:
    """A session of `wg` created pull request `number` of `OUTSIDE`: its involvement, and the name of its link that the
    device or, with `source`, a member gave it."""
    desk, scene, now = checkpoints.outbox.desk, checkpoints.scene, checkpoints.outbox.hub.clock()
    tag = f"{number}{wg.replace('-', '')}".ljust(42, "a")[:42] + "A"
    desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, 1, %s, %s, %s, 'created', %s, %s, %s)",
        *(new_id(), wg, tag, task, new_id(), "S" * 378 + "Q", now, now),
    )
    desk.execute(
        "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_by, named_at)"
        " VALUES (%s, 1, %s, %s, %s, %s, %s, %s, %s)",
        *(wg, tag, str(scene.org), OUTSIDE, number, source, scene.writer.id if source == "member" else None, now),
    )


def test_a_pull_request_outside_the_core_repositories_starts_its_checks(checkpoints: Checkpoints) -> None:
    desk, writer = checkpoints.outbox.desk, checkpoints.scene.writer
    row = outside(checkpoints, 544, reviewed=True)
    named: dict[str, Any] = {"repo": OUTSIDE}
    assert ask(checkpoints, writer, 544, **named, head_sha=NEWER) == _refusal("not_the_head")
    status, made = ask(checkpoints, writer, 544, **named, checks=["ci"])
    assert (status, made["repo"], made["state"], made["past_review"]) == (200, OUTSIDE, "open", False), made
    assert ask(checkpoints, writer, 544, **named) == _duplicate(checkpoints)
    # with its workgroup and apart, so a controller that does not compare the workgroup never takes it
    found = device_open(checkpoints)[1]
    [item] = found["poll_only"]
    assert (item["id"], item["repo"], item["checks"]) == (made["id"], OUTSIDE, ["ci"])
    assert (item["wg_id"], item["rerun"], item["by_admin"]) == (str(checkpoints.scene.wg), False, False)
    assert (item["outside"], found["starts"]) == (True, [])
    # given by the admin role alone it keeps its workgroup for the comparison: a controller from before `outside` would
    # compare none of a start marked `by_admin` (Review 2 of #4470)
    desk.execute("UPDATE hub.ci_start SET by_admin = true")
    [item] = device_open(checkpoints)[1]["poll_only"]
    assert (item["wg_id"], item["by_admin"], item["outside"]) == (str(checkpoints.scene.wg), False, True)
    # the head pushed over: the start reads so, and its end names it, from the row
    desk.execute("UPDATE hub.pull_record_pull SET head_sha = %s WHERE id = %s", NEWER, row)
    assert device_open(checkpoints)[1]["poll_only"] == []
    assert listed(checkpoints, writer, 544, repo=OUTSIDE)[1]["starts"][0]["state"] == "not_the_head"
    assert device_end(checkpoints, made["id"], "taken") == _refusal("not_the_head")
    desk.execute("UPDATE hub.pull_record_pull SET head_sha = %s WHERE id = %s", HEAD, row)
    assert device_end(checkpoints, made["id"], "taken") == (200, TAKEN)
    desk.execute("UPDATE hub.pull_record_pull SET state = 'closed' WHERE id = %s", row)
    assert ask(checkpoints, writer, 544, **named) == _refusal("not_open")


@pytest.mark.parametrize("recorded", [False, True], ids=["no-record", "merge-blocker"])
def test_an_admin_passes_the_review_rule_outside_too(checkpoints: Checkpoints, recorded: bool) -> None:
    outside(checkpoints, 545, reviewed=recorded, blockers=1)
    named: dict[str, Any] = {"repo": OUTSIDE}
    assert ask(checkpoints, checkpoints.scene.writer, 545, **named) == _refusal("review1_missing")
    status, made = ask(checkpoints, checkpoints.scene.admin, 545, **named, past_review=True)
    assert (status, made["past_review"]) == (200, True), made
    assert [item["id"] for item in device_open(checkpoints)[1]["past_review"]] == [made["id"]]


KINDS: dict[str, tuple[str, dict[str, Any]]] = {
    "ordinary": ("poll_only", {}),
    "past review": ("past_review", {"past_review": True}),
    "rerun": ("poll_only", {"rerun": True}),
}
"""The list of the device's read and the fields of each kind of start."""


@pytest.mark.parametrize("kind", list(KINDS))
def test_a_start_outside_is_given_in_the_workgroup_that_bears_the_checks(checkpoints: Checkpoints, kind: str) -> None:
    """A session of workgroup A created the pull request and one of B pushed to it: the row is B's, the checks are
    charged to A's session. The refusal names A to whoever may read it."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    name, fields = KINDS[kind]
    actor = scene.admin if kind == "past review" else scene.writer
    elsewhere = _elsewhere(checkpoints)
    row = outside(checkpoints, 548, reviewed=kind == "ordinary", created=elsewhere)
    asked = {"repo": OUTSIDE, "checks": ["ci"], **fields}
    told = {"wg_id": elsewhere} if actor is scene.admin else {}
    assert ask(checkpoints, actor, 548, **asked) == _refusal("other_workgroup", **told)
    assert desk.rows("SELECT count(*) FROM hub.ci_start") == [(0,)]
    assert _audited(checkpoints) == [("refused", "other_workgroup", None)]
    # the other direction: the scene's workgroup created it, and the row moved to the other one with a push
    desk.execute("UPDATE hub.pr_link_pull SET wg_id = %s", str(scene.wg))
    desk.execute("UPDATE hub.pr_involvement SET wg_id = %s", str(scene.wg))
    desk.execute("UPDATE hub.pull_record_pull SET wg_id = %s WHERE id = %s", elsewhere, row)
    status, made = ask(checkpoints, actor, 548, **asked)
    assert status == 200, made
    [item] = device_open(checkpoints)[1][name]
    assert (item["id"], item["wg_id"]) == (made["id"], str(scene.wg))
    assert item.get("rerun", False) is (kind == "rerun")


def test_a_row_without_a_creation_is_started_in_the_workgroup_of_its_task(checkpoints: Checkpoints) -> None:
    """The hub knows no creating session: the task the row names decides for a member, which is the hub's guess of who
    bears the checks. A name a member gave the link by hand proves no creation (`agent_hub.automerge.admins`)."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    elsewhere = _elsewhere(checkpoints)
    row = outside(checkpoints, 551, reviewed=True)
    task = checkpoints.outbox.session()[0]
    creation(checkpoints, 551, elsewhere, task, source="member")
    assert ask(checkpoints, scene.writer, 551, repo=OUTSIDE)[0] == 200
    desk.execute("UPDATE hub.pull_record_pull SET wg_id = %s WHERE id = %s", elsewhere, row)
    # the writer may not read that workgroup, so the answer does not name it
    assert ask(checkpoints, scene.writer, 551, repo=OUTSIDE) == _refusal("other_workgroup")


def test_an_admin_names_the_workgroup_while_the_hub_knows_no_creation(checkpoints: Checkpoints) -> None:
    """Review 2 of #4405: without a device's word of the creating session the row's task is only the hub's guess of
    who bears the checks. Where the controller charges another workgroup, a start in the guessed one ended
    `other_workgroup` there and one in the charged one was refused here, for an admin too, with an answer that led back
    to the first. The admin now names the workgroup and the controller compares it; a member stays refused, and a
    known creation decides for everybody as before."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    elsewhere = _elsewhere(checkpoints)
    row = outside(checkpoints, 552, reviewed=True)
    desk.execute("UPDATE hub.pull_record_pull SET wg_id = %s WHERE id = %s", elsewhere, row)
    assert ask(checkpoints, scene.writer, 552, repo=OUTSIDE) == _refusal("other_workgroup")
    assert desk.rows("SELECT count(*) FROM hub.ci_start") == [(0,)]
    # Review 2 of #5342, the row unchanged: the admin, who holds no grant in the row's workgroup, starts there first,
    # and that workgroup does not bear the checks. Its open start is none for the one the admin then gives in the
    # workgroup they name, where they write; it was a duplicate for an hour while the mark alone decided
    body = {"repo": OUTSIDE, "number": 552, "head_sha": HEAD, "checks": ["ci"]}
    checkpoints.outbox.hub.clock.advance(1)
    status, first = error(scene.admin.browser.post(f"/v1/workgroups/{elsewhere}/ci-starts", json=body))
    assert status == 200, first
    status, made = ask(checkpoints, scene.admin, 552, repo=OUTSIDE, checks=["ci"])
    assert status == 200, made
    found = {item["id"]: item for item in device_open(checkpoints)[1]["poll_only"]}
    item = found[made["id"]]
    assert (item["wg_id"], item["outside"]) == (str(scene.wg), True)
    # Review 2 of #5095: the admin also writes in the workgroup they named, and the start was stored as a member's, so
    # it made the start of the workgroup that bears the checks a duplicate for an hour. It is the role's alone: stored
    # and audited so, its repetition in the same workgroup is a duplicate, and the workgroup the hub takes for the
    # bearer starts beside it
    assert desk.rows("SELECT by_admin FROM hub.ci_start ORDER BY created_at") == [(True,), (True,)]
    marked = "SELECT detail->>'by_admin' FROM hub.audit WHERE action = %s AND detail->>'event' = 'requested'"
    assert desk.rows(marked, store.AUDIT) == [("true",), ("true",)]
    assert ask(checkpoints, scene.admin, 552, repo=OUTSIDE, checks=["ci"]) == _duplicate(checkpoints)
    desk.execute("UPDATE hub.pull_record_pull SET wg_id = %s WHERE id = %s", str(scene.wg), row)
    status, beside = ask(checkpoints, scene.writer, 552, repo=OUTSIDE, checks=["ci"])
    assert status == 200, beside
    outside(checkpoints, 553, reviewed=True, created=elsewhere)
    assert ask(checkpoints, scene.admin, 553, repo=OUTSIDE) == _refusal("other_workgroup", wg_id=elsewhere)


def test_a_named_start_past_the_review_rule_is_no_repetition_of_the_ordinary_one(checkpoints: Checkpoints) -> None:
    """Review 2 of #5342 at `92353989`: the admin names the workgroup past the review rule for one check, and the Review
    1 passes while that start is open. The ordinary start of another check in the same workgroup was a duplicate for an
    hour, since the comparison of the named workgroup took the start past the rule for its repetition; develop takes it.
    The repetition of the ordinary start stays a duplicate."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    row = outside(checkpoints, 554)
    desk.execute("UPDATE hub.pull_record_pull SET wg_id = %s WHERE id = %s", _elsewhere(checkpoints), row)
    status, past = ask(checkpoints, scene.admin, 554, repo=OUTSIDE, checks=["ci"], past_review=True)
    assert (status, past["past_review"]) == (200, True), past
    [(task,)] = desk.rows("SELECT task_id::text FROM hub.pull_record_pull WHERE id = %s", row)
    [(session,)] = desk.rows("SELECT id::text FROM hub.session WHERE task_id = %s LIMIT 1", task)
    desk.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, pull_id, number, kind, head_sha, session_id, task_id, at,"
        " run, passes, models, blockers, todos, hints) VALUES (%s, %s, %s, %s, %s, 'review', %s, %s, %s, %s, 1, 1,"
        " ARRAY['model-one'], 0, 0, 0)",
        *(new_id(), str(scene.org), str(scene.wg), row, 554, HEAD, session, task, checkpoints.outbox.hub.clock()),
    )
    status, made = ask(checkpoints, scene.admin, 554, repo=OUTSIDE, checks=["lint"])
    assert (status, made["past_review"]) == (200, False), made
    assert desk.rows("SELECT past_review, by_admin FROM hub.ci_start ORDER BY created_at") == [
        (True, True),
        (False, True),
    ]
    assert ask(checkpoints, scene.admin, 554, repo=OUTSIDE, checks=["lint"]) == _duplicate(checkpoints)


def test_a_named_start_where_the_admin_does_not_write_repeats_every_open_start(checkpoints: Checkpoints) -> None:
    """Review 1 of #5342 at `b72c2618`: the admin names a workgroup they hold no grant in, so the role alone lets them
    start there. Every open start of the head is its repetition, as before the mark: the ordinary one of the workgroup
    the hub takes for the bearer, and the one past the review rule once the Review 1 is there."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    elsewhere = _elsewhere(checkpoints)
    path = f"/v1/workgroups/{elsewhere}/ci-starts"
    outside(checkpoints, 555, reviewed=True)
    assert ask(checkpoints, scene.writer, 555, repo=OUTSIDE, checks=["ci"])[0] == 200
    checkpoints.outbox.hub.clock.advance(1)
    body = {"repo": OUTSIDE, "number": 555, "head_sha": HEAD, "checks": ["lint"]}
    assert error(scene.admin.browser.post(path, json=body)) == _duplicate(checkpoints)
    row = outside(checkpoints, 556)
    status, past = ask(checkpoints, scene.admin, 556, repo=OUTSIDE, checks=["ci"], past_review=True)
    assert (status, past["past_review"]) == (200, True), past
    [(task,)] = desk.rows("SELECT task_id::text FROM hub.pull_record_pull WHERE id = %s", row)
    [(session,)] = desk.rows("SELECT id::text FROM hub.session WHERE task_id = %s LIMIT 1", task)
    desk.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, pull_id, number, kind, head_sha, session_id, task_id, at,"
        " run, passes, models, blockers, todos, hints) VALUES (%s, %s, %s, %s, %s, 'review', %s, %s, %s, %s, 1, 1,"
        " ARRAY['model-one'], 0, 0, 0)",
        *(new_id(), str(scene.org), str(scene.wg), row, 556, HEAD, session, task, checkpoints.outbox.hub.clock()),
    )
    checkpoints.outbox.hub.clock.advance(1)
    assert error(scene.admin.browser.post(path, json=body | {"number": 556})) == _duplicate(checkpoints)
    assert desk.rows("SELECT count(*) FROM hub.ci_start WHERE wg_id = %s", elsewhere) == [(0,)]


def test_the_operation_of_a_session_never_names_the_workgroup(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any]
) -> None:
    """Review 2 of #5095: while the hub knows no creation, the role of the organization lets an admin name the
    workgroup. The rerun a session orders for that admin (`ci.rerun`) has its task's workgroup alone and is not borne
    there, so `create` answers it `not_found` and stores nothing; neither is a member's start, nor any start once a
    device named the creating session."""
    scene = checkpoints.scene
    org, admin, writer = UUID(str(scene.org)), UUID(str(scene.admin.id)), UUID(str(scene.writer.id))
    found = store.Pull("open", HEAD, None, None, linked=False, creator_known=False)
    borne = [
        store._borne(owner, admin, org, found, rerun=rerun, session=session)
        for rerun in (False, True)
        for session in (False, True)
    ]
    assert borne == [True, False, True, False]
    assert not store._borne(owner, writer, org, found, rerun=False, session=False)
    assert not store._borne(owner, admin, org, replace(found, creator_known=True), rerun=False, session=False)
    owner.rollback()


def test_the_named_start_runs_a_check_again_and_its_refusal_carries_the_mark(checkpoints: Checkpoints) -> None:
    """Review 1 of #5342 at `015a3853`: the start an admin gives in the workgroup they name is the role's alone in
    every direction. A refusal after the mark says so in its audit row; its rerun is stored so, its repetition is a
    duplicate, and the workgroup the hub takes for the bearer runs the check again beside it (`OPEN_RERUN`)."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    row = outside(checkpoints, 557, reviewed=True)
    desk.execute("UPDATE hub.pull_record_pull SET wg_id = %s WHERE id = %s", _elsewhere(checkpoints), row)
    named: dict[str, Any] = {"repo": OUTSIDE, "checks": ["ci"]}
    assert ask(checkpoints, scene.admin, 557, **named, head_sha=NEWER) == _refusal("not_the_head")
    status, again = ask(checkpoints, scene.admin, 557, **named, rerun=True)
    assert (status, again["state"]) == (200, "open"), again
    assert ask(checkpoints, scene.admin, 557, **named, rerun=True) == _duplicate(checkpoints)
    status, other = ask(checkpoints, scene.admin, 557, repo=OUTSIDE, checks=["lint"], rerun=True)
    assert status == 200, other
    assert desk.rows("SELECT rerun, by_admin FROM hub.ci_start ORDER BY created_at") == [(True, True), (True, True)]
    refused = (
        "SELECT detail->>'reason', detail->>'by_admin' FROM hub.audit WHERE action = %s"
        " AND detail->>'event' = 'refused' ORDER BY seq"
    )
    assert desk.rows(refused, store.AUDIT) == [("not_the_head", "true"), ("duplicate", "true")]
    [item] = [item for item in device_open(checkpoints)[1]["poll_only"] if item["id"] == again["id"]]
    assert (item["wg_id"], item["rerun"], item["outside"]) == (str(scene.wg), True, True)
    desk.execute("UPDATE hub.pull_record_pull SET wg_id = %s WHERE id = %s", str(scene.wg), row)
    status, beside = ask(checkpoints, scene.writer, 557, **named, rerun=True)
    assert status == 200, beside


def test_past_the_review_rule_a_start_of_any_workgroup_repeats_the_named_one(checkpoints: Checkpoints) -> None:
    """Review 1 of #5342 at `92353989`, ADR-4463 point 2: past the review rule every open start past the rule of the
    head is a duplicate, also one the role alone gave in another workgroup, for the admin who names the workgroup they
    write in as for everybody. The row is of the other workgroup (Review 1 of #5834), so the first start is given where
    the hub takes the bearer to be and the second is the named one; the ordinary start in the same place is none
    (`test_an_admin_names_the_workgroup_while_the_hub_knows_no_creation`)."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    elsewhere = _elsewhere(checkpoints)
    row = outside(checkpoints, 558)
    desk.execute("UPDATE hub.pull_record_pull SET wg_id = %s WHERE id = %s", elsewhere, row)
    body = {"repo": OUTSIDE, "number": 558, "head_sha": HEAD, "checks": ["ci"], "past_review": True}
    checkpoints.outbox.hub.clock.advance(1)
    status, first = error(scene.admin.browser.post(f"/v1/workgroups/{elsewhere}/ci-starts", json=body))
    assert (status, first["past_review"]) == (200, True), first
    asked: dict[str, Any] = {"repo": OUTSIDE, "checks": ["lint"], "past_review": True}
    assert ask(checkpoints, scene.admin, 558, **asked) == _duplicate(checkpoints, elsewhere)
    assert desk.rows("SELECT wg_id::text FROM hub.ci_start") == [(elsewhere,)]


@pytest.mark.parametrize("reason", ["other_workgroup", "not_from_session"])
def test_the_controller_refuses_a_start_whose_workgroup_does_not_bear_the_checks(
    checkpoints: Checkpoints, reason: str
) -> None:
    """The controller alone attributes the head's run; it ends the start with its reason, which the person reads."""
    writer = checkpoints.scene.writer
    outside(checkpoints, 549, reviewed=True)
    made = ask(checkpoints, writer, 549, repo=OUTSIDE, checks=["ci"])[1]
    ended = {"state": "refused", "automatic": False}
    assert device_end(checkpoints, made["id"], "refused", reason) == (200, ended)
    [shown] = listed(checkpoints, writer, 549, repo=OUTSIDE)[1]["starts"]
    assert (shown["state"], shown["reason"]) == ("refused", reason)
    assert _audited(checkpoints)[-1] == ("refused", reason, None)


def test_a_controller_that_does_not_serve_the_repository_says_so(checkpoints: Checkpoints) -> None:
    """The start stays open, because another controller may serve the repository, and reads `unserved` at once; the
    report given again changes and audits nothing, and the other controller still takes it."""
    writer = checkpoints.scene.writer
    outside(checkpoints, 552, reviewed=True)
    made = ask(checkpoints, writer, 552, repo=OUTSIDE, checks=["ci"])[1]
    assert made["unserved"] is False
    for _ in range(2):
        told = device_end(checkpoints, made["id"], "refused", "repository_not_served")
        assert told == (200, {"state": "open", "automatic": False})
    assert _audited(checkpoints)[1:] == [("refused", "repository_not_served", None)]
    [shown] = listed(checkpoints, writer, 552, repo=OUTSIDE)[1]["starts"]
    assert (shown["state"], shown["unserved"], shown["reason"], shown["device_id"]) == ("open", True, None, None)
    assert [item["id"] for item in device_open(checkpoints)[1]["poll_only"]] == [made["id"]]
    assert device_end(checkpoints, made["id"], "taken") == (200, TAKEN)
    assert device_end(checkpoints, made["id"], "refused", "repository_not_served") == _refusal("ended")


def test_a_start_that_waits_for_the_poll_says_for_what(checkpoints: Checkpoints) -> None:
    """The controller follows no head for the start (KONZEPT E-93): it reports what it waits for, the start
    stays open and reads so, the same report again changes nothing, and taking the start clears it."""
    scene = checkpoints.scene
    pull(checkpoints, 74)
    made = ask(checkpoints, scene.admin, 74, past_review=True)[1]
    assert made["waiting"] is None
    opened = {"state": "open", "automatic": False}
    [reason] = store.WAITING
    for _ in range(2):  # the second one repeats a lost answer
        assert device_end(checkpoints, made["id"], "refused", reason) == (200, opened)
        [shown] = listed(checkpoints, scene.writer, 74)[1]["starts"]
        assert (shown["state"], shown["waiting"], shown["reason"], shown["device_id"]) == ("open", reason, None, None)
    assert _audited(checkpoints)[1:] == [("refused", reason, None)]
    assert [item["id"] for item in device_open(checkpoints)[1]["past_review"]] == [made["id"]]
    assert device_end(checkpoints, made["id"], "taken") == (200, TAKEN)
    [shown] = listed(checkpoints, scene.writer, 74)[1]["starts"]
    assert (shown["state"], shown["waiting"]) == ("taken", None)
    assert device_end(checkpoints, made["id"], "refused", store.WAITING[0]) == _refusal("ended")


@pytest.mark.parametrize("now", ["closed", "pushed over", "back"])
def test_a_pull_request_the_controller_saw_leave_ends_the_start_for_good(checkpoints: Checkpoints, now: str) -> None:
    """Whatever the hub's records say of the pull request by then, also when it is open at the same head again: closing
    ended what was passed over, so the start is never handed out again. Red on the old state: the reason was unknown,
    and the reopened pull request got its start back."""
    scene = checkpoints.scene
    pull(checkpoints, 75)
    made = ask(checkpoints, scene.admin, 75, past_review=True)[1]
    if now == "closed":
        set_pull(checkpoints, 75, state="closed")
    elif now == "pushed over":
        set_pull(checkpoints, 75, head_sha=NEWER)
    ended = {"state": "refused", "automatic": False}
    for _ in range(2):  # the second one repeats a lost answer
        assert device_end(checkpoints, made["id"], "refused", store.PULL_LEFT) == (200, ended)
    set_pull(checkpoints, 75, state="open", head_sha=HEAD)
    assert device_end(checkpoints, made["id"], "refused", store.PULL_LEFT) == (200, ended)
    assert device_open(checkpoints)[1]["past_review"] == []
    [shown] = listed(checkpoints, scene.writer, 75)[1]["starts"]
    assert (shown["state"], shown["reason"]) == ("refused", store.PULL_LEFT)
    assert _audited(checkpoints)[-1] == ("refused", store.PULL_LEFT, None)
    assert ask(checkpoints, scene.admin, 75, past_review=True)[0] == 200  # a new order starts it again


def test_a_pull_request_the_hub_keeps_is_never_unknown(checkpoints: Checkpoints) -> None:
    """Each kept one is refused with what is wrong, for an admin as well; `404` is left for one nobody keeps."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    reviewed(checkpoints, 60)
    unled(checkpoints, 61, like=60)
    for actor in (scene.writer, scene.admin):
        assert ask(checkpoints, actor, 61) == _refusal("no_task")
        assert ask(checkpoints, actor, 999) == (404, {"error": "not_found"})
        assert ask(checkpoints, actor, 999, repo=OUTSIDE) == (404, {"error": "not_found"})
    desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", repo_id(checkpoints))
    for actor in (scene.writer, scene.admin):
        assert ask(checkpoints, actor, 60) == _refusal("not_coordinated")
    # a repository the organization lists is never judged by a row its tasks left behind
    outside(checkpoints, 546, reviewed=True)
    desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, coordinated) VALUES (%s, %s, %s, now(), true)",
        *(new_id(), str(scene.org), OUTSIDE),
    )
    assert ask(checkpoints, scene.writer, 546, repo=OUTSIDE) == (404, {"error": "not_found"})


@pytest.mark.parametrize("why", ["pushed over", "closed", "not taken for an hour"])
def test_an_outdated_start_outside_ends_with_its_reason(checkpoints: Checkpoints, why: str) -> None:
    desk = checkpoints.outbox.desk
    row = outside(checkpoints, 553, reviewed=True)
    made = ask(checkpoints, checkpoints.scene.writer, 553, repo=OUTSIDE)[1]
    assert jobs.end_outdated(context_of(checkpoints)) == 0
    if why == "pushed over":
        desk.execute("UPDATE hub.pull_record_pull SET head_sha = %s WHERE id = %s", NEWER, row)
    elif why == "closed":
        desk.execute("UPDATE hub.pull_record_pull SET state = 'merged' WHERE id = %s", row)
    else:
        older = timedelta(seconds=store.OPEN_FOR_S + 1)
        desk.execute("UPDATE hub.ci_start SET created_at = created_at - %s", older)
    state = {"pushed over": "not_the_head", "closed": "not_open"}.get(why, "expired")
    assert jobs.end_outdated(context_of(checkpoints)) == 1
    assert desk.rows("SELECT state FROM hub.ci_start WHERE id = %s", made["id"]) == [(state,)]


BEFORE = {
    "open": (
        "SELECT s.id, s.org_id, s.wg_id, s.repo, s.number, s.head_sha, s.checks, s.actor_id, s.state, s.reason,"
        " s.created_at, s.ended_at, s.device_id, s.rerun, EXISTS (SELECT 1 FROM hub.operation o WHERE o.id = s.id)"
        " FROM hub.ci_start s JOIN hub.core_repo r ON r.org_id = s.org_id AND r.full_name = s.repo"
        " AND r.unlisted_at IS NULL AND r.coordinated"
        " JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = s.number AND p.state = 'open'"
        " AND p.head_sha = s.head_sha WHERE s.wg_id = ANY(%s::uuid[]) AND s.state = 'open' AND s.created_at > %s"
        " ORDER BY s.actor_id IS NULL, CASE WHEN s.actor_id IS NOT NULL THEN row_number() OVER"
        " (PARTITION BY s.wg_id, s.actor_id IS NULL ORDER BY s.created_at, s.id) END, s.created_at, s.id LIMIT %s"
    ),
    "outdated": (
        "SELECT s.id FROM hub.ci_start s WHERE s.state = 'open' AND (s.created_at <= %s"
        " OR (SELECT p.state || ' ' || p.head_sha FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id"
        " AND p.number = s.number WHERE r.org_id = s.org_id AND r.full_name = s.repo AND r.unlisted_at IS NULL"
        " AND r.coordinated) IS DISTINCT FROM 'open ' || s.head_sha)"
        " ORDER BY s.wg_id, s.created_at, s.id LIMIT %s"
    ),
    "insert": (
        "INSERT INTO hub.ci_start (id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state, created_at,"
        " rerun) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'open', %s, %s) RETURNING id, org_id, wg_id,"
        " repo, number, head_sha, checks, actor_id, state, reason, created_at, ended_at, device_id"
    ),
    "end": (
        "UPDATE hub.ci_start s SET state = %s, reason = %s, ended_at = %s, device_id = %s FROM hub.core_repo r"
        " JOIN hub.core_pull p ON p.repo_id = r.id WHERE s.id = %s AND s.wg_id = ANY(%s::uuid[]) AND s.state = 'open'"
        " AND s.created_at > %s AND r.org_id = s.org_id AND r.full_name = s.repo AND r.unlisted_at IS NULL"
        " AND r.coordinated AND p.number = s.number AND p.state = 'open' AND p.head_sha = s.head_sha"
        " RETURNING s.id, s.org_id, s.wg_id, s.repo, s.number, s.head_sha, s.checks, s.actor_id, s.state, s.reason,"
        " s.created_at, s.ended_at, s.device_id"
    ),
    "end outdated": "UPDATE hub.ci_start SET state = %s, ended_at = %s WHERE id = %s AND state = 'open'",
}
"""The statements of the hub before this change on `hub.ci_start` (`agent_hub.cistart.store` at `f072d3aaf5`:
`OPEN_OF_WGS`, `OUTDATED`, `INSERT`, `END`, `END_OUTDATED`)."""


def test_the_hub_before_this_change_runs_beside_the_new_starts(checkpoints: Checkpoints) -> None:
    """After a rollback, or beside a newer hub: it hands no start outside the core repositories to a controller and ends
    it, reads an admin's start past the review rule as an ordinary one, which the controller holds for the Review 1, and
    writes as before."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    pull(checkpoints, 70)
    past = ask(checkpoints, scene.admin, 70, past_review=True)[1]["id"]
    outside(checkpoints, 570, reviewed=True)
    beyond = ask(checkpoints, scene.writer, 570, repo=OUTSIDE)[1]["id"]
    now = checkpoints.outbox.hub.clock()
    since = now - timedelta(seconds=store.OPEN_FOR_S)
    assert [str(row[0]) for row in desk.rows(BEFORE["open"], [str(scene.wg)], since, 100)] == [past]
    assert [str(row[0]) for row in desk.rows(BEFORE["outdated"], since, 100)] == [beyond]
    wrote = (new_id(), str(scene.org), str(scene.wg), "dfxswiss/agent", 70, HEAD, ["e2e"], scene.writer.id, now, True)
    [(made, *_)] = desk.rows(BEFORE["insert"], *wrote)
    kept = desk.rows("SELECT past_review, unserved_by FROM hub.ci_start WHERE id = %s", made)
    assert kept == [(False, None)]
    # its ends on the migrated table and under the widened check of the reason
    ends = ((str(made), "taken", None, 1), (past, "refused", "unknown_check", 1), (beyond, "taken", None, 0))
    for ident, state, reason, ended in ends:
        found = desk.rows(BEFORE["end"], state, reason, now, new_id(), ident, [str(scene.wg)], since)
        assert [(str(row[0]), row[8], row[9]) for row in found] == [(ident, state, reason)] * ended
    desk.execute(BEFORE["end outdated"], "expired", now, beyond)
    ended_so = desk.rows("SELECT state, reason FROM hub.ci_start WHERE id = %s", beyond)
    assert ended_so == [("expired", None)]
    # the ends of the new hub stand beside them: the reason the old check refused
    again = new_id()
    desk.rows(BEFORE["insert"], again, *wrote[1:])
    assert device_end(checkpoints, again, "refused", "other_workgroup")[0] == 200
    assert desk.rows(BEFORE["open"], [str(scene.wg)], since, 100) == []
