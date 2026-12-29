"""The linked pull requests of the volume data set (`scripts/hub_test_volume.py`, `Seeder.pr_links`) in the states and
figures the hub stores (contracts/changes/PULLS-LINK-STATES.md)."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.contexts.store import NOBODY
from tests.platform.hub.contexts.support import WK, Checkpoints, error, link_pass
from tests.platform.hub.contexts.test_pr_stale_people import path
from tests.platform.hub.test_volume_cache import Director, script


def test_the_volume_links_are_open_unknown_and_ended_as_seeded(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lists and figures the volume specs open hold exactly the seeded numbers, also at the end of the time a cached
    data set is used, and one more pass changes nothing."""
    volume: Any = script("hub_test_volume")
    scene, hub = checkpoints.scene, checkpoints.outbox.hub
    tasks = [checkpoints.outbox.session()[0] for _ in range(2)]
    monkeypatch.setattr(volume, "now", hub.clock)  # the seed writes at the hub's clock
    org = SimpleNamespace(id=scene.org, wg=scene.wg, keys={("wg", scene.wg, 1): WK})
    seeder = volume.Seeder(Director(hub.pool))
    seeder.pr_links(scene.writer, org, tasks, 16, members=[scene.reader], others=(8, 4))
    link_pass(checkpoints)
    reader = scene.reader.browser

    def read(**query: str) -> dict[str, Any]:
        status, page = error(reader.get(path(checkpoints), params={"total": "true", **query}))
        assert status == 200, page
        return page

    first = read(state="open")
    counts = first["counts"]
    reasons = dict.fromkeys(("not_core", "not_tied", "not_read_yet", "read_failed"), 2)
    assert (first["total"], counts["open"], counts["stale"], counts["unknown"]) == (16, 16, 8, 8)
    assert (counts["unknown_reasons"], counts["obligation"], counts["conflict"]) == (reasons, 0, 0)
    assert {row["task_id"] for row in first["items"]} == set(tasks)
    # every second old open link is the member's set by hand
    assert read(state="open", person=scene.reader.id, age="24h")["total"] >= 4
    unknown = read(state="unknown")
    assert (unknown["total"], len(unknown["items"])) == (8, 8)
    ended = [row for row in read(task=tasks[1])["items"] if row["state"] == "ended"]
    assert sorted(row["state_reason"] for row in ended) == ["closed", "closed", "merged", "merged"]
    assert link_pass(checkpoints) == 0
    hub.clock.advance(timedelta(hours=12).total_seconds())
    link_pass(checkpoints)
    # as stored: the reader's sign-in is over after that time
    stale = "SELECT links FROM hub.pr_link_figure WHERE person_id = %s AND age_hours = 24 AND figure = 'open'"
    assert checkpoints.outbox.desk.rows(stale, NOBODY) == [(8,)]
