"""U-HUB-scheduler (reach), #2397: the placement judges a session of an admin's private organization by the one rule of
ADR-1907, as its access decision does (`agent_hub.scheduler.reach.subscriptions`,
`agent_hub.subscriptions.shared.admin_orgs_by_device`), for both agent programs alike.

The production incident on main 1d4513e: a new task of an admin's private organization, whose owner holds no own
subscription, was placed on a device of the private organization only, and its decision there rightly found none of
the admin organization's subscriptions (`shared.ON_DEVICE`): `combination_unavailable`, detail `credential`. The scene:
the scene's organization is the writer's private organization (private, the writer its only active user member), the
writer is an active admin of another organization X that releases a further subscription of the writer; `other_device`
acts in X with an assigned workgroup and admits such orders (`model.admin_private`), `device` acts only in the private
organization. `device` has the lower score, so without the rule it would be chosen."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import psycopg
import pytest

from agent_hub.device.features import ADMIN_PRIVATE, PROGRAM_PERSONAL, PROGRAM_RECORDS
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, FEATURES, Switches
from agent_hub.scheduler import load, reach, settings
from agent_hub.scheduler.core import NO_SUBSCRIPTION, Placement
from agent_hub.subscriptions import shared
from tests.platform.hub.device.support import org_device_scene
from tests.platform.hub.orgs.support import World, new_id
from tests.platform.hub.scheduler.test_core import NOW, A, B, dev
from tests.platform.hub.scheduler.test_reach import (
    FIRST,
    SECOND,
    features,
    holds_key,
    own_record,
    program_record,
    refuse,
    released,
)
from tests.platform.hub.scheduler.test_reach_pool import granting, pooled
from tests.platform.hub.tasks.support import Desk

pytestmark = pytest.mark.usefixtures("unsigned_records")
"""The records of these tests are inserted by SQL, without a signature."""

WITHOUT = Switches("local", frozenset(FEATURES) - {ADMIN_PRIVATE_ACCESSES})
"""The switches with `admin_private_accesses` off."""
JUDGED = pytest.mark.parametrize("walk", [FIRST, SECOND], ids=["first-program", "second-program"], indirect=True)
"""The walk of a subscription of each agent program, walked by every session of the test (`walk`)."""
FAILS = "SELECT 1 / 0, %s::text"
"""A statement with the workgroup as its one parameter that fails when it is made: a statement of `load` replaced by it
shows whether the placement makes it."""


@pytest.fixture
def scene(world: World) -> Iterator[Desk]:
    """The module docstring's scene, with the hub's configuration bound as the routes bind it (the switch on)."""
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device)
    desk.online(desk.scene.other_device)
    as_private(desk)
    settings.bind(desk.hub.config)
    yield desk
    settings.unbind()


def as_private(desk: Desk) -> None:
    """The scene's organization becomes the writer's private one: private, the writer its only active user member."""
    desk.execute("UPDATE hub.org SET private = true WHERE id = %s", desk.org)
    desk.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND kind = 'user'"
        " AND principal_id <> %s AND removed_seq IS NULL",
        desk.org,
        desk.scene.writer.id,
    )


def admin_org(desk: Desk, acting: str | None = None) -> str:
    """X: an organization the writer is an active admin of, in which `other_device` (or `acting`) acts (a device
    member, assigned to its workgroup) and admits such orders. X's ID."""
    org, wg, now = new_id(), new_id(), desk.hub.clock()
    writer, device = desk.scene.writer.id, desk.scene.other_device.id if acting is None else acting
    desk.execute(
        "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
        " VALUES (%s, false, %s, %s, %s, 0, 'h')",
        org,
        wg,
        writer,
        now,
    )
    desk.execute("INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, true, 0)", wg, org)
    member = "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, %s, %s, 0)"
    desk.execute(member, org, writer, "user", "admin")
    desk.execute(member, org, device, "device", "device")
    desk.execute("INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq) VALUES (%s, %s, 0)", wg, device)
    desk.execute("UPDATE hub.device SET features = features || %s::text[] WHERE id = %s", [ADMIN_PRIVATE], device)
    return org


