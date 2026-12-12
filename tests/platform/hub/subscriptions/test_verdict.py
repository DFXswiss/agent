"""U-HUB-subscriptions (owner rule 2026-12-10, `agent_hub.subscriptions.verdict`): the hub decides from the database
whether a stored subscription record verifies, and the figures of "My subscriptions" follow that verdict only - never
what a client could open or load (the query parameters `skip` and `unloaded` of older clients change nothing)."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any
from uuid import UUID

from agent_hub.credentials.eligibility import eligible_device_ids
from agent_hub.credentials.records import identity_key, load_identity
from agent_hub.crypto import credential as credential_format
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical
from agent_hub.crypto.ids import uuid7
from agent_hub.log.wraps import cred_readers
from agent_hub.orgs.logs import platform_state
from agent_hub.subscriptions import verdict
from tests.platform.hub.agents.own import own_agent
from tests.platform.hub.credentials.support import Desk, Json
from tests.platform.hub.orgs.support import Actor, PlatformLog, insert_platform_entries

KIND = "claude_subscription"


def _store(desk: Desk, owner: Actor, record: Json, record_id: str | None = None) -> UUID:
    """Store `record` as the hub stores a written record of `owner` (no write checks: the verdict must find what is
    wrong), under its header's ID or `record_id`."""
    header = record["header"]
    row = record_id or header["id"]
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
            " created_at, is_primary) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, false)",
            (
                row,
                owner.id,
                KIND,
                header["version"],
                header["epoch"],
                canonical(header).decode("ascii"),
                b64u_decode(record["ct"]),
                b64u_decode(record["sig"]),
                desk.hub.clock(),
                desk.hub.clock(),
            ),
        )
    return UUID(row)


def _verdict(desk: Desk, record_id: UUID) -> str:
    with desk.hub.pool.connection() as connection:
        identity = load_identity(connection, record_id, KIND)
        assert identity is not None
        platform = platform_state(connection, desk.hub.config.platform_root_key)
        return verdict.verdicts(connection, identity.owner.id, [identity], platform)[record_id]


def _sealed(desk: Desk, owner: Actor, **options: Any) -> Json:
    return desk.record(owner, KIND, record_id=uuid7(), **options)


def test_the_hub_verifies_a_record_from_the_stored_record_and_keys(desk: Desk) -> None:
    writer = desk.scene.writer
    # the owner's identity and a device eligible for the owner's CK are writers
    assert _verdict(desk, _store(desk, writer, _sealed(desk, writer))) == verdict.VERIFIED
    assert _verdict(desk, _store(desk, writer, _sealed(desk, writer, author=desk.scene.device))) == verdict.VERIFIED


def _counted_readers(monkeypatch: Any, drop: frozenset[str] = frozenset()) -> list[str]:
    """Counts the reads of the `cred` readers by the verdict; `drop`: readers the logs are made not to name."""
    reads: list[str] = []

    def counted(states: Any, owner: str, excluded: Any = ()) -> frozenset[str]:
        reads.append(owner)
        return cred_readers(states, owner, excluded) - drop

    monkeypatch.setattr("agent_hub.subscriptions.verdict.cred_readers", counted)
    return reads


def _verdicts(desk: Desk, owner: Actor, records: list[UUID]) -> dict[UUID, str]:
    with desk.hub.pool.connection() as connection:
        identities = [load_identity(connection, record, KIND) for record in records]
        platform = platform_state(connection, desk.hub.config.platform_root_key)
        return verdict.verdicts(connection, UUID(owner.id), [found for found in identities if found], platform)


