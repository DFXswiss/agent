"""U-HUB-contexts (contracts/changes/PULLS-LINKS-FRAME.md): the live frame `pr_links` says to the readers of a
workgroup that its stored lists or figures changed, after the commit that changed them and only then; and the events the
contract names begin the pass of the job `contexts.link_states` at once, without its interval (KONZEPT E-105)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from threading import Event
from typing import Any
from uuid import UUID, uuid4

import pytest

from agent_hub.contexts import jobs, linkstates, watch
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.device.features import GITHUB_ENABLEMENT
from agent_hub.merging import requests as merge_requests
from agent_hub.pulls import handoff, linked
from agent_hub.sessions import taskstate
from agent_hub.sessions.effects import Effects
from agent_hub.stream import publish
from agent_hub.tasks import completion, hub_outcomes
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.automerge import test_merge_orders as merge_orders
from tests.platform.hub.contexts import test_hub_booking as booking
from tests.platform.hub.contexts import test_merge_obligations as owed
from tests.platform.hub.contexts import test_pr_involvement as involved
from tests.platform.hub.contexts import test_pr_link_same as rotated
from tests.platform.hub.contexts import test_pr_watch
from tests.platform.hub.contexts import test_pr_watch_bound as watch_bound
from tests.platform.hub.contexts import test_pr_watch_pull as watch_pull
from tests.platform.hub.contexts.support import (
    INVOLVED,
    Checkpoints,
    auto_state,
    error,
    job_context,
    link_pass,
    merge_account,
    stored_states,
    tied,
)
from tests.platform.hub.contexts.test_hub_outcomes import MERGED_AT
from tests.platform.hub.contexts.test_pr_link_states import page, state_of, tags, watched
from tests.platform.hub.contexts.test_pr_links import OTHER, TAG
from tests.platform.hub.contexts.test_pr_links import post as device_link
from tests.platform.hub.contexts.test_pr_outcomes import item, report
from tests.platform.hub.contexts.test_pr_stale_people import BODY, path, put_person, tag
from tests.platform.hub.contexts.test_pr_stale_people import linked as made
from tests.platform.hub.contexts.test_pr_watch_pull import CoreOrg, bound, core_org
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id

__all__ = ["core_org"]


@pytest.fixture(autouse=True)
def nothing_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    """No link another test of this process left to the next pass."""
    monkeypatch.setattr(linkstates, "ASKED", linkstates.Asked())
    monkeypatch.setattr(linkstates, "UNNAMED", Event())


@pytest.fixture
def woken(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The jobs the stored states' `wake` began."""
    found: list[str] = []
    monkeypatch.setattr(linkstates, "wake_job", found.append)
    return found


def told(published: publish.MemoryPublisher) -> list[publish.Published]:
    """The frames `pr_links` sent since the last call."""
    found = [entry for entry in published.items() if entry.frame == linkstates.FRAME]
    published.clear()
    return found


def one(checkpoints: Checkpoints) -> list[publish.Published]:
    """One frame, for the readers of the workgroup alone."""
    org, wg = str(checkpoints.scene.org), str(checkpoints.scene.wg)
    audience = publish.Audience("org", UUID(org))
    return [publish.Published(audience, linkstates.FRAME, {"org_id": org, "wg_id": wg}, UUID(wg))]


def test_a_pass_tells_a_changed_list_once_and_nothing_else(
    checkpoints: Checkpoints, published: publish.MemoryPublisher
) -> None:
    """A new state, then nothing, then a newer check of the same watch state, which the row shows and no list takes."""
    task, _session = checkpoints.outbox.session()
    first, second = made(checkpoints, task, 1), made(checkpoints, task, 2)
    stored_states(checkpoints)
    assert told(published) == one(checkpoints)
    assert link_pass(checkpoints) == 0
    assert told(published) == []
    watched(checkpoints, first, "clean")
    link_pass(checkpoints)
    assert told(published) == one(checkpoints)
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.pr_link_watch SET checked_at = checked_at - interval '1 second'")
    assert link_pass(checkpoints) == 1
    assert told(published) == []
    desk.execute("UPDATE hub.pr_link_pull SET state = 'merged' WHERE tag = %s", second)
    link_pass(checkpoints)
    assert told(published) == one(checkpoints)
    assert tags(page(checkpoints, state="open")) == [first]


def test_another_reason_of_an_untold_conflict_is_told_once_and_a_newer_check_is_not(
    checkpoints: Checkpoints, published: publish.MemoryPublisher
) -> None:
    """Neither the state nor a figure changes with the reason, so the frame has to follow the stored row itself; a
    report that only checked again stores its time and says nothing."""
    test_pr_watch.scene(checkpoints)
    assert test_pr_watch.report(checkpoints, test_pr_watch.item(reason="identity"))[0] == 200
    watch_bound.later(checkpoints, watch.BOUND_S)
    assert test_pr_watch.report(checkpoints, test_pr_watch.item(reason="identity"))[0] == 200
    stored_states(checkpoints)
    told(published)

    def reason() -> str:
        [row] = checkpoints.outbox.desk.rows("SELECT shown->'untold'->>'reason' FROM hub.pr_link_state")
        return str(row[0])

    assert reason() == "identity"
    for frames in (1, 0):
        assert test_pr_watch.report(checkpoints, test_pr_watch.item(reason="pending"))[0] == 200
        assert link_pass(checkpoints) == 1
        assert (reason(), told(published)) == ("pending", one(checkpoints) * frames)


READ = {"source": "hub", "code": "forbidden", "status": 403, "at": "2026-12-31T10:00:00.000Z", "remaining": 10}
SHOWN: dict[str, Any] = {
    "watch": {
        "state": "conflict",
        "checked_at": "2026-12-31T10:00:00.000Z",
        "conflict_since": "2026-12-31T09:00:00.000Z",
        "told_at": None,
        "current": True,
    },
    "untold": {"since": "2026-12-31T09:00:00.000Z", "basis": "conflict", "reason": "reader", "read": READ},
}
LATER = "2026-12-31T11:00:00.000Z"


