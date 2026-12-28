"""U-HUB-subscriptions (owner rule 2026-12-10, `agent_hub.subscriptions.verdict`): the hub decides from the database
whether a stored subscription record verifies, and the figures of "My subscriptions" follow that verdict only - never
what a client could open or load (the query parameters `skip` and `unloaded` of older clients change nothing)."""

from __future__ import annotations

import ast
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, TypeGuard
from uuid import UUID

import pytest

from agent_hub.credentials.eligibility import eligible_device_ids
from agent_hub.credentials.records import identity_key, load_identity, record_json
from agent_hub.crypto import credential as credential_format
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical, format_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.ids import uuid7
from agent_hub.log.wraps import cred_readers
from agent_hub.models import candidate_rows, verdict_key
from agent_hub.orgs.logs import org_row, org_rows, platform_state, verified_log
from agent_hub.subscriptions import verdict
from agent_runner.credentials import cache as runner_cache
from tests.platform.hub.agents.own import own_agent
from tests.platform.hub.credentials.support import Desk, Json
from tests.platform.hub.events.support import stored_org
from tests.platform.hub.orgs.support import Actor, OrgDraft, PlatformLog, insert_platform_entries
from tests.platform.hub.seeding import storing
from tests.platform.hub.subscriptions.outcome_support import seen
from tests.platform.hub.usage.support import window

KIND = "claude_subscription"
HUB = Path(__file__).resolve().parents[4] / "src" / "agent_hub"


def _takes_check(node: ast.AST) -> TypeGuard[ast.FunctionDef | ast.AsyncFunctionDef]:
    """Whether a function takes the keyword `check` that is on by default (`verdict.verdicts` and what hands it on)."""
    if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        return False
    named = zip(node.args.kwonlyargs, node.args.kw_defaults, strict=True)
    return any(arg.arg == "check" and isinstance(on, ast.Constant) and on.value is True for arg, on in named)


def _without_check(root: Path = HUB) -> list[str]:
    """`module:function` of every call that asks for a verdict with `check` off: it gives such a function another
    `check` than `True` or its own `check`, which is on by default."""
    modules = {path.relative_to(root).as_posix(): ast.parse(path.read_text("utf-8")) for path in root.rglob("*.py")}
    judging = {node.name for tree in modules.values() for node in ast.walk(tree) if _takes_check(node)}
    found: list[str] = []

    def visit(node: ast.AST, place: str, hands_on: bool) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            place, hands_on = f"{place.partition(':')[0]}:{node.name}", _takes_check(node)
        if isinstance(node, ast.Call):
            called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
            for given in node.keywords:
                on = isinstance(given.value, ast.Constant) and given.value.value is True
                own = hands_on and isinstance(given.value, ast.Name) and given.value.id == "check"
                if called in judging and given.arg == "check" and not (on or own):
                    found.append(place)
        for child in ast.iter_child_nodes(node):
            visit(child, place, hands_on)

    for module, tree in modules.items():
        visit(tree, module, False)
    return sorted(found)


def test_nobody_but_the_organizations_list_asks_with_check_off() -> None:
    """The third answer `unchecked` reaches the list alone (`agent_hub.subscriptions.verdict`, module docstring), so no
    decision ever meets it: a second caller with `check` off fails here."""
    assert _without_check() == ["subscriptions/summary.py:org_asking"]


def test_the_scan_finds_every_caller_with_check_off(tmp_path: Path) -> None:
    (tmp_path / "rule.py").write_text(
        "def verdicts(owner, *, check=True): ...\n"
        "def handed(owner, *, check=True):\n    return verdicts(owner, check=check)\n"
        "def rebuild(*, check): ...\n",
        encoding="utf-8",
    )
    (tmp_path / "late.py").write_text(
        "def on(owner):\n    return rule.verdicts(owner, check=True), rule.verdicts(owner), rebuild(check=False)\n"
        "def off(owner):\n    return rule.handed(owner, check=False)\n"
        "async def chosen(owner, check=False):\n    return rule.verdicts(owner, check=check)\n"
        "KEPT = rule.verdicts(None, check=False)\n",
        encoding="utf-8",
    )
    assert _without_check(tmp_path) == ["late.py", "late.py:chosen", "late.py:off"]