def test_the_writers_are_looked_up_once_per_read(desk: Desk, monkeypatch: Any) -> None:
    """Records of one owner by two devices that read the owner's `CK` (and one author twice) in one read: all verify,
    the readers come from the verified logs once, every author once (`verdict.Writers`)."""
    writer = desk.scene.writer
    # the owner is in a second organization whose log names neither device: each reader's key comes from the log that
    # names it
    desk.world.private_org(writer)
    authors = (desk.scene.device, desk.scene.other_device, desk.scene.device)
    records = [_store(desk, writer, _sealed(desk, writer, author=author)) for author in authors]
    reads = _counted_readers(monkeypatch)
    assert _verdicts(desk, writer, records) == dict.fromkeys(records, verdict.VERIFIED)
    assert reads == [writer.id]


def test_a_device_writes_only_while_the_verified_logs_name_it_a_reader(desk: Desk, monkeypatch: Any) -> None:
    """A device is a writer by the `cred` reader rule of the verified logs, as the clients judge it - not by the
    eligibility of the projections: one the logs do not name (a membership that is not anchored, for example) is no
    writer, also while the projections still call it eligible."""
    writer, device = desk.scene.writer, desk.scene.device
    record = _store(desk, writer, _sealed(desk, writer, author=device))
    with desk.hub.pool.connection() as connection:
        assert device.id in {str(found) for found in eligible_device_ids(connection, writer.id)}
    _counted_readers(monkeypatch, drop=frozenset({device.id}))
    assert _verdicts(desk, writer, [record]) == {record: verdict.UNVERIFIABLE}


def test_a_platform_device_writes_while_certified_and_not_after_its_decertification(desk: Desk) -> None:
    """The platform exclusions apply to the readers (`PlatformState.excluded`, as the web client applies them), with the
    real verified platform log: a platform device assigned to a workgroup of the owner's organization writes while the
    platform log certifies it, and no longer once the platform log decertifies it - while its device row still says
    active."""
    world, hub = desk.world, desk.hub
    device = world.device("platform")
    log = PlatformLog()
    certified = log.certify(device)
    insert_platform_entries(hub.pool, log.entries, hub.clock())
    private = world.private_org()
    owner = private.founder
    private.add("device_assign", owner, device=device.id, wg=private.default_wg, platform_seq=certified)
    wraps = private.wraps(owner, "wg", private.default_wg, 1, [device]) + private.wraps(
        owner, "org", private.id, 1, [device]
    )
    assert private.post(owner, wraps).status_code == 200
    desk.ck(owner, 1)
    record = _store(desk, owner, _sealed(desk, owner, author=device))
    assert _verdict(desk, record) == verdict.VERIFIED
    log.add("device_decertify", device=device.id)
    insert_platform_entries(hub.pool, log.entries[-1:], hub.clock(), first=len(log.entries) - 1)
    assert world.rows("SELECT state FROM hub.device WHERE id = %s", device.id) == [("active",)]
    assert _verdict(desk, record) == verdict.UNVERIFIABLE


def test_an_agent_the_verified_log_names_writes_until_the_log_removes_it(desk: Desk) -> None:
    """An own-identity agent the owner's organization log adds (`agent_add`) writes with the key that log names for it;
    once the owner removes it from the log (with the rotations owed), its records no longer verify."""
    world, hub = desk.world, desk.hub
    draft = world.public_org()
    owner = draft.founder
    own = own_agent(hub, owner, [draft])
    desk.ck(owner, 1)
    record = _store(desk, owner, _sealed(desk, owner, author=own.actor))
    assert _verdict(desk, record) == verdict.VERIFIED
    draft.add("remove", owner, subject=own.actor.id)
    draft.add("rotate", owner, scope="org", scope_id=draft.id, epoch=2)
    draft.add("rotate", owner, scope="wg", scope_id=draft.default_wg, epoch=2)
    wraps = [draft.wrap(owner, "org", draft.id, 2, owner), draft.wrap(owner, "wg", draft.default_wg, 2, owner)]
    response = draft.post(owner, wraps)
    assert response.status_code == 200, response.text
    assert _verdict(desk, record) == verdict.UNVERIFIABLE