@pytest.mark.parametrize(
    ("part", "change", "counts"),
    [
        ("watch", {"state": "clean"}, True),
        ("watch", {"conflict_since": LATER}, True),
        ("watch", {"current": False}, True),
        ("watch", {"checked_at": LATER}, False),
        ("untold", {"reason": "pending"}, True),
        ("untold", {"basis": "read"}, True),
        ("untold", {"read": {**READ, "code": "throttled"}}, True),
        ("untold", {"read": {**READ, "status": 500}}, True),
        ("untold", {"since": LATER}, False),
        ("untold", {"read": {**READ, "at": LATER, "remaining": 9, "reset_at": LATER}}, False),
        ("watch", None, True),
        ("untold", None, True),
    ],
)
def test_the_frame_follows_what_a_row_means_and_not_its_times(
    checkpoints: Checkpoints,
    published: publish.MemoryPublisher,
    monkeypatch: pytest.MonkeyPatch,
    *,
    part: str,
    change: dict[str, Any] | None,
    counts: bool,
) -> None:
    """The fields the contract counts, each alone, of an ended link: no figure and no filter takes any of them."""
    task, _session = checkpoints.outbox.session()
    link = made(checkpoints, task, 1, outcome="merged")
    facts = {**SHOWN, "auto_merge": None, "obligation": None}
    monkeypatch.setattr(linkstates, "shown_of", lambda *_args: {(1, link): facts})
    link_pass(checkpoints)
    told(published)
    facts = {**facts, part: None if change is None else {**SHOWN[part], **change}}
    assert link_pass(checkpoints) == 1
    assert told(published) == one(checkpoints) * counts


