"""U-HUB-usage (central measurement; rule E-62, ADR-538 section 2, step P2): once a central executor that takes the
measurement is eligible for an owner, only it reports the owner's windows; the runner device's report is rejected.
Before the hub's root key is bound nobody is judged a central executor."""

from __future__ import annotations

from uuid import UUID

from agent_hub.central import store
from agent_hub.crypto import central as crypto
from agent_hub.device.features import record_features
from agent_hub.usage import binding
from tests.platform.hub.conftest import root_private_key
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.usage.support import Meter, window


def joined(meter: Meter) -> Actor:
    """A certified platform device that serves the scene's workgroup and is online."""
    device, _seq = meter.ops.fleet.platform_device()
    now = meter.hub.clock()
    meter.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
        " VALUES (%s, %s, 'device', 'device', 0) ON CONFLICT DO NOTHING",
        meter.desk.org,
        device.id,
    )
    meter.execute(
        "INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq) VALUES (%s, %s, 0)", meter.desk.wg, device.id
    )
    meter.execute(
        "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at)"
        " VALUES (%s, 'test', %s, %s)",
        device.id,
        now,
        now,
    )
    return device


def named(meter: Meter, device: Actor) -> None:
    """The operator names the device a central executor, and its runner announces the measurement."""
    head = len(meter.ops.fleet.platform.entries) - 1
    certificate = crypto.make_certificate(root_private_key(), device=device.id, seq=head)
    assert meter.hub.root.post("/v1/platform/central", json={"certificate": certificate}).json() == {"stored": True}
    with meter.hub.pool.connection() as connection, connection.transaction():
        record_features(connection, device.id, ["central.measurement"])


def test_only_the_central_executor_reports_an_owners_windows(meter: Meter) -> None:
    writer = meter.scene.writer
    meter.subscribe(writer)
    runner, executor = sorted((joined(meter), joined(meter)), key=lambda actor: actor.id)
    for own in (meter.low, meter.high):  # the scene's devices of an organization are offline
        meter.desk.offline(own)
    # before: the smallest online platform device measures
    assert (meter.poll_owners(runner), meter.poll_owners(executor)) == ([writer.id], [])
    assert meter.quota(writer.id, window("five_hour", 10), device=runner) == ("ok", None)
    named(meter, executor)
    assert (meter.poll_owners(runner), meter.poll_owners(executor)) == ([], [writer.id])
    assert meter.quota(writer.id, window("five_hour", 20), device=runner) == ("rejected", "forbidden")
    assert meter.quota(writer.id, window("five_hour", 30), device=executor) == ("ok", None)
    assert meter.rows(
        'SELECT used_percent, device_id::text FROM hub.quota_snapshot WHERE "window" = %s', "five_hour"
    ) == [(30.0, executor.id)]


def test_an_online_device_of_an_organization_yields_to_the_central_executor(meter: Meter) -> None:
    """With a central executor eligible for the owner, a device of an organization that is online and has the smaller
    ID polls for nobody, and its report is rejected (the owner's order of 2026-12-21)."""
    writer = meter.scene.writer
    meter.subscribe(writer)
    executor = joined(meter)
    online = min((meter.low, meter.high), key=lambda actor: actor.id)
    assert online.id < executor.id
    for own in (meter.low, meter.high):
        if own is not online:
            meter.desk.offline(own)
    named(meter, executor)
    assert (meter.poll_owners(online), meter.poll_owners(executor)) == ([], [writer.id])
    assert meter.quota(writer.id, window("five_hour", 10), device=online) == ("rejected", "forbidden")
    assert meter.quota(writer.id, window("five_hour", 20), device=executor) == ("ok", None)


def test_without_a_bound_root_key_nobody_is_a_central_executor(meter: Meter) -> None:
    """The outbox handlers get no configuration: before the first binding the election of before holds."""
    writer = meter.scene.writer
    meter.subscribe(writer)
    runner, executor = sorted((joined(meter), joined(meter)), key=lambda actor: actor.id)
    for own in (meter.low, meter.high):
        meter.desk.offline(own)
    named(meter, executor)
    binding.unbind()
    assert binding.root_key() is None
    assert meter.quota(writer.id, window("five_hour", 10), device=runner) == ("ok", None)
    binding.bind(meter.hub.config)
    assert binding.root_key() == meter.hub.config.platform_root_key
    with meter.hub.pool.connection() as connection:
        assert store.measuring(connection, binding.root_key()) == [UUID(executor.id)]
    assert meter.quota(writer.id, window("five_hour", 20), device=runner) == ("rejected", "forbidden")
