"""U-HUB-models (ADR-1191, pull request #1942): the signature checks of the subscription records leave the request path
of the access decision without ever being skipped - every write of a subscription record keeps the check it made of the
bytes it stores (`verdict.keep`, from `records.verified_record`), the job `subscriptions.warm_signatures`
makes the check of every stored record before the hub serves and every hour (`verdict.warm`), and a verdict that meets
bytes not checked yet checks them itself."""

from __future__ import annotations

import logging
import secrets
from collections.abc import Callable
from functools import partial
from typing import Any
from uuid import UUID

import pytest

from agent_hub.credentials import records
from agent_hub.crypto import credential as credential_format
from agent_hub.crypto import signed
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical, format_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.keys import Identity, ed25519_verify
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.subscriptions import jobs, verdict
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import T0, _further
from tests.platform.hub.orgs.support import REGISTERED


@pytest.fixture(autouse=True)
def empty_checks() -> None:
    """Every test starts with no check kept, as a hub right after its start before the job ran."""
    with verdict._SIGNED_LOCK:
        verdict._SIGNED.clear()


@pytest.fixture
def checks(monkeypatch: pytest.MonkeyPatch) -> list[bytes]:
    """The signatures every real check verifies: `verdict.verify_stored` as the verdict calls it
    on the stored bytes, and `records.ed25519_verify` as a write checks the record it receives."""
    made: list[bytes] = []
    stored = verdict.verify_stored
    received = ed25519_verify

    def counted(header: Any, ct: bytes, sig: bytes, key: bytes) -> dict[str, object]:
        made.append(sig)
        return stored(header, ct, sig, key)

    def counted_received(key: bytes, sig: bytes, message: bytes) -> None:
        made.append(sig)
        received(key, sig, message)

    monkeypatch.setattr(verdict, "verify_stored", counted)
    monkeypatch.setattr(records, "ed25519_verify", counted_received)
    return made


def _records(keys: Keys, count: int) -> list[tuple[UUID, UUID]]:
    owner = keys.bill.scene.reader.id
    return [(UUID(_further(keys, owner)), UUID(owner)) for _ in range(count)]


def _verdicts(keys: Keys, pairs: list[tuple[UUID, UUID]]) -> dict[UUID, str]:
    with keys.hub.pool.connection() as connection:
        return verdict.of_records(connection, pairs, None)


def _warm(keys: Keys) -> int:
    return verdict.warm(lambda: transaction(keys.hub.pool), keys.hub.config.platform_root_key)


def test_the_start_job_checks_every_stored_record_so_no_verdict_checks_again(keys: Keys, checks: list[bytes]) -> None:
    pairs = _records(keys, 5)
    forged = (UUID(_further(keys, keys.bill.scene.reader.id, forged=True)), pairs[0][1])
    keys.execute(
        "UPDATE hub.credential SET kind = 'github', address = NULL, address_epoch = NULL WHERE id = %s",
        _further(keys, keys.bill.scene.reader.id),
    )
    assert _warm(keys) == 6  # the five, the forged one; the record of another kind is no subscription
    assert len(checks) == 6
    checks.clear()
    found = _verdicts(keys, [*pairs, forged])
    assert checks == []  # every check was made by the job: a request checks nothing
    assert found == {**dict.fromkeys((pair[0] for pair in pairs), verdict.VERIFIED), forged[0]: verdict.UNVERIFIABLE}


def test_a_verdict_that_meets_bytes_not_checked_yet_checks_them_itself(keys: Keys, checks: list[bytes]) -> None:
    pairs = _records(keys, 3)
    assert set(_verdicts(keys, pairs).values()) == {verdict.VERIFIED}
    assert len(checks) == 3  # nothing was skipped while no job had run
    checks.clear()
    assert set(_verdicts(keys, pairs).values()) == {verdict.VERIFIED}
    assert checks == []


