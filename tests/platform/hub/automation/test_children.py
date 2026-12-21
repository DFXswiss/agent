"""U-HUB-automation-children (ADR-906 section 8, "Built by WM-14"; work package WM-14): the trigger `children_done`
fires once per transition "the last open child was completed" - for children completed before one pass, across two
passes, again after a child was reopened and completed, for two parents in one window, and not again for a repeated
request - and only a completion fires, a move or an archive never does: a completed child moved into a parent whose
children are all completed, the last open child moved away, a completed child moved away, a child added open after the
last completion, the archive of a child's status, each also before the job reads the completion."""

from __future__ import annotations

import pytest

from agent_hub.automation import engine
from tests.platform.hub.automation.support import capture, event, fields, ok, rule, run, runs, spec
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workitems.support import task_of

NOTICE = {"kind": "notify", "to": "reporter"}


def _family(desk: Desk, children: int) -> tuple[str, list[str]]:
    story = task_of(desk, "story")
    return story, [task_of(desk, "subtask", story) for _ in range(children)]


def _complete(desk: Desk, *tasks: str) -> None:
    for task in tasks:
        ok(fields(desk, task, {"status": "completed"}))


def _told(desk: Desk, task: str) -> int:
    found = desk.rows("SELECT count(*) FROM hub.notification WHERE task_id = %s AND kind = 'automation.notice'", task)
    return int(found[0][0])


def _keys(desk: Desk, task: str) -> list[str]:
    return [
        row[0] for row in desk.rows("SELECT event_key FROM hub.automation_run WHERE task_id = %s ORDER BY seq", task)
    ]


def _last_completion(desk: Desk, task: str) -> int:
    found = desk.rows(
        "SELECT max(seq) FROM hub.audit WHERE task_id = %s AND action = 'task.fields' AND detail ->> 'status' = %s",
        task,
        "completed",
    )
    return int(found[0][0])


def _move(desk: Desk, child: str, parent: str) -> None:
    ok(fields(desk, child, {"parent_id": parent}))


def test_a_completed_child_moved_to_a_done_parent_before_the_pass_fires_nothing(desk: Desk) -> None:
    """The review's reproduction: the completion belongs to the parent the child had then, which still has an open
    child; the parent it moved to had fired already and has no new completion."""
    saved = rule(desk, spec("children_done", NOTICE))
    other, (done,) = _family(desk, 1)
    _complete(desk, done)
    run(desk)
    assert runs(desk, other) == [(saved, "done", 0)]
    parent, (moved, _open) = _family(desk, 2)
    _complete(desk, moved)
    _move(desk, moved, other)
    run(desk)
    assert (runs(desk, other), runs(desk, parent)) == ([(saved, "done", 0)], [])
    assert (_told(desk, other), _told(desk, parent)) == (1, 0)


def test_b_a_completed_child_moved_into_a_parent_whose_children_are_completed_fires_nothing(desk: Desk) -> None:
    saved = rule(desk, spec("children_done", NOTICE))
    other, (done,) = _family(desk, 1)
    _complete(desk, done)
    parent, (moved, _open) = _family(desk, 2)
    _complete(desk, moved)
    run(desk)
    assert (runs(desk, other), runs(desk, parent)) == ([(saved, "done", 0)], [])
    _move(desk, moved, other)
    run(desk)
    assert (runs(desk, other), runs(desk, parent)) == ([(saved, "done", 0)], [])


@pytest.mark.parametrize("before_the_pass", [False, True])
def test_c_the_last_open_child_moved_away_fires_nothing(desk: Desk, before_the_pass: bool) -> None:
    """The parent's other child was completed; its open child moves to another parent - after the job read the
    completion, or before (the job then finds the move among the organization's later rows)."""
    rule(desk, spec("children_done", NOTICE))
    parent, (done, leaving) = _family(desk, 2)
    elsewhere, _others = _family(desk, 1)
    _complete(desk, done)
    if not before_the_pass:
        run(desk)
    _move(desk, leaving, elsewhere)
    run(desk)
    assert (runs(desk, parent), runs(desk, elsewhere)) == ([], [])


def test_d_reopened_and_completed_fires_again(desk: Desk) -> None:
    saved = rule(desk, spec("children_done", NOTICE))
    parent, children = _family(desk, 2)
    _complete(desk, *children)
    run(desk)
    ok(fields(desk, children[0], {"status": "todo"}))
    run(desk)
    _complete(desk, children[0])
    run(desk)
    assert runs(desk, parent) == [(saved, "done", 0)] * 2


