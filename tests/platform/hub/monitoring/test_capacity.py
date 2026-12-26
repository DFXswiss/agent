"""U-HUB-monitoring (device capacity charts, 08-monitoring.md section 6.3): `GET /v1/monitoring/capacity` and
`GET /v1/monitoring/runner-usage` through the hub with real PostgreSQL - the free device capacity per step from raw
samples and from rollups, its gaps, the devices of the overview, the runner usage per person with the rights of the
workgroups, the errors and the switch `device_capacity_charts` (03-api.md section 4.11)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.device.features import CENTRAL_HOST
from agent_hub.monitoring import capacity
from agent_hub.monitoring.rollup import NEVER, backfill_coarse, backfill_steps, bucket_start, coarse_start, roll_up
from agent_hub.workgroups import read as workgroups_read
from tests.platform.hub.conftest import HubDatabase, switched_off
from tests.platform.hub.monitoring.support import Watch, insert_sample
from tests.platform.hub.tasks.support import CAPACITY

PATHS = ("/v1/monitoring/capacity", "/v1/monitoring/runner-usage")


def get(actor: Any, path: str, **params: str) -> Any:
    return actor.browser.get(path, params=params)


def answer(actor: Any, path: str, org: str, range_id: str) -> dict[str, Any]:
    response = get(actor, path, org=org, range=range_id)
    assert response.status_code == 200, response.text
    return dict(response.json())


def window(watch: Watch, range_id: str) -> capacity.Window:
    return capacity.parse_window(range_id, watch.now())


def device_sample(watch: Watch, device: Any, at: datetime, cpu: float | None, used: int | None) -> None:
    """A device sample with `cpu` cores and `used` of 4000 bytes of memory in use."""
    insert_sample(
        watch.hub, "device", device.id, at, device.id, cpu_ratio=cpu, mem_used_bytes=used, mem_limit_bytes=4000
    )


def cpus(watch: Watch, device: Any, count: int | None) -> None:
    watch.desk.set_capacity(device, {**CAPACITY, **({} if count is None else {"cpus": count})})


def values(points: list[list[Any]]) -> list[Any]:
    return [value for _, value in points]


_ENTRY_TRIGGER = "membership_entry_no_change"


def _restamp(database: HubDatabase, query: str, *params: object) -> None:
    """Change the receipt times of membership entries, which the log never changes (its trigger is lifted for it)."""
    with database.admin() as admin:
        admin.execute(f"ALTER TABLE hub.membership_entry DISABLE TRIGGER {_ENTRY_TRIGGER}")
        admin.execute(query, params)
        admin.execute(f"ALTER TABLE hub.membership_entry ENABLE ALWAYS TRIGGER {_ENTRY_TRIGGER}")


def stamp(database: HubDatabase, org: str, seq: int, at: datetime) -> None:
    """The entry `seq` of the org's log was received at `at`."""
    _restamp(database, "UPDATE hub.membership_entry SET received_at = %s WHERE org_id = %s AND seq = %s", at, org, seq)


@pytest.fixture(autouse=True)
def members_for_long(watch: Watch, migrated_db: HubDatabase) -> None:
    """The devices of the scene have been the orgs' devices for 100 days: the log stamps an entry with the hub clock,
    which stands at the scene's own moment while the scene is built."""
    _restamp(migrated_db, "UPDATE hub.membership_entry SET received_at = received_at - interval '100 days'")


# --- GET /v1/monitoring/capacity ---


def test_free_capacity_from_raw_samples_with_its_gaps(watch: Watch) -> None:
    """Range `1h`: per step the average of the device-free values of the devices that sent a sample in it, weighted
    by their cores."""
    cpus(watch, watch.own, 8)
    cpus(watch, watch.shared, 4)
    watch.desk.execute("UPDATE hub.device SET name_hint = 'Mac mini M6' WHERE id = %s", watch.own.id)
    found = window(watch, "1h")
    at = [found.start + timedelta(seconds=300 * index) for index in range(found.points)]
    own, shared = watch.own, watch.shared
    # step 0: own 4.0 of 8 cores (avg of 2.0 and 6.0) and 2000 of 4000 bytes -> 0.5 x 0.5; shared 1 of 4 cores, no
    # memory used -> 0.75 x 1.0; total (8 x 0.25 + 4 x 0.75) / 12 = 41.67 % (the product said 18.75 %)
    device_sample(watch, own, at[0], 2.0, 1000)
    device_sample(watch, own, at[0] + timedelta(seconds=15), 6.0, 3000)
    device_sample(watch, shared, at[0] + timedelta(seconds=30), 1.0, 0)
    # step 1: only own, at its full CPU -> 0
    device_sample(watch, own, at[1], 8.0, 1000)
    # step 2: only own, at its full RAM -> 0
    device_sample(watch, own, at[2], 0.0, 4000)
    # step 3: own free, but shared measured no CPU -> the whole step is a gap
    device_sample(watch, own, at[3], 0.0, 0)
    device_sample(watch, shared, at[3], None, 1000)
    # step 4: no device sent a sample -> gap, none available
    # step 5: own above its CPUs (the values do not fit together) -> gap
    device_sample(watch, own, at[5], 9.0, 1000)
    # a sample before the window and one at its end count nowhere
    device_sample(watch, own, found.start - timedelta(seconds=1), 0.0, 0)
    device_sample(watch, own, found.end, 0.0, 0)

    body = answer(watch.member, PATHS[0], watch.mine.id, "1h")

    assert {key: body[key] for key in ("step", "rollup", "devices_truncated")} == {
        "step": 300,
        "rollup": False,
        "devices_truncated": False,
    }
    assert body["from"] == found.json()["from"]
    assert body["to"] == found.json()["to"]
    assert [moment for moment, _ in body["points"]] == found.moments()
    rest = [None] * (found.points - 6)
    assert values(body["points"])[0] == pytest.approx(100 * 5 / 12)
    assert values(body["points"])[1:] == [0.0, 0.0, None, None, None, *rest]
    assert values(body["available"]) == [2, 1, 1, 2, 0, 1, *([0] * (found.points - 6))]
    devices = {device["device_id"]: device for device in body["devices"]}
    assert set(devices) == {own.id, shared.id}
    assert devices[own.id]["name_hint"] == "Mac mini M6"
    assert "name_hint" not in devices[shared.id]
    assert (devices[own.id]["cpus"], devices[shared.id]["cpus"]) == (8, 4)
    assert values(devices[own.id]["points"]) == [25.0, 0.0, 0.0, 100.0, None, None, *rest]
    assert values(devices[shared.id]["points"]) == [75.0, None, None, None, None, None, *rest]
    # why the totals of steps 3 and 5 are missing: shared measured no CPU, own measured more than its cores; step 4
    # has no available device and counts not; one step each, so in the order of the device list
    assert body["total_missing"] == {
        "steps": 2,
        "all": False,
        "devices": [
            {
                "device_id": device["device_id"],
                **({"name_hint": "Mac mini M6"} if device["device_id"] == own.id else {}),
                "reason": "no_measurement",
                "steps": 1,
            }
            for device in body["devices"]
        ],
        "devices_total": 2,
    }
    # the order of the overview's devices
    overview = watch.member.browser.get("/v1/monitoring/overview", params={"org": watch.mine.id}).json()
    assert [device["device_id"] for device in body["devices"]] == [
        device["device_id"] for device in overview["devices"]
    ]


def test_a_device_without_cpus_has_no_figure(watch: Watch) -> None:
    cpus(watch, watch.own, None)
    found = window(watch, "5h")
    device_sample(watch, watch.own, found.start, 1.0, 1000)
    body = answer(watch.admin, PATHS[0], watch.mine.id, "5h")
    own = next(device for device in body["devices"] if device["device_id"] == watch.own.id)
    assert own["cpus"] is None
    assert values(own["points"])[0] is None
    assert (values(body["points"])[0], values(body["available"])[0]) == (None, 1)
    assert (body["step"], body["rollup"], len(body["points"])) == (300, False, 60)
    # no step of the window has a total, and the reason is the missing cores
    assert body["total_missing"] == {
        "steps": 1,
        "all": True,
        "devices": [{"device_id": watch.own.id, **hinted(body, watch.own.id), "reason": "no_cores", "steps": 1}],
        "devices_total": 1,
    }