def test_a_pass_over_many_changed_rows_tells_once_for_each_transaction(
    checkpoints: Checkpoints, published: publish.MemoryPublisher
) -> None:
    task, _session = checkpoints.outbox.session()
    links = [made(checkpoints, task, number) for number in range(1, 501)]
    for link in links:
        watched(checkpoints, link, "conflict")
    stored_states(checkpoints)
    told(published)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.pr_link_watch SET conflict_since = conflict_since + interval '1 minute'"
    )
    assert link_pass(checkpoints) == len(links)
    assert told(published) == one(checkpoints) * (len(links) // linkstates.CHUNK)


def test_a_figure_that_changes_without_a_row_is_told(
    checkpoints: Checkpoints, published: publish.MemoryPublisher
) -> None:
    """A link that went with something else leaves no row to compare: the pass finds the figure."""
    task, _session = checkpoints.outbox.session()
    first = made(checkpoints, task, 1)
    made(checkpoints, task, 2)
    stored_states(checkpoints)
    told(published)
    checkpoints.outbox.desk.execute("DELETE FROM hub.pr_link WHERE tag = %s", first)
    assert link_pass(checkpoints) == 0
    assert told(published) == one(checkpoints)
    assert page(checkpoints, state="open")["counts"]["open"] == 1
    link_pass(checkpoints)
    assert told(published) == []


@pytest.mark.parametrize("outcome", ["merged", "closed"])
def test_the_list_answers_the_reported_end_when_its_frame_arrives(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    """Every read that begins with the frame has the end: the total, the figure and the rows."""
    _task, session = checkpoints.outbox.session()
    for link in (TAG, OTHER):
        assert device_link(checkpoints, session, tag=link)[0] == 200
    stored_states(checkpoints)
    seen: list[tuple[Any, Any, list[str]]] = []

    class Reading(publish.MemoryPublisher):
        def publish(self, item: publish.Published) -> None:
            if item.frame == linkstates.FRAME:
                listing = page(checkpoints, state="open", total="true")
                seen.append((listing["total"], listing["counts"]["open"], tags(listing)))

    before = publish.set_publisher(Reading())
    try:
        assert report(checkpoints, item(session, outcome))[0] == 200
    finally:
        publish.set_publisher(before)
    assert seen == [(1, 1, [OTHER])]


def test_every_change_of_a_member_is_told_after_it_is_stored(
    checkpoints: Checkpoints, published: publish.MemoryPublisher
) -> None:
    task, _session = checkpoints.outbox.session()
    scene = checkpoints.scene
    writer, place = scene.writer.browser, path(checkpoints)
    merge_account(checkpoints)
    link = made(checkpoints, task, 1)
    tied(checkpoints, link)
    auto_state(checkpoints, link, "waiting", "checks")
    stored_states(checkpoints)
    switch = f"/v1/workgroups/{scene.wg}/auto-merge"
    account = scene.admin.browser.get(switch).json()["identity_id"]
    name = {"items": [{"epoch": 1, "tag": tag(2), "repo": "example-org/example-repo", "number": 2}]}
    changes: list[tuple[str, Callable[[], int]]] = [
        (
            "made",
            lambda: error(writer.post(place, json={"epoch": 1, "tag": tag(2), "sealed": BODY, "task_id": task}))[0],
        ),
        ("named", lambda: error(writer.post(f"{place}/pulls", json=name))[0]),
        ("assigned", lambda: put_person(checkpoints, link, scene.reader.id)[0]),
        ("auto-merge", lambda: error(writer.put(f"{place}/1/{link}/auto-merge", json={"setting": "off"}))[0]),
        (
            "switch",
            lambda: error(scene.admin.browser.put(switch, json={"enabled": False, "identity_id": account}))[0],
        ),
        ("removed", lambda: error(writer.delete(f"{place}/1/{tag(2)}"))[0]),
    ]
    told(published)
    for what, change in changes:
        assert change() in (200, 201), what
        assert told(published) == one(checkpoints), what
        if what != "removed":  # the same request again changes nothing
            assert change() in (200, 201), what
            assert told(published) == [], what


def test_links_marked_same_are_told_once(
    checkpoints: Checkpoints, fleet: Fleet, published: publish.MemoryPublisher
) -> None:
    ops = Ops(checkpoints.outbox, fleet)
    assert rotated.link(ops, ops.session()[1], 1)[0] == 200
    rotated.rotate(ops, 2)
    assert rotated.link(ops, ops.session()[1], 2)[0] == 200
    stored_states(checkpoints)
    told(published)
    body = {"places": rotated.aliases(1, 2)}
    for changed in (1, 0):
        answer = error(checkpoints.scene.writer.browser.post(f"{path(checkpoints)}/same", json=body))
        assert answer == (200, {"changed": changed})
        assert told(published) == one(checkpoints) * changed


def test_a_device_that_registers_its_link_again_tells_what_that_changed(
    checkpoints: Checkpoints, fleet: Fleet, published: publish.MemoryPublisher, woken: list[str]
) -> None:
    """A replay that seals the link again or marks it same with the links under older keys; the same one once more
    says and begins nothing."""
    ops = Ops(checkpoints.outbox, fleet)
    assert rotated.link(ops, ops.session()[1], 1)[0] == 200
    rotated.rotate(ops, 2)
    task, session = ops.session()
    assert rotated.link(ops, session, 2) == (200, {"replayed": False})
    stored_states(checkpoints)
    woken.clear()
    told(published)
    again: dict[str, Any] = {"sealed": rotated.body(task, session, ops.scene.wg, 2)}  # sealed with another nonce
    for frames in (1, 0):
        assert rotated.link(ops, session, 2, **again) == (200, {"replayed": True})
        assert (told(published), woken) == (one(checkpoints) * frames, [])
    for begun in (1, 0):
        assert rotated.link(ops, session, 2, **again, aliases=rotated.aliases(1)) == (200, {"replayed": True})
        assert (told(published), woken) == ([], [linkstates.JOB] * begun)
        woken.clear()
    link_pass(checkpoints)
    assert told(published) == one(checkpoints)
    assert page(checkpoints, state="open")["counts"]["open"] == 1


@pytest.mark.parametrize("state", ["checking", "clean"])
def test_a_report_that_names_the_pull_request_begins_the_pass_that_stores_its_off(
    checkpoints: Checkpoints,
    core_org: CoreOrg,
    woken: list[str],
    state: str,
) -> None:
    """Review 2 of #5118: the watch row alone ties the link to the pull request, whose other link is `off`. The read of
    who took part shows the stored setting and works none out, so the report that changes the tie begins the pass that
    stores it; the same report once more begins nothing."""
    core_org(str(checkpoints.scene.org))
    repo = watch_pull.core_repo(checkpoints)
    task, session = test_pr_watch.scene(checkpoints)
    watch_pull.tied(checkpoints, repo, task)
    desk, wg, row = checkpoints.outbox.desk, str(checkpoints.scene.wg), uuid7()
    desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " VALUES (%s, 2, %s, %s, %s, now())",
        *(wg, OTHER, task, session),
    )
    desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, 2, %s, %s, %s, 'pushed', %s, now(), now())",
        *(row, wg, OTHER, task, session, INVOLVED),
    )
    desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source,"
        " at) VALUES (%s, %s, %s, %s, %s, %s, %s, 'pushed', 'operation', now())",
        *(row, checkpoints.scene.org, repo, watch_pull.NUMBER, task, session, row),
    )
    desk.execute(
        "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
        " VALUES (%s, 2, %s, 'off', '{}', %s, now())",
        *(wg, OTHER, checkpoints.scene.writer.id),
    )
    told_ = test_pr_watch.item(state, key=None)
    assert test_pr_watch.report(checkpoints, told_)[0] == 200
    link_pass(checkpoints)

    def shown() -> str:
        status, body = error(checkpoints.scene.reader.browser.get(f"/v1/workgroups/{wg}/pr-involvement/1/{TAG}"))
        assert status == 200, body
        return str(body["link"]["auto_merge"]["setting"])

    assert shown() == "inherit"
    woken.clear()
    for begun in (1, 0):
        assert test_pr_watch.report(checkpoints, {**told_, "pull": watch_pull.named()})[0] == 200
        assert woken == [linkstates.JOB] * begun
        woken.clear()
    assert shown() == "inherit"  # what is stored, until the pass
    link_pass(checkpoints)
    assert shown() == "off"


def test_another_person_of_a_task_begins_the_pass(
    checkpoints: Checkpoints, published: publish.MemoryPublisher, woken: list[str]
) -> None:
    """The person of a link follows its task; no other field of a task does anything to a link."""
    task, _session = checkpoints.outbox.session()
    made(checkpoints, task, 1)
    stored_states(checkpoints)
    told(published)
    scene = checkpoints.scene
    for body, begun in (
        ({"assignee_id": scene.reader.id}, True),
        ({"assignee_id": scene.reader.id}, False),
        ({"urgency": "high"}, False),
    ):
        response = scene.writer.browser.put(f"/v1/tasks/{task}/fields", json=body)
        assert response.status_code == 200, response.text
        assert woken == ([linkstates.JOB] if begun else []), body
        woken.clear()
    link_pass(checkpoints)
    assert told(published) == one(checkpoints)
    [row] = page(checkpoints, state="open")["items"]
    assert row["person_id"] == scene.reader.id