def test_an_agent_writes_only_while_the_verified_logs_name_it(desk: Desk) -> None:
    """An agent author is a writer only while a verified log of the owner names it an active agent no log revokes, as
    the web client judges it (`activeAgentKey`): an owner without an organization has no logs, so not even its active
    own-identity agent with a valid certificate (`hub.agent`) writes for it."""
    writer = desk.world.user()
    own = own_agent(desk.hub, writer, [])
    desk.ck(writer, 1)
    record = _store(desk, writer, _sealed(desk, writer, author=own.actor))
    assert _verdict(desk, record) == verdict.UNVERIFIABLE
    assert writer.browser.delete(f"/v1/me/agents/{own.agent.agent_id}").status_code == 200
    assert _verdict(desk, record) == verdict.UNVERIFIABLE


def test_a_record_that_does_not_verify_is_unverifiable(desk: Desk) -> None:
    writer, reader = desk.scene.writer, desk.scene.reader
    forged = _sealed(desk, writer)
    forged["sig"] = b64u_encode(bytes(64))
    assert _verdict(desk, _store(desk, writer, forged)) == verdict.UNVERIFIABLE
    # another user signed it
    assert _verdict(desk, _store(desk, writer, _sealed(desk, writer, author=reader))) == verdict.UNVERIFIABLE
    # a device not eligible for the owner's CK signed it
    stranger = desk.stranger_device()
    assert _verdict(desk, _store(desk, writer, _sealed(desk, writer, author=stranger))) == verdict.UNVERIFIABLE
    # an epoch of the owner's CK the hub does not hold
    assert _verdict(desk, _store(desk, writer, _sealed(desk, writer, epoch=7))) == verdict.UNVERIFIABLE


def test_of_records_gives_each_owners_verdict_by_record(desk: Desk) -> None:
    """`verdict.of_records` for the rows of other owners' subscriptions and the access plan: each record by its owner's
    verdict; a record asked for under another owner, or one the hub does not hold, is unverifiable."""
    writer, reader = desk.scene.writer, desk.scene.reader
    good = _store(desk, writer, _sealed(desk, writer))
    forged_record = _sealed(desk, reader)
    forged_record["sig"] = b64u_encode(bytes(64))
    forged = _store(desk, reader, forged_record)
    readers = _store(desk, reader, _sealed(desk, reader))
    missing = UUID(uuid7())
    owners = [(good, UUID(writer.id)), (forged, UUID(reader.id)), (readers, UUID(reader.id))]
    with desk.hub.pool.connection() as connection:
        platform = platform_state(connection, desk.hub.config.platform_root_key)
        found = verdict.of_records(connection, [*owners, (missing, UUID(writer.id))], platform)
        assert found == {
            good: verdict.VERIFIED,
            forged: verdict.UNVERIFIABLE,
            readers: verdict.VERIFIED,
            missing: verdict.UNVERIFIABLE,
        }
        # the writer's record asked for as the reader's: not the reader's subscription
        assert verdict.of_records(connection, [(good, UUID(reader.id))], platform) == {good: verdict.UNVERIFIABLE}


def test_a_stored_header_that_does_not_name_the_record_or_a_writer_is_unverifiable(desk: Desk) -> None:
    writer = desk.scene.writer
    record = _store(desk, writer, _sealed(desk, writer))
    with desk.hub.pool.connection() as connection:
        stored = load_identity(connection, record, KIND)
        assert stored is not None
        header = json.loads(stored.header_text)
        epochs = {1}

        def judged(text: str) -> str:
            return verdict.verdict(connection, replace(stored, header_text=text), epochs)

        assert judged(stored.header_text) == verdict.VERIFIED
        # not a header, not an object
        for text in ("x", "[]"):
            assert judged(text) == verdict.UNVERIFIABLE
        # an author that is no text, no ID, or nobody the hub knows (no user, device or agent of the owner)
        for author in (5, "not-an-id", str(uuid7())):
            assert judged(json.dumps({**header, "author": author})) == verdict.UNVERIFIABLE
    # a record the owner signed whose header names another record, owner or kind: the signature holds, the header
    # does not belong to the stored row
    for other in ({"owner": desk.scene.reader.id}, {"kind": "github"}):
        assert _verdict(desk, _store(desk, writer, _sealed(desk, writer, header=other))) == verdict.UNVERIFIABLE
    moved = _sealed(desk, writer)
    assert _verdict(desk, _store(desk, writer, moved, record_id=str(uuid7()))) == verdict.UNVERIFIABLE


