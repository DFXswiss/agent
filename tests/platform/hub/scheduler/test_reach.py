"""U-HUB-scheduler (reach), task 01a29cae: the incident of 2026-12-22, when the hub placed every new session on one
device that could open none of the organization's subscriptions and each failed at once.

- A device that opens no subscription the session may run on is no candidate while another candidate opens one
  (`agent_hub.scheduler.reach`, `agent_hub.scheduler.load.with_reach`, point 2a of `agent_hub.scheduler.core`).
- A start without a model access because of the device counts as a start failure of the device, its attempt goes to
  another device, and the device lists show the count (`agent_hub.scheduler.health`, `agent_hub.sessions.recovery`)."""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.credentials import eligibility
from agent_hub.credentials.eligibility import owners_by_device
from agent_hub.crypto.ids import uuid7
from agent_hub.models import limits
from agent_hub.scheduler import health, load, reach
from agent_hub.scheduler.core import NO_SUBSCRIPTION, Capacity, NoPlacement, Placement, choose
from agent_hub.sessions import recovery
from agent_hub.workgroups.read import device_window, org_devices
from agent_runner.model import orders
from tests.platform.hub.device.support import org_device_scene
from tests.platform.hub.orgs.support import World, new_id
from tests.platform.hub.scheduler.test_core import NOW, A, B, dev
from tests.platform.hub.scheduler.test_health import attempt_of, counts, device_actor, other, place
from tests.platform.hub.tasks.support import Desk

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


def reconnected(desk: Desk, device: str) -> None:
    """The device connects anew (an updated runner restarts and connects): its refusals before are no longer its."""
    desk.hub.clock.advance(1)
    desk.execute("UPDATE hub.device_presence SET connected_at = %s WHERE device_id = %s", desk.hub.clock(), device)


def lacking(desk: Desk, found: reach.Subscriptions) -> set[str]:
    devices = [desk.scene.device.id, desk.scene.other_device.id]
    with desk.hub.pool.connection() as connection:
        return reach.lacking(connection, devices, found, desk.hub.clock())


def test_a_device_whose_runner_refused_the_only_subscription_lacks_one(two: Desk) -> None:
    """Both devices hold the owner's key; the runner of one refused an order of the owner's own subscription: that one
    lacks it after the limit's time as well (Review 1 of #1992 at b07cbe5d: a device taken out gets no order again),
    until the owner stores a new version of the record or the device connects anew."""
    writer, device = two.scene.writer.id, two.scene.device.id
    own_record(two, writer, reach.OWN_SUBSCRIPTION)
    own = reach.Subscriptions(released=(), own=writer)
    assert lacking(two, own) == set()
    refuse(two, limits.own_key(writer), device)
    assert lacking(two, own) == {device}
    two.hub.clock.advance(int(limits.RUNNER_REFUSED_TIME.total_seconds()) + 3600)
    assert lacking(two, own) == {device}
    two.execute("UPDATE hub.credential SET updated_at = %s WHERE owner_id = %s AND is_primary", two.hub.clock(), writer)
    assert lacking(two, own) == set()
    refuse(two, limits.own_key(writer), device)
    assert lacking(two, own) == {device}
    reconnected(two, device)
    assert lacking(two, own) == set()


def test_a_device_whose_runner_rejects_the_owners_own_record_lacks_it(two: Desk) -> None:
    """The runner refuses the owner's own record when it fetches it (`agent_runner.credentials.cache.fetch`, target
    `<owner>:<kind>`): the device lacks it within the window, since the record's version and the connection."""
    writer, device = two.scene.writer.id, two.scene.device.id
    own_record(two, writer, reach.OWN_SUBSCRIPTION)
    own = reach.Subscriptions(released=(), own=writer)
    rejected(two, device, f"{writer}:{reach.OWN_SUBSCRIPTION}")
    assert lacking(two, own) == {device}
    two.hub.clock.advance(reach.REJECTED_SECONDS + 1)
    assert lacking(two, own) == set()
    rejected(two, device, f"{writer}:{reach.OWN_SUBSCRIPTION}")
    reconnected(two, device)
    assert lacking(two, own) == set()


