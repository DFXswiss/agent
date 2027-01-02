"""U-HUB-contexts (contracts/changes/PULLS-LINK-STATES.md, "Hub"): a member's change of a link and the outcome a device
reports leave the stored states, the figures and the totals of the tasks' lists right before they are answered. The
tests read with the next request, without a pass of the job `contexts.link_states` in between; the last ones hold the
order of the locks and what happens when the states cannot be stored with the change."""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.automerge import store as automerge
from agent_hub.contexts import linkstates, same
from agent_hub.contexts.linkstates import rows_of
from agent_hub.crypto.ids import uuid7
from agent_hub.pulls.covered import created
from agent_hub.stream import publish
from agent_hub.tasks import completion
from tests.platform.hub.contexts import test_pr_watch
from tests.platform.hub.contexts.support import (
    INVOLVED,
    Checkpoints,
    auto_state,
    error,
    held_open,
    link_pass,
    merge_account,
    stored_states,
    tied,
)
from tests.platform.hub.contexts.test_pr_link_states import (
    CORE,
    FACT,
    NOW,
    agreed,
    close,
    page,
    state_of,
    tags,
    watched,
)
from tests.platform.hub.contexts.test_pr_links import OTHER, TAG
from tests.platform.hub.contexts.test_pr_links import post as device_link
from tests.platform.hub.contexts.test_pr_outcomes import item, report
from tests.platform.hub.contexts.test_pr_stale_people import BODY, linked, path, put_person, tag
from tests.platform.hub.contexts.test_pr_who import hidden_workgroup, ops  # noqa: F401
from tests.platform.hub.operations.support import Ops


@pytest.fixture(autouse=True)
def nothing_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    """No link and no page another test of this process left to the next pass."""
    monkeypatch.setattr(linkstates, "ASKED", linkstates.Asked())
    monkeypatch.setattr(linkstates, "SETTINGS", linkstates.Asked())
    monkeypatch.setattr(linkstates, "HOLDING", linkstates.Asked())
    monkeypatch.setattr(linkstates, "LEFT_PULLS", linkstates.Pulls())
    monkeypatch.setattr(linkstates, "TELL", linkstates.Tell())
    monkeypatch.setattr(linkstates, "UNANNOUNCED", linkstates.Unannounced())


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


def two_tasks(checkpoints: Checkpoints) -> dict[str, tuple[str, str]]:
    """The links `TAG` and `OTHER` of one pull request the hub holds as open, two days old and `OTHER` the newer one,
    each of a task of its own; the task and the session of each."""
    found = {link: checkpoints.outbox.session() for link in (TAG, OTHER)}
    for link, (_task, session) in found.items():
        assert device_link(checkpoints, session, tag=link)[0] == 200
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.pr_link SET same_epoch = 1, same_tag = %s WHERE tag = %s", TAG, OTHER)
    for hours, link in ((49, TAG), (48, OTHER)):
        aged = "UPDATE hub.pr_link SET created_at = created_at - %s * interval '1 hour' WHERE tag = %s"
        desk.execute(aged, hours, link)
    stored_states(checkpoints, one=True)
    return found


def stands(
    checkpoints: Checkpoints, tasks: dict[str, tuple[str, str]], states: dict[str, tuple[str, str | None]]
) -> None:
    """Each link shows its state in its task's lists and in the read of the one link; the workgroup counts the pull
    request once while a link of it is open."""
    reader = checkpoints.scene.reader.browser
    opened = [link for link, state in states.items() if state[0] == "open"]
    for link, (state, reason) in states.items():
        task = tasks[link][0]
        assert tags(page(checkpoints, task=task, state="open")) == ([link] if state == "open" else [])
        assert page(checkpoints, task=task, state="unknown")["items"] == []
        status, single = error(reader.get(f"{path(checkpoints)}/1/{link}"))
        assert status == 200
        for row in (single, page(checkpoints, task=task)["items"][0]):
            assert (row["state"], row["state_reason"], row["stale"]) == (state, reason, state == "open")
    assert agreed(checkpoints) == opened[-1:]
    counts = page(checkpoints, state="open")["counts"]
    assert (counts["open"], counts["stale"], counts["unknown"]) == (len(opened[:1]), len(opened[:1]), 0)


@pytest.mark.parametrize("read", ["before the close", "after the close"])
@pytest.mark.parametrize("closed", [TAG, OTHER], ids=["the older link", "the counted link"])
def test_a_link_closed_beside_one_that_goes_on_leaves_the_open_list_of_its_own_task(
    checkpoints: Checkpoints, closed: str, read: str
) -> None:
    """At once and after each pass, also after the hub read the pull request as open again: it is open by the other
    link, which stands for it, and the closed link has ended for its task. A merge ends both."""
    tasks = two_tasks(checkpoints)
    stands(checkpoints, tasks, {TAG: ("open", None), OTHER: ("open", None)})
    states = {TAG: ("open", None), OTHER: ("open", None), closed: ("ended", "closed")}
    goes_on = OTHER if closed == TAG else TAG
    assert report(checkpoints, item(tasks[closed][1], "closed", tag=closed))[0] == 200
    stands(checkpoints, tasks, states)
    if read == "after the close":
        later = checkpoints.outbox.hub.clock() + timedelta(minutes=1)
        checkpoints.outbox.desk.execute("UPDATE hub.pr_link_pull SET read_at = %s", later)
    for _pass in range(2):
        link_pass(checkpoints)
        stands(checkpoints, tasks, states)
    assert link_pass(checkpoints) == 0
    assert report(checkpoints, item(tasks[goes_on][1], "merged", tag=goes_on))[0] == 200
    for _look in range(2):
        stands(checkpoints, tasks, {TAG: ("ended", "merged"), OTHER: ("ended", "merged")})
        link_pass(checkpoints)