def _archived(desk: Desk, child: str, category: str) -> None:
    """The hub's move of a child whose status was archived: the status of the same category takes over, and the row
    names its cause (`agent_hub.workflows`, ADR-906 section 1) - a consequence of the hub, never a completion."""
    event(desk, child, "task.fields", {"status": category, "cause": "status_archived"})


def test_e_an_archive_never_fires_and_never_hides_a_completion(desk: Desk) -> None:
    """(e) of the state machine: the archive of the status the last completed child holds, before the job reads the
    completion, neither hides that completion (it fires once) nor fires again; the archive of the status of an open
    child fires nothing."""
    saved = rule(desk, spec("children_done", NOTICE))
    parent, children = _family(desk, 2)
    _complete(desk, *children)
    completion = _last_completion(desk, children[1])
    _archived(desk, children[1], "completed")
    run(desk)
    assert runs(desk, parent) == [(saved, "done", 0)]
    assert _keys(desk, parent) == [f"children:{completion}"]
    _archived(desk, children[0], "completed")
    run(desk)
    assert runs(desk, parent) == [(saved, "done", 0)]
    pending, (done, waiting) = _family(desk, 2)
    _complete(desk, done)
    _archived(desk, waiting, "inProgress")
    run(desk)
    assert runs(desk, pending) == []
    assert _told(desk, parent) == 1


def test_a_child_added_open_after_the_last_completion_fires_nothing(desk: Desk) -> None:
    """The review's remark: the last child is completed, a new open child is added before the job reads it - the
    parent has an open child, nothing fires (and nothing later, until that child is completed)."""
    saved = rule(desk, spec("children_done", NOTICE))
    parent, (only,) = _family(desk, 1)
    _complete(desk, only)
    added = task_of(desk, "subtask", parent)
    run(desk)
    assert runs(desk, parent) == []
    _complete(desk, added)
    run(desk)
    assert runs(desk, parent) == [(saved, "done", 0)]


def test_a_completed_child_moved_away_after_its_completion_fires_for_neither_parent(desk: Desk) -> None:
    rule(desk, spec("children_done", NOTICE))
    parent, (only,) = _family(desk, 1)
    elsewhere, _open = _family(desk, 1)
    _complete(desk, only)
    _move(desk, only, elsewhere)
    run(desk)
    assert (runs(desk, parent), runs(desk, elsewhere)) == ([], [])


def test_a_move_names_the_parent_the_task_left(desk: Desk) -> None:
    """The audit row of a new parent names the parent the task left (null: none), which `_moved_away` reads instead of
    the task's history."""
    first, (child,) = _family(desk, 1)
    second = task_of(desk, "story")
    _move(desk, child, second)
    found = desk.rows(
        "SELECT detail ->> 'parent_id', detail ->> 'from_parent_id' FROM hub.audit WHERE task_id = %s"
        " AND action = 'task.fields' AND detail ? 'parent_id' ORDER BY seq",
        child,
    )
    assert found == [(first, None), (second, first)]


