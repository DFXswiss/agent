"""U-HUB-models (ADR-1191, pull request #1942): the signature checks of the subscription records leave the request path
of the access decision without ever being skipped - every write of a subscription record has the check of the bytes
it stores made in a worker (`verdict.prepare`, from `records.verify_record`), the job `subscriptions.warm_signatures`
makes the check of every stored record at the hub's start and every hour (`verdict.warm`), and a verdict that meets
bytes not checked yet checks them itself."""

from __future__ import annotations

import logging
import secrets
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest

from agent_hub.credentials import records
from agent_hub.crypto import credential as credential_format
from agent_hub.crypto.encoding import b64u_decode, canonical, format_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.keys import Identity
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.subscriptions import jobs, verdict
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import T0, _further
from tests.platform.hub.orgs.support import REGISTERED


@pytest.fixture(autouse=True)
def empty_checks() -> Iterator[None]:
    """Every test starts with no check kept, as a hub right after its start before the job ran."""
    _settle()
    with verdict._SIGNED_LOCK:
        verdict._SIGNED.clear()
    yield
    _settle()


def _settle() -> None:
    """Wait until the worker of `verdict.prepare` made every check handed to it."""
    verdict._CHECKS.submit(lambda: None).result(timeout=30)


@pytest.fixture
def checks(monkeypatch: pytest.MonkeyPatch) -> list[bytes]:
    """The signatures every real check verifies: `credential_format.verify_stored_credential` as the verdict calls it
    on the stored bytes, and `verify_credential` as a write checks the record it receives."""
    made: list[bytes] = []
    stored = credential_format.verify_stored_credential
    received = credential_format.verify_credential

    def counted(header: Any, ct: bytes, sig: bytes, key: bytes) -> dict[str, object]:
        made.append(sig)
        return stored(header, ct, sig, key)

    def counted_received(record: Any, key: bytes) -> dict[str, object]:
        made.append(b64u_decode(record["sig"]))
        return received(record, key)

    monkeypatch.setattr(credential_format, "verify_stored_credential", counted)
    monkeypatch.setattr(credential_format, "verify_credential", counted_received)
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
    keys.execute("UPDATE hub.credential SET kind = 'github' WHERE id = %s", _further(keys, keys.bill.scene.reader.id))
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


def test_the_job_runs_right_after_the_start_and_every_hour_without_holding_the_start(
    keys: Keys, checks: list[bytes]
) -> None:
    _records(keys, 2)
    [job] = [job for job in jobs.JOBS if job.name == "subscriptions.warm_signatures"]
    # no job `at_start`: `JobRunner.prepare` neither waits for it nor fails the start for it
    assert (job.at_start, job.interval_seconds, job.initial_delay_seconds) == (False, 3600.0, 0.0)
    assert job.run(keys.hub.app.state.hub) == 2
    assert len(checks) == 2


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


