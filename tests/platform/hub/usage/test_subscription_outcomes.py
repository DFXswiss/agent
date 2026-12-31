"""U-HUB-usage, ADR-1892 section 6d: a subscription is listed only with the outcome of its measurement - a reading, a
refused reading or a failure with its cause - for both agent programs (`agent_hub.subscriptions.outcomes`). No answer
knows a state "not measured yet": a record without an outcome is in no list and no figure, its route by ID serves it,
and one no device reported about in time gets the hub's own cause."""

from __future__ import annotations

import secrets
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub import signals
from agent_hub.central import store as central_store
from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.subscriptions import accounts, addresses, hours, jobs, outcomes, store, summary, usage
from agent_hub.subscriptions import history as samples
from agent_hub.subscriptions.shared import Shared, usable_by
from agent_hub.usage import outbox as usage_outbox
from tests.platform.hub.kept import history
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.usage.support import PROGRAMS, Meter, window

CLAUDE, PROGRAM = "claude_subscription", "openai_subscription"


def _record(meter: Meter, owner: Actor, kind: str = CLAUDE, *, primary: bool = False, further: bool = False) -> str:
    record = new_id()
    meter.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
        " created_at, is_primary) VALUES (%s, %s, %s, 1, 1, 'h', %s, %s, %s, %s, %s)",
        record,
        owner.id,
        kind,
        secrets.token_bytes(32),
        secrets.token_bytes(64),
        meter.hub.clock(),
        meter.hub.clock(),
        (primary or kind == PROGRAM) and not further,  # without either a second-program record is the primary one
    )
    return record


def _listed(owner: Actor) -> dict[str, dict[str, Any]]:
    response = owner.browser.get("/v1/me/subscriptions")
    assert response.status_code == 200, response.text
    return {item["id"]: item for item in response.json()["subscriptions"]}


def _failure(owner: Actor, cause: str, at: str, record: str | None = None, **extra: str) -> dict[str, Any]:
    named = {} if record is None else {"subscription_id": record}
    return {"owner_id": owner.id, **named, **extra, "failure": cause, "fetched_at": at}


def outcomes_of(meter: Meter, record: str) -> dict[str, Any] | None:
    with meter.hub.pool.connection() as connection:
        return outcomes.failures(connection, [record]).get(UUID(record))


def _pending(meter: Meter, *records: str) -> set[str]:
    with meter.hub.pool.connection() as connection:
        return {str(item) for item in outcomes.pending(connection, records)}


def test_a_record_is_listed_only_with_an_outcome(meter: Meter) -> None:
    writer = meter.scene.writer
    own, read, failed = _record(meter, writer, primary=True), _record(meter, writer), _record(meter, writer)
    assert _listed(writer) == {}
    assert _pending(meter, own, read, failed) == {own, read, failed}
    at = meter.time(-3)
    body = {**meter.quota_body(writer.id, window("seven_day", 12), fetched=at), "subscription_id": read}
    assert meter.status("quota", body, meter.low) == ("ok", None)
    assert set(_listed(writer)) == {read}
    assert meter.status("quota", _failure(writer, "unreachable", at, failed), meter.low) == ("ok", None)
    assert meter.status("quota", _failure(writer, "rate_limited", at), meter.low) == ("ok", None)  # the own one
    listed = _listed(writer)
    assert {key: (item["reading"] is None, item.get("failure")) for key, item in listed.items()} == {
        own: (True, {"cause": "rate_limited", "at": at}),
        read: (False, None),
        failed: (True, {"cause": "unreachable", "at": at}),
    }
    assert _pending(meter, own, read, failed) == set()


def copy_of(meter: Meter, record: str) -> dict[str, Any]:
    """The field of an item whose device read the stored version of `record`."""
    [(sig,)] = meter.rows("SELECT sig FROM hub.credential WHERE id = %s", record)
    return {"read_copy": {"id": record, "sig": b64u_encode(bytes(sig))}}


