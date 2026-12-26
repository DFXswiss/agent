"""U-HUB-scheduler (KONZEPT E-89, ADR-1299): a device whose running runner is below the minimum runner version the hub
release expects gets no work from the hub (`agent_hub.device.runner_version`, point 1a of `agent_hub.scheduler.core`).

The owner's rule of 2026-12-15: „wenn eine Maschine nicht die erwartete Mindestversion lokal am Laufen hat, dann darf
der Hub dieser Maschine keine Aufträge geben.“ Below, at and above the minimum; an unknown version (a runner older than
the rule) is below it; the placement skips such a device while a compliant one has room; without a compliant device the
work waits visibly (`device_outdated`) and is never placed on the old device; a waiting session goes to a compliant
device once there is one; the device list shows the comparison."""

from __future__ import annotations

import itertools
from dataclasses import replace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.central import relay
from agent_hub.central import store as central
from agent_hub.device import runner_version
from agent_hub.models import dfx
from agent_hub.operations import placement
from agent_hub.scheduler import load, reschedule
from agent_hub.scheduler.core import CATEGORIES, DEVICE_OUTDATED, Candidate, NoPlacement, Placement, choose, judge
from agent_hub.stream import presence
from agent_runner.sync import ws as runner_ws
from tests.platform.hub.conftest import CURRENT_RUNNER_VERSION
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.fleet_beat import built
from tests.platform.hub.orgs.support import World
from tests.platform.hub.placement.test_placement import grant_operator
from tests.platform.hub.scheduler.test_core import NOW, A, B, C, dev
from tests.platform.hub.tasks.support import Desk

# --- the version and its comparison ---


def test_the_hub_never_expects_more_than_the_runner_of_its_own_release() -> None:
    """The minimum of the hub is at most the version the runner of the same release names, so a hub never expects a
    runner that its own release does not ship; it may be lower, because it rises for VM operation only
    (`runner_version.RAISES`, `tests/platform/hub/device/test_runner_minimum_vm_only.py`)."""
    assert runner_version.MINIMUM <= runner_ws.RUNNER_VERSION
    assert runner_ws.VERSION_HEADER.lower() == runner_version.HEADER


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1", 1),
        ("42", 42),
        ("2147483647", 2**31 - 1),
        ("2147483648", None),
        ("0", None),
        ("01", None),
        ("-1", None),
        ("+1", None),
        (" 1", None),
        ("1.0", None),
        ("", None),
        ("v1", None),
        (None, None),
    ],
)
def test_the_header_names_a_whole_number_or_nothing(value: str | None, expected: int | None) -> None:
    """A value out of form counts as no version: a runner from before the rule."""
    assert runner_version.parse(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [("0a" * 20, "0a" * 20), ("0A" * 20, None), ("0a" * 19, None), ("0a" * 21, None), ("", None), (None, None)],
)
def test_the_commit_header_names_a_full_commit_or_nothing(value: str | None, expected: str | None) -> None:
    """ADR-075 addendum 12: the runner's header is the one the hub reads; a value out of form counts as none."""
    assert runner_ws.COMMIT_HEADER.lower() == runner_version.COMMIT_HEADER
    assert runner_version.parse_commit(value) == expected


def test_below_at_and_above_the_minimum(monkeypatch: pytest.MonkeyPatch) -> None:
    """Versions compare as numbers; an unknown version is below every minimum."""
    monkeypatch.setattr(runner_version, "MINIMUM", 5)
    assert [runner_version.below(found) for found in (None, 1, 4, 5, 6, 50)] == [True, True, True, False, False, False]
    assert runner_version.state_json(4) == {"state": "below_minimum_version", "running": 4, "expected": 5}
    assert runner_version.state_json(5) == {"state": "ok", "running": 5, "expected": 5}
    assert runner_version.state_json(6) == {"state": "ok", "running": 6, "expected": 5}
    assert runner_version.state_json(None) == {"state": "below_minimum_version", "running": None, "expected": 5}
    assert runner_version.meets_sql("d") == "COALESCE(d.runner_version >= 5, false)"


# --- the scheduler's judgment (point 1a) ---


def old(device_id: str, **options: Any) -> Candidate:
    """A candidate whose running runner is below the minimum runner version."""
    return replace(dev(device_id, **options), below_minimum=True)


