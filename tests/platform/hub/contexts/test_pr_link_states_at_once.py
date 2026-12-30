"""U-HUB-contexts (contracts/changes/PULLS-LINK-STATES.md, "Hub"): a member's change of a link and the outcome a device
reports leave the stored states, the figures and the totals of the tasks' lists right before they are answered. The
tests read with the next request, without a pass of the job `contexts.link_states` in between; the last ones hold the
order of the locks and what happens when the states cannot be stored with the change."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.contexts import linkstates, same
from agent_hub.contexts.linkstates import rows_of
from agent_hub.crypto.ids import uuid7
from agent_hub.tasks import completion
from tests.platform.hub.contexts import test_pr_watch
from tests.platform.hub.contexts.support import (
    INVOLVED,
    Checkpoints,
    auto_state,
    error,
    link_pass,
    merge_account,
    stored_states,
    tied,
)
from tests.platform.hub.contexts.test_pr_link_states import CORE, FACT, NOW, agreed, close, page, state_of, tags
from tests.platform.hub.contexts.test_pr_links import OTHER, TAG
from tests.platform.hub.contexts.test_pr_links import post as device_link
from tests.platform.hub.contexts.test_pr_outcomes import item, report
from tests.platform.hub.contexts.test_pr_stale_people import BODY, linked, path, put_person, tag


def remove(checkpoints: Checkpoints, link: str) -> None:
    writer = checkpoints.scene.writer.browser
    assert error(writer.delete(f"{path(checkpoints)}/1/{link}")) == (200, {"deleted": True})


def total(checkpoints: Checkpoints, task: str, **query: str) -> tuple[int | None, int]:
    """The stored total of a task's list (None: the answer has none), and the number of its rows."""
    listing = page(checkpoints, task=task, total="true", limit="200", **query)
    return listing.get("total"), len(listing["items"])


def adopt(checkpoints: Checkpoints, link: str, task: str, session: str) -> None:
    """The involvement row by which an open task watches the link of a closed one (ADR-608, "Adopted links")."""
    now = checkpoints.outbox.hub.clock()
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, 1, %s, %s, %s, 'resolved_conflicts', %s, %s, %s)",
        *(uuid7(), checkpoints.scene.wg, link, task, session, INVOLVED, now, now),
    )


def test_a_link_of_a_person_is_listed_and_counted_at_once(checkpoints: Checkpoints) -> None:
    task, _session = checkpoints.outbox.session()
    body = {"epoch": 1, "tag": tag(1), "sealed": BODY, "task_id": task}
    status, made = error(checkpoints.scene.writer.browser.post(path(checkpoints), json=body))
    assert (status, made["created"]) == (201, True)
    unknown = page(checkpoints, state="unknown", total="true")
    assert (tags(unknown), unknown["total"]) == ([tag(1)], 1)
    assert unknown["items"][0]["person_id"] == made["link"]["person_id"]
    assert page(checkpoints, state="open")["counts"]["unknown_reasons"]["not_tied"] == 1
    assert total(checkpoints, task) == (1, 1)


def test_the_next_link_stands_for_its_pull_request_once_the_counted_one_is_removed(checkpoints: Checkpoints) -> None:
    """Three links of one open pull request: whichever stands for it is removed, one that is left takes its place in the
    same transaction, so the pull request never leaves the list and the figures."""
    task, _session = checkpoints.outbox.session()
    first, second, third = (linked(checkpoints, task, number, age=100_000 - number) for number in (1, 2, 3))
    checkpoints.outbox.desk.execute(
        "UPDATE hub.pr_link SET same_epoch = 1, same_tag = %s WHERE tag = ANY(%s)", first, [second, third]
    )
    stored_states(checkpoints, one=True)
    assert agreed(checkpoints) == [third]  # the newest
    for removed, left, number in ((third, second, 2), (second, first, 1)):
        remove(checkpoints, removed)
        assert agreed(checkpoints) == [left]
        assert total(checkpoints, task) == (number, number)
    remove(checkpoints, first)
    assert agreed(checkpoints) == []
    assert total(checkpoints, task) == (0, 0)