def _ended(meter: Meter, former: str, gone: str) -> None:
    """One second later the owner removed the record, moved it to another owner or chose its use, which ends its mark as
    the primary one alone."""
    meter.hub.clock.advance(1)
    if gone == "removed":
        meter.execute("DELETE FROM hub.credential WHERE id = %s", former)
    elif gone == "moved":
        meter.execute("UPDATE hub.credential SET owner_id = %s WHERE id = %s", meter.scene.reader.id, former)
    else:
        meter.execute("UPDATE hub.credential SET is_primary = false WHERE id = %s", former)


def _replaced(meter: Meter, former: str, kind: str, gone: str) -> str:
    """The former record ended (`_ended`) and the owner logged in again a second later: the new primary record."""
    _ended(meter, former, gone)
    meter.hub.clock.advance(1)
    return _record(meter, meter.scene.writer, kind, primary=True)


GONE = pytest.mark.parametrize("gone", ["removed", "moved", "unmarked"])


@GONE
@pytest.mark.parametrize("late", ["windows", "unavailable", "failure"])
@pytest.mark.parametrize(("kind", "family"), PROGRAMS)
def test_a_measurement_of_the_record_before_says_nothing_about_the_new_one(
    meter: Meter, kind: str, family: str | None, late: str, gone: str
) -> None:
    """The report names no record and waited in the outbox of its device while the owner replaced it (`_replaced`)."""
    writer = meter.scene.writer
    former, before = _record(meter, writer, kind, primary=True), meter.time()
    said: dict[str, dict[str, Any]] = {
        "windows": {"windows": [window("seven_day", 12)]},
        "unavailable": {"unavailable": True},
        "failure": {"failure": "unreachable"},
    }
    body = {"owner_id": writer.id, **({} if family is None else {"family": family}), **said[late]}
    record = _replaced(meter, former, kind, gone)
    assert meter.status("quota", {**body, "fetched_at": before}, meter.low) == ("ok", None)
    assert _pending(meter, record) == {record}
    assert meter.rows("SELECT 1 FROM hub.subscription_need") == []
    assert meter.status("quota", {**body, "fetched_at": meter.time()}, meter.low) == ("ok", None)
    assert _pending(meter, record) == set()


@GONE
@pytest.mark.parametrize(("kind", "family"), PROGRAMS)
def test_a_report_that_names_the_record_it_read_counts_by_that_and_not_by_its_time(
    meter: Meter, kind: str, family: str | None, gone: str
) -> None:
    """Without `subscription_id`: the round began, or the device's clock ran, before the new login was stored."""
    writer = meter.scene.writer
    former, before = _record(meter, writer, kind, primary=True), meter.time()
    read = copy_of(meter, former)
    record = _replaced(meter, former, kind, gone)
    named = {} if family is None else {"family": family}
    late = {**_failure(writer, "unreachable", meter.time()), **named, **read}
    assert meter.status("quota", late, meter.low) == ("ok", None)
    assert _pending(meter, record) == {record}
    first = {**_failure(writer, "unreachable", before), **named, **copy_of(meter, record)}
    assert meter.status("quota", first, meter.low) == ("ok", None)
    assert _pending(meter, record) == set()


@pytest.mark.parametrize(("kind", "family"), PROGRAMS)
def test_a_reading_of_the_account_of_the_stored_login_counts_whatever_its_time(
    meter: Meter, kind: str, family: str | None
) -> None:
    """An older runner names no copy: the account of the reading tells of whom it is."""
    writer = meter.scene.writer
    former, before = _record(meter, writer, kind, primary=True), meter.time()
    record = _replaced(meter, former, kind, "removed")
    meter.execute(
        "INSERT INTO hub.subscription_account (credential_id, owner_id, account_ref, seen_at, source)"
        " VALUES (%s, %s, %s, %s, 'upload')",
        record, writer.id, "a" * 64, meter.hub.clock(),
    )  # fmt: skip
    body = meter.quota_body(writer.id, window("seven_day", 12), fetched=before)
    body |= {} if family is None else {"family": family}
    for account, counts in (("b" * 64, False), ("a" * 64, True)):
        assert meter.status("quota", {**body, "account_ref": account}, meter.low) == ("ok", None)
        assert _pending(meter, record) == (set() if counts else {record})