def _store(desk: Desk, owner: Actor, record: Json, record_id: str | None = None, owner_kind: str = "user") -> UUID:
    """Store `record` as the hub stores a written record of `owner` (no write checks: the verdict must find what is
    wrong), under its header's ID or `record_id`; `owner_kind` `org` for a record an organization owns (ADR-1892)."""
    header = record["header"]
    row = record_id or header["id"]
    with storing(desk.hub.pool) as connection:
        connection.execute(
            "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
            " created_at, is_primary, owner_kind) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, false, %s)",
            (
                row,
                owner.id,
                header["kind"] if owner_kind == "org" else KIND,
                header["version"],
                header["epoch"],
                canonical(header).decode("ascii"),
                b64u_decode(record["ct"]),
                b64u_decode(record["sig"]),
                desk.hub.clock(),
                desk.hub.clock(),
                owner_kind,
            ),
        )
    seen(desk.hub)
    return UUID(row)


def _verdict(desk: Desk, record_id: UUID) -> str:
    with desk.hub.pool.connection() as connection:
        identity = load_identity(connection, record_id, KIND)
        assert identity is not None
        platform = platform_state(connection, desk.hub.config.platform_root_key)
        return verdict.verdicts(connection, identity.owner.id, [identity], platform)[record_id]


def _sealed(desk: Desk, owner: Actor, kind: str = KIND, **options: Any) -> Json:
    return desk.record(owner, kind, record_id=uuid7(), **options)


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
    stored_org(desk.world, writer, private=True)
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
    private = stored_org(world, private=True)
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
    draft = stored_org(world)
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


def _counted_reads(monkeypatch: Any) -> list[list[UUID]]:
    """The records each call of `verdict._identities` reads whole."""
    reads: list[list[UUID]] = []
    real = verdict._identities

    def counted(connection: Any, records: list[UUID], *rest: Any) -> Any:
        reads.append(list(records))
        return real(connection, records, *rest)

    monkeypatch.setattr(verdict, "_identities", counted)
    return reads


def test_of_records_reads_whole_only_what_it_keeps_no_check_of(desk: Desk, monkeypatch: Any) -> None:
    """ADR-2721 point 11: a record whose check is kept is found by the digest the database keeps of its stored bytes,
    and its bytes are not read. Other bytes, another key of the author and another owner of the row make it read and
    judged whole; an epoch that no longer counts makes it unverifiable from the kept check."""
    writer, reader = desk.scene.writer, desk.scene.reader
    records = [_store(desk, writer, _sealed(desk, writer)) for _ in range(2)]
    first, second = records
    owner, stranger = UUID(writer.id), UUID(reader.id)
    verified = dict.fromkeys(records, verdict.VERIFIED)
    changed = {first: verdict.UNVERIFIABLE, second: verdict.VERIFIED}
    reads = _counted_reads(monkeypatch)
    with desk.hub.pool.connection() as connection:
        platform = platform_state(connection, desk.hub.config.platform_root_key)

        def judged(under: UUID = owner) -> tuple[dict[UUID, str], list[UUID]]:
            reads.clear()
            found = verdict.of_records(connection, [(record, under) for record in records], platform)
            return found, sorted(record for read in reads for record in read)

        assert judged() == (verified, sorted(records))
        assert judged() == (verified, [])
        # another signature is stored: read and judged as it is stored now, then kept as well
        good = connection.execute("SELECT sig FROM hub.credential WHERE id = %s", (first,)).fetchone()
        assert good is not None
        connection.execute("UPDATE hub.credential SET sig = %s WHERE id = %s", (bytes(64), first))
        assert judged() == (changed, [first])
        assert judged() == (changed, [])
        connection.execute("UPDATE hub.credential SET sig = %s WHERE id = %s", (good[0], first))
        assert judged() == (verified, [])
        # the epochs are read at every verdict
        with monkeypatch.context() as patch:
            patch.setattr(verdict, "_epochs_of", lambda _connection, _owners: {owner: {2}})
            assert judged() == (dict.fromkeys(records, verdict.UNVERIFIABLE), [])
        # and so is the author's key
        other = identity_key(connection, stranger)
        with monkeypatch.context() as patch:
            patch.setattr(verdict, "identity_key", lambda _connection, _owner: other)
            assert judged() == (dict.fromkeys(records, verdict.UNVERIFIABLE), sorted(records))
        # the same bytes in the row of another owner: the header does not belong to it
        connection.execute("UPDATE hub.credential SET owner_id = %s WHERE id = %s", (stranger, first))
        assert judged() == (changed, [])
        assert judged(stranger) == (dict.fromkeys(records, verdict.UNVERIFIABLE), [first])
        connection.rollback()


