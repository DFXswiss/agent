"""U-HUB-subscriptions (KONZEPT E-73, ADR-818 section 6, step 4): every write of a model access record is an occasion
for the hub to decide the access of live sessions again - the owner's own record (`/v1/me/credentials/{kind}`, by a
browser or by a device after a login) and a further subscription (`/v1/subscriptions/{id}`, whose record also seals
its release). Each route keeps one open row of `hub.access_pending` in the transaction of the record's write, and the
notification worker decides right after the answer (`agent_hub.models.pending`), in transactions of its own: the first
names the sessions (`agent_hub.models.occasions.credential_sessions`) - the write holds the lock of the audit chain,
and a decision locks task rows first. What the occasion decides is tested with real sessions in
`tests/platform/hub/models/test_occasions.py`."""

from __future__ import annotations

import logging
import threading
from datetime import timedelta
from itertools import pairwise
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.credentials import records
from agent_hub.models import limits, listnames, occasions
from agent_hub.sessions import model_retry
from agent_hub.subscriptions import accounts, addresses
from tests.platform.hub.central.test_renewals import online, polls
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.credentials.test_device import (
    LOGIN_BODY,
    PROGRAM_LOGIN,
    _renew,
    program_device,
)
from tests.platform.hub.credentials.test_device import _device_put as _own_device_put
from tests.platform.hub.credentials.test_device import _request as _own_request
from tests.platform.hub.credentials.test_rotate import _rotate, _rotated, _wraps
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.seeding import storing
from tests.platform.hub.subscriptions.test_records import KIND, _created, _device_put, _put, _record, _request
from tests.platform.kind_cases import each_kind

Call = tuple[str, str, str | None, bool]