def _counted_checks(monkeypatch: Any) -> list[int]:
    """Counts the signature checks the verdict really runs (the ones `verdict._signed_epoch` did not keep)."""
    checks: list[int] = []
    real = credential_format.verify_credential

    def counted(record: Any, key: bytes) -> Any:
        checks.append(1)
        return real(record, key)

    monkeypatch.setattr(credential_format, "verify_credential", counted)
    return checks


def test_a_kept_signature_check_never_outlives_the_key_or_the_epoch(desk: Desk, monkeypatch: Any) -> None:
    """The kept check of a record (`verdict._signed_epoch`) serves only the same stored bytes under the same key: the
    author's key and the epochs the hub holds are read at every verdict, so a record stops verifying at once when its
    epoch no longer counts or its author's key is another one - also while its check is kept."""
    writer, reader = desk.scene.writer, desk.scene.reader
    record = _store(desk, writer, _sealed(desk, writer))
    checks = _counted_checks(monkeypatch)
    with desk.hub.pool.connection() as connection:
        stored = load_identity(connection, record, KIND)
        assert stored is not None
        assert verdict.verdict(connection, stored, {1}) == verdict.VERIFIED
        assert verdict.verdict(connection, stored, {1}) == verdict.VERIFIED
        assert len(checks) == 1  # the second verdict used the kept check
        # the epoch no longer counts: unverifiable at once, from the kept check
        assert verdict.verdict(connection, stored, {2}) == verdict.UNVERIFIABLE
        assert verdict.verdict(connection, stored, set()) == verdict.UNVERIFIABLE
        assert len(checks) == 1
        # the author's key is another one now: another digest, a new check, which fails
        other = identity_key(connection, UUID(reader.id))
        monkeypatch.setattr("agent_hub.subscriptions.verdict.identity_key", lambda _connection, _owner: other)
        assert verdict.verdict(connection, stored, {1}) == verdict.UNVERIFIABLE
        assert len(checks) == 2


def test_different_bytes_miss_the_kept_check_and_the_kept_checks_stay_bounded(desk: Desk, monkeypatch: Any) -> None:
    """A record whose stored bytes differ (here: a forged signature of the same record) is checked again, never served
    from the check of the other bytes; the digest separates the parts (`_signed_digest`: parts that run together give
    other digests); at most `SIGNED_KEPT` checks are kept, each as a digest and an epoch."""
    writer = desk.scene.writer
    sealed = _sealed(desk, writer)
    forged = {**sealed, "sig": b64u_encode(bytes(64))}
    good = _store(desk, writer, sealed)
    bad = _store(desk, writer, forged, record_id=str(uuid7()))
    checks = _counted_checks(monkeypatch)
    with desk.hub.pool.connection() as connection:
        found = [load_identity(connection, record, KIND) for record in (good, bad)]
        assert found[0] is not None
        assert found[1] is not None
        stored, other = found[0], replace(found[1], id=found[0].id)
        assert verdict.verdict(connection, stored, {1}) == verdict.VERIFIED
        assert verdict.verdict(connection, other, {1}) == verdict.UNVERIFIABLE
        assert len(checks) == 2
    key = b"k" * 32
    assert verdict._signed_digest("ab", b"c", b"s", key) != verdict._signed_digest("a", b"bc", b"s", key)
    assert verdict._signed_digest("a", b"b", b"cs", key) != verdict._signed_digest("a", b"bc", b"s", key)
    monkeypatch.setattr(verdict, "SIGNED_KEPT", 2)
    monkeypatch.setattr(credential_format, "verify_credential", lambda _record, _key: {"epoch": 1})
    for index in range(4):
        verdict._signed_epoch(json.dumps({"n": index}), b"ct", b"sig", key)
    assert len(verdict._SIGNED) <= 2
    assert all(len(digest) == 32 for digest in verdict._SIGNED)