def test_free_capacity_from_rollups_weighted_by_their_samples(watch: Watch) -> None:
    """Range `7d`: steps of 1800 s from the 5-minute rollups, each averaged over its samples."""
    cpus(watch, watch.own, 8)
    found = window(watch, "7d")
    step = found.start + timedelta(seconds=1800 * 10)
    # rollup bucket 1: two samples (CPU 2.0 and 4.0); bucket 2: one sample (CPU 6.0) -> (3.0 x 2 + 6.0) / 3 = 4.0 cores;
    # memory (1000 x 2 + 4000) / 3 = 2000 of 4000 -> 0.5 x 0.5
    device_sample(watch, watch.own, step, 2.0, 1000)
    device_sample(watch, watch.own, step + timedelta(seconds=15), 4.0, 1000)
    device_sample(watch, watch.own, step + timedelta(seconds=300), 6.0, 4000)
    with watch.hub.pool.connection() as connection:
        roll_up(connection, watch.now())
    body = answer(watch.admin, PATHS[0], watch.mine.id, "7d")
    assert (body["step"], body["rollup"], len(body["points"])) == (1800, True, 336)
    assert values(body["points"])[9:12] == [None, 25.0, None]
    assert values(body["available"])[9:12] == [0, 1, 0]


@pytest.mark.parametrize(
    ("range_id", "step", "points", "rollup"),
    [
        ("1h", 300, 12, False),
        ("5h", 300, 60, False),
        ("24h", 300, 288, True),
        ("7d", 1800, 336, True),
        ("30d", 7200, 360, True),
        ("90d", 21_600, 360, True),
    ],
)
def test_every_range_answers_its_window(watch: Watch, range_id: str, step: int, points: int, rollup: bool) -> None:
    for path in PATHS:
        body = answer(watch.member, path, watch.mine.id, range_id)
        assert (body["step"], body["rollup"]) == (step, rollup)
        assert body["from"] == window(watch, range_id).json()["from"]
    body = answer(watch.member, PATHS[0], watch.mine.id, range_id)
    assert len(body["points"]) == len(body["available"]) == points
    assert all(len(device["points"]) == points for device in body["devices"])


def retire(watch: Watch, device: Any, at: datetime) -> None:
    watch.desk.execute(
        "UPDATE hub.device SET state = 'removed', retired_at = %s, retired_by = %s, retire_reason = 'gone'"
        " WHERE id = %s",
        at,
        watch.admin.id,
        device.id,
    )


def joined_seq(watch: Watch, device: Any) -> int:
    rows = watch.desk.rows(
        "SELECT joined_seq FROM hub.org_member WHERE org_id = %s AND principal_id = %s", watch.mine.id, device.id
    )
    return int(rows[0][0])


def remove(watch: Watch, device: Any, seq: int) -> None:
    """The device's current membership of `mine` ended at the entry `seq`, as the projection writes it."""
    for table in ("org_member", "org_member_span"):
        watch.desk.execute(
            f"UPDATE hub.{table} SET removed_seq = %s WHERE org_id = %s AND principal_id = %s AND removed_seq IS NULL",
            seq,
            watch.mine.id,
            device.id,
        )


def rejoin(watch: Watch, device: Any, seq: int) -> None:
    """The device joined `mine` again at the entry `seq`, as the projection writes it."""
    watch.desk.execute(
        "UPDATE hub.org_member SET joined_seq = %s, removed_seq = NULL WHERE org_id = %s AND principal_id = %s",
        seq,
        watch.mine.id,
        device.id,
    )
    watch.desk.execute(
        "INSERT INTO hub.org_member_span (org_id, principal_id, kind, joined_seq) VALUES (%s, %s, 'device', %s)",
        watch.mine.id,
        device.id,
        seq,
    )


def test_a_device_counts_in_the_steps_it_was_the_orgs_device(watch: Watch, migrated_db: HubDatabase) -> None:
    """A device counts only in the steps that lie wholly within one of its memberships and start before it was retired:
    the past steps stay as they were when it leaves, a rejoin counts both memberships and not the gap, and nothing it
    measured while it was no device of the org shows."""
    found = window(watch, "1h")
    at = [found.start + timedelta(seconds=300 * index) for index in range(found.points)]
    late = watch.world.device()
    watch.world.join(watch.mine, late, wgs={watch.mine.default_wg: "device"})
    for device, count in ((watch.own, 8), (watch.shared, 4), (late, 2)):
        cpus(watch, device, count)
        for moment in at:
            device_sample(watch, device, moment, 1.0, 1000)
    # own retired within step 6: it counts in steps 0-6 (it sends nothing after)
    retire(watch, watch.own, at[6] + timedelta(seconds=100))
    # shared removed from the org within step 3: steps 0-2, though it goes on sending for another org
    removal = joined_seq(watch, late) - 1
    remove(watch, watch.shared, removal)
    stamp(migrated_db, watch.mine.id, removal, at[3] + timedelta(seconds=100))
    # late joined within step 8: from step 9 on
    stamp(migrated_db, watch.mine.id, joined_seq(watch, late), at[8] + timedelta(seconds=10))

    body = answer(watch.admin, PATHS[0], watch.mine.id, "1h")

    assert values(body["available"]) == [2, 2, 2, 1, 1, 1, 1, 0, 0, 1, 1, 1]
    devices = {device["device_id"]: values(device["points"]) for device in body["devices"]}
    assert devices[watch.own.id] == [*[87.5 * 0.75] * 7, *[None] * 5]
    assert devices[watch.shared.id] == [*[75.0 * 0.75] * 3, *[None] * 9]
    assert devices[late.id] == [*[None] * 9, *[50.0 * 0.75] * 3]
    # the total weighs only the devices of each step by their cores: own (8) and shared (4) in steps 0-2, own alone in
    # steps 3-6, none in steps 7-8, late (2) alone after; a device outside its membership weighs nothing
    totals = values(body["points"])
    assert totals[0:3] == pytest.approx([(8 * 65.625 + 4 * 56.25) / 12] * 3)
    assert totals[3:7] == pytest.approx([65.625] * 4)
    assert totals[7:9] == [None, None]
    assert totals[9:] == pytest.approx([37.5] * 3)
    # shared joined again with late (step 8): both of its memberships count, the gap between them does not
    rejoin(watch, watch.shared, joined_seq(watch, late))
    again = answer(watch.admin, PATHS[0], watch.mine.id, "1h")
    assert values(again["available"]) == [2, 2, 2, 1, 1, 1, 1, 0, 0, 2, 2, 2]
    assert values(again["points"])[9:] == pytest.approx([(4 * 56.25 + 2 * 37.5) / 6] * 3)
    shared = next(device for device in again["devices"] if device["device_id"] == watch.shared.id)
    assert values(shared["points"]) == [*[75.0 * 0.75] * 3, *[None] * 6, *[75.0 * 0.75] * 3]
    # a removal whose log entry is missing is never taken for none: that membership is left out, the other stays
    watch.desk.execute(
        "UPDATE hub.org_member_span SET removed_seq = 9999 WHERE org_id = %s AND principal_id = %s AND joined_seq = %s",
        watch.mine.id,
        watch.shared.id,
        joined_seq(watch, late),
    )
    lost = answer(watch.admin, PATHS[0], watch.mine.id, "1h")
    shared = next(device for device in lost["devices"] if device["device_id"] == watch.shared.id)
    assert values(shared["points"]) == [*[75.0 * 0.75] * 3, *[None] * 9]
    # a device removed or retired before the window is not listed at all
    stamp(migrated_db, watch.mine.id, removal, found.start)
    retire(watch, late, found.start - timedelta(seconds=1))
    assert [device["device_id"] for device in answer(watch.admin, PATHS[0], watch.mine.id, "1h")["devices"]] == [
        watch.own.id
    ]
    # nor one that joined after it
    stamp(migrated_db, watch.mine.id, joined_seq(watch, watch.own), found.end)
    assert answer(watch.admin, PATHS[0], watch.mine.id, "1h")["devices"] == []