@pytest.mark.parametrize("outcome", ["merged", "closed"])
@pytest.mark.parametrize(
    ("other", "kept"),
    [(None, None), ("closed", None), ("merged", None), (None, "closed"), (None, "merged"), (None, "clean")],
)
def test_a_report_stores_the_states_the_next_pass_works_out(
    checkpoints: Checkpoints, outcome: str, other: str | None, kept: str | None
) -> None:
    """Whatever ended the other link of the pull request before: its outcome, or the state its watch kept."""
    tasks, desk = two_tasks(checkpoints), checkpoints.outbox.desk
    if other is not None:
        assert report(checkpoints, item(tasks[OTHER][1], other, tag=OTHER))[0] == 200
    if kept is not None:
        watched(checkpoints, OTHER, kept)
    link_pass(checkpoints)
    assert report(checkpoints, item(tasks[TAG][1], outcome))[0] == 200

    def stored() -> tuple[Any, list[str]]:
        return desk.rows("SELECT tag, state, reason, stale FROM hub.pr_link_state ORDER BY 1"), agreed(checkpoints)

    at_once = stored()
    link_pass(checkpoints)
    assert stored() == at_once


def test_more_links_closed_beside_others_than_a_batch_holds_follow_in_the_pass(checkpoints: Checkpoints) -> None:
    """A report closes one of two links of six pull requests: five of them, ten links, are stored before the answer; the
    sixth stands in every list and figure as before until the pass the report wakes."""
    pulls = linkstates.BATCH // 2 + 1
    going, _session = checkpoints.outbox.session()
    task, session = checkpoints.outbox.session()
    pairs = [
        (linked(checkpoints, going, number, age=9000), linked(checkpoints, task, 50 + number, session=session))
        for number in range(1, pulls + 1)
    ]
    for first, second in pairs:
        marked = "UPDATE hub.pr_link SET same_epoch = 1, same_tag = %s WHERE tag = %s"
        checkpoints.outbox.desk.execute(marked, second, first)  # the older one of the two is the root
    stored_states(checkpoints)
    assert len(agreed(checkpoints)) == pulls
    assert report(checkpoints, *(item(session, "closed", tag=second) for _first, second in pairs))[0] == 200
    assert len(agreed(checkpoints)) == pulls
    assert len(tags(page(checkpoints, task=task, state="open"))) == 1
    link_pass(checkpoints)
    assert agreed(checkpoints) == sorted(first for first, _second in pairs)
    assert tags(page(checkpoints, task=task, state="open")) == []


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


@pytest.mark.parametrize("moment", ["before the first snapshot", "between two snapshots"])
def test_two_links_marked_same_while_a_pass_has_them_in_two_batches_count_once(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, moment: str
) -> None:
    """A pass planned its batches with two links as two pull requests, then a member marked them as one. Whichever
    batch reads the mark knows only one of the two links: it leaves the pull request out, so the pass never makes both
    of them the counted one, and the next pass works it out."""
    task, _session = checkpoints.outbox.session()
    count = linkstates.PASS_BATCH + 1
    links = sorted(linked(checkpoints, task, number) for number in range(1, count + 1))
    stored_states(checkpoints)
    assert len(agreed(checkpoints)) == count
    scene, hub = checkpoints.scene, checkpoints.outbox.hub
    wg, first, last = UUID(scene.wg), links[0], links[-1]  # the first and the last one the pass takes
    batches, work_out = linkstates._batches, linkstates._work_out
    worked: list[set[str]] = []

    def mark() -> None:
        actor = same.Actor("user", UUID(scene.writer.id), UUID(scene.org))
        with hub.pool.connection() as connection, connection.transaction():
            assert same.mark(connection, wg, actor, [(1, first), (1, last)], now=hub.clock()) == 1

    def planned(connection: Any, *values: Any) -> Any:
        found = list(batches(connection, *values))
        if connection is own:  # and not the batch the mark plans for itself
            homes = [{key[1] for pull in batch for key in pull} for batch in found]
            assert [(first in home, last in home) for home in homes] == [(True, False), (False, True)]
            if moment == "before the first snapshot":
                mark()
        return iter(found)

    def working(connection: Any, each: UUID, keys: Any, *values: Any) -> Any:
        result = work_out(connection, each, keys, *values)
        if connection is own:
            worked.append({key[1] for key in keys})
            if moment == "between two snapshots" and len(worked) == 1:
                mark()  # on a connection of its own, while the first snapshot is still open
        return result

    # every row changes, so the pass stores the figures by what it wrote; the first link is the newest of the two, so
    # the mark counts it, and a batch that took the last one for a pull request of its own would count that as well
    checkpoints.outbox.desk.execute(
        "UPDATE hub.pr_link SET created_at = created_at - CASE WHEN tag = %s THEN 8 ELSE 9 END * interval '1 day'",
        first,
    )
    with hub.pool.connection() as own, monkeypatch.context() as patched:
        patched.setattr(linkstates, "_batches", planned)
        patched.setattr(linkstates, "_work_out", working)
        linkstates.refresh(own, wg, [(1, link) for link in links], hub.clock(), 90)
    assert not any(last in batch for batch in worked)
    assert agreed(checkpoints) == links[:-1]
    link_pass(checkpoints)
    assert agreed(checkpoints) == links[:-1]
    assert link_pass(checkpoints) == 0


