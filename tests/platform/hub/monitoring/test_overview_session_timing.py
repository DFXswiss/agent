"""U-HUB-monitoring-overview (timing, rule E-87, ADR-1191 sections 2 and 6): `GET /v1/monitoring/overview` with
`part=session`, every single request and every statement behind it, on the estate of
`test_overview_workvm_timing.py` with 20,001 visible sessions.

One session carries every running work VM of the estate (`RUNNING_VMS`), beside the stopped ones and the kept ones of
others. Measured are the first page of 10 work VMs, the first page of 200 and the 200 after the first page of 10, the
first request of each included. The statement budget of the test run fails the test on any statement over the maximum as
well."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.monitoring.test_overview_workvm_timing import (
    BOUND,
    CAPPED_SESSIONS,
    ROUTE,
    RUNNING_FIRST,
    RUNNING_VMS,
    TABLES,
    _estate,
)
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime
from tests.platform.hub.tasks.support import Desk

TRIES = 20
_CARRIER = "SELECT id FROM hub.session WHERE wg_id = %s AND state = 'idle' ORDER BY id DESC LIMIT 1"
_CARRIED = (
    "UPDATE hub.metric_latest SET session_id = %s WHERE entity_kind = 'workvm' AND entity_id IN"
    " (SELECT 'wvm-' || lpad(to_hex(%s + i), 8, '0') FROM generate_series(0, %s - 1) i)"
)


@pytest.mark.timing
@pytest.mark.timeout(1200)
def test_a_page_of_the_work_vms_of_a_session_answers_every_request_within_the_maximum(
    world: World,
    fleet: Fleet,
    migrated_db: HubDatabase,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk = Desk(org_device_scene(world))
    _estate(desk, owner, CAPPED_SESSIONS)
    carrier = owner.execute(_CARRIER, (desk.wg,)).fetchall()[0][0]
    owner.execute(_CARRIED, (carrier, RUNNING_FIRST, RUNNING_VMS))
    quiet(migrated_db, *TABLES)
    every = [
        row[0]
        for row in owner.execute(
            "SELECT entity_id FROM hub.metric_latest WHERE entity_kind = 'workvm' AND session_id = %s"
            " AND ts > %s - interval '15 minutes' ORDER BY entity_id",
            (carrier, desk.hub.clock()),
        ).fetchall()
    ]
    browser = desk.scene.writer.browser
    stack = desk.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(desk.hub.app, "middleware_stack", hub_time)
    lines: list[str] = []
    over = 0
    after: str | None = None
    for limit, follows in ((10, False), (200, False), (200, True)):
        start = len(hub_time.seconds)
        for _ in range(TRIES):
            params = {"org": desk.org, "part": "session", "session": str(carrier), "limit": str(limit)}
            if follows:
                assert after is not None
                params["before"] = after
            response = browser.get(ROUTE, params=params)
            assert response.status_code == 200, response.text
        body = response.json()
        after = after or body["next_before"]  # the cursor of the first page of 10 rows
        skipped = 10 if follows else 0
        assert [item["workvm_id"] for item in body["workvms"]] == every[skipped : skipped + limit]
        assert body["total"] == body["sessions"][0]["workvms_total"] == len(every)
        found = hub_time.seconds[start:]
        over += sum(value > BOUND for value in found)
        lines.append(
            f"session limit {limit} follows {follows}: {len(body['workvms'])} of {body['total']} work VMs,"
            f" largest {max(found) * 1000:.1f} ms; every request ms {[round(value * 1000, 1) for value in found]}"
        )
    print("\n".join(lines))
    assert len(every) >= RUNNING_VMS
    assert over == 0, "\n".join(lines)
