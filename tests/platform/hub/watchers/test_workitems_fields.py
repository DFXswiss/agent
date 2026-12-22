"""U-HUB-watchers (ADR-906 sections 2 and 9; work packages WM-03 and WM-16a): what a change of a task's type, parent
or epic colour tells its watchers. Each of the four fields of `agent_hub.workitems.task_fields` notifies with the
general kind `task.changed` (no `notify_kind`), once per request; the sub-tasks that follow their parent to another
topic are no change a person made to them and tell their watchers nothing; switched off nothing is written."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.workitems.task_fields import FIELDS
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.watchers.support import capture, put, read_all, told, watch
from tests.platform.hub.whiteboards.support import Board
from tests.platform.hub.workflows.support import topic
from tests.platform.hub.workitems.support import followed

pytestmark = pytest.mark.usefixtures("bound")


def _changed(by: Actor, *names: str) -> tuple[str, Any]:
    return ("task.changed", {"by": by.id, "fields": list(names)})


def test_every_field_of_the_hierarchy_notifies_with_the_general_kind() -> None:
    assert {name: (entry.notifies, entry.notify_kind) for name, entry in FIELDS.items()} == {
        "issue_type": (True, None),
        "type_id": (True, None),
        "parent_id": (True, None),
        "color": (True, None),
    }


def test_a_change_of_type_parent_or_colour_tells_the_watchers_once(board: Board) -> None:
    scene = board.scene
    owner, other = scene.writer, scene.reader
    epic = capture(board, owner)
    story = capture(board, owner)
    for task in (epic, story):
        watch(other, task)
    read_all(other)
    put(board, owner, epic, issue_type="epic", color="green")
    put(board, owner, story, issue_type="story", parent_id=epic)
    assert told(board, other, epic) == [_changed(owner, "issue_type", "color")]
    assert told(board, other, story) == [_changed(owner, "issue_type", "parent_id")]
    # the acting person is never told
    assert told(board, owner) == []


def test_a_sub_task_that_follows_its_parent_tells_nobody(board: Board) -> None:
    scene = board.scene
    owner, other = scene.writer, scene.reader
    desk = Desk(scene)
    first = topic(desk)
    story = capture(board, owner)
    sub = capture(board, owner)
    put(board, owner, sub, issue_type="subtask", parent_id=story)
    watch(other, sub)
    read_all(other)
    put(board, owner, story, topic_id=first)
    # the sub-task follows in the job after the request (inventory V39): its step tells nobody either
    assert followed(desk) == 1
    assert told(board, other, sub) == []


@switched_off
def test_switched_off_nothing_is_told(board: Board) -> None:
    scene = board.scene
    task = capture(board, scene.writer)
    response = scene.writer.browser.put(
        f"/v1/tasks/{task}/fields", json={"issue_type": "bug"}, extensions={"contract": False}
    )
    assert response.status_code == 400
