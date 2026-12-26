"""U-HUB-scheduler (timing, rule E-87, ADR-1191 sections 2 and 6): `GET /v1/orgs/{org}/devices` with its filter and its
total and `GET /v1/workgroups/{wg}/device-candidates` with its search and its total (LISTS-ORG-DEVICES), each single
request within 100 ms at the hub.

The estate of `tests/platform/hub/scheduler/test_runner_version_timing.py` (300 devices of one organization, 100,000
tasks, 520,000 sessions), half of the devices retired, one live VM per device and `DELETED` deleted VMs of the
organization's workgroup, whose rows stay for good. Measured: the preview of ten devices, a page of two hundred and
the list without a page, and `org_devices` without a page `KEPT` times on one connection. The candidates are
`CANDIDATES` certified platform devices, all online. Measured: ten of them without a search, with one that every device
matches and with one that none does, a page of two hundred and the list without a page."""

from __future__ import annotations

import time
from functools import partial
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.workgroups import read as read_devices
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import (
    _DEVICES,
    _PRESENCE,
    BOUND,
    DEVICES,
    SEEDED,
    HubTime,
    _at_hub,
    _estate,
    _ok,
)
from tests.platform.hub.stream.test_free_figure_timing import _CANDIDATES
from tests.platform.hub.tasks.support import Desk

DELETED = 200_000
CANDIDATES = 2_000
KEPT = 40
"""The uses of one connection: psycopg prepares a statement after five and PostgreSQL may keep one plan for all values
after five more, so a kept plan that reads the deleted VMs shows here."""
_VMS = """
WITH d AS (SELECT array_agg(id ORDER BY id) AS a FROM hub.device)
INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib, created_at, state_at)
SELECT 'vm-' || lpad(to_hex(i), 8, '0'), d.a[1 + i %% cardinality(d.a)], %(wg)s,
  CASE WHEN i <= cardinality(d.a) THEN 'running' ELSE 'deleted' END, 'golden-1', 4, 8192, 20, %(now)s, %(now)s
FROM d, generate_series(1, %(count)s) i
"""
_RETIRED = """
UPDATE hub.device SET state = 'removed', retired_at = %(now)s, retired_by = %(by)s, retire_reason = 'broken'
WHERE id IN (SELECT id FROM hub.device WHERE NOT (id = ANY(%(keep)s::uuid[])) ORDER BY id LIMIT %(count)s)
"""


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_devices_of_an_organization_answer_within_100_ms(
    world: World, migrated_db: HubDatabase, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = Desk(org_device_scene(world))
    scene, hub = desk.scene, desk.hub
    _estate(desk, owner)
    now, keep = hub.clock(), [scene.device.id, scene.other_device.id]
    with owner.transaction():
        owner.execute(_VMS, {"wg": desk.wg, "now": now, "count": DEVICES + DELETED})
        owner.execute(_RETIRED, {"now": now, "by": scene.admin.id, "keep": keep, "count": DEVICES // 2})
    quiet(migrated_db, *SEEDED, "hub.vm")
    browser, url = scene.writer.browser, f"/v1/orgs/{desk.org}/devices"
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    asked: dict[str, dict[str, str]] = {
        "limit=10&retired=none": {"limit": "10", "retired": "none"},
        "limit=200": {"limit": "200"},
        "no page": {},
    }

    def read(params: dict[str, str]) -> None:
        _ok(browser.get(url, params=params))

    figures: dict[str, list[float]] = {}
    for name, params in asked.items():
        figures[name], client = _at_hub(hub_time, partial(read, params))
        slowest = f"{max(figures[name]) * 1000:.1f} ms; client {max(client) * 1000:.1f} ms"
        print(f"GET /v1/orgs/{{org}}/devices {name}: {slowest}")
    # the requests above spread over the pool's connections; here one connection alone takes every use
    kept: list[float] = []
    with hub.pool.connection() as connection:
        for _ in range(KEPT):
            started = time.perf_counter()
            read_devices.org_devices(
                connection,
                UUID(desk.org),
                now,
                hub.config.device_online_seconds,
                user=UUID(scene.writer.id),
                window=read_devices.device_window(None, None),
            )
            connection.commit()  # as the pool ends a request: a prepared statement and its plan stay
            kept.append(time.perf_counter() - started)
    figures["one kept connection"] = kept
    print(f"org_devices, no page, {KEPT} uses of one connection: {max(kept) * 1000:.1f} ms")
    preview = browser.get(url, params=asked["limit=10&retired=none"]).json()
    whole = browser.get(url).json()["devices"]
    assert (len(preview["devices"]), preview["total"]) == (10, len(whole) - DEVICES // 2)
    assert all(max(found) < BOUND for found in figures.values()), figures


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_searched_candidates_answer_within_100_ms(
    world: World, migrated_db: HubDatabase, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = Desk(org_device_scene(world))
    scene, hub = desk.scene, desk.hub
    keep = [scene.device.id, scene.other_device.id]
    with owner.transaction():
        owner.execute(_DEVICES, {"device": scene.device.id, "count": CANDIDATES})
        owner.execute(_PRESENCE, {"now": hub.clock()})
        owner.execute(_CANDIDATES, {"keep": keep, "candidates": CANDIDATES, "wg": desk.wg})
        owner.execute("UPDATE hub.org SET platform_access = true WHERE id = %s", (desk.org,))
    quiet(migrated_db, *SEEDED)
    browser, url = scene.writer.browser, f"/v1/workgroups/{desk.wg}/device-candidates"
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    asked: dict[str, tuple[dict[str, str], tuple[int, int | None]]] = {
        "limit=10": ({"limit": "10"}, (10, CANDIDATES)),
        "limit=10, every device matches": ({"limit": "10", "search": "-"}, (10, CANDIDATES)),
        "limit=10, no device matches": ({"limit": "10", "search": "none"}, (0, 0)),
        "limit=200": ({"limit": "200"}, (200, CANDIDATES)),
        "no page": ({}, (CANDIDATES, None)),
    }

    def read(params: dict[str, str]) -> None:
        _ok(browser.get(url, params=params))

    figures: dict[str, list[float]] = {}
    for name, (params, expected) in asked.items():
        figures[name], client = _at_hub(hub_time, partial(read, params))
        slowest = f"{max(figures[name]) * 1000:.1f} ms; client {max(client) * 1000:.1f} ms"
        print(f"GET /v1/workgroups/{{wg}}/device-candidates {name}: {slowest}")
        body = browser.get(url, params=params).json()
        assert (len(body["candidates"]), body.get("total")) == expected, name
    assert all(max(found) < BOUND for found in figures.values()), figures