def test_a_total_of_another_workgroups_task_is_not_disclosed(checkpoints: Checkpoints, ops: Ops) -> None:  # noqa: F811
    """Through a workgroup the caller reads, a task of another one answers as a task that does not exist: with a stored
    total, with a stored 0, and to a person who reads both workgroups."""
    scene, desk = checkpoints.scene, checkpoints.outbox.desk
    hidden = hidden_workgroup(ops)
    foreign, _session = scene.start_session(wg=hidden)
    own, _session = checkpoints.outbox.session()
    linked(checkpoints, own, 1)
    link_pass(checkpoints)
    assert total(checkpoints, own) == (1, 1)
    assert error(scene.reader.browser.get(f"/v1/workgroups/{hidden}/pr-links"))[0] in (403, 404)
    for stored in (747, 0):
        desk.execute(
            "INSERT INTO hub.pr_link_task_total (task_id, links) VALUES (%s, %s)"
            " ON CONFLICT (task_id) DO UPDATE SET links = EXCLUDED.links",
            *(foreign, stored),
        )
        for person in (scene.reader, scene.writer):
            answers = [
                error(person.browser.get(path(checkpoints), params={"total": "true", "task": task}))
                for task in (foreign, str(uuid7()))
            ]
            assert answers[0] == answers[1] == (200, {"items": [], "next_cursor": None, "titles": {}})
        own_place = f"/v1/workgroups/{hidden}/pr-links"
        status, there = error(scene.writer.browser.get(own_place, params={"total": "true", "task": foreign}))
        assert (status, there["total"]) == (200, stored)


def test_a_tasks_total_counts_no_row_of_another_workgroup(checkpoints: Checkpoints, ops: Ops) -> None:  # noqa: F811
    """A row of another workgroup that names the task, as its own or as the watching one, is in no list of the task:
    neither a pass nor a member's change counts it."""
    desk, hidden = checkpoints.outbox.desk, hidden_workgroup(ops)
    task, _session = checkpoints.outbox.session()
    linked(checkpoints, task, 1)
    desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, linked_by, sealed, created_at)"
        " SELECT %s, l.epoch, l.tag, l.task_id, l.session_id, l.linked_by, l.sealed, l.created_at FROM hub.pr_link l"
        " WHERE l.wg_id = %s",
        *(hidden, checkpoints.scene.wg),
    )
    link_pass(checkpoints)
    assert total(checkpoints, task) == (1, 1)
    desk.execute("UPDATE hub.pr_link_state SET watcher_id = %s WHERE wg_id = %s", task, hidden)
    body = {"epoch": 1, "tag": tag(2), "sealed": BODY, "task_id": task}
    assert error(checkpoints.scene.writer.browser.post(path(checkpoints), json=body))[0] == 201
    assert total(checkpoints, task) == (2, 2)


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


@pytest.mark.parametrize("ended", [False, True], ids=["goes on", "reported as ended"])
def test_a_changed_watching_task_moves_a_link_together_with_the_totals(checkpoints: Checkpoints, ended: bool) -> None:
    """Between two passes another open task becomes the watching one, then a device makes the link its own: the lists
    keep the stored watching task as their totals do, and both move with the pass. An end the device reports before
    that pass takes the link from no list: the task that was watching it owns it."""
    old, _session = checkpoints.outbox.session()
    first, one = checkpoints.outbox.session()
    second, two = checkpoints.outbox.session()
    adopted, desk = linked(checkpoints, old, 20), checkpoints.outbox.desk
    linked(checkpoints, second, 1)
    adopt(checkpoints, adopted, first, one)
    close(checkpoints, old)

    def lists() -> list[tuple[int | None, list[str]]]:
        found = [page(checkpoints, task=task, total="true") for task in (first, second)]
        return [(listing.get("total"), sorted(tags(listing))) for listing in found]

    assert lists() == [(None, []), (None, [tag(1)])]
    link_pass(checkpoints)
    before = [(1, [adopted]), (1, [tag(1)])]
    after = [(0, []), (2, sorted([tag(1), adopted]))]
    assert lists() == before
    checkpoints.outbox.hub.clock.advance(1)
    adopt(checkpoints, adopted, second, two)
    assert lists() == before
    link_pass(checkpoints)
    assert lists() == after
    # the watching task owns the link now: a change of another link counts it once before the next pass, as after it
    taken = "UPDATE hub.pr_link SET task_id = %s, session_id = %s, linked_by = NULL WHERE tag = %s"
    desk.execute(taken, second, two, adopted)
    remove(checkpoints, tag(1))
    stored = "SELECT watcher_id::text FROM hub.pr_link_state WHERE tag = %s"
    assert desk.rows(stored, adopted) == [(second,)]
    if ended:
        assert report(checkpoints, item(two, "closed", tag=adopted))[0] == 200
        assert desk.rows(stored, adopted) == [(None,)]
    for _look in range(2):
        assert lists() == [(0, []), (1, [adopted])]
        link_pass(checkpoints)


def test_the_reported_end_of_an_adopted_link_leaves_the_total_of_the_task_that_watched_it(
    checkpoints: Checkpoints,
) -> None:
    """A link of a closed task with an outcome is in the list of its own task alone (`watch.watching_sql`)."""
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


