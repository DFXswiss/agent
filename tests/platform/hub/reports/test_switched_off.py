"""U-HUB-reports (ADR-906 sections 7 and 11, invariants 10 and 11; work package WM-12): while the switch is off the
five routes answer like a path the hub never had, and the job `reports.project` writes nothing; switched on, it goes
on from its cursor and fills the time it was off."""

from __future__ import annotations

from typing import Any

from agent_hub.reports import projection
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.reports.support import created, project
from tests.platform.hub.sprints.support import in_topic, topic
from tests.platform.hub.tasks.support import Desk

OFF: dict[str, Any] = {"extensions": {"contract": False}}
ROUTES = (
    "/v1/orgs/{org}/sprints/{sprint}/reports/burndown",
    "/v1/orgs/{org}/sprints/{sprint}/reports/burnup",
    "/v1/orgs/{org}/boards/{board}/reports/velocity",
    "/v1/orgs/{org}/topics/{topic}/reports/cumulative-flow",
    "/v1/orgs/{org}/topics/{topic}/reports/created-resolved",
)


@switched_off
def test_switched_off_the_routes_are_unknown_and_the_job_writes_nothing(desk: Desk) -> None:
    admin = desk.scene.admin.browser
    values = {"org": desk.org, "board": new_id(), "sprint": new_id(), "topic": new_id()}
    for template in ROUTES:
        path = template.format(**values)
        for params in (None, {"tz": "Europe/Zurich", "from": "2026-11-01"}):
            found = admin.get(path, params=params, **OFF)
            never = admin.get(path.replace("/v1/", "/v1/nope-", 1), params=params, **OFF)
            assert (found.status_code, found.content) == (never.status_code, never.content), path
            assert found.status_code == 404
    in_topic(desk, topic(desk), 2)
    assert projection.run(desk.hub.app.state.hub) == 0
    assert desk.rows("SELECT count(*) FROM hub.report_cursor") == [(0,)]
    assert desk.rows("SELECT count(*) FROM hub.report_task") == [(0,)]


def test_switched_on_the_job_fills_the_time_before(desk: Desk) -> None:
    """Rows written before the job ran (the past, a time the switch was off) are projected from the cursor on."""
    main = topic(desk)
    in_topic(desk, main, 2)
    assert desk.rows("SELECT count(*) FROM hub.report_task") == [(0,)]
    assert project(desk) >= 1
    ((seq,),) = desk.rows("SELECT seq FROM hub.report_cursor")
    ((head,),) = desk.rows("SELECT max(seq) FROM hub.audit")
    assert seq == head
    day: dict[str, Any] = {"from": "2026-11-21", "to": "2026-11-21"}
    found = created(desk, main, **day)
    assert found["figures"] == {"created": 2, "resolved": 0, "net": 2}
