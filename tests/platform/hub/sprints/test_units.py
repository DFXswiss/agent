"""U-HUB-sprints (ADR-906 section 4; work package WM-07): the parts of the sprints area that need no database - the
`detail` the notification kind `sprint.state` forms from its `ref`, and the step after a task's update when no
`settle` of that task ran before it."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

import pytest

from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, TaskRow
from agent_hub.workplan import notification_kinds, task_fields
from tests.platform.hub.sprints.support import new_id

SPRINT = "0193a000-0000-7000-8000-000000000071"
BY = "0193a000-0000-7000-8000-000000000011"


def test_a_reference_forms_its_detail() -> None:
    assert notification_kinds._detail(notification_kinds.reference(BY, "started", SPRINT)) == {
        "by": BY,
        "state": "started",
        "sprint_id": SPRINT,
    }
    assert notification_kinds._detail(notification_kinds.reference(None, "completed", SPRINT)) == {
        "by": None,
        "state": "completed",
        "sprint_id": SPRINT,
    }


@pytest.mark.parametrize(
    "ref",
    [
        None,
        "",
        f"{BY}:paused:{SPRINT}",
        f"{BY}:started",
        f"someone:started:{SPRINT}",
        f"{BY}:started:00000000-0000-4000-8000-000000000071",
        f"{BY}:started:{SPRINT}:x",
    ],
)
def test_a_reference_out_of_form_forms_none(ref: str | None) -> None:
    assert notification_kinds._detail(ref) is None


class _NoConnection:
    def execute(self, *args: Any) -> Any:
        raise AssertionError("no statement without a settled request")


def test_after_an_update_without_its_settle_nothing_follows() -> None:
    task = TaskRow(*(new_id(), new_id(), new_id(), new_id(), "open", None))  # type: ignore[arg-type]
    connection = cast(Any, _NoConnection())
    actor = Actor("user", new_id())  # type: ignore[arg-type]
    now = datetime(2026, 12, 16, tzinfo=UTC)
    task_fields._BEFORE.set(None)
    task_fields.after_update(connection, task, {"sprint_id": None}, now, actor, Effects(), previous={})
    # a settle of another task does not count either
    task_fields._BEFORE.set((new_id(), None))  # type: ignore[arg-type]
    task_fields.after_update(connection, task, {"sprint_id": None}, now, actor, Effects(), previous={})
    assert task_fields._BEFORE.get() is None