def test_a_device_below_the_minimum_is_no_candidate_while_a_compliant_one_has_room() -> None:
    """However low its score, the old device is skipped and the placement log names it; offline comes first."""
    decision = choose([old(A, load=1), dev(B, load=90)], now=NOW)
    assert isinstance(decision, Placement)
    assert decision.device_id == B
    assert decision.detail.endswith(f"not_eligible={A}:below_minimum_version")
    found = judge([old(A), old(B, online=False), old(C, keys=False)], NOW)
    assert found.eligible == ()
    assert [(item.device_id, reason) for item, reason in found.not_eligible] == [
        (A, "below_minimum_version"),
        (B, "offline"),
        (C, "below_minimum_version"),
    ]


def test_a_chosen_device_below_the_minimum_is_left_for_a_compliant_one() -> None:
    """A chosen device is a preference (rule E-78 point 6): an old one is left and the log names why."""
    decision = choose([old(A, load=1), dev(B, load=60)], now=NOW, preferred=A)
    assert isinstance(decision, Placement)
    assert decision.device_id == B
    assert f"preferred={A}:below_minimum_version" in decision.detail


WAITING: list[tuple[str, list[Candidate], str]] = [
    ("the only device is below the minimum", [old(A)], DEVICE_OUTDATED),
    ("every online device is below it", [old(A), old(B)], DEVICE_OUTDATED),
    ("the compliant device is offline", [old(A), dev(B, online=False)], DEVICE_OUTDATED),
    ("the old device is offline too", [old(A, online=False), dev(B, online=False)], "device_offline"),
    # a compliant online device decides the reason; an old one counts for no other reason
    ("the compliant device is full", [old(A), dev(B, host_free=0)], "capacity_exhausted"),
    ("the compliant device has no fresh score", [old(A), dev(B, load=None)], "load_unknown"),
]


@pytest.mark.parametrize(("name", "candidates", "reason"), WAITING, ids=[row[0] for row in WAITING])
def test_without_a_compliant_device_the_work_waits_visibly(name: str, candidates: list[Candidate], reason: str) -> None:
    """Never a last resort on the old device: the task waits with a reason of the situation view."""
    decision = choose(candidates, now=NOW)
    assert decision == NoPlacement(reason), name
    assert {choose(list(order), now=NOW) for order in itertools.permutations(candidates)} == {decision}
    assert CATEGORIES[reason] in ("waiting_for_device", "waiting_for_capacity")


# --- the hub: what a runner reports, the candidates, waiting work and the device list ---


def _version(desk: Desk, device: str) -> int | None:
    found = desk.rows("SELECT runner_version FROM hub.device WHERE id = %s", device)[0][0]
    return None if found is None else int(found)


def _set(desk: Desk, device: str, version: int | None) -> None:
    desk.execute("UPDATE hub.device SET runner_version = %s WHERE id = %s", version, device)


def test_every_connection_records_the_version_its_runner_named(world: World) -> None:
    """The column always holds the runner that runs now: a runner of another release replaces it, one that names no
    version makes it unknown again; a caller that is no connection of a runner leaves it."""
    desk = Desk(org_device_scene(world))
    device = UUID(desk.scene.device.id)
    window = desk.hub.config.device_online_seconds
    with desk.hub.pool.connection() as connection, connection.transaction():
        presence.connect(connection, device, "a", desk.hub.clock(), window, runner=runner_version.Reported(7))
    assert _version(desk, str(device)) == 7
    with desk.hub.pool.connection() as connection, connection.transaction():
        presence.connect(connection, device, "a", desk.hub.clock(), window)
    assert _version(desk, str(device)) == 7
    with desk.hub.pool.connection() as connection, connection.transaction():
        presence.connect(connection, device, "a", desk.hub.clock(), window, runner=runner_version.Reported(None))
    assert _version(desk, str(device)) is None
    # the presence row says whether this connection's version was judged (also for a runner that named none)
    reported = "SELECT runner_reported FROM hub.device_presence WHERE device_id = %s"
    assert desk.rows(reported, str(device)) == [(True,)]
    with desk.hub.pool.connection() as connection, connection.transaction():
        presence.connect(connection, device, "a", desk.hub.clock(), window)
    assert desk.rows(reported, str(device)) == [(False,)]