def test_the_steps_of_a_member(watch: Watch) -> None:
    found = window(watch, "1h")
    step = timedelta(seconds=300)

    def steps(*spans: tuple[datetime, datetime | None], retired: datetime | None = None) -> tuple[range, ...]:
        return capacity.Member("d", None, 8, spans, retired).steps(found)

    assert steps((found.start - step, None)) == (range(12),)
    assert steps((found.start + step / 2, None)) == (range(1, 12),)
    assert steps((found.start + step, None)) == (range(1, 12),)
    # removed at a step's end: that step counts; retired at a step's start: it does not
    assert steps((found.start, found.start + 3 * step)) == (range(3),)
    assert steps((found.start, None), retired=found.start + 3 * step) == (range(3),)
    assert steps((found.start, None), retired=found.end + step) == (range(12),)
    # a membership shorter than a step: none
    assert steps((found.start + step / 4, found.start + step / 2)) == ()
    # left and joined again: both memberships, not the gap; retired inside the second one
    assert steps((found.start, found.start + 3 * step), (found.start + 5 * step + step / 2, None)) == (
        range(3),
        range(6, 12),
    )
    assert steps(
        (found.start, found.start + 3 * step), (found.start + 5 * step, None), retired=found.start + 8 * step
    ) == (range(3), range(5, 8))
    # retired inside the first membership: the second one (a device cannot come back after) counts nothing
    assert steps((found.start, found.start + 3 * step), (found.start + 5 * step, None), retired=found.start + step) == (
        range(1),
    )


def test_above_the_device_lines_the_devices_carry_no_points(watch: Watch, migrated_db: HubDatabase) -> None:
    """With more devices than the chart draws lines for, the answer leaves every device's points out; the total and
    the available devices stay the same."""
    found = window(watch, "1h")
    devices = [watch.own, watch.shared]
    for _ in range(capacity.DEVICE_LINES - 1):
        added = watch.world.device()
        watch.world.join(watch.mine, added, wgs={watch.mine.default_wg: "device"})
        devices.append(added)
    _restamp(
        migrated_db,
        "UPDATE hub.membership_entry SET received_at = received_at - interval '100 days' WHERE received_at > %s",
        watch.now() - timedelta(days=1),
    )
    for device in devices:
        cpus(watch, device, 4)
        device_sample(watch, device, found.start, 1.0, 2000)
    body = answer(watch.admin, PATHS[0], watch.mine.id, "1h")
    assert len(body["devices"]) == capacity.DEVICE_LINES + 1
    assert body["device_points"] is False
    assert all(device["points"] == [] for device in body["devices"])
    assert values(body["available"])[0] == capacity.DEVICE_LINES + 1
    # identical devices: the total is each device's own share (the product said 0.375 to the fourth, 2 %)
    assert values(body["points"])[0] == pytest.approx(37.5)
    # at the line limit every device carries its points
    retire(watch, devices[-1], found.start - timedelta(seconds=1))
    limited = answer(watch.admin, PATHS[0], watch.mine.id, "1h")
    assert len(limited["devices"]) == capacity.DEVICE_LINES
    assert limited["device_points"] is True
    assert [values(device["points"])[0] for device in limited["devices"]] == [37.5] * capacity.DEVICE_LINES


SNAPSHOT = ((28, 79.9), (28, 82.3), (18, 74.1), (18, 67.2), (18, 57.8), (12, 66.4), (36, 38.9), (36, 52.4))
"""The owner's snapshot of 2026-12-16: per device its cores and free percent; the product said 2.56 %."""


def org_devices(watch: Watch, migrated_db: HubDatabase, count: int) -> list[Any]:
    """`count` devices of `mine` (its two and new ones), members for 100 days."""
    devices = [watch.own, watch.shared]
    for _ in range(count - len(devices)):
        added = watch.world.device()
        watch.world.join(watch.mine, added, wgs={watch.mine.default_wg: "device"})
        devices.append(added)
    _restamp(
        migrated_db,
        "UPDATE hub.membership_entry SET received_at = received_at - interval '100 days' WHERE received_at > %s",
        watch.now() - timedelta(days=1),
    )
    return devices


def test_the_owners_snapshot_is_the_core_weighted_average_raw_and_rolled_up(
    watch: Watch, migrated_db: HubDatabase
) -> None:
    """Eight devices of the owner's snapshot, read by the database's path above the device lines (`device_frees`): the
    total is sum(cpus x free) / sum(cpus) = 62.93 %, not the product of 2.56 %, from the raw samples (`1h`), from the
    raw samples as the 5-minute rollups the next pass writes (`24h` before the pass) and from the rollups after it."""
    devices = org_devices(watch, migrated_db, len(SNAPSHOT))
    found = window(watch, "1h")
    for device, (count, percent) in zip(devices, SNAPSHOT, strict=True):
        cpus(watch, device, count)
        # no memory in use: the device's free share is its free CPU share
        device_sample(watch, device, found.start, count * (1 - percent / 100), 0)
    expected = sum(count * percent for count, percent in SNAPSHOT) / sum(count for count, _ in SNAPSHOT)
    assert round(expected, 2) == 62.93
    raw = answer(watch.admin, PATHS[0], watch.mine.id, "1h")
    assert raw["device_points"] is False
    assert values(raw["available"])[0] == len(SNAPSHOT)
    # the samples hold `real` CPU values: equal within a ten-thousandth of a percentage point
    assert values(raw["points"])[0] == pytest.approx(expected, abs=1e-4)

    def measured(body: dict[str, Any]) -> list[float]:
        return [value for value in values(body["points"]) if value is not None]

    rolled_to(watch, found.start - timedelta(hours=1))
    tail = answer(watch.admin, PATHS[0], watch.mine.id, "24h")
    assert tail["rollup"] is True
    assert measured(tail) == pytest.approx([expected], abs=1e-4)
    with watch.hub.pool.connection() as connection:
        roll_up(connection, watch.now())
    assert answer(watch.admin, PATHS[0], watch.mine.id, "24h")["points"] == tail["points"]
    for range_id in ("7d", "30d", "90d"):
        assert measured(answer(watch.admin, PATHS[0], watch.mine.id, range_id)) == pytest.approx(
            [expected], abs=1e-4
        ), range_id


def test_one_saturated_device_lowers_the_total_by_its_cores_only(watch: Watch) -> None:
    """The Python path of at most three devices: a device at full CPU weighs with its cores, the step is not 0."""
    cpus(watch, watch.own, 8)
    cpus(watch, watch.shared, 24)
    found = window(watch, "1h")
    # own saturated (8 of 8 cores) -> 0; shared 6 of 24 cores, 1000 of 4000 bytes -> 0.75 x 0.75
    device_sample(watch, watch.own, found.start, 8.0, 0)
    device_sample(watch, watch.shared, found.start, 6.0, 1000)
    # step 1: both wholly busy -> 0; step 2: both wholly free -> 100
    device_sample(watch, watch.own, found.start + timedelta(seconds=300), 8.0, 4000)
    device_sample(watch, watch.shared, found.start + timedelta(seconds=300), 24.0, 0)
    device_sample(watch, watch.own, found.start + timedelta(seconds=600), 0.0, 0)
    device_sample(watch, watch.shared, found.start + timedelta(seconds=600), 0.0, 0)
    body = answer(watch.admin, PATHS[0], watch.mine.id, "1h")
    assert body["device_points"] is True
    assert values(body["points"])[0] == pytest.approx(24 * 56.25 / 32)
    assert values(body["points"])[1:3] == [0.0, 100.0]