def test_a_record_written_between_the_two_reads_is_judged_as_it_is_stored_now(desk: Desk, monkeypatch: Any) -> None:
    """`of_records` reads the digests first and the records it keeps no check of after them: bytes stored in between
    are the ones it judges, and the check is kept by their own digest."""
    writer = desk.scene.writer
    record, owner = _store(desk, writer, _sealed(desk, writer)), UUID(writer.id)
    real = verdict._identities
    with desk.hub.pool.connection() as connection:
        platform = platform_state(connection, desk.hub.config.platform_root_key)

        def late(connection: Any, records: list[UUID], *rest: Any) -> Any:
            connection.execute("UPDATE hub.credential SET sig = %s WHERE id = %s", (bytes(64), record))
            return real(connection, records, *rest)

        with monkeypatch.context() as patch:
            patch.setattr(verdict, "_identities", late)
            assert verdict.of_records(connection, [(record, owner)], platform) == {record: verdict.UNVERIFIABLE}
        connection.rollback()
        assert verdict.of_records(connection, [(record, owner)], platform) == {record: verdict.VERIFIED}


def test_the_digest_of_the_bytes_is_the_one_the_database_keeps(desk: Desk, monkeypatch: Any) -> None:
    """`verdict._record_digest` over the bytes read from the row equals the row's `record_digest`; at most `SIGNED_KEPT`
    readings of a header are kept."""
    writer = desk.scene.writer
    records = [_store(desk, writer, _sealed(desk, writer)) for _ in range(3)]
    monkeypatch.setattr(verdict, "SIGNED_KEPT", 2)
    with desk.hub.pool.connection() as connection:
        for record in records:
            row = connection.execute("SELECT record_digest FROM hub.credential WHERE id = %s", (record,)).fetchone()
            identity = load_identity(connection, record, KIND)
            assert row is not None
            assert identity is not None
            assert verdict._record_digest(identity.header_text, identity.ct, identity.sig) == bytes(row[0])
            verdict._note(identity)
    assert len(verdict._NAMED) == 2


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
    real = verdict.verify_stored

    def counted(header: Any, ct: bytes, sig: bytes, key: bytes) -> Any:
        checks.append(1)
        return real(header, ct, sig, key)

    monkeypatch.setattr(verdict, "verify_stored", counted)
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
    monkeypatch.setattr(verdict, "verify_stored", lambda _header, _ct, _sig, _key: {"epoch": 1})
    for index in range(4):
        verdict._signed_epoch(json.dumps({"n": index}), b"ct", b"sig", key)
    assert len(verdict._SIGNED) <= 2
    assert all(len(digest) == 32 for digest in verdict._SIGNED)


def _outcome(check: Any) -> Any:
    """The checked header, or the code of the refusal."""
    try:
        return check()
    except CryptoError as error:
        return ("refused", error.code)


