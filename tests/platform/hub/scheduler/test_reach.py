"""U-HUB-scheduler (reach), task 01a29cae: the incident of 2026-12-22, when the hub placed every new session on one
device that could open none of the organization's subscriptions and each failed at once.

- A device that opens no subscription the session may run on is no candidate while another candidate opens one
  (`agent_hub.scheduler.reach`, `agent_hub.scheduler.load.with_reach`, point 2a of `agent_hub.scheduler.core`).
- Both agent programs and every kind of organization are judged alike: the tests over subscriptions run for each
  (`WALKS`, `SOURCES`), and a session with a combination of its own is judged by that one.
- A start without a model access because of the device counts as a start failure of the device, its attempt goes to
  another device, and the device lists show the count (`agent_hub.scheduler.health`, `agent_hub.sessions.recovery`)."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import combinations, programs, retirement
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.credentials import eligibility
from agent_hub.credentials.eligibility import owners_by_device
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import OWN_RECORDS, PROGRAM_PERSONAL, PROGRAM_RECORDS
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, FEATURES, MULTI_AGENT, Switches
from agent_hub.models import limits
from agent_hub.scheduler import health, load, reach, settings
from agent_hub.scheduler.core import NO_SUBSCRIPTION, Capacity, NoPlacement, Placement, choose
from agent_hub.sessions import child_retry, recovery
from agent_hub.subscriptions import accounts, opening, verdict
from agent_hub.workgroups.read import device_window, org_devices
from agent_runner.model import orders
from tests.platform.hub.device.support import org_device_scene
from tests.platform.hub.orgs.support import World, new_id
from tests.platform.hub.scheduler.test_core import NOW, A, B, dev
from tests.platform.hub.scheduler.test_health import attempt_of, counts, device_actor, other, place
from tests.platform.hub.tasks.support import Desk

pytestmark = pytest.mark.usefixtures("unsigned_records")
"""The records of these tests are inserted by SQL, without a signature."""

PROGRAM = combinations.Combination(combinations.CODEX, combinations.OPENAI, combinations.SUBSCRIPTION)
"""The second agent program's subscription."""
FIRST, SECOND = reach.Walk(reach.SUBSCRIPTION), reach.Walk(PROGRAM.kind, PROGRAM)
WALKS = pytest.mark.parametrize("walk", [FIRST, SECOND], ids=["first-program", "second-program"])
"""The walk of a subscription of each agent program: both are judged by the same tests."""

# --- the decision (pure) ---


def test_a_device_that_opens_no_subscription_is_left_out_while_another_opens_one() -> None:
    """A has the lower score and would be chosen; it opens no subscription the session may run on, so B takes the
    session and the placement log names why A was left out."""
    found = choose([replace(dev(A, load=10), reaches=False), dev(B, load=60)], now=NOW)
    assert isinstance(found, Placement)
    assert found.device_id == B
    assert f"{A}:{NO_SUBSCRIPTION}" in found.detail


def test_a_session_waits_rather_than_go_to_a_device_that_opens_no_subscription() -> None:
    """The device that opens one is full: the session waits for room there instead of failing on the other."""
    found = choose([replace(dev(A, load=10), reaches=False), dev(B, load=60, host_free=0)], now=NOW)
    assert isinstance(found, NoPlacement)


def test_a_device_that_opens_no_subscription_is_never_usable() -> None:
    assert not load.usable(replace(dev(A), reaches=False))
    assert load.usable(dev(A))


# --- which device opens a subscription (hub database) ---


@pytest.fixture
def two(world: World) -> Desk:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device)
    desk.online(desk.scene.other_device)
    return desk


def refuse(desk: Desk, key: str, device: str, version: int | None = None, reason: str = "unreadable") -> None:
    """The runner of `device` refused an order of `key` now for `reason`, as `limits.refuse` keeps it: no access there
    until `limits.RUNNER_REFUSED_TIME` has passed, for a record with its refused `version` as `identity`."""
    now = desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, reason, identity, at, until, org_id, session_id,"
        " device_id, created_at) VALUES (%s, %s, 'runner_refused', %s, %s, %s, %s, %s, %s, %s, %s)",
        uuid7(),
        key,
        reason,
        None if version is None else str(version),
        now,
        now + limits.RUNNER_REFUSED_TIME,
        desk.org,
        new_id(),
        device,
        now,
    )


def limited(desk: Desk, key: str, kind: str) -> None:
    """The hub keeps a limit `kind` of the subscription with the limit key `key` since now, without a known end."""
    now = desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, at, org_id, session_id, device_id, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        uuid7(), key, kind, now, desk.org, new_id(), desk.scene.device.id, now,
    )  # fmt: skip


def needs_login(desk: Desk, kind: str) -> None:
    """The measuring device reports that the writer's own subscription of `kind` needs a login."""
    desk.execute(
        "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, since, fetched_at, device_id)"
        " SELECT id, owner_id, 'token_refused', updated_at, updated_at, %s FROM hub.credential"
        " WHERE owner_id = %s AND kind = %s AND is_primary",
        desk.scene.device.id,
        desk.scene.writer.id,
        kind,
    )


def crossing(desk: Desk) -> None:
    """The writer's setting that lets a session leave an own subscription for the organization's."""
    desk.execute(
        "INSERT INTO hub.user_settings (user_id, model_access, locale, updated_at, fallback_own_to_dfx)"
        " VALUES (%s, 'auto', 'en', %s, true) ON CONFLICT (user_id) DO UPDATE SET fallback_own_to_dfx = true",
        desk.scene.writer.id,
        desk.hub.clock(),
    )


def reconnected(desk: Desk, device: str) -> None:
    """The device connects anew (an updated runner restarts and connects): its refusals before are no longer its."""
    desk.hub.clock.advance(1)
    desk.execute("UPDATE hub.device_presence SET connected_at = %s WHERE device_id = %s", desk.hub.clock(), device)


def lacking(desk: Desk, found: reach.Subscriptions) -> set[str]:
    devices = [desk.scene.device.id, desk.scene.other_device.id]
    with desk.hub.pool.connection() as connection:
        return reach.lacking(connection, devices, found, desk.hub.clock())


def family(walk: reach.Walk) -> str | None:
    return None if walk.program is None else walk.program.family


def own_key(walk: reach.Walk, owner: str) -> str:
    """The key the limits of the owner's own subscription of the walk's program are kept under."""
    return limits.own_key(owner, family(walk))


def own_of(walk: reach.Walk, owner: str) -> reach.Subscriptions:
    """Only the owner's own subscription of the walk's program."""
    return reach.Subscriptions((), owner, family=family(walk), own_kind=walk.own_kind)


def holds_key(desk: Desk, org: str, *devices: str) -> None:
    """Each of `devices` holds the current epoch of `org`'s credential key (`eligibility.ORG_KEY_HOLDER`)."""
    now = desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 1, %s)"
        " ON CONFLICT DO NOTHING",
        org,
        now,
    )
    for device in devices:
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
        record, owner, PROGRAM.credential_kind, b"ct", bytes(64), now, owner_kind, now, primary,
    )  # fmt: skip
    return record


def released(desk: Desk, org: str, kind: str = reach.OWN_SUBSCRIPTION) -> str:
    """A further subscription of the writer of `kind` (the first program's), released for `org`; its record ID."""
    record = stored(desk, desk.scene.writer.id, kind)
    desk.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at) VALUES (%s, %s, false, %s, %s)",
        record,
        desk.scene.writer.id,
        json.dumps([org]),
        desk.hub.clock(),
    )
    return record


def of_organization(desk: Desk, walk: reach.Walk, *, primary: bool = False) -> tuple[str, reach.Subscriptions]:
    """A subscription of the walk's program that the scene's organization offers and both devices open, and what the
    placement reads of it (`reach.subscriptions`): for the first program a released one, for the second one the
    organization holds, a further one - both runners open further records - or, with `primary`, its primary one."""
    devices = [desk.scene.device.id, desk.scene.other_device.id]
    if walk.program is None:
        record = released(desk, desk.org)
    else:
        holds_key(desk, desk.org, *devices)
        features(desk, PROGRAM_RECORDS, *devices)
        record = program_record(desk, desk.org, "org", primary=primary)
    with desk.hub.pool.connection() as connection:
        found = reach.subscriptions(connection, desk.org, desk.scene.writer.id, walk, devices, now=desk.hub.clock())
    assert [item for item, _owner in found.released] == [record]
    assert all(found.counts(device, record) for device in devices)
    return record, found


