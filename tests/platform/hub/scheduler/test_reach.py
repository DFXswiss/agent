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
from uuid import UUID

import pytest

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.crypto.ids import uuid7
from agent_hub.models import limits
from agent_hub.scheduler import health, load, reach
from agent_hub.scheduler.core import NO_SUBSCRIPTION, NoPlacement, Placement, choose
from agent_hub.sessions import recovery
from agent_hub.workgroups.read import device_window, org_devices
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
    found = choose([replace(dev(A, load=10), reaches=False), dev(B, load=60, free=0, total=8)], now=NOW)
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


def refuse(desk: Desk, key: str, device: str) -> None:
    """The runner of `device` refused the record `key` now (`limits.refuse`): no access there until
    `limits.RUNNER_REFUSED_TIME` has passed."""
    now = desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, at, until, org_id, session_id, device_id, created_at)"
        " VALUES (%s, %s, 'runner_refused', %s, %s, %s, %s, %s, %s)",
        uuid7(),
        key,
        now,
        now + limits.RUNNER_REFUSED_TIME,
        desk.org,
        new_id(),
        device,
        now,
    )


def lacking(desk: Desk, found: reach.Subscriptions) -> set[str]:
    devices = [desk.scene.device.id, desk.scene.other_device.id]
    with desk.hub.pool.connection() as connection:
        return reach.lacking(connection, devices, found, desk.hub.clock())


def test_a_device_whose_runner_refused_the_only_subscription_lacks_one(two: Desk) -> None:
    """Both devices hold the owner's key; the runner of one refused the owner's subscription: that one lacks a
    subscription while the refusal holds, and opens it again once the refusal ended."""
    own = reach.Subscriptions(released=(), own=two.scene.writer.id)
    assert lacking(two, own) == set()
    refuse(two, limits.own_key(two.scene.writer.id), two.scene.device.id)
    assert lacking(two, own) == {two.scene.device.id}
    two.hub.clock.advance(int(limits.RUNNER_REFUSED_TIME.total_seconds()) + 1)
    assert lacking(two, own) == set()


def test_a_device_without_the_key_of_the_records_owner_lacks_one(two: Desk) -> None:
    """A released record of an owner neither device holds the key of (no user of the organization): no device opens
    it. A second record a device opens is enough, and a refusal of one record leaves the other."""
    stranger = reach.Subscriptions(released=((str(uuid7()), new_id()),), own=None)
    assert lacking(two, stranger) == {two.scene.device.id, two.scene.other_device.id}
    record = str(uuid7())
    both = reach.Subscriptions(released=(*stranger.released, (record, two.scene.writer.id)), own=None)
    assert lacking(two, both) == set()
    refuse(two, record, two.scene.other_device.id)
    assert lacking(two, both) == {two.scene.other_device.id}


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
    of an author its reader rule does not accept) whenever it fetches it - before any order. It lacks the record while
    it said so within the window and since the record's current version; a new version, or the end of the window
    without a new refusal, gives it back."""
    writer = two.scene.writer.id
    record = stored(two, writer)
    found = reach.Subscriptions(released=((record, writer),), own=None)
    assert lacking(two, found) == set()
    rejected(two, two.scene.device.id, record)
    assert lacking(two, found) == {two.scene.device.id}
    two.hub.clock.advance(1)
    two.execute("UPDATE hub.credential SET updated_at = %s WHERE id = %s", two.hub.clock(), record)
    assert lacking(two, found) == set()
    rejected(two, two.scene.device.id, record)
    assert lacking(two, found) == {two.scene.device.id}
    two.hub.clock.advance(reach.REJECTED_SECONDS + 1)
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


def test_a_session_on_the_default_access_may_run_on_a_subscription(two: Desk) -> None:
    """`auto` (no setting) walks the subscriptions; so the reach is judged for a session of an owner without one, also
    for a task the hub does not know (yet): its owner's setting decides."""
    with two.hub.pool.connection() as connection:
        assert reach.needs(connection, None, two.scene.writer.id)
        assert reach.needs(connection, new_id(), two.scene.writer.id)
        task, _session = two.started()
        assert reach.needs(connection, task, two.scene.writer.id)


