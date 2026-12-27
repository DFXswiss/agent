"""U-HUB-usage (`agent_hub.usage.polling.poll_owners`, ADR-1191): a device reads the election of the owners it can poll
for (`_CANDIDATES`: the owner's own access to a workgroup the device is assigned to, and a subscription login) and
nothing without one; its answer is that of the former statement, which elected a device for every owner of every
device - with every device online and offline, unassigned, and with central executors that take the measurement."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.device.features import PROGRAM_QUOTA
from agent_hub.usage import polling
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.usage.support import PROGRAMS, Meter, window

FORMER = polling._POLL.format(eligible=polling._ELIGIBLE_OWNERS.format(owner="%(owner)s::uuid IS NULL"))
"""The statement `poll_owners` ran before (every owner of every device)."""


def _former(connection: Any, device: str, central: list[str], now: Any) -> list[UUID]:
    params = {**polling._params(now, 30, None, central), "device": str(UUID(device))}
    return [UUID(str(row[0])) for row in connection.execute(FORMER, params).fetchall()]


def _both(meter: Meter, central: list[str]) -> None:
    now = meter.hub.clock()
    with meter.hub.pool.connection() as connection:
        for device in (meter.low, meter.high):
            found = polling.poll_owners(connection, device.id, now, 30, central=central)
            assert found == _former(connection, device.id, central, now), device


@pytest.mark.parametrize("kind", polling.SUBSCRIPTION_KINDS)
def test_the_election_of_the_candidate_owners_is_the_election_of_every_owner(meter: Meter, kind: str) -> None:
    scene = meter.scene
    _both(meter, [])  # no subscription: no candidate, no election
    for owner in (scene.writer, scene.reader, scene.stranger):
        meter.login(owner, kind)
    _both(meter, [])
    meter.execute("UPDATE hub.device SET features = %s WHERE id = %s", [PROGRAM_QUOTA], meter.high.id)
    _both(meter, [])  # only the high device's runner reads both programs
    meter.execute("UPDATE hub.device SET features = '{}'")
    _both(meter, [meter.high.id])  # a central executor takes the measurement
    _both(meter, [meter.low.id, meter.high.id])
    meter.desk.online(meter.low, seen=meter.hub.clock() - timedelta(seconds=30))  # the low device went offline
    _both(meter, [])
    _both(meter, [meter.low.id])
    meter.execute("UPDATE hub.wg_device SET unassigned_seq = 1 WHERE device_id = %s", meter.low.id)
    _both(meter, [])
    _both(meter, [meter.high.id])


def test_a_device_without_a_candidate_owner_runs_no_election(meter: Meter) -> None:
    """The stranger's subscription gives no device of the scene a candidate (no access to their workgroup)."""
    meter.subscribe(meter.scene.stranger)
    now = meter.hub.clock()
    with meter.hub.pool.connection() as connection:
        params = {**polling._params(now, 30, None, []), "device": meter.low.id}
        assert connection.execute(polling._CANDIDATES, params).fetchall() == []
        assert polling.poll_owners(connection, meter.low.id, now, 30) == []


def _reads_both(meter: Meter, *devices: Actor) -> None:
    """Exactly the runners of `devices` read both programs (`quota.program`); the others are of an older release."""
    named = [device.id for device in devices]
    meter.execute(
        "UPDATE hub.device SET features = CASE WHEN id = ANY(%s::uuid[]) THEN %s::text[] ELSE '{}' END",
        named,
        [PROGRAM_QUOTA],
    )


@pytest.mark.parametrize(("kind", "family"), PROGRAMS)
def test_a_runner_that_reads_both_programs_is_elected_before_an_older_one(
    meter: Meter, kind: str, family: str | None
) -> None:
    """An older runner reads the first program alone: it would leave the second one unread for as long as it held the
    duty, so it holds it only while no online device of the owner reads both - by one election for either program, whose
    device alone may report. A central executor stays first, whatever its runner announced."""
    writer = meter.scene.writer
    meter.login(writer, kind)

    def elected(central: list[str]) -> list[str]:
        now = meter.hub.clock()
        with meter.hub.pool.connection() as connection:
            return [
                device.id
                for device in (meter.low, meter.high)
                if polling.polls_for(connection, device.id, writer.id, now, 30, central=central)
            ]

    _reads_both(meter)
    assert elected([]) == [meter.low.id]  # both older: the smallest ID keeps the duty until one is updated
    _reads_both(meter, meter.high)
    assert elected([]) == [meter.high.id]
    assert meter.quota(writer.id, window("five_hour", 10), device=meter.low, family=family) == ("rejected", "forbidden")
    _reads_both(meter, meter.high)  # a push announces the features of the test's client
    assert meter.quota(writer.id, window("five_hour", 10), device=meter.high, family=family) == ("ok", None)
    _reads_both(meter, meter.high)
    assert elected([meter.low.id]) == [meter.low.id]
    _reads_both(meter, meter.low, meter.high)
    assert elected([]) == [meter.low.id]
    meter.desk.offline(meter.low)
    assert elected([]) == [meter.high.id]
    _reads_both(meter, meter.low)  # the only device that reads both is offline: the older one measures what it can
    assert elected([]) == [meter.high.id]