def _undecided(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The reasons of the log lines `engine.UNDECIDED`, in their order."""
    return [
        record.getMessage().rsplit("reason=", 1)[1]
        for record in caplog.records
        if record.getMessage().startswith(engine.UNDECIDED)
    ]


def test_a_move_that_names_no_parent_it_left_leaves_the_completion_without_an_event(
    desk: Desk, caplog: pytest.LogCaptureFixture
) -> None:
    """A move of a hub before `from_parent_id` cannot tell whose child the task was: the completion has no event, as
    with more later rows than the window, and leaves the counted log line `UNDECIDED` (no run record)."""
    saved = rule(desk, spec("children_done", NOTICE))
    parent, (only,) = _family(desk, 1)
    elsewhere, (other,) = _family(desk, 1)
    _complete(desk, only)
    event(desk, other, "task.fields", {"parent_id": elsewhere})
    counted = engine.UNDECIDED_COUNT[engine.UNNAMED_MOVE]
    with caplog.at_level("WARNING", logger="agent_hub.automation"):
        run(desk)
    assert runs(desk, parent) == []
    assert _undecided(caplog) == [engine.UNNAMED_MOVE]
    assert engine.UNDECIDED_COUNT[engine.UNNAMED_MOVE] == counted + 1
    caplog.clear()
    # a move that names the parent it left hides the completion of no other parent
    second, (child,) = _family(desk, 1)
    _complete(desk, child)
    _move(desk, other, task_of(desk, "story"))
    with caplog.at_level("WARNING", logger="agent_hub.automation"):
        run(desk)
    assert runs(desk, second) == [(saved, "done", 0)]
    assert _undecided(caplog) == []


def test_more_later_rows_than_the_window_leave_the_completion_without_an_event(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The job cannot see every move among more of the organization's later rows than `WINDOW`: it does not fire, and
    leaves the counted log line `UNDECIDED` with the completion's audit row."""
    saved = rule(desk, spec("children_done", NOTICE))
    parent, (only,) = _family(desk, 1)
    _complete(desk, only)
    for _ in range(3):
        capture(desk)
    counted = engine.UNDECIDED_COUNT[engine.WINDOW_PASSED]
    with monkeypatch.context() as patch, caplog.at_level("WARNING", logger="agent_hub.automation"):
        patch.setattr(engine, "WINDOW", 2)
        run(desk)
    assert runs(desk, parent) == []
    assert _undecided(caplog) == [engine.WINDOW_PASSED]
    assert f"seq={_last_completion(desk, only)} " in caplog.text
    assert engine.UNDECIDED_COUNT[engine.WINDOW_PASSED] == counted + 1
    second, (child,) = _family(desk, 1)
    _complete(desk, child)
    run(desk)
    assert runs(desk, second) == [(saved, "done", 0)]


def test_children_completed_before_one_pass_are_one_event(desk: Desk) -> None:
    saved = rule(desk, spec("children_done", NOTICE))
    parent, children = _family(desk, 3)
    _complete(desk, *children)
    run(desk)
    assert runs(desk, parent) == [(saved, "done", 0)]
    assert _keys(desk, parent) == [f"children:{_last_completion(desk, children[2])}"]
    assert _told(desk, parent) == 1


def test_children_completed_across_two_passes_are_one_event(desk: Desk) -> None:
    saved = rule(desk, spec("children_done", NOTICE))
    parent, children = _family(desk, 3)
    _complete(desk, *children[:2])
    run(desk)
    assert runs(desk, parent) == []
    _complete(desk, children[2])
    run(desk)
    assert runs(desk, parent) == [(saved, "done", 0)]
    assert _told(desk, parent) == 1


def test_a_child_reopened_and_completed_again_is_a_new_transition(desk: Desk) -> None:
    saved = rule(desk, spec("children_done", NOTICE))
    parent, children = _family(desk, 2)
    _complete(desk, *children)
    run(desk)
    ok(fields(desk, children[0], {"status": "todo"}))
    run(desk)
    assert runs(desk, parent) == [(saved, "done", 0)]
    _complete(desk, children[0])
    run(desk)
    assert runs(desk, parent) == [(saved, "done", 0)] * 2
    assert _keys(desk, parent) == [
        f"children:{_last_completion(desk, children[1])}",
        f"children:{_last_completion(desk, children[0])}",
    ]
    assert _told(desk, parent) == 2


def test_a_reopen_and_a_completion_before_one_pass_are_one_event(desk: Desk) -> None:
    """Completed, reopened and completed again before the job reads any of it: the last completion is the event."""
    saved = rule(desk, spec("children_done", NOTICE))
    parent, children = _family(desk, 2)
    _complete(desk, *children)
    ok(fields(desk, children[0], {"status": "todo"}))
    _complete(desk, children[0])
    run(desk)
    assert runs(desk, parent) == [(saved, "done", 0)]
    assert _keys(desk, parent) == [f"children:{_last_completion(desk, children[0])}"]


def test_two_parents_in_one_window_are_one_event_each(desk: Desk) -> None:
    saved = rule(desk, spec("children_done", NOTICE))
    first, first_children = _family(desk, 2)
    second, second_children = _family(desk, 2)
    _complete(desk, first_children[0], second_children[0], second_children[1], first_children[1])
    run(desk)
    assert (runs(desk, first), runs(desk, second)) == ([(saved, "done", 0)], [(saved, "done", 0)])
    assert (_told(desk, first), _told(desk, second)) == (1, 1)


def test_a_repeated_request_completes_nothing_twice(desk: Desk) -> None:
    saved = rule(desk, spec("children_done", NOTICE))
    parent, children = _family(desk, 2)
    _complete(desk, *children)
    _complete(desk, children[1])
    run(desk)
    _complete(desk, children[1])
    run(desk)
    assert runs(desk, parent) == [(saved, "done", 0)]
    assert _told(desk, parent) == 1
