"""U-HUB-tasks (LISTS-HUB-PARTS, timing; ADR-1191 section 6): every page of the parts of a task's lists and of the
whiteboards answers within the maximum at the volume of `tests/platform/hub/tasks/parts_volume.py`, every single call of
them and every statement: the bound is the slowest call, not a percentile. Each call is a member's signed request
through the hub app; the client's contract validation is not part of the measured time."""

from __future__ import annotations

import time

import pytest

from agent_hub.events.totals import TOTAL_MAX
from agent_hub.http import limits, maximum, timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.quiet import quiet
from tests.platform.hub.tasks import parts_volume as volume
from tests.platform.hub.tasks.support import Desk

CALLS = 40
BOUND_MS = maximum.DEFAULT_MS
MORE = TOTAL_MAX + 1


@pytest.mark.timing
def test_every_page_of_the_parts_stays_below_the_maximum(
    desk: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = desk.create(desk.scene.writer)
    assert created.status_code == 200, created.text
    task = created.json()["task"]["task_id"]
    volume.seed(desk, migrated_db, task)
    quiet(migrated_db, *volume.TABLES)
    browser, options = desk.scene.reader.browser, {"contract": False}
    base, boards = f"/v1/tasks/{task}", f"/v1/whiteboards?wg={desk.wg}"
    behind = browser.get(f"{base}/history?limit=200", extensions=options).json()["next_before"]
    sessions = volume.SESSIONS + 1  # and the one the API created
    # the path of each read and the numbers its answer names
    reads: dict[str, tuple[str, dict[str, int]]] = {
        "history": (f"{base}/history?limit=10", {"total": MORE}),
        "history, the largest page": (f"{base}/history?limit=200", {"total": MORE}),
        "history, the next page": (f"{base}/history?limit=200&before={behind}", {"total": MORE}),
        "people": (f"{base}/people?limit=200", {}),
        "charges": (f"{base}/charges?limit=10&people=10", {"total": volume.SESSIONS}),
        "charges, people": (f"{base}/charges/people?limit=200", {}),
        "consumption": (f"{base}/consumption?limit=10", {"sessions_total": sessions}),
        "consumption, sessions": (f"{base}/consumption/sessions?limit=200", {"total": sessions}),
        "consumption, work VMs": (f"{base}/consumption/workvms?limit=200", {}),
        "whiteboards with events": (f"{boards}&limit=10&events=true", {"total": MORE}),
        "whiteboards, the largest page": (f"{boards}&limit=200&events=true", {"total": MORE}),
        "whiteboard history": (f"/v1/whiteboards/{volume.BOARD_ENTRY}/history?limit=50", {"total": MORE}),
    }
    # the test measures the reads, not the rate limit of one browser session (`agent_hub.http.limits`)
    monkeypatch.setitem(limits.PER_MINUTE, "session", 100 * CALLS)
    slow = {}
    for name, (path, numbers) in reads.items():
        figures = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", figures)
        took = []
        for _ in range(CALLS):
            started = time.perf_counter()
            response = browser.get(path, extensions=options)
            took.append((time.perf_counter() - started) * 1000)
            assert response.status_code == 200, (name, response.text)
        body = response.json()
        assert {key: body[key] for key in numbers} == numbers, name
        statement = max(item.largest * 1000 for item in figures.snapshot().statements)
        print(f"ms {name}: max {max(took):.1f}, median {sorted(took)[CALLS // 2]:.1f}, statement {statement:.1f}")
        if max(took) >= BOUND_MS or statement >= BOUND_MS:
            slow[name] = (max(took), statement)
    assert slow == {}
