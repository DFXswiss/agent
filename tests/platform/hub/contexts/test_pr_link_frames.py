"""U-HUB-contexts (contracts/changes/PULLS-LINKS-FRAME.md): the live frame `pr_links` says to the readers of a
workgroup that its stored lists or figures changed, after the commit that changed them and only then; and what changes
an input of a link begins the pass of the job `contexts.link_states` at once, without its interval (KONZEPT E-105)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest

from agent_hub.contexts import jobs, linkstates, watch
from agent_hub.crypto.ids import uuid7
from agent_hub.pulls import handoff, linked
from agent_hub.sessions.effects import Effects
from agent_hub.stream import publish
from tests.platform.hub.contexts.support import (
    Checkpoints,
    auto_state,
    error,
    job_context,
    link_pass,
    merge_account,
    stored_states,
    tied,
)
from tests.platform.hub.contexts.test_pr_link_states import page, state_of, tags, watched
from tests.platform.hub.contexts.test_pr_links import OTHER, TAG
from tests.platform.hub.contexts.test_pr_links import post as device_link
from tests.platform.hub.contexts.test_pr_outcomes import item, report
from tests.platform.hub.contexts.test_pr_stale_people import BODY, path, put_person, tag
from tests.platform.hub.contexts.test_pr_stale_people import linked as made


@pytest.fixture(autouse=True)
def nothing_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    """No link another test of this process left to the next pass."""
    monkeypatch.setattr(linkstates, "ASKED", linkstates.Asked())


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


def test_an_end_the_hub_reads_begins_the_pass(
    checkpoints: Checkpoints, published: publish.MemoryPublisher, woken: list[str]
) -> None:
    """The delivery of GitHub that closed the pull request begins the pass after its commit, and so does nothing that
    opens or ends none."""
    task, _session = checkpoints.outbox.session()
    link = made(checkpoints, task, 1)
    tied(checkpoints, link)
    link_pass(checkpoints)
    told(published)
    for event, action, begun in (
        ("pull_request", "closed", True),
        ("pull_request", "reopened", True),
        ("pull_request", "opened", True),
        ("pull_request", "edited", False),
        ("pull_request_review", "submitted", False),
    ):
        with checkpoints.outbox.hub.pool.connection() as connection:
            now = checkpoints.outbox.hub.clock()
            payload = {"action": action, "repository": {"full_name": "example-org/of-no-list"}}
            reads = handoff.hand_off_safely(connection, event, payload, 1, now)
        assert woken == []  # never before the commit
        handoff.enqueue(reads)
        assert woken == ([linkstates.JOB] if begun else []), (event, action)
        woken.clear()
    checkpoints.outbox.desk.execute("UPDATE hub.core_pull SET state = 'merged'")
    link_pass(checkpoints)
    assert state_of(checkpoints, link) == ("ended", "merged")
    assert told(published) == one(checkpoints)


def test_the_jobs_that_write_a_watch_begin_the_pass(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, woken: list[str]
) -> None:
    """Only when they wrote something: the outcomes the watch settles and the hub's own reads."""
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
    monkeypatch.setattr(linked, "read_pass", lambda *_values: 1)
    linked.run_pass(context)
    assert woken == [linkstates.JOB] * 2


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