def test_links_marked_same_are_one_pull_request_at_once(checkpoints: Checkpoints) -> None:
    task, _session = checkpoints.outbox.session()
    first, second = (linked(checkpoints, task, number, age=100_000 - number) for number in (1, 2))
    stored_states(checkpoints)
    assert agreed(checkpoints) == sorted([first, second])
    scene, hub = checkpoints.scene, checkpoints.outbox.hub
    actor = same.Actor("user", UUID(scene.writer.id), UUID(scene.org))
    with hub.pool.connection() as connection, connection.transaction():
        assert same.mark(connection, UUID(scene.wg), actor, [(1, first), (1, second)], now=hub.clock()) == 1
    assert agreed(checkpoints) == [second]
    assert total(checkpoints, task) == (2, 2)  # a task's list keeps each of its links


def test_a_named_pull_request_changes_its_reason_at_once(checkpoints: Checkpoints) -> None:
    """The first `BATCH` links of a naming before its answer, the others in the pass it wakes; a rename takes the
    state of the pull request it named before."""
    task, _session = checkpoints.outbox.session()
    names = linkstates.BATCH + 2
    links = [linked(checkpoints, task, number) for number in range(1, names + 1)]
    link_pass(checkpoints)
    writer = checkpoints.scene.writer.browser

    def name(chosen: list[str], first: int) -> None:
        items = [
            {"epoch": 1, "tag": link, "repo": "example-org/example-repo", "number": first + place}
            for place, link in enumerate(chosen)
        ]
        status, answer = error(writer.post(f"{path(checkpoints)}/pulls", json={"items": items}))
        assert (status, answer["named"]) == (200, len(chosen))

    def reasons() -> tuple[int, int]:
        found = page(checkpoints, state="open")["counts"]["unknown_reasons"]
        return found["not_tied"], found["not_read_yet"]

    assert reasons() == (names, 0)
    name(links, 1)
    assert reasons() == (2, linkstates.BATCH)
    link_pass(checkpoints)
    assert reasons() == (0, names)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.pr_link_pull SET state = 'open', github_at = now(), read_at = now() WHERE tag = %s", links[0]
    )
    link_pass(checkpoints)
    assert agreed(checkpoints) == [links[0]]
    name(links[:1], 500)
    assert agreed(checkpoints) == []
    assert reasons() == (0, names)


def test_an_auto_merge_setting_changes_the_figure_at_once(checkpoints: Checkpoints) -> None:
    task, _session = checkpoints.outbox.session()
    link = linked(checkpoints, task, 1)
    tied(checkpoints, link)
    merge_account(checkpoints)
    auto_state(checkpoints, link, "waiting", "checks")
    link_pass(checkpoints)
    assert page(checkpoints, state="open")["counts"]["waiting"] == 1
    target = f"{path(checkpoints)}/1/{link}/auto-merge"
    for setting, waiting in (("off", 0), ("on", 1)):
        status, answer = error(checkpoints.scene.writer.browser.put(target, json={"setting": setting}))
        assert (status, answer["setting"]) == (200, setting)
        listing = page(checkpoints, state="open")
        assert listing["counts"]["waiting"] == waiting
        assert listing["items"][0]["auto_merge"] == answer
        assert len(page(checkpoints, state="open", auto="waiting")["items"]) == waiting