@GONE
@pytest.mark.parametrize("late", ["windows", "unavailable", "failure"])
@pytest.mark.parametrize(("kind", "family"), PROGRAMS)
def test_a_report_of_a_record_that_is_gone_leaves_nothing_for_the_login_stored_next(
    meter: Meter, kind: str, family: str | None, late: str, gone: str
) -> None:
    """The hub finds no record to lock, so the next login may be stored before the report is kept: what it left with the
    owner would be the outcome of that login. An owner who never held one has none before it."""
    writer = meter.scene.writer
    names: dict[str, Any] = {"owner": UUID(str(writer.id)), "kind": kind, "at": meter.hub.clock()}

    def former_of(record: UUID | None) -> bool:
        with meter.hub.pool.connection() as connection:
            return outcomes.of_former(connection, record=record, **names)

    _record(meter, writer)  # a further one: the device still measures the owner
    assert not former_of(None)
    former = _record(meter, writer, kind, primary=True)
    _ended(meter, former, gone)
    assert former_of(None)
    assert former_of(UUID(former)) is (gone != "unmarked")  # by its ID it is still the owner's
    said: dict[str, dict[str, Any]] = {
        "windows": {"windows": [window("seven_day", 12)]},
        "unavailable": {"unavailable": True},
        "failure": {"failure": "unreachable"},
    }
    body = {"owner_id": writer.id, **({} if family is None else {"family": family}), **said[late]}
    assert meter.status("quota", {**body, "fetched_at": meter.time()}, meter.low) == ("ok", None)
    record = _record(meter, writer, kind, primary=True)
    assert _pending(meter, record) == {record}


@pytest.mark.parametrize("names", ["copy", "account"])
@pytest.mark.parametrize(("kind", "family"), PROGRAMS)
def test_a_late_reading_of_the_record_before_never_replaces_the_one_of_the_new_login(
    meter: Meter, kind: str, family: str | None, names: str
) -> None:
    """The clock of the device that read the former record runs fast, so its reading looks newer than the new login and
    than its reading. `account`: an older runner, which names the account of a reading and no copy."""
    writer = meter.scene.writer
    former = _record(meter, writer, kind, primary=True)
    before = copy_of(meter, former) if names == "copy" else {"account_ref": "b" * 64}
    record = _replaced(meter, former, kind, "removed")
    now = copy_of(meter, record) if names == "copy" else {"account_ref": "a" * 64}
    if names == "account":
        with meter.hub.pool.connection() as connection, connection.transaction():
            accounts.uploaded(connection, UUID(str(writer.id)), "a" * 64, meter.hub.clock(), kind)
    meter.hub.clock.advance(20)

    def shown_with(at: str, named: dict[str, Any]) -> str:
        body = meter.quota_body(writer.id, window("seven_day", 12), fetched=at)
        body |= named | ({} if family is None else {"family": family})
        assert meter.status("quota", body, meter.low) == ("ok", None)
        answer = writer.browser.get("/v1/me/subscriptions", params={"list": "one"})
        [row] = [row for row in answer.json()["subscriptions"] if row["id"] == record]
        return str(row["reading"]["fetched_at"])

    first, late, second = (meter.time(seconds) for seconds in (-15, -8, -3))  # the clock of the scene moves on
    assert shown_with(first, now) == first
    assert shown_with(late, before) == first
    assert shown_with(second, now) == second


