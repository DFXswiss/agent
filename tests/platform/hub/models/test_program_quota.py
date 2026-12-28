"""U-HUB-models (KONZEPT E-73, ADR-818 section 6, owner decision of 2026-12-14): the readings of the second agent
program's own subscription login (`quota` with `family`) are kept with that record (`hub.subscription_quota`,
`agent_hub.subscriptions.store.store_family_reading`), never in the first program's windows, and its own step
(`agent_hub.models.access.program_step`) is used up by them exactly as the first program's own subscription is by its
readings (`own_step`); the hub decides again for the sessions on that record (its ID is the access key)."""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from agent_hub.central import store as central_store
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.models import access, limits, pending
from agent_hub.models import outbox as models_outbox
from agent_hub.models.access import Order
from agent_hub.outbox.bodies import QuotaBody
from agent_hub.scheduler import settings
from agent_hub.subscriptions import accounts, store
from agent_hub.usage import binding, polling
from tests.platform.hub.conftest import SWITCHED_OFF
from tests.platform.hub.models.support import Keys, own_record
from tests.platform.hub.models.test_access import _decide, _limit, _log, _session
from tests.platform.hub.models.test_program_limits import FAMILY, _now, _pinned, _record
from tests.platform.hub.orgs.support import Actor

FETCHED = "2026-12-16T12:00:00.000Z"
OWNER = "0193000a-0000-7000-8000-00000000000a"
SECOND = "openai_subscription"
RECORD = "01930060-0000-7000-8000-000000000060"


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The test hub's configuration bound for the decision and for the `quota` handler (`agent_hub.usage.binding`):
    both read its feature switches (`multi_agent` on in the test hub)."""
    settings.bind(keys.hub.config)
    binding.bind(keys.hub.config)
    yield
    binding.unbind()
    settings.unbind()


MEASURES = central_store.FEATURES[central_store.MEASUREMENT]


def announce(keys: Keys, *devices: Actor) -> None:
    """The runner of each device announced `central.measurement` (a central executor's runner announces it with every
    connection; a test client's own announcement replaces the list, so a push announces it again first)."""
    for device in devices:
        keys.execute(
            "UPDATE hub.device SET features = array_append(coalesce(features, '{}'), %s)"
            " WHERE id = %s AND NOT (%s = ANY(coalesce(features, '{}')))",
            MEASURES,
            device.id,
            MEASURES,
        )


def as_central(keys: Keys, monkeypatch: pytest.MonkeyPatch, *devices: Actor) -> None:
    """`devices` are the central executors that take the measurement (`agent_hub.central.store.measuring`): their
    runner announced `central.measurement` (`announce`), and the check of their central certificate
    (`central.store.executors`) names them; no device without arguments. Only the certificate check is replaced, the
    hub's own read of the announced feature and the runner version (`central.store.taking`) runs as in production."""
    announce(keys, *devices)
    named = [UUID(device.id) for device in devices]
    monkeypatch.setattr(central_store, "executors", lambda _connection, _root: list(named))


@pytest.fixture(autouse=True)
def central(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """The device that polls the writer (`meter.low`) is a central executor that takes the measurement: only such a
    device may report the second program's quota (decision of 2026-12-22, variant B). Before that decision these
    tests reported from the same device as a plain runner device."""
    as_central(keys, monkeypatch, keys.bill.meter.low)


def _window(name: str, used: float, resets: str | None) -> dict[str, Any]:
    return {"window": name, "used_percent": used, "resets_at": resets, "severity": None}


def _reading(keys: Keys, *windows: dict[str, Any], unavailable: bool = False, seconds: float = -1) -> Any:
    """Push the writer's reading of the second program's login from the device that polls the writer."""
    body: dict[str, Any] = {
        "owner_id": keys.bill.scene.writer.id,
        "family": FAMILY,
        "fetched_at": format_time(_now(keys) + timedelta(seconds=seconds)),
    }
    if unavailable:
        body["unavailable"] = True
    else:
        body["windows"] = list(windows)
    meter = keys.bill.meter
    meter.desk.online(meter.low)  # the polling device is online at its reading
    announce(keys, meter.low)  # its runner's features; a central executor only while `as_central` names it
    return meter.status("quota", body, meter.low)


def _first_windows(keys: Keys) -> list[str]:
    """The windows kept with the writer's records of the first program."""
    rows = keys.rows(
        "SELECT q.windows FROM hub.subscription_quota q JOIN hub.credential c ON c.id = q.credential_id"
        " WHERE c.owner_id = %s AND c.kind = 'claude_subscription'",
        keys.bill.scene.writer.id,
    )
    return [str(entry["window"]) for (windows,) in rows for entry in windows]


@pytest.mark.parametrize(
    "changes",
    [
        {"limited": {"at": FETCHED, "until": None, "readable": True}},
        {"need": {"cause": "token_expired", "blocker": "manual"}},
        {"family": "claude"},
        {"family": None},
    ],
)
def test_a_reading_of_a_family_names_nothing_of_the_first_programs_records(changes: dict[str, Any]) -> None:
    body = {"owner_id": OWNER, "family": FAMILY, "windows": [_window("five_hour", 1, None)], "fetched_at": FETCHED}
    with pytest.raises(ValidationError):
        QuotaBody.model_validate({**body, **changes})
    assert QuotaBody.model_validate(body).family == FAMILY
    unavailable = {"owner_id": OWNER, "family": FAMILY, "unavailable": True, "fetched_at": FETCHED}
    assert QuotaBody.model_validate(unavailable).windows == []
    named = QuotaBody.model_validate({**body, "subscription_id": RECORD, "account_ref": "a" * 64})  # whose it is
    assert (named.family, str(named.subscription_id), named.account_ref) == (FAMILY, RECORD, "a" * 64)
    with pytest.raises(ValidationError, match="names no account"):
        QuotaBody.model_validate({**unavailable, "account_ref": "a" * 64})


def test_a_reading_is_kept_with_the_record_and_never_in_the_first_programs_windows(keys: Keys) -> None:
    writer = UUID(keys.bill.scene.writer.id)
    keys.bill.meter.subscribe(keys.bill.scene.writer)
    _record(keys, "subscription")
    later = format_time(_now(keys) + timedelta(hours=2))
    assert _reading(keys, _window("five_hour", 42, later), _window("seven_day", 7, None)) == ("ok", None)
    with keys.hub.pool.connection() as connection:
        found = store.reading_of(connection, UUID(own_record(keys, str(writer), FAMILY)))
    assert found is not None
    assert (found["unreadable"], [entry["window"] for entry in found["windows"]]) == (False, ["five_hour", "seven_day"])
    assert _first_windows(keys) == []
    # an older reading changes nothing; an unreadable one replaces it
    assert _reading(keys, _window("five_hour", 99, later), seconds=-60) == ("ok", None)
    with keys.hub.pool.connection() as connection:
        kept = store.reading_of(connection, UUID(own_record(keys, str(writer), FAMILY)))
    assert kept is not None
    assert [entry["used_percent"] for entry in kept["windows"]] == [42, 7]
    assert _reading(keys, unavailable=True, seconds=0) == ("ok", None)
    with keys.hub.pool.connection() as connection:
        found = store.reading_of(connection, UUID(own_record(keys, str(writer), FAMILY)))
    assert found is not None
    assert (found["unreadable"], found["windows"]) == (True, [])
    assert _first_windows(keys) == []


def _of_record(
    keys: Keys,
    record: str,
    used: float | None,
    *,
    owner: str | None = None,
    seconds: float = 0,
    account: str | None = None,
) -> Any:
    """Push the reading of the organization's record `record` (None: refused) from the device that polls it; `account`:
    the account behind it, when the device names one."""
    now = _now(keys)
    body: dict[str, Any] = {
        "owner_id": owner or keys.org,
        "family": FAMILY,
        "subscription_id": record,
        "fetched_at": format_time(now + timedelta(seconds=seconds)),
    }
    if used is None:
        body["unavailable"] = True
    else:
        body["windows"] = [_window("five_hour", used, format_time(now + timedelta(hours=2)))]
    if account is not None:
        body["account_ref"] = account
    keys.bill.meter.desk.online(keys.device)
    announce(keys, keys.device)
    return keys.bill.meter.status("quota", body, keys.device)


def _kept(keys: Keys, table: str) -> dict[str, Any]:
    column = "windows->0->'used_percent'" if table == "subscription_quota" else "reading->'windows'->0->'used_percent'"
    return dict(keys.rows(f"SELECT credential_id::text, {column} FROM hub.{table}"))


@pytest.fixture
def org_records(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str, str]:
    """`(session, its record, another record)` of an organization the scene's device measures and opens records for."""
    from tests.platform.hub.models.test_org_program_records import _sessions  # noqa: PLC0415

    found = _sessions(keys)
    as_central(keys, monkeypatch, keys.bill.meter.low, keys.device)
    return found


def test_each_record_of_an_organization_keeps_its_own_reading(keys: Keys, org_records: tuple[str, str, str]) -> None:
    """The measured defect of 2026-12-27: a further record of the second program never had a reading."""
    _session_id, first, further = org_records
    assert _of_record(keys, further, 60) == ("ok", None)
    assert _kept(keys, "subscription_quota") == {further: 60}
    assert _of_record(keys, first, 20) == ("ok", None)
    assert _kept(keys, "subscription_quota") == {first: 20, further: 60}
    assert _kept(keys, "subscription_sample") == {first: 20, further: 60}
    assert _of_record(keys, further, 90, seconds=-60) == ("ok", None)  # an older reading changes nothing
    assert _kept(keys, "subscription_quota") == {first: 20, further: 60}
    assert _of_record(keys, further, None, seconds=1) == ("ok", None)
    assert keys.rows("SELECT credential_id::text FROM hub.subscription_quota WHERE unreadable") == [(further,)]


def test_a_reading_names_the_account_of_its_own_program_alone(keys: Keys, org_records: tuple[str, str, str]) -> None:
    """HOT-39 for both programs (owner order of 2026-12-27): the account behind a reading of the second program is kept
    with the record it measured, so an own login of the organization's account is a duplicate - of this program, never
    of the first one."""
    _session_id, _first, further = org_records
    writer = keys.bill.scene.writer.id
    _record(keys, "subscription")
    [(own,)] = keys.rows("SELECT id::text FROM hub.credential WHERE owner_id = %s AND kind = %s", writer, SECOND)
    account = "a" * 64
    named = "SELECT account_ref, source FROM hub.subscription_account WHERE credential_id = %s"

    def duplicates(kind: str) -> list[str]:
        with keys.hub.pool.connection() as connection:
            return [str(owner) for owner in accounts.duplicate_owners(connection, kind=kind)]

    assert _of_record(keys, further, 60, account=account) == ("ok", None)
    assert keys.rows(named, further) == [(account, "measured")]
    assert duplicates(SECOND) == []
    with keys.hub.pool.connection() as connection, connection.transaction():
        accounts.measured(connection, UUID(writer), None, account, keys.hub.clock(), kind=SECOND)
    assert keys.rows(named, own) == [(account, "measured")]
    assert (duplicates(SECOND), duplicates("claude_subscription")) == ([writer], [])
    assert _of_record(keys, further, 61, seconds=1, account="b" * 64) == ("ok", None)  # another login since
    assert duplicates(SECOND) == []


def test_the_record_that_is_left_is_measured_on(keys: Keys, org_records: tuple[str, str, str]) -> None:
    """The organization's other record was removed: the device is still elected and the reading is kept."""
    _session_id, first, further = org_records
    keys.execute("DELETE FROM hub.credential WHERE id = %s", first)
    assert _of_record(keys, further, 60) == ("ok", None)
    assert _kept(keys, "subscription_quota") == {further: 60}


def test_a_used_up_record_hands_its_session_to_the_other(keys: Keys, org_records: tuple[str, str, str]) -> None:
    """Several subscriptions serve the sessions: the reading of one at 100 % moves its session to the other one."""
    from tests.platform.hub.models.test_access import _current  # noqa: PLC0415

    session, first, further = org_records
    assert _current(keys, session)[1:4] == ("subscription", "shared", first)
    assert _of_record(keys, first, 100) == ("ok", None)
    assert _current(keys, session)[1:4] == ("subscription", "shared", further)


def test_a_refused_reading_of_a_record_lets_the_hub_decide_its_sessions_again(
    keys: Keys, org_records: tuple[str, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    session, first, _further = org_records
    queued = _spied(monkeypatch)
    assert _of_record(keys, first, None, seconds=-2) == ("ok", None)
    assert queued == []  # a refused reading ends no limit: only a session that waits on the record is decided again
    keys.execute("UPDATE hub.session_access SET wait = '{\"until\": null}' WHERE session_id = %s", session)
    assert _of_record(keys, first, None, seconds=-1) == ("ok", None)
    assert ("reported", [UUID(session)]) in queued
    assert keys.rows("SELECT credential_id::text FROM hub.subscription_quota WHERE unreadable") == [(first,)]


def test_a_record_of_another_owner_or_program_keeps_no_reading(keys: Keys, org_records: tuple[str, str, str]) -> None:
    _record(keys, "subscription")
    [(others,)] = keys.rows(
        "SELECT id::text FROM hub.credential WHERE owner_id = %s AND kind = 'openai_subscription'",
        keys.bill.scene.writer.id,
    )
    for record in (others, RECORD):
        assert _of_record(keys, record, 60) == ("ok", None)
        with keys.hub.pool.connection() as connection:
            assert store.record_keys(connection, UUID(keys.org), f"{FAMILY}_subscription", UUID(record)) == []
    assert _kept(keys, "subscription_quota") == {}
    assert _kept(keys, "subscription_sample") == {}


def test_a_reading_without_the_record_is_dropped(keys: Keys) -> None:
    keys.bill.meter.subscribe(keys.bill.scene.writer)  # the writer is an owner the device polls
    assert _reading(keys, _window("five_hour", 42, None)) == ("ok", None)
    assert keys.rows("SELECT count(*) FROM hub.subscription_quota") == [(0,)]


def _open(keys: Keys, key: str) -> list[tuple[Any, ...]]:
    """The limits of the access `key` no reading ended yet: kind and reason, the mark without a reason first."""
    return keys.rows(
        "SELECT kind, reason FROM hub.access_limit WHERE access_key = %s AND ended_at IS NULL"
        " ORDER BY reason NULLS FIRST",
        key,
    )


def _spied(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    """The decisions a push leaves for after its answer (`agent_hub.models.pending`), in order: `reported` with the
    sessions found, `read` with the accesses read."""
    queued: list[tuple[str, Any]] = []
    reported, served = pending.sessions, pending.accesses

    def spy_reported(connection: Any, effects: Any, sessions: Any, trigger: str, at: Any) -> None:
        queued.extend([("reported", list(sessions))] if sessions else [])
        reported(connection, effects, sessions, trigger, at)

    def spy_read(connection: Any, effects: Any, accesses: Any, trigger: str, at: Any) -> None:
        queued.append(("read", list(accesses)))
        served(connection, effects, accesses, trigger, at)

    monkeypatch.setattr(pending, "sessions", spy_reported)
    monkeypatch.setattr(pending, "accesses", spy_read)
    return queued


def test_with_multi_agent_off_a_reading_is_dropped_like_an_ignored_item(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Condition 3 of the owner decision of 2026-12-14, as the credential routes refuse the second program's kinds:
    while `multi_agent` is off in the hub's bound switches a reading of the family is acknowledged and nothing is
    stored, even for an owner with the record and from the polling device - and neither handler of `quota` acts on
    it (`binding.family_ignored`): no limit of the family's key ends, a free reading's end of a `retry_after` mark nor
    a full reading's end of an `exhausted` mark, and no decision is left, also for a reading from a device that does
    not poll the owner. Switched on again, the same reading is kept, ends those limits and decides again."""
    writer = UUID(keys.bill.scene.writer.id)
    keys.bill.meter.subscribe(keys.bill.scene.writer)
    _record(keys, "subscription")
    codex = _pinned(keys, "subscription")
    key = own_record(keys, str(writer), FAMILY)
    now = _now(keys)
    made = now - timedelta(minutes=1)
    _limit(keys, key, "exhausted", codex, at=made, until=now + timedelta(hours=1))
    _limit(keys, key, "exhausted", codex, at=made, until=now + timedelta(hours=2))
    keys.execute(
        "UPDATE hub.access_limit SET reason = %s WHERE access_key = %s AND until = %s",
        limits.RETRY_AFTER,
        key,
        now + timedelta(hours=2),
    )
    seeded = [("exhausted", None), ("exhausted", limits.RETRY_AFTER)]
    assert _open(keys, key) == seeded
    queued = _spied(monkeypatch)
    decisions = len(_log(keys, codex))

    binding.bind(dataclasses.replace(keys.hub.config, features=SWITCHED_OFF))
    # a free reading from the polling device: it would end the `retry_after` mark
    assert _reading(keys, _window("five_hour", 42, None)) == ("ok", None)
    assert keys.rows("SELECT count(*) FROM hub.subscription_quota") == [(0,)]
    assert _first_windows(keys) == []
    assert _open(keys, key) == seeded
    # a full reading from the polling device: it would end the `exhausted` marks
    full = _window("five_hour", 100, format_time(now + timedelta(hours=3)))
    assert _reading(keys, full, seconds=0) == ("ok", None)
    assert _open(keys, key) == seeded
    # the same reading from a device that does not poll the owner (the low device polls the writer)
    meter = keys.bill.meter
    body = {"owner_id": str(writer), "family": FAMILY, "windows": [full], "fetched_at": format_time(now)}
    assert meter.status("quota", body, meter.high) == ("ok", None)
    assert keys.rows("SELECT count(*) FROM hub.subscription_quota") == [(0,)]
    assert _open(keys, key) == seeded
    assert queued == []
    assert len(_log(keys, codex)) == decisions

    binding.bind(keys.hub.config)
    # switched on: the free reading is kept, ends the `retry_after` mark and decides again for the session on it
    assert _reading(keys, _window("five_hour", 42, None), seconds=0) == ("ok", None)
    with keys.hub.pool.connection() as connection:
        found = store.reading_of(connection, UUID(own_record(keys, str(writer), FAMILY)))
    assert found is not None
    assert [entry["used_percent"] for entry in found["windows"]] == [42]
    assert _open(keys, key) == [("exhausted", None)]
    assert ("reported", [UUID(codex)]) in queued
    assert len(_log(keys, codex)) > decisions
    # and the full reading ends the `exhausted` mark; the device that does not poll the owner is refused again
    assert meter.status("quota", {**body, "fetched_at": format_time(now + timedelta(seconds=1))}, meter.high) == (
        "rejected",
        "forbidden",
    )
    assert _open(keys, key) == [("exhausted", None)]
    assert _reading(keys, full, seconds=1) == ("ok", None)
    assert _open(keys, key) == []


def test_only_the_polling_device_may_report_a_family_reading(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both devices are central executors that take the measurement, so the other one is refused by the election
    (`polling.reads_family`), not by `binding.family_refused`."""
    keys.bill.meter.subscribe(keys.bill.scene.writer)
    _record(keys, "subscription")
    body = {
        "owner_id": keys.bill.scene.writer.id,
        "family": FAMILY,
        "windows": [_window("five_hour", 42, None)],
        "fetched_at": format_time(_now(keys)),
    }
    meter = keys.bill.meter
    meter.desk.online(meter.low)  # the low device polls the writer: the other one may not report
    meter.desk.online(meter.high)
    as_central(keys, monkeypatch, meter.low, meter.high)
    assert meter.status("quota", body, meter.high) == ("rejected", "forbidden")
    assert keys.rows("SELECT count(*) FROM hub.subscription_quota") == [(0,)]


def test_a_family_reading_from_a_device_that_is_no_central_executor_is_refused_and_changes_nothing(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule E-62, decision of 2026-12-22 (variant B): without a central executor the device that polls the writer - a
    device that provides VMs - may not report the second program's quota. Its reading is refused like a report of a
    device that does not poll the owner (`403 forbidden`), from both handlers (`binding.family_refused`): nothing is
    stored, no limit of the family's key ends and no decision is left. The first program's reading from the same
    device is kept as before (its election is unchanged)."""
    as_central(keys, monkeypatch)  # no central executor
    writer = UUID(keys.bill.scene.writer.id)
    keys.bill.meter.subscribe(keys.bill.scene.writer)
    _record(keys, "subscription")
    codex = _pinned(keys, "subscription")
    key = own_record(keys, str(writer), FAMILY)
    now = _now(keys)
    _limit(keys, key, "exhausted", codex, at=now - timedelta(minutes=1), until=now + timedelta(hours=1))
    seeded = _open(keys, key)
    assert seeded == [("exhausted", None)]
    queued = _spied(monkeypatch)
    decisions = len(_log(keys, codex))
    full = _window("five_hour", 100, format_time(now + timedelta(hours=3)))
    assert _reading(keys, full, seconds=0) == ("rejected", "forbidden")
    assert _reading(keys, unavailable=True, seconds=0) == ("rejected", "forbidden")
    assert keys.rows("SELECT count(*) FROM hub.subscription_quota") == [(0,)]
    assert _open(keys, key) == seeded
    assert queued == []
    assert len(_log(keys, codex)) == decisions
    # the first program's reading of the same owner from the same device: kept, as before
    meter = keys.bill.meter
    assert meter.quota(str(writer), _window("five_hour", 12, None), fetched=format_time(now)) == ("ok", None)
    assert _first_windows(keys) == ["five_hour"]
    # the models area's handler refuses it on its own as well (the one predicate both handlers share)
    body = QuotaBody.model_validate(
        {"owner_id": str(writer), "family": FAMILY, "windows": [full], "fetched_at": format_time(now)}
    )
    with keys.hub.pool.connection() as connection:
        item: Any = SimpleNamespace(connection=connection, device=UUID(meter.low.id))
        with pytest.raises(HubError) as refused:
            models_outbox.quota_read(item, body)
    assert refused.value.code == "forbidden"
    assert _open(keys, key) == seeded


def test_a_family_reading_from_a_central_executor_is_kept_and_another_device_is_refused(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a central executor that takes the measurement and is eligible for the writer, the election runs among the
    central executors only: the executor's reading is kept as before; the other device - a device that provides VMs -
    is refused, also when the executor is the larger ID."""
    meter = keys.bill.meter
    as_central(keys, monkeypatch, meter.high)
    writer = UUID(keys.bill.scene.writer.id)
    meter.subscribe(keys.bill.scene.writer)
    _record(keys, "subscription")
    meter.desk.online(meter.low)
    meter.desk.online(meter.high)
    announce(keys, meter.low)  # announcing the feature alone makes no central executor
    body = {"owner_id": str(writer), "family": FAMILY, "windows": [_window("five_hour", 42, None)]}
    assert meter.status("quota", {**body, "fetched_at": format_time(_now(keys))}, meter.low) == (
        "rejected",
        "forbidden",
    )
    assert keys.rows("SELECT count(*) FROM hub.subscription_quota") == [(0,)]
    # both handlers of the item judge it with one read of the measuring executors (`binding.measuring`, rule E-87)
    reads: list[bytes | None] = []
    measuring = central_store.measuring

    def counted(connection: Any, root: bytes | None) -> list[UUID]:
        reads.append(root)
        return measuring(connection, root)

    monkeypatch.setattr(central_store, "measuring", counted)
    assert meter.status("quota", {**body, "fetched_at": format_time(_now(keys))}, meter.high) == ("ok", None)
    assert len(reads) == 1
    with keys.hub.pool.connection() as connection:
        found = store.reading_of(connection, UUID(own_record(keys, str(writer), FAMILY)))
    assert found is not None
    assert [entry["used_percent"] for entry in found["windows"]] == [42]


def test_the_election_of_a_family_reading_names_no_runner_device(keys: Keys) -> None:
    """`polling.reads_family`: no device reads the second program's quota while no central executor takes the
    measurement - the device the first program's election names included -, and among central executors only the
    one the election names."""
    meter = keys.bill.meter
    meter.subscribe(keys.bill.scene.writer)
    _record(keys, "subscription")
    meter.desk.online(meter.low)
    meter.desk.online(meter.high)
    writer = keys.bill.scene.writer.id
    now = keys.hub.clock()
    window = binding.online_window()
    with keys.hub.pool.connection() as connection:
        # the first program's election is unchanged: the low device polls the writer
        assert polling.polls_for(connection, meter.low.id, writer, now, window)
        for device in (meter.low, meter.high):
            assert not polling.reads_family(connection, device.id, writer, now, window)
        for device in (meter.low, meter.high):
            assert not polling.reads_family(connection, device.id, writer, now, window, central=[])
        # a central executor: only it is elected
        assert polling.reads_family(connection, meter.high.id, writer, now, window, central=[meter.high.id])
        assert not polling.reads_family(connection, meter.low.id, writer, now, window, central=[meter.high.id])
        # two central executors: the election among them names the low device, never the other one
        both = [meter.low.id, meter.high.id]
        assert polling.reads_family(connection, meter.low.id, writer, now, window, central=both)
        assert not polling.reads_family(connection, meter.high.id, writer, now, window, central=both)
    assert binding.family_refused(FAMILY, UUID(meter.low.id), [])
    assert binding.family_refused(FAMILY, UUID(meter.low.id), [UUID(meter.high.id)])
    assert not binding.family_refused(FAMILY, UUID(meter.high.id), [UUID(meter.high.id)])
    assert not binding.family_refused(None, UUID(meter.low.id), [])  # the first program's reading: not this rule


def test_the_own_step_is_used_up_by_a_reading_as_the_first_programs(keys: Keys) -> None:
    keys.bill.meter.subscribe(keys.bill.scene.writer)
    _record(keys, "subscription")
    codex, record = _pinned(keys, "subscription"), own_record(keys, keys.bill.scene.writer.id, FAMILY)
    now = _now(keys)
    reset = now + timedelta(hours=3)
    # a reading below 100 % uses nothing up: free with what is left of the window, by the reading one second old
    assert _reading(keys, _window("five_hour", 99.5, format_time(reset))) == ("ok", None)
    with keys.hub.pool.connection() as connection:
        facts = access.facts_of(connection, codex, now, keys.hub.config.platform_root_key)
        assert facts is not None
        step = access.program_step(connection, facts)
        assert step.rank == pytest.approx(0.5)
        assert step == access.Step(access.FREE, key=record, rank=step.rank, measured_at=now - timedelta(seconds=1))
    # a window at 100 %: used up until its reset, as `own_step` reads the first program's own subscription
    assert _reading(keys, _window("five_hour", 100, format_time(reset)), seconds=0) == ("ok", None)
    with keys.hub.pool.connection() as connection:
        assert access.program_step(connection, facts) == access.Step(access.USED_UP, key=record, until=reset)
        # a later end of a limit the hub keeps wins
        latest = now + timedelta(hours=5)
        _limit(keys, record, "exhausted", codex, at=now, until=latest)
        assert access.program_step(connection, facts) == access.Step(access.USED_UP, key=record, until=latest)
        # after the reset the window is free again
        found = access.program_step(connection, dataclasses.replace(facts, now=reset + timedelta(seconds=1)))
        assert found == access.Step(access.USED_UP, key=record, until=latest)


def test_a_used_up_window_without_a_known_reset_is_tried_again_after_the_probe(keys: Keys) -> None:
    keys.bill.meter.subscribe(keys.bill.scene.writer)
    _record(keys, "subscription")
    codex, record = _pinned(keys, "subscription"), own_record(keys, keys.bill.scene.writer.id, FAMILY)
    now = _now(keys)
    assert _reading(keys, _window("seven_day", 100, None), seconds=0) == ("ok", None)
    with keys.hub.pool.connection() as connection:
        facts = access.facts_of(connection, codex, now, keys.hub.config.platform_root_key)
        assert facts is not None
        found = access.program_step(connection, facts)
    again = access.recheck(now, limits.PROBE, facts.waiting)
    assert found == access.Step(access.USED_UP, key=record, until=again, probe=True)


def test_a_reading_is_read_under_the_familys_key_only(keys: Keys) -> None:
    """A reading of the family's login is a reading of its own key (`agent_hub.models.outbox.quota_read`): one that
    shows the subscription used up ends a streak mark made before it there (`limits.read`, its windows now say until
    when), and never one of the first program's own key; the session is decided again on it."""
    keys.bill.meter.subscribe(keys.bill.scene.writer)
    _record(keys, "subscription")
    codex = _pinned(keys, "subscription")
    writer = keys.bill.scene.writer.id
    now = _now(keys)
    until = now + timedelta(hours=1)
    reset = now + timedelta(hours=2)
    for key in (own_record(keys, writer), own_record(keys, writer, FAMILY)):
        _limit(keys, key, "exhausted", codex, at=now - timedelta(minutes=1), until=until)
    assert _reading(keys, _window("five_hour", 100, format_time(reset)), seconds=0) == ("ok", None)
    with keys.hub.pool.connection() as connection:
        held = limits.active(connection, [own_record(keys, writer), own_record(keys, writer, FAMILY)], now)
    assert held.get(own_record(keys, str(writer), FAMILY), []) == []
    assert [limit.kind for limit in held.get(own_record(keys, writer), [])] == ["exhausted"]
    # a new pinned session waits on the used-up record until the reading's reset (`test_program_limits`, the end of
    # `test_the_second_programs_own_step_reads_the_limits_of_its_record`, for a streak mark)
    fresh = _session(keys)
    keys.execute(
        "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
        " SELECT task_id, 'codex-app-server', %s, 'subscription', %s FROM hub.session WHERE id = %s",
        FAMILY,
        now,
        fresh,
    )
    kept = Order("subscription", "own", own_record(keys, writer, FAMILY), reset)
    assert _decide(keys, fresh, now, applied=True) == kept