def test_the_switch_of_the_workgroup_changes_its_links_and_the_figure_at_once(checkpoints: Checkpoints) -> None:
    """Off and on again without a pass; then a pass finds nothing to change, so the switch stored what it works out."""
    task, _session = checkpoints.outbox.session()
    waiting, stopped, untied = (linked(checkpoints, task, number) for number in (1, 2, 3))
    for link in (waiting, stopped):
        tied(checkpoints, link)
    merge_account(checkpoints)
    auto_state(checkpoints, waiting, "waiting", "checks")
    auto_state(checkpoints, stopped, "stopped", "stopped")
    stored_states(checkpoints)
    scene = checkpoints.scene
    target = f"/v1/workgroups/{scene.wg}/auto-merge"
    account = scene.admin.browser.get(target).json()["identity_id"]

    def shown() -> tuple[int, dict[str, Any], list[str]]:
        listing = page(checkpoints, state="open")
        reasons = {row["tag"]: row["auto_merge"]["reason"] for row in listing["items"]}
        return listing["counts"]["waiting"], reasons, tags(page(checkpoints, state="open", auto="waiting"))

    on = (1, {waiting: "checks", stopped: "stopped", untied: "not_read_yet"}, [waiting])
    nothing: list[str] = []
    off = (0, {waiting: "workgroup_off", stopped: "stopped", untied: "workgroup_off"}, nothing)
    assert shown() == on
    for enabled, expected in ((False, off), (True, on)):
        body = {"enabled": enabled, "identity_id": account}
        assert error(scene.admin.browser.put(target, json=body))[0] == 200
        assert shown() == expected
        assert link_pass(checkpoints) == 0
        assert shown() == expected


@pytest.mark.parametrize("outcome", ["merged", "closed"])
def test_the_end_a_device_reports_leaves_the_list_and_the_figures_at_once(
    checkpoints: Checkpoints, outcome: str
) -> None:
    _task, session = checkpoints.outbox.session()
    for link in (TAG, OTHER):
        assert device_link(checkpoints, session, tag=link)[0] == 200
    stored_states(checkpoints)
    assert agreed(checkpoints) == sorted([TAG, OTHER])
    assert report(checkpoints, item(session, outcome))[0] == 200
    assert state_of(checkpoints, TAG) == ("ended", outcome)
    assert agreed(checkpoints) == [OTHER]
    counts = page(checkpoints, state="open")["counts"]
    assert counts["obligation"] == len(page(checkpoints, state="obligation")["items"])
    link_pass(checkpoints)  # the pass works out the same end
    assert state_of(checkpoints, TAG) == ("ended", outcome)
    assert agreed(checkpoints) == [OTHER]


@pytest.mark.parametrize(("outcome", "left"), [("merged", 0), ("closed", 1)])
def test_a_reported_end_of_one_link_ends_the_pull_request_only_by_a_merge(
    checkpoints: Checkpoints, outcome: str, left: int
) -> None:
    """Two links of one pull request, one reported: a merge is final for both, a close counts only while no other link
    goes on - as the pass decides it."""
    _task, session = checkpoints.outbox.session()
    for link in (TAG, OTHER):
        assert device_link(checkpoints, session, tag=link)[0] == 200
    checkpoints.outbox.desk.execute("UPDATE hub.pr_link SET same_epoch = 1, same_tag = %s WHERE tag = %s", TAG, OTHER)
    stored_states(checkpoints, one=True)
    assert len(agreed(checkpoints)) == 1
    assert report(checkpoints, item(session, outcome))[0] == 200
    assert len(agreed(checkpoints)) == left
    link_pass(checkpoints)
    assert len(agreed(checkpoints)) == left