def test_every_connection_records_the_release_commit_its_runner_named(world: World) -> None:
    """ADR-075 addendum 12: the column holds the release of the runner connected now, so a runner that names none
    clears it; a caller that is no connection of a runner leaves it."""
    desk = Desk(org_device_scene(world))
    device = UUID(desk.scene.device.id)
    window = desk.hub.config.device_online_seconds
    commit = "0123456789abcdef0123456789abcdef01234567"
    steps: tuple[tuple[dict[str, Any], str | None], ...] = (
        ({"runner": runner_version.Reported(7, commit)}, commit),
        ({}, commit),
        ({"runner": runner_version.Reported(7)}, None),
    )
    for options, expected in steps:
        with desk.hub.pool.connection() as connection, connection.transaction():
            presence.connect(connection, device, "a", desk.hub.clock(), window, **options)
        assert desk.rows("SELECT runner_commit FROM hub.device WHERE id = %s", str(device)) == [(expected,)]


def test_the_placement_skips_an_old_device_and_waiting_work_moves_to_a_compliant_one(world: World) -> None:
    """With the old device the one the order would take (the smaller ID), the session goes to the compliant one; with
    both old the next session waits `device_outdated` without a device; once a runner meets the minimum, the
    rescheduling places it there."""
    desk = Desk(org_device_scene(world))
    devices = sorted([desk.scene.device, desk.scene.other_device], key=lambda actor: actor.id)
    first, second = devices
    for device in devices:
        desk.online(device)
    _set(desk, first.id, None)
    with desk.hub.pool.connection() as connection:
        found = load.candidates(connection, desk.wg, desk.hub.clock(), desk.hub.config.device_online_seconds)
    assert {item.device_id: item.below_minimum for item in found} == {first.id: True, second.id: False}
    _task, session = desk.started()
    assert desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", session) == [(second.id,)]
    _set(desk, second.id, None)
    task, waiting = desk.started()
    assert desk.task(task)["state_reason"] == DEVICE_OUTDATED
    assert desk.rows("SELECT device_id FROM hub.session WHERE id = %s", waiting) == [(None,)]
    assert reschedule.reschedule(desk.hub.app.state.hub, [UUID(desk.wg)]) == 0
    _set(desk, second.id, runner_version.MINIMUM)
    assert reschedule.reschedule(desk.hub.app.state.hub, [UUID(desk.wg)]) == 1
    assert desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", waiting) == [(second.id,)]


def test_no_child_starts_on_a_parent_device_below_the_minimum(world: World) -> None:
    """The child placement reads the same rule (`agent_hub.operations.placement.below_minimum`)."""
    desk = Desk(org_device_scene(world))
    device = desk.scene.device.id
    with desk.hub.pool.connection() as connection:
        assert not placement.below_minimum(connection, UUID(device))
    _set(desk, device, None)
    with desk.hub.pool.connection() as connection:
        assert placement.below_minimum(connection, UUID(device))