def offered(desk: Desk, walk: reach.Walk, org: str, *, primary: bool = False) -> str:
    """A subscription of the walk's program that `org` offers and `other_device` opens for its sessions; its record ID:
    a released one of the first program, one the organization holds of the second - a further one, or with `primary` its
    primary one."""
    if walk.program is None:
        return released(desk, org)
    holds_key(desk, org, desk.scene.other_device.id)
    features(desk, PROGRAM_RECORDS, desk.scene.other_device.id)
    return program_record(desk, org, "org", primary=primary)


@pytest.fixture
def walk(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> reach.Walk:
    """The walk every new session of the test walks (indirect parameter)."""
    found: reach.Walk = request.param
    monkeypatch.setattr(reach, "walked", lambda *_args, **_options: found)
    return found


def candidates(desk: Desk) -> list[Any]:
    """`device` (the lower score, chosen without the rule) and `other_device` as candidates."""
    return [
        replace(dev(A, load=10), device_id=desk.scene.device.id),
        replace(dev(B, load=60), device_id=desk.scene.other_device.id),
    ]


def reaches(desk: Desk, found: list[Any] | None = None) -> list[bool]:
    """`reaches` of each candidate after `load.with_reach` for a new session of the writer."""
    asked_for = candidates(desk) if found is None else found
    with desk.hub.pool.connection() as connection:
        judged = load.with_reach(connection, asked_for, desk.wg, desk.scene.writer.id, task=None, now=desk.hub.clock())
    return [item.reaches for item in judged]


def asked(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The devices of every call of `shared.admin_orgs_by_device`, which still runs whole."""
    calls: list[list[str]] = []
    original = shared.admin_orgs_by_device

    def counted(connection: Any, org: Any, owner: Any, devices: Any, *, on: bool) -> dict[str, tuple[str, ...]]:
        calls.append(sorted(devices))
        return original(connection, org, owner, devices, on=on)

    monkeypatch.setattr(shared, "admin_orgs_by_device", counted)
    return calls


@JUDGED
def test_the_device_that_serves_the_admin_organization_is_taken(scene: Desk, walk: reach.Walk) -> None:
    """The incident: the private-only device opens nothing the session may run on; the device in X opens X's release,
    so the private-only device is left out, and the placement log names why."""
    org = admin_org(scene)
    offered(scene, walk, org)
    assert reaches(scene) == [False, True]
    with scene.hub.pool.connection() as connection:
        decision = load.choose_reaching(
            connection, candidates(scene), scene.wg, scene.scene.writer.id, task=None, now=NOW
        )
    assert isinstance(decision, Placement)
    assert decision.device_id == scene.scene.other_device.id
    assert f"{scene.scene.device.id}:{NO_SUBSCRIPTION}" in decision.detail


def test_the_placement_reads_the_rule_of_the_decision_per_device(scene: Desk) -> None:
    """The batched reading names per device exactly what the decision's reading with that device finds
    (`shared.admin_orgs` with `device`), and the decision's condition is the one fragment (`shared.on_device`)."""
    org = admin_org(scene)
    writer, devices = scene.scene.writer.id, [scene.scene.device.id, scene.scene.other_device.id]
    assert shared.on_device("%(device)s") == shared.ON_DEVICE
    with scene.hub.pool.connection() as connection:
        found = shared.admin_orgs_by_device(connection, scene.org, writer, devices, on=True)
        assert found == {scene.scene.other_device.id: (org,)}
        for device in devices:
            single = shared.admin_orgs(connection, scene.org, writer, on=True, device=device)
            assert list(found.get(device, ())) == single
        assert shared.admin_orgs_by_device(connection, scene.org, writer, devices, on=False) == {}
        assert shared.admin_orgs_by_device(connection, scene.org, writer, [], on=True) == {}


@JUDGED
def test_without_a_usable_device_that_serves_it_the_candidates_stay(scene: Desk, walk: reach.Walk) -> None:
    """Only private-only devices are usable (the device in X is offline): nothing is ruled out, the session is placed
    as before (`load.with_reach`: the placement waits for no device that may never come). The same when the device in
    X serves the admin organization but opens none of its releases (its runner refused the only one)."""
    org = admin_org(scene)
    record = offered(scene, walk, org)
    found = candidates(scene)
    offline = [found[0], replace(found[1], online=False)]
    assert reaches(scene, offline) == [True, True]
    refuse(scene, record, scene.scene.other_device.id, version=1)
    assert reaches(scene) == [True, True]


@JUDGED
def test_with_the_switch_off_nothing_changes(scene: Desk, walk: reach.Walk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The switch off: the rule is not read (no statement of it), and the private organization is judged by itself as
    before - it releases nothing and the owner holds nothing, so no device is ruled out. The workgroup's organization
    is read with the statement before (`load.ORG_OF`), not with `load.PRIVATE_ORG_OF`: each in turn replaced by one that
    fails when it is made (`FAILS`)."""
    org = admin_org(scene)
    offered(scene, walk, org)
    calls = asked(monkeypatch)
    settings.bind(dataclasses.replace(scene.hub.config, features=WITHOUT))
    monkeypatch.setattr(load, "PRIVATE_ORG_OF", FAILS)
    assert reaches(scene) == [True, True]
    assert calls == []
    monkeypatch.setattr(load, "ORG_OF", FAILS)
    with pytest.raises(psycopg.errors.DivisionByZero):
        reaches(scene)


@JUDGED
def test_an_organization_that_is_not_private_is_not_judged_by_the_rule(
    scene: Desk, walk: reach.Walk, monkeypatch: pytest.MonkeyPatch
) -> None:
    org = admin_org(scene)
    offered(scene, walk, org)
    calls = asked(monkeypatch)
    scene.execute("UPDATE hub.org SET private = false WHERE id = %s", scene.org)
    assert reaches(scene) == [True, True]
    assert calls == []


@JUDGED
def test_an_owner_who_is_no_admin_gains_nothing(scene: Desk, walk: reach.Walk) -> None:
    """The writer is a member of X but no admin: the rule names nothing, the session is judged as one of any
    organization."""
    org = admin_org(scene)
    offered(scene, walk, org)
    scene.execute(
        "UPDATE hub.org_member SET role = 'member' WHERE org_id = %s AND principal_id = %s", org, scene.scene.writer.id
    )
    assert reaches(scene) == [True, True]


@JUDGED
def test_a_lost_admin_role_ends_the_distinction_at_the_next_placement(scene: Desk, walk: reach.Walk) -> None:
    """The role is read at every placement, as at every decision: demoted, or removed from X, the private-only device
    is a candidate like the other: the session is judged as one of any organization."""
    org = admin_org(scene)
    offered(scene, walk, org)
    writer = scene.scene.writer.id
    assert reaches(scene) == [False, True]
    scene.execute("UPDATE hub.org_member SET role = 'member' WHERE org_id = %s AND principal_id = %s", org, writer)
    assert reaches(scene) == [True, True]
    scene.execute("UPDATE hub.org_member SET role = 'admin' WHERE org_id = %s AND principal_id = %s", org, writer)
    assert reaches(scene) == [False, True]
    scene.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND principal_id = %s", org, writer
    )
    assert reaches(scene) == [True, True]


@JUDGED
def test_the_owners_own_subscription_serves_on_every_device(scene: Desk, walk: reach.Walk) -> None:
    """The owner's own subscription opens on every device eligible for the owner's key, the private-only one too: the
    rule rules nothing out then, as the decision would serve the session there."""
    org = admin_org(scene)
    offered(scene, walk, org)
    own_record(scene, scene.scene.writer.id, walk.own_kind)
    assert reaches(scene) == [True, True]


@JUDGED
def test_above_the_volume_bound_the_session_is_judged_as_with_the_switch_off(
    scene: Desk, walk: reach.Walk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A device's set whose candidates exceed `shared.ADMIN_PRIVATE_LIMIT` is withheld (fail closed, the verdict of
    `shared.withheld`): the device gets only the private organization's own accesses, so with every set withheld the
    session is judged as with the switch off. Here the bound is lowered below the scene's one candidate."""
    org = admin_org(scene)
    offered(scene, walk, org)
    with scene.hub.pool.connection() as connection:
        assert shared.withheld_sets(connection, scene.org, [(org,)]) == set()
    monkeypatch.setattr(shared, "ADMIN_PRIVATE_LIMIT", 0)
    with scene.hub.pool.connection() as connection:
        assert shared.withheld_sets(connection, scene.org, [(org,), (org,)]) == {(org,)}
        assert shared.withheld_sets(connection, scene.org, []) == set()
        devices = [scene.scene.device.id, scene.scene.other_device.id]
        # every device serves no organization then, so it keeps the private organization's own accesses
        assert shared.admin_orgs_by_device(connection, scene.org, scene.scene.writer.id, devices, on=True) == {
            scene.scene.other_device.id: ()
        }
    assert reaches(scene) == [True, True]


def test_the_volume_bound_is_counted_once_over_the_union_of_the_sets(
    scene: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2397 at 008f614: two devices serving different sets of admin organizations make one count of the
    volume bound, over the union of their sets, not one per distinct set (`shared.withheld_sets`): the count grows with
    the organizations, so a union within the bound holds each set within it."""
    device = scene.scene.device.id
    x = admin_org(scene)
    y = admin_org(scene, device)
    counted: list[list[tuple[str, ...]]] = []
    original = shared.withheld_sets

    def recorded(connection: Any, private: str, sets: Any) -> set[tuple[str, ...]]:
        counted.append(list(sets))
        return original(connection, private, sets)

    monkeypatch.setattr(shared, "withheld_sets", recorded)
    devices = [device, scene.scene.other_device.id]
    with scene.hub.pool.connection() as connection:
        found = shared.admin_orgs_by_device(connection, scene.org, scene.scene.writer.id, devices, on=True)
    assert found == {device: (y,), scene.scene.other_device.id: (x,)}
    assert counted == [[tuple(sorted((x, y)))]]


def judged(desk: Desk, walk: reach.Walk) -> reach.Subscriptions:
    """What the placement reads for a session of the private organization over both devices."""
    devices, now = [desk.scene.device.id, desk.scene.other_device.id], desk.hub.clock()
    with desk.hub.pool.connection() as connection:
        return reach.subscriptions(connection, desk.org, desk.scene.writer.id, walk, devices, now=now, private=True)


@pytest.mark.parametrize(
    ("walk", "primary"),
    [(FIRST, False), (SECOND, False), (SECOND, True)],
    ids=["first-program", "second-program", "second-program-primary"],
    indirect=["walk"],
)
def test_the_records_of_each_organization_count_on_the_devices_the_decision_takes_them_on(
    scene: Desk, walk: reach.Walk, primary: bool
) -> None:
    """X's record counts only on the device that serves X, the private organization's own one on each device whose
    runner opens it; each is judged by the key of its owner, so either is enough. A primary record of the second
    program is known by both names a runner refuses a fetch of it under."""
    device, other_device = scene.scene.device.id, scene.scene.other_device.id
    org = admin_org(scene)
    record = offered(scene, walk, org, primary=primary)
    found = judged(scene, walk)
    assert found.served == {device: frozenset(), other_device: frozenset({record})}
    assert found.fetched == ({record: f"{org}:{walk.own_kind}"} if primary else {})
    assert (found.own, found.own_kind) == (None, walk.own_kind)
    assert reaches(scene) == [False, True]
    own = released(scene, scene.org) if walk.program is None else program_record(scene, scene.org, "org")
    holds_key(scene, scene.org, device)
    assert judged(scene, walk).served == {device: frozenset({own}), other_device: frozenset({own, record})}
    assert reaches(scene) == [True, True]


@JUDGED
def test_a_view_without_a_device_counts_what_some_device_serves(scene: Desk, walk: reach.Walk) -> None:
    """Without devices (`reach.subscriptions`, a view) X's record counts while a device of the private organization
    serves X, on no device in particular; without the switch, or once the organization is not private, it does not."""
    record = offered(scene, walk, admin_org(scene))

    def seen(*, on: bool = True) -> tuple[list[str], object]:
        writer, now = scene.scene.writer.id, scene.hub.clock()
        with scene.hub.pool.connection() as connection:
            found = reach.subscriptions(connection, scene.org, writer, walk, now=now, private=on)
        return [item for item, _owner in found.released], found.served

    assert seen() == ([record], None)
    assert seen(on=False) == ([], None)
    scene.execute("UPDATE hub.org SET private = false WHERE id = %s", scene.org)
    assert seen() == ([], None)


@JUDGED
def test_a_view_without_a_device_counts_only_what_one_device_serves_alone(scene: Desk, walk: reach.Walk) -> None:
    """X is granted the operator's pool, which reaches a platform device alone. The private-only device is one and opens
    the pool's records, the device that serves X is none: each meets a part of the conditions and no session could start
    on either, so the view counts nothing. Red before: it asked for each condition whether some device meets it. Once
    the device that serves X is a platform device too, the record counts."""
    org, operator = admin_org(scene), scene.scene.writer.id  # both devices open the writer's credentials
    record = pooled(scene, operator, walk)
    device, other_device = scene.scene.device.id, scene.scene.other_device.id
    features(scene, PROGRAM_PERSONAL, device, other_device)
    platform_device = "UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = %s"

    def seen() -> list[str]:
        writer, now, state = scene.scene.writer.id, scene.hub.clock(), granting(org, operator)
        with scene.hub.pool.connection() as connection:
            found = reach.subscriptions(connection, scene.org, writer, walk, now=now, private=True, platform=state)
        return [item for item, _owner in found.released]

    scene.execute(platform_device, device)
    assert seen() == []
    scene.execute(platform_device, other_device)
    assert seen() == [record]


@JUDGED
def test_a_leftover_snapshot_of_token_files_serves_neither_program(scene: Desk, walk: reach.Walk) -> None:
    """A token file is no subscription (ADR-538, amended 2026-12-27): a snapshot an earlier hub kept of the private-only
    device serves a session of neither program."""
    offered(scene, walk, admin_org(scene))
    scene.execute(
        "INSERT INTO hub.operator_quota (device_id, at, snapshot, received_at) VALUES (%s, %s, %s::jsonb, %s)",
        scene.scene.device.id,
        scene.hub.clock(),
        json.dumps([{"name": "max-01"}]),
        scene.hub.clock(),
    )
    assert reaches(scene) == [False, True]


def test_a_further_record_of_an_admin_organization_counts_where_the_runner_opens_it(scene: Desk) -> None:
    """Review 2 of #2397 at 008f614: the decision walks X's further record of the second program only on a device
    whose runner opens further records (`model.program_records`): without that feature it counts nowhere."""
    org, other_device = admin_org(scene), scene.scene.other_device.id
    holds_key(scene, org, other_device)
    record = program_record(scene, org, "org", primary=False)

    def viewed() -> tuple[tuple[str, str], ...]:
        """The same without a device, as a view reads it."""
        writer, now = scene.scene.writer.id, scene.hub.clock()
        with scene.hub.pool.connection() as connection:
            return reach.subscriptions(connection, scene.org, writer, SECOND, now=now, private=True).released

    assert judged(scene, SECOND).served == {scene.scene.device.id: frozenset(), other_device: frozenset()}
    assert viewed() == ()
    # the private-only device opens further records but does not serve X: no single device could start the session
    features(scene, PROGRAM_RECORDS, scene.scene.device.id)
    assert judged(scene, SECOND).served == {scene.scene.device.id: frozenset(), other_device: frozenset()}
    assert viewed() == ()
    features(scene, PROGRAM_RECORDS, other_device)
    assert judged(scene, SECOND).served == {scene.scene.device.id: frozenset(), other_device: frozenset({record})}
    assert viewed() == ((record, org),)