def test_a_device_without_the_key_of_the_records_owner_lacks_one(two: Desk) -> None:
    """A released record of an owner neither device holds the key of (no user of the organization): no device opens
    it. A second record a device opens is enough, and a refusal of one record leaves the other."""
    stranger = reach.Subscriptions(released=((str(uuid7()), new_id()),), own=None)
    assert lacking(two, stranger) == {two.scene.device.id, two.scene.other_device.id}
    record = stored(two, two.scene.writer.id)
    both = reach.Subscriptions(released=(*stranger.released, (record, two.scene.writer.id)), own=None)
    assert lacking(two, both) == set()
    refuse(two, record, two.scene.other_device.id, version=1)
    assert lacking(two, both) == {two.scene.other_device.id}


def test_a_refused_order_of_a_record_holds_until_a_new_version_or_a_new_connection(two: Desk) -> None:
    """Review 1 of #1992: a device taken out gets no order, so the refusal of an order of a released record must not
    end by its time - else the next session goes back to the device and fails. It holds while the record's current
    version is the refused one and the device has not connected anew; a refusal of an older version counts no more."""
    writer, other = two.scene.writer.id, two.scene.other_device.id
    record = stored(two, writer)
    found = reach.Subscriptions(released=((record, writer),), own=None)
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


@pytest.mark.parametrize("reason", NOT_THE_DEVICE)
def test_a_refusal_any_device_would_make_takes_no_device_out(two: Desk, reason: str) -> None:
    """Review 2 of #1992 at 65f84c2b: an expired token, a model the record does not serve or a task that read
    production logs fails on every device - such a refusal of an order, of a released record or of the owner's own
    one, leaves the device a candidate; a refusal for a reason of the device takes it out."""
    writer, device = two.scene.writer.id, two.scene.device.id
    record = stored(two, writer)
    released = reach.Subscriptions(released=((record, writer),), own=None)
    own_record(two, writer, reach.OWN_SUBSCRIPTION)
    own = reach.Subscriptions(released=(), own=writer)
    refuse(two, record, device, version=1, reason=reason)
    refuse(two, limits.own_key(writer), device, reason=reason)
    assert lacking(two, released) == set()
    assert lacking(two, own) == set()
    for found in health.DEVICE_REFUSALS:
        assert found not in NOT_THE_DEVICE
    refuse(two, record, device, version=1, reason="missing")
    refuse(two, limits.own_key(writer), device, reason="unreadable")
    assert lacking(two, released) == {device}
    assert lacking(two, own) == {device}


def stored(desk: Desk, owner: str) -> str:
    """A further subscription record of `owner` as the hub keeps it (its contents do not matter here)."""
    record = str(uuid7())
    desk.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
        " created_at, is_primary) VALUES (%s, %s, 'claude_subscription', 1, 1, '{}', %s, %s, %s, %s, false)",
        record,
        owner,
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


def test_a_device_whose_runner_rejects_the_record_lacks_it(two: Desk) -> None:
    """The incident's case: the device holds the key, but its runner refuses the record itself (`wrap_unauthorized`
    of an author its reader rule does not accept) whenever it fetches it - before any order, and again and again. It
    lacks the record while it said so within the window, since the record's current version and since its current
    connection; the end of the window without a new refusal, a new version or a new connection gives it back."""
    writer, device = two.scene.writer.id, two.scene.device.id
    record = stored(two, writer)
    found = reach.Subscriptions(released=((record, writer),), own=None)
    assert lacking(two, found) == set()
    rejected(two, device, record)
    assert lacking(two, found) == {device}
    two.hub.clock.advance(reach.REJECTED_SECONDS + 1)
    assert lacking(two, found) == set()
    rejected(two, device, record)
    assert lacking(two, found) == {device}
    two.hub.clock.advance(1)
    two.execute("UPDATE hub.credential SET updated_at = %s WHERE id = %s", two.hub.clock(), record)
    assert lacking(two, found) == set()
    rejected(two, device, record)
    assert lacking(two, found) == {device}
    reconnected(two, device)
    assert lacking(two, found) == set()