@pytest.mark.parametrize("first", ["former", "new"])
@pytest.mark.parametrize("holder", ["person", "organization"])
@pytest.mark.parametrize(("kind", "family"), PROGRAMS)
def test_an_account_only_a_measurement_named_holds_back_no_newer_reading(
    meter: Meter, monkeypatch: pytest.MonkeyPatch, kind: str, family: str | None, *, holder: str, first: str
) -> None:
    """An older runner, and a login whose upload named no account. The clock of the device that read the former login
    runs fast, so its reading looks newer than the new login and names its account at it: the next reading of the new
    login replaces it. An organization's record is named by its ID and stored again under it."""
    of_org = holder == "organization"
    owner = str(meter.desk.org if of_org else meter.scene.writer.id)
    monkeypatch.setattr(usage_outbox, "polls_for", lambda *_args, **_named: True)  # whichever device reads the owner
    record = new_id()

    def store() -> None:
        now = meter.hub.clock()
        meter.execute(
            "INSERT INTO hub.credential (id, owner_id, owner_kind, kind, version, epoch, header_text, ct, sig,"
            " updated_at, created_at, is_primary) VALUES (%s, %s, %s, %s, 1, 1, 'h', %s, %s, %s, %s, %s)",
            record, owner, "org" if of_org else "user", kind, secrets.token_bytes(32), secrets.token_bytes(64),
            now, now, not of_org,
        )  # fmt: skip

    store()
    meter.hub.clock.advance(1)
    meter.execute("DELETE FROM hub.credential WHERE id = %s", record)
    meter.hub.clock.advance(1)
    store()
    if not of_org:
        with meter.hub.pool.connection() as connection, connection.transaction():
            accounts.uploaded(connection, UUID(owner), None, meter.hub.clock(), kind)
    [(created,)] = meter.rows("SELECT created_at FROM hub.credential WHERE id = %s", record)
    named = ({} if family is None else {"family": family}) | ({"subscription_id": record} if of_org else {})

    def shown_with(account: str, seconds: int) -> str:
        at = format_time(created + timedelta(seconds=seconds))
        body = {**meter.quota_body(owner, window("seven_day", 12), fetched=at), **named, "account_ref": account * 64}
        assert meter.status("quota", body, meter.low) == ("ok", None)
        if family is None and not of_org:
            [(fetched,)] = meter.rows("SELECT fetched_at FROM hub.quota_snapshot WHERE owner_id = %s", owner)
        else:
            [(fetched,)] = meter.rows("SELECT fetched_at FROM hub.subscription_quota WHERE credential_id = %s", record)
        return str(round((fetched - created).total_seconds()))

    meter.hub.clock.advance(10)
    if first == "new":
        assert shown_with("b", 3) == "3"
    assert shown_with("a", 5) == "5"
    meter.hub.clock.advance(15)
    assert shown_with("b", 20) == "20"
    account = "SELECT account_ref FROM hub.subscription_account WHERE credential_id = %s"
    assert meter.rows(account, record) == [("b" * 64,)]


def test_a_login_moved_to_the_owner_is_no_older_than_its_move(meter: Meter) -> None:
    """A report without an ID from before the move is of the owner's login before it, although the moved one was
    created earlier. Only a login of the second program moves and is the primary one."""
    writer, reader = meter.scene.writer, meter.scene.reader
    former, moved = _record(meter, writer, PROGRAM, primary=True), _record(meter, reader, PROGRAM, primary=True)
    meter.hub.clock.advance(1)
    before = meter.time()
    _ended(meter, former, "removed")
    meter.hub.clock.advance(1)
    job, now = new_id(), meter.hub.clock()
    meter.execute("UPDATE hub.credential SET owner_id = %s, updated_at = %s WHERE id = %s", writer.id, now, moved)
    meter.execute(
        "INSERT INTO hub.subscription_transfer (id, org_id, started_by, direction, filter, items, done, created_at,"
        " updated_at) VALUES (%s, %s, %s, 'to_user', '', 1, 1, %s, %s)",
        job, meter.desk.org, writer.id, now, now,
    )  # fmt: skip
    meter.execute(
        "INSERT INTO hub.subscription_transfer_item (transfer_id, credential_id, from_owner, to_owner, state,"
        " updated_at) VALUES (%s, %s, %s, %s, 'done', %s)",
        job, moved, reader.id, writer.id, now,
    )  # fmt: skip
    late = _failure(writer, "unreachable", before, family="openai")
    assert meter.status("quota", late, meter.low) == ("ok", None)
    assert _pending(meter, moved) == {moved}
    meter.hub.clock.advance(1)
    first = _failure(writer, "unreachable", meter.time(), family="openai")
    assert meter.status("quota", first, meter.low) == ("ok", None)
    assert _pending(meter, moved) == set()


