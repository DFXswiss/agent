"""U-HUB-scheduler (reach), #2397: the placement judges a session of an admin's private organization by the one rule of
ADR-1907, as its access decision does (`agent_hub.scheduler.reach.admin_subscriptions`,
`agent_hub.subscriptions.shared.admin_orgs_by_device`).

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

from agent_hub.agents import combinations
from agent_hub.device.features import ADMIN_PRIVATE, PROGRAM_RECORDS
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, FEATURES, Switches
from agent_hub.scheduler import load, reach, settings
from agent_hub.scheduler.core import NO_SUBSCRIPTION, Placement
from agent_hub.subscriptions import shared
from tests.platform.hub.device.support import org_device_scene
from tests.platform.hub.orgs.support import World, new_id
from tests.platform.hub.scheduler.test_core import NOW, A, B, dev
from tests.platform.hub.scheduler.test_reach import own_record, refuse, stored
from tests.platform.hub.tasks.support import Desk

WITHOUT = Switches("local", frozenset(FEATURES) - {ADMIN_PRIVATE_ACCESSES})
"""The switches with `admin_private_accesses` off."""
PROGRAM_KIND = "openai_subscription"
"""The credential kind of the second program's subscription (`combinations.Combination.credential_kind`)."""
PROGRAM = combinations.find(combinations.CODEX, combinations.OPENAI, combinations.SUBSCRIPTION)
"""The second program's subscription, the pin of the second program's tests below."""
FAILS = "SELECT 1 / 0, %s::text"
"""A statement with the workgroup as its one parameter that fails when it is made: a statement of `load` replaced by it
shows whether the placement makes it."""


@pytest.fixture
def scene(world: World) -> Iterator[Desk]:
    """The module docstring's scene, with the hub's configuration bound as the routes bind it (the switch on)."""
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device)
    desk.online(desk.scene.other_device)
    writer = desk.scene.writer.id
    desk.execute("UPDATE hub.org SET private = true WHERE id = %s", desk.org)
    desk.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND kind = 'user'"
        " AND principal_id <> %s AND removed_seq IS NULL",
        desk.org,
        writer,
    )
    settings.bind(desk.hub.config)
    yield desk
    settings.unbind()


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


def released(desk: Desk, org: str) -> str:
    """A further subscription of the writer released for `org`; its record ID."""
    record = stored(desk, desk.scene.writer.id)
    desk.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at) VALUES (%s, %s, false, %s, %s)",
        record,
        desk.scene.writer.id,
        json.dumps([org]),
        desk.hub.clock(),
    )
    return record


def candidates(desk: Desk) -> list[Any]:
    """`device` (the lower score, chosen without the rule) and `other_device` as candidates."""
    return [
        replace(dev(A, load=10), device_id=desk.scene.device.id),
        replace(dev(B, load=60), device_id=desk.scene.other_device.id),
    ]


def reaches(desk: Desk, found: list[Any] | None = None) -> list[bool]:
    """`reaches` of each candidate after `load.with_reach` for a new session of the writer (no task yet: `auto`)."""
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


def test_the_device_that_serves_the_admin_organization_is_taken(scene: Desk) -> None:
    """The incident: the private-only device opens nothing the session may run on; the device in X opens X's release,
    so the private-only device is left out, and the placement log names why."""
    org = admin_org(scene)
    released(scene, org)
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


def test_without_a_usable_device_that_serves_it_the_candidates_stay(scene: Desk) -> None:
    """Only private-only devices are usable (the device in X is offline): nothing is ruled out, the session is placed
    as before (`load.with_reach`: the placement waits for no device that may never come). The same when the device in
    X serves the admin organization but opens none of its releases (its runner refused the only one)."""
    org = admin_org(scene)
    record = released(scene, org)
    found = candidates(scene)
    offline = [found[0], replace(found[1], online=False)]
    assert reaches(scene, offline) == [True, True]
    refuse(scene, record, scene.scene.other_device.id, version=1)
    assert reaches(scene) == [True, True]