def test_a_written_subscription_record_is_checked_at_the_write_outside_the_request(
    keys: Keys, checks: list[bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = keys.bill.scene.reader.id
    signer = REGISTERED[owner]
    author = records.Author(UUID(owner), "user", signer.sig_public())
    record = _sealed(str(uuid7()), owner, signer)
    handed: list[tuple[str, bytes, bytes, bytes]] = []
    original = verdict.prepare

    def watched(header_text: str, ct: bytes, sig: bytes, key: bytes) -> Any:
        handed.append((header_text, ct, sig, key))
        return original(header_text, ct, sig, key)

    monkeypatch.setattr(verdict, "prepare", watched)
    header = records.verify_record(record, owner=UUID(owner), kind="claude_subscription", author=author, epoch=1)
    # the bytes every writer stores (`_checked_content`, `rotate`, `orgowned`) under the writer's key
    stored = (canonical(dict(header)).decode("ascii"), b64u_decode(record["ct"]), b64u_decode(record["sig"]))
    assert handed == [(*stored, signer.sig_public())]
    _settle()
    assert len(checks) == 2  # the write's own check, and the one of the worker on the stored bytes
    digest = verdict._signed_digest(*stored, signer.sig_public())
    with verdict._SIGNED_LOCK:
        assert verdict._SIGNED[digest] == 1  # the epoch the verdict of the record reads later
    checks.clear()
    assert verdict._signed_epoch(*stored, signer.sig_public()) == 1
    assert checks == []
    # a record of another kind is no subscription: nothing is handed to the worker
    other = _sealed(str(uuid7()), owner, signer, kind="anthropic_api_key")
    records.verify_record(other, owner=UUID(owner), kind="anthropic_api_key", author=author, epoch=1)
    assert len(handed) == 1


def test_a_refused_record_hands_nothing_to_the_worker(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every refusal of `verify_record` comes before the check of the stored bytes: the oversized record, the forged
    signature, a header of another owner and a stale epoch."""
    owner = keys.bill.scene.reader.id
    signer = REGISTERED[owner]
    author = records.Author(UUID(owner), "user", signer.sig_public())
    handed: list[object] = []
    monkeypatch.setattr(verdict, "prepare", lambda *parts: handed.append(parts))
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
    assert handed == []


def test_a_check_prepared_for_a_signature_that_does_not_verify_keeps_none(checks: list[bytes]) -> None:
    owner, signer = str(uuid7()), Identity.generate()
    record = _sealed(str(uuid7()), owner, signer)
    stored = (canonical(record["header"]).decode("ascii"), b64u_decode(record["ct"]), b64u_decode(record["sig"]))
    assert verdict.prepare(*stored, signer.sig_public()).result(timeout=30) == 1
    assert verdict.prepare(*stored, Identity.generate().sig_public()).result(timeout=30) is None
    assert len(checks) == 2


def test_an_empty_held_block_hands_nothing_to_the_worker(checks: list[bytes]) -> None:
    """A `held` block in which `prepare` gets no check gives the worker no job, and the next check outside a block
    goes to the worker at once again (`held` resets the held checks when it ends)."""
    with verdict.held():
        pass
    _settle()
    assert checks == []
    owner, signer = str(uuid7()), Identity.generate()
    record = _sealed(str(uuid7()), owner, signer)
    stored = (canonical(record["header"]).decode("ascii"), b64u_decode(record["ct"]), b64u_decode(record["sig"]))
    assert verdict.prepare(*stored, signer.sig_public()).result(timeout=30) == 1
    assert len(checks) == 1


def test_a_held_block_hands_its_checks_to_the_worker_when_it_ends(checks: list[bytes]) -> None:
    """`verdict.held` (the rotation of an organization's key, `orgowned.rotate_org`): the checks `prepare` gets inside
    the block wait until it ends - also through a nested block - and are then all made by the worker, each with its
    result in its future; none is skipped."""
    owner, signer = str(uuid7()), Identity.generate()
    stored: list[tuple[str, bytes, bytes]] = []
    for _ in range(3):
        record = _sealed(str(uuid7()), owner, signer)
        header = canonical(record["header"]).decode("ascii")
        stored.append((header, b64u_decode(record["ct"]), b64u_decode(record["sig"])))
    with verdict.held():
        first = verdict.prepare(*stored[0], signer.sig_public())
        with verdict.held():
            second = verdict.prepare(*stored[1], Identity.generate().sig_public())
        third = verdict.prepare(*stored[2], signer.sig_public())
        _settle()
        assert checks == []
        assert [first.done(), second.done(), third.done()] == [False, False, False]
    assert [first.result(timeout=30), second.result(timeout=30), third.result(timeout=30)] == [1, None, 1]
    assert len(checks) == 3
    # outside a block a check goes to the worker at once, as before
    _settle()
    assert verdict.prepare(*stored[0], signer.sig_public()).result(timeout=30) == 1


def test_a_failing_check_in_a_held_block_ends_in_its_future_and_the_next_check_goes_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A check of a `held` block that fails with something other than a `CryptoError` carries exactly that error in
    its future, as `ThreadPoolExecutor.submit` does, and the next check of the same block still gets its result."""
    owner, signer = str(uuid7()), Identity.generate()
    stored: list[tuple[str, bytes, bytes]] = []
    for _ in range(2):
        record = _sealed(str(uuid7()), owner, signer)
        header = canonical(record["header"]).decode("ascii")
        stored.append((header, b64u_decode(record["ct"]), b64u_decode(record["sig"])))
    error = RuntimeError("check failed")
    original = credential_format.verify_stored_credential

    def failing(header: Any, ct: bytes, sig: bytes, key: bytes) -> dict[str, object]:
        if sig == stored[0][2]:
            raise error
        return original(header, ct, sig, key)

    monkeypatch.setattr(credential_format, "verify_stored_credential", failing)
    with verdict.held():
        broken = verdict.prepare(*stored[0], signer.sig_public())
        following = verdict.prepare(*stored[1], signer.sig_public())
    assert broken.exception(timeout=30) is error
    assert following.result(timeout=30) == 1
