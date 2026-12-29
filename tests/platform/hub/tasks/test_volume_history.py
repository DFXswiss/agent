"""The history of the big task of the volume data set (`scripts/hub_test_volume.py`, `Seeder.task_changes`)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.tasks.test_history import _get, _walk
from tests.platform.hub.tasks.test_tickets import _capture
from tests.platform.hub.test_volume_cache import Director, script


def test_the_history_of_the_big_task_goes_past_a_page(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub's own route answers more changes than a page holds, so the volume spec measures a list that goes on."""
    volume: Any = script("hub_test_volume")
    writer, task, count = desk.scene.writer, _capture(desk), volume.COUNTS["task_changes"]
    desk.hub.clock.advance(3_600)
    monkeypatch.setattr(volume, "now", desk.hub.clock)  # the seed writes at the hub's clock
    seeder = volume.Seeder(Director(desk.hub.pool))
    seeder.task_changes(writer, SimpleNamespace(id=desk.org, wg=desk.wg), task, count)
    path = f"/v1/tasks/{task}/history"
    first = _get(writer, path, limit="100")
    assert (len(first["entries"]), first["next_before"] is None) == (100, False)
    rows, sizes = _walk(writer, path, "entries", 100)
    assert sizes == [100, len(rows) - 100]
    changes = [row for row in rows if row["source"] == "audit" and row["row"]["action"] == "task.fields"]
    assert len(changes) == count > 100
    # the newest change first, each with the value before it; the last one leaves the urgency the task has
    said = [(change["old"]["urgency"], change["row"]["detail"]["urgency"]) for change in changes]
    assert said == [("high", "normal"), ("normal", "high")] * (count // 2)
    assert {change["row"]["actor_id"] for change in changes} == {writer.id}
    assert desk.rows("SELECT urgency FROM hub.task WHERE id = %s", task) == [("normal",)]
