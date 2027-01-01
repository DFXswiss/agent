"""U-HUB-modes (timing, ADR-1191): `PUT /v1/device/tasks/{task}/modes/{mode}/driver` answers each call within the
maximum in the hub's process, on a real PostgreSQL, at the volume of the notices' timing test
(`tests/platform/hub/monitorops/test_notices_timing.py`: 202,000 ended main sessions, 220,000 delivered monitor
notices, 2,000 hosted orchestrators of other users): the report of a mode with a device driver (the test mode, kept
and answered `{on: true}`) and of a mode without one (`auto_merge`, refused `404` before any database statement,
ADR-1417), measured by the same timer around the hub app's whole ASGI stack."""

from __future__ import annotations

import itertools
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.encoding import format_time
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitorops.test_notices_timing import SEEDED, _measure, _seed
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet


@pytest.mark.timing
def test_the_driver_report_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(ops, owner, monkeypatch)
    # the seed's checkpoints and autovacuum before the first timed call (`tests/platform/hub/quiet.py`, CONTRIBUTING)
    quiet(migrated_db, *(f"hub.{table}" for table in SEEDED))
    task, _session = ops.session()
    for mode in ("test", "auto_merge"):
        assert ops.scene.writer.browser.put(f"/v1/tasks/{task}/modes/{mode}", json={}).status_code == 200
    device = ops.fleet.client(ops.device)
    start = ops.hub.app.state.hub.clock()
    count = itertools.count(1)

    def report(mode: str, status: int) -> Callable[[], None]:
        def call() -> None:
            at = format_time(start + timedelta(milliseconds=next(count)))  # every report newer than the stored one
            body = {"driver": {"step": "woken", "counters": {"runs": 1}, "next_at": None, "at": at}}
            answer = device.put(f"/v1/device/tasks/{task}/modes/{mode}/driver", json=body)
            assert answer.status_code == status, answer.text

        return call

    routes: dict[str, tuple[Callable[[], Any], Callable[[], Any]]] = {
        "PUT /v1/device/tasks/{task}/modes/{mode}/driver (with a driver)": (report("test", 200), lambda: None),
        "PUT /v1/device/tasks/{task}/modes/{mode}/driver (without a driver)": (report("auto_merge", 404), lambda: None),
    }
    _measure(ops, monkeypatch, routes)