def features(desk: Desk, feature: str, *devices: str) -> None:
    for device in devices:
        desk.execute("UPDATE hub.device SET features = features || %s::text[] WHERE id = %s", [feature], device)


@WALKS
def test_a_device_whose_runner_refused_the_only_subscription_lacks_one(two: Desk, walk: reach.Walk) -> None:
    """Both devices hold the owner's key; the runner of one refused an order of the owner's own subscription: that one
    lacks it after the limit's time as well (Review 1 of #1992 at b07cbe5d: a device taken out gets no order again),
    until the owner stores a new version of the record or the device connects anew."""
    writer, device = two.scene.writer.id, two.scene.device.id
    own_record(two, writer, walk.own_kind)
    own, key = own_of(walk, writer), own_key(walk, writer)
    assert lacking(two, own) == set()
    refuse(two, key, device)
    assert lacking(two, own) == {device}
    two.hub.clock.advance(int(limits.RUNNER_REFUSED_TIME.total_seconds()) + 3600)
    assert lacking(two, own) == {device}
    two.execute("UPDATE hub.credential SET updated_at = %s WHERE owner_id = %s AND is_primary", two.hub.clock(), writer)
    assert lacking(two, own) == set()
    refuse(two, key, device)
    assert lacking(two, own) == {device}
    reconnected(two, device)
    assert lacking(two, own) == set()


@WALKS
def test_a_device_whose_runner_rejects_the_owners_own_record_lacks_it(two: Desk, walk: reach.Walk) -> None:
    """The runner refuses the owner's own record when it fetches it (`agent_runner.credentials.cache.fetch`, target
    `<owner>:<kind>`): the device lacks it within the window, since the record's version and the connection."""
    writer, device = two.scene.writer.id, two.scene.device.id
    own_record(two, writer, walk.own_kind)
    own = own_of(walk, writer)
    rejected(two, device, f"{writer}:{walk.own_kind}")
    assert lacking(two, own) == {device}
    two.hub.clock.advance(reach.REJECTED_SECONDS + 1)
    assert lacking(two, own) == set()
    rejected(two, device, f"{writer}:{walk.own_kind}")
    reconnected(two, device)
    assert lacking(two, own) == set()


@WALKS
def test_a_device_without_the_key_of_the_records_owner_lacks_one(two: Desk, walk: reach.Walk) -> None:
    """A released record of an owner neither device holds the key of: no device opens it. A second record a device
    opens is enough, and a refusal of one record leaves the other."""
    stranger = reach.Subscriptions(released=((str(uuid7()), new_id()),), own=None)
    assert lacking(two, stranger) == {two.scene.device.id, two.scene.other_device.id}
    record, found = of_organization(two, walk)
    both = reach.Subscriptions(released=(*stranger.released, *found.released), own=None)
    assert lacking(two, both) == set()
    refuse(two, record, two.scene.other_device.id, version=1)
    assert lacking(two, both) == {two.scene.other_device.id}


@WALKS
def test_a_refused_order_of_a_record_holds_until_a_new_version_or_a_new_connection(two: Desk, walk: reach.Walk) -> None:
    """Review 1 of #1992: a device taken out gets no order, so the refusal of an order of a released record must not
    end by its time - else the next session goes back to the device and fails. It holds while the record's current
    version is the refused one and the device has not connected anew; a refusal of an older version counts no more."""
    other = two.scene.other_device.id
    record, found = of_organization(two, walk)
    refuse(two, record, other, version=1)
    two.hub.clock.advance(int(limits.RUNNER_REFUSED_TIME.total_seconds()) + 3600)
    assert lacking(two, found) == {other}
    two.execute("UPDATE hub.credential SET version = 2, updated_at = %s WHERE id = %s", two.hub.clock(), record)
    assert lacking(two, found) == set()
    refuse(two, record, other, version=2)
    assert lacking(two, found) == {other}
    reconnected(two, other)
    assert lacking(two, found) == set()


NOT_THE_DEVICE = ("token_expired", "not_released", "sealed_use", "logs_read", "model_not_served", "order_invalid")
"""Reasons of the runner's own check that any device would give (`agent_runner.model.orders`, Reviews 2 of #1992 at
65f84c2b and 2ad3a6fc: `sealed_use` when the record's sealed use does not name the organization)."""


def test_every_reason_of_the_runner_is_judged() -> None:
    """Each reason the runner refuses an order with is either one of the device or one any device would give."""
    reasons = {
        orders.NOT_RELEASED,
        orders.SEALED_USE,
        orders.RECORD_INVALID,
        orders.TOKEN_EXPIRED,
        orders.UNREADABLE,
        orders.ABSENT,
        orders.ORDER_INVALID,
        orders.MODEL_NOT_SERVED,
        orders.LOGS_READ,
    }
    assert set(health.DEVICE_REFUSALS) | set(NOT_THE_DEVICE) == reasons
    assert not set(health.DEVICE_REFUSALS) & set(NOT_THE_DEVICE)


@WALKS
@pytest.mark.parametrize("reason", NOT_THE_DEVICE)
def test_a_refusal_any_device_would_make_takes_no_device_out(two: Desk, reason: str, walk: reach.Walk) -> None:
    """Review 2 of #1992 at 65f84c2b: an expired token, a model the record does not serve or a task that read
    production logs fails on every device - such a refusal of an order, of a released record or of the owner's own
    one, leaves the device a candidate; a refusal for a reason of the device takes it out."""
    writer, device = two.scene.writer.id, two.scene.device.id
    record, offered = of_organization(two, walk)
    own_record(two, writer, walk.own_kind)
    own, key = own_of(walk, writer), own_key(walk, writer)
    refuse(two, record, device, version=1, reason=reason)
    refuse(two, key, device, reason=reason)
    assert lacking(two, offered) == set()
    assert lacking(two, own) == set()
    for found in health.DEVICE_REFUSALS:
        assert found not in NOT_THE_DEVICE
    refuse(two, record, device, version=1, reason="missing")
    refuse(two, key, device, reason="unreadable")
    assert lacking(two, offered) == {device}
    assert lacking(two, own) == {device}


def stored(desk: Desk, owner: str, kind: str = reach.OWN_SUBSCRIPTION) -> str:
    """A further subscription record of `owner` of `kind` as the hub keeps it (its contents do not matter here)."""
    record = str(uuid7())
    desk.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
        " created_at, is_primary) VALUES (%s, %s, %s, 1, 1, '{}', %s, %s, %s, %s, false)",
        record,
        owner,
        kind,
        b"ct",
        bytes(64),
        desk.hub.clock(),
        desk.hub.clock(),
    )
    return record


def rejected(desk: Desk, device: str, record: str, code: str = "wrap_unauthorized") -> None:
    """The runner of `device` refused the record when it fetched it (`agent_runner.credentials.subscriptions.fetch`):
    the audit row its outbox item leaves at the hub (`agent_hub.outbox.handlers_audit`, no organization)."""
    with desk.hub.pool.connection() as connection, connection.transaction():
        append_audit(
            connection,
            AuditRow(
                at=desk.hub.clock(),
                actor_kind="device",
                actor_id=UUID(device),
                device_id=UUID(device),
                action="runner.inbound_rejected",
                result="rejected",
                target_kind="credential",
                target_id=record,
                detail={"source": "credential", "code": code},
            ),
        )


@pytest.mark.parametrize(
    ("walk", "primary", "by_kind"),
    [(FIRST, False, False), (SECOND, False, False), (SECOND, True, False), (SECOND, True, True)],
    ids=["first-program", "second-program", "second-program-primary", "second-program-primary-by-kind"],
)
def test_a_device_whose_runner_rejects_the_record_lacks_it(
    two: Desk, walk: reach.Walk, primary: bool, by_kind: bool
) -> None:
    """The incident's case: the device holds the key, but its runner refuses the record itself (`wrap_unauthorized`
    of an author its reader rule does not accept) whenever it fetches it - before any order, and again and again. It
    lacks the record while it said so within the window, since the record's current version and since its current
    connection; the end of the window without a new refusal, a new version or a new connection gives it back. The
    runner names a record it fetched by its ID so, and an organization's primary record, which it fetches by its owner
    and kind (`agent_runner.credentials.cache.fetch`), `<organization>:<kind>`: both count."""
    device = two.scene.device.id
    record, found = of_organization(two, walk, primary=primary)
    target = f"{two.org}:{walk.own_kind}" if by_kind else record
    assert lacking(two, found) == set()
    rejected(two, device, target)
    assert lacking(two, found) == {device}
    two.hub.clock.advance(reach.REJECTED_SECONDS + 1)
    assert lacking(two, found) == set()
    rejected(two, device, target)
    assert lacking(two, found) == {device}
    two.hub.clock.advance(1)
    two.execute("UPDATE hub.credential SET updated_at = %s WHERE id = %s", two.hub.clock(), record)
    assert lacking(two, found) == set()
    rejected(two, device, target)
    assert lacking(two, found) == {device}
    reconnected(two, device)
    assert lacking(two, found) == set()