def test_a_central_executor_below_the_minimum_is_handed_no_operation(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`central.store.candidates`, the executors the route of a pre-check names and the registration of a hand-over
    takes (`route_operation`): an operation that needs a credential goes to the online executor that serves the
    workgroup; one whose runner is below the minimum is none, and the session's own device executes it (None)."""
    desk = Desk(org_device_scene(world))
    device, executor = desk.scene.device, desk.scene.other_device
    desk.execute(
        "UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = ANY(%s::uuid[])", [device.id, executor.id]
    )
    desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", [central.HANDOVER], device.id)
    monkeypatch.setattr(central, "serving", lambda _connection, _root, _function: [UUID(executor.id)])
    monkeypatch.setattr(central, "online", lambda _connection, devices, **_options: list(devices))

    def routed() -> UUID | None:
        with desk.hub.pool.connection() as connection:
            found = central.candidates(
                connection,
                device=UUID(device.id),
                wg_id=UUID(desk.wg),
                root_key=desk.hub.config.platform_root_key,
                now=desk.hub.clock(),
                online_seconds=desk.hub.config.device_online_seconds,
            )
        return found[0] if found else None

    assert routed() == UUID(executor.id)
    _set(desk, executor.id, None)
    assert routed() is None
    _set(desk, executor.id, runner_version.MINIMUM)
    assert routed() == UUID(executor.id)


def test_every_central_function_leaves_an_executor_below_the_minimum(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The shared checks of the central executors (`central.store.serving` and `online`, both through `current`), so
    the request takers, the relay and the secrets follow it, and the DFX key issuer (`models.dfx.issuer`): an executor
    whose runner is below the minimum serves none of them. (The device reader of the repository overview,
    `repos.store.reader_of`, is removed, ADR-1137 section 9.)"""
    desk = Desk(org_device_scene(world))
    executor = desk.scene.device
    desk.online(executor)
    desk.execute(
        "UPDATE hub.device SET kind = 'platform', owner_org = NULL, features = %s WHERE id = %s",
        [central.FEATURES[central.REQUESTS], relay.FEATURE],
        executor.id,
    )
    desk.execute("INSERT INTO hub.dfx_issuer (device_id, announced_at) VALUES (%s, %s)", executor.id, desk.hub.clock())
    monkeypatch.setattr(central, "executors", lambda _connection, _root: [UUID(executor.id)])
    monkeypatch.setattr(central, "is_executor", lambda _connection, _device, _root: True)
    # the relay reads the executors with their facts (`central.executor_facts`): a certificate, its check stood in for
    desk.execute(
        "INSERT INTO hub.central_certificate (device_id, seq, sig, created_at) VALUES (%s, 1, %s, %s)",
        executor.id,
        bytes(64),
        desk.hub.clock(),
    )
    monkeypatch.setattr(central, "certified_seqs", lambda _connection, _devices, _root: {UUID(executor.id): 1})
    root, now, window = desk.hub.config.platform_root_key, desk.hub.clock(), desk.hub.config.device_online_seconds

    def served() -> tuple[object, ...]:
        with desk.hub.pool.connection() as connection:
            return (
                central.serving(connection, root, central.REQUESTS),
                central.online(connection, [UUID(executor.id)], now=now, online_seconds=window),
                relay.serves(connection, UUID(executor.id), root, relay.Online(now, window)),
                dfx.issuer(connection, now, window),
            )

    device = UUID(executor.id)
    assert served() == ([device], [device], True, device)
    _set(desk, executor.id, None)
    assert served() == ([], [], False, None)


def test_the_platform_overview_shows_the_runner_version(world: World, fleet: Fleet) -> None:
    """`GET /v1/platform/fleet` names the running and the expected runner version of every device."""
    desk = Desk(org_device_scene(world))
    grant_operator(desk, fleet, desk.scene.writer)
    _set(desk, desk.scene.other_device.id, None)
    built(desk.scene.writer.browser)
    answer = desk.scene.writer.browser.get("/v1/platform/fleet")
    assert answer.status_code == 200, answer.text
    shown = {row["device_id"]: row["runner_version"] for row in answer.json()["devices"]}
    current = runner_version.MINIMUM
    # the scene's device runs the runner of this release (`CURRENT_RUNNER_VERSION`, at least the gate work's minimum)
    assert shown[desk.scene.device.id] == {"state": "ok", "running": CURRENT_RUNNER_VERSION, "expected": current}
    assert shown[desk.scene.other_device.id] == {
        "state": "below_minimum_version",
        "running": None,
        "expected": current,
    }


def test_the_device_list_shows_below_minimum_version_with_both_versions(world: World) -> None:
    """`GET /v1/orgs/{org}/devices` names the running and the expected runner version of every device."""
    desk = Desk(org_device_scene(world))
    _set(desk, desk.scene.other_device.id, None)
    answer = desk.scene.writer.browser.get(f"/v1/orgs/{desk.org}/devices")
    assert answer.status_code == 200, answer.text
    shown = {row["device_id"]: row["runner_version"] for row in answer.json()["devices"]}
    current = runner_version.MINIMUM
    # the scene's device runs the runner of this release (`CURRENT_RUNNER_VERSION`, at least the gate work's minimum)
    assert shown[desk.scene.device.id] == {"state": "ok", "running": CURRENT_RUNNER_VERSION, "expected": current}
    assert shown[desk.scene.other_device.id] == {
        "state": "below_minimum_version",
        "running": None,
        "expected": runner_version.MINIMUM,
    }