def test_the_check_of_the_stored_bytes_answers_as_the_check_of_the_api_form(desk: Desk) -> None:
    """`verdict.verify_stored` (the raw stored `ct` and `sig`, which `verdict._signed_epoch` checks since
    the endpoint-4 repair of release suites run 51277376431) gives exactly the answer of `verify_credential` over the
    record's API form (`records.record_json`) - the checked header or the same refusal - for a good record and for each
    way a stored record can be wrong; so every verdict stays as it was."""
    writer, reader = desk.scene.writer, desk.scene.reader
    sealed = _sealed(desk, writer)
    good_ct, good_sig = b64u_decode(sealed["ct"]), b64u_decode(sealed["sig"])
    header = canonical(sealed["header"]).decode("ascii")
    with desk.hub.pool.connection() as connection:
        own, other = identity_key(connection, UUID(writer.id)), identity_key(connection, UUID(reader.id))
    assert own is not None
    assert other is not None
    flipped = bytes([good_ct[0] ^ 1]) + good_ct[1:]
    cases = [
        (header, good_ct, good_sig, own),  # verifies
        (header, good_ct, good_sig, other),  # another author's key
        (header, flipped, good_sig, own),  # a changed ciphertext
        (header, good_ct, bytes(64), own),  # a forged signature
        (header, good_ct, good_sig[:63], own),  # a signature of the wrong length
        (header, good_ct, good_sig, own[:31]),  # a key of the wrong length
        (json.dumps({**sealed["header"], "epoch": 2}), good_ct, good_sig, own),  # a header the signature does not cover
        (json.dumps({**sealed["header"], "kind": "unknown"}), good_ct, good_sig, own),  # a kind outside the list
        (json.dumps({**sealed["header"], "author": "é"}), good_ct, good_sig, own),  # not printable ASCII
        (json.dumps({k: v for k, v in sealed["header"].items() if k != "ts"}), good_ct, good_sig, own),  # a key less
        ("[]", good_ct, good_sig, own),  # no object
        (header, bytes(credential_format.MAX_CT_BYTES + 1), good_sig, own),  # a ciphertext over the size limit
    ]
    answers = []
    for case in cases:
        text = case[0]
        api = _outcome(lambda c=case: credential_format.verify_credential(record_json(*c[:3]), c[3]))
        stored = _outcome(lambda c=case: verdict.verify_stored(json.loads(c[0]), *c[1:]))
        assert stored == api, (text, stored, api)
        answers.append(api)
    assert answers[0] == sealed["header"]
    assert answers[-1] == ("refused", "size_exceeded")
    assert all(isinstance(answer, tuple) for answer in answers[1:]), answers


def _need(desk: Desk, owner: Actor, record: UUID, blocker: str | None) -> None:
    device = desk.scene.device.id
    with storing(desk.hub.pool) as connection:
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
    with storing(desk.hub.pool) as connection:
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


# --- records an organization owns (ADR-1892) ------------------------------------------------------------------------


def _org(draft: OrgDraft) -> Actor:
    """The organization of `draft` as the owner of a record (its ID; the identity is unused)."""
    return Actor(draft.id, "org", draft.founder.identity)


def _org_record(desk: Desk, draft: OrgDraft, author: Actor, **options: Any) -> UUID:
    """A record of the organization signed by `author`, sealed under the organization's credential key (epoch 1 at the
    hub unless `epoch` names another one), stored as `owner_kind` `org`."""
    owner = _org(draft)
    desk.ck(owner, 1)
    return _store(desk, owner, _sealed(desk, owner, author=author, **options), owner_kind="org")


def _released(desk: Desk, record: UUID, org: str, used: float | None = None) -> None:
    """The record's use names the organization (its sessions may use it), with a reading `used` percent full."""
    now = desk.hub.clock()
    with storing(desk.hub.pool) as connection:
        connection.execute(
            "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
            " VALUES (%s, %s, false, %s::jsonb, %s)"
            " ON CONFLICT (credential_id) DO UPDATE SET pool = EXCLUDED.pool, orgs = EXCLUDED.orgs",
            (record, org, json.dumps([org]), now),
        )
        if used is not None:
            windows = [window("five_hour", used, format_time(now)), window("seven_day", 0, format_time(now))]
            connection.execute(
                "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at,"
                " device_id) VALUES (%s, %s, %s::jsonb, false, %s, %s)",
                (record, org, json.dumps(windows), now, desk.scene.device.id),
            )