def test_the_free_values_from_the_database_equal_the_loop_over_the_device_steps(
    watch: Watch, migrated_db: HubDatabase
) -> None:
    """Above the device lines the database computes each device's free value per step (`device_frees`): the same
    values in the same order as the loop over `device_steps`, so the same totals bit for bit - every range, raw and
    rolled up, with a device that joined within the window, one that left and came back and one without CPUs."""
    devices = [watch.own, watch.shared]
    for _ in range(3):
        added = watch.world.device()
        watch.world.join(watch.mine, added, wgs={watch.mine.default_wg: "device"})
        devices.append(added)
    _restamp(
        migrated_db,
        "UPDATE hub.membership_entry SET received_at = received_at - interval '100 days' WHERE received_at > %s",
        watch.now() - timedelta(days=1),
    )
    stamp(migrated_db, watch.mine.id, joined_seq(watch, devices[-1]), watch.now() - timedelta(days=3, minutes=7))
    # the third device left 20 days ago and came back 2 days ago (the entries of two invitations after its join)
    free = [
        int(row[0])
        for row in watch.desk.rows(
            "SELECT seq FROM hub.membership_entry WHERE org_id = %s AND seq > %s AND seq NOT IN"
            " (SELECT joined_seq FROM hub.org_member_span WHERE org_id = %s) ORDER BY seq",
            watch.mine.id,
            joined_seq(watch, devices[2]),
            watch.mine.id,
        )
    ]
    remove(watch, devices[2], free[0])
    rejoin(watch, devices[2], free[1])
    stamp(migrated_db, watch.mine.id, free[0], watch.now() - timedelta(days=20, minutes=3))
    stamp(migrated_db, watch.mine.id, free[1], watch.now() - timedelta(days=2, minutes=11))
    for count, device in zip((8, 4, 16, 2, None), devices, strict=True):
        cpus(watch, device, count)
    rolled_to(watch, watch.now())
    fill_history(watch, [("device", device.id) for device in devices], 91)
    for index in range(30):
        device_sample(watch, devices[index % 5], watch.now() - timedelta(minutes=index * 7), index * 0.37, 900 + index)
    back_fill(watch)
    back_fill_steps(watch, limit=10)
    with watch.hub.pool.connection() as connection, connection.transaction():
        for range_id in capacity.RANGES:
            found = window(watch, range_id)
            listed, _ = capacity.members(connection, UUID(watch.mine.id), found)
            assert len(listed) == 5
            plan = capacity.device_plan(found, *capacity.progress(connection), capacity.steps_progress(connection))
            steps = capacity.device_steps(connection, [device.device_id for device in listed], found, plan)
            loop: dict[int, capacity.Counted] = {}
            for order, member in enumerate(listed):
                for index, values in steps.get(member.device_id, {}).items():
                    if any(index in counted for counted in member.steps(found)):
                        share = capacity.device_free(values[0], member.cpus, *values[1:])
                        pairs, missing = loop.setdefault(index, ([], []))
                        pairs.append((member.cpus, share))
                        if share is None:
                            missing.append(order)
            frees = capacity.device_frees(connection, listed, found, plan)
            assert frees == loop, range_id
            assert len(frees) > 0
            # the device without CPUs is without a figure wherever it counts, by its order number on both paths
            assert any(missing for _, missing in frees.values()), range_id
            totals = {index: capacity.total_free(values) for index, (values, _) in frees.items()}
            assert totals == {index: capacity.total_free(values) for index, (values, _) in loop.items()}
        assert capacity.device_frees(connection, [], found, plan) == {}
    body = answer(watch.admin, PATHS[0], watch.mine.id, "90d")
    assert body["device_points"] is False
    assert sum(1 for _, value in body["points"] if value is not None) > 0