def test_the_job_judges_page_by_page_and_at_most_what_is_kept(
    keys: Keys, checks: list[bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _warm(keys) == 0  # nothing stored: one empty page
    pairs = _records(keys, 5)
    monkeypatch.setattr(verdict, "WARM_PAGE", 2)
    monkeypatch.setattr(verdict, "SIGNED_KEPT", 3)
    assert _warm(keys) == 3  # pages of two, then one, then the cache is full: the next page is not read
    assert len(checks) == 3
    monkeypatch.setattr(verdict, "SIGNED_KEPT", 8192)
    checks.clear()
    assert _warm(keys) == 5
    first = sorted(pair[0] for pair in pairs)[:3]
    assert len(checks) == 2  # the three of the first pass are kept (`SIGNED_KEPT` evicts the oldest only beyond it)
    assert set(_verdicts(keys, [pair for pair in pairs if pair[0] in first]).values()) == {verdict.VERIFIED}


def test_the_job_runs_before_the_first_request_and_every_hour_and_never_stops_the_start(
    keys: Keys, checks: list[bytes], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _records(keys, 2)
    [job] = [job for job in jobs.JOBS if job.name == "subscriptions.warm_signatures"]
    # a job `at_start`: `JobRunner.prepare` runs it before the hub serves (ADR-1882, "Built: a limit per program")
    # and its first pass beside the requests comes 5 s later or more
    assert (job.at_start, job.interval_seconds, job.initial_delay_seconds) == (True, 3600.0, 5.0)
    assert job.run(keys.hub.app.state.hub) == 2
    assert len(checks) == 2
    # a pass that cannot read its page is logged and raises nothing, so `prepare` does not fail the start for it
    caplog.set_level(logging.WARNING, logger=verdict.LOG.name)
    monkeypatch.setattr(verdict, "_WARM", "SELECT 1/0 WHERE %s::text[] IS NOT NULL AND %s::uuid IS NOT NULL LIMIT %s")
    assert job.run(keys.hub.app.state.hub) == 0
    assert [record.getMessage() for record in caplog.records] == [
        "subscriptions.warm_signatures page_failed error=DivisionByZero"
    ]


def test_a_failing_owner_or_platform_state_leaves_the_rest_to_the_job(
    keys: Keys, checks: list[bytes], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger=verdict.LOG.name)
    reader, writer = keys.bill.scene.reader.id, keys.bill.scene.writer.id
    _records(keys, 2)
    broken = UUID(_further(keys, writer))
    original = verdict.of_records

    def failing(connection: Any, pairs: list[tuple[UUID, UUID]], *args: Any, **kwargs: Any) -> dict[UUID, str]:
        if any(owner == UUID(writer) for _record, owner in pairs):
            connection.execute("SELECT 1/0")  # a failed statement inside the owner's savepoint
        return original(connection, pairs, *args, **kwargs)

    monkeypatch.setattr(verdict, "of_records", failing)
    assert _warm(keys) == 2  # the reader's two; the writer's record failed and is left to the requests
    assert len(checks) == 2
    assert [record.getMessage() for record in caplog.records] == [
        f"subscriptions.warm_signatures owner_failed owner={writer} error=DivisionByZero"
    ]
    # the verdict of the record left out checks it in the request, as every miss
    checks.clear()
    monkeypatch.setattr(verdict, "of_records", original)
    assert _verdicts(keys, [(broken, UUID(writer))]) == {broken: verdict.VERIFIED}
    assert len(checks) == 1
    # a platform state that cannot be read leaves out its page, logged by the kind of the failure
    caplog.clear()

    def unreadable(connection: Any, root_key: bytes) -> None:
        raise CryptoError("log_chain")

    monkeypatch.setattr(verdict, "platform_state", unreadable)
    assert _warm(keys) == 0
    assert [record.getMessage() for record in caplog.records] == [
        "subscriptions.warm_signatures platform_unreadable error=CryptoError"
    ]
    assert reader  # the reader's records were judged above


def _sealed(record: str, owner: str, signer: Identity, kind: str = "claude_subscription") -> dict[str, Any]:
    fields = credential_format.new_header(
        id=record, owner=owner, kind=kind, version=1, epoch=1, author=owner, ts=format_time(T0)
    )
    return credential_format.seal_credential(secrets.token_bytes(32), fields, b"{}", signer.sig)


def test_a_written_subscription_record_keeps_the_check_of_the_write(keys: Keys, checks: list[bytes]) -> None:
    owner = keys.bill.scene.reader.id
    signer = REGISTERED[owner]
    author = records.Author(UUID(owner), "user", signer.sig_public())
    record = _sealed(str(uuid7()), owner, signer)
    header = records.verify_record(record, owner=UUID(owner), kind="claude_subscription", author=author, epoch=1)
    assert len(checks) == 1  # the write's own check, made once
    # the bytes every writer stores (`_checked_content`, `rotate`, `orgowned`) under the writer's key
    stored = (canonical(dict(header)).decode("ascii"), b64u_decode(record["ct"]), b64u_decode(record["sig"]))
    checks.clear()
    assert verdict._signed_epoch(*stored, signer.sig_public()) == 1
    assert checks == []
    # the check of the stored bytes made anew gives the answer that was kept
    with verdict._SIGNED_LOCK:
        verdict._SIGNED.clear()
    assert verdict._signed_epoch(*stored, signer.sig_public()) == 1
    assert len(checks) == 1
    # a record of another kind is no subscription: no check of it is kept
    with verdict._SIGNED_LOCK:
        verdict._SIGNED.clear()
    other = _sealed(str(uuid7()), owner, signer, kind="anthropic_api_key")
    records.verify_record(other, owner=UUID(owner), kind="anthropic_api_key", author=author, epoch=1)
    assert not verdict._SIGNED


def test_the_kept_check_of_a_write_answers_only_for_its_bytes_and_key(checks: list[bytes]) -> None:
    """Another ciphertext, signature, header or key is checked anew and does not verify."""
    owner, signer = str(uuid7()), Identity.generate()
    author = records.Author(UUID(owner), "user", signer.sig_public())
    record, other = (_sealed(str(uuid7()), owner, signer) for _ in range(2))
    records.verify_record(record, owner=UUID(owner), kind="claude_subscription", author=author, epoch=1)
    checks.clear()
    header, ct, sig = _stored(record)
    other_header, other_ct, other_sig = _stored(other)
    key = signer.sig_public()
    for parts in (
        (other_header, ct, sig, key),
        (header, other_ct, sig, key),
        (header, ct, other_sig, key),
        (header, ct, sig, Identity.generate().sig_public()),
    ):
        assert verdict._signed_epoch(*parts) is None
    assert len(checks) == 4


def _stored(record: dict[str, Any]) -> tuple[str, bytes, bytes]:
    return canonical(record["header"]).decode("ascii"), b64u_decode(record["ct"]), b64u_decode(record["sig"])


def _answer(check: Callable[[], object]) -> object:
    try:
        return check()
    except CryptoError as error:
        return error.code


def test_the_check_of_a_write_answers_as_the_reference_check() -> None:
    """`records._checked`, which keeps the parts it makes, and `signed.verify` give the same header and ciphertext for a
    good record and the same code for every fault, also where a record has two of them."""
    owner, signer = str(uuid7()), Identity.generate()
    good = _sealed(str(uuid7()), owner, signer)
    header, big = good["header"], b64u_encode(b"x" * (credential_format.MAX_CT_BYTES + 1))
    cases: dict[str, tuple[object, object]] = {
        "good": (good, None),
        "no record": ([], "header_invalid"),
        "a key too few": ({"header": header, "ct": good["ct"]}, "header_invalid"),
        "a key too many": ({**good, "more": 1}, "header_invalid"),
        "a header of another version": ({**good, "header": {**header, "v": 2}}, "header_invalid"),
        "a header that is not ASCII": ({**good, "header": {**header, "id": "\u00e4"}}, "non_ascii"),
        "a ciphertext that is no text": ({**good, "ct": 1}, "header_invalid"),
        "a ciphertext with padding": ({**good, "ct": good["ct"] + "="}, "header_invalid"),
        "a ciphertext too long": ({**good, "ct": big}, "size_exceeded"),
        "too long and a malformed signature": ({**good, "ct": big, "sig": "!"}, "size_exceeded"),
        "a malformed signature": ({**good, "sig": "!"}, "signature_invalid"),
        "a signature that is no text": ({**good, "sig": None}, "signature_invalid"),
        "a short signature": ({**good, "sig": good["sig"][:-4]}, "signature_invalid"),
        "a changed header": ({**good, "header": {**header, "version": 2}}, "signature_invalid"),
        "the signature of another": ({**good, "sig": _sealed(str(uuid7()), owner, signer)["sig"]}, "signature_invalid"),
    }
    key = signer.sig_public()
    for name, (record, code) in cases.items():
        expected = _answer(partial(signed.verify, credential_format.FORMAT, record, key))
        found = _answer(partial(records._checked, record, key))
        if isinstance(found, records.Verified):
            assert (found.header, found.ct) == expected, name
            assert (found.header_text, found.sig) == (canonical(header).decode("ascii"), b64u_decode(good["sig"])), name
            assert code is None, name
        else:
            assert found == expected == code, name
    other = Identity.generate().sig_public()
    assert _answer(lambda: records._checked(good, other)) == "signature_invalid"


def test_a_refused_record_keeps_no_check(keys: Keys) -> None:
    """Every refusal of `verify_record` comes before the check is kept: the oversized record, the forged signature, a
    header of another owner and a stale epoch."""
    owner = keys.bill.scene.reader.id
    signer = REGISTERED[owner]
    author = records.Author(UUID(owner), "user", signer.sig_public())
    kind = "claude_subscription"
    oversized = {**_sealed(str(uuid7()), owner, signer), "ct": "A" * (records.MAX_CT_CHARS + 1)}
    forged = _sealed(str(uuid7()), owner, Identity.generate())
    cases = (
        (oversized, UUID(owner), 1, "size_exceeded"),
        (forged, UUID(owner), 1, "signature_invalid"),
        (_sealed(str(uuid7()), owner, signer), uuid7(), 1, "header_invalid"),
        (_sealed(str(uuid7()), owner, signer), UUID(owner), 2, "epoch_stale"),
    )
    for record, named, epoch, code in cases:
        with pytest.raises(HubError) as refused:
            records.verify_record(record, owner=UUID(str(named)), kind=kind, author=author, epoch=epoch)
        assert refused.value.code == code
    assert not verdict._SIGNED


def test_the_checks_a_write_keeps_stay_within_the_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(verdict, "SIGNED_KEPT", 2)
    for index in range(3):
        verdict.keep(str(index), b"ct", b"sig", b"key", index)
    assert list(verdict._SIGNED.values()) == [1, 2]
