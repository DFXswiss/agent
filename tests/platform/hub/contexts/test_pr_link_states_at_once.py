"""U-HUB-contexts (contracts/changes/PULLS-LINK-STATES.md, "Hub"): a member's change of a link and the end a device
reports leave the stored states, the figures and the totals of the tasks' lists right in their own transaction. Every
test reads with the next request, without a pass of the job `contexts.link_states` in between."""

from __future__ import annotations

from dataclasses import replace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.contexts import linkstates, same
from agent_hub.contexts.linkstates import rows_of
from agent_hub.crypto.ids import uuid7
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
    """The stored total of a task's list, and the number of its rows."""
    listing = page(checkpoints, task=task, total="true", limit="200", **query)
    return listing["total"], len(listing["items"])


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
    """The first `BATCH` links of a naming in its own transaction, the others in the pass it wakes; a rename takes the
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
    """The task's own links and those of a closed task it is the watching task of; null before a pass counted it and
    with `state`; a link that moves to another task counts there."""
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
    assert page(checkpoints, total="true")["total"] is None  # the list of every link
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
