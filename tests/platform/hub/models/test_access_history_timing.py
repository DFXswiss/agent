"""U-HUB-models (timing, ADR-1191, V33 of the hub call inventory): the registration of a child session
(`POST /v1/device/operations` with `subagent.request`) with a long history of ended sessions on the workgroup's VMs. The
request keeps one plan per statement for all values (`agent_hub.operations.rehearsal.KEEP_PLANS`); a plan that finds no
index reads every session ever kept, once per VM. Every single request stays below the maximum, on connections warmed as
the served hub warms them."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from uuid import uuid4

import pytest

from agent_hub.http import timing
from agent_hub.scheduler import settings
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _further, _settings
from tests.platform.hub.models.test_access_candidate_rows_timing import BOUND, HUB_LINE, ROOM, _new_connections
from tests.platform.hub.models.test_pinned import _desk, _obeying
from tests.platform.hub.quiet import quiet

pytestmark = [pytest.mark.timing, pytest.mark.timeout(600)]

VMS = 20
HISTORY = 100_000
TRIES = 20


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


@pytest.fixture
def history(keys: Keys, migrated_db: HubDatabase) -> None:
    """`VMS` running VMs of the workgroup on a further device, and `HISTORY` ended sessions spread over them."""
    desk, now, device = _desk(keys), keys.hub.clock(), uuid4()
    with statement_budget.fixture_setup("history"):
        _settings(keys, "subscription")
        _further(keys, keys.bill.scene.reader.id, 10)
        _obeying(keys)
        keys.execute(
            "INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib, created_at,"
            " state_at) SELECT 'vm-' || lpad(to_hex(n), 8, '0'), %s, %s, 'running', 'g', 1, 2048, 15, %s, %s"
            " FROM generate_series(1, %s) n",
            device,
            desk.wg,
            now,
            now,
            VMS,
        )
        keys.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, vm_id, depth, state, created_at,"
            " ended_at) SELECT gen_random_uuid(), gen_random_uuid(), %s, %s, %s, %s,"
            " 'vm-' || lpad(to_hex(n %% %s + 1), 8, '0'), 0, 'stopped', %s, %s FROM generate_series(1, %s) n",
            desk.org,
            desk.wg,
            desk.scene.writer.id,
            device,
            VMS,
            now,
            now,
            HISTORY,
        )
        quiet(migrated_db, "hub.session", "hub.vm")


@pytest.mark.usefixtures("history")
def test_a_subagent_request_does_not_slow_down_with_the_session_history(
    keys: Keys, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    desk, ops = _desk(keys), keys.bill.meter.ops
    desk.online(keys.device, ROOM)
    desk.set_capacity(keys.device, ROOM)
    task, parent = desk.started()
    desk.walk(parent, "vm_assigning", "prompt_delivering", "working")
    keys.bill.scene.sessions[parent] = (task, desk.wg)
    _new_connections(keys)
    spent: list[float] = []
    for _try in range(TRIES):
        caplog.clear()
        response = ops.register({**ops.request(parent, "subagent.request"), "child_model": "claude-fable-5-2"})
        assert response.status_code == 200, response.text
        [found] = [line for item in caplog.records if (line := HUB_LINE.search(item.getMessage()))][:1]
        spent.append(float(found.group(3)))
    print(f"\nE-87 POST /v1/device/operations (subagent.request, {HISTORY:,} ended sessions): every call ms {spent}")
    assert max(spent) < BOUND * 1000, spent