@pytest.mark.parametrize(("setting", "needed"), [("api_key", False), ("platform", False), ("subscription", True)])
def test_the_owners_access_setting_decides_whether_a_subscription_is_needed(
    two: Desk, monkeypatch: pytest.MonkeyPatch, setting: str, needed: bool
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
    refuse(two, limits.own_key(writer), two.scene.device.id)
    monkeypatch.setattr(reach, "subscriptions", lambda _connection, _org, _owner: reach.Subscriptions((), writer))
    found = [replace(dev(A), device_id=two.scene.device.id), replace(dev(B), device_id=two.scene.other_device.id)]
    with two.hub.pool.connection() as connection:
        assert reach.needs(connection, task, writer) is needed
        assert reach.needs(connection, None, writer) is needed
        judged = load.with_reach(connection, found, two.wg, writer, task=task, now=two.hub.clock())
    assert [item.reaches for item in judged] == ([False, True] if needed else [True, True])


def test_a_new_session_is_not_placed_on_the_device_whose_runner_refused_every_subscription(
    two: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The incident end to end: the owner's subscription is the one the session may run on, and the runner of one
    device refused it there. Every new task goes to the other device, and the placement log names why; when the
    other device goes away, the session is placed on the refusing device again (nothing waits that waited not
    before)."""
    writer = two.scene.writer.id
    monkeypatch.setattr(reach, "subscriptions", lambda _connection, _org, _owner: reach.Subscriptions((), writer))
    refused = two.scene.device.id
    refuse(two, limits.own_key(writer), refused)
    caplog.set_level(logging.INFO)
    for _ in range(3):
        _task, session = two.started()
        assert str(two.session(session)["device_id"]) == two.scene.other_device.id
    assert any(f"{refused}:{NO_SUBSCRIPTION}" in record.getMessage() for record in caplog.records)
    two.offline(two.scene.other_device)
    _task, session = two.started()
    assert str(two.session(session)["device_id"]) == refused


def test_the_reach_is_not_judged_for_a_single_candidate_or_without_an_owner(two: Desk) -> None:
    found = [dev(A), dev(B)]
    with two.hub.pool.connection() as connection:
        now = two.hub.clock()
        assert load.with_reach(connection, found, two.wg, None, task=None, now=now) == found
        assert load.with_reach(connection, found[:1], two.wg, two.scene.writer.id, task=None, now=now) == found[:1]


# --- a start without a model access because of its device (hub database) ---


def no_access(desk: Desk, session: str, device: str, reasons: list[str | None]) -> None:
    """The session's newest access decision on `device`: no access, with one candidate per reason (None: eligible)."""
    candidates = [
        {
            "key": str(uuid7()),
            "source": "shared",
            "eligible": reason is None,
            "reason": reason,
            "free": None,
            "measured_at": None,
            "placements": 0,
            "rank": None,
        }
        for reason in reasons
    ]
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


def failed_without_access(desk: Desk, reasons: list[str | None], cause: str) -> tuple[str, str]:
    """A new task whose main session fails at its start without a model access (`cause`) after the decision `reasons`;
    the session and its device."""
    _task, session = desk.started()
    device = str(desk.session(session)["device_id"])
    actor = device_actor(desk, device)
    desk.walk(session, "vm_assigning", "vm_ready", device=actor)
    no_access(desk, session, device, reasons)
    desk.transition(session, "failed", cause, device=actor)
    return session, device


def attempts(desk: Desk, session: str) -> list[tuple[object, ...]]:
    return desk.rows("SELECT id FROM hub.session WHERE recovery_of = %s", session)


@pytest.mark.parametrize("cause", health.ACCESS_CAUSES)
def test_a_start_without_access_because_of_its_device_counts_and_goes_elsewhere(two: Desk, cause: str) -> None:
    """The device does not hold the key of one record and its runner refused the other: the start counts for the
    device, the platform starts the session again although the owner holds no model credential, and the attempt is
    placed on the other device."""
    first, device = failed_without_access(two, ["not_eligible", "runner_refused"], cause)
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
    [[], ["used_up"], ["not_eligible", None], ["not_released", "token"]],
    ids=["none-released", "used-up", "one-eligible", "no-device-reason"],
)
def test_a_start_without_access_for_a_reason_of_its_own_neither_counts_nor_moves(
    two: Desk, reasons: list[str | None]
) -> None:
    """No subscription released, all used up, one eligible (the decision did not exclude everything because of the
    device), or excluded for reasons of the records: no start failure of the device, and no attempt for an owner
    without a model credential, as before."""
    first, _device = failed_without_access(two, reasons, "model_access_unavailable")
    assert counts(two) == {}
    assert attempts(two, first) == []
    with two.hub.pool.connection() as connection:
        assert not health.device_access(connection, first)


def test_a_decision_on_another_device_does_not_count_for_this_one(two: Desk) -> None:
    """The newest decision must have been made on the session's own device."""
    _task, session = two.started()
    device = str(two.session(session)["device_id"])
    actor = device_actor(two, device)
    two.walk(session, "vm_assigning", "vm_ready", device=actor)
    no_access(two, session, other(two, device).id, ["not_eligible"])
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