def test_a_removed_further_record_is_none_a_report_without_an_id_may_be_about(meter: Meter) -> None:
    """So the first reading of the first own login counts, also from a device whose clock runs behind."""
    writer = meter.scene.writer
    further, before = _record(meter, writer), meter.time()
    meter.hub.clock.advance(1)
    meter.execute("DELETE FROM hub.credential WHERE id = %s", further)
    record = _record(meter, writer, primary=True)
    assert meter.status("quota", _failure(writer, "unreachable", before), meter.low) == ("ok", None)
    assert _pending(meter, record) == set()


@pytest.mark.parametrize("then", ["kept", "removed"])
@pytest.mark.parametrize("marked", [False, True])
@pytest.mark.parametrize(("kind", "family"), PROGRAMS)
def test_a_moved_further_record_is_none_a_report_without_an_id_may_be_about(
    meter: Meter, kind: str, family: str | None, marked: bool, then: str
) -> None:
    """Whether its new owner has it as the primary one (`marked`) or removes it later says nothing about this one."""
    writer = meter.scene.writer
    further, before = _record(meter, writer, kind, further=True), meter.time()
    meter.hub.clock.advance(1)
    meter.execute(
        "UPDATE hub.credential SET owner_id = %s, is_primary = %s WHERE id = %s", meter.scene.reader.id, marked, further
    )
    if then == "removed":
        meter.execute("DELETE FROM hub.credential WHERE id = %s", further)
    meter.hub.clock.advance(1)
    record = _record(meter, writer, kind, primary=True)
    named = {} if family is None else {"family": family}
    assert meter.status("quota", _failure(writer, "unreachable", before, **named), meter.low) == ("ok", None)
    assert _pending(meter, record) == set()


@pytest.mark.parametrize("kind", [CLAUDE, PROGRAM])
def test_the_question_for_the_record_before_reads_no_row_of_a_renewal(
    meter: Meter, owner: psycopg.Connection[Any], kind: str
) -> None:
    """Every renewal keeps a row of its owner; both questions of `of_former` read an index none of them is found in.
    Without a sort the database takes any index that has the order asked for, as it does by itself among millions of
    rows: the one by time would lead through every kept version."""
    writer = meter.scene.writer
    owner.execute(
        "INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id)"
        " SELECT 'credential', 'update', jsonb_build_object('id', gen_random_uuid()),"
        " jsonb_build_object('version', n, 'sig', '\\x' || md5(n::text)), 'user', %s FROM generate_series(1, 5000) n",
        (writer.id,),
    )
    owner.execute("ANALYZE hub.row_history")
    names = {"owner": writer.id, "kind": kind, "stored": new_id(), "id": new_id(), "sig": "\\x00"}
    asked = {"former": outcomes.FORMER_PRIMARY, "sig": outcomes.KEPT_COPY}
    with meter.hub.pool.connection() as connection, connection.transaction():
        for sort in ("on", "off"):
            connection.execute(f"SET LOCAL enable_sort = {sort}")
            for index, query in asked.items():
                plan = "\n".join(str(row[0]) for row in connection.execute(f"EXPLAIN {query}", names).fetchall())
                assert f"row_history_credential_{index}" in plan
                assert "row_history_sel" not in plan
                assert "row_history_table" not in plan
                assert "Seq Scan on row_history" not in plan