def _need(desk: Desk, owner: Actor, record: UUID, blocker: str | None) -> None:
    device = desk.scene.device.id
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)"
            " VALUES (%s, %s, 'token_expired', %s, %s, %s, %s)",
            (record, owner.id, blocker, desk.hub.clock(), desk.hub.clock(), device),
        )


def test_the_hub_counts_the_subscriptions_that_ask_their_owner_to_act(desk: Desk) -> None:
    """`subscription_requests` of `GET /v1/me/attention/summary` (the tile "Needs a decision"): counted by the hub from
    the database, never by the browser over the rows it could open."""
    writer = desk.scene.writer

    def requests() -> int:
        response = writer.browser.get("/v1/me/attention/summary")
        assert response.status_code == 200, response.text
        return int(response.json()["subscription_requests"])

    assert requests() == 0
    login = _store(desk, writer, _sealed(desk, writer))
    _need(desk, writer, login, "manual")
    check = _store(desk, writer, _sealed(desk, writer))
    _need(desk, writer, check, "human_check")
    # the platform logs it in itself: nothing asks the owner
    renewing = _store(desk, writer, _sealed(desk, writer))
    _need(desk, writer, renewing, None)
    # a record that does not verify asks nobody
    forged = _sealed(desk, writer)
    forged["sig"] = b64u_encode(bytes(64))
    _need(desk, writer, _store(desk, writer, forged), "manual")
    assert requests() == 2
    # a reading an older device could not read and reported without a need: the hub names the login it needs, in the
    # list and in the count alike (no client infers it)
    refused = _store(desk, writer, _sealed(desk, writer))
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)"
            " VALUES (%s, %s, NULL, true, %s, %s)",
            (refused, writer.id, desk.hub.clock(), desk.scene.device.id),
        )
    listed = {item["id"]: item for item in writer.browser.get("/v1/me/subscriptions").json()["subscriptions"]}
    assert listed[str(refused)]["need"] == {
        "cause": "unreadable",
        "blocker": "manual",
        "since": listed[str(refused)]["reading"]["fetched_at"],
    }
    assert listed[str(renewing)]["need"]["blocker"] is None
    assert requests() == 3
    # another user's records are not the caller's
    assert desk.scene.reader.browser.get("/v1/me/attention/summary").json()["subscription_requests"] == 0


def test_the_figures_never_follow_what_the_client_could_open(desk: Desk) -> None:
    writer = desk.scene.writer
    good = _store(desk, writer, _sealed(desk, writer))
    forged = _sealed(desk, writer)
    forged["sig"] = b64u_encode(bytes(64))
    bad = _store(desk, writer, forged)
    plain = writer.browser.get("/v1/me/subscriptions/summary")
    assert plain.status_code == 200, plain.text
    verdicts = {item["key"]: item["verdict"] for item in plain.json()["general"]["subscriptions"]}
    assert verdicts == {str(good): "verified", str(bad): "unverifiable"}
    # what a client says it could not open or load changes no figure (owner rule 2026-12-10)
    told = writer.browser.get("/v1/me/subscriptions/summary", params={"skip": str(good), "unloaded": str(bad)})
    assert told.status_code == 200, told.text
    assert {key: value for key, value in told.json().items() if key != "at"} == {
        key: value for key, value in plain.json().items() if key != "at"
    }