def test_a_record_of_an_organization_verifies_by_the_readers_of_its_own_key(desk: Desk) -> None:
    """The regression of 2026-12-22 ("My subscriptions": 77 of 82 not verifiable): a record an organization owns has
    no identity of its own as a writer and its ID is a member of no organization, so the readers of the owner's `CK`
    by the logs of the owner's organizations were none and every such record was `unverifiable`. Its writers are the
    readers of the organization's own `cred` scope by its verified log (`cred_readers`, KM-35 as amended by ADR-1892):
    its admin, the admin's agent and a device assigned to one of its workgroups. Their records verify, in one read for
    all of them, in `of_records` (the rows of other members and the access plan) and in the summary of a member whose
    sessions may use them."""
    world = desk.world
    draft = stored_org(world)
    admin, member, device = draft.founder, world.user(), world.device()
    world.join(draft, member)
    world.join(draft, device, wgs={draft.default_wg: "device"})
    own = own_agent(desk.hub, admin, [draft])
    authors = {"admin": admin, "agent": own.actor, "device": device}
    records = {name: _org_record(desk, draft, author) for name, author in authors.items()}
    assert {name: _verdict(desk, record) for name, record in records.items()} == dict.fromkeys(
        authors, verdict.VERIFIED
    )
    owner = UUID(draft.id)
    assert _verdicts(desk, _org(draft), list(records.values())) == dict.fromkeys(records.values(), verdict.VERIFIED)
    with desk.hub.pool.connection() as connection:
        platform = platform_state(connection, desk.hub.config.platform_root_key)
        found = verdict.of_records(connection, [(record, owner) for record in records.values()], platform)
        assert found == dict.fromkeys(records.values(), verdict.VERIFIED)
        # the same record asked for under a person: not that person's subscription
        assert verdict.of_records(connection, [(records["admin"], UUID(admin.id))], platform) == {
            records["admin"]: verdict.UNVERIFIABLE
        }
    # a member of the organization whose sessions may use them: verified and counted in "My subscriptions"
    for name, record in records.items():
        _released(desk, record, draft.id, used=10 if name == "agent" else None)
    plain = member.browser.get("/v1/me/subscriptions/summary")
    assert plain.status_code == 200, plain.text
    listed = {item["key"]: item for item in plain.json()["general"]["subscriptions"]}
    assert {str(record): listed[str(record)]["verdict"] for record in records.values()} == dict.fromkeys(
        map(str, records.values()), "verified"
    )
    assert listed[str(records["agent"])]["figure"]["usable"] is True


def test_the_rows_of_several_organizations_are_read_in_one_statement(desk: Desk, monkeypatch: Any) -> None:
    """The access decision of an admin's private organization judges the records of every organization it is served for
    in one call (`access._program_reads`, ADR-1907): their rows come from one statement, a single organization's from
    its own. Each record is judged by the log of its own organization: the admin of one is no writer of the other."""
    drafts = [desk.world.public_org() for _ in range(2)]
    records = {_org_record(desk, draft, draft.founder): UUID(draft.id) for draft in drafts}
    foreign = _org_record(desk, drafts[0], drafts[1].founder)
    asked: list[Any] = []

    def single(connection: Any, org: UUID) -> Any:
        asked.append(org)
        return org_row(connection, org)

    def together(connection: Any, orgs: Any) -> Any:
        asked.append(sorted(orgs))
        return org_rows(connection, orgs)

    monkeypatch.setattr(verdict, "org_row", single)
    monkeypatch.setattr(verdict, "org_rows", together)
    wanted = {**dict.fromkeys(records, verdict.VERIFIED), foreign: verdict.UNVERIFIABLE}
    pairs = [*records.items(), (foreign, UUID(drafts[0].id))]
    with desk.hub.pool.connection() as connection:
        assert verdict.of_records(connection, pairs, None) == wanted  # reads the records whole and keeps their checks
        asked.clear()
        assert verdict.of_records(connection, pairs, None) == wanted
        assert asked == [sorted(records.values())]
        asked.clear()
        assert verdict.of_records(connection, pairs[:1], None) == {pairs[0][0]: verdict.VERIFIED}
        assert asked == [pairs[0][1]]