@pytest.fixture
def calls(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> list[Call]:
    """The occasions the worker decides after the routes' answers, by owner, kind, record and removal."""
    seen: list[Call] = []

    def credential_sessions(connection: Any, owner: UUID, kind: str, now: Any, **options: Any) -> list[UUID]:
        # in a transaction of its own, after the write of the record committed: nobody holds the lock of the audit
        # chain now, so the task rows the decisions lock are never taken after it (the order of every other writer
        # of a session is the task first, then the audit chain - `transitions.apply`)
        assert connection.info.transaction_status.name == "INTRANS"
        with desk.hub.pool.connection() as other:
            free = other.execute("SELECT pg_catalog.pg_try_advisory_lock(%s)", (AUDIT_LOCK,)).fetchone()
            assert free is not None
            assert free[0] is True, "the write of the record still holds the lock of the audit chain"
            other.execute("SELECT pg_catalog.pg_advisory_unlock(%s)", (AUDIT_LOCK,))
        if fails:
            raise RuntimeError(fails.pop())
        assert options["config"] is desk.hub.config
        record = options.get("record")
        seen.append((str(owner), kind, None if record is None else str(record), bool(options.get("removed", False))))
        return []

    monkeypatch.setattr(occasions, "credential_sessions", credential_sessions)
    return seen


fails: list[str] = []
"""The next occasions fail, one each (a test puts a message in)."""


def _open(desk: Desk) -> int:
    """The open rows of `hub.access_pending`."""
    with desk.hub.pool.connection() as connection:
        found = connection.execute("SELECT count(*) FROM hub.access_pending WHERE decided_at IS NULL").fetchone()
    assert found is not None
    return int(found[0])


def test_an_occasion_that_fails_is_logged_and_keeps_the_stored_record(
    desk: Desk, calls: list[Call], caplog: pytest.LogCaptureFixture
) -> None:
    """The record is committed before the hub decides again: a decision that fails never turns the stored record
    into an error - it is logged, and the row stays open for its next try, served to the owner as failed."""
    writer = desk.scene.writer
    fails.append("database")
    first = desk.record(writer, KIND)
    with caplog.at_level(logging.WARNING, logger="agent_hub.scheduler"):
        assert desk.put(writer, first, 0).status_code == 200
    assert calls == []
    [line] = [record.getMessage() for record in caplog.records if "access.pending_failed" in record.getMessage()]
    assert line == "access.pending_failed occasion=credential trigger=credential error=RuntimeError"
    assert _open(desk) == 1
    assert writer.browser.get("/v1/me").json()["access_decisions"]["failed"] == 1
    # the record is stored
    assert writer.browser.get(f"/v1/me/credentials/{KIND}").status_code == 200


def test_the_owners_own_record_is_an_occasion(desk: Desk, calls: list[Call]) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    # stored by the owner in a browser
    first = desk.record(writer, KIND)
    assert desk.put(writer, first, 0).status_code == 200
    assert calls == [(writer.id, KIND, None, False)]
    # stored by a device after a login the owner asked for
    request = _request(desk, writer, device)
    newer = desk.record(writer, KIND, version=2, author=device, record_id=first["header"]["id"])
    assert _own_device_put(desk.client(device), writer, newer, 1, request).status_code == 200
    assert calls[1:] == [(writer.id, KIND, None, False)]
    # a refused write (a version that is stored already) is no occasion: its transaction left no row
    stale = desk.record(writer, KIND, version=2, record_id=first["header"]["id"])
    assert desk.put(writer, stale, 1).status_code == 409
    assert len(calls) == 2
    # removed
    assert writer.browser.delete(f"/v1/me/credentials/{KIND}").status_code == 200
    assert calls[2:] == [(writer.id, KIND, None, True)]
    assert writer.browser.delete(f"/v1/me/credentials/{KIND}").status_code == 404
    assert len(calls) == 3
    # each decided right after its answer: nothing is left open
    assert _open(desk) == 0


def test_only_a_login_of_the_account_the_record_holds_is_the_same_account(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-818 section 6, amendment 2026-12-17: the write of an own subscription keeps its used-up marks only for an
    upload that names the account its current version was named with (the owner tool's sync of the same
    login, `accounts.same`); a first upload, another account, an upload that names none (a setup token) and a login
    on a device end them."""
    monkeypatch.setattr(occasions, "credential_sessions", lambda *_args, **_options: [])
    writer, device = desk.scene.writer, desk.scene.device
    key = limits.own_key(writer.id)
    first = desk.record(writer, KIND)
    record_id = first["header"]["id"]

    def upload(version: int, ref: str | None) -> bool:
        _mark(desk, key)
        record = first if version == 1 else desk.record(writer, KIND, version=version, record_id=record_id)
        body = {"record": record, "expected_version": version - 1, **({} if ref is None else {"account_ref": ref})}
        assert writer.browser.put(f"/v1/me/credentials/{KIND}", json=body).status_code == 200
        return _marks_open(desk, key) == 1

    one, other = "a" * 64, "b" * 64
    kept = [
        upload(1, one),  # nothing was named before
        upload(2, one),  # the sync stores the same login again
        upload(3, other),  # a login of another account
        upload(4, None),  # a setup token names no account
        upload(5, other),  # the version before named none: the account is unknown
        upload(6, other),
    ]
    assert kept == [False, True, False, False, False, True]
    # a login on a device may be any account
    _mark(desk, key)
    request = _request(desk, writer, device)
    newer = desk.record(writer, KIND, version=7, author=device, record_id=record_id)
    assert _own_device_put(desk.client(device), writer, newer, 6, request).status_code == 200
    assert _marks_open(desk, key) == 0


def test_a_renewal_of_the_stored_login_by_its_device_is_the_same_account(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A device's renewal of the stored login (`renewal: true`, the second program's subscription) is a login of the
    same account: it keeps the used-up marks of the family's key; the login that stored it may be any and ends them."""
    monkeypatch.setattr(occasions, "credential_sessions", lambda *_args, **_options: [])
    writer, device = desk.scene.writer, desk.scene.device
    key, first_program = limits.own_key(writer.id, "openai"), limits.own_key(writer.id)
    online(desk, device)
    program_device(desk, device)
    _mark(desk, key)
    _mark(desk, first_program)
    first = desk.record(writer, "openai_subscription", author=device, body=PROGRAM_LOGIN)
    request_id = _own_request(desk, writer, device, "program.login", body=LOGIN_BODY)
    assert _own_device_put(desk.client(device), writer, first, 0, request_id).json() == {"version": 1}
    assert (_marks_open(desk, key), _marks_open(desk, first_program)) == (0, 1)
    assert polls(desk, device) == [writer.id]
    _mark(desk, key)
    body = {**PROGRAM_LOGIN, "token": "t2", "refresh_token": "r2"}
    renewed = desk.record(
        writer, "openai_subscription", author=device, version=2, record_id=first["header"]["id"], body=body
    )
    assert _renew(desk.client(device), writer, renewed, 1).json() == {"version": 2}
    assert (_marks_open(desk, key), _marks_open(desk, first_program)) == (1, 1)


def test_both_routes_that_store_the_second_login_end_the_block_of_its_own_key(desk: Desk) -> None:
    """A stored login of the second program ends the open block of its family's key, with the decision right after the
    answer (`agent_hub.models.pending`): the owner's first one, the device's one that answers `program.login` and the
    owner's one that replaces it alike. The block of the first program's key holds."""
    writer, device = desk.scene.writer, desk.scene.device
    key, first_program = limits.own_key(writer.id, "openai"), limits.own_key(writer.id)
    program_device(desk, device)
    request_id = _own_request(desk, writer, device, "program.login", body=LOGIN_BODY)
    _block(desk, first_program)
    _block(desk, key)
    first = desk.record(writer, "openai_subscription", body=PROGRAM_LOGIN)
    assert desk.put(writer, first, 0).status_code == 200
    assert (_blocks_open(desk, key), _blocks_open(desk, first_program)) == (0, 1)
    _block(desk, key)
    newer = desk.record(
        writer, "openai_subscription", author=device, version=2, record_id=first["header"]["id"], body=PROGRAM_LOGIN
    )
    assert _own_device_put(desk.client(device), writer, newer, 1, request_id).status_code == 200
    assert (_blocks_open(desk, key), _blocks_open(desk, first_program)) == (0, 1)
    _block(desk, key)
    replaced = desk.record(
        writer, "openai_subscription", version=3, record_id=first["header"]["id"], body=PROGRAM_LOGIN
    )
    assert desk.put(writer, replaced, 2).json() == {"version": 3}
    assert (_blocks_open(desk, key), _blocks_open(desk, first_program)) == (0, 1)
    assert _open(desk) == 0


def test_a_new_name_or_note_of_the_own_second_login_is_no_new_login(desk: Desk, calls: list[Call]) -> None:
    """PR-3381: the owner's client says that a write left the login alone (`same_login`), since the hub cannot open the
    record. Such a write keeps the used-up marks and is no occasion, so no block ends either; the same write without
    the word is a new login, as an older client's is."""
    kind, writer = "openai_subscription", desk.scene.writer
    key = limits.own_key(writer.id, "openai")
    first = desk.record(writer, kind, body=PROGRAM_LOGIN)
    assert desk.put(writer, first, 0).status_code == 200
    assert calls == [(writer.id, kind, None, False)]

    def write(version: int, **said: Any) -> bool:
        body = {**PROGRAM_LOGIN, "name": f"Seat {version}"}
        record = desk.record(writer, kind, version=version, record_id=first["header"]["id"], body=body)
        sent = {"record": record, "expected_version": version - 1, **said}
        answer = writer.browser.put(f"/v1/me/credentials/{kind}", json=sent)
        assert (answer.status_code, answer.json()) == (200, {"version": version})
        return _marks_open(desk, key) == 1

    _mark(desk, key)
    listnames.ASKED.take()
    assert write(2, same_login=True) is True
    assert len(calls) == 1
    assert _open(desk) == 0
    # a new version all the same: the owner's stored model lists are computed again, named by the write (ADR-5092)
    assert listnames.ASKED.take().users == {UUID(writer.id)}
    assert write(3) is False
    assert calls[1:] == [(writer.id, kind, None, False)]


def test_a_new_name_keeps_the_account_the_last_upload_named(desk: Desk, calls: list[Call]) -> None:
    """A write that left the login alone (`same_login`) names no account: the next upload of the account the one before
    it named is still the same login and keeps the used-up marks (`accounts.login_kept`); one of another account ends
    them."""
    kind, writer = "openai_subscription", desk.scene.writer
    key = limits.own_key(writer.id, "openai")
    first = desk.record(writer, kind, body=PROGRAM_LOGIN)

    def write(version: int, **said: Any) -> bool:
        record = first
        if version > 1:
            record = desk.record(writer, kind, version=version, record_id=first["header"]["id"], body=PROGRAM_LOGIN)
        sent = {"record": record, "expected_version": version - 1, **said}
        answer = writer.browser.put(f"/v1/me/credentials/{kind}", json=sent)
        assert (answer.status_code, answer.json()) == (200, {"version": version})
        desk.hub.clock.advance(60)
        return _marks_open(desk, key) == 1

    write(1, account_ref="a" * 64)
    _mark(desk, key)
    assert write(2, same_login=True) is True
    assert write(3, account_ref="a" * 64) is True
    assert write(4, account_ref="b" * 64) is False


@pytest.mark.parametrize(
    ("kind", "expected"), [(KIND, 0), ("openai_subscription", 0), ("anthropic_api_key", 1), ("openai_api_key", 1)]
)
def test_only_a_stored_subscription_can_be_the_same_login(desk: Desk, kind: str, expected: int) -> None:
    """`same_login` for a kind that is no subscription, or for a write that creates the record, is refused and stores
    nothing."""
    writer = desk.scene.writer
    record = desk.record(writer, kind, version=expected + 1)
    if expected:
        assert desk.put(writer, desk.record(writer, kind, record_id=record["header"]["id"]), 0).status_code == 200
    body = {"record": record, "expected_version": expected, "same_login": True}
    answer = writer.browser.put(f"/v1/me/credentials/{kind}", json=body)
    assert (answer.status_code, answer.json()["error"]) == (400, "params_invalid")
    assert [row[1] for row in desk.stored(writer, kind)] == ([1] if expected else [])


@each_kind()
def test_a_logout_of_the_own_login_is_no_new_login(
    desk: Desk, calls: list[Call], monkeypatch: pytest.MonkeyPatch, subscription_kind: str
) -> None:
    """The owner's client says that the new version holds no login any more (`logout`), since the hub cannot open the
    record: it continues no waiting task and keeps the used-up marks and the stored addresses, and the sessions are
    decided again as after a removal, which ends no block. The same write without the word is a login, as an older
    client's logout is."""
    kind, writer = subscription_kind, desk.scene.writer
    key = limits.own_key(writer.id, None if kind == KIND else "openai")
    continued: list[str] = []
    monkeypatch.setattr(model_retry, "after_credential", lambda _c, _owner, stored, *_rest: continued.append(stored))
    replaced: list[bool] = []
    with_record = addresses.with_record

    def stored_with(*arguments: Any, **options: Any) -> None:
        replaced.append(options["replace"])
        with_record(*arguments, **options)

    monkeypatch.setattr(addresses, "with_record", stored_with)
    first = desk.record(writer, kind)
    assert desk.put(writer, first, 0).status_code == 200
    _mark(desk, key)

    def write(version: int, **said: Any) -> int:
        record = desk.record(writer, kind, version=version, record_id=first["header"]["id"])
        sent = {"record": record, "expected_version": version - 1, **said}
        answer = writer.browser.put(f"/v1/me/credentials/{kind}", json=sent)
        assert (answer.status_code, answer.json()) == (200, {"version": version})
        return _marks_open(desk, key)

    assert write(2, logout=True) == 1
    assert (continued, replaced) == ([kind], [True, False])
    assert calls == [(writer.id, kind, None, False), (writer.id, kind, None, True)]
    assert write(3) == 0
    assert (continued, replaced) == ([kind, kind], [True, False, True])
    assert calls[2:] == [(writer.id, kind, None, False)]


@each_kind()
def test_the_own_record_stays_logged_out_until_a_login(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, subscription_kind: str
) -> None:
    """The hub keeps the version that ended the login (`hub.credential.ended_version`): a new name and a key rotation
    write a newer version without a login and carry it, and a login ends it, so what waits for one never takes any of
    them for it (`records.LOGGED_IN`). Nor does the time of the login move with them (`records.LOGIN_AT`, ADR-4686), and
    the time the login ends goes with a new login and a logout alone (`records.keep_end`, ADR-092)."""
    monkeypatch.setattr(occasions, "credential_sessions", lambda *_args, **_options: [])
    kind, writer = subscription_kind, desk.scene.writer
    state = f"SELECT c.version, c.ended_version, {records.LOGGED_IN} FROM hub.credential c WHERE c.owner_id = %s"
    record = desk.record(writer, kind)
    assert desk.put(writer, record, 0).status_code == 200
    assert desk.world.rows(state, writer.id) == [(1, None, True)]
    times: list[Any] = []
    ends: list[bool] = []

    def noted() -> None:
        """Keep the time of the login after a write and whether its end stayed; the next write is a second later."""
        query = f"SELECT {records.LOGIN_AT}, c.login_ends_at, c.id, c.sig FROM hub.credential c WHERE c.owner_id = %s"
        [(time, end, stored_id, sig)] = desk.world.rows(query, writer.id)
        times.append(time)
        ends.append(end is not None)
        with desk.hub.pool.connection() as connection:
            records.keep_end(connection, stored_id, bytes(sig), desk.hub.clock())
        desk.hub.clock.advance(1)

    noted()

    def write(version: int, **sealed: Any) -> dict[str, Any]:
        return desk.record(writer, kind, version=version, record_id=record["header"]["id"], **sealed)

    def stored(newer: dict[str, Any], **said: Any) -> tuple[Any, ...]:
        version = newer["header"]["version"]
        sent = {"record": newer, "expected_version": version - 1, **said}
        answer = writer.browser.put(f"/v1/me/credentials/{kind}", json=sent)
        assert (answer.status_code, answer.json()) == (200, {"version": version})
        [found] = desk.world.rows(state, writer.id)
        noted()
        return tuple(found)

    assert stored(write(2), same_login=True) == (2, None, True)
    assert stored(write(3), logout=True) == (3, 3, False)
    named = write(4)
    assert stored(named, same_login=True) == (4, 4, False)
    assert _rotate(writer, 2, _wraps(desk, writer), _rotated(desk, writer, {kind: named})).status_code == 200
    assert desk.world.rows(state, writer.id) == [(5, 5, False)]
    noted()
    assert stored(write(6, epoch=2, key=desk.key_only(writer, 2))) == (6, None, True)
    # a new name, a logout, a new name, a rotation, a login
    assert [now != before for before, now in pairwise(times)] == [False, True, False, False, True]
    assert ends == [False, True, False, True, True, False]


@pytest.mark.parametrize(
    ("kind", "expected", "said"),
    [
        (KIND, 0, {}),
        ("openai_subscription", 0, {}),
        ("anthropic_api_key", 1, {}),
        ("openai_api_key", 1, {}),
        (KIND, 1, {"same_login": True}),
        ("openai_subscription", 1, {"same_login": True}),
        (KIND, 1, {"account_ref": "a" * 64}),
        ("openai_subscription", 1, {"account_ref": "a" * 64}),
    ],
)
def test_only_a_stored_subscription_is_logged_out(desk: Desk, kind: str, expected: int, said: dict[str, Any]) -> None:
    """`logout` for a kind that is no subscription, for a write that creates the record, beside `same_login` and with an
    account, which only a login names, is refused and stores nothing."""
    writer = desk.scene.writer
    record = desk.record(writer, kind, version=expected + 1)
    if expected:
        assert desk.put(writer, desk.record(writer, kind, record_id=record["header"]["id"]), 0).status_code == 200
    body = {"record": record, "expected_version": expected, "logout": True, **said}
    answer = writer.browser.put(f"/v1/me/credentials/{kind}", json=body)
    assert (answer.status_code, answer.json()["error"]) == (400, "params_invalid")
    assert [row[1] for row in desk.stored(writer, kind)] == ([1] if expected else [])


@each_kind()
@pytest.mark.parametrize("said", [{"expected_version": 0}, {"address": {"epoch": 1, "sealed": "A" * 496}}])
def test_a_new_record_and_one_that_names_an_account_are_never_the_same_login_by_id(
    desk: Desk, said: dict[str, Any], subscription_kind: str
) -> None:
    writer = desk.scene.writer
    record = desk.record(writer, subscription_kind)
    body = {"record": record, "expected_version": 1, "same_login": True, **said}
    answer = writer.browser.put(f"/v1/subscriptions/{record['header']['id']}", json=body)
    assert (answer.status_code, answer.json()["error"]) == (400, "params_invalid")
    assert desk.stored(writer, subscription_kind) == []


@each_kind()
@pytest.mark.parametrize("said", [{"expected_version": 0}, {"same_login": True}], ids=["new record", "same login"])
def test_a_new_record_and_a_login_that_stayed_are_never_logged_out_by_id(
    desk: Desk, said: dict[str, Any], subscription_kind: str
) -> None:
    """As for the write by kind (`test_only_a_stored_subscription_is_logged_out`): refused, and nothing is stored."""
    writer = desk.scene.writer
    record = desk.record(writer, subscription_kind)
    body = {"record": record, "expected_version": 1, "logout": True, **said}
    answer = writer.browser.put(f"/v1/subscriptions/{record['header']['id']}", json=body)
    assert (answer.status_code, answer.json()["error"]) == (400, "params_invalid")
    assert desk.stored(writer, subscription_kind) == []


def test_a_rotation_between_two_uploads_of_the_same_account_keeps_the_marks(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A key rotation writes every record again under the new key (`records.rotate`) and keeps the login: the next
    upload of the same account still keeps the used-up marks."""
    monkeypatch.setattr(occasions, "credential_sessions", lambda *_args, **_options: [])
    writer = desk.scene.writer
    key = limits.own_key(writer.id)
    one = "a" * 64
    first = desk.record(writer, KIND)
    assert writer.browser.put(
        f"/v1/me/credentials/{KIND}", json={"record": first, "expected_version": 0, "account_ref": one}
    ).json() == {"version": 1}
    desk.hub.clock.advance(60)
    rotated = _rotated(desk, writer, {KIND: first})
    assert _rotate(writer, 2, _wraps(desk, writer), rotated).status_code == 200
    desk.hub.clock.advance(60)
    _mark(desk, key)
    again = desk.record(writer, KIND, version=3, epoch=2, record_id=first["header"]["id"], key=desk.key_only(writer, 2))
    assert writer.browser.put(
        f"/v1/me/credentials/{KIND}", json={"record": again, "expected_version": 2, "account_ref": one}
    ).json() == {"version": 3}
    assert _marks_open(desk, key) == 1


def test_a_rotation_never_moves_the_time_of_a_naming_back(desk: Desk) -> None:
    """A naming a device measured with a clock ahead of the hub's keeps its time through a rotation, so the guard of
    `accounts.NAME` (the newer time wins) still holds against a reading made between the two times."""
    writer = desk.scene.writer
    first = desk.record(writer, KIND)
    assert writer.browser.put(
        f"/v1/me/credentials/{KIND}", json={"record": first, "expected_version": 0, "account_ref": "a" * 64}
    ).json() == {"version": 1}
    ahead = desk.hub.clock() + timedelta(hours=1)
    with storing(desk.hub.pool) as connection:
        connection.execute("UPDATE hub.subscription_account SET seen_at = %s WHERE owner_id = %s", (ahead, writer.id))
    desk.hub.clock.advance(60)
    assert _rotate(writer, 2, _wraps(desk, writer), _rotated(desk, writer, {KIND: first})).status_code == 200
    assert desk.world.rows("SELECT seen_at FROM hub.subscription_account WHERE owner_id = %s", writer.id) == [(ahead,)]


def test_an_upload_names_its_account_over_a_reading_ahead_of_the_hubs_clock(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reading measured with a device clock ahead of the hub's named account A; the upload of account B replaces
    that naming, so a later store of B is the same login (the marks stay) and a store of A is another (they end)."""
    monkeypatch.setattr(occasions, "credential_sessions", lambda *_args, **_options: [])
    writer = desk.scene.writer
    key = limits.own_key(writer.id)
    one, other = "a" * 64, "b" * 64
    first = desk.record(writer, KIND)
    record_id = first["header"]["id"]
    assert writer.browser.put(
        f"/v1/me/credentials/{KIND}", json={"record": first, "expected_version": 0, "account_ref": one}
    ).json() == {"version": 1}
    ahead = desk.hub.clock() + timedelta(hours=1)
    with storing(desk.hub.pool) as connection:
        connection.execute("UPDATE hub.subscription_account SET seen_at = %s WHERE owner_id = %s", (ahead, writer.id))

    def upload(version: int, ref: str) -> bool:
        desk.hub.clock.advance(60)
        _mark(desk, key)
        record = desk.record(writer, KIND, version=version, record_id=record_id)
        body = {"record": record, "expected_version": version - 1, "account_ref": ref}
        assert writer.browser.put(f"/v1/me/credentials/{KIND}", json=body).status_code == 200
        return _marks_open(desk, key) == 1

    assert [upload(2, other), upload(3, other), upload(4, one)] == [False, True, False]
    # a device's login after an upload, then a reading of that account by a device whose clock is ahead of the hub's:
    # the next upload of the account is another login (the device's version was never named by an upload)
    desk.hub.clock.advance(60)
    request = _request(desk, writer, desk.scene.device)
    newer = desk.record(writer, KIND, version=5, author=desk.scene.device, record_id=record_id)
    assert _own_device_put(desk.client(desk.scene.device), writer, newer, 4, request).status_code == 200
    with storing(desk.hub.pool) as connection:
        accounts.measured(connection, UUID(writer.id), None, one, desk.hub.clock() + timedelta(hours=1))
    assert upload(6, one) is False


def test_a_reading_of_the_former_token_ahead_of_the_hubs_clock_never_makes_its_account_the_same(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The upload names account B; a reading of the former token (account A), taken before the upload by a device
    whose clock is ahead of the hub's, arrives after it with a later time: it replaces the naming, but an upload of A
    is then no login of the same account (a measured naming never is), and the marks end. A reading of B itself leaves
    the upload's naming, so the next upload of B keeps them."""
    monkeypatch.setattr(occasions, "credential_sessions", lambda *_args, **_options: [])
    writer = desk.scene.writer
    key = limits.own_key(writer.id)
    one, other = "a" * 64, "b" * 64
    first = desk.record(writer, KIND)
    record_id = first["header"]["id"]
    assert writer.browser.put(
        f"/v1/me/credentials/{KIND}", json={"record": first, "expected_version": 0, "account_ref": other}
    ).json() == {"version": 1}

    def measured(ref: str) -> None:
        with storing(desk.hub.pool) as connection:
            accounts.measured(connection, UUID(writer.id), None, ref, desk.hub.clock() + timedelta(hours=1))

    def upload(version: int, ref: str) -> bool:
        desk.hub.clock.advance(60)
        _mark(desk, key)
        record = desk.record(writer, KIND, version=version, record_id=record_id)
        body = {"record": record, "expected_version": version - 1, "account_ref": ref}
        assert writer.browser.put(f"/v1/me/credentials/{KIND}", json=body).status_code == 200
        return _marks_open(desk, key) == 1

    measured(other)
    assert upload(2, other) is True
    measured(one)
    assert upload(3, one) is False


def test_a_measurement_of_another_account_during_an_upload_of_the_same_one_ends_the_marks(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two transactions: a measurement naming another account holds the naming row uncommitted while an upload of the
    account the current version's upload named arrives. The upload's same-login read waits for that row
    (`accounts.SAME`) and then finds the other account, so the marks end; without the lock it read the former naming,
    kept the marks and overwrote the measurement."""
    monkeypatch.setattr(occasions, "credential_sessions", lambda *_args, **_options: [])
    writer = desk.scene.writer
    key = limits.own_key(writer.id)
    one, other = "a" * 64, "b" * 64
    first = desk.record(writer, KIND)
    assert writer.browser.put(
        f"/v1/me/credentials/{KIND}", json={"record": first, "expected_version": 0, "account_ref": one}
    ).json() == {"version": 1}
    desk.hub.clock.advance(60)
    _mark(desk, key)
    second = desk.record(writer, KIND, version=2, record_id=first["header"]["id"])
    body = {"record": second, "expected_version": 1, "account_ref": one}
    answers: list[int] = []
    upload = threading.Thread(
        target=lambda: answers.append(writer.browser.put(f"/v1/me/credentials/{KIND}", json=body).status_code)
    )
    with storing(desk.hub.pool) as connection:
        accounts.measured(connection, UUID(writer.id), None, other, desk.hub.clock() + timedelta(seconds=1))
        upload.start()
        # released as soon as the upload waits for the naming row, not after a fixed hold (`lock_waits`)
        until_waiting(desk.hub.pool, what="the upload (for the measurement's naming row)")
        assert upload.is_alive(), "the upload did not wait for the measurement's naming row"
    upload.join(30)
    assert answers == [200]
    assert _marks_open(desk, key) == 0


def test_the_write_takes_its_time_once_it_holds_the_owner(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two transactions: a push holds the owner's principal while an upload of another login arrives. The upload
    reads its time after it got that row, so the mark it ends gets that later time as its end - the boundary after
    which `limits._STREAK` and the grace count a `429` as the new login's - and a `429` of the former login counted
    while the upload waited lies before it. Read before the lock, the end stayed at the mark's own time."""
    monkeypatch.setattr(occasions, "credential_sessions", lambda *_args, **_options: [])
    writer = desk.scene.writer
    key = limits.own_key(writer.id)
    first = desk.record(writer, KIND)
    assert desk.put(writer, first, 0).status_code == 200
    _mark(desk, key)
    marked = desk.hub.clock()
    second = desk.record(writer, KIND, version=2, record_id=first["header"]["id"])
    answers: list[int] = []
    upload = threading.Thread(target=lambda: answers.append(desk.put(writer, second, 1).status_code))
    with storing(desk.hub.pool) as connection:
        connection.execute("SELECT 1 FROM hub.principal WHERE id = %s FOR UPDATE", (writer.id,))
        upload.start()
        # released as soon as the upload waits for the principal, not after a fixed hold (`lock_waits`)
        until_waiting(desk.hub.pool, what="the upload (for the owner's principal)")
        assert upload.is_alive(), "the upload did not wait for the owner's principal"
        desk.hub.clock.advance(30)
    upload.join(30)
    assert answers == [200]
    assert desk.world.rows(
        "SELECT ended_at, ended_by FROM hub.access_limit WHERE access_key = %s AND kind = 'exhausted'", key
    ) == [(marked + timedelta(seconds=30), limits.ENDED_BY_VERSION)]


def test_a_rotation_aborted_as_a_deadlock_victim_is_run_once_more(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The rotation keeps the upload naming current before its audit row, the reverse of an outbox push that names the
    account under the audit lock: `POST /v1/me/credentials/rotate` runs a deadlock victim once more."""
    monkeypatch.setattr(occasions, "credential_sessions", lambda *_args, **_options: [])
    writer = desk.scene.writer
    first = desk.record(writer, KIND)
    assert desk.put(writer, first, 0).status_code == 200
    rotate, attempts = records.rotate, list[int]()

    def deadlocked_once(connection: Any, **options: Any) -> Any:
        attempts.append(1)
        if len(attempts) == 1:
            raise psycopg.errors.DeadlockDetected("deadlock detected")
        return rotate(connection, **options)

    monkeypatch.setattr(records, "rotate", deadlocked_once)
    assert _rotate(writer, 2, _wraps(desk, writer), _rotated(desk, writer, {KIND: first})).status_code == 200
    assert len(attempts) == 2


def test_a_rotation_leaves_the_naming_of_a_further_record_to_its_readings(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rotation keeps only the primary record's upload naming current (`records._NAMED_SINCE`): the naming of a
    further subscription the rotation leaves out keeps its time, so a reading taken after it, though before the
    rotation, still names that record's account."""
    monkeypatch.setattr(occasions, "credential_sessions", lambda *_args, **_options: [])
    writer = desk.scene.writer
    first = desk.record(writer, KIND)
    assert desk.put(writer, first, 0).status_code == 200
    further = UUID(str(_created(desk, writer)["header"]["id"]))
    start = desk.hub.clock()
    with storing(desk.hub.pool) as connection:
        accounts.measured(connection, UUID(writer.id), further, "c" * 64, start)
    desk.hub.clock.advance(60)
    assert _rotate(writer, 2, _wraps(desk, writer), _rotated(desk, writer, {KIND: first})).status_code == 200
    with storing(desk.hub.pool) as connection:
        accounts.measured(connection, UUID(writer.id), further, "d" * 64, start + timedelta(seconds=30))
    rows = desk.world.rows("SELECT account_ref FROM hub.subscription_account WHERE credential_id = %s", str(further))
    assert rows == [("d" * 64,)]


def test_the_marks_end_with_the_write_also_when_the_occasion_fails(desk: Desk, calls: list[Call]) -> None:
    """The marks end in the transaction of the record's write (`occasions.new_version`), not in the decision after
    the answer (`agent_hub.models.pending`): a decision that fails keeps its open row for the retry, and the new login
    is not left unused until the mark's time meanwhile."""
    writer = desk.scene.writer
    key = limits.own_key(writer.id)
    _mark(desk, key)
    fails.append("database")
    first = desk.record(writer, KIND)
    assert desk.put(writer, first, 0).status_code == 200
    assert calls == []
    assert _open(desk) == 1
    assert _marks_open(desk, key) == 0
    # a refused write (a version that is stored already) rolls the end back: the mark stays
    _mark(desk, key)
    stale = desk.record(writer, KIND, version=1, record_id=first["header"]["id"])
    assert desk.put(writer, stale, 0).status_code == 409
    assert _marks_open(desk, key) == 1


def test_a_repeat_of_the_stored_record_ends_no_mark(desk: Desk, calls: list[Call]) -> None:
    """A repeat of the bytes stored already (a client's retry after a lost answer, a device repeating its login) is an
    idempotent write that stores no new version (`records.put_record`): it ends no mark, also one the new login's own
    `429` made after the write. Only the write of a new version ends them."""
    writer, device = desk.scene.writer, desk.scene.device
    key = limits.own_key(writer.id)
    _mark(desk, key)
    first = desk.record(writer, KIND)
    assert desk.put(writer, first, 0).json() == {"version": 1}
    assert _marks_open(desk, key) == 0
    # the same upload again: no new version, the mark made since stays
    _mark(desk, key)
    assert desk.put(writer, first, 0).json() == {"version": 1}
    assert _marks_open(desk, key) == 1
    # a login on the device, then the same login again
    request = _request(desk, writer, device)
    newer = desk.record(writer, KIND, version=2, author=device, record_id=first["header"]["id"])
    assert _own_device_put(desk.client(device), writer, newer, 1, request).json() == {"version": 2}
    assert _marks_open(desk, key) == 0
    _mark(desk, key)
    assert _own_device_put(desk.client(device), writer, newer, 1, request).json() == {"version": 2}
    assert _marks_open(desk, key) == 1


def test_a_repeat_of_the_stored_upload_names_no_account_again(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """A repeat of the stored upload writes no version, so it leaves the naming a measurement of another account made
    since the write: the next upload of the first account then is no login of the same account and ends the marks."""
    monkeypatch.setattr(occasions, "credential_sessions", lambda *_args, **_options: [])
    writer = desk.scene.writer
    key = limits.own_key(writer.id)
    one, other = "a" * 64, "b" * 64
    first = desk.record(writer, KIND)
    upload = {"record": first, "expected_version": 0, "account_ref": one}
    assert writer.browser.put(f"/v1/me/credentials/{KIND}", json=upload).json() == {"version": 1}
    with storing(desk.hub.pool) as connection:
        accounts.measured(connection, UUID(writer.id), None, other, desk.hub.clock() + timedelta(seconds=1))
    desk.hub.clock.advance(60)
    assert writer.browser.put(f"/v1/me/credentials/{KIND}", json=upload).json() == {"version": 1}
    _mark(desk, key)
    second = desk.record(writer, KIND, version=2, record_id=first["header"]["id"])
    body = {"record": second, "expected_version": 1, "account_ref": one}
    assert writer.browser.put(f"/v1/me/credentials/{KIND}", json=body).json() == {"version": 2}
    assert _marks_open(desk, key) == 0


def test_a_write_aborted_as_a_deadlock_victim_is_run_once_more(
    desk: Desk, calls: list[Call], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An outbox push takes the lock of the audit chain and the rows of `hub.access_limit` in either order, so the write
    of an own subscription, which ends its marks and appends audit rows, may be chosen as a deadlock victim: both
    credential routes run it once more, as the outbox route does. The aborted attempt rolled its end of the mark back;
    the second one ends it once."""
    writer, device = desk.scene.writer, desk.scene.device
    key = limits.own_key(writer.id)
    stored = records.put_record
    attempts: list[str] = []

    def deadlocked_once(connection: Any, **options: Any) -> Any:
        attempts.append(options["kind"])
        if len(attempts) % 2 == 1:
            raise psycopg.errors.DeadlockDetected("deadlock detected")
        return stored(connection, **options)

    monkeypatch.setattr(records, "put_record", deadlocked_once)
    _mark(desk, key)
    first = desk.record(writer, KIND)
    assert desk.put(writer, first, 0).status_code == 200
    assert (_marks_open(desk, key), _by_version(desk, key)) == (0, 1)
    # the device's write the same way
    _mark(desk, key)
    request = _request(desk, writer, device)
    newer = desk.record(writer, KIND, version=2, author=device, record_id=first["header"]["id"])
    assert _own_device_put(desk.client(device), writer, newer, 1, request).status_code == 200
    assert (_marks_open(desk, key), _by_version(desk, key)) == (0, 2)
    assert attempts == [KIND] * 4
    assert len(calls) == 2


def _by_version(desk: Desk, key: str) -> int:
    """The marks of `key` a new version ended."""
    [(count,)] = desk.world.rows(
        "SELECT count(*) FROM hub.access_limit WHERE access_key = %s AND ended_by = 'version'", key
    )
    return int(count)


_MARK = (
    "INSERT INTO hub.access_limit (id, access_key, kind, reason, at, until, org_id, session_id, device_id, created_at)"
    " VALUES (gen_random_uuid(), %s, 'exhausted', 'retry_after', %s, %s, gen_random_uuid(), gen_random_uuid(), %s, %s)"
)
_BLOCK = (
    "INSERT INTO hub.access_limit (id, access_key, kind, at, until, ended_at, org_id, session_id, device_id,"
    " created_at) VALUES (gen_random_uuid(), %s, 'blocked', %s, NULL, NULL, gen_random_uuid(), gen_random_uuid(),"
    " %s, %s)"
)
_UNENDED = "SELECT count(*) FROM hub.access_limit WHERE access_key = %s AND kind = 'exhausted' AND ended_at IS NULL"


def _mark(desk: Desk, key: str) -> None:
    """A provider's wait of three days marks `key` used up; every earlier mark of it ended before."""
    now = desk.hub.clock()
    with storing(desk.hub.pool) as connection:
        connection.execute("UPDATE hub.access_limit SET ended_at = %s WHERE access_key = %s", (now, key))
        connection.execute(_MARK, (key, now, now + timedelta(days=3), desk.scene.device.id, now))


def _marks_open(desk: Desk, key: str) -> int:
    """The `exhausted` marks of `key` that have not ended."""
    [(count,)] = desk.world.rows(_UNENDED, key)
    return int(count)


def _block(desk: Desk, key: str) -> None:
    """A provider's refusal blocks `key`; no other block of it is open."""
    assert _blocks_open(desk, key) == 0
    now = desk.hub.clock()
    with storing(desk.hub.pool) as connection:
        connection.execute(_BLOCK, (key, now, desk.scene.device.id, now))
    assert _blocks_open(desk, key) == 1


def _blocks_open(desk: Desk, key: str) -> int:
    """The blocks of `key` that have not ended."""
    [(count,)] = desk.world.rows(
        "SELECT count(*) FROM hub.access_limit WHERE access_key = %s AND kind = 'blocked' AND ended_at IS NULL", key
    )
    return int(count)


def test_a_further_subscription_is_an_occasion(desk: Desk, calls: list[Call]) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    record = _created(desk, writer)
    record_id = str(record["header"]["id"])
    assert calls == [(writer.id, KIND, record_id, False)]
    # a new version from a device (a renewal of its token)
    request = _request(desk, writer, device)
    newer = _record(desk, writer, record_id=record_id, version=2, author=device)
    assert _device_put(desk.client(device), writer, newer, 1, request).status_code == 200
    assert calls[1:] == [(writer.id, KIND, record_id, False)]
    # a refused write (a version that is stored already) is no occasion
    assert _put(writer, _record(desk, writer, record_id=record_id, version=2), 1).status_code == 409
    assert len(calls) == 2
    # removed: the sessions on it are decided again as well
    assert writer.browser.delete(f"/v1/subscriptions/{record_id}").status_code == 200
    assert calls[2:] == [(writer.id, KIND, record_id, False)]
    assert _open(desk) == 0