def test_with_the_switch_off_nothing_changes(scene: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The switch off: the rule is not read (no statement of it), and the private organization is judged by itself as
    before - it releases nothing and the owner holds nothing, so no device is ruled out. The workgroup's organization
    is read with the statement before (`load.ORG_OF`), not with `load.PRIVATE_ORG_OF`: each in turn replaced by one that
    fails when it is made (`FAILS`)."""
    org = admin_org(scene)
    released(scene, org)
    calls = asked(monkeypatch)
    settings.bind(dataclasses.replace(scene.hub.config, features=WITHOUT))
    monkeypatch.setattr(load, "PRIVATE_ORG_OF", FAILS)
    assert reaches(scene) == [True, True]
    assert calls == []
    monkeypatch.setattr(load, "ORG_OF", FAILS)
    with pytest.raises(psycopg.errors.DivisionByZero):
        reaches(scene)


def test_an_organization_that_is_not_private_is_not_judged_by_the_rule(
    scene: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    org = admin_org(scene)
    released(scene, org)
    calls = asked(monkeypatch)
    scene.execute("UPDATE hub.org SET private = false WHERE id = %s", scene.org)
    assert reaches(scene) == [True, True]
    assert calls == []


def test_an_owner_who_is_no_admin_gains_nothing(scene: Desk) -> None:
    """The writer is a member of X but no admin: the rule names nothing, the session is judged as one of any
    organization."""
    org = admin_org(scene)
    released(scene, org)
    scene.execute(
        "UPDATE hub.org_member SET role = 'member' WHERE org_id = %s AND principal_id = %s", org, scene.scene.writer.id
    )
    assert reaches(scene) == [True, True]


def test_a_lost_admin_role_ends_the_distinction_at_the_next_placement(scene: Desk) -> None:
    """The role is read at every placement, as at every decision: demoted, or removed from X, the private-only device
    is a candidate like the other: the session is judged as one of any organization."""
    org = admin_org(scene)
    released(scene, org)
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


def test_the_owners_own_subscription_serves_on_every_device(scene: Desk) -> None:
    """The owner's own subscription opens on every device eligible for the owner's key, the private-only one too: the
    rule rules nothing out then, as the decision would serve the session there."""
    org = admin_org(scene)
    released(scene, org)
    own_record(scene, scene.scene.writer.id, reach.OWN_SUBSCRIPTION)
    assert reaches(scene) == [True, True]


def test_above_the_volume_bound_the_session_is_judged_as_with_the_switch_off(
    scene: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A device's set whose candidates exceed `shared.ADMIN_PRIVATE_LIMIT` is withheld (fail closed, the verdict of
    `shared.withheld`): the device gets only the private organization's own accesses, so with every set withheld the
    session is judged as with the switch off. Here the bound is lowered below the scene's one candidate."""
    org = admin_org(scene)
    released(scene, org)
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


def recorded_counts(monkeypatch: pytest.MonkeyPatch) -> list[list[tuple[str, ...]]]:
    """The sets of every call of `shared.withheld_sets`, which still counts them."""
    counted: list[list[tuple[str, ...]]] = []
    original = shared.withheld_sets

    def recorded(connection: Any, private: str, sets: Any) -> set[tuple[str, ...]]:
        counted.append(list(sets))
        return original(connection, private, sets)

    monkeypatch.setattr(shared, "withheld_sets", recorded)
    return counted


def test_the_volume_bound_is_counted_over_each_devices_set_in_one_call(
    scene: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two devices serving different sets of admin organizations make one call of the volume bound with each device's
    own set (`shared.withheld_sets`, one statement for every distinct set), as the decision counts it on each device -
    not one count over the union of the sets (Review 2 of #2672 at 7677f16)."""
    device = scene.scene.device.id
    x = admin_org(scene)
    y = admin_org(scene, device)
    counted = recorded_counts(monkeypatch)
    devices = [device, scene.scene.other_device.id]
    with scene.hub.pool.connection() as connection:
        found = shared.admin_orgs_by_device(connection, scene.org, scene.scene.writer.id, devices, on=True)
    assert found == {device: (y,), scene.scene.other_device.id: (x,)}
    assert len(counted) == 1
    assert sorted(counted[0]) == sorted([(x,), (y,)])


def test_a_device_whose_set_is_within_the_bound_keeps_it_when_the_union_is_above(
    scene: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mixed case (Review 2 of #2672 at 7677f16, to-do 1): `other_device` serves X with one release, `device`
    serves Y with two; with the bound at one, Y's set is above it and X's set within it, while the union of both sets
    is above it. Only `device` is withheld: `other_device` keeps X, as the decision on it serves X's release
    (`shared.admin_orgs` with that device), so the placement still takes it."""
    device, other = scene.scene.device.id, scene.scene.other_device.id
    x = admin_org(scene)
    y = admin_org(scene, device)
    released(scene, x)
    released(scene, y)
    released(scene, y)
    monkeypatch.setattr(shared, "ADMIN_PRIVATE_LIMIT", 1)
    writer = scene.scene.writer.id
    with scene.hub.pool.connection() as connection:
        assert shared.withheld_sets(connection, scene.org, [(x,), (y,), tuple(sorted((x, y)))]) == {
            (y,),
            tuple(sorted((x, y))),
        }
        found = shared.admin_orgs_by_device(connection, scene.org, writer, [device, other], on=True)
        assert found == {device: (), other: (x,)}
        for each in (device, other):
            assert list(found[each]) == shared.admin_orgs(connection, scene.org, writer, on=True, device=each)
    assert reaches(scene) == [False, True]


def test_in_a_counted_block_the_decision_on_the_placed_device_reads_the_placements_count(
    scene: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2707: in a block of `shared.counted_once` (one request's transaction: the placement and the decision of the
    session it placed) the volume bound over one device's set is counted once - the placement counts each candidate's
    set (`admin_orgs_by_device`), and the decision on that device (`admin_orgs` with it) takes the count from the
    block, also its verdict above the bound; the membership is read again. Outside a block, and in a new block, every
    reading counts."""
    device, other = scene.scene.device.id, scene.scene.other_device.id
    x = admin_org(scene)
    released(scene, x)
    writer = scene.scene.writer.id
    counts: list[str] = []
    original = shared.pinned

    def recorded(connection: Any, statement: str, names: Any) -> list[Any]:
        if statement == shared.CANDIDATES:
            counts.append(statement)
        return original(connection, statement, names)

    monkeypatch.setattr(shared, "pinned", recorded)

    def both(connection: Any) -> tuple[dict[str, tuple[str, ...]], list[str]]:
        found = shared.admin_orgs_by_device(connection, scene.org, writer, [device, other], on=True)
        return found, shared.admin_orgs(connection, scene.org, writer, on=True, device=other)

    with scene.hub.pool.connection() as connection, shared.counted_once(connection):
        assert both(connection) == ({other: (x,)}, [x])
    assert len(counts) == 1
    counts.clear()
    with scene.hub.pool.connection() as connection:
        assert both(connection) == ({other: (x,)}, [x])
    assert len(counts) == 2
    # the membership is read at every reading: a lost admin role ends the organization in the same block
    with scene.hub.pool.connection() as connection, shared.counted_once(connection):
        assert shared.admin_orgs_by_device(connection, scene.org, writer, [device, other], on=True) == {other: (x,)}
        scene.execute("UPDATE hub.org_member SET role = 'member' WHERE org_id = %s AND principal_id = %s", x, writer)
        assert shared.admin_orgs(connection, scene.org, writer, on=True, device=other) == []
    scene.execute("UPDATE hub.org_member SET role = 'admin' WHERE org_id = %s AND principal_id = %s", x, writer)
    counts.clear()
    monkeypatch.setattr(shared, "ADMIN_PRIVATE_LIMIT", 0)
    with scene.hub.pool.connection() as connection, shared.counted_once(connection):
        assert both(connection) == ({other: ()}, [])
    assert len(counts) == 1


def holds_key(desk: Desk, org: str, device: str) -> None:
    """`device` holds the current epoch of `org`'s credential key (`eligibility.ORG_KEY_HOLDER`)."""
    now = desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 1, %s)"
        " ON CONFLICT DO NOTHING",
        org,
        now,
    )
    desk.execute(
        "INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)"
        " VALUES ('cred', %s, 1, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
        org, device, b"\x00" * 80, desk.scene.admin.id, b"\x00" * 64, now,
    )  # fmt: skip


def program_record(desk: Desk, owner: str, owner_kind: str, *, primary: bool = True) -> str:
    """A record of the second program's subscription of `owner` (an organization or a person): its primary one, or a
    further one (ADR-1882) without `primary`."""
    record, now = str(new_id()), desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
        " owner_kind, created_at, is_primary) VALUES (%s, %s, %s, 1, 1, 'h', %s, %s, %s, %s, %s, %s)",
        record, owner, PROGRAM_KIND, b"ct", bytes(64), now, owner_kind, now, primary,
    )  # fmt: skip
    return record


def test_further_records_of_the_second_program_count_where_the_runner_opens_them(
    scene: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2397 at 008f614: X holds only a further record of the second program (ADR-1882). The decision walks
    it on a device whose runner opens further records (`model.program_records`, `access._further_steps`), so the
    placement counts it there too: the device in X, which holds X's key, opens it and the private-only device is left
    out. Without that feature the decision would not walk it, so nothing is ruled out, as before. The private
    organization's own further record counts on such a device as well."""
    assert PROGRAM is not None
    org = admin_org(scene)
    other = scene.scene.other_device.id
    holds_key(scene, org, other)
    record = program_record(scene, org, "org", primary=False)
    walk = reach.Walk(PROGRAM.kind, PROGRAM)
    monkeypatch.setattr(reach, "walked", lambda *_args, **_options: walk)
    devices = [scene.scene.device.id, other]
    assert reaches(scene) == [True, True]
    scene.execute("UPDATE hub.device SET features = features || %s::text[] WHERE id = %s", [PROGRAM_RECORDS], other)
    assert reaches(scene) == [False, True]
    with scene.hub.pool.connection() as connection:
        found = reach.admin_subscriptions(connection, scene.org, scene.scene.writer.id, devices, walk)
    assert found is not None
    assert found.released == ((record, org),)
    assert found.counts(other, record)
    assert not found.counts(scene.scene.device.id, record)
    own = program_record(scene, scene.org, "org", primary=False)
    with scene.hub.pool.connection() as connection:
        found = reach.admin_subscriptions(connection, scene.org, scene.scene.writer.id, devices, walk)
    assert found is not None
    assert found.counts(other, own)
    assert not found.counts(scene.scene.device.id, own)  # its runner opens no further record


def test_the_walks_of_the_placement() -> None:
    """The first program's walk is judged for every session, the second program's subscription only for an admin's
    private organization; its API key and a relayed family need no subscription the placement judges."""
    assert PROGRAM is not None
    assert reach.Walk("auto").first() == reach.AUTO
    assert reach.Walk("api_key").first() is None
    assert reach.Walk("auto").further() is None
    assert reach.Walk(PROGRAM.kind, PROGRAM).first() is None
    assert reach.Walk(PROGRAM.kind, PROGRAM).further() == PROGRAM
    assert PROGRAM.credential_kind == PROGRAM_KIND
    key = combinations.find(combinations.CODEX, combinations.OPENAI, combinations.API_KEY)
    assert key is not None
    assert reach.Walk(key.kind, key).further() is None
    relayed = combinations.find(combinations.ANTIGRAVITY, combinations.GOOGLE, combinations.SUBSCRIPTION)
    assert relayed is not None
    assert reach.Walk(relayed.kind, relayed).further() is None


def test_a_task_pinned_to_the_second_program_goes_where_its_record_serves(
    scene: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """X holds the second program's subscription and the device in X holds X's credential key: the private-only device
    opens none of the records the decision walks (`access._program_order`), so it is left out. The private
    organization's own record, released to both devices by their key of it, or the owner's own record serve on both,
    as for any organization. With the switch off, or for an organization that is not private, such a task is not
    judged (as before), and the operator's token files never serve it."""
    assert PROGRAM is not None
    org = admin_org(scene)
    holds_key(scene, org, scene.scene.other_device.id)
    x_record = program_record(scene, org, "org")
    monkeypatch.setattr(reach, "walked", lambda *_args, **_options: reach.Walk(PROGRAM.kind, PROGRAM))
    assert reaches(scene) == [False, True]
    with scene.hub.pool.connection() as connection:
        devices = [scene.scene.device.id, scene.scene.other_device.id]
        found = reach.admin_subscriptions(
            connection, scene.org, scene.scene.writer.id, devices, reach.Walk(PROGRAM.kind, PROGRAM)
        )
    assert found is not None
    assert found.released == ((x_record, org),)
    assert (found.own, found.family, found.own_kind, found.files) == (None, combinations.OPENAI, PROGRAM_KIND, False)
    # the operator's token files of the private-only device do not serve a session of the second program
    scene.execute(
        "INSERT INTO hub.operator_quota (device_id, at, snapshot, received_at) VALUES (%s, %s, %s::jsonb, %s)",
        scene.scene.device.id,
        scene.hub.clock(),
        json.dumps([{"name": "max-01"}]),
        scene.hub.clock(),
    )
    assert reaches(scene) == [False, True]
    settings.bind(dataclasses.replace(scene.hub.config, features=WITHOUT))
    assert reaches(scene) == [True, True]
    settings.bind(scene.hub.config)
    scene.execute("UPDATE hub.org SET private = false WHERE id = %s", scene.org)
    assert reaches(scene) == [True, True]
    scene.execute("UPDATE hub.org SET private = true WHERE id = %s", scene.org)
    # the owner's own record of the family opens on every device eligible for the owner's key
    program_record(scene, scene.scene.writer.id, "user")
    assert reaches(scene) == [True, True]


def test_the_private_organizations_own_record_of_the_second_program_serves_on_its_devices(
    scene: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert PROGRAM is not None
    org = admin_org(scene)
    holds_key(scene, org, scene.scene.other_device.id)
    program_record(scene, org, "org")
    own = program_record(scene, scene.org, "org")
    holds_key(scene, scene.org, scene.scene.device.id)
    monkeypatch.setattr(reach, "walked", lambda *_args, **_options: reach.Walk(PROGRAM.kind, PROGRAM))
    with scene.hub.pool.connection() as connection:
        devices = [scene.scene.device.id, scene.scene.other_device.id]
        found = reach.admin_subscriptions(
            connection, scene.org, scene.scene.writer.id, devices, reach.Walk(PROGRAM.kind, PROGRAM)
        )
    assert found is not None
    assert found.alone == frozenset({own})
    assert found.counts(scene.scene.device.id, own)
    # the private-only device holds the private organization's key, the other one X's: both open one
    assert reaches(scene) == [True, True]