def test_a_pass_never_writes_back_what_it_read_before_a_members_change(checkpoints: Checkpoints) -> None:
    """A pass read the facts of two links of one pull request and of another; then a member assigned one of them. The
    pass leaves the pull request of that link out as a whole and writes the other one."""
    task, _session = checkpoints.outbox.session()
    first, second, single = (linked(checkpoints, task, number) for number in (1, 2, 3))
    desk, hub, scene = checkpoints.outbox.desk, checkpoints.outbox.hub, checkpoints.scene
    desk.execute("UPDATE hub.pr_link SET same_epoch = 1, same_tag = %s WHERE tag = %s", first, second)
    stored_states(checkpoints)
    before = page(checkpoints, state="open")["items"][0]["person_id"]
    other = next(who.id for who in (scene.reader, scene.writer) if who.id != before)
    wg, keys = UUID(scene.wg), [(1, first), (1, second), (1, single)]
    desk.execute("UPDATE hub.pr_link SET assignee_id = %s WHERE tag = %s", other, single)
    with hub.pool.connection() as connection:
        groups, _ends = linkstates._work_out(connection, wg, keys, hub.clock(), 90)
        connection.commit()
        assert put_person(checkpoints, first, other)[0] == 200
        assert linkstates._write(connection, wg, groups) == 1
    persons = dict(desk.rows("SELECT tag, person_id::text FROM hub.pr_link_state"))
    assert persons == {first: other, second: before, single: other}
    assert len(agreed(checkpoints)) == 2


def test_the_total_of_a_tasks_list_is_stored_and_counts_exactly_its_rows(checkpoints: Checkpoints) -> None:
    """The task's own links and those of a closed task it is the watching task of; no total before a pass counted it
    and with `state`; a link that moves to another task counts there."""
    old, _session = checkpoints.outbox.session()
    task, session = checkpoints.outbox.session()
    desk = checkpoints.outbox.desk
    links = [linked(checkpoints, task, number) for number in range(1, 13)]
    adopted = linked(checkpoints, old, 20)
    assert total(checkpoints, task) == (None, 12)
    link_pass(checkpoints)
    assert (total(checkpoints, task), total(checkpoints, old)) == ((12, 12), (1, 1))
    first = page(checkpoints, task=task, total="true", limit="10")
    assert (len(first["items"]), first["next_cursor"] is None, first["total"]) == (10, False, 12)
    assert total(checkpoints, task, state="unknown") == (None, 12)
    assert "total" not in page(checkpoints, total="true")  # the list of every link
    desk.execute("UPDATE hub.pr_link_task_total SET links = 747 WHERE task_id = %s", task)
    assert total(checkpoints, task) == (747, 12)  # the stored number, nothing counted at the request

    adopt(checkpoints, adopted, task, session)
    close(checkpoints, old)
    link_pass(checkpoints)
    assert (total(checkpoints, task), total(checkpoints, old)) == ((13, 13), (1, 1))
    remove(checkpoints, adopted)
    assert (total(checkpoints, task), total(checkpoints, old)) == ((12, 12), (0, 0))

    # a device's registration replaces a person's link of another task
    desk.execute("UPDATE hub.pr_link SET task_id = %s WHERE tag = %s", old, links[0])
    link_pass(checkpoints)
    assert (total(checkpoints, task), total(checkpoints, old)) == ((11, 11), (1, 1))


def test_the_reported_end_of_an_adopted_link_leaves_the_total_of_the_task_that_watched_it(
    checkpoints: Checkpoints,
) -> None:
    """A link of a closed task with an outcome is in the list of its own task alone (`watch.watched_for`)."""
    old, first = checkpoints.outbox.session()
    task, second = checkpoints.outbox.session()
    adopted = linked(checkpoints, old, 20, session=first)
    linked(checkpoints, task, 1)
    adopt(checkpoints, adopted, task, second)
    close(checkpoints, old)
    link_pass(checkpoints)
    assert (total(checkpoints, task), total(checkpoints, old)) == ((2, 2), (1, 1))
    assert report(checkpoints, item(first, tag=adopted))[0] == 200
    assert (total(checkpoints, task), total(checkpoints, old)) == ((1, 1), (1, 1))
    link_pass(checkpoints)
    assert (total(checkpoints, task), total(checkpoints, old)) == ((1, 1), (1, 1))