@pytest.mark.parametrize("kind", sorted(verdict.KINDS))
def test_the_hub_verifies_exactly_the_authors_a_runner_opens_an_organizations_record_of(desk: Desk, kind: str) -> None:
    """The decision refuses no record a runner would open, and offers none it would not: for every author, the hub's
    verdict of an organization's record and the author rule every opening of it asks on a device
    (`agent_runner.credentials.cache.author_key`) agree - also after the writer left the organization. So a record that
    serves a new session verifies, for both programs."""
    world = desk.world
    draft = world.public_org()
    admin, second, member, device, reading = draft.founder, world.user(), world.user(), world.device(), world.device()
    world.join(draft, second, role="admin")
    world.join(draft, member)
    for joined in (device, reading):
        world.join(draft, joined, wgs={draft.default_wg: "device"})
    own = own_agent(desk.hub, admin, [draft])
    authors = {
        "admin": admin,
        "second admin": second,
        "agent": own.actor,
        "device": device,
        "member": member,
        "stranger": world.user(),
    }
    records = {name: _org_record(desk, draft, author, kind=kind) for name, author in authors.items()}
    owner = UUID(draft.id)

    def judged() -> tuple[set[str], set[str]]:
        with desk.hub.pool.connection() as connection:
            platform = platform_state(connection, desk.hub.config.platform_root_key)
            pairs = [(record, owner) for record in records.values()]
            found = verdict.of_records(connection, pairs, platform, kinds=(kind,))
            row = org_row(connection, owner)
            assert row is not None
            log = verified_log(connection, row, platform)
        # what the rule reads of a runner: another device of the organization with the same verified log
        book: Any = SimpleNamespace(
            acting_orgs=lambda: [draft.id], log=lambda _org: log, excluded=lambda _org: frozenset(), platform_state=None
        )
        context = SimpleNamespace(identity=SimpleNamespace(device=SimpleNamespace(device_id=reading.id)))
        opened = set()
        for name, author in authors.items():
            try:
                key = runner_cache.author_key(context, book, draft.id, author.id)
            except runner_cache.RecordRefused:
                continue
            assert key == author.identity.sig_public()
            opened.add(name)
        return {name for name, record in records.items() if found[record] == verdict.VERIFIED}, opened

    writers = {"admin", "second admin", "agent", "device"}
    assert judged() == (writers, writers)
    draft.add("role", admin, subject=second.id, role="member")
    response = draft.post(admin)
    assert response.status_code == 200, response.text
    assert judged() == (writers - {"second admin"}, writers - {"second admin"})


def _central_executor(desk: Desk, draft: OrgDraft) -> tuple[Actor, PlatformLog]:
    """A platform device the platform log certifies, assigned to the default workgroup of the organization `draft`
    with its wraps: a central executor that holds the organization's key and writes its renewals (ADR-1892 section 6,
    E-95)."""
    device = desk.world.device("platform")
    log = PlatformLog()
    certified = log.certify(device)
    insert_platform_entries(desk.hub.pool, log.entries, desk.hub.clock())
    founder = draft.founder
    draft.add("device_assign", founder, device=device.id, wg=draft.default_wg, platform_seq=certified)
    wraps = draft.wraps(founder, "wg", draft.default_wg, 1, [device]) + draft.wraps(
        founder, "org", draft.id, 1, [device]
    )
    response = draft.post(founder, wraps)
    assert response.status_code == 200, response.text
    return device, log