def test_nothing_lacks_without_a_subscription_to_open(two: Desk) -> None:
    assert lacking(two, reach.Subscriptions(released=(), own=None)) == set()


def test_a_device_that_reports_token_files_opens_one(two: Desk) -> None:
    """The access decision may serve a session on such a device from the operator's token files, which this check
    does not judge: it never lacks a subscription. An empty snapshot is no file."""
    stranger = reach.Subscriptions(released=((str(uuid7()), new_id()),), own=None)
    device = two.scene.device.id
    for snapshot in ([], [{"name": "max-01"}]):
        two.execute(
            "INSERT INTO hub.operator_quota (device_id, at, snapshot, received_at) VALUES (%s, %s, %s::jsonb, %s)"
            " ON CONFLICT (device_id) DO UPDATE SET snapshot = EXCLUDED.snapshot",
            device,
            two.hub.clock(),
            json.dumps(snapshot),
            two.hub.clock(),
        )
        expected = {two.scene.other_device.id} | (set() if snapshot else {device})
        assert lacking(two, stranger) == expected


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
        assert reach.preference(connection, None, writer) == reach.AUTO
        assert reach.preference(connection, new_id(), writer) == reach.AUTO
        task, _session = two.started()
        # the new task is pinned to the first program's combination, whose access kind holds while the pin does
        # (`pinning.effective`): a subscription either way
        assert reach.preference(connection, task, writer) in reach.SUBSCRIPTION_KINDS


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


def test_the_subscriptions_name_the_owners_own_records(two: Desk) -> None:
    """The owner's own subscription always, the own API key only for `auto` (its walk takes it before the
    organization's subscriptions); none of them without a record."""
    writer = two.scene.writer.id
    with two.hub.pool.connection() as connection:
        assert reach.subscriptions(connection, two.org, writer, auto=True) == reach.Subscriptions((), None, None)
    own_record(two, writer, reach.OWN_API_KEY)
    own_record(two, writer, reach.OWN_SUBSCRIPTION)
    with two.hub.pool.connection() as connection:
        assert reach.subscriptions(connection, two.org, writer, auto=True) == reach.Subscriptions((), writer, writer)
        assert reach.subscriptions(connection, two.org, writer, auto=False) == reach.Subscriptions((), writer, None)


def test_an_auto_session_on_its_owners_api_key_is_served_by_a_device_without_the_organizations_records(
    two: Desk,
) -> None:
    """Review 1 of #1992: the walk of `auto` takes the owner's own API key before the organization's subscriptions, so a
    device that opens the owner's key serves such a session whatever it opens of the organization's records; it lacks
    one only while its runner refused the API key too."""
    writer, device = two.scene.writer.id, two.scene.device.id
    record = stored(two, writer)
    own_record(two, writer, reach.OWN_API_KEY)
    refuse(two, record, device, version=1)
    key = reach.Subscriptions(released=((record, writer),), own=None, api_key=writer)
    assert lacking(two, key) == set()
    refuse(two, limits.own_api_key(writer), device)
    assert lacking(two, key) == {device}


