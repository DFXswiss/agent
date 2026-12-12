"""U-HUB-watchers (ADR-906 section 9; work package WM-16a): mentions named to the hub, `POST
/v1/tasks/{task}/mentions`. The hub cannot read the text, so the client that stored it names whom it mentions - only
for an event of the task that the caller wrote; a named person who reads the task is stored once per event, watches
the task and is told `task.mentioned` once, a person who does not read it is skipped and gets nothing."""

from __future__ import annotations

import pytest

from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.watchers.support import (
    audits,
    capture,
    entry,
    member,
    mention,
    open_watches,
    other_kinds,
    prompt,
    told,
    unwatch,
)
from tests.platform.hub.whiteboards.support import Board, id_of, ref_of

pytestmark = pytest.mark.usefixtures("bound")


def _mentions(board: Board, task: str) -> list[tuple[str, str, str]]:
    found = board.rows(
        "SELECT event_id::text, user_id::text, by_id::text FROM hub.task_mention WHERE task_id = %s ORDER BY at, id",
        task,
    )
    return [(row[0], row[1], row[2]) for row in found]


def test_a_mention_is_stored_once_tells_the_person_and_makes_them_a_watcher(board: Board) -> None:
    scene = board.scene
    writer, reader, admin = scene.writer, scene.reader, scene.admin
    task = capture(board, writer)
    event = prompt(board, writer, task)
    outside = member(board)
    answer = mention(board, writer, task, event, reader, outside, writer, scene.stranger, reader)
    # in the order of the request, each person once; who does not read the task is skipped and gets nothing
    assert answer == {"mentioned": [reader.id, writer.id], "skipped": [outside.id, scene.stranger.id]}
    assert sorted(_mentions(board, task)) == sorted([(event, reader.id, writer.id), (event, writer.id, writer.id)])
    assert told(board, reader) == [("task.mentioned", {"by": writer.id, "event": event})]
    assert told(board, writer) == []  # nobody is told of their own mention of themselves
    assert told(board, outside) == []
    assert other_kinds(board, outside) == []
    assert (reader.id, "mention") in open_watches(board, task)
    assert audits(board, task, "task.mention") == [
        (writer.id, {"event_id": event, "user_id": reader.id}),
        (writer.id, {"event_id": event, "user_id": writer.id}),
    ]
    # a repetition stores and tells nothing again; a further person of the same event is told
    again = mention(board, writer, task, event, reader, admin)
    assert again == {"mentioned": [reader.id, admin.id], "skipped": []}
    assert len(told(board, reader)) == 1
    assert told(board, admin) == [("task.mentioned", {"by": writer.id, "event": event})]
    assert len(_mentions(board, task)) == 3
    assert len(audits(board, task, "task.mention")) == 3
    assert mention(board, writer, task, event, reader) == {"mentioned": [reader.id], "skipped": []}
    assert len(audits(board, task, "task.mention")) == 3
    # another event of the task mentions the person anew
    later = prompt(board, writer, task)
    mention(board, writer, task, later, reader)
    assert [detail["event"] for _kind, detail in told(board, reader) if "event" in detail] == [event, later]


def test_only_the_writer_of_an_event_of_the_task_names_its_mentions(board: Board) -> None:
    scene = board.scene
    writer, admin = scene.writer, scene.admin
    task, other = capture(board, writer), capture(board, writer)
    own = prompt(board, writer, task)
    foreign = prompt(board, admin, task)
    elsewhere = prompt(board, writer, other)
    meta = board.rows("SELECT id::text FROM hub.event WHERE task_id = %s AND kind = 'task.meta'", task)[0][0]
    for event in (foreign, elsewhere, meta, new_id()):
        refused = writer.browser.post(
            f"/v1/tasks/{task}/mentions", json={"event_id": event, "user_ids": [scene.reader.id]}
        )
        assert refused.status_code == 400, event
        assert refused.json()["detail"] == {"pointers": ["/event_id"]}
    assert _mentions(board, task) == []
    assert told(board, scene.reader) == []
    free = {"extensions": {"contract": False}}
    path = f"/v1/tasks/{task}/mentions"
    twenty_one = [new_id() for _ in range(21)]
    for body in (
        {"event_id": own, "user_ids": []},
        {"event_id": own, "user_ids": twenty_one},
        {"event_id": own},
        {"event_id": "x", "user_ids": [scene.reader.id]},
        {"event_id": own, "user_ids": ["bob"]},
    ):
        assert writer.browser.post(path, json=body, **free).status_code == 400
    # the bound of a request is twenty people
    assert writer.browser.post(path, json={"event_id": own, "user_ids": twenty_one[:20]}).status_code == 200