def test_the_cap_of_the_device_list_is_said(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    body = answer(watch.admin, PATHS[0], watch.mine.id, "1h")
    assert len(body["devices"]) == 2
    assert body["devices_truncated"] is False
    monkeypatch.setattr(workgroups_read, "DEVICES_MAX", 1)
    capped = answer(watch.admin, PATHS[0], watch.mine.id, "1h")
    assert capped["devices_truncated"] is True
    assert len(capped["devices"]) == 1


def test_an_org_without_devices_has_only_gaps(watch: Watch) -> None:
    lonely = watch.world.private_org()
    body = answer(lonely.founder, PATHS[0], lonely.id, "24h")
    assert body["devices"] == []
    assert set(values(body["points"])) == {None}
    assert set(values(body["available"])) == {0}
    # no step has an available device: no total is missing for a reason
    assert body["total_missing"] is None


# --- the central executor's host and the reason of a missing total ---


def host_member(watch: Watch, migrated_db: HubDatabase) -> Any:
    """A device member of `mine` for 100 days whose reported capacity names no cores, as the central executor's host
    reports it - not yet known as such (`central`)."""
    host = watch.world.device()
    watch.world.join(watch.mine, host, wgs={watch.mine.default_wg: "device"})
    _restamp(
        migrated_db,
        "UPDATE hub.membership_entry SET received_at = received_at - interval '100 days' WHERE received_at > %s",
        watch.now() - timedelta(days=1),
    )
    cpus(watch, host, None)
    return host


def central(watch: Watch, host: Any, by: str) -> None:
    """`host` becomes known as the central executor's host: by its announced feature or by a stored central
    certificate, each alone (the rule of `agent_hub.device.features.central_host_sql`)."""
    if by == "feature":
        watch.desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", [CENTRAL_HOST], host.id)
    else:
        watch.desk.execute(
            "INSERT INTO hub.central_certificate (device_id, seq, sig, created_at) VALUES (%s, 0, %s, %s)",
            host.id,
            bytes(64),
            watch.now(),
        )


RUNNER_CPUS = (8, 4, 16, 2)
"""The cores of the runner devices of the central-host scenes, in the order `org_devices` gives them."""
HISTORY_CPUS = (8, 12, 16, 24)
"""The cores of the runner devices of the scene with a history (`fill_history`), above its highest CPU average."""


def hinted(body: dict[str, Any], device_id: str) -> dict[str, str]:
    """The `name_hint` of a device of the answer's device list, as `total_missing` names it (absent while none is
    known; the scene's devices of `World.device` reported one)."""
    listed = next(device for device in body["devices"] if device["device_id"] == device_id)
    return {"name_hint": listed["name_hint"]} if "name_hint" in listed else {}


def expected_total(counts: tuple[int, ...]) -> float:
    """The total of devices that each use one core and 1000 of 4000 bytes: the core-weighted average of
    (1 - 1/cpus) x 0.75."""
    return 100 * sum(count * (1 - 1 / count) * 0.75 for count in counts) / sum(counts)


def both_paths(watch: Watch, monkeypatch: pytest.MonkeyPatch, range_id: str) -> dict[str, Any]:
    """The answer of `range_id`, after checking that the loop over the device steps (device lines for every device)
    gives the same total, available devices and `total_missing` as the database's path, and the reverse."""
    body = answer(watch.admin, PATHS[0], watch.mine.id, range_id)
    with monkeypatch.context() as patched:
        patched.setattr(capacity, "DEVICE_LINES", 0 if body["device_points"] else 10_000)
        other = answer(watch.admin, PATHS[0], watch.mine.id, range_id)
    assert other["device_points"] is not body["device_points"]
    for key in ("points", "available", "total_missing", "devices_truncated"):
        assert other[key] == body[key], (range_id, key)
    assert [device["device_id"] for device in other["devices"]] == [device["device_id"] for device in body["devices"]]
    return body


@pytest.mark.parametrize("by", ["feature", "certificate"])
@pytest.mark.parametrize("runners", [2, 3, 4])
def test_the_central_host_is_no_device_of_the_chart_raw(
    watch: Watch, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, by: str, runners: int
) -> None:
    """Range `1h`: a central host without cores that sends samples made every step null; known by its feature or by
    its certificate alone, it is in no list, counted in no step and takes no place under the device lines (three
    runner devices and the host had no lines), and the total is the core-weighted one of the runner devices - on the
    loop's path (up to 3 devices) and the database's (more) alike."""
    devices = org_devices(watch, migrated_db, runners)
    for device, count in zip(devices, RUNNER_CPUS, strict=False):
        cpus(watch, device, count)
    host = host_member(watch, migrated_db)
    found = window(watch, "1h")
    for index in range(3):
        for device in (*devices, host):
            device_sample(watch, device, found.start + timedelta(seconds=300 * index), 1.0, 1000)
    before = both_paths(watch, monkeypatch, "1h")
    assert values(before["points"])[:3] == [None] * 3
    assert values(before["available"])[:3] == [runners + 1] * 3
    assert before["total_missing"] == {
        "steps": 3,
        "all": True,
        "devices": [{"device_id": host.id, **hinted(before, host.id), "reason": "no_cores", "steps": 3}],
        "devices_total": 1,
    }
    central(watch, host, by)
    body = both_paths(watch, monkeypatch, "1h")
    runner_ids = [device["device_id"] for device in before["devices"] if device["device_id"] != host.id]
    assert [device["device_id"] for device in body["devices"]] == runner_ids
    assert len(body["devices"]) == runners
    assert body["device_points"] is (runners <= capacity.DEVICE_LINES)
    assert values(body["available"]) == [runners] * 3 + [0] * (found.points - 3)
    assert values(body["points"])[:3] == pytest.approx([expected_total(RUNNER_CPUS[:runners])] * 3)
    assert values(body["points"])[3:] == [None] * (found.points - 3)
    assert body["total_missing"] is None


def test_the_central_host_takes_no_place_under_the_cap(
    watch: Watch, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The newest device of the list is the host: under a cap of two the host would push a runner device out."""
    host = host_member(watch, migrated_db)
    central(watch, host, "feature")
    monkeypatch.setattr(workgroups_read, "DEVICES_MAX", 2)
    body = answer(watch.admin, PATHS[0], watch.mine.id, "1h")
    assert {device["device_id"] for device in body["devices"]} == {watch.own.id, watch.shared.id}
    assert body["devices_truncated"] is False


def test_a_retired_central_host_stays_out_of_the_past_steps(watch: Watch, migrated_db: HubDatabase) -> None:
    """A central host retired within the window (state `removed`, which the fleet's own read leaves out anyway) is
    still no device of the steps before its retirement."""
    cpus(watch, watch.own, 8)
    cpus(watch, watch.shared, 4)
    host = host_member(watch, migrated_db)
    found = window(watch, "1h")
    for index in range(6):
        for device in (watch.own, watch.shared, host):
            device_sample(watch, device, found.start + timedelta(seconds=300 * index), 1.0, 1000)
    central(watch, host, "feature")
    retire(watch, host, found.start + timedelta(seconds=300 * 5 + 100))
    body = answer(watch.admin, PATHS[0], watch.mine.id, "1h")
    assert host.id not in {device["device_id"] for device in body["devices"]}
    assert values(body["available"])[:6] == [2] * 6
    assert values(body["points"])[:6] == pytest.approx([expected_total((8, 4))] * 6)
    assert body["total_missing"] is None


@pytest.mark.parametrize("runners", [2, 4])
def test_past_rolled_up_steps_with_stored_rows_of_the_central_host_show_the_runner_devices(
    watch: Watch, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, runners: int
) -> None:
    """Nothing stored needs a repair: the 5-minute rollups, the two-hour rollups and the device steps keep their rows
    of the host, and once it is known as the central host every rolled-up range reads the runner devices alone - the
    total is computed per request."""
    devices = org_devices(watch, migrated_db, runners)
    # the history's CPU averages reach 7.3 cores (`fill_history`): each runner device has more, so a rolled-up step of
    # it has a figure; with fewer cores its share would be null for using more than it has
    for device, count in zip(devices, HISTORY_CPUS, strict=False):
        cpus(watch, device, count)
    host = host_member(watch, migrated_db)
    rolled_to(watch, watch.now())
    fill_history(watch, [("device", device.id) for device in (*devices, host)], 8)
    back_fill(watch)
    back_fill_steps(watch)
    for table, column in (
        ("device_capacity_step", "device_id::text"),
        ("metric_rollup_2h", "entity_id"),
        ("metric_rollup", "entity_id"),
    ):
        assert watch.desk.rows(f"SELECT count(*) > 0 FROM hub.{table} WHERE {column} = %s", host.id) == [(True,)]
    ranges = ("24h", "7d", "30d", "90d")
    for range_id in ranges:
        before = both_paths(watch, monkeypatch, range_id)
        assert before["total_missing"] is not None
        assert before["total_missing"]["all"] is True, range_id
        assert host.id in {device["device_id"] for device in before["total_missing"]["devices"]}
    central(watch, host, "certificate")
    for range_id in ranges:
        body = both_paths(watch, monkeypatch, range_id)
        assert host.id not in {device["device_id"] for device in body["devices"]}
        counted = [index for index, (_, count) in enumerate(body["available"]) if count]
        assert counted, range_id
        assert {body["available"][index][1] for index in counted} == {runners}, range_id
        missing = body["total_missing"]
        if range_id == "24h":
            # a 5-minute step of the history may hold no CPU or no memory of a runner device: it stays null, and the
            # reason names that runner device, never the host
            assert missing is not None
            assert missing["all"] is False
            assert {device["reason"] for device in missing["devices"]} == {"no_measurement"}
            assert host.id not in {device["device_id"] for device in missing["devices"]}
            assert missing["steps"] == sum(1 for index in counted if body["points"][index][1] is None)
        else:
            # every longer step averages several buckets: each has the figure of the runner devices
            assert missing is None, range_id
            assert all(body["points"][index][1] is not None for index in counted), range_id


@pytest.mark.parametrize("runners", [2, 4])
def test_total_missing_names_each_device_with_its_reason_and_steps(
    watch: Watch, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, runners: int
) -> None:
    """A runner device without cores and one without a measurement keep their steps null; `total_missing` counts those
    steps, says that some step has a total, and names each device with its reason and steps, ties in the order of the
    device list - on both paths."""
    devices = org_devices(watch, migrated_db, runners)
    coreless, unmeasured = watch.own, watch.shared
    cpus(watch, coreless, None)
    for device, count in zip(devices[1:], RUNNER_CPUS[1:], strict=False):
        cpus(watch, device, count)
    watch.desk.execute("UPDATE hub.device SET name_hint = 'Mac mini M6' WHERE id = %s", coreless.id)
    found = window(watch, "1h")
    at = [found.start + timedelta(seconds=300 * index) for index in range(found.points)]
    for index in range(4):
        for device in devices[2:]:
            device_sample(watch, device, at[index], 1.0, 1000)
    # step 0 misses the coreless device, step 1 the unmeasured one, step 3 both; step 2 has a total
    device_sample(watch, coreless, at[0], 1.0, 1000)
    device_sample(watch, unmeasured, at[0], 1.0, 1000)
    device_sample(watch, unmeasured, at[1], None, 1000)
    device_sample(watch, unmeasured, at[2], 1.0, 1000)
    device_sample(watch, coreless, at[3], 1.0, 1000)
    device_sample(watch, unmeasured, at[3], 1.0, None)
    body = both_paths(watch, monkeypatch, "1h")
    totals = values(body["points"])
    assert totals[:3] == [None, None, pytest.approx(expected_total(RUNNER_CPUS[1:runners]))]
    assert totals[3:] == [None] * (found.points - 3)
    named = {
        coreless.id: {"device_id": coreless.id, "name_hint": "Mac mini M6", "reason": "no_cores", "steps": 2},
        unmeasured.id: {"device_id": unmeasured.id, "reason": "no_measurement", "steps": 2},
    }
    assert body["total_missing"] == {
        "steps": 3,
        "all": False,
        "devices": [named[device["device_id"]] for device in body["devices"] if device["device_id"] in named],
        "devices_total": 2,
    }
    # one more step of the unmeasured device puts it first
    device_sample(watch, unmeasured, at[4], None, None)
    again = both_paths(watch, monkeypatch, "1h")["total_missing"]
    assert again is not None
    assert [device["device_id"] for device in again["devices"]] == [unmeasured.id, coreless.id]
    assert (again["steps"], again["devices"][0]["steps"]) == (4, 3)


def test_total_missing_names_at_most_ten_devices(
    watch: Watch, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Twelve devices without a figure: the ten with the most steps, most first, and all twelve counted; the loop's
    path gives the same as the database's."""
    devices = org_devices(watch, migrated_db, 12)
    found = window(watch, "1h")
    for order, device in enumerate(devices):
        # even: no cores; odd: cores, but no CPU measured; device `order` is available in the first `order + 1` steps
        cpus(watch, device, None if order % 2 == 0 else 4)
        for index in range(order + 1):
            device_sample(watch, device, found.start + timedelta(seconds=300 * index), None if order % 2 else 1.0, 1000)
    body = both_paths(watch, monkeypatch, "1h")
    assert body["device_points"] is False
    missing = body["total_missing"]
    assert missing is not None
    assert (missing["steps"], missing["all"], missing["devices_total"]) == (12, True, 12)
    assert len(missing["devices"]) == capacity.MISSING_MAX
    by_id = {device.id: order for order, device in enumerate(devices)}
    assert [by_id[device["device_id"]] for device in missing["devices"]] == list(range(11, 1, -1))
    assert [device["steps"] for device in missing["devices"]] == list(range(12, 2, -1))
    assert [device["reason"] for device in missing["devices"]] == [
        "no_measurement" if by_id[device["device_id"]] % 2 else "no_cores" for device in missing["devices"]
    ]


# --- GET /v1/monitoring/runner-usage ---


def session_sample(watch: Watch, kind: str, entity: str, at: datetime, cpu: float | None, **options: Any) -> None:
    insert_sample(watch.hub, kind, entity, at, watch.own.id, cpu_ratio=cpu, **options)


def owner(watch: Watch, session: str, user: str) -> None:
    watch.desk.execute("UPDATE hub.session SET owner_id = %s WHERE id = %s", user, session)


def test_runner_usage_from_raw_samples_per_person_and_readable_workgroup(watch: Watch) -> None:
    """Range `1h`: 15 s per raw sample; a work VM counts for its session's owner; a stopped work VM's samples, samples
    without a CPU value and samples outside the window count nothing; a hidden workgroup counts only for its
    readers."""
    found = window(watch, "1h")
    at = found.start + timedelta(minutes=5)
    default, hidden = watch.mine.default_wg, watch.hidden
    _, mine = watch.session(watch.own, default)  # the admin's
    _, members = watch.session(watch.own, default)
    owner(watch, members, watch.member.id)
    _, hidden_session = watch.session(watch.own, hidden)
    owner(watch, hidden_session, watch.member.id)
    _, unmeasured = watch.session(watch.own, default)
    _, ended = watch.session(watch.own, default, state="stopped")
    watch.desk.execute("UPDATE hub.session SET ended_at = %s WHERE id = %s", found.start - timedelta(hours=2), ended)
    _, foreign = watch.session(watch.shared, watch.other.default_wg, watch.other)
    for index in range(4):
        session_sample(watch, "session", mine, at + timedelta(seconds=15 * index), 1.0)
    session_sample(watch, "session", mine, at + timedelta(seconds=60), None)
    session_sample(watch, "session", mine, found.start - timedelta(seconds=1), 7.0)
    session_sample(watch, "session", mine, found.end, 7.0)
    for index in range(3):
        session_sample(watch, "workvm", "wvm-0a0a0a0a", at + timedelta(seconds=15 * index), 2.0, session_id=mine)
    session_sample(watch, "workvm", "wvm-0a0a0a0a", at + timedelta(seconds=45), 5.0, session_id=mine, state="stopped")
    # a work VM of a session that ended before the window still counts for that session's owner
    session_sample(watch, "workvm", "wvm-0b0b0b0b", at, 4.0, session_id=ended)
    for index in range(2):
        session_sample(watch, "session", members, at + timedelta(seconds=15 * index), 0.5)
        session_sample(watch, "session", hidden_session, at + timedelta(seconds=15 * index), 1.0)
    session_sample(watch, "session", unmeasured, at, None)
    session_sample(watch, "session", foreign, at, 3.0)
    session_sample(watch, "workvm", "wvm-0c0c0c0c", at, 3.0, session_id=foreign)

    body = answer(watch.admin, PATHS[1], watch.mine.id, "1h")

    assert (body["step"], body["rollup"], body["from"], body["to"]) == (
        300,
        False,
        found.json()["from"],
        found.json()["to"],
    )
    admin = {
        "user_id": watch.admin.id,
        "core_seconds": 60.0 + 90.0 + 60.0,
        "measured_seconds": 60 + 45 + 15,
        "session_core_seconds": 60.0,
        "workvm_core_seconds": 150.0,
        "sessions": 1,
        "workvms": 2,
        "mean_cores": pytest.approx(210.0 / 3600),
        "share": pytest.approx(210.0 / 255.0),
    }
    member = {
        "user_id": watch.member.id,
        "core_seconds": 15.0 + 30.0,
        "measured_seconds": 60,
        "session_core_seconds": 45.0,
        "workvm_core_seconds": None,
        "sessions": 2,
        "workvms": 0,
        "mean_cores": pytest.approx(45.0 / 3600),
        "share": pytest.approx(45.0 / 255.0),
    }
    assert body["people"] == [admin, member]
    assert body["total"] == {
        "people": 2,
        "core_seconds": 255.0,
        "measured_seconds": 180,
        "sessions": 3,
        "workvms": 2,
        "mean_cores": pytest.approx(255.0 / 3600),
    }
    # the member does not read the hidden workgroup: its session counts for nobody
    seen = answer(watch.member, PATHS[1], watch.mine.id, "1h")
    assert [(person["user_id"], person["core_seconds"]) for person in seen["people"]] == [
        (watch.admin.id, 210.0),
        (watch.member.id, 15.0),
    ]
    # the other org sees only its own session and work VM
    other = answer(watch.other.founder, PATHS[1], watch.other.id, "1h")
    assert [(person["user_id"], person["core_seconds"], person["workvms"]) for person in other["people"]] == [
        (watch.other.founder.id, 90.0, 1)
    ]


def test_runner_usage_from_rollups_and_folded_totals(watch: Watch) -> None:
    """Range `24h`: per rollup bucket 15 s per sample; a work VM whose raw samples were pruned after the fold is found
    by its totals and counts for the session they were folded for; one with raw samples by those."""
    found = window(watch, "24h")
    old = watch.now() - timedelta(hours=20)
    recent = watch.now() - timedelta(hours=2)
    _, mine = watch.session(watch.own, watch.mine.default_wg)
    _, members = watch.session(watch.own, watch.mine.default_wg)
    owner(watch, members, watch.member.id)
    session_sample(watch, "session", mine, old, 1.0)
    session_sample(watch, "session", mine, old + timedelta(seconds=15), 3.0)
    session_sample(watch, "workvm", "wvm-0d0d0d0d", old, 2.0, session_id=mine)
    session_sample(watch, "workvm", "wvm-0e0e0e0e", recent, 1.0, session_id=members)
    # before the window: neither its rollup nor its totals count
    session_sample(watch, "session", members, found.start - timedelta(hours=1), 9.0)
    with watch.hub.pool.connection() as connection:
        roll_up(connection, watch.now())
        pruned = connection.execute(
            "SELECT count(*) FROM hub.metric_sample WHERE entity_id = 'wvm-0d0d0d0d'"
        ).fetchone()
    assert pruned == (0,)

    body = answer(watch.member, PATHS[1], watch.mine.id, "24h")

    assert (body["step"], body["rollup"]) == (300, True)
    # the admin's session: one bucket of 2 samples at 2.0 cores on average -> 2.0 x 30 s; its work VM 2.0 x 15 s
    assert body["people"] == [
        {
            "user_id": watch.admin.id,
            "core_seconds": 90.0,
            "measured_seconds": 45,
            "session_core_seconds": 60.0,
            "workvm_core_seconds": 30.0,
            "sessions": 1,
            "workvms": 1,
            "mean_cores": pytest.approx(90.0 / 86_400),
            "share": pytest.approx(90.0 / 105.0),
        },
        {
            "user_id": watch.member.id,
            "core_seconds": 15.0,
            "measured_seconds": 15,
            "session_core_seconds": None,
            "workvm_core_seconds": 15.0,
            "sessions": 0,
            "workvms": 1,
            "mean_cores": pytest.approx(15.0 / 86_400),
            "share": pytest.approx(15.0 / 105.0),
        },
    ]


def test_a_session_counts_no_part_that_starts_after_its_end_and_grace(watch: Watch) -> None:
    """Range `24h` with the rollup pass 10 minutes back: the 5-minute rollups before, the raw samples after. A session
    that ended more than `SESSION_GRACE` before the raw part is not read there (a sample stamped that late counts
    nothing); one that ended within the grace is."""
    now = watch.now()
    rolled = bucket_start(now) - timedelta(minutes=10)
    _, late = watch.session(watch.own, watch.mine.default_wg)
    _, gone = watch.session(watch.own, watch.mine.default_wg)
    ended = {late: rolled - timedelta(seconds=capacity.SESSION_GRACE - 60), gone: rolled - timedelta(minutes=20)}
    with watch.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.metric_rollup_cursor SET received_through = %s WHERE id = 1", (rolled,))
        for session, end in ended.items():
            connection.execute(
                "UPDATE hub.session SET created_at = %s, ended_at = %s WHERE id = %s",
                (now - timedelta(hours=2), end, session),
            )
            # a 5-minute rollup before the session's end: 2 samples at 1.0 core -> 30 core-seconds
            connection.execute(
                "INSERT INTO hub.metric_rollup (entity_kind, entity_id, ts, device_id, samples, cpu_ratio_avg,"
                " reachable, state) VALUES ('session', %s, %s, %s, 2, 1.0, true, 'working')",
                (session, rolled - timedelta(minutes=30), watch.own.id),
            )
    for session in ended:
        session_sample(watch, "session", session, rolled + timedelta(minutes=1), 2.0)
    body = answer(watch.admin, PATHS[1], watch.mine.id, "24h")
    assert (body["total"]["sessions"], body["total"]["core_seconds"], body["total"]["measured_seconds"]) == (
        2,
        30.0 + 30.0 + 30.0,
        30 + 30 + 15,
    )


def test_runner_usage_with_nothing_measured(watch: Watch) -> None:
    body = answer(watch.member, PATHS[1], watch.mine.id, "90d")
    assert (body["people"], body["total"]) == (
        [],
        {"people": 0, "core_seconds": None, "measured_seconds": 0, "sessions": 0, "workvms": 0, "mean_cores": None},
    )


# --- the two-hour rollups give exactly what the 5-minute rollups give ---


def fill_history(watch: Watch, entities: list[tuple[str, str]], days: int) -> None:
    """5-minute rollups every 5 minutes for `days` days up to the hub clock, with uneven values: CPU averages that are
    no round numbers, sample counts from 1 to 25 (above 20 the bucket covers only 300 s) and some gaps.

    The test's own seed runs in the test's call between steps of the hub, so it cannot move into a fixture: it writes
    one day of buckets per statement (`FILL_BUCKETS`), each far below the statement budget, where one statement of
    91 days took over 100 ms (`tests/platform/hub/statement_budget.py`). The rows are the same."""
    now = watch.now()
    total = days * 288
    with watch.hub.pool.connection() as connection, connection.transaction():
        for index, (kind, entity) in enumerate(entities):
            for first in range(1, total + 1, FILL_BUCKETS):
                connection.execute(
                    "INSERT INTO hub.metric_rollup (entity_kind, entity_id, ts, device_id, samples, cpu_ratio_avg,"
                    " mem_used_bytes_avg, mem_limit_bytes_avg, reachable, state)"
                    " SELECT %s, %s, to_timestamp(floor(extract(epoch FROM %s::timestamptz) / 300) * 300 - g * 300),"
                    " %s, 1 + (g + %s) %% 25,"
                    " CASE WHEN g %% 11 = 3 THEN NULL ELSE ((g * 0.137 + %s::numeric) %% 7.3)::real END,"
                    " CASE WHEN g %% 13 = 5 THEN NULL ELSE 1000 + (g %% 97) * 13 END, 4000 + g %% 5, true, 'running'"
                    " FROM generate_series(%s::int, %s::int) g",
                    (
                        kind,
                        entity,
                        now,
                        watch.own.id,
                        index,
                        index * 0.29,
                        first,
                        min(first + FILL_BUCKETS - 1, total),
                    ),
                )


FILL_BUCKETS = 288
"""The 5-minute buckets `fill_history` writes per statement: one day (a statement of one week took 139.7 ms once in a
test VM, in the seed of 51 devices of `test_capacity_timing.py`)."""


def rolled_to(watch: Watch, moment: datetime) -> None:
    """The rollup pass reached the bucket holding `moment`."""
    watch.desk.execute("UPDATE hub.metric_rollup_cursor SET received_through = %s WHERE id = 1", moment)


def back_fill(watch: Watch) -> int:
    """Run the back-fill until it is done; its steps."""
    steps = 0
    with watch.hub.pool.connection() as connection:
        while capacity.progress(connection)[1] != NEVER:
            with connection.transaction():
                backfill_coarse(connection, watch.now())
            steps += 1
    return steps


def back_fill_steps(watch: Watch, limit: int | None = None) -> int:
    """Run the back-fill of the device steps until it is done (or `limit` steps); its steps."""
    steps = 0
    with watch.hub.pool.connection() as connection:
        while capacity.steps_progress(connection) != NEVER and (limit is None or steps < limit):
            with connection.transaction():
                backfill_steps(connection, watch.now())
            steps += 1
    return steps


def test_the_device_steps_give_exactly_the_figures_of_the_5_minute_rollups(watch: Watch) -> None:
    """`24h`, `7d`, `30d` and `90d` from `device_capacity_step` - complete, and partly back-filled with the rest from
    the 5-minute and two-hour rollups - equal the same ranges computed from the 5-minute rollups."""
    cpus(watch, watch.own, 8)
    cpus(watch, watch.shared, 4)
    rolled_to(watch, watch.now())
    fill_history(watch, [("device", watch.own.id), ("device", watch.shared.id)], 91)
    ranges = ("24h", "7d", "30d", "90d")
    fine = {name: answer(watch.admin, PATHS[0], watch.mine.id, name) for name in ranges}
    back_fill(watch)
    assert back_fill_steps(watch, limit=3) == 3
    with watch.hub.pool.connection() as connection:
        partial = capacity.device_plan(
            window(watch, "90d"), *capacity.progress(connection), capacity.steps_progress(connection)
        )
    assert partial.steps is not None
    assert partial.coarse is not None
    assert {name: answer(watch.admin, PATHS[0], watch.mine.id, name) for name in ranges} == fine
    assert back_fill_steps(watch) >= 40
    seven = window(watch, "7d")
    with watch.hub.pool.connection() as connection:
        whole = capacity.device_plan(seven, *capacity.progress(connection), capacity.steps_progress(connection))
    edge = bucket_start(watch.now())
    step_start = seven.start + timedelta(seconds=(edge - seven.start).total_seconds() // 1800 * 1800)
    assert whole == capacity.Plan(
        None, ((step_start, edge),) if step_start < edge else (), None, (seven.start, step_start), (edge, seven.end)
    )
    assert {name: answer(watch.admin, PATHS[0], watch.mine.id, name) for name in ranges} == fine
    assert sum(1 for _, value in fine["7d"]["points"] if value is not None) > 150


def test_the_steps_after_the_rollup_pass_are_read_from_the_raw_samples(watch: Watch) -> None:
    """The newest steps of `24h` and longer, after the bucket the rollup pass reached, come from the raw samples - and
    give exactly what the same steps give once the pass rolled them up into the 5-minute rollups, the two-hour rollups
    and the device steps, and when the pass reached only a part of them."""
    cpus(watch, watch.own, 8)
    cpus(watch, watch.shared, 4)
    now = watch.now()
    start = bucket_start(now) - timedelta(minutes=40)
    for index in range(int((now - start).total_seconds() // 20)):
        at = start + timedelta(seconds=20 * index)
        device_sample(watch, watch.own, at, (index * 0.731) % 7.9, 1000 + (index * 37) % 2900)
        if index % 3:
            device_sample(watch, watch.shared, at, (index * 0.173) % 3.7, 500 + (index * 53) % 3100)
    rolled_to(watch, start)
    ranges = ("24h", "7d", "30d", "90d")
    raw = {name: answer(watch.admin, PATHS[0], watch.mine.id, name) for name in ranges}
    with watch.hub.pool.connection() as connection:
        plan = capacity.device_plan(window(watch, "24h"), *capacity.progress(connection))
    assert plan.tail == (start, window(watch, "24h").end)
    for name in ranges:
        newest = [index for index, (_, count) in enumerate(raw[name]["available"]) if count]
        assert newest, name
        assert all(raw[name]["points"][index][1] is not None for index in newest), name
    with watch.hub.pool.connection() as connection:
        roll_up(connection, now)
    back_fill(watch)
    back_fill_steps(watch)
    assert {name: answer(watch.admin, PATHS[0], watch.mine.id, name) for name in ranges} == raw
    # the pass reached only a part: the device steps up to the step holding its bucket, the 5-minute rollups to it
    rolled_to(watch, start + timedelta(minutes=25))
    with watch.hub.pool.connection() as connection:
        split = capacity.device_plan(
            window(watch, "7d"), *capacity.progress(connection), capacity.steps_progress(connection)
        )
    assert split.steps is not None
    assert split.tail == (start + timedelta(minutes=25), window(watch, "7d").end)
    # `90d`: the step holding the edge from its whole two-hour buckets, the 5-minute rollups only after them
    edge = start + timedelta(minutes=25)
    ninety = window(watch, "90d")
    whole = ninety.start + timedelta(seconds=(edge - ninety.start).total_seconds() // 21600 * 21600)
    with watch.hub.pool.connection() as connection:
        long = capacity.device_plan(ninety, *capacity.progress(connection), capacity.steps_progress(connection))
    assert long == capacity.Plan(
        (whole, coarse_start(edge)), ((coarse_start(edge), edge),), None, (ninety.start, whole), (edge, ninety.end)
    )
    assert long.coarse is not None
    assert long.coarse[0] < long.coarse[1]
    assert {name: answer(watch.admin, PATHS[0], watch.mine.id, name) for name in ranges} == raw


def test_the_two_hour_rollups_give_exactly_the_figures_of_the_5_minute_rollups(watch: Watch) -> None:
    cpus(watch, watch.own, 8)
    cpus(watch, watch.shared, 4)
    _, session = watch.session(watch.own, watch.mine.default_wg)
    watch.desk.execute(
        "UPDATE hub.session SET created_at = %s WHERE id = %s", watch.now() - timedelta(days=91), session
    )
    now = watch.now()
    with watch.hub.pool.connection() as connection, connection.transaction():
        # the work VM's totals were folded for the session (its raw samples are pruned)
        connection.execute(
            "INSERT INTO hub.metric_total (entity_kind, entity_id, session_id, task_id, samples, measured_seconds,"
            " cpu_seconds, mem_seconds, first_at, last_at) SELECT 'workvm', 'wvm-0f0f0f0f', id, task_id, 1, 15, 15, 15,"
            " %s, %s FROM hub.session WHERE id = %s",
            (now - timedelta(days=90), now, session),
        )
        # the rollup pass reached the bucket before the clock's
        connection.execute("UPDATE hub.metric_rollup_cursor SET received_through = %s WHERE id = 1", (now,))
    fill_history(
        watch,
        [("device", watch.own.id), ("device", watch.shared.id), ("session", session), ("workvm", "wvm-0f0f0f0f")],
        91,
    )
    ranges = (
        ("capacity", "30d"),
        ("capacity", "90d"),
        *(("runner-usage", name) for name in ("24h", "7d", "30d", "90d")),
    )
    fine = {key: answer(watch.admin, f"/v1/monitoring/{key[0]}", watch.mine.id, key[1]) for key in ranges}
    assert back_fill(watch) >= 45
    with watch.hub.pool.connection() as connection:
        assert capacity.device_plan(window(watch, "90d"), *capacity.progress(connection)).coarse is not None
    coarse = {key: answer(watch.admin, f"/v1/monitoring/{key[0]}", watch.mine.id, key[1]) for key in ranges}
    assert coarse == fine
    # the figures are there: steps with a value, and both kinds of the runner usage
    assert sum(1 for _, value in fine[("capacity", "90d")]["points"] if value is not None) > 200
    assert [(person["sessions"], person["workvms"]) for person in fine[("runner-usage", "90d")]["people"]] == [(1, 1)]


def test_a_step_read_as_one_row_equals_the_same_step_summed_from_parts(watch: Watch) -> None:
    """Where one source holds the window in buckets of the step (`24h` from the 5-minute rollups, `30d` from the
    two-hour rollups), every row is read as its step without a grouping; split into two parts, the same window is
    grouped - both give exactly the same figures."""
    fill_history(watch, [("device", watch.own.id), ("device", watch.shared.id)], 31)
    back_fill(watch)
    ids = [watch.own.id, watch.shared.id]
    with watch.hub.pool.connection() as connection, connection.transaction():
        for range_id, source in (("24h", "fine"), ("30d", "coarse")):
            found = window(watch, range_id)
            whole = capacity.Plan((found.start, found.end), (), None)
            middle = found.start + timedelta(seconds=found.step * 7)
            split = capacity.Plan((found.start, middle), ((middle, found.end),), None)
            if source == "fine":
                whole = capacity.Plan(None, ((found.start, found.end),), None)
                split = capacity.Plan(None, ((found.start, middle), (middle, found.end)), None)
            one = capacity.device_steps(connection, ids, found, whole)
            parts = capacity.device_steps(connection, ids, found, split)
            assert one == parts
            assert sum(len(steps) for steps in one.values()) > found.points


# --- errors, rights and the switch ---


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize(
    ("params", "pointer"),
    [
        ({"range": "1h"}, "/org"),
        ({"org": "not-a-uuid", "range": "1h"}, "/org"),
        ({"org": "01930014-0000-7000-8000-00000000001A", "range": "1h"}, "/org"),
        ({"org": "ORG"}, "/org"),
        ({"org": "MINE"}, "/range"),
        ({"org": "MINE", "range": "6h"}, "/range"),
        ({"org": "MINE", "range": ""}, "/range"),
    ],
)
def test_a_malformed_query_is_refused_before_the_membership(
    watch: Watch, path: str, params: dict[str, str], pointer: str
) -> None:
    sent = {key: watch.mine.id if value == "MINE" else value for key, value in params.items()}
    for actor in (watch.member, watch.other.founder):
        response = actor.browser.get(path, params=sent, extensions={"contract": False})
        assert (response.status_code, response.json()) == (
            400,
            {"error": "request_invalid", "detail": {"pointers": [pointer]}},
        )


@pytest.mark.parametrize("path", PATHS)
def test_an_org_the_caller_is_no_member_of_is_not_found(watch: Watch, path: str) -> None:
    for org in (watch.mine.id, "01930014-0000-7000-8000-0000000000ff"):
        response = get(watch.other.founder, path, org=org, range="1h")
        assert (response.status_code, response.json()) == (404, {"error": "not_found"})


@pytest.mark.parametrize("path", PATHS)
def test_every_read_is_logged(watch: Watch, path: str) -> None:
    answer(watch.member, path, watch.mine.id, "1h")
    action = "read." + path.removeprefix("/v1/").replace("/", ".").replace("-", "_")
    with watch.hub.pool.connection() as connection:
        found = connection.execute("SELECT count(*) FROM hub.audit WHERE action = %s", (action,)).fetchone()
    assert found == (1,)


@switched_off
def test_both_routes_do_not_exist_while_the_switch_is_off(watch: Watch) -> None:
    for path in PATHS:
        response = get(watch.member, path, org=watch.mine.id, range="1h")
        assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    assert watch.hub.anon.get("/v1/config").json()["features"]["device_capacity_charts"] is False