def test_a_renewal_of_the_central_executor_verifies_until_its_decertification(desk: Desk) -> None:
    """The central executor writes the renewals of an organization's subscriptions: its record verifies while the
    platform log certifies it and it is assigned to a workgroup of the organization, and no longer once the platform
    log decertifies it (`PlatformState.excluded`), while its device row still says active. The summary of a member
    whose sessions may use it follows: verified and usable before, unverifiable without a figure after."""
    world = desk.world
    draft = stored_org(world, private=True)
    member = world.user()
    world.join(draft, member)
    executor, log = _central_executor(desk, draft)
    renewed = _org_record(desk, draft, executor)
    written = _org_record(desk, draft, draft.founder)
    _released(desk, renewed, draft.id, used=10)

    def listed() -> dict[str, Any]:
        response = member.browser.get("/v1/me/subscriptions/summary")
        assert response.status_code == 200, response.text
        found: dict[str, dict[str, Any]] = {item["key"]: item for item in response.json()["general"]["subscriptions"]}
        return found[str(renewed)]

    assert (_verdict(desk, renewed), _verdict(desk, written)) == (verdict.VERIFIED, verdict.VERIFIED)
    before = listed()
    assert before["verdict"] == "verified"
    assert before["figure"]["usable"] is True
    log.add("device_decertify", device=executor.id)
    insert_platform_entries(desk.hub.pool, log.entries[-1:], desk.hub.clock(), first=len(log.entries) - 1)
    assert world.rows("SELECT state FROM hub.device WHERE id = %s", executor.id) == [("active",)]
    assert (_verdict(desk, renewed), _verdict(desk, written)) == (verdict.UNVERIFIABLE, verdict.VERIFIED)
    after = listed()
    assert after["verdict"] == "unverifiable"
    assert after["figure"] is None


def test_a_record_of_an_organization_by_anybody_else_is_unverifiable(desk: Desk) -> None:
    """The verdict stays strict for an organization (ADR-1892 section 2): a member that is no admin, an admin of
    another organization, a device of another organization, the organization's own ID, a signature no writer made, an
    epoch of its key the hub does not hold and an organization the hub does not know give `unverifiable`, as for a
    person's record."""
    scene, draft = desk.scene, desk.scene.draft
    refused = {
        "member": _org_record(desk, draft, scene.writer),
        "other admin": _org_record(desk, draft, scene.stranger),
        "other device": _org_record(desk, draft, desk.stranger_device()),
        "unknown epoch": _org_record(desk, draft, scene.admin, epoch=7),
    }
    # the organization itself names no writer: no identity is registered under its ID
    named = _sealed(desk, _org(draft), author=scene.admin, header={"author": draft.id})
    refused["the organization"] = _store(desk, _org(draft), named, owner_kind="org")
    forged = _sealed(desk, _org(draft), author=scene.admin)
    forged["sig"] = b64u_encode(bytes(64))
    refused["forged"] = _store(desk, _org(draft), forged, owner_kind="org")
    # an organization the hub holds no log of has no reader
    unknown = Actor(uuid7(), "org", scene.admin.identity)
    refused["unknown organization"] = _store(
        desk, unknown, _sealed(desk, unknown, author=scene.admin), owner_kind="org"
    )
    assert {name: _verdict(desk, record) for name, record in refused.items()} == dict.fromkeys(
        refused, verdict.UNVERIFIABLE
    )


def test_an_admin_writes_for_the_organization_only_while_its_log_names_it_one(desk: Desk) -> None:
    """A second admin's record verifies while the organization's verified log names it an admin, and no longer once the
    log demotes it to a member (the readers are the log's, not the projection's)."""
    scene, draft = desk.scene, desk.scene.draft
    second = scene.reader
    draft.add("role", scene.admin, subject=second.id, role="admin")
    assert draft.post(scene.admin).status_code == 200
    record = _org_record(desk, draft, second)
    assert _verdict(desk, record) == verdict.VERIFIED
    draft.add("role", scene.admin, subject=second.id, role="member")
    response = draft.post(scene.admin)
    assert response.status_code == 200, response.text
    assert _verdict(desk, record) == verdict.UNVERIFIABLE


