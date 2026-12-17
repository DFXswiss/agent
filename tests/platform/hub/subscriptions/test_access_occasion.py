"""U-HUB-subscriptions (KONZEPT E-73, ADR-818 section 6, step 4): every write of a model access record is an occasion
for the hub to decide the access of live sessions again - the owner's own record (`/v1/me/credentials/{kind}`, by a
browser or by a device after a login) and a further subscription (`/v1/subscriptions/{id}`, whose record also seals
its release). Each route calls `agent_hub.models.occasions.credential` after the commit of the record's write, in a
transaction of its own (`credential_stored`: the write holds the lock of the audit chain, and a decision locks task
rows first), and sends what the decisions announce after that commit. What
the occasion decides is tested with real sessions in `tests/platform/hub/models/test_occasions.py`."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.models import occasions
from agent_hub.stream.publish import MemoryPublisher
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
from tests.platform.hub.subscriptions.test_records import KIND, _created, _device_put, _put, _record, _request

Call = tuple[str, str, str | None, bool]


@pytest.fixture
def calls(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> list[Call]:
    """The occasions the routes name, each announcing one hint like a decision that changed an order."""
    seen: list[Call] = []

    def credential(connection: Any, owner: UUID, kind: str, now: Any, **options: Any) -> list[UUID]:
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
        assert options["notices"] is not None
        record = options.get("record")
        seen.append((str(owner), kind, None if record is None else str(record), bool(options.get("removed", False))))
        options["effects"].hint(desk.scene.device.id, "reconcile", {"occasion": len(seen)})
        return []

    monkeypatch.setattr(occasions, "credential", credential)
    return seen


fails: list[str] = []
"""The next occasions fail, one each (a test puts a message in)."""


def test_an_occasion_that_fails_is_logged_and_keeps_the_stored_record(
    desk: Desk, calls: list[Call], published: MemoryPublisher, caplog: pytest.LogCaptureFixture
) -> None:
    """The record is committed before the hub decides again: a decision that fails never turns the stored record
    into an error - it is logged, and the runner's refusal and the periodic job decide again."""
    writer = desk.scene.writer
    fails.append("database")
    first = desk.record(writer, KIND)
    with caplog.at_level(logging.WARNING, logger="agent_hub.scheduler"):
        assert desk.put(writer, first, 0).status_code == 200
    assert calls == []
    assert _announced(published) == []
    [line] = [record.getMessage() for record in caplog.records if "access.occasion_failed" in record.getMessage()]
    assert line == f"access.occasion_failed owner={writer.id} kind={KIND} error=RuntimeError"
    # the record is stored
    assert writer.browser.get(f"/v1/me/credentials/{KIND}").status_code == 200


def _announced(published: MemoryPublisher) -> list[int]:
    """The hints of the occasions that reached the device, in order."""
    return [entry.data["occasion"] for entry in published.items() if "occasion" in entry.data]


def test_the_owners_own_record_is_an_occasion(desk: Desk, calls: list[Call], published: MemoryPublisher) -> None:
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
    # a refused write (a version that is stored already) is no occasion
    stale = desk.record(writer, KIND, version=2, record_id=first["header"]["id"])
    assert desk.put(writer, stale, 1).status_code == 409
    assert len(calls) == 2
    # removed
    assert writer.browser.delete(f"/v1/me/credentials/{KIND}").status_code == 200
    assert calls[2:] == [(writer.id, KIND, None, True)]
    # each time after the commit: what the decisions announce goes out
    assert _announced(published) == [1, 2, 3]
    assert writer.browser.delete(f"/v1/me/credentials/{KIND}").status_code == 404
    assert len(calls) == 3


def test_only_a_login_of_the_account_the_record_holds_is_the_same_account(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-818 section 6, amendment 2026-12-17: the occasion of a stored own subscription keeps its used-up marks
    only for an upload that names the account its current version was named with (the owner tool's sync of the same
    login, `accounts.same`); a first upload, another account, an upload that names none (a setup token) and a login
    on a device end them."""
    seen: list[bool] = []

    def credential(connection: Any, owner: UUID, kind: str, now: Any, **options: Any) -> list[UUID]:
        seen.append(options["same_account"])
        return []

    monkeypatch.setattr(occasions, "credential", credential)
    writer, device = desk.scene.writer, desk.scene.device
    first = desk.record(writer, KIND)
    record_id = first["header"]["id"]

    def upload(version: int, ref: str | None) -> None:
        record = first if version == 1 else desk.record(writer, KIND, version=version, record_id=record_id)
        body = {"record": record, "expected_version": version - 1, **({} if ref is None else {"account_ref": ref})}
        assert writer.browser.put(f"/v1/me/credentials/{KIND}", json=body).status_code == 200

    one, other = "a" * 64, "b" * 64
    upload(1, one)  # nothing was named before
    upload(2, one)  # the sync stores the same login again
    upload(3, other)  # a login of another account
    upload(4, None)  # a setup token names no account
    upload(5, other)  # the version before named none: the account is unknown
    upload(6, other)
    assert seen == [False, True, False, False, False, True]
    # a login on a device may be any account
    request = _request(desk, writer, device)
    newer = desk.record(writer, KIND, version=7, author=device, record_id=record_id)
    assert _own_device_put(desk.client(device), writer, newer, 6, request).status_code == 200
    assert seen[6:] == [False]


def test_a_renewal_of_the_stored_login_by_its_device_is_the_same_account(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A device's renewal of the stored login (`renewal: true`, the second program's subscription) is a login of the
    same account: its occasion keeps the used-up marks (`limits.renewed`); the login that stored it may be any."""
    seen: list[bool] = []

    def credential(connection: Any, owner: UUID, kind: str, now: Any, **options: Any) -> list[UUID]:
        seen.append(options["same_account"])
        return []

    monkeypatch.setattr(occasions, "credential", credential)
    writer, device = desk.scene.writer, desk.scene.device
    online(desk, device)
    program_device(desk, device)
    first = desk.record(writer, "openai_subscription", author=device, body=PROGRAM_LOGIN)
    request_id = _own_request(desk, writer, device, "program.login", body=LOGIN_BODY)
    assert _own_device_put(desk.client(device), writer, first, 0, request_id).json() == {"version": 1}
    assert polls(desk, device) == [writer.id]
    body = {**PROGRAM_LOGIN, "token": "t2", "refresh_token": "r2"}
    renewed = desk.record(
        writer, "openai_subscription", author=device, version=2, record_id=first["header"]["id"], body=body
    )
    assert _renew(desk.client(device), writer, renewed, 1).json() == {"version": 2}
    assert seen == [False, True]


def test_a_further_subscription_is_an_occasion(desk: Desk, calls: list[Call], published: MemoryPublisher) -> None:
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
    assert _announced(published) == [1, 2, 3]
