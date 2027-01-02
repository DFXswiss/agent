"""U-HUB-contexts ADR-608 section 7 (a conflict that stands still): the hub decides when a resting task is told its
conflicts again (`remind` of the assignment, `agent_hub.contexts.watch._reminders`), and a report `reminded` starts the
time anew. A report that reads `clean` forgets what was told.

Red on the old state: nothing told a resting session again of a conflict outside the core repositories unless the base
moved, and every commit of the base did.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.contexts import watch as hub_watch
from agent_hub.crypto.ids import uuid7
from agent_hub.openpulls import store as openpulls_store
from agent_hub.stream import publish
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.contexts.support import Checkpoints, tied
from tests.platform.hub.contexts.test_pr_links import OTHER, TAG, sealed
from tests.platform.hub.contexts.test_pr_links import post as device_link
from tests.platform.hub.contexts.test_pr_watch import KEY, NEWER, answer, item, links, report, scene, state, watched

pytestmark = without_auto_fix


def reminds(checkpoints: Checkpoints) -> dict[str, Any]:
    """Tag -> `remind` of the assignment's items that carry one."""
    return {entry["tag"]: entry["remind"] for entry in watched(checkpoints)["items"] if "remind" in entry}


def told(checkpoints: Checkpoints, session_state: str = "idle") -> tuple[str, str, str]:
    """A resting session that was told its conflict: the task, the session and the time it was told."""
    task, session = scene(checkpoints)
    assert report(checkpoints, item(told_session_id=session)) == (200, {"items": [answer("told")]})
    state(checkpoints, session, session_state)
    return task, session, links(checkpoints)[0]["watch"]["told_at"]


@pytest.mark.parametrize("session_state", ["idle", "suspended"])
def test_a_standing_conflict_is_due_after_the_interval_and_again_after_the_reminder(
    checkpoints: Checkpoints, published: publish.MemoryPublisher, session_state: str
) -> None:
    """Reports of the same conflict between leave the time as it is; `reminded` starts it anew and shows the readers
    the new time; `clean` ends it."""
    clock = checkpoints.outbox.hub.clock
    _task, session, at = told(checkpoints, session_state)
    for _ in range(5):
        clock.advance(hub_watch.REMIND_AFTER_S // 6)
        assert report(checkpoints, item(told_session_id=session))[0] == 200
        assert reminds(checkpoints) == {}
    clock.advance(hub_watch.REMIND_AFTER_S // 6)
    assert reminds(checkpoints) == {TAG: at}
    assert reminds(checkpoints) == {TAG: at}  # due until the device reports the prompt
    published.clear()
    assert report(checkpoints, item(told_session_id=session, reminded=True)) == (200, {"items": [answer("told")]})
    again = links(checkpoints)[0]["watch"]["told_at"]
    assert again > at
    assert [frame.data["watch"]["told_at"] for frame in published.items() if frame.frame == hub_watch.FRAME] == [again]
    assert reminds(checkpoints) == {}
    clock.advance(hub_watch.REMIND_AFTER_S)
    assert reminds(checkpoints) == {TAG: again}
    assert report(checkpoints, item("clean"))[0] == 200
    assert reminds(checkpoints) == {}
    assert report(checkpoints, item())[0] == 200  # it conflicts again: untold, so told anew and not reminded
    clock.advance(hub_watch.REMIND_AFTER_S)
    assert (reminds(checkpoints), watched(checkpoints)["items"][0]["told_key"]) == ({}, None)


def test_a_task_that_works_or_a_person_interrupted_is_not_reminded(checkpoints: Checkpoints) -> None:
    """Not while the session, a subagent or an operation of the task works; not after a person's interrupt."""
    desk, clock = checkpoints.outbox.desk, checkpoints.outbox.hub.clock
    _task, session, at = told(checkpoints)
    clock.advance(hub_watch.REMIND_AFTER_S)
    state(checkpoints, session, "working")
    assert reminds(checkpoints) == {}
    state(checkpoints, session, "idle")
    assert reminds(checkpoints) == {TAG: at}
    child, operation = uuid7(), uuid7()
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, id, 1, 'working', %s FROM hub.session"
        " WHERE id = %s",
        child,
        clock(),
        session,
    )
    assert reminds(checkpoints) == {}
    state(checkpoints, child, "stopped")
    desk.execute(
        "INSERT INTO hub.operation (id, task_id, session_id, org_id, wg_id, device_id, actor_id, type, state,"
        " created_at, decided_at) SELECT %s, task_id, id, org_id, wg_id, device_id, owner_id, 'test.run', 'executing',"
        " %s, %s FROM hub.session WHERE id = %s",
        operation,
        clock(),
        clock(),
        session,
    )
    assert reminds(checkpoints) == {}
    desk.execute("UPDATE hub.operation SET state = 'succeeded' WHERE id = %s", operation)
    assert reminds(checkpoints) == {TAG: at}
    state(checkpoints, session, "working")
    stopped = checkpoints.scene.writer.browser.post(f"/v1/sessions/{session}/control", json={"action": "interrupt"})
    assert stopped.status_code == 200, stopped.text
    state(checkpoints, session, "idle")
    assert reminds(checkpoints) == {}


def test_the_conflicts_of_a_task_are_due_together(checkpoints: Checkpoints) -> None:
    """The oldest decides; a conflict nobody was told of and one on a head told before are not among them."""
    clock = checkpoints.outbox.hub.clock
    task, session, at = told(checkpoints)
    body = sealed(task, f"device:{session}", tag=OTHER)
    assert device_link(checkpoints, session, tag=OTHER, sealed=body)[0] == 200
    clock.advance(hub_watch.REMIND_AFTER_S // 2)
    assert report(checkpoints, item(tag=OTHER))[0] == 200  # not told yet
    clock.advance(hub_watch.REMIND_AFTER_S // 2)
    assert set(reminds(checkpoints)) == {TAG}
    assert report(checkpoints, item(tag=OTHER, told_session_id=session))[0] == 200
    due = reminds(checkpoints)
    assert (set(due), due[TAG]) == ({TAG, OTHER}, at)
    assert report(checkpoints, item(key=NEWER))[0] == 200  # a new head: told by its own notice first
    assert reminds(checkpoints) == {}
    assert KEY != NEWER


def test_the_guard_reminds_of_a_core_repository_at_the_same_interval(checkpoints: Checkpoints) -> None:
    """A pull request of a core repository is named by the guard's notices alone (ADR-1517)."""
    clock = checkpoints.outbox.hub.clock
    told(checkpoints)
    clock.advance(hub_watch.REMIND_AFTER_S)
    assert set(reminds(checkpoints)) == {TAG}
    repo_id, _pull = tied(checkpoints, TAG)
    checkpoints.outbox.desk.execute("UPDATE hub.pr_link_watch SET repo_id = %s, number = 1", repo_id)
    assert reminds(checkpoints) == {}
    assert openpulls_store.REPEAT_AFTER.total_seconds() == hub_watch.REMIND_AFTER_S


def test_reminded_belongs_to_a_conflict(checkpoints: Checkpoints) -> None:
    told(checkpoints)
    refused = {"error": "request_invalid", "detail": {"pointers": ["/items/0/reminded"]}}
    assert report(checkpoints, item("clean", reminded=True)) == (400, refused)
    # a conflict on another head than the one told: nothing to start anew
    assert report(checkpoints, item(key=NEWER, reminded=True))[0] == 200
    assert links(checkpoints)[0]["watch"]["told_at"] is None