def test_the_reading_ends_a_failure_and_a_later_failure_stands_beside_the_reading(meter: Meter) -> None:
    writer = meter.scene.writer
    record = _record(meter, writer)
    first, second, third = meter.time(-9), meter.time(-6), meter.time(-3)
    assert meter.status("quota", _failure(writer, "provider_error", second, record), meter.low) == ("ok", None)
    # an older report than the kept one changes nothing
    assert meter.status("quota", _failure(writer, "unreachable", first, record), meter.low) == ("ok", None)
    assert _listed(writer)[record]["failure"] == {"cause": "provider_error", "at": second}
    body = {**meter.quota_body(writer.id, window("seven_day", 5), fetched=third), "subscription_id": record}
    assert meter.status("quota", body, meter.low) == ("ok", None)
    assert meter.rows("SELECT count(*) FROM hub.subscription_failure") == [(0,)]
    assert [entry[0] for entry in history(meter.hub.pool, "subscription_failure")] == ["delete"]  # E-66
    later = meter.time(-1)
    assert meter.status("quota", _failure(writer, "unreachable", later, record), meter.low) == ("ok", None)
    [found] = _listed(writer).values()
    assert (found["reading"]["fetched_at"], found["failure"]) == (third, {"cause": "unreachable", "at": later})
    assert found["state"] is not None
    # a report from before the reading is dropped
    meter.execute("DELETE FROM hub.subscription_failure")
    assert meter.status("quota", _failure(writer, "unreachable", first, record), meter.low) == ("ok", None)
    assert meter.rows("SELECT count(*) FROM hub.subscription_failure") == [(0,)]


def test_a_failure_of_a_second_program_record_names_that_record(meter: Meter) -> None:
    writer = meter.scene.writer
    record = _record(meter, writer, PROGRAM, primary=True)
    at = meter.time(-2)
    with meter.hub.pool.connection() as connection, connection.transaction():
        outcomes.fail(
            connection,
            record=UUID(record),
            owner=UUID(str(writer.id)),
            cause="no_windows",
            at=meter.hub.clock() - timedelta(seconds=2),
            device=UUID(meter.low.id),
        )
        assert outcomes.failures(connection, [record]) == {UUID(record): {"cause": "no_windows", "at": at}}
        # another owner's record, and one that is gone, keep nothing
        for owner, named in ((str(meter.scene.reader.id), record), (str(writer.id), new_id())):
            outcomes.fail(
                connection,
                record=UUID(named),
                owner=UUID(owner),
                cause="unreachable",
                at=meter.hub.clock(),
                device=UUID(meter.low.id),
            )
        assert outcomes.failures(connection, [record]) == {UUID(record): {"cause": "no_windows", "at": at}}


@pytest.mark.parametrize("kind", [CLAUDE, PROGRAM])
def test_a_record_no_device_reported_about_shows_that_after_the_wait(meter: Meter, kind: str) -> None:
    writer = meter.scene.writer
    record = _record(meter, writer, kind)
    with meter.hub.pool.connection() as connection, connection.transaction():
        assert outcomes.expire(connection, meter.hub.clock() + outcomes.WAIT - timedelta(seconds=1)) == []
        assert outcomes.pending(connection, [record]) == {UUID(record)}
        late = meter.hub.clock() + outcomes.WAIT
        assert [str(found) for found, _owner in outcomes.expire(connection, late)] == [record]
        assert outcomes.expire(connection, late) == []
        assert outcomes.failures(connection, [record])[UUID(record)]["cause"] == outcomes.NO_DEVICE
        assert outcomes.pending(connection, [record]) == set()


def test_a_first_failure_is_announced(meter: Meter, monkeypatch: pytest.MonkeyPatch) -> None:
    """It lists a record whose need may be stored already, so the number of the waiting ones is counted again at once
    (`agent_hub.health.signals`, ADR-4753): a device's report and the hub's own cause, once per owner and pass."""
    writer, reader = meter.scene.writer, meter.scene.reader
    reported = _record(meter, writer)
    late = [_record(meter, reader), _record(meter, reader)]
    told: list[str] = []
    emit = signals.emit

    def heard(name: str, **ids: Any) -> int:
        if name == usage_outbox.REPORTED:
            told.append(str(ids["owner_id"]))
        return emit(name, **ids)

    monkeypatch.setattr(signals, "emit", heard)
    assert meter.status("quota", _failure(writer, "unreachable", meter.time(-1), reported), meter.low) == ("ok", None)
    assert told == [str(writer.id)]
    told.clear()
    meter.hub.clock.advance(outcomes.WAIT.total_seconds() + 1)
    assert jobs.expire_outcomes(meter.hub) == len(late)
    assert told == [str(reader.id)]
    assert jobs.expire_outcomes(meter.hub) == 0
    assert told == [str(reader.id)]


