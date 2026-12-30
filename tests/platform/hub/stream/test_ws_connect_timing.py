"""U-HUB-stream (timing, rule E-87, ADR-1191 sections 5 and 6): `GET /v1/device/ws` is an open call of section 5, and
the removal of the device reader of ADR-1035 drops a statement from its opening (the check whether a device that
announced `central.repo_overview` is a platform device). The opening - from the start of the upgrade until the
device has the `hello` hint, which the proposal of section 5 measures - is taken for a runner that still announces the
removed feature, among 2 000 further platform devices that announced it, at a volume like production's.

The handling of one heartbeat on the open socket is timed as well (`HEARTBEATS` of them), for its figures before and
after a change of its handler (#1776: the in-memory record of a sign of the device for placed runs)."""

from __future__ import annotations

import json
import time
from typing import Any

import pytest

from agent_hub.http import maximum
from tests.platform.hub.conftest import HubDatabase, HubHarness
from tests.platform.hub.quiet import quiet
from tests.platform.hub.stream.support import LiveHub, signed_headers, wait_for

BOUND = maximum.of_seconds("GET /v1/device/ws")
"""ADR-1191 section 1 and the proposal of section 5 for this call: the upgrade answered within the maximum."""
TRIES = 20
DEVICES = 2_000
HEARTBEATS = 200
"""Heartbeats timed in one run of the heartbeat test (the figures of `docs/platform/hub-call-inventory.md` V66)."""
SEEDED = ("hub.device", "hub.principal")
"""The tables `_DEVICES` fills, quieted before the first timed opening (`tests/platform/hub/quiet.py`, CONTRIBUTING)."""

_DEVICES = """
WITH made AS (
  INSERT INTO hub.principal (id, kind, created_at)
  SELECT gen_random_uuid(), 'device', %(t0)s FROM generate_series(1, %(count)s) RETURNING id
)
INSERT INTO hub.device (id, kind, kem_pub, sig_pub, state, enrolled_at, agent_version, os, arch, capacity, updated_at,
  features)
SELECT id, 'platform', sha256(('k' || id::text)::bytea), sha256(('s' || id::text)::bytea), 'active', %(t0)s, '0.1.0',
  'macos', 'arm64', '{}'::jsonb, %(t0)s, ARRAY['central.repo_overview'] FROM made
"""


def _online(hub: HubHarness, device: object) -> bool:
    with hub.pool.connection() as connection:
        found = connection.execute(
            "SELECT 1 FROM hub.device_presence WHERE device_id = %s AND disconnected_at IS NULL", (device,)
        ).fetchall()
    return bool(found)


@pytest.mark.timing
def test_the_device_socket_opens_within_the_maximum_at_production_volume(
    hub: HubHarness, live: LiveHub, migrated_db: HubDatabase
) -> None:
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(_DEVICES, {"t0": hub.clock(), "count": DEVICES})
        connection.execute("ANALYZE hub.device, hub.principal")
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    found: list[float] = []
    for _ in range(TRIES):
        key = hub.keys.device()
        headers = signed_headers(key, live.clock, "/v1/device/ws") | {"Agent-Features": "central.repo_overview"}
        started = time.perf_counter()
        client = live.device(key, headers=headers)
        # the frame as received: the test's own check of it against the contracts (`DeviceClient.hint`, whose first
        # call loads the contract registry) stays outside the measure
        text = client.connection.recv(timeout=10)
        found.append(time.perf_counter() - started)
        assert json.loads(text)["type"] == "hello"
        client.close()
        assert wait_for(lambda: not _online(hub, key.principal.principal_id))  # noqa: B023
    print(f"E-87 GET /v1/device/ws (upgrade to hello), each try: {' '.join(f'{s * 1000:.1f}' for s in found)} ms")
    print(f"E-87 GET /v1/device/ws (upgrade to hello): slowest {max(found) * 1000:.1f} ms")
    assert max(found) < BOUND, found


@pytest.mark.timing
def test_the_device_sockets_heartbeat_is_handled_within_the_maximum_at_production_volume(
    hub: HubHarness, live: LiveHub, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The handling of one heartbeat on the open device socket (its handler `on_heartbeat` timed whole: the record of a
    sign of the device for placed runs where the change has it, the presence write in a worker thread, a changed
    capacity announced), among `DEVICES` further devices: the figure before and after a change of that handler
    (ADR-1191 section 5, #1776)."""
    from agent_hub.stream import ws  # noqa: PLC0415

    found: list[float] = []
    real = ws.DeviceSocket.receive_loop

    async def timed_loop(self: ws.DeviceSocket, window: float, on_heartbeat: Any, *rest: Any) -> None:
        async def timed(capacity: dict[str, Any]) -> bool:
            started = time.perf_counter()
            try:
                return bool(await on_heartbeat(capacity))
            finally:
                found.append(time.perf_counter() - started)

        await real(self, window, timed, *rest)  # the frame handler where the socket has one

    monkeypatch.setattr(ws.DeviceSocket, "receive_loop", timed_loop)
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(_DEVICES, {"t0": hub.clock(), "count": DEVICES})
        connection.execute("ANALYZE hub.device, hub.principal")
    quiet(migrated_db, *SEEDED)
    key = hub.keys.device()
    client = live.device(key, headers=signed_headers(key, live.clock, "/v1/device/ws"))
    assert json.loads(client.connection.recv(timeout=10))["type"] == "hello"
    for index in range(HEARTBEATS):
        client.heartbeat()
        assert wait_for(lambda: len(found) > index)  # noqa: B023
    client.close()
    print(f"E-87 GET /v1/device/ws (one heartbeat handled), each: {' '.join(f'{s * 1000:.1f}' for s in found)} ms")
    slowest, middle = max(found) * 1000, sorted(found)[len(found) // 2] * 1000
    print(f"E-87 GET /v1/device/ws (one heartbeat handled): slowest {slowest:.1f}, median {middle:.1f} ms")
    assert max(found) < BOUND, found