def test_a_row_says_whether_its_opening_is_githubs(checkpoints: Checkpoints) -> None:
    known = {row.tag: row.opened_known for row in rows_of([CORE, replace(FACT, tag="b")], {}, NOW)}
    assert known == {"a": True, "b": True}  # of the pull request, so of each link of it
    assert [row.opened_known for row in rows_of([FACT], {}, NOW)] == [False]
    task, _session = checkpoints.outbox.session()
    read, own = linked(checkpoints, task, 1), linked(checkpoints, task, 2)
    tied(checkpoints, read)
    stored_states(checkpoints)
    found: dict[str, Any] = {row["tag"]: row["opened_known"] for row in page(checkpoints, state="open")["items"]}
    assert found == {read: True, own: False}


def two_reported_links(checkpoints: Checkpoints) -> str:
    """The links `TAG` and `OTHER` of one session, both open and stored; the session."""
    _task, session = checkpoints.outbox.session()
    for link in (TAG, OTHER):
        assert device_link(checkpoints, session, tag=link)[0] == 200
    stored_states(checkpoints)
    assert agreed(checkpoints) == sorted([TAG, OTHER])
    return str(session)


def test_a_pull_request_reported_as_opened_again_is_open_at_once(checkpoints: Checkpoints) -> None:
    """Also an end another report took back before its state was stored ends nothing: the outcome of the link counts."""
    session, hub = two_reported_links(checkpoints), checkpoints.outbox.hub
    assert report(checkpoints, item(session, "closed"))[0] == 200
    assert agreed(checkpoints) == [OTHER]
    assert report(checkpoints, item(session, "open"))[0] == 200
    assert agreed(checkpoints) == sorted([TAG, OTHER])
    late = {UUID(checkpoints.scene.wg): {(1, TAG): True}}  # the storing of the first report, after the second one
    linkstates.store_report(hub.pool, late, now=hub.clock(), online=90)
    assert agreed(checkpoints) == sorted([TAG, OTHER])