def test_a_task_closed_or_opened_again_begins_the_pass(checkpoints: Checkpoints, woken: list[str]) -> None:
    """After the commit, and never for a change between two open states."""
    task, _session = checkpoints.outbox.session()
    hub, writer = checkpoints.outbox.hub, checkpoints.scene.writer.browser
    woken.clear()
    for state in ("idle", "working"):
        effects = Effects()
        with transaction(hub.pool) as connection:
            row = taskstate.lock_task(connection, task)
            assert row is not None
            taskstate.write_state(connection, row, state, None, hub.clock(), actor=taskstate.HUB, effects=effects)
        effects.flush()
    assert woken == []
    assert writer.post(f"/v1/tasks/{task}/close", json={}).status_code == 200
    assert woken == [linkstates.JOB]
    assert writer.put(f"/v1/tasks/{task}/fields", json={"status": "todo"}).status_code == 200
    assert woken == [linkstates.JOB] * 2
    effects = Effects()
    with transaction(hub.pool) as connection:
        row = taskstate.lock_task(connection, task)
        assert row is not None
        taskstate.close_task(connection, row, hub.clock(), taskstate.HUB, effects)
    assert woken == [linkstates.JOB] * 2  # never before the commit's effects are sent
    effects.flush()
    assert woken == [linkstates.JOB] * 3