def test_the_failure_goes_with_its_record(meter: Meter) -> None:
    writer = meter.scene.writer
    record = _record(meter, writer)
    assert meter.status("quota", _failure(writer, "no_login", meter.time(-1), record), meter.low) == ("ok", None)
    meter.execute("DELETE FROM hub.credential WHERE id = %s", record)
    assert meter.rows("SELECT count(*) FROM hub.subscription_failure") == [(0,)]


def test_only_the_measuring_device_reports_a_failure(meter: Meter) -> None:
    writer = meter.scene.writer
    record = _record(meter, writer)
    refused = meter.status("quota", _failure(writer, "unreachable", meter.time(-1), record), meter.high)
    assert refused == ("rejected", "forbidden")
    assert _pending(meter, record) == {record}


def test_a_failed_measurement_of_the_second_program_leaves_no_sample(
    meter: Meter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The history samples readings: a record whose measurement gave none, one of another owner and one that is gone
    leave no sample."""
    # only a central executor that takes the measurement reports the second program's quota (ADR-1027)
    monkeypatch.setattr(central_store, "measuring", lambda _connection, _root: [UUID(meter.low.id)])
    writer = meter.scene.writer
    record = _record(meter, writer, PROGRAM)
    failed = _failure(writer, "provider_error", meter.time(-1), record, family="openai")
    assert meter.status("quota", failed, meter.low) == ("ok", None)
    assert outcomes_of(meter, record) == {"cause": "provider_error", "at": failed["fetched_at"]}
    with meter.hub.pool.connection() as connection, connection.transaction():
        for owner, named in ((writer.id, record), (meter.scene.reader.id, record), (writer.id, new_id())):
            samples.record_program_reading(connection, UUID(str(owner)), "openai", UUID(named))
    assert meter.rows("SELECT count(*) FROM hub.subscription_sample") == [(0,)]


def test_no_figure_counts_a_record_before_its_outcome(meter: Meter) -> None:
    """The usage and the hours of "My subscriptions" list by the same rule as the list itself."""
    writer = meter.scene.writer
    record = _record(meter, writer)

    def named() -> tuple[set[str], set[UUID]]:
        response = writer.browser.get("/v1/me/subscriptions/usage?period=week")
        assert response.status_code == 200, response.text
        with meter.hub.pool.connection() as connection:
            found = hours.listed(connection, UUID(str(writer.id)), None)
        return {item["subscription_id"] for item in response.json()["subscriptions"]}, set(found.own)

    assert named() == (set(), set())
    assert meter.status("quota", _failure(writer, "no_login", meter.time(-1), record), meter.low) == ("ok", None)
    assert named() == ({record}, {UUID(record)})


def _read_meanwhile(meter: Meter, monkeypatch: pytest.MonkeyPatch, record: str, owner: Actor) -> None:
    """The first reading of the record, which ends its failure, is stored right after the hub read the first of the two
    for an answer, whichever that is."""
    left = [True]

    def then(read: Callable[..., Any]) -> Callable[..., Any]:
        def call(*given: Any) -> Any:
            found, asked = read(*given), given[-1]
            its = UUID(record) in asked if isinstance(asked, list) else str(asked) == str(owner.id)
            if its and left and left.pop():
                meter.execute("DELETE FROM hub.subscription_failure WHERE credential_id = %s", record)
                meter.execute(
                    "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at,"
                    " device_id) VALUES (%s, %s, %s, false, %s, %s)",
                    record, owner.id, Jsonb([window("seven_day", 12)]), meter.hub.clock(), meter.low.id,
                )  # fmt: skip
            return found

        return call

    monkeypatch.setattr(outcomes, "failures", then(outcomes.failures))
    monkeypatch.setattr(store, "_further_readings", then(store._further_readings))


def _with_failure(meter: Meter, owner: Actor, kind: str) -> str:
    record = _record(meter, owner, kind)
    meter.execute(
        "INSERT INTO hub.subscription_failure (credential_id, owner_id, cause, failed_at, device_id)"
        " VALUES (%s, %s, 'unreachable', %s, %s)",
        record, owner.id, meter.hub.clock() - timedelta(seconds=5), meter.low.id,
    )  # fmt: skip
    return record


@pytest.mark.parametrize("kind", [CLAUDE, PROGRAM])
def test_a_reading_stored_while_a_list_is_read_leaves_no_row_without_an_outcome(
    meter: Meter, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    writer = meter.scene.writer
    record = _with_failure(meter, writer, kind)
    _read_meanwhile(meter, monkeypatch, record, writer)
    answer = writer.browser.get("/v1/me/subscriptions", params={"list": "one"})  # the list of both programs
    assert answer.status_code == 200, answer.text
    [row] = answer.json()["subscriptions"]
    assert row["id"] == record
    assert row["reading"] is not None or row["failure"] is not None


@pytest.mark.parametrize("figures", [False, True])
def test_the_rows_of_shared_subscriptions_have_an_outcome_as_well(
    meter: Meter, monkeypatch: pytest.MonkeyPatch, figures: bool
) -> None:
    """The list and the rows the figures of the summary are made of."""
    writer, reader = meter.scene.writer, meter.scene.reader
    record = _with_failure(meter, writer, CLAUDE)
    meter.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at) VALUES (%s, %s, false, %s, %s)",
        record, writer.id, Jsonb([str(meter.desk.org)]), meter.hub.clock(),
    )  # fmt: skip
    _read_meanwhile(meter, monkeypatch, record, writer)
    if figures:
        with meter.hub.pool.connection() as connection:
            usable = usable_by(connection, UUID(str(reader.id)), None)
            [row] = summary.shared_rows(connection, usable, meter.hub.clock(), None)
        assert row.reading is not None or row.failure is not None
        return
    [shared] = reader.browser.get("/v1/me/subscriptions").json()["shared"]
    assert shared["id"] == record
    assert shared["reading"] is not None or shared["failure"] is not None


def test_a_row_without_a_reading_and_without_a_failure_is_left_out(
    meter: Meter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also where the rule of the lists let it through: its outcome came or went while the answer was read."""
    writer = meter.scene.writer
    record = _with_failure(meter, writer, CLAUDE)
    _record(meter, writer)
    monkeypatch.setattr(outcomes, "pending", lambda _connection, _records: set())
    assert set(_listed(writer)) == {record}


@pytest.mark.parametrize("figures", [False, True])
@pytest.mark.parametrize("kind", [CLAUDE, PROGRAM])
def test_a_shared_subscription_that_goes_while_the_list_is_read_leaves_no_row(
    meter: Meter, monkeypatch: pytest.MonkeyPatch, kind: str, figures: bool
) -> None:
    """Its owner removed or replaced it after the hub read which subscriptions the caller may use: neither a reading nor
    a failure is left of it. The other rows stay, whatever its place among them."""
    writer, now = meter.scene.writer, meter.hub.clock()
    kept, gone, last = (_with_failure(meter, writer, of) for of in (CLAUDE, kind, CLAUDE))
    usable = [
        Shared(UUID(record), UUID(writer.id), of, False, (meter.desk.org,))
        for record, of in ((kept, CLAUDE), (gone, kind), (last, CLAUDE))
    ]
    meter.execute("DELETE FROM hub.credential WHERE id = %s", gone)
    monkeypatch.setattr(addresses, "annotate", lambda _connection, wanted: [{} for _ in wanted])
    with meter.hub.pool.connection() as connection:
        if figures:
            rows = [row.key for row in summary.shared_rows(connection, usable, now, None)]
        else:
            rows = [row["id"] for row in usage._shared_rows(connection, UUID(writer.id), now, usable, brief=False)]
            assert usage._shared_rows(connection, UUID(writer.id), now, usable[1:2], brief=False) == []
    assert rows == [kept, last]
