"""U-HUB-monitoring-overview (timing, rule E-87, ADR-1191 sections 2 and 6): `GET /v1/monitoring/overview` with
`part=unassigned`, every single request and every statement behind it, on the estate of
`test_overview_workvm_timing.py` with 20,001 visible sessions.

Four scenes, each the worst of one part of the read: `loose` - no session has a VM, so every one is an entry -,
`placed` - every open session stands on one of `VMS` listed VMs, beside the few entries -, `gone` - those VMs are
deleted, so the open sessions of each of them are entries and the read asks for each VM - and `unlisted` - the
device of the `VMS` VMs left the org, so the VMs are the entries, and the `CARRYING` newest of them carry every open
session, so the read of the sessions on a page's VMs finds thousands and cuts them.
Measured are, newest and oldest first, the first page of 10 rows, the first page of 200 rows and the 200 rows after the
first page of 10, the first request of each included. The statement budget of the test run fails the test on any
statement over the maximum as well."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_hub.monitoring import read
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.monitoring.test_overview_workvm_timing import BOUND, CAPPED_SESSIONS, ROUTE, TABLES, _estate
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime
from tests.platform.hub.tasks.support import Desk

TRIES = 20
VMS = 2000
CARRYING = 400
"""The VMs that carry the open sessions in the scene `unlisted`: about 50 each, so a page of 200 VMs has thousands."""
_VMS = (
    "INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib, created_at, state_at)"
    " SELECT 'vm-' || lpad(to_hex(x'70000000'::int + i), 8, '0'), %(device)s, %(wg)s, 'running', 'golden-1', 1, 1024,"
    " 10, %(now)s, %(now)s FROM generate_series(0, %(vms)s - 1) i"
)
_PLACED = (
    "UPDATE hub.session s SET vm_id = 'vm-'"
    " || lpad(to_hex(x'70000000'::int + %(vms)s - 1 - n.i %% %(spread)s), 8, '0')"
    " FROM (SELECT id, (row_number() OVER (ORDER BY id))::int AS i FROM hub.session WHERE wg_id = %(wg)s"
    " AND ended_at IS NULL) n WHERE s.id = n.id"
)
"""Every open session on one of the `spread` first VMs of the list (created at one time, so the highest IDs)."""
_LEFT = "UPDATE hub.org_member SET removed_seq = 99 WHERE org_id = %(org)s AND principal_id = %(device)s"


@pytest.mark.timing
@pytest.mark.timeout(1200)
@pytest.mark.parametrize("scene", ["loose", "placed", "gone", "unlisted"])
def test_a_page_of_the_unassigned_entries_answers_every_request_within_the_maximum(
    world: World,
    fleet: Fleet,
    migrated_db: HubDatabase,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
    *,
    scene: str,
) -> None:
    desk = Desk(org_device_scene(world))
    _estate(desk, owner, CAPPED_SESSIONS)
    values = {"device": desk.scene.device.id, "wg": desk.wg, "now": desk.hub.clock(), "vms": VMS}
    owner.execute(_VMS, values)
    if scene != "loose":
        owner.execute(_PLACED, {**values, "spread": CARRYING if scene == "unlisted" else VMS})
    if scene == "gone":
        owner.execute("UPDATE hub.vm SET state = 'deleted' WHERE wg_id = %(wg)s", values)
    if scene == "unlisted":
        owner.execute(_LEFT, {"org": desk.org, "device": desk.scene.device.id})
    owner.execute("ANALYZE hub.vm, hub.session, hub.session_open_count, hub.session_open_delta, hub.org_member")
    quiet(migrated_db, *TABLES, "hub.vm")
    browser = desk.scene.writer.browser
    stack = desk.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(desk.hub.app, "middleware_stack", hub_time)
    lines: list[str] = []
    totals: set[int] = set()
    over = 0
    cursors: dict[str, str] = {}
    pages = ((10, False), (200, False), (200, True))
    for order, limit, follows in (
        *(("newest", *page) for page in pages),
        *(("oldest", *page) for page in pages),
    ):
        start = len(hub_time.seconds)
        for _ in range(TRIES):
            params = {"org": desk.org, "part": "unassigned", "limit": str(limit)}
            if order == "oldest":
                params["sort"] = order
            if follows:
                params["before"] = cursors[order]
            response = browser.get(ROUTE, params=params)
            assert response.status_code == 200, response.text
        body = response.json()
        totals.add(body["total"])
        cursors.setdefault(order, body["next_before"])  # of the first page of 10 rows, which no scene ends with
        if scene == "unlisted" and order == "newest":
            # a page of VMs alone, whose sessions are more than it names (`read.CHILDREN_MAX`)
            assert (len(body["vms"]), len(body["sessions"]), body["truncated"]) == (limit, read.CHILDREN_MAX, True)
        found = hub_time.seconds[start:]
        over += sum(value > BOUND for value in found)
        lines.append(
            f"unassigned {scene} {order} limit {limit} follows {follows}: {len(body['vms'])} VMs,"
            f" {len(body['sessions'])} sessions, {len(body['workvms'])} work VMs, largest {max(found) * 1000:.1f} ms;"
            f" every request ms {[round(value * 1000, 1) for value in found]}"
        )
    print("\n".join(lines))
    whole = browser.get(ROUTE, params={"org": desk.org}).json()
    assert totals == {whole["summary"]["unassigned"]}
    # `placed` leaves the ended sessions a running work VM keeps, `unlisted` those and the VMs
    assert (whole["summary"]["unassigned"] > CAPPED_SESSIONS) is (scene in ("loose", "gone"))
    assert over == 0, "\n".join(lines)