def test_a_task_asked_to_work_on_a_pull_request_begins_the_pass(
    checkpoints: Checkpoints, fleet: Fleet, published: publish.MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The asked task watches the link of a closed one from then on, so its list holds it; the same row once more
    begins nothing."""
    desk = checkpoints.outbox.desk
    closed, _session = checkpoints.outbox.session()
    asked, _other = checkpoints.outbox.session()
    link = made(checkpoints, closed, 1)
    assert checkpoints.scene.writer.browser.post(f"/v1/tasks/{closed}/close", json={}).status_code == 200
    stored_states(checkpoints)
    assert tags(page(checkpoints, task=asked)) == []
    told(published)
    committed: list[int] = []

    def begun(name: str) -> None:
        """The rows another connection sees when the pass begins: those of a commit."""
        assert name == linkstates.JOB
        committed.append(desk.rows("SELECT count(*) FROM hub.pr_involvement")[0][0])

    monkeypatch.setattr(linkstates, "wake_job", begun)
    row = new_id()
    for status in (201, 200):
        assert involved.ask(Ops(checkpoints.outbox, fleet), asked, id=row, tag=link)[0] == status
        assert committed == [1]
    link_pass(checkpoints)
    assert told(published) == one(checkpoints)
    assert tags(page(checkpoints, task=asked)) == [link]


def test_the_workgroups_of_the_merge_account_begin_the_pass(
    checkpoints: Checkpoints, published: publish.MemoryPublisher, woken: list[str]
) -> None:
    """Without the account the hub merges nothing there, so the link no longer waits for the hub; an unchanged list
    begins nothing."""
    task, _session = checkpoints.outbox.session()
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    desk.execute("UPDATE hub.device SET features = %s", [GITHUB_ENABLEMENT])
    merge_account(checkpoints)
    link = made(checkpoints, task, 1)
    tied(checkpoints, link)
    auto_state(checkpoints, link, "waiting", "checks")
    stored_states(checkpoints)
    assert page(checkpoints, state="open")["counts"]["waiting"] == 1
    [(account,)] = desk.rows("SELECT identity_id::text FROM hub.auto_merge_release WHERE wg_id = %s", scene.wg)
    place = f"/v1/github-identities/{account}/workgroups"
    told(published)
    woken.clear()
    for wgs, waiting in (([], 0), ([str(scene.wg)], 1)):
        for begun in (True, False):
            assert error(scene.admin.browser.put(place, json={"wg_ids": wgs})) == (200, {})
            assert woken == ([linkstates.JOB] if begun else [])
            woken.clear()
        link_pass(checkpoints)
        assert told(published) == one(checkpoints)
        assert page(checkpoints, state="open")["counts"]["waiting"] == waiting


def test_a_link_with_many_newer_rows_still_waits_for_the_hub(checkpoints: Checkpoints) -> None:
    """Review 2 of #5658: after `NEWEST_ROWS` newer rows without a task link the filter and the figure left the link
    out, while the auto-merge still took it: in a pass, and where the switch stores the links itself."""
    task, _session = checkpoints.outbox.session()
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    merge_account(checkpoints)
    link = made(checkpoints, task, 1)
    tied(checkpoints, link)
    auto_state(checkpoints, link, "waiting", "checks")
    desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " SELECT overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid, i.wg_id, i.epoch, i.tag,"
        " i.task_id, i.session_id, 'read', i.sealed, i.at + make_interval(secs => n), i.created_at"
        " FROM hub.pr_involvement i, generate_series(1, %s) n",
        merge_requests.NEWEST_ROWS + 1,
    )
    stored_states(checkpoints)
    assert page(checkpoints, state="open")["counts"]["waiting"] == 1
    with checkpoints.outbox.hub.pool.connection() as connection, connection.transaction():
        linkstates.hold(connection, UUID(str(scene.wg)))
        linkstates.renew_auto(connection, UUID(str(scene.wg)))
    assert page(checkpoints, state="open")["counts"]["waiting"] == 1


def test_an_obligation_a_report_opens_or_settles_begins_the_pass(checkpoints: Checkpoints, woken: list[str]) -> None:
    """Each report after the first one names the same outcome, so only the obligation can begin a pass."""
    _task, session = checkpoints.outbox.session()
    assert device_link(checkpoints, session, tag=TAG)[0] == 200
    assert report(checkpoints, owed.merged(session, "unread", "unread"))[0] == 200
    woken.clear()
    status, body = report(checkpoints, owed.merged(session, review2="missing"))
    assert (status, woken) == (200, [linkstates.JOB])
    ident = body["items"][0]["obligation"]["id"]
    assert report(checkpoints, owed.merged(session, review2="missing"))[0] == 200
    assert report(checkpoints, owed.merged(session, review2="missing", instructed=ident))[0] == 200
    assert woken == [linkstates.JOB]  # the same facts, and the handed instruction, which no list shows
    status, body = report(checkpoints, owed.merged(session))
    assert (status, body["items"][0]["obligation"]["state"]) == (200, "met")
    assert woken == [linkstates.JOB] * 2


def test_a_pass_leaves_an_ended_link_out_until_its_obligation_has_a_new_step(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A job works an ended link with an open obligation out once, again after a pass that failed, and again when the
    obligation got a step or was met."""
    _task, session = checkpoints.outbox.session()
    assert device_link(checkpoints, session, tag=TAG)[0] == 200
    assert report(checkpoints, owed.merged(session, review2="missing"))[0] == 200
    link_pass(checkpoints)
    monkeypatch.setattr(linkstates, "ASKED", linkstates.Asked())
    monkeypatch.setattr(linkstates.LinkStates, "_walks", lambda _job, _now: False)
    looked: list[list[linkstates.Key]] = []
    refresh, fails = linkstates.refresh, [True]

    def counted(connection: Any, wg: UUID, keys: Any, *args: Any, **more: Any) -> Any:
        looked.append(list(keys))
        if fails.pop() if fails else False:
            raise RuntimeError("the pass fails")
        return refresh(connection, wg, keys, *args, **more)

    monkeypatch.setattr(linkstates, "refresh", counted)
    job, context = linkstates.LinkStates(), job_context(checkpoints)

    def passes() -> list[linkstates.Key]:
        linkstates.ASKED.take()  # what a report asked for itself is not what is looked at here
        looked.clear()
        job(context)
        return [key for keys in looked for key in keys]

    assert [passes() for _ in range(3)] == [[(1, TAG)], [(1, TAG)], []]
    assert report(checkpoints, owed.merged(session, review2="defects"))[0] == 200
    assert [passes() for _ in range(2)] == [[(1, TAG)], []]
    shown = page(checkpoints, state="obligation")["items"]
    assert [item["obligation"]["state"] for item in shown] == ["fix"]
    with checkpoints.outbox.hub.pool.connection() as connection:
        connection.execute(
            "INSERT INTO hub.merge_obligation_step (obligation_id, seq, at, kind)"
            " SELECT obligation_id, max(seq) + 1, now(), 'met' FROM hub.merge_obligation_step GROUP BY obligation_id"
        )
    assert [passes() for _ in range(2)] == [[(1, TAG)], []]
    assert page(checkpoints, state="obligation")["items"] == []


@pytest.fixture
def owing(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> tuple[str, Callable[[float], list[Any]]]:
    """A session whose ended link owes an obligation, and a job that worked it out: `looked(seconds)` runs it that much
    later and gives the links it worked out."""
    _task, session = checkpoints.outbox.session()
    assert device_link(checkpoints, session, tag=TAG)[0] == 200
    assert report(checkpoints, owed.merged(session, review2="missing"))[0] == 200
    return session, looking(checkpoints, monkeypatch)


def looking(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> Callable[[float], list[Any]]:
    """`owing`'s `looked`, of a job that worked out every link already."""
    monkeypatch.setattr(linkstates, "ASKED", linkstates.Asked())
    job, context, refresh = linkstates.LinkStates(), job_context(checkpoints), linkstates.refresh
    now, keys = [context.clock()], []
    context.clock = lambda: now[0]

    def counted(connection: Any, wg: UUID, found: Any, *args: Any, **more: Any) -> Any:
        keys.extend(found)
        return refresh(connection, wg, found, *args, **more)

    monkeypatch.setattr(linkstates, "refresh", counted)

    def looked(seconds: float) -> list[Any]:
        now[0] += timedelta(seconds=seconds)
        keys.clear()
        job(context)
        return list(keys)

    looked(0)
    assert looked(0) == []
    return looked


@pytest.mark.parametrize("by", ["person", "device"])
def test_a_task_that_takes_part_reaches_an_ended_link_with_an_obligation(
    checkpoints: Checkpoints, fleet: Fleet, owing: tuple[str, Callable[[float], list[Any]]], by: str
) -> None:
    """The task may be the watching one of the link from then on, so the pass the row begins works the link out."""
    _session, looked = owing
    other, main = checkpoints.outbox.session()
    ops = Ops(checkpoints.outbox, fleet)
    if by == "person":
        assert involved.ask(ops, other, tag=TAG)[0] == 201
    else:
        read = involved.done(ops, main, "github.get_pull_request")
        linkstates.ASKED.take()
        assert involved.involve(ops, main, read, "read", tag=TAG) == (200, {"replayed": False})
    assert looked(0) == [(1, TAG)]
    assert looked(0) == []


def test_a_replay_that_marks_two_ended_links_same_reaches_the_one_with_the_obligation(
    checkpoints: Checkpoints, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The task of the replay never worked on the other link, which another task made under an older key."""
    ops = Ops(checkpoints.outbox, fleet)
    first = ops.session()[1]
    assert rotated.link(ops, first, 1)[0] == 200
    rotated.rotate(ops, 2)
    second = ops.session()[1]
    assert rotated.link(ops, second, 2)[0] == 200
    assert report(checkpoints, owed.merged(first, review2="missing", tag=rotated.tag(1)))[0] == 200
    assert report(checkpoints, owed.merged(second, tag=rotated.tag(2), epoch=2))[0] == 200
    looked = looking(checkpoints, monkeypatch)
    assert rotated.link(ops, second, 2, aliases=rotated.aliases(1)) == (200, {"replayed": True})
    assert (1, rotated.tag(1)) in looked(0)
    assert looked(0) == []


def test_a_replayed_row_that_marks_two_ended_links_same_reaches_the_one_with_the_obligation(
    checkpoints: Checkpoints, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stored row names the newer key alone; its replay names the older one too and joins the two links."""
    ops = Ops(checkpoints.outbox, fleet)
    first = ops.session()[1]
    assert rotated.link(ops, first, 1)[0] == 200
    rotated.rotate(ops, 2)
    second = ops.session()[1]
    assert rotated.link(ops, second, 2)[0] == 200
    read, tag = involved.done(ops, second, "github.get_pull_request"), rotated.tag(2)
    assert involved.involve(ops, second, read, "read", tag=tag, epoch=2) == (200, {"replayed": False})
    assert report(checkpoints, owed.merged(first, review2="missing", tag=rotated.tag(1)))[0] == 200
    assert report(checkpoints, owed.merged(second, tag=rotated.tag(2), epoch=2))[0] == 200
    looked = looking(checkpoints, monkeypatch)
    older = rotated.aliases(1)
    assert involved.involve(ops, second, read, "read", tag=tag, epoch=2, aliases=older) == (200, {"replayed": True})
    assert (1, rotated.tag(1)) in looked(0)
    assert involved.involve(ops, second, read, "read", tag=tag, epoch=2, aliases=older) == (200, {"replayed": True})
    assert looked(0) == []


@pytest.mark.parametrize(
    ("operation", "role", "all_of_them"),
    [("github.get_pull_request", "read", False), ("github.merge_base", "resolved_conflicts", True)],
)
def test_a_row_of_another_pull_request_reaches_an_ended_link_only_when_it_may_change_a_link(
    checkpoints: Checkpoints,
    fleet: Fleet,
    owing: tuple[str, Callable[[float], list[Any]]],
    *,
    operation: str,
    role: str,
    all_of_them: bool,
) -> None:
    """Rows come many times a minute, so one that only says who read a pull request leaves the other ended links out;
    one that links the pull request names none of those it may concern."""
    _session, looked = owing
    _other, main = checkpoints.outbox.session()
    ops = Ops(checkpoints.outbox, fleet)
    done = involved.done(ops, main, operation)
    assert involved.involve(ops, main, done, role, tag=OTHER) == (200, {"replayed": False})
    assert ((1, TAG) in looked(0)) is all_of_them


def test_a_merge_order_shows_on_an_ended_link_with_an_obligation_at_once(
    checkpoints: Checkpoints,
    published: publish.MemoryPublisher,
    owing: tuple[str, Callable[[float], list[Any]]],
) -> None:
    """The order names no link, so the pass it begins works out every ended one that owes an obligation: the row shows
    the order from then on and no more once it ended, and the readers are told of both."""
    _session, looked = owing
    tied(checkpoints, TAG, repo=merge_orders.REPO.lower(), state="merged")
    looked(linkstates.WALK_SECONDS)

    def shown() -> Any:
        [row] = page(checkpoints, state="obligation")["items"]
        return row["auto_merge"].get("merge_order")

    person = page(checkpoints, state="obligation")["items"][0]["person_id"]
    assert (shown(), looked(0)) == (None, [])
    told(published)
    status, order = merge_orders.order(checkpoints, person_id=person, repo=merge_orders.REPO)
    assert (status, looked(0)) == (200, [(1, TAG)])
    assert (shown(), told(published)) == (order["id"], one(checkpoints))
    assert merge_orders.end(checkpoints, order["id"])[0] == 200
    assert looked(0) == [(1, TAG)]
    assert (shown(), told(published)) == (None, one(checkpoints))
    assert looked(0) == []


def test_a_wake_that_names_its_links_leaves_the_other_ended_ones_out(
    checkpoints: Checkpoints, owing: tuple[str, Callable[[float], list[Any]]]
) -> None:
    """Only a caller that names what its change shows on saves the pass the rest: a bare wake works out all of them,
    also after a run that got no lock."""
    _session, looked = owing
    linkstates.wake_named()
    assert looked(0) == []
    org, wg = UUID(str(checkpoints.scene.org)), UUID(str(checkpoints.scene.wg))
    linkstates.wake_to_tell([(org, wg)], [])
    assert looked(0) == []
    linkstates.wake_to_tell([(org, wg)], [(wg, (1, TAG))])
    assert looked(0) == [(1, TAG)]
    for wake in (linkstates.wake, linkstates.wake_moved, lambda: linkstates.wake_to_tell([(org, wg)])):
        wake()
        assert (looked(0), looked(0)) == ([(1, TAG)], [])


def test_a_change_nothing_names_reaches_an_ended_link_with_an_obligation_within_a_minute(
    owing: tuple[str, Callable[[float], list[Any]]],
) -> None:
    """Whoever changes what such a link shows and names neither it nor its task: the pass that goes on with the walk
    works out every link that owes an obligation."""
    _session, looked = owing
    assert looked(linkstates.WALK_SECONDS - 1) == []
    assert (1, TAG) in looked(1)
    assert looked(1) == []


def test_another_person_of_a_task_reaches_an_ended_link_with_an_obligation(
    checkpoints: Checkpoints, published: publish.MemoryPublisher, woken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pass the change begins stores the new person and sends the frame, without the walk and without a new step of
    the obligation, also for the person of before, and when a pass stored another person meanwhile: the pass of a second
    process, or this one's, whose reads began before the change. Without a change no frame is sent."""
    task, session = checkpoints.outbox.session()
    assert device_link(checkpoints, session, tag=TAG)[0] == 200
    assert report(checkpoints, owed.merged(session, review2="missing"))[0] == 200
    monkeypatch.setattr(linkstates.LinkStates, "_walks", lambda _job, _now: False)
    job, context, scene = linkstates.LinkStates(), job_context(checkpoints), checkpoints.scene
    for _ in range(2):
        job(context)

    def shown() -> str:
        [row] = page(checkpoints, state="obligation")["items"]
        return str(row["person_id"])

    def given(person: str) -> None:
        woken.clear()
        response = scene.writer.browser.put(f"/v1/tasks/{task}/fields", json={"assignee_id": person})
        assert (response.status_code, woken) == (200, [linkstates.JOB]), response.text

    def passes() -> None:
        told(published)
        job(context)

    first, other = shown(), str(scene.reader.id)
    assert first != other
    for person in (other, first):
        given(person)
        passes()
        assert (shown(), told(published)) == (person, one(checkpoints))
        assert page(checkpoints, state="obligation", person=person, total="true")["total"] == 1
        passes()
        assert told(published) == []

    # a second process, which remembers nothing of this one, stores the person in between
    given(other)
    linkstates.LinkStates()(context)
    assert shown() == other
    given(first)
    passes()
    assert (shown(), told(published)) == (first, one(checkpoints))

    # this process's own pass: the person changes after it read the obligations and before it works the link out
    refresh, changes = linkstates.refresh, [first]

    def changed(*args: Any, **more: Any) -> Any:
        if changes:
            given(changes.pop())
        return refresh(*args, **more)

    monkeypatch.setattr(linkstates, "refresh", changed)
    given(other)
    job(context)
    assert (changes, shown()) == ([], first)
    given(other)
    passes()
    assert shown() == other


def test_a_run_without_the_lock_asks_soon_for_the_pass_of_a_change_that_names_no_link(
    monkeypatch: pytest.MonkeyPatch, woken: list[str]
) -> None:
    """The process that holds the lock knows nothing of the change."""
    asked: list[str] = []
    monkeypatch.setattr(linkstates, "next_pass", lambda name, _seconds: asked.append(name))
    for other in ("ASKED", "SETTINGS", "MARKED"):
        monkeypatch.setattr(linkstates, other, linkstates.Asked())
    monkeypatch.setattr(linkstates, "TELL", linkstates.Tell())
    monkeypatch.setattr(linkstates, "MOVED", Event())
    job = linkstates.LinkStates()
    linkstates.wake_named()
    job._again()
    assert (asked, woken) == ([], [linkstates.JOB])
    linkstates.wake()
    job._again()
    assert asked == [linkstates.JOB]


def test_an_obligation_the_hub_opens_begins_the_pass(checkpoints: Checkpoints, woken: list[str]) -> None:
    task, _session = checkpoints.outbox.session()
    repo = owed.core_repo(checkpoints, task)
    owed.core_pull(checkpoints, repo, 7, review1=owed.NONE, review2=owed.NONE)
    owed.core_task(checkpoints, repo, 7, task)
    woken.clear()
    assert owed.sweep(checkpoints) == 1
    assert woken == [linkstates.JOB]
    assert owed.sweep(checkpoints) == 1
    assert woken == [linkstates.JOB]


@without_auto_fix
def test_an_outcome_the_hub_books_begins_the_pass(
    checkpoints: Checkpoints, core_org: CoreOrg, woken: list[str]
) -> None:
    hub_outcomes.CURSORS.clear()
    bound(checkpoints, core_org)
    booking.ended(checkpoints, "merged", MERGED_AT)
    woken.clear()
    for booked in (1, 0):
        done = hub_outcomes.sweep(booking.context_of(checkpoints))
        assert done is not None
        assert (done.booked, woken) == (booked, [linkstates.JOB])
    hub_outcomes.CURSORS.clear()


@without_auto_fix
def test_a_conflict_the_bound_audits_begins_the_pass(checkpoints: Checkpoints, woken: list[str]) -> None:
    watch_bound.online(checkpoints)
    test_pr_watch.scene(checkpoints)
    assert test_pr_watch.report(checkpoints, test_pr_watch.item(reason="waiting"))[0] == 200
    watch_bound.later(checkpoints, watch.BOUND_S)
    woken.clear()
    for audited in (1, 0):
        assert jobs.pr_watch_untold(job_context(checkpoints)) == audited
        assert woken == [linkstates.JOB]


@pytest.mark.parametrize("stored", ["an end the reader keeps", "a booked outcome", "an audited conflict"])
def test_what_a_job_stored_begins_the_pass_before_its_next_transaction(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, woken: list[str], stored: str
) -> None:
    """The first change is committed when the transaction after it waits for a lock or fails, as here, so its pass has
    begun by then."""
    scene = checkpoints.scene
    links = [(UUID(str(scene.wg)), 1, link, UUID(uuid7())) for link in (TAG, OTHER)]
    begun: list[list[str]] = []

    def next_transaction(*_args: Any, **_options: Any) -> Any:
        begun.append(list(woken))
        raise RuntimeError("the next transaction failed")

    def one_then_fails(answer: Any) -> Callable[..., Any]:
        """The step of one link: the first one stores something, the second one fails."""
        answers = iter([answer])

        def step(*_args: Any, **_options: Any) -> Any:
            return next(answers, None) or next_transaction()

        return step

    job = jobs.pr_watch_outcomes
    if stored == "an end the reader keeps":
        settled = [(UUID(str(scene.org)), str(scene.wg), 1, TAG)]
        monkeypatch.setattr(watch, "reader_ended", lambda _connection, *, now: settled)
        monkeypatch.setattr(watch, "reader_frames", next_transaction)
    elif stored == "a booked outcome":
        monkeypatch.setattr(completion, "watched_outcomes", lambda _connection: links)
        monkeypatch.setattr(completion, "settle_watched", one_then_fails("merged"))
    else:
        job = jobs.pr_watch_untold
        monkeypatch.setattr(watch, "untold_scan", lambda _connection, **_options: (links, []))
        monkeypatch.setattr(watch, "untold_link", one_then_fails(links[0][3]))
    with pytest.raises(RuntimeError, match="the next transaction failed"):
        job(job_context(checkpoints))
    assert begun == [[linkstates.JOB]]


def test_a_merge_order_begins_the_pass_when_it_is_given_and_when_it_ends(
    checkpoints: Checkpoints, woken: list[str]
) -> None:
    status, order = merge_orders.order(checkpoints, person_id=checkpoints.scene.writer.id, repo=merge_orders.REPO)
    assert (status, woken) == (200, [linkstates.JOB])
    assert merge_orders.end(checkpoints, order["id"])[0] == 200
    assert woken == [linkstates.JOB] * 2


def test_an_end_the_hub_reads_begins_the_pass(
    checkpoints: Checkpoints, published: publish.MemoryPublisher, woken: list[str]
) -> None:
    """The delivery of GitHub that closed the pull request begins the pass after its commit, and so does one that gave
    it a title with a task's prefix, which may tie a link of that task to it (to-do of #5191). Nothing that opens or
    ends none and names no task anew does."""
    titled = {"changes": {"title": {"from": "An invented change"}}}
    task, _session = checkpoints.outbox.session()
    link = made(checkpoints, task, 1)
    tied(checkpoints, link)
    link_pass(checkpoints)
    told(published)
    for event, action, more, begun in (
        ("pull_request", "closed", {}, True),
        ("pull_request", "reopened", {}, True),
        ("pull_request", "opened", {}, True),
        ("pull_request", "edited", {}, False),
        ("pull_request", "edited", {**titled, "pull_request": {"title": "01a273cf - An invented change"}}, True),
        ("pull_request", "edited", {**titled, "pull_request": {"title": "Another invented change"}}, False),
        # the text was edited, and the title that names a task is the one it had
        ("pull_request", "edited", {"changes": {"body": {}}, "pull_request": {"title": "01a273cf - A change"}}, False),
        ("pull_request_review", "submitted", {}, False),
    ):
        with checkpoints.outbox.hub.pool.connection() as connection:
            now = checkpoints.outbox.hub.clock()
            payload = {"action": action, "repository": {"full_name": "example-org/of-no-list"}, **more}
            reads = handoff.hand_off_safely(connection, event, payload, 1, now)
        assert woken == []  # never before the commit
        handoff.enqueue(reads)
        assert woken == ([linkstates.JOB] if begun else []), (event, action, more)
        woken.clear()
    checkpoints.outbox.desk.execute("UPDATE hub.core_pull SET state = 'merged'")
    link_pass(checkpoints)
    assert state_of(checkpoints, link) == ("ended", "merged")
    assert told(published) == one(checkpoints)


def test_the_jobs_that_write_a_watch_begin_the_pass(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, woken: list[str]
) -> None:
    """Only when they found something new: the outcomes the watch settles, and the hub's own reads, whose same answer
    once more writes the row and says nothing."""
    _task, session = checkpoints.outbox.session()
    context = job_context(checkpoints)
    assert device_link(checkpoints, session, tag=TAG)[0] == 200
    woken.clear()
    assert jobs.pr_watch_outcomes(context) == 0
    assert linked.run_pass(context) == 0
    assert woken == []
    settled = [(UUID(checkpoints.scene.org), str(checkpoints.scene.wg), 1, TAG)]
    monkeypatch.setattr(watch, "reader_ended", lambda _connection, *, now: settled)
    jobs.pr_watch_outcomes(context)
    assert woken == [linkstates.JOB]
    stored_states(checkpoints)
    woken.clear()
    desk, org, written = checkpoints.outbox.desk, str(checkpoints.scene.org), list[int]()
    [(repo, number)] = desk.rows("SELECT repo, number FROM hub.pr_link_pull WHERE tag = %s", TAG)

    def answered(state: str, at: datetime) -> Callable[..., int]:
        def read(_context: Any, _app: Any, _scope: Any, causes: Any, news: Any) -> int:
            mark = uuid4()
            desk.execute("UPDATE hub.pr_link_pull SET claim_id = %s", mark)
            with linked.recording(context.pool, causes, news) as connection:
                reads = [linked.Read(number, state, at)]
                written.append(
                    linked.store_reads(connection, org, repo, reads, at, mark=mark, causes=causes, news=news)
                )
            return written[-1]

        return read

    first = checkpoints.outbox.hub.clock()
    checkpoints.outbox.hub.clock.advance(60)
    later = checkpoints.outbox.hub.clock()
    for state, at, begun in (("closed", first, True), ("closed", first, False), ("closed", later, True)):
        monkeypatch.setattr(linked, "read_pass", answered(state, at))
        linked.run_pass(context)
        assert (written[-1], woken) == (1, [linkstates.JOB] if begun else [])
        woken.clear()


def test_a_workgroup_that_is_gone_is_told_nothing(checkpoints: Checkpoints, published: publish.MemoryPublisher) -> None:
    effects = Effects()
    with checkpoints.outbox.hub.pool.connection() as connection:
        linkstates.tell(connection, UUID(uuid7()), effects)
    effects.flush()
    assert told(published) == []


def test_a_new_age_class_is_told_by_the_pass_of_the_interval(
    checkpoints: Checkpoints, published: publish.MemoryPublisher
) -> None:
    """What time alone changes has no event: the pass that finds it says so."""
    task, _session = checkpoints.outbox.session()
    made(checkpoints, task, 1, age=60)
    stored_states(checkpoints)
    told(published)
    checkpoints.outbox.hub.clock.advance(86_400)
    link_pass(checkpoints)
    assert told(published) == one(checkpoints)
    # the member's session ended with that day: the stored row instead of the answer
    [row] = checkpoints.outbox.desk.rows("SELECT stale FROM hub.pr_link_state")
    assert row[0] is True