def test_a_reported_outcome_wakes_the_job_of_the_pull_requests_the_platform_created(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In a repository the hub cannot read the outcome ends the kept pull request (ADR-4675); one that changed nothing
    wakes nobody."""
    session = two_reported_links(checkpoints)
    woken: list[str] = []
    monkeypatch.setattr(created, "wake_job", woken.append)
    for outcome, wakes in (("open", 0), ("closed", 1), ("closed", 1), ("open", 2), ("merged", 3)):
        assert report(checkpoints, item(session, outcome))[0] == 200
        assert woken == [created.JOB] * wakes, outcome


def reported_ended(checkpoints: Checkpoints, count: int) -> tuple[str, list[str]]:
    """A session with `count` links, all of them reported as closed; the session and the links. The hub holds no pull
    request of them, so only the device says whether one goes on, and no row of the hub shows a pass the way back."""
    task, session = checkpoints.outbox.session()
    links = [linked(checkpoints, task, number, session=session) for number in range(1, count + 1)]
    link_pass(checkpoints)
    assert report(checkpoints, *(item(session, "closed", tag=link) for link in links))[0] == 200
    assert {state_of(checkpoints, link) for link in links} == {("ended", "closed")}
    link_pass(checkpoints)
    return session, links


def without_walk(monkeypatch: pytest.MonkeyPatch) -> None:
    """The passes look only at the links that go on and those they were asked for."""
    monkeypatch.setattr(linkstates, "_NEXT", f"SELECT * FROM ({linkstates._NEXT}) walk WHERE false")


def test_every_link_a_report_opens_again_goes_on_after_the_pass_it_wakes(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Eleven links: one batch before the answer, the one beyond it in the woken pass and not in the walk."""
    session, links = reported_ended(checkpoints, linkstates.BATCH + 1)
    without_walk(monkeypatch)
    woken: list[str] = []
    monkeypatch.setattr(linkstates, "wake_job", woken.append)
    assert report(checkpoints, *(item(session, "open", tag=link) for link in links))[0] == 200
    states = Counter(state_of(checkpoints, link)[0] for link in links)
    assert (states, woken) == ({"unknown": linkstates.BATCH, "ended": 1}, [linkstates.JOB])
    unknown = page(checkpoints, state="unknown", total="true", limit="50")
    assert unknown["total"] == len(unknown["items"]) == linkstates.BATCH
    link_pass(checkpoints)
    unknown = page(checkpoints, state="unknown", total="true", limit="50")
    assert unknown["total"] == len(unknown["items"]) == len(links)
    assert linkstates.ASKED.take() == {}


def test_a_report_that_ends_and_opens_links_stores_both(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page of closes and reopenings, more of these than a batch: the ends and the first reopenings before the answer,
    the others in the pass."""
    session, links = reported_ended(checkpoints, linkstates.BATCH + 2)
    task = checkpoints.outbox.desk.rows("SELECT task_id::text FROM hub.pr_link LIMIT 1")[0][0]
    going = [linked(checkpoints, task, number, session=session) for number in range(31, 34)]
    link_pass(checkpoints)
    without_walk(monkeypatch)
    items = [item(session, "open", tag=link) for link in links] + [item(session, "closed", tag=link) for link in going]
    items = items[::2] + items[1::2]
    assert report(checkpoints, *items)[0] == 200
    assert {state_of(checkpoints, link) for link in going} == {("ended", "closed")}
    assert page(checkpoints, state="unknown", total="true")["total"] == linkstates.BATCH
    link_pass(checkpoints)
    unknown = page(checkpoints, state="unknown", total="true", limit="50")
    assert (sorted(tags(unknown)), unknown["total"]) == (sorted(links), len(links))
    assert {state_of(checkpoints, link) for link in going} == {("ended", "closed")}


def test_everything_else_of_an_ended_link_follows_in_the_pass_the_report_wakes(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A report stores the end of a link alone. One pass later, without the walk, the row also shows the auto-merge of
    the ended link, and one nobody had worked out before has its task and counts in the total of its task's list."""
    task, session = checkpoints.outbox.session()
    known = linked(checkpoints, task, 1, session=session)
    tied(checkpoints, known)
    merge_account(checkpoints)
    auto_state(checkpoints, known, "waiting", "checks")
    link_pass(checkpoints)
    without_walk(monkeypatch)
    fresh = linked(checkpoints, task, 2, session=session)
    desk, hub, wg = checkpoints.outbox.desk, checkpoints.outbox.hub, UUID(checkpoints.scene.wg)

    def stored() -> dict[str, tuple[Any, Any]]:
        query = "SELECT tag, task_id::text, shown->'auto_merge' FROM hub.pr_link_state"
        return {row[0]: (row[1], row[2]) for row in desk.rows(query)}

    assert report(checkpoints, *(item(session, "closed", tag=link) for link in (known, fresh)))[0] == 200
    assert {state_of(checkpoints, link) for link in (known, fresh)} == {("ended", "closed")}
    with hub.pool.connection() as connection:
        views = automerge.views(connection, wg, [(1, known), (1, fresh)])
    right = {link: (task, views[1, link]) for link in (known, fresh)}
    assert all(stored()[link] != right[link] for link in (known, fresh))
    assert total(checkpoints, task) == (1, 2)
    link_pass(checkpoints)
    assert stored() == right
    assert total(checkpoints, task) == (2, 2)
    assert linkstates.ASKED.take() == {}
    assert link_pass(checkpoints) == 0


def test_a_report_asks_the_pass_for_the_ended_links_and_not_for_those_worked_out(checkpoints: Checkpoints) -> None:
    session, [again] = reported_ended(checkpoints, 1)
    task = checkpoints.outbox.desk.rows("SELECT task_id::text FROM hub.pr_link LIMIT 1")[0][0]
    going = linked(checkpoints, task, 31, session=session)
    link_pass(checkpoints)
    assert linkstates.ASKED.take() == {}
    assert report(checkpoints, item(session, "open", tag=again), item(session, "closed", tag=going))[0] == 200
    assert linkstates.ASKED.take() == {UUID(checkpoints.scene.wg): [(1, going)]}


def test_the_pages_are_told_once_per_organization_by_the_first_pass_that_ends(
    checkpoints: Checkpoints, published: publish.MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pass that finds another process at work, or that fails, leaves the frame to the next one."""
    monkeypatch.setattr(linkstates, "wake_job", lambda _job: None)
    hub, pages = checkpoints.outbox.hub, (UUID(str(checkpoints.scene.org)), UUID(str(checkpoints.scene.wg)))

    def told() -> int:
        return len([item for item in published.items() if item.frame == "pulls"])

    before = told()
    linkstates.wake()
    link_pass(checkpoints)
    assert told() == before  # a wake without an organization tells nobody
    for _ in range(2):
        linkstates.wake_to_tell([pages])
    with hub.pool.connection() as holder:
        holder.execute("SELECT pg_advisory_lock(%s)", (linkstates.LOCK_KEY,))
        assert link_pass(checkpoints) == 0
        holder.execute("SELECT pg_advisory_unlock(%s)", (linkstates.LOCK_KEY,))
    with monkeypatch.context() as broken:
        broken.setattr(linkstates, "_GONE", "SELECT 1 / 0")
        with pytest.raises(psycopg.errors.DivisionByZero):
            link_pass(checkpoints)
    assert told() == before
    link_pass(checkpoints)
    link_pass(checkpoints)
    assert told() == before + 1


@pytest.mark.parametrize("how", ["an error", "a link left to the next pass"])
def test_the_pages_of_a_workgroup_whose_rows_are_not_stored_are_told_by_the_first_pass_that_stores_them(
    checkpoints: Checkpoints, published: publish.MemoryPublisher, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """Red before: the frame went out all the same and the organization was forgotten, so its pages read the old rows
    and nobody told them of the new ones. A lasting failure sends no frame and wakes no pass; another organization
    whose rows are stored is told at once."""
    woken: list[str] = []
    monkeypatch.setattr(linkstates, "wake_job", woken.append)
    task, _session = checkpoints.outbox.session()
    linked(checkpoints, task, 1)
    link_pass(checkpoints)
    org, wg = UUID(str(checkpoints.scene.org)), UUID(str(checkpoints.scene.wg))
    other = (uuid7(), uuid7())

    def told() -> list[str]:
        return [str(item.data["org_id"]) for item in published.items() if item.frame == "pulls"]

    def failing(_connection: Any, each: UUID, keys: Any, *_values: Any, **_named: Any) -> Any:
        if how == "an error":
            raise RuntimeError("invented")
        linkstates.ASKED.add(each, keys)
        return 0, {}

    before = told()
    linkstates.wake_to_tell([(org, wg), (UUID(str(other[0])), UUID(str(other[1])))])
    woken.clear()
    with monkeypatch.context() as broken:
        broken.setattr(linkstates, "refresh", failing)
        for _ in range(3):
            assert link_pass(checkpoints) == 0
            assert told() == [*before, str(other[0])]
    link_pass(checkpoints)
    assert told() == [*before, str(other[0]), str(org)]
    link_pass(checkpoints)
    assert (told(), woken) == ([*before, str(other[0]), str(org)], [])


@pytest.mark.parametrize("ends", ["well", "with an error"])
def test_a_pass_tells_the_pages_of_a_stored_reason_nobody_asked_it_to_tell(
    checkpoints: Checkpoints, published: publish.MemoryPublisher, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    """The process that changed the reason ended before its pass, so nothing in memory names the organization: the pass
    that stores the row tells its pages once, or the next one when the workgroup fails after the row was stored. Red
    before: the row changed and no page learned of it. A pass that changes no reason tells nobody."""
    task, _session = checkpoints.outbox.session()
    link, desk = linked(checkpoints, task, 1), checkpoints.outbox.desk
    tied(checkpoints, link)
    merge_account(checkpoints)
    auto_state(checkpoints, link, "waiting", "checks")
    link_pass(checkpoints)

    def told() -> int:
        return len([item for item in published.items() if item.frame == "pulls"])

    def reason() -> Any:
        return desk.rows("SELECT shown -> 'auto_merge' ->> 'reason' FROM hub.pr_link_state WHERE tag = %s", link)[0][0]

    before, real = told(), linkstates.refresh
    link_pass(checkpoints)
    assert (reason(), told()) == ("checks", before)

    def fails(connection: Any, *values: Any, **named: Any) -> Any:
        real(connection, *values, **named)
        raise RuntimeError("invented")

    desk.execute("UPDATE hub.auto_merge_state SET reason = 'heavy_rows' WHERE tag = %s", link)
    if ends == "with an error":
        with monkeypatch.context() as broken:
            broken.setattr(linkstates, "refresh", fails)
            link_pass(checkpoints)
        assert (reason(), told()) == ("heavy_rows", before)
    link_pass(checkpoints)
    assert (reason(), told()) == ("heavy_rows", before + 1)
    desk.execute("UPDATE hub.auto_merge_state SET refusals = 1 WHERE tag = %s", link)
    assert link_pass(checkpoints) == 1  # the row changed, what the list says of the wait did not
    assert told() == before + 1


@pytest.mark.parametrize(
    ("wake", "lines"),
    [
        ("none", 1),
        ("of nobody", 1),
        ("before the pass", 0),
        ("while the pass runs", 0),
        ("after the pass", 0),
        ("of a change of the links", 0),
        ("before a pass that fails", 0),
        ("none, and no decision", 0),
    ],
)
def test_a_reason_no_wake_announced_is_logged_once_as_lost(
    checkpoints: Checkpoints,
    published: publish.MemoryPublisher,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    wake: str,
    lines: int,
) -> None:
    """KONZEPT E-105: what the safety net finds is a defect of the event path. Red before: the page was told and no line
    said that the wake was lost. A decision with its wake, early, late or while the pass runs, is told and not logged,
    nor is a reason that changes without a decision; a wake that names no workgroup announces none."""
    monkeypatch.setattr(linkstates, "wake_job", lambda _job: None)
    task, _session = checkpoints.outbox.session()
    link, desk, hub = linked(checkpoints, task, 1), checkpoints.outbox.desk, checkpoints.outbox.hub
    tied(checkpoints, link)
    merge_account(checkpoints)
    auto_state(checkpoints, link, "waiting", "checks")
    link_pass(checkpoints)
    org, wg = UUID(str(checkpoints.scene.org)), UUID(str(checkpoints.scene.wg))
    real = linkstates.refresh

    def told() -> int:
        return len([item for item in published.items() if item.frame == "pulls"])

    def lost() -> list[str]:
        return [text for text in caplog.messages if linkstates.LOST_METRIC in text]

    def woken(connection: Any, *values: Any, **named: Any) -> Any:
        found = real(connection, *values, **named)
        linkstates.wake_to_tell([(org, wg)])
        return found

    def fails(*_values: Any, **_named: Any) -> Any:
        raise RuntimeError("invented")

    before = told()
    if wake == "none, and no decision":
        desk.execute("UPDATE hub.auto_merge_release SET enabled = false WHERE wg_id = %s", checkpoints.scene.wg)
    else:
        decided = "UPDATE hub.auto_merge_state SET reason = 'heavy_rows', updated_at = updated_at + interval '1 second'"
        desk.execute(f"{decided} WHERE tag = %s", link)
    if wake in ("before the pass", "before a pass that fails"):
        linkstates.wake_to_tell([(org, wg)])
    if wake == "of nobody":
        linkstates.wake()
    if wake == "of a change of the links":
        linkstates.ASKED.add(wg, [(1, link)])
    with monkeypatch.context() as patched:
        if wake == "while the pass runs":
            patched.setattr(linkstates, "refresh", woken)
        if wake == "before a pass that fails":
            patched.setattr(linkstates, "refresh", fails)
        link_pass(checkpoints)
    if wake == "after the pass":
        linkstates.wake_to_tell([(org, wg)])
    link_pass(checkpoints)
    assert (told() > before, lost()) == (True, [])  # told at once; whether the wake is only late shows later
    for _ in range(3):
        hub.clock.advance(linkstates.ANNOUNCED_WITHIN.total_seconds())
        link_pass(checkpoints)
        assert len(lost()) == lines
    assert all(f"wg={wg} links=1:" in text for text in lost())


ORDERS: dict[str, str] = {
    "one finding": "decide pass 59 pass =0 1 pass =1 60 pass =1",
    "a second finding within the time of the first": "decide pass 20 decide pass 40 pass =1 20 pass =2 60 pass =2",
    "a wake in time": "decide pass 59 wake pass 60 pass =0",
    "a wake after the time and before the next pass": "decide pass 60 wake =0 pass =1 60 pass =1",
    "a wake after the time of the first of two": "decide pass 20 decide pass 40 wake pass =1 60 pass =1",
    "a wake an earlier pass used": "wake pass decide pass 60 pass =1",
    "a pass that fails after the time": "decide pass 60 down =1 wake pass =1",
    "a pass without the lock after the time": "decide pass 60 busy =1 pass =1",
    "a workgroup that fails after it stored the first": "decide half decide pass 60 pass =2 60 pass =2",
    "a wake before a pass that fails": "decide wake down pass 60 pass =0",
    "a wake before a pass without the lock": "decide wake busy pass 60 pass =0",
    "a process that ends before its pass": "decide restart pass 60 pass =1",
    "a process that ends within the time": "decide pass restart 60 pass =0",
}
"""Orders of what happens, each `=` with the lines logged so far. `decide` stores another reason of both links and
announces nothing, `half` is a pass whose workgroup fails after its rows were stored, `down` one that fails as a whole,
`busy` one while another process holds the lock, and a number lets that many seconds pass. The last order is a limit:
what waits in the memory of a process ends with it."""


def play(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, order: str, lost: Callable[[], list[str]]) -> None:
    """Play one of `ORDERS` with two links of one workgroup."""
    monkeypatch.setattr(linkstates, "wake_job", lambda _job: None)
    task, _session = checkpoints.outbox.session()
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    links = [linked(checkpoints, task, number) for number in (1, 2)]
    merge_account(checkpoints)
    for link in links:
        tied(checkpoints, link)
        auto_state(checkpoints, link, "waiting", "checks")
    link_pass(checkpoints)
    pages = (UUID(str(checkpoints.scene.org)), UUID(str(checkpoints.scene.wg)))
    real = linkstates.refresh

    def decide() -> None:
        desk.execute(
            "UPDATE hub.auto_merge_state SET updated_at = updated_at + interval '1 second',"
            " reason = CASE WHEN reason = 'checks' THEN 'heavy_rows' ELSE 'checks' END WHERE tag = ANY(%s)",
            links,
        )

    def half() -> None:
        def fails(connection: Any, *values: Any, **named: Any) -> Any:
            real(connection, *values, **named)
            raise RuntimeError("invented")

        with monkeypatch.context() as broken:
            broken.setattr(linkstates, "refresh", fails)
            link_pass(checkpoints)

    def down() -> None:
        with monkeypatch.context() as broken:
            broken.setattr(linkstates, "_GONE", "SELECT 1 / 0")
            with pytest.raises(psycopg.errors.DivisionByZero):
                link_pass(checkpoints)

    def busy() -> None:
        with hub.pool.connection() as holder:
            holder.execute("SELECT pg_advisory_lock(%s)", (linkstates.LOCK_KEY,))
            link_pass(checkpoints)
            holder.execute("SELECT pg_advisory_unlock(%s)", (linkstates.LOCK_KEY,))

    def restart() -> None:
        for name, kind in (("ASKED", "Asked"), ("TELL", "Tell"), ("UNANNOUNCED", "Unannounced")):
            monkeypatch.setattr(linkstates, name, getattr(linkstates, kind)())

    steps: dict[str, Callable[[], Any]] = {
        "decide": decide,
        "pass": lambda: link_pass(checkpoints),
        "wake": lambda: linkstates.wake_to_tell([pages]),
        "half": half,
        "down": down,
        "busy": busy,
        "restart": restart,
    }
    for place, step in enumerate(order.split()):
        if step.startswith("="):
            assert len(lost()) == int(step[1:]), (order, place)
        elif step.isdigit():
            hub.clock.advance(int(step))
        else:
            steps[step]()
    assert all(f"wg={pages[1]} links=2:" in text for text in lost())


@pytest.mark.parametrize("order", ORDERS.values(), ids=ORDERS.keys())
def test_every_finding_without_a_wake_in_its_own_time_is_logged_exactly_once(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, order: str
) -> None:
    """KONZEPT E-105. Red before: a second finding of a workgroup took the time of the first and was never logged, a
    wake after the time removed a finding before a pass logged it, and what a failed workgroup left to the next pass
    passed for a wake there."""
    play(checkpoints, monkeypatch, order, lambda: [text for text in caplog.messages if linkstates.LOST_METRIC in text])


def test_the_findings_beyond_the_memory_bound_are_logged_and_not_forgotten(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """`UNANNOUNCED_MAX`: the oldest finding is logged at once, the newer one in its time, each once."""
    monkeypatch.setattr(linkstates, "UNANNOUNCED_MAX", 1)

    def lost() -> list[str]:
        return [text for text in caplog.messages if linkstates.LOST_METRIC in text]

    play(checkpoints, monkeypatch, "decide pass =0 10 decide pass =1 50 pass =1 10 pass =2 60 pass =2", lost)
    assert ["no more of them can wait" in text for text in lost()] == [True, False]


@pytest.mark.parametrize("grouped", [False, True], ids=["alone", "beside a link that goes on"])
def test_a_reported_close_of_a_link_the_watch_kept_as_merged_stores_the_merge(
    checkpoints: Checkpoints, grouped: bool
) -> None:
    """The end stored with the report is the one the pass works out: the kept merge is final for each link."""
    session, desk = two_reported_links(checkpoints), checkpoints.outbox.desk
    if grouped:
        desk.execute("UPDATE hub.pr_link SET same_epoch = 1, same_tag = %s WHERE tag = %s", TAG, OTHER)
        desk.execute("UPDATE hub.pr_link_pull SET number = 1")
    watched(checkpoints, TAG, "merged")
    ended, left = ((TAG, OTHER), []) if grouped else ((TAG,), [OTHER])
    assert report(checkpoints, item(session, "closed"))[0] == 200
    for _look in range(2):  # at once, and the same after a pass
        assert {state_of(checkpoints, link) for link in ended} == {("ended", "merged")}
        assert agreed(checkpoints) == left
        link_pass(checkpoints)


@pytest.mark.parametrize("kept", ["merged", "closed"])
@pytest.mark.parametrize("same_pull", [False, True], ids=["another pull request", "the same"])
def test_a_reported_close_beside_an_end_kept_by_another_name_ends_its_own_link_as_the_pass_does(
    checkpoints: Checkpoints, kept: str, same_pull: bool
) -> None:
    """The other link's name says another pull request, so the end on its watch says nothing of the reported one: what
    the report stores is what the pass works out."""
    session, desk = two_reported_links(checkpoints), checkpoints.outbox.desk
    desk.execute("UPDATE hub.pr_link SET same_epoch = 1, same_tag = %s WHERE tag = %s", TAG, OTHER)
    if same_pull:
        desk.execute("UPDATE hub.pr_link_pull SET number = 1")
    tied(checkpoints, TAG)
    desk.execute(
        "UPDATE hub.pr_link_pull p SET repo = r.full_name, number = 1 FROM hub.core_repo r WHERE %s OR p.tag = %s",
        same_pull,
        TAG,
    )
    watched(checkpoints, OTHER, kept)
    desk.execute("UPDATE hub.pr_link_watch SET checked_at = checked_at - interval '1 hour'")
    link_pass(checkpoints)
    assert report(checkpoints, item(session, "closed"))[0] == 200
    # `counted` as the lists and figures read it: of an ended link the pass brings it up to date
    query = "SELECT tag, state, reason, counted AND state <> 'ended' FROM hub.pr_link_state ORDER BY tag"
    at_once = desk.rows(query)
    assert state_of(checkpoints, TAG) == ("ended", kept if same_pull else "closed")
    link_pass(checkpoints)
    assert desk.rows(query) == at_once


def reopened_beside_another_name(checkpoints: Checkpoints, count: int, kept: str = "closed") -> tuple[str, list[Any]]:
    """`count` pull requests of two links each, `(first, second)`: the first is tied to a pull request, the second named
    as another one and not tied. The watch kept an end of both an hour ago (`kept` of the second), no device reported an
    outcome, and the reader read the tied pull request as open since. So the first link is open and the second has
    ended by its own watch; the session of all links."""
    task, session = checkpoints.outbox.session()
    desk = checkpoints.outbox.desk
    pairs = []
    for number in range(1, count + 1):
        first = linked(checkpoints, task, number, session=session)
        second = linked(checkpoints, task, 50 + number, session=session)
        desk.execute("UPDATE hub.pr_link SET same_epoch = 1, same_tag = %s WHERE tag = %s", first, second)
        tied(checkpoints, first)
        watched(checkpoints, first, "closed")
        watched(checkpoints, second, kept)
        pairs.append((first, second))
    held_open(checkpoints)
    desk.execute(
        "UPDATE hub.pr_link_pull p SET repo = r.full_name, number = CASE WHEN l.same_tag IS NULL THEN 1 ELSE 2 END"
        " FROM hub.pr_link l JOIN hub.pr_involvement i ON i.wg_id = l.wg_id"
        " AND i.tag = coalesce(l.same_tag, l.tag) JOIN hub.core_pull_task e ON e.id = i.id"
        " JOIN hub.core_repo r ON r.id = e.repo_id WHERE l.wg_id = p.wg_id AND l.tag = p.tag"
    )
    link_pass(checkpoints)
    for first, second in pairs:
        assert [state_of(checkpoints, link) for link in (first, second)] == [("open", None), ("ended", kept)]
    assert agreed(checkpoints) == sorted(first for first, _second in pairs)
    return session, pairs


@pytest.mark.parametrize("kept", ["merged", "closed"])
@pytest.mark.parametrize("told", [0, 1], ids=["the open link", "the link stored as ended"])
def test_a_reported_close_ends_a_pull_request_opened_again_whichever_of_its_links_it_names(
    checkpoints: Checkpoints, told: int, kept: str
) -> None:
    """Every link has an end, and the reported one is newer than the read as open: the pull request has ended before the
    report is answered, also where the reported link was stored as ended before."""
    session, [pair] = reopened_beside_another_name(checkpoints, 1, kept)
    assert report(checkpoints, item(session, "closed", tag=pair[told]))[0] == 200
    for _look in range(2):  # at once, and the same after a pass
        assert [state_of(checkpoints, link) for link in pair] == [("ended", "closed"), ("ended", kept)]
        assert agreed(checkpoints) == []
        counts = page(checkpoints, state="open")["counts"]
        assert (counts["open"], counts["unknown"]) == (0, 0)
        link_pass(checkpoints)


def test_more_ends_of_links_that_say_different_pull_requests_than_a_batch_holds_follow_in_the_pass(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A report names one stored ended link of each of six such pull requests: five of them, ten links, are stored
    before the answer, the sixth by the pass it wakes and not by its walk."""
    pulls = linkstates.BATCH // 2 + 1
    session, pairs = reopened_beside_another_name(checkpoints, pulls)
    without_walk(monkeypatch)
    assert report(checkpoints, *(item(session, "closed", tag=second) for _first, second in pairs))[0] == 200
    assert len(agreed(checkpoints)) == 1
    link_pass(checkpoints)
    assert agreed(checkpoints) == []
    assert {state_of(checkpoints, link) for pair in pairs for link in pair} == {("ended", "closed")}


def test_a_reopening_the_lock_kept_from_its_state_is_stored_by_the_pass(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another writer holds the lock of the figures while a report opens a link again; the first pass of the workgroup
    fails and leaves the link asked for, the next one stores it."""
    session, [link] = reported_ended(checkpoints, 1)
    without_walk(monkeypatch)
    with checkpoints.outbox.hub.pool.connection() as holder, holder.transaction():
        linkstates.hold(holder, UUID(checkpoints.scene.wg))
        assert report(checkpoints, item(session, "open", tag=link))[0] == 200
    assert state_of(checkpoints, link) == ("ended", "closed")

    def refresh(connection: Any, *_: Any, **_named: Any) -> Any:
        connection.execute("SELECT 1 / 0")

    with monkeypatch.context() as patched:
        patched.setattr(linkstates, "refresh", refresh)
        assert link_pass(checkpoints) == 0
    link_pass(checkpoints)
    assert state_of(checkpoints, link)[0] == "unknown"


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

    def slow(pool: Any, each: UUID, keys: Any, work: Callable[[Any], Any], wait_ms: int) -> None:
        waits.append((each, wait_ms))
        afterwards(pool, each, keys, work, wait_ms)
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