def test_nothing_lacks_without_a_subscription_to_open(two: Desk) -> None:
    assert lacking(two, reach.Subscriptions(released=(), own=None)) == set()


def test_a_leftover_snapshot_of_token_files_opens_no_subscription(two: Desk) -> None:
    """A token file is no subscription (ADR-538, amended 2026-12-27): a device whose snapshot an earlier hub kept lacks
    what any other device lacks."""
    stranger = reach.Subscriptions(released=((str(uuid7()), new_id()),), own=None)
    device = two.scene.device.id
    two.execute(
        "INSERT INTO hub.operator_quota (device_id, at, snapshot, received_at) VALUES (%s, %s, %s::jsonb, %s)",
        device,
        two.hub.clock(),
        json.dumps([{"name": "max-01"}]),
        two.hub.clock(),
    )
    assert lacking(two, stranger) == {device, two.scene.other_device.id}


def test_no_device_lacks_when_none_is_asked(two: Desk) -> None:
    own = reach.Subscriptions(released=(), own=two.scene.writer.id)
    with two.hub.pool.connection() as connection:
        assert reach.lacking(connection, [], own, two.hub.clock()) == set()
        # the owners per device read nothing without devices or owners
        assert owners_by_device(connection, [], [two.scene.writer.id]) == {}
        assert owners_by_device(connection, [two.scene.device.id], []) == {}
        assert owners_by_device(connection, [two.scene.device.id], [two.scene.writer.id]) == {
            two.scene.device.id: {two.scene.writer.id}
        }


FORMER_OWNERS_BY_DEVICE = (
    "SELECT d.device_id, a.user_id"
    + eligibility._RULE
    + " AND a.user_id = ANY(%(users)s::uuid[]) AND d.device_id = ANY(%(devices)s::uuid[])"
    + " UNION SELECT d.device_id, w.org_id"
    + eligibility.ORG_KEY_HOLDER
    + " AND d.device_id = ANY(%(devices)s::uuid[]) AND w.org_id = ANY(%(users)s::uuid[])"
)
"""`eligibility._OWNERS_BY_DEVICE` as it read before V7's repair: the two whole rules."""
FORMER_ELIGIBLE = (
    "SELECT dv.id, dv.kind, w.org_id, d.wg_id, dv.enrolled_at" + eligibility._RULE + " AND a.user_id = %(user)s"
)
"""`eligibility._ELIGIBLE` as it read before V7's repair: `_RULE` with the user's condition."""


def _same_rows(desk: Desk, connection: Any) -> tuple[int, int]:
    """Every pair of the scene's users and organization with its devices, read on `connection`: the rewritten
    statements return the rows of their former forms (as multisets), also `is_eligible`'s form with a device; the
    numbers of rows found by `_OWNERS_BY_DEVICE` and by `_ELIGIBLE` (both forms)."""
    scene = desk.scene
    people = [scene.admin.id, scene.writer.id, scene.reader.id, scene.stranger.id, new_id()]
    devices = [scene.device.id, scene.other_device.id]
    owners_found = eligible_found = 0

    def rows(statement: str, params: dict[str, Any]) -> list[tuple[Any, ...]]:
        return sorted(connection.execute(statement, params).fetchall(), key=str)

    for asked in ([devices[0]], [devices[1]], devices, [new_id()]):
        for owners in (people, [desk.org], [*people, desk.org], [scene.writer.id]):
            pairs: dict[str, Any] = {"devices": asked, "users": owners}
            now = rows(eligibility._OWNERS_BY_DEVICE, pairs)
            assert now == rows(FORMER_OWNERS_BY_DEVICE, pairs), (asked, owners)
            owners_found += len(now)
    for person in people:
        alone: dict[str, Any] = {"user": person}
        now = rows(eligibility._ELIGIBLE, alone)
        assert now == rows(FORMER_ELIGIBLE, alone), person
        eligible_found += len(now)
        for device in devices:
            one = {"user": person, "device": device}
            suffix = " AND d.device_id = %(device)s LIMIT 1"
            now = rows(eligibility._ELIGIBLE + suffix, one)
            assert now == rows(FORMER_ELIGIBLE + suffix, one), (person, device)
            eligible_found += len(now)
    return owners_found, eligible_found


ELIGIBILITY_STATES = (
    (
        "revoked access",
        "UPDATE hub.wg_access SET revoked_seq = granted_seq + 1 WHERE wg_id = %(wg)s AND user_id = %(writer)s",
        True,
    ),
    (
        "inherited access",
        "UPDATE hub.wg_access SET inherited = true WHERE wg_id = %(wg)s AND user_id = %(reader)s",
        True,
    ),
    (
        "removed user membership",
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %(org)s AND principal_id = %(writer)s",
        True,
    ),
    (
        "membership not consented",
        "UPDATE hub.org_member SET consented = false WHERE org_id = %(org)s AND principal_id = %(writer)s",
        True,
    ),
    (
        "removed device membership",
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %(org)s AND principal_id = %(device)s",
        True,
    ),
    ("inactive device", "UPDATE hub.device SET state = 'decertified' WHERE id = %(device)s", True),
    ("disabled principal", "UPDATE hub.principal SET disabled_at = %(now)s WHERE id = %(other)s", True),
    (
        "unassigned device",
        "UPDATE hub.wg_device SET unassigned_seq = assigned_seq + 1 WHERE wg_id = %(wg)s AND device_id = %(device)s",
        True,
    ),
    (
        "newer org epoch",
        "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %(org)s, 2, %(now)s)",
        False,
    ),
)
"""Each state of `test_the_rewritten_eligibility_reads_return_the_rows_of_their_former_forms`: its name, the one
change from the base state, and whether it changes the rows of `_ELIGIBLE` (a newer org epoch changes only the org arm
of `_OWNERS_BY_DEVICE`; every state changes the rows of `_OWNERS_BY_DEVICE`)."""


def test_the_rewritten_eligibility_reads_return_the_rows_of_their_former_forms(two: Desk) -> None:
    """V7 (#2161): `_OWNERS_BY_DEVICE` and `_ELIGIBLE` read their common part once in a materialized CTE; their rows are
    those of the former statements as the scene stands, in the base state (the org's credential key held by one
    device) and in each state of `ELIGIBILITY_STATES`, each one change from the base state in a transaction rolled back
    afterwards: a revoked access, an inherited access, a removed user membership, a membership not consented, a removed
    device membership, an inactive device, a disabled device principal, an unassigned device and a newer org epoch
    nobody holds. Each state finds rows, and a number of rows other than the base state's for every statement whose
    condition it changes."""
    scene = two.scene
    now = two.hub.clock()
    with two.hub.pool.connection() as connection:
        owners, eligible = _same_rows(two, connection)
    assert owners
    assert eligible
    two.execute(
        "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 1, %s)", two.org, now
    )
    two.execute(
        "INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)"
        " VALUES ('cred', %s, 1, %s, '\\x00', %s, decode(repeat('00', 64), 'hex'), %s)",
        two.org,
        scene.device.id,
        scene.admin.id,
        now,
    )
    values = {
        "org": two.org,
        "wg": scene.wg,
        "now": now,
        "other": scene.other_device.id,
        "device": scene.device.id,
        "writer": scene.writer.id,
        "reader": scene.reader.id,
    }
    with two.hub.pool.connection() as connection:
        held = owners_by_device(connection, [scene.device.id, scene.other_device.id], [two.org])
        assert held == {scene.device.id: {two.org}}, "the org arm is exercised"
        base = _same_rows(two, connection)
        assert base[0] > owners
        for name, step, changes_eligible in ELIGIBILITY_STATES:
            with connection.transaction(force_rollback=True):
                assert connection.execute(step, values).rowcount == 1, name
                found = _same_rows(two, connection)
            assert all(found), (name, found)
            assert found[0] != base[0], (name, found, base)
            assert (found[1] != base[1]) == changes_eligible, (name, found, base)
            assert _same_rows(two, connection) == base, name


