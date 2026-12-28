"""U-HUB-device (V1, #2290, release suites run 51277376431): `GET /v1/device/state` reads the requesting device's row of
`hub.device` once and keeps it for every section (`agent_hub.device.row`) instead of about twelve probes of the primary
key per request; outside the device state nothing is kept. Red on develop c954cfa4: the module did not exist and the
sections read the row again and again."""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.device import features, runner_version
from agent_hub.device import row as device_row
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.tasks.support import Desk

REPLACED = (
    "SELECT kind FROM hub.device WHERE id = %s",
    "SELECT %s = ANY(features) FROM hub.device WHERE id = %s",
    f"SELECT {runner_version.meets_sql('d')} FROM hub.device d WHERE d.id = %s",
    "SELECT kind, features FROM hub.device WHERE id = %s",
    "SELECT features FROM hub.device WHERE id = %s",
    "SELECT d.vm_class, d.capacity FROM hub.device d WHERE d.id = %s",
    "SELECT certified_seq FROM hub.device WHERE id = %s AND kind = 'platform' AND state = 'active'",
)
"""The reads of the device's own row the sections of the device state made before #2290."""
_ROW = re.compile(r"FROM hub\.device")


def test_the_device_state_reads_the_devices_own_row_once(
    world: World, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device)
    desk.started()
    client = fleet.client(desk.scene.device)
    assert client.get("/v1/device/state").status_code == 200  # the scene settles
    reads: list[str] = []
    real = psycopg.Connection.execute

    def execute(self: Any, query: Any, params: Any = None, **kwargs: Any) -> Any:
        if isinstance(query, str) and _ROW.search(query):
            reads.append(query)
        return real(self, query, params, **kwargs)

    monkeypatch.setattr(psycopg.Connection, "execute", execute)
    response = client.get("/v1/device/state")
    assert response.status_code == 200, response.text
    assert reads.count(device_row.READ) == 1
    assert [query for query in reads if query in REPLACED] == []


def test_a_kept_row_serves_only_its_own_device_and_only_inside_the_block(world: World) -> None:
    desk = Desk(org_device_scene(world))
    device, other = UUID(desk.scene.device.id), UUID(desk.scene.other_device.id)
    with desk.hub.pool.connection() as connection:
        row = device_row.read(connection, device)
        assert row is not None
        assert device_row.read(connection, UUID(int=1)) is None
        assert device_row.kept_for(device) is None
        with device_row.kept(row):
            assert device_row.kept_for(device) is row
            assert device_row.kept_for(str(device)) is row
            assert device_row.kept_for(other) is None
            assert device_row.of(connection, device) is row
            # the readers answer from the kept row as from their own reads
            assert features.features_of(connection, device) == row.features
            for feature in (*row.features, "no.such.feature"):
                assert features.announced(connection, device, feature) is (feature in row.features)
            assert runner_version.device_below(connection, device) is (
                row.runner_version is None or row.runner_version < runner_version.MINIMUM
            )
        assert device_row.kept_for(device) is None
        assert device_row.of(connection, device) == row
        assert features.features_of(connection, device) == row.features
        assert runner_version.device_below(connection, device) is (
            row.runner_version is None or row.runner_version < runner_version.MINIMUM
        )


def test_a_row_read_inside_the_block_is_kept_until_the_block_ends(world: World) -> None:
    """The registration of a `subagent.request` opens the block before it reads the row (`row.keep`, V33)."""
    desk = Desk(org_device_scene(world))
    device = UUID(desk.scene.device.id)
    with desk.hub.pool.connection() as connection:
        own = features.features_and_version(connection, device)
        with device_row.kept(None):
            assert device_row.kept_for(device) is None
            row = device_row.sent(connection, device)()
            assert row is not None
            device_row.keep(row)
            assert device_row.kept_for(device) is row
            assert features.features_and_version(connection, device) == own == (row.features, row.runner_version)
        assert device_row.kept_for(device) is None
