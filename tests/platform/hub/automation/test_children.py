"""U-HUB-automation-children (ADR-906 section 8; work package WM-14): the trigger `children_done` fires once per
transition "the last open child was completed" - for children completed before one pass, across two passes, again
after a child was reopened and completed, for two parents in one window, and not again for a repeated request."""

from __future__ import annotations

from tests.platform.hub.automation.support import fields, ok, rule, run, runs, spec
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