def test_a_session_on_the_default_access_may_run_on_a_subscription(two: Desk) -> None:
    """`auto` (no setting) walks the subscriptions; so the reach is judged for a session of an owner without one, also
    for a task the hub does not know (yet): its owner's setting decides."""
    writer = two.scene.writer.id
    two.execute("DELETE FROM hub.user_settings WHERE user_id = %s", writer)
    with two.hub.pool.connection() as connection:
        assert reach.walked(connection, None, writer) == reach.Walk(reach.AUTO)
        assert reach.walked(connection, new_id(), writer) == reach.Walk(reach.AUTO)
        task, _session = two.started()
        # the new task is pinned to the first program's combination, whose access kind holds while the pin does
        # (`pinning.effective`): a subscription either way
        assert reach.walked(connection, task, writer).reaches()


def test_the_walks_of_the_placement() -> None:
    """Every walk that reaches a subscription a runner opens is judged, of either agent program; an API key, DFX access
    and a relayed family reach none."""

    def pinned(program: str, provider: str, kind: str) -> reach.Walk:
        combination = combinations.find(program, provider, kind)
        assert combination is not None
        return reach.Walk(kind, combination)

    judged = [reach.Walk(reach.AUTO), FIRST, SECOND, pinned("claude-code", "claude", "subscription")]
    assert [(walk.reaches(), walk.own_kind) for walk in judged] == [
        (True, reach.OWN_SUBSCRIPTION),
        (True, reach.OWN_SUBSCRIPTION),
        (True, PROGRAM.credential_kind),
        (True, reach.OWN_SUBSCRIPTION),
    ]
    others = [
        reach.Walk("api_key"),
        reach.Walk("platform"),
        pinned("claude-code", "claude", "api_key"),
        pinned("claude-code", "openrouter", "platform"),
        pinned("codex-app-server", "openai", "api_key"),
        pinned("antigravity-cli", "google", "subscription"),
    ]
    assert not any(walk.reaches() for walk in others)


def own_record(desk: Desk, owner: str, kind: str) -> None:
    """The owner's own primary record of `kind` (its contents do not matter here)."""
    desk.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
        " created_at, is_primary) VALUES (%s, %s, %s, 1, 1, '{}', %s, %s, %s, %s, true)",
        str(uuid7()),
        owner,
        kind,
        b"ct",
        bytes(64),
        desk.hub.clock(),
        desk.hub.clock(),
    )


@pytest.mark.parametrize("walk", [reach.Walk(reach.AUTO), FIRST, SECOND], ids=["auto", "first", "second"])
def test_the_subscriptions_name_the_owners_own_records(two: Desk, walk: reach.Walk) -> None:
    """The owner's own subscription of the walk's program always, never the other program's; the own API key only for
    `auto` (its walk takes it before the organization's subscriptions); none of them without a record."""
    writer = two.scene.writer.id
    other = reach.OWN_SUBSCRIPTION if walk.program is not None else PROGRAM.credential_kind
    own_record(two, writer, other)
    with two.hub.pool.connection() as connection:
        found = reach.subscriptions(connection, two.org, writer, walk, now=two.hub.clock())
    assert found == replace(own_of(walk, writer), own=None)
    own_record(two, writer, reach.OWN_API_KEY)
    own_record(two, writer, walk.own_kind)
    with two.hub.pool.connection() as connection:
        found = reach.subscriptions(connection, two.org, writer, walk, now=two.hub.clock())
    assert found == replace(own_of(walk, writer), api_key=writer if walk.kind == reach.AUTO else None)


def offered_to(desk: Desk, walk: reach.Walk, task: str | None = None) -> reach.Subscriptions:
    """What the placement reads for a new session of the writer in the scene's organization, over both devices."""
    devices, now = [desk.scene.device.id, desk.scene.other_device.id], desk.hub.clock()
    with desk.hub.pool.connection() as connection:
        return reach.subscriptions(connection, desk.org, desk.scene.writer.id, walk, devices, now=now, task=task)


@WALKS
@pytest.mark.parametrize("by", ["setting", "consent"])
def test_an_own_subscription_bars_the_organizations_until_the_session_may_cross(
    two: Desk, walk: reach.Walk, by: str
) -> None:
    """The rule of the access walk, the same for both agent programs: a device whose runner refused the owner's own
    subscription opens the organization's, but the decision would not take that one there without the owner's setting or
    the task's consent - so the device lacks one until either allows it. A used-up own subscription bars as well."""
    writer, device = two.scene.writer.id, two.scene.device.id
    record, _found = of_organization(two, walk)
    task, _session = two.started()
    own_record(two, writer, walk.own_kind)
    refuse(two, own_key(walk, writer), device)
    assert offered_to(two, walk, task) == own_of(walk, writer)
    assert lacking(two, offered_to(two, walk, task)) == {device}
    limited(two, own_key(walk, writer), limits.EXHAUSTED)
    assert lacking(two, offered_to(two, walk, task)) == {device}
    if by == "setting":
        crossing(two)
    else:
        two.execute("UPDATE hub.task SET model_consent = true WHERE id = %s", task)
    allowed = offered_to(two, walk, task)
    assert ([item for item, _owner in allowed.released], allowed.own) == ([record], writer)
    assert lacking(two, allowed) == set()
    # before the task is stored there is no consent, only the setting
    assert lacking(two, offered_to(two, walk)) == (set() if by == "setting" else {device})


@WALKS
@pytest.mark.parametrize("why", ["blocked", "login"])
def test_an_own_subscription_that_serves_no_session_bars_nothing(two: Desk, walk: reach.Walk, why: str) -> None:
    """An own subscription its provider refused, or that needs a login, is no access (`access.own_refusal`): the
    organization's serves without a setting, so a device is judged by that one alone. With nothing else the own one
    still decides which device is asked."""
    writer, device, other_device = two.scene.writer.id, two.scene.device.id, two.scene.other_device.id
    own_record(two, writer, walk.own_kind)
    if why == "blocked":
        limited(two, own_key(walk, writer), limits.BLOCKED)
    else:
        needs_login(two, walk.own_kind)
    refuse(two, own_key(walk, writer), device)
    assert lacking(two, offered_to(two, walk)) == {device}
    record, found = of_organization(two, walk)
    assert found.own is None
    assert lacking(two, found) == set()
    refuse(two, record, other_device, version=1)
    assert lacking(two, found) == {other_device}