def test_an_admin_writes_for_the_organization_until_the_log_removes_it(desk: Desk) -> None:
    """A second admin's record verifies while the organization's verified log names it an admin, and no longer once
    the first admin removes it (with the rotations owed), while the first admin's own record still does."""
    world = desk.world
    draft = stored_org(world)
    first, second = draft.founder, world.user()
    world.join(draft, second, role="admin")
    by_second, by_first = _org_record(desk, draft, second), _org_record(desk, draft, first)
    assert (_verdict(desk, by_second), _verdict(desk, by_first)) == (verdict.VERIFIED, verdict.VERIFIED)
    draft.add("remove", first, subject=second.id)
    draft.add("rotate", first, scope="org", scope_id=draft.id, epoch=2)
    draft.add("rotate", first, scope="wg", scope_id=draft.default_wg, epoch=2)
    wraps = [draft.wrap(first, "org", draft.id, 2, first), draft.wrap(first, "wg", draft.default_wg, 2, first)]
    response = draft.post(first, wraps)
    assert response.status_code == 200, response.text
    assert (_verdict(desk, by_second), _verdict(desk, by_first)) == (verdict.UNVERIFIABLE, verdict.VERIFIED)


def test_an_admins_agent_writes_for_the_organization_until_the_log_removes_it(desk: Desk) -> None:
    """An admin's agent the organization's log adds writes with the key that log names for it; once the admin removes
    it (with the rotations owed), its records no longer verify, while the admin's own still do."""
    draft = stored_org(desk.world)
    admin = draft.founder
    own = own_agent(desk.hub, admin, [draft])
    by_agent, by_admin = _org_record(desk, draft, own.actor), _org_record(desk, draft, admin)
    assert (_verdict(desk, by_agent), _verdict(desk, by_admin)) == (verdict.VERIFIED, verdict.VERIFIED)
    draft.add("remove", admin, subject=own.actor.id)
    draft.add("rotate", admin, scope="org", scope_id=draft.id, epoch=2)
    draft.add("rotate", admin, scope="wg", scope_id=draft.default_wg, epoch=2)
    wraps = [draft.wrap(admin, "org", draft.id, 2, admin), draft.wrap(admin, "wg", draft.default_wg, 2, admin)]
    response = draft.post(admin, wraps)
    assert response.status_code == 200, response.text
    assert (_verdict(desk, by_agent), _verdict(desk, by_admin)) == (verdict.UNVERIFIABLE, verdict.VERIFIED)


def test_the_prepared_candidate_list_judges_a_record_of_an_organization_as_the_verdict_does(desk: Desk) -> None:
    """ADR-1963 with ADR-1892: the prepared candidate rows of the organization judge its own records by the readers of
    its own `cred` scope (`Writers` with `org`), give the verdict `of_records` gives, and judge them again once an
    entry of the organization's own log moved the basis."""
    world = desk.world
    draft = stored_org(world)
    admin, member = draft.founder, world.user()
    world.join(draft, member)
    records = [_org_record(desk, draft, admin), _org_record(desk, draft, admin)]
    for record in records:
        _released(desk, record, draft.id, used=10)
    config = desk.hub.config
    key = verdict_key.derive(config.signing_key, config.hub_key_id)
    owner, now = UUID(draft.id), desk.hub.clock()

    def read() -> list[str]:
        with desk.hub.pool.connection() as connection, connection.transaction():
            return candidate_rows.read(connection, owner, None, now, key).verdicts

    judged = 0
    real = verdict.judged

    def counted(*args: Any, **kwargs: Any) -> Any:
        nonlocal judged
        judged += 1
        return real(*args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(verdict, "judged", counted)
        assert read() == [verdict.VERIFIED] * 2
        assert judged == 2
        assert read() == [verdict.VERIFIED] * 2
        assert judged == 2
        world.join(draft, world.user())  # the organization's own log moved
        assert read() == [verdict.VERIFIED] * 2
        assert judged == 4
    with desk.hub.pool.connection() as connection:
        assert verdict.of_records(connection, [(record, owner) for record in records], None) == dict.fromkeys(
            records, verdict.VERIFIED
        )
