"""U-HUB-tasks (ADR-477 section 4, ADR-1191): what a page of a workgroup's task list ordered by a consumption figure
costs, measured through its route over the large workgroup of `query_cost_scene` (40,000 tasks), each task with figures
of its own.

Every single request, the first one too, stays below the maximum, measured around the hub app's whole ASGI stack
(`Timer`, ADR-1191 section 2): each order without a filter, with one that keeps many tasks and with one that keeps none,
which no walk along the order could end early, the first page and the next one. Marked `timing`
(`tests/platform/pytest.ini`) and in a file of its own, as `test_query_cost_timing.py`.
"""

from __future__ import annotations

import pytest

from agent_hub.consumption import figures
from tests.platform.hub.auth.test_approval_passkeys_timing import BOUND_SECONDS, Timer
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.quiet import quiet
from tests.platform.hub.tasks import query_cost_scene as large
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.tasks.test_query_cost import seeded  # noqa: F401 - the fixture of test_query_cost.py

SEEDED = ("hub.task", "hub.task_attention", "hub.task_link", "hub.task_figure")
FILTERS: tuple[dict[str, str], ...] = (
    {},
    {"status": "todo"},
    {"urgency": "normal"},
    {"overview": "waiting"},
    {"assignee": "0193d000-0000-7000-8000-00000000dead"},
)


@pytest.mark.timing
def test_every_page_by_a_figure_answers_within_the_maximum(
    seeded: tuple[Desk, large.Large],  # noqa: F811
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk, _scene = seeded
    with migrated_db.admin() as admin:
        admin.execute(
            "UPDATE hub.task_figure SET tokens = random() * 1e6, value_micro_usd = random() * 1e6,"
            " core_ms = CASE WHEN random() < 0.8 THEN (random() * 1e6)::bigint END,"
            " memory_peak_bytes = CASE WHEN random() < 0.8 THEN (random() * 1e9)::bigint END,"
            " runtime_ms = random() * 1e7, equivalent_micro_usd = random() * 1e6"
        )
    quiet(migrated_db, *SEEDED)
    timer = Timer(desk.hub.app.middleware_stack)  # before the first request at this volume
    monkeypatch.setattr(desk.hub.app, "middleware_stack", timer)
    asked_for: list[str] = []
    for order in figures.ORDERS:
        for kept in FILTERS:
            before: str | None = None
            for page in (1, 2):
                params = {"order": order, "limit": "200", **kept, **({} if before is None else {"before": before})}
                response = desk.scene.writer.browser.get(f"/v1/workgroups/{desk.wg}/tasks", params=params)
                assert response.status_code == 200, (params, response.text)
                asked_for.append(f"{order} {kept} page {page}")
                before = response.json()["next_before"]
                if before is None:
                    break
            assert kept or before is not None, order
    taken = sorted(zip(timer.seen, asked_for, strict=True), reverse=True)
    print("ms, the slowest:", [(round(seconds * 1000, 1), name) for seconds, name in taken[:5]])  # the measurement
    late = [f"{name}: {seconds * 1000:.1f} ms" for seconds, name in taken if seconds >= BOUND_SECONDS]
    assert not late, late