@pytest.mark.parametrize(
    ("setting", "walked"), [("api_key", None), ("platform", None), ("subscription", "subscription")]
)
def test_the_owners_access_setting_decides_whether_a_subscription_is_needed(
    two: Desk, monkeypatch: pytest.MonkeyPatch, setting: str, walked: str | None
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
    monkeypatch.setattr(reach, "subscriptions", lambda *_args, **_options: reach.Subscriptions((), writer))
    found = [replace(dev(A), device_id=two.scene.device.id), replace(dev(B), device_id=two.scene.other_device.id)]
    with two.hub.pool.connection() as connection:
        assert reach.preference(connection, task, writer) == walked
        assert reach.preference(connection, None, writer) == walked
        judged = load.with_reach(connection, found, two.wg, writer, task=task, now=two.hub.clock())
    assert [item.reaches for item in judged] == ([True, True] if walked is None else [False, True])


def test_a_new_session_is_not_placed_on_the_device_whose_runner_refused_every_subscription(
    two: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The incident end to end: the owner's subscription is the one the session may run on, and the runner of one
    device refused it there. Every new task goes to the other device, and the placement log names why; when the
    other device goes away, the session is placed on the refusing device again (the rule never waits for a device
    that is not there)."""
    writer = two.scene.writer.id
    monkeypatch.setattr(reach, "subscriptions", lambda *_args, **_options: reach.Subscriptions((), writer))
    refused = two.scene.device.id
    own_record(two, writer, reach.OWN_SUBSCRIPTION)
    refuse(two, limits.own_key(writer), refused)
    caplog.set_level(logging.INFO)
    for _ in range(3):
        _task, session = two.started()
        assert str(two.session(session)["device_id"]) == two.scene.other_device.id
    assert any(f"{refused}:{NO_SUBSCRIPTION}" in record.getMessage() for record in caplog.records)
    two.offline(two.scene.other_device)
    _task, session = two.started()
    assert str(two.session(session)["device_id"]) == refused


def test_the_placement_asks_only_the_chosen_device_while_it_opens_one(
    two: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`load.choose_reaching` (Review 1 of #1992 at 7b2fefb2): the device `choose` picks is asked alone; only when it
    opens none are all candidates judged and the choice made again. Nothing is asked for a decision without a device,
    without an owner, or for a session that needs no subscription."""
    writer = two.scene.writer.id
    device, other_device = two.scene.device.id, two.scene.other_device.id
    monkeypatch.setattr(reach, "subscriptions", lambda *_args, **_options: reach.Subscriptions((), writer))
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


def test_a_reach_judged_before_the_lock_is_not_judged_again_under_it(
    two: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-3361: with what `load.reached_ahead` found, `load.choose_reaching` makes the same choice and asks no device;
    a candidate that was not asked then has all of them asked now."""
    writer = two.scene.writer.id
    device, other_device = two.scene.device.id, two.scene.other_device.id
    monkeypatch.setattr(reach, "subscriptions", lambda *_args, **_options: reach.Subscriptions((), writer))
    own_record(two, writer, reach.OWN_SUBSCRIPTION)
    found = [replace(dev(A, load=10), device_id=device), replace(dev(B, load=60), device_id=other_device)]
    both = frozenset({device, other_device})
    task, _session = two.started()

    def chosen(connection: Any, ahead: load.Reached | None) -> str:
        decision = load.choose_reaching(connection, found, two.wg, writer, task=task, now=NOW, ahead=ahead)
        assert isinstance(decision, Placement)
        return decision.device_id

    with two.hub.pool.connection() as connection:
        fine = load.reached_ahead(connection, found, two.wg, writer, task=task, now=NOW)
        unjudged = load.reached_ahead(connection, found, two.wg, None, task=None, now=NOW)
        assert fine == unjudged == load.Reached(both, frozenset())
        refuse(two, limits.own_key(writer), device)
        refused = load.reached_ahead(connection, found, two.wg, writer, task=task, now=NOW)
        assert refused == load.Reached(both, frozenset({device}))
        with monkeypatch.context() as patched:
            patched.setattr(reach, "lacking", lambda *_args: pytest.fail("asked under the lock"))
            assert chosen(connection, fine) == device
            assert chosen(connection, refused) == other_device
        assert chosen(connection, load.Reached(frozenset({device}), frozenset())) == other_device
        assert chosen(connection, None) == other_device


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