@WALKS
def test_a_further_record_of_the_own_sessions_is_an_own_access_where_the_runner_opens_it(
    two: Desk, walk: reach.Walk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1882, "Built: the own sessions as a use": on a device whose runner knows the use the record serves and bars
    the organization's until the session may cross; on the other one the organization's serves as before. One its
    provider refused is no access."""
    _verified(monkeypatch)
    writer, device, other_device = two.scene.writer.id, two.scene.device.id, two.scene.other_device.id
    own = released(two, writer, walk.own_kind)
    assert offered_to(two, walk) == replace(own_of(walk, writer), own=None)  # no runner knows the use
    features(two, OWN_RECORDS, device)
    found = offered_to(two, walk)
    assert (found.released, found.own) == (((own, writer),), None)
    assert lacking(two, found) == {other_device}
    record = offered_everywhere(two, walk)
    found = offered_to(two, walk)
    assert found.served == {device: frozenset({own}), other_device: frozenset({record})}
    assert lacking(two, found) == set()
    refuse(two, own, device, version=1)
    assert lacking(two, offered_to(two, walk)) == {device}
    crossing(two)
    crossed = offered_to(two, walk)
    assert crossed.served == {device: frozenset({own, record}), other_device: frozenset({record})}
    assert lacking(two, crossed) == set()
    limited(two, own, limits.BLOCKED)
    assert [item for item, _owner in offered_to(two, walk).released] == [record]


def test_another_own_record_bars_where_the_marked_one_gives_way(two: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The marked record gives way to the released one of its account on the one device that opens that; the other
    record of the own sessions serves there and bars the released one, as the access decision walks it."""
    _verified(monkeypatch)
    writer, device, other_device = two.scene.writer.id, two.scene.device.id, two.scene.other_device.id
    record = released(two, two.org, SECOND.own_kind)
    own_record(two, writer, SECOND.own_kind)
    with two.hub.pool.connection() as connection:
        for named in (UUID(record), None):
            accounts.measured(connection, UUID(writer), named, "a" * 64, two.hub.clock(), kind=SECOND.own_kind)
    features(two, PROGRAM_PERSONAL, device)
    assert offered_to(two, SECOND).served == {device: frozenset({record}), other_device: frozenset()}
    own = released(two, writer, SECOND.own_kind)
    features(two, OWN_RECORDS, device)
    found = offered_to(two, SECOND)
    assert (found.own, found.given_up) == (writer, frozenset({device}))
    assert found.served == {device: frozenset({own}), other_device: frozenset()}
    assert lacking(two, found) == set()
    refuse(two, own, device, version=1)
    assert lacking(two, offered_to(two, SECOND)) == {device}


def offered_everywhere(desk: Desk, walk: reach.Walk) -> str:
    """A record of the organization of the walk's program that both devices open (`of_organization`), beside others."""
    devices = [desk.scene.device.id, desk.scene.other_device.id]
    if walk.program is None:
        return released(desk, desk.org)
    holds_key(desk, desk.org, *devices)
    features(desk, PROGRAM_RECORDS, *devices)
    return program_record(desk, desk.org, "org")


@WALKS
def test_an_own_subscription_of_an_account_released_for_the_organization_bars_nothing(
    two: Desk, walk: reach.Walk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rule of a duplicate account (`agent_hub.subscriptions.opening`), the same for both agent programs: the own
    subscription gives way to the released one of the same account, without a setting, on the devices that open that
    one. For a person's released record of the second program those are the ones that announced the feature; on the
    others the own one serves and bars."""
    _verified(monkeypatch)
    writer, device, other_device = two.scene.writer.id, two.scene.device.id, two.scene.other_device.id
    record = released(two, two.org, walk.own_kind)
    own_record(two, writer, walk.own_kind)
    assert offered_to(two, walk) == own_of(walk, writer)  # no account is known yet
    with two.hub.pool.connection() as connection:
        for named in (UUID(record), None):
            accounts.measured(connection, UUID(writer), named, "a" * 64, two.hub.clock(), kind=walk.own_kind)
    if walk.program is not None:
        assert offered_to(two, walk) == own_of(walk, writer)
        features(two, PROGRAM_PERSONAL, other_device)
    found = offered_to(two, walk)
    assert [item for item, _owner in found.released] == [record]
    if walk.program is None:
        assert (found.own, found.given_up) == (None, frozenset())  # it gives way on both devices
        assert lacking(two, found) == set()
        return
    assert (found.own, found.given_up) == (writer, frozenset({other_device}))
    assert found.served == {device: frozenset(), other_device: frozenset({record})}
    assert lacking(two, found) == set()
    # each device is judged by the one that serves there: a refusal of the other one changes nothing
    refuse(two, record, device, version=1)
    refuse(two, own_key(walk, writer), other_device)
    assert lacking(two, offered_to(two, walk)) == set()
    refuse(two, own_key(walk, writer), device)
    assert lacking(two, offered_to(two, walk)) == {device}


@WALKS
def test_an_own_subscription_stays_where_no_device_opens_the_credentials_of_the_releasing_member(
    two: Desk, walk: reach.Walk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #3707: both devices announced the feature, but none opens the key of the member who released the
    record of the same account, so the own one serves and bars on both, as the access decision walks it."""
    _verified(monkeypatch)
    writer, devices = two.scene.writer.id, [two.scene.device.id, two.scene.other_device.id]
    record = released(two, two.org, walk.own_kind)
    own_record(two, writer, walk.own_kind)
    features(two, PROGRAM_PERSONAL, *devices)
    with two.hub.pool.connection() as connection:
        for named in (UUID(record), None):
            accounts.measured(connection, UUID(writer), named, "a" * 64, two.hub.clock(), kind=walk.own_kind)
    monkeypatch.setattr(opening, "owners_by_device", lambda _connection, _devices, _owners: {})
    found = offered_to(two, walk)
    assert found == own_of(walk, writer)
    assert lacking(two, found) == set()


def _verified(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub's verdict verifies every record: the ones of these scenes carry no signature."""
    monkeypatch.setattr(
        verdict,
        "of_records",
        lambda _connection, records, _platform, **_kinds: {record: verdict.VERIFIED for record, _owner in records},
    )


def test_an_own_login_of_an_account_the_organization_holds_bars_until_a_device_opens_the_further_record(
    two: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A further record of the organization counts as the duplicate only on a device that announced
    `model.program_records`: elsewhere the own login is all the session has, whatever else the device opens."""
    _verified(monkeypatch)
    writer, devices = two.scene.writer.id, [two.scene.device.id, two.scene.other_device.id]
    holds_key(two, two.org, *devices)
    record = program_record(two, two.org, "org", primary=False)
    own_record(two, writer, SECOND.own_kind)
    with two.hub.pool.connection() as connection:
        for owner, named in ((two.org, UUID(record)), (writer, None)):
            accounts.measured(connection, UUID(owner), named, "a" * 64, two.hub.clock(), kind=SECOND.own_kind)
    assert offered_to(two, SECOND) == own_of(SECOND, writer)
    features(two, PROGRAM_PERSONAL, *devices)
    assert offered_to(two, SECOND) == own_of(SECOND, writer)
    features(two, PROGRAM_RECORDS, devices[1])
    found = offered_to(two, SECOND)
    assert ([item for item, _owner in found.released], found.own) == ([record], writer)
    assert found.given_up == {devices[1]}
    features(two, PROGRAM_RECORDS, devices[0])
    found = offered_to(two, SECOND)
    assert ([item for item, _owner in found.released], found.own, found.given_up) == ([record], None, frozenset())


@WALKS
def test_a_task_of_the_orchestrator_profile_outside_a_private_organization_is_judged_like_every_other(
    two: Desk, walk: reach.Walk
) -> None:
    """The organizations of its owner serve a hosted orchestrator only in its owner's private organization
    (`access.orchestrator_orgs`): in any other one the profile lets no session cross, as in the decision. The private
    one is tested beside the decision (`tests/platform/hub/models/test_session_types.py`)."""
    of_organization(two, walk)
    own_record(two, two.scene.writer.id, walk.own_kind)
    task, _session = two.started()
    assert offered_to(two, walk, task).released == ()
    profile = json.dumps({"name": "orchestrator"})
    two.execute("UPDATE hub.task SET agent_profile = %s::jsonb WHERE id = %s", profile, task)
    with two.hub.pool.connection() as connection:
        assert reach.walked(connection, task, two.scene.writer.id).hosted
    assert offered_to(two, replace(walk, hosted=True), task) == own_of(walk, two.scene.writer.id)


@pytest.mark.parametrize("beside", [False, True], ids=["alone", "beside-a-refused-subscription"])
def test_an_own_api_key_bars_the_organizations_records_until_an_auto_session_may_cross(two: Desk, beside: bool) -> None:
    """The walk of `auto` counts the owner's own API key as an own access (`access.walk`), alone and beside an own
    subscription its provider refused, which is none: a device that opens the key serves the session whatever it opens
    of the organization's records (Review 1 of #1992), and one whose runner refused the key lacks one, although it opens
    the organization's, until the owner's setting lets the session cross. A walk of the subscriptions alone reads no
    API key."""
    writer, device, other_device = two.scene.writer.id, two.scene.device.id, two.scene.other_device.id
    auto, key = reach.Walk(reach.AUTO), limits.own_api_key(writer)
    record = released(two, two.org)
    if beside:
        own_record(two, writer, reach.OWN_SUBSCRIPTION)
        limited(two, own_key(auto, writer), limits.BLOCKED)
    assert [item for item, _owner in offered_to(two, auto).released] == [record]
    own_record(two, writer, reach.OWN_API_KEY)
    assert offered_to(two, auto) == reach.Subscriptions((), None, writer)
    assert [item for item, _owner in offered_to(two, FIRST).released] == [record]
    refuse(two, record, other_device, version=1)
    assert lacking(two, offered_to(two, auto)) == set()
    refuse(two, key, device)
    assert lacking(two, offered_to(two, auto)) == {device}
    crossing(two)
    allowed = offered_to(two, auto)
    assert ([item for item, _owner in allowed.released], allowed.own, allowed.api_key) == ([record], None, writer)
    assert lacking(two, allowed) == set()
    refuse(two, record, device, version=1)
    assert lacking(two, offered_to(two, auto)) == {device}


@pytest.mark.parametrize(("setting", "needed"), [("api_key", False), ("platform", False), ("subscription", True)])
def test_the_owners_access_setting_decides_whether_a_subscription_is_needed(
    two: Desk, setting: str, needed: bool
) -> None:
    """A session on an API key or DFX access needs no subscription: the devices stay as they are for it, also one
    whose runner refused every subscription."""
    writer = two.scene.writer.id
    two.execute(
        "INSERT INTO hub.user_settings (user_id, model_access, locale, updated_at) VALUES (%s, %s, 'en', %s)"
        " ON CONFLICT (user_id) DO UPDATE SET model_access = EXCLUDED.model_access",
        writer,
        setting,
        two.hub.clock(),
    )
    task, _session = two.started()
    own_record(two, writer, reach.OWN_SUBSCRIPTION)
    refuse(two, limits.own_key(writer), two.scene.device.id)
    found = both_devices(two)
    with two.hub.pool.connection() as connection:
        assert reach.walked(connection, task, writer).reaches() is needed
        assert reach.walked(connection, None, writer) == reach.Walk(setting)
        judged = load.with_reach(connection, found, two.wg, writer, task=task, now=two.hub.clock())
    assert [item.reaches for item in judged] == ([False, True] if needed else [True, True])


def both_devices(desk: Desk) -> list[Any]:
    """Both devices as candidates; the lower score chooses the first one while nothing speaks against it."""
    return [
        replace(dev(A, load=10), device_id=desk.scene.device.id),
        replace(dev(B, load=60), device_id=desk.scene.other_device.id),
    ]


def by_default(desk: Desk, walk: reach.Walk) -> None:
    """New tasks run the walk's combination, the first program on a subscription without one (the workgroup's default),
    and both devices run it."""
    program = walk.pinned or combinations.Combination("claude-code", "claude", "subscription")
    body = {
        "agent_program": program.program,
        "provider_family": program.family,
        "access_kind": program.kind,
        "model_id": None,
    }
    if program.runtime_feature is not None:
        features(desk, program.runtime_feature, desk.scene.device.id, desk.scene.other_device.id)
    answer = desk.scene.admin.browser.put(f"/v1/workgroups/{desk.wg}/agent-default", json=body)
    assert answer.status_code == 200, answer.text


@pytest.fixture
def bound(two: Desk) -> Iterator[Desk]:
    """`two` with the hub's configuration bound as its routes bind it, so a pin is in effect."""
    settings.bind(two.hub.config)
    yield two
    settings.unbind()


@WALKS
def test_a_new_session_is_not_placed_on_the_device_whose_runner_refused_every_subscription(
    bound: Desk, caplog: pytest.LogCaptureFixture, walk: reach.Walk
) -> None:
    """The incident end to end: the owner's subscription is the one the session may run on, and the runner of one
    device refused it there. Every new task goes to the other device, and the placement log names why; when the
    other device goes away, the session is placed on the refusing device again (the rule never waits for a device
    that is not there)."""
    writer = bound.scene.writer.id
    refused = bound.scene.device.id
    by_default(bound, walk)
    own_record(bound, writer, walk.own_kind)
    refuse(bound, own_key(walk, writer), refused)
    caplog.set_level(logging.INFO)
    for _ in range(3):
        _task, session = bound.started()
        assert str(bound.session(session)["device_id"]) == bound.scene.other_device.id
    assert any(f"{refused}:{NO_SUBSCRIPTION}" in record.getMessage() for record in caplog.records)
    bound.offline(bound.scene.other_device)
    _task, session = bound.started()
    assert str(bound.session(session)["device_id"]) == refused


ORGANIZATIONS = pytest.mark.parametrize(
    ("private", "switch"),
    [(False, True), (False, False), (True, True), (True, False)],
    ids=["shared", "shared-switch-off", "private", "private-switch-off"],
)
"""Every kind of organization, with the switch `admin_private_accesses` on and off."""


@ORGANIZATIONS
@pytest.mark.parametrize(
    ("walk", "source"),
    [
        (FIRST, "own"),
        (FIRST, "organization"),
        (SECOND, "own"),
        (SECOND, "organization"),
        (SECOND, "organization-primary"),
    ],
    ids=["first-own", "first-organization", "second-own", "second-organization", "second-organization-primary"],
)
def test_the_reach_is_judged_alike_for_both_programs_in_every_organization(
    bound: Desk, walk: reach.Walk, source: str, private: bool, switch: bool
) -> None:
    """The session's only subscription - the owner's own one or one of the organization - is refused by the runner of
    the device the lower score would choose: that device is left out while the other one opens it, and both stay when
    both runners refused it."""
    writer, device, other_device = bound.scene.writer.id, bound.scene.device.id, bound.scene.other_device.id
    by_default(bound, walk)
    task, _session = bound.started()
    if source == "own":
        own_record(bound, writer, walk.own_kind)
        key, version = own_key(walk, writer), None
    else:
        key, version = of_organization(bound, walk, primary=source == "organization-primary")[0], 1
    bound.execute("UPDATE hub.org SET private = %s WHERE id = %s", private, bound.org)
    enabled = frozenset(FEATURES) - (frozenset() if switch else {ADMIN_PRIVATE_ACCESSES})
    settings.bind(replace(bound.hub.config, features=Switches("local", enabled)))

    def judged() -> tuple[list[bool], str]:
        with bound.hub.pool.connection() as connection:
            found = load.with_reach(connection, both_devices(bound), bound.wg, writer, task=task, now=bound.hub.clock())
            decision = load.choose_reaching(connection, both_devices(bound), bound.wg, writer, task=task, now=NOW)
        assert isinstance(decision, Placement)
        return [item.reaches for item in found], decision.device_id

    assert judged() == ([True, True], device)
    refuse(bound, key, device, version=version)
    assert judged() == ([False, True], other_device)
    refuse(bound, key, other_device, version=version)
    assert judged() == ([True, True], device)


@WALKS
def test_a_required_model_is_asked_of_the_catalog_of_the_first_program_alone(bound: Desk, walk: reach.Walk) -> None:
    """The rule of the decision (`access.Reader.serves`): a model a person chose that the catalog does not allow on a
    subscription is served by none, so no device is left out for one; a role model the hub chose is a preference and
    changes nothing. The catalog names no model of the second program and bars none of its subscriptions."""
    writer, catalog = bound.scene.writer.id, bound.hub.config.model_catalog
    model = next(name for name in catalog.allowed["platform"] if name not in catalog.allowed["subscription"])
    by_default(bound, walk)
    own_record(bound, writer, walk.own_kind)
    task, _session = bound.started()
    refuse(bound, own_key(walk, writer), bound.scene.device.id)

    def judged() -> list[bool]:
        with bound.hub.pool.connection() as connection:
            found = load.with_reach(connection, both_devices(bound), bound.wg, writer, task=task, now=bound.hub.clock())
        return [item.reaches for item in found]

    assert judged() == [False, True]
    chosen = "UPDATE hub.task SET model_id = %s, model_by_role = %s WHERE id = %s"
    bound.execute(chosen, model, True, task)
    assert judged() == [False, True]
    bound.execute(chosen, model, False, task)
    assert judged() == ([True, True] if walk.program is None else [False, True])


@WALKS
def test_a_required_model_its_provider_retired_bars_no_subscription(
    bound: Desk, walk: reach.Walk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two devices, and the runner of one refused the owner's subscription: from the end day of the model a person
    chose, the session runs another one on the same subscription, so the device that opens it is still preferred."""
    writer, catalog = bound.scene.writer.id, bound.hub.config.model_catalog
    if walk.program is None:
        days = {name: catalog.models()[name].get("retires") for name in catalog.allowed["subscription"]}
    else:
        days = {item.model_id: item.retires for item in programs.FAMILY_MODELS[walk.program.family]}
    model, day = next((name, day) for name, day in days.items() if day is not None)
    by_default(bound, walk)
    own_record(bound, writer, walk.own_kind)
    task, _session = bound.started()
    refused, opening_it = bound.scene.device.id, bound.scene.other_device.id
    refuse(bound, own_key(walk, writer), refused)
    bound.execute("UPDATE hub.task SET model_id = %s, model_by_role = false WHERE id = %s", model, task)
    monkeypatch.setattr(retirement, "today", lambda: day)
    with bound.hub.pool.connection() as connection:
        decision = load.choose_reaching(connection, both_devices(bound), bound.wg, writer, task=task, now=NOW)
    assert isinstance(decision, Placement)
    assert decision.device_id == opening_it
    assert f"{refused}:{NO_SUBSCRIPTION}" in decision.detail


def test_an_own_api_key_bars_whatever_model_it_serves(two: Desk) -> None:
    """The owner of an own access belongs to `own` even when the required model needs another one (`access.walk`): a key
    whose catalog does not allow the model opens nothing for the session and still bars the organization's
    subscriptions until it may cross. Where only the key serves the model, the subscriptions open nothing."""
    writer = two.scene.writer.id
    subscribed = reach.Walk(reach.AUTO, allowed=frozenset({reach.SUBSCRIPTION}))
    keyed = reach.Walk(reach.AUTO, allowed=frozenset({reach.API_KEY}))
    record = released(two, two.org)
    assert [item for item, _owner in offered_to(two, subscribed).released] == [record]
    assert offered_to(two, keyed) == reach.Subscriptions((), None)
    own_record(two, writer, reach.OWN_API_KEY)
    assert offered_to(two, subscribed) == reach.Subscriptions((), None)
    assert offered_to(two, keyed) == reach.Subscriptions((), None, writer)
    crossing(two)
    allowed = offered_to(two, subscribed)
    assert ([item for item, _owner in allowed.released], allowed.api_key) == ([record], None)
    assert offered_to(two, keyed) == reach.Subscriptions((), None, writer)
    assert [walk.reaches() for walk in (subscribed, keyed, replace(keyed, allowed=frozenset()))] == [True, True, False]


@pytest.mark.parametrize(
    ("family", "setting", "expected"),
    [
        ("claude", "auto", reach.Walk(reach.AUTO)),
        ("claude", "platform", reach.Walk(reach.AUTO)),
        ("openrouter", "auto", reach.Walk(reach.PLATFORM, allowed=frozenset())),
        ("openrouter", "subscription", reach.Walk(reach.PLATFORM, allowed=frozenset())),
    ],
)
def test_a_bound_session_walks_the_steps_of_its_family_alone(
    bound: Desk, family: str, setting: str, expected: reach.Walk
) -> None:
    """The steps the decision walks for a session bound to a provider family (`access.plan`), whatever its owner prefers
    now: one bound to DFX access needs no subscription. Without a pin, so the owner's setting is the preference."""
    writer = bound.scene.writer.id
    task, session = bound.started()
    bound.execute(
        "INSERT INTO hub.user_settings (user_id, model_access, locale, updated_at) VALUES (%s, %s, 'en', %s)"
        " ON CONFLICT (user_id) DO UPDATE SET model_access = EXCLUDED.model_access",
        writer, setting, bound.hub.clock(),
    )  # fmt: skip
    bound.execute("UPDATE hub.session SET bound_family = %s, bound_model_id = NULL WHERE id = %s", family, session)
    settings.bind(replace(bound.hub.config, features=Switches("local", frozenset(FEATURES) - {MULTI_AGENT})))
    with bound.hub.pool.connection() as connection:
        found = reach.walked(connection, task, writer, session)
        assert reach.walked(connection, task, writer) == reach.Walk(setting)
    assert found == expected
    assert found.reaches() is (family == "claude")


def test_a_further_record_of_the_second_program_counts_only_where_the_runner_opens_it(two: Desk) -> None:
    """The decision walks an organization's further records of the second program only on a device whose runner
    announced `model.program_records` (`Facts.takes_further`), its primary one on every device: so does the
    placement."""
    writer, device, other_device = two.scene.writer.id, two.scene.device.id, two.scene.other_device.id
    holds_key(two, two.org, device, other_device)
    features(two, PROGRAM_RECORDS, other_device)
    further = program_record(two, two.org, "org", primary=False)

    def found() -> reach.Subscriptions:
        with two.hub.pool.connection() as connection:
            return reach.subscriptions(connection, two.org, writer, SECOND, [device, other_device], now=two.hub.clock())

    assert found().served == {device: frozenset(), other_device: frozenset({further})}
    assert lacking(two, found()) == {device}
    primary = program_record(two, two.org, "org")
    assert found().served == {device: frozenset({primary}), other_device: frozenset({primary, further})}
    assert lacking(two, found()) == set()


@pytest.mark.parametrize("child", [False, True], ids=["main", "child"])
def test_a_session_with_its_own_combination_is_judged_by_it(
    bound: Desk, monkeypatch: pytest.MonkeyPatch, child: bool
) -> None:
    """A waiting session with a combination of its own (`hub.session_combination`, ADR-1882: always the second
    program's) on a task of the first program: the owner's subscription of the second program is refused on the device
    the task's subscription opens on, so the scheduler's round places the session on the other device, as its access
    decision reads its own combination first."""
    writer, device, other_device = bound.scene.writer.id, bound.scene.device.id, bound.scene.other_device.id
    for item in (FIRST, SECOND):
        own_record(bound, writer, item.own_kind)
    assert PROGRAM.runtime_feature is not None
    features(bound, PROGRAM.runtime_feature, device, other_device)
    bound.offline(bound.scene.device)
    bound.offline(bound.scene.other_device)
    task, session = bound.started()
    assert bound.session(session)["device_id"] is None
    bound.execute(
        "INSERT INTO hub.session_combination (session_id, agent_program, provider_family, access_kind, model_id,"
        " created_at) VALUES (%s, %s, %s, %s, 'm', now())",
        session,
        PROGRAM.program,
        PROGRAM.family,
        PROGRAM.kind,
    )
    refuse(bound, own_key(SECOND, writer), device)
    with bound.hub.pool.connection() as connection:
        assert reach.walked(connection, task, writer).own_kind == FIRST.own_kind
        assert reach.walked(connection, task, writer, session) == SECOND
    placed: list[str] = []
    if child:  # the round's judgment of a child: its candidates are both devices, its placement is only recorded
        monkeypatch.setitem(load._bound, "child_anywhere", False)
        monkeypatch.setattr(child_retry, "candidates", lambda _connection, _session, running, _now: running)
        monkeypatch.setattr(child_retry, "place", lambda *args, **_options: placed.append(str(args[3])))
    bound.hub.clock.advance(1)
    bound.online(bound.scene.device, load=(10, 10))
    bound.online(bound.scene.other_device, load=(90, 90))  # the score alone would choose `device`
    assert place(bound) == 1
    assert (placed if child else [str(bound.session(session)["device_id"])]) == [other_device]


def test_the_placement_asks_only_the_chosen_device_while_it_opens_one(
    two: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`load.choose_reaching` (Review 1 of #1992 at 7b2fefb2): the device `choose` picks is asked alone; only when it
    opens none are all candidates judged and the choice made again. Nothing is asked for a decision without a device,
    without an owner, or for a session that needs no subscription."""
    writer = two.scene.writer.id
    device, other_device = two.scene.device.id, two.scene.other_device.id
    own_record(two, writer, reach.OWN_SUBSCRIPTION)
    asked: list[list[str]] = []
    original = reach.lacking

    def counted(connection: Any, devices: Any, found: Any, now: Any) -> set[str]:
        asked.append(sorted(devices))
        return original(connection, devices, found, now)

    monkeypatch.setattr(reach, "lacking", counted)
    # the lower score picks `device` first
    found = [replace(dev(A, load=10), device_id=device), replace(dev(B, load=60), device_id=other_device)]
    task, _session = two.started()  # its own placement asks as well
    asked.clear()
    with two.hub.pool.connection() as connection:
        decision = load.choose_reaching(connection, found, two.wg, writer, task=task, now=NOW)
        assert isinstance(decision, Placement)
        assert decision.device_id == device
        assert asked == [[device]]
        refuse(two, limits.own_key(writer), device)
        asked.clear()
        decision = load.choose_reaching(connection, found, two.wg, writer, task=task, now=NOW)
        assert isinstance(decision, Placement)
        assert decision.device_id == other_device
        assert f"{device}:{NO_SUBSCRIPTION}" in decision.detail
        assert asked == [[device], sorted([device, other_device])]
        asked.clear()
        full = [replace(item, capacity=Capacity.of({"memory_measured_free_mib": 0})) for item in found]
        assert isinstance(load.choose_reaching(connection, full, two.wg, writer, task=task, now=NOW), NoPlacement)
        assert isinstance(load.choose_reaching(connection, found, two.wg, None, task=None, now=NOW), Placement)
        assert asked == []


def test_the_reach_is_not_judged_for_a_single_candidate_or_without_an_owner(two: Desk) -> None:
    found = [dev(A), dev(B)]
    with two.hub.pool.connection() as connection:
        now = two.hub.clock()
        assert load.with_reach(connection, found, two.wg, None, task=None, now=now) == found
        assert load.with_reach(connection, found[:1], two.wg, two.scene.writer.id, task=None, now=now) == found[:1]


# --- a start without a model access because of its device (hub database) ---


def no_access(desk: Desk, session: str, device: str, reasons: list[str | None], *, refusal: str = "unreadable") -> None:
    """The session's newest access decision on `device`: no access, with one further subscription as candidate per
    reason (None: eligible; the owner's own record is never a logged candidate the runner refused). A `runner_refused`
    candidate's refusal is kept as `limits.refuse` keeps it, with the runner's reason `refusal`."""
    candidates = []
    for reason in reasons:
        key = str(uuid7())
        if reason == "runner_refused":
            refuse(desk, key, device, version=1, reason=refusal)
        candidates.append(
            {
                "key": key,
                "source": "shared",
                "eligible": reason is None,
                "reason": reason,
                "free": None,
                "measured_at": None,
                "placements": 0,
                "rank": None,
            }
        )
    desk.execute(
        "INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, reason, candidates,"
        " applied, decided_at) VALUES (%s, %s, (SELECT COALESCE(max(seq), 0) + 1 FROM hub.access_decision"
        " WHERE session_id = %s), %s, %s, 'start', NULL, 'model_access_unavailable', %s::jsonb, true, %s)",
        new_id(),
        session,
        session,
        desk.org,
        device,
        json.dumps(candidates),
        desk.hub.clock(),
    )


def failed_without_access(
    desk: Desk, reasons: list[str | None], cause: str, *, refusal: str = "unreadable"
) -> tuple[str, str]:
    """A new task whose main session fails at its start without a model access (`cause`) after the decision `reasons`
    (`no_access`); the session and its device."""
    _task, session = desk.started()
    device = str(desk.session(session)["device_id"])
    actor = device_actor(desk, device)
    desk.walk(session, "vm_assigning", "vm_ready", device=actor)
    no_access(desk, session, device, reasons, refusal=refusal)
    desk.transition(session, "failed", cause, device=actor)
    return session, device


def attempts(desk: Desk, session: str) -> list[tuple[object, ...]]:
    return desk.rows("SELECT id FROM hub.session WHERE recovery_of = %s", session)


@pytest.mark.parametrize("cause", health.ACCESS_CAUSES)
@pytest.mark.parametrize("refusal", health.DEVICE_REFUSALS)
def test_a_start_without_access_because_of_its_device_counts_and_goes_elsewhere(
    two: Desk, cause: str, refusal: str
) -> None:
    """The device's runner refused the organization's subscription for a reason of the device: the start counts for
    the device, the platform starts the session again although the owner holds no model credential, and the attempt is
    placed on the other device."""
    first, device = failed_without_access(two, ["not_eligible", "runner_refused"], cause, refusal=refusal)
    assert counts(two) == {device: 1}
    attempt = attempt_of(two, first)
    with two.hub.pool.connection() as connection:
        assert health.device_access(connection, first)
        assert health.avoided(connection, attempt) == device
    two.hub.clock.advance(recovery.BACKOFF_SECONDS[0] + 1)
    two.online(two.scene.device)
    two.online(two.scene.other_device)
    assert place(two) == 1
    assert str(two.session(attempt)["device_id"]) == other(two, device).id


@pytest.mark.parametrize(
    "reasons",
    [[], ["used_up"], ["runner_refused", None], ["not_released", "token"], ["not_eligible"]],
    ids=["none-released", "used-up", "one-eligible", "no-device-reason", "not-eligible"],
)
def test_a_start_without_access_for_a_reason_of_its_own_neither_counts_nor_moves(
    two: Desk, reasons: list[str | None]
) -> None:
    """No subscription released, all used up, one eligible (the decision did not exclude everything because of the
    device), or excluded for reasons of the records: no start failure of the device, and no attempt for an owner
    without a model credential, as before. `not_eligible` alone does not count (Review 2 of #1992 at 65f84c2b): the
    access decision also names a record the hub's verdict does not verify so, which fails on every device."""
    first, _device = failed_without_access(two, reasons, "model_access_unavailable")
    assert counts(two) == {}
    assert attempts(two, first) == []
    with two.hub.pool.connection() as connection:
        assert not health.device_access(connection, first)


@pytest.mark.parametrize("refusal", NOT_THE_DEVICE)
def test_a_start_the_runner_refused_for_a_reason_any_device_gives_neither_counts_nor_moves(
    two: Desk, refusal: str
) -> None:
    """Review 2 of #1992 at 65f84c2b: the runner refused the order for a reason that is no fault of the device (an
    expired token, a model the record does not serve, a task that read production logs): no start failure of the
    device."""
    first, _device = failed_without_access(two, ["runner_refused"], "model_access_unavailable", refusal=refusal)
    assert counts(two) == {}
    assert attempts(two, first) == []
    with two.hub.pool.connection() as connection:
        assert not health.device_access(connection, first)


def test_a_refusal_that_ended_before_the_decision_does_not_count(two: Desk) -> None:
    """The decision names `runner_refused`, but the only refusal of the device for that access had ended when the
    decision was made (an older limit of the key): it does not count."""
    _task, session = two.started()
    device = str(two.session(session)["device_id"])
    actor = device_actor(two, device)
    two.walk(session, "vm_assigning", "vm_ready", device=actor)
    no_access(two, session, device, ["runner_refused"])
    two.execute(
        "UPDATE hub.access_limit SET at = at - interval '1 hour', until = at - interval '30 minutes'"
        " WHERE device_id = %s",
        device,
    )
    two.transition(session, "failed", "model_access_unavailable", device=actor)
    assert counts(two) == {}


def test_a_decision_on_another_device_does_not_count_for_this_one(two: Desk) -> None:
    """The newest decision must have been made on the session's own device."""
    _task, session = two.started()
    device = str(two.session(session)["device_id"])
    actor = device_actor(two, device)
    two.walk(session, "vm_assigning", "vm_ready", device=actor)
    no_access(two, session, other(two, device).id, ["runner_refused"])
    two.transition(session, "failed", "model_access_unavailable", device=actor)
    assert counts(two) == {}
    assert attempts(two, session) == []


def test_the_device_list_shows_a_device_whose_starts_keep_failing(two: Desk) -> None:
    """`start_failures` of every row of `GET /v1/orgs/{org}/devices`: the count of the window and `failing` from the
    threshold on - the incident's device stands out in the list like a device short of capacity."""
    two.offline(two.scene.other_device)
    devices = {
        failed_without_access(two, ["runner_refused"], "combination_unavailable")[1]
        for _ in range(health.FAILING_THRESHOLD)
    }
    [failing] = devices
    with two.hub.pool.connection() as connection:
        found = org_devices(
            connection,
            UUID(two.org),
            two.hub.clock(),
            30,
            user=UUID(two.scene.writer.id),
            window=device_window(None, None),
        )
    rows = {row["device_id"]: row["start_failures"] for row in found["devices"]}
    assert rows[failing] == {
        "count": health.FAILING_THRESHOLD,
        "failing": True,
        "threshold": health.FAILING_THRESHOLD,
        "window_seconds": health.START_WINDOW_SECONDS,
    }
    assert rows[other(two, failing).id]["failing"] is False
    two.hub.clock.advance(health.START_WINDOW_SECONDS + 1)
    with two.hub.pool.connection() as connection:
        assert health.failures(connection, two.hub.clock(), [failing]) == {}


def test_the_state_of_the_device_lists_follows_the_threshold() -> None:
    assert health.state_json(health.FAILING_THRESHOLD - 1)["failing"] is False
    assert health.state_json(health.FAILING_THRESHOLD)["failing"] is True
    assert health.state_json(0) == {
        "count": 0,
        "failing": False,
        "threshold": health.FAILING_THRESHOLD,
        "window_seconds": health.START_WINDOW_SECONDS,
    }


def test_the_refusal_time_is_a_timedelta() -> None:
    """`refuse` above writes the end the hub writes (`limits.refuse`)."""
    assert isinstance(limits.RUNNER_REFUSED_TIME, timedelta)