def test_a_report_and_a_members_change_of_another_link_never_wait_for_each_other(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The member's request holds the lock of the figures and will take the audit lock; the report holds the audit lock
    by then. A report that waited for the lock of the figures would close the circle: PostgreSQL ends one of the two."""
    session, scene = two_reported_links(checkpoints), checkpoints.scene
    before = next(row for row in page(checkpoints, state="open")["items"] if row["tag"] == OTHER)["person_id"]
    other = next(who.id for who in (scene.reader, scene.writer) if who.id != before)
    figures_held, audit_held = threading.Event(), threading.Event()
    renew, record = linkstates.renew, completion._record

    def renewing(*values: Any, **named: Any) -> None:  # of the member alone: a reported end is stored without it
        figures_held.set()
        assert audit_held.wait(20)
        renew(*values, **named)

    def recording(*values: Any, **named: Any) -> Any:  # the report, right after it took the audit lock
        assert figures_held.wait(20)
        audit_held.set()
        return record(*values, **named)

    monkeypatch.setattr(linkstates, "renew", renewing)
    monkeypatch.setattr(completion, "_record", recording)
    with ThreadPoolExecutor(max_workers=2) as both:
        assigned = both.submit(put_person, checkpoints, OTHER, other)
        reported = both.submit(report, checkpoints, item(session, "merged"))
        assert (assigned.result(60)[0], reported.result(60)[0]) == (200, 200)
    link_pass(checkpoints)
    assert agreed(checkpoints) == [OTHER]
    assert page(checkpoints, state="open")["items"][0]["person_id"] == other


@pytest.mark.parametrize("broken", [False, True], ids=["busy", "broken"])
@pytest.mark.parametrize("change", ["report", "auto-merge", "pulls"])
def test_a_change_whose_states_cannot_be_stored_with_it_stands_and_wakes_the_job(
    checkpoints: Checkpoints,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    change: str,
    broken: bool,
) -> None:
    """Another writer keeps the lock of the figures, or the database fails: the request is answered all the same, the
    lists keep the state of before with its figures, and the pass it wakes stores the new one."""
    session, hub, writer = two_reported_links(checkpoints), checkpoints.outbox.hub, checkpoints.scene.writer.browser
    merge_account(checkpoints)
    renaming = "UPDATE hub.pr_link_pull SET source = 'member', named_by = %s"  # a member renames only a member's name
    checkpoints.outbox.desk.execute(renaming, checkpoints.scene.writer.id)
    link_pass(checkpoints)
    name = {"epoch": 1, "tag": TAG, "repo": "example-org/example-repo", "number": 77}
    target = f"{path(checkpoints)}/1/{TAG}/auto-merge"
    changes: dict[str, Callable[[], Any]] = {
        "report": lambda: report(checkpoints, item(session, "merged")),
        "auto-merge": lambda: error(writer.put(target, json={"setting": "on"})),
        "pulls": lambda: error(writer.post(f"{path(checkpoints)}/pulls", json={"items": [name]})),
    }
    query = "SELECT (to_jsonb(s))::text FROM hub.pr_link_state s WHERE tag = %s"
    before = checkpoints.outbox.desk.rows(query, TAG)
    woken: list[str] = []
    monkeypatch.setattr(linkstates, "wake_job", woken.append)
    with hub.pool.connection() as holder, holder.transaction():
        if broken:
            monkeypatch.setattr(linkstates, "_ALONE", "SELECT 1 / 0, %s::text")
        else:
            linkstates.hold(holder, UUID(checkpoints.scene.wg))
        with caplog.at_level(logging.INFO, logger="agent_hub.contexts"):
            assert changes[change]()[0] == 200
    assert woken == [linkstates.JOB]
    told = [record.levelno for record in caplog.records if record.name == "agent_hub.contexts"]
    assert told == [logging.ERROR if broken else logging.INFO]
    assert checkpoints.outbox.desk.rows(query, TAG) == before
    assert agreed(checkpoints) == sorted([TAG, OTHER])
    link_pass(checkpoints)
    assert checkpoints.outbox.desk.rows(query, TAG) != before
    agreed(checkpoints)


def test_all_workgroups_of_a_report_share_its_time(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """The first workgroup uses the time up, so the second one is left to the pass: a report never waits once for each
    of its workgroups."""
    two_reported_links(checkpoints)
    hub, wg = checkpoints.outbox.hub, UUID(checkpoints.scene.wg)
    ended = "UPDATE hub.pr_link SET outcome = 'merged', outcome_at = now(), outcome_seen_at = now()"
    checkpoints.outbox.desk.execute(ended)
    waits: list[tuple[UUID, int]] = []
    woken: list[str] = []
    afterwards = linkstates._afterwards

    def slow(pool: Any, each: UUID, work: Callable[[Any], None], wait_ms: int) -> None:
        waits.append((each, wait_ms))
        afterwards(pool, each, work, wait_ms)
        time.sleep(linkstates.HOLD_WAIT_MS / 1000)

    monkeypatch.setattr(linkstates, "_afterwards", slow)
    monkeypatch.setattr(linkstates, "wake_job", woken.append)
    other = UUID(str(uuid7()))
    reported = {other: {(1, TAG): True}, wg: {(1, TAG): True, (1, OTHER): True}}
    linkstates.store_report(hub.pool, reported, now=hub.clock(), online=90)
    assert ([each for each, _wait in waits], len(woken)) == ([other], 2)
    assert 0 < waits[0][1] <= linkstates.HOLD_WAIT_MS
    assert agreed(checkpoints) == sorted([TAG, OTHER])  # as before the report
    link_pass(checkpoints)
    assert agreed(checkpoints) == []


def test_a_watch_report_that_changed_a_state_wakes_the_job(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    test_pr_watch.scene(checkpoints)
    woken: list[str] = []
    monkeypatch.setattr(linkstates, "wake_job", woken.append)
    for state, wakes in (("clean", 1), ("clean", 1), ("conflict", 2), ("conflict", 2), ("clean", 3)):
        assert test_pr_watch.report(checkpoints, test_pr_watch.item(state))[0] == 200
        assert woken == [linkstates.JOB] * wakes, state