def test_a_person_the_entry_already_reached_is_not_told_twice(board: Board) -> None:
    """A whiteboard entry sent with `notify` reaches every reader as `whiteboard.entry`, and an entry on a task
    assigned to another person reaches the other party as `task.reply` (ADR-351): a mention in that entry is stored
    and makes the person a watcher, and tells them nothing more."""
    scene = board.scene
    writer, reader, admin = scene.writer, scene.reader, scene.admin
    task = capture(board, writer)
    loud = entry(board, writer, task, notify=True)
    answer = mention(board, writer, task, id_of(loud), reader)
    assert answer == {"mentioned": [reader.id], "skipped": []}
    assert told(board, reader) == []
    assert [kind for kind, _ref in other_kinds(board, reader)] == ["whiteboard.entry"]
    assert (reader.id, "mention") in open_watches(board, task)
    # a quiet entry tells nobody by itself: the mention does
    quiet = entry(board, writer, task)
    mention(board, writer, task, id_of(quiet), reader)
    assert told(board, reader) == [("task.mentioned", {"by": writer.id, "event": id_of(quiet)})]
    # on a task assigned to another person the entry is a `task.reply` to the other party, not to a third person
    assigned = capture(board, writer, admin)
    reply = entry(board, writer, assigned)
    mention(board, writer, assigned, id_of(reply), admin, reader)
    assert told(board, admin, assigned) == []
    assert ("task.reply", reply["header"]["ref"]) in other_kinds(board, admin)
    assert told(board, reader, assigned) == [("task.mentioned", {"by": writer.id, "event": id_of(reply)})]


def test_an_edit_tells_a_person_it_newly_mentions_once(board: Board) -> None:
    """A `whiteboard.edit` notifies nobody by itself: a person the edit newly mentions is told once, although the
    original entry reached them as `whiteboard.entry` (that told them of the entry, not of the mention); a person an
    earlier event of the same entry mentioned already is not told again - by this edit or a later one."""
    scene = board.scene
    writer, reader, admin = scene.writer, scene.reader, scene.admin
    task = capture(board, writer)
    loud = entry(board, writer, task, notify=True)
    mention(board, writer, task, id_of(loud), reader)
    assert told(board, reader) == []
    assert told(board, admin) == []
    edit = board.posted(writer, board.event(writer, "whiteboard.edit", ref_of(loud), level="task", task=task))[0]
    answer = mention(board, writer, task, id_of(edit), reader, admin)
    assert answer == {"mentioned": [reader.id, admin.id], "skipped": []}
    assert told(board, admin) == [("task.mentioned", {"by": writer.id, "event": id_of(edit)})]
    assert told(board, reader) == []
    later = board.posted(writer, board.event(writer, "whiteboard.edit", ref_of(loud), level="task", task=task))[0]
    mention(board, writer, task, id_of(later), reader, admin)
    assert len(told(board, admin)) == 1
    assert told(board, reader) == []
    # the mentions are stored per event all the same
    assert len(_mentions(board, task)) == 5


def test_a_mention_does_not_bring_back_a_person_who_stopped_watching(board: Board) -> None:
    scene = board.scene
    writer, reader = scene.writer, scene.reader
    task = capture(board, writer, reader)
    unwatch(reader, task)
    event = prompt(board, writer, task)
    mention(board, writer, task, event, reader)
    assert open_watches(board, task) == [(writer.id, "creator")]
    # the person is told of the mention all the same
    assert ("task.mentioned", {"by": writer.id, "event": event}) in told(board, reader)
