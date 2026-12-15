"""U-HUB-audit (anchor, ADR-063 addendum of 2026-12-15 "Löschen mit neuem Ankerpunkt"): exactly the legacy read rows
of the owner's decision leave the audit, through `hub.prune_audit_reads` only, in one transaction with a signed anchor;
`verify` proves the chain without a gap from the anchor on and as the anchor sealed it before; a forged or foreign
anchor fails; a second run changes nothing."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_core.signing import HubSigner
from agent_hub.audit import anchor, prune, query
from agent_hub.audit.anchor import (
    DEVICE_READS_BEFORE,
    REMOVABLE,
    SESSION_READS_BEFORE,
    AuditAnchor,
    KeptSeal,
    anchor_json,
    anchor_signature_valid,
    anchor_text,
    anchor_valid,
    read_anchor,
    removed_by,
    sign_anchor,
    verify_anchored,
)
from agent_hub.audit.chain import AuditRow, StoredAudit, append_audit, audit_hash, read_audit
from agent_hub.audit.checkpoint import checkpoint_valid, sign_checkpoint
from agent_hub.audit.query import verify
from agent_hub.config import load_config
from tests.platform.hub.conftest import HubDatabase, hub_environ

OLD = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
"""Before both fixes reached `main`."""
BETWEEN = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
"""After #1019 reached `main` (release #1047), before #1128 did (release #1152)."""
NEW = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
"""After both."""
NOW = datetime(2026, 12, 15, 14, 0, 0, 123456, tzinfo=UTC)
SESSION_DETAIL = {"result_count": 1}


def row(action: str, at: datetime) -> AuditRow:
    detail = SESSION_DETAIL if action.startswith("read.session.") else {}
    return AuditRow(at=at, actor_kind="hub", action=action, result="ok", detail=detail)


LEGACY = [
    row("read.me", OLD),  # 1 kept: another action
    row("read.device.pull", OLD),  # 2 removed
    row("read.session.get_operation", OLD),  # 3 removed
    row("read.session.get_subagent_result", OLD),  # 4 removed
    row("read.session.get_operation", BETWEEN),  # 5 kept: written after #1019 reached main
    row("read.device.pull", BETWEEN),  # 6 removed: before #1128 reached main
    row("read.device.pull", NEW),  # 7 kept: written after #1128 reached main
    row("read.me", NEW),  # 8 kept: the head
]
REMOVED = [2, 3, 4, 6]
KEPT = [1, 5, 7, 8]


def _signer(database: HubDatabase) -> HubSigner:
    return load_config(hub_environ(database)).signer()


def _owner(database: HubDatabase) -> psycopg.Connection[Any]:
    return database.connect(database.owner_role, autocommit=True)


def _seqs(connection: psycopg.Connection[Any]) -> list[int]:
    return [int(record[0]) for record in connection.execute("SELECT seq FROM hub.audit ORDER BY seq").fetchall()]


def _fill(writer: psycopg.Connection[Any], rows: list[AuditRow] = LEGACY) -> list[StoredAudit]:
    return [append_audit(writer, item) for item in rows]


def _apply(database: HubDatabase, batch: int = prune.BATCH) -> prune.Applied:
    with _owner(database) as owner:
        return prune.apply(owner, _signer(database), NOW, batch)


def _check(database: HubDatabase, writer: psycopg.Connection[Any]) -> dict[str, Any]:
    signer = _signer(database)
    return verify(writer, signer.key_id, signer.public_key)


def _admin_change(database: HubDatabase, table: str, statement: str) -> None:
    """A change behind the hub's back (the append-only triggers switched off for it), as an attacker would do."""
    with database.admin() as admin:
        admin.execute(f"ALTER TABLE hub.{table} DISABLE TRIGGER {table}_no_change")
        admin.execute(statement)
        admin.execute(f"ALTER TABLE hub.{table} ENABLE ALWAYS TRIGGER {table}_no_change")


def test_the_cut_offs_are_the_releases_that_brought_the_fixes_to_main() -> None:
    released = {"#1047 with #1019": SESSION_READS_BEFORE, "#1152 with #1128": DEVICE_READS_BEFORE}
    assert released == {
        "#1047 with #1019": datetime(2026, 12, 14, 7, 4, 42, tzinfo=UTC),
        "#1152 with #1128": datetime(2026, 12, 14, 23, 32, 57, tzinfo=UTC),
    }
    assert dict(REMOVABLE) == {
        "read.device.pull": DEVICE_READS_BEFORE,
        "read.session.get_operation": SESSION_READS_BEFORE,
        "read.session.get_subagent_result": SESSION_READS_BEFORE,
    }


def test_measure_counts_exactly_the_rows_of_the_decision(
    migrated_db: HubDatabase, writer: psycopg.Connection[Any]
) -> None:
    assert [(found.action, found.rows, found.first_seq, found.bytes) for found in prune.measure(writer)] == [
        ("read.device.pull", 0, None, 0),
        ("read.session.get_operation", 0, None, 0),
        ("read.session.get_subagent_result", 0, None, 0),
    ]
    _fill(writer)
    found = {item.action: item for item in prune.measure(writer)}
    assert {action: (item.rows, item.first_seq, item.last_seq) for action, item in found.items()} == {
        "read.device.pull": (2, 2, 6),
        "read.session.get_operation": (1, 3, 3),
        "read.session.get_subagent_result": (1, 4, 4),
    }
    assert all(item.bytes > 0 and item.before == REMOVABLE[item.action] for item in found.values())
    assert _seqs(writer) == list(range(1, 9))  # the dry run changed nothing


def test_apply_removes_exactly_the_named_rows_and_anchors_the_chain(
    migrated_db: HubDatabase, writer: psycopg.Connection[Any]
) -> None:
    stored = _fill(writer)
    applied = _apply(migrated_db, batch=2)
    assert applied.created is True
    made = applied.anchor
    assert made is not None
    assert _seqs(writer) == KEPT
    seal = KeptSeal()
    for item in stored:
        if item.seq in KEPT:
            seal.add(item)
    assert (made.seq, made.hash, made.kept, made.kept_digest) == (8, stored[-1].hash, 4, seal.hexdigest())
    assert (made.removed, made.removed_first, made.removed_last) == (4, 2, 6)
    assert (made.session_reads_before, made.device_reads_before) == (SESSION_READS_BEFORE, DEVICE_READS_BEFORE)
    assert made.published_at == NOW.replace(microsecond=123000)
    assert read_anchor(writer) == made
    assert anchor_valid(made, _signer(migrated_db).key_id, _signer(migrated_db).public_key)
    # the kept rows keep their bytes: each still carries the hash it was written with
    assert [item.hash for item in read_audit(writer)] == [stored[seq - 1].hash for seq in KEPT]


def test_verify_before_and_after_the_anchor(migrated_db: HubDatabase, writer: psycopg.Connection[Any]) -> None:
    _fill(writer)
    before = _check(migrated_db, writer)
    assert (before["ok"], before["proof"], before["anchor"]) == (True, "full", None)
    made = _apply(migrated_db).anchor
    assert made is not None
    after = _check(migrated_db, writer)
    assert (after["ok"], after["proof"], after["head"]["seq"]) == (True, "from_anchor", 8)
    assert after["anchor"] == anchor_json(made)
    # the hub goes on appending: the new rows link to the anchor's row and verify without a gap
    later = [append_audit(writer, row("read.me", NOW)) for _ in range(3)]
    grown = _check(migrated_db, writer)
    assert (grown["ok"], grown["head"]) == (True, {"seq": 11, "hash": later[-1].hash})
    assert later[0].prev_hash == made.hash


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE hub.audit SET result = 'denied' WHERE seq = 10",  # a row after the anchor
        "UPDATE hub.audit SET result = 'denied' WHERE seq = 8",  # the anchor's row
        "UPDATE hub.audit SET result = 'denied' WHERE seq = 5",  # a kept row before the anchor
        "DELETE FROM hub.audit WHERE seq = 10",  # a gap after the anchor
        "DELETE FROM hub.audit WHERE seq = 9",  # the first row after the anchor
        "DELETE FROM hub.audit WHERE seq = 5",  # a kept row before the anchor goes missing
        "DELETE FROM hub.audit WHERE seq = 1",  # the first row
    ],
)
def test_any_change_of_the_chain_fails_before_and_after_the_anchor(
    migrated_db: HubDatabase, writer: psycopg.Connection[Any], statement: str
) -> None:
    _fill(writer)
    assert _apply(migrated_db).anchor is not None
    for _ in range(3):
        append_audit(writer, row("read.me", NOW))
    _admin_change(migrated_db, "audit", statement)
    assert _check(migrated_db, writer)["ok"] is False


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE hub.audit_anchor SET kept_digest = repeat('0', 64)",  # the seal changed, the signature stays
        "UPDATE hub.audit_anchor SET signature = decode(repeat('00', 64), 'hex')",  # an unsigned anchor
        "UPDATE hub.audit_anchor SET removed_last = 7",  # a wider range than signed
        "UPDATE hub.audit_anchor SET hub_key_id = 'other-key'",  # another key
    ],
)
def test_a_forged_anchor_fails(migrated_db: HubDatabase, writer: psycopg.Connection[Any], statement: str) -> None:
    _fill(writer)
    assert _apply(migrated_db).anchor is not None
    _admin_change(migrated_db, "audit_anchor", statement)
    assert _check(migrated_db, writer)["ok"] is False


def test_an_anchor_signed_with_another_key_fails(migrated_db: HubDatabase, writer: psycopg.Connection[Any]) -> None:
    """A complete, well-formed anchor that a stranger signed (the seal and counts are right) is refused."""
    stored = _fill(writer)
    made = _apply(migrated_db).anchor
    assert made is not None
    stranger = HubSigner.from_seed_hex(made.hub_key_id, "11" * 32)
    forged = sign_anchor(stranger, made)
    assert (forged.kept_digest, forged.hub_key_id) == (made.kept_digest, made.hub_key_id)
    assert forged.signature != made.signature
    _admin_change(
        migrated_db,
        "audit_anchor",
        f"UPDATE hub.audit_anchor SET signature = decode('{forged.signature.hex()}', 'hex')",
    )
    assert _check(migrated_db, writer)["ok"] is False
    assert stored[-1].hash == made.hash


def test_a_second_run_changes_nothing(migrated_db: HubDatabase, writer: psycopg.Connection[Any]) -> None:
    _fill(writer)
    first = _apply(migrated_db)
    append_audit(writer, row("read.device.pull", OLD))  # a row with a time before the cut-off, written after the anchor
    second = _apply(migrated_db)
    assert (second.anchor, second.created) == (first.anchor, False)
    assert _seqs(writer) == [*KEPT, 9]
    assert _check(migrated_db, writer)["ok"] is True


def test_nothing_to_remove_writes_no_anchor(migrated_db: HubDatabase, writer: psycopg.Connection[Any]) -> None:
    assert _apply(migrated_db) == prune.Applied(None, created=False)  # an empty audit
    _fill(writer, [row("read.me", OLD), row("read.device.pull", NEW)])
    assert _apply(migrated_db) == prune.Applied(None, created=False)
    assert read_anchor(writer) is None
    assert _seqs(writer) == [1, 2]


def test_the_head_stays_even_when_the_decision_names_it(
    migrated_db: HubDatabase, writer: psycopg.Connection[Any]
) -> None:
    """The anchor names a row that stays: the head the run found is kept, whatever its action and time."""
    stored = _fill(writer, [row("read.me", OLD), row("read.device.pull", OLD), row("read.device.pull", OLD)])
    made = _apply(migrated_db).anchor
    assert made is not None
    assert (_seqs(writer), made.seq, made.hash, made.removed) == ([1, 3], 3, stored[-1].hash, 1)
    assert _check(migrated_db, writer)["ok"] is True


def test_a_broken_chain_is_refused_and_nothing_is_removed(
    migrated_db: HubDatabase, writer: psycopg.Connection[Any]
) -> None:
    _fill(writer)
    _admin_change(migrated_db, "audit", "UPDATE hub.audit SET result = 'denied' WHERE seq = 7")
    with pytest.raises(prune.PruneRefused, match="does not verify at seq 7"):
        _apply(migrated_db, batch=1)
    assert _seqs(writer) == list(range(1, 9))
    assert read_anchor(writer) is None


def test_a_row_that_went_missing_during_the_run_is_refused(migrated_db: HubDatabase) -> None:
    with _owner(migrated_db) as owner, owner.transaction():
        run = prune._Run(owner, 1, 10, KeptSeal(), [42])
        with pytest.raises(prune.PruneRefused, match="changed during the run"):
            run.flush()


def test_the_database_removes_nothing_outside_the_decision(
    migrated_db: HubDatabase, writer: psycopg.Connection[Any]
) -> None:
    _fill(writer)
    with _owner(migrated_db) as owner:
        for seq in (1, 5, 7):  # another action; a session read after #1019; a pull after #1128
            with pytest.raises(psycopg.errors.RaiseException, match="never changed or removed"):
                owner.execute("SELECT hub.prune_audit_reads(%s::bigint[])", ([2, seq],))
        # a delete without the function is refused for every row, also as the owner
        with pytest.raises(psycopg.errors.RaiseException, match="never changed or removed"):
            owner.execute("DELETE FROM hub.audit WHERE seq = 2")
        with owner.transaction():
            owner.execute("SELECT set_config('hub.prune', 'session.terminal', true)")
            with pytest.raises(psycopg.errors.RaiseException, match="never changed or removed"):
                owner.execute("DELETE FROM hub.audit WHERE seq = 2")
        assert owner.execute("SELECT hub.prune_audit_reads(%s::bigint[])", ([2],)).fetchone() == (1,)
        # the setting does not outlive the function: a later delete in the same transaction is refused
        with owner.transaction():
            owner.execute("SELECT hub.prune_audit_reads(%s::bigint[])", ([3],))
            with pytest.raises(psycopg.errors.RaiseException, match="never changed or removed"):
                owner.execute("DELETE FROM hub.audit WHERE seq = 4")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        writer.execute("SELECT hub.prune_audit_reads(%s::bigint[])", ([4],))
    writer.rollback()
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        writer.execute("INSERT INTO hub.audit_anchor SELECT * FROM hub.audit_anchor")
    writer.rollback()
    assert _seqs(writer) == [1, 3, 4, 5, 6, 7, 8]


def test_after_the_anchor_no_row_leaves_the_audit(migrated_db: HubDatabase, writer: psycopg.Connection[Any]) -> None:
    _fill(writer)
    assert _apply(migrated_db).anchor is not None
    append_audit(writer, row("read.device.pull", OLD))
    with _owner(migrated_db) as owner:
        with pytest.raises(psycopg.errors.RaiseException, match="has its anchor"):
            owner.execute("SELECT hub.prune_audit_reads(%s::bigint[])", ([9],))
        with pytest.raises(psycopg.errors.RaiseException, match="never changed or removed"):
            owner.execute("DELETE FROM hub.audit_anchor")
        with pytest.raises(psycopg.errors.UniqueViolation):
            owner.execute("INSERT INTO hub.audit_anchor SELECT * FROM hub.audit_anchor")
    assert _seqs(writer) == [*KEPT, 9]


def test_a_direct_delete_with_the_setting_passes_only_before_the_anchor(
    migrated_db: HubDatabase, writer: psycopg.Connection[Any]
) -> None:
    """The trigger (`hub.refuse_audit_change()`), not the function, decides: a session that sets `hub.prune` itself
    may delete a named row before the anchor exists (the removal's own path) and no row at all once it exists."""
    _fill(writer)
    with _owner(migrated_db) as owner:
        with owner.transaction(force_rollback=True):
            owner.execute("SELECT set_config('hub.prune', 'audit.legacy_reads', true)")
            assert owner.execute("DELETE FROM hub.audit WHERE seq = 2").rowcount == 1
            with pytest.raises(psycopg.errors.RaiseException, match="never changed or removed"):
                owner.execute("DELETE FROM hub.audit WHERE seq = 1")  # another action, also with the setting
        assert _seqs(writer) == list(range(1, 9))
        assert _apply(migrated_db).anchor is not None
        append_audit(writer, row("read.device.pull", OLD))  # seq 9: action and time of the decision
        # after the anchor: no row goes, also one of the decision's action and time, also with the setting
        with owner.transaction(force_rollback=True):
            owner.execute("SELECT set_config('hub.prune', 'audit.legacy_reads', true)")
            with pytest.raises(psycopg.errors.RaiseException, match="never changed or removed"):
                owner.execute("DELETE FROM hub.audit WHERE seq = 9")
    assert _seqs(writer) == [*KEPT, 9]
    assert _check(migrated_db, writer)["ok"] is True


def test_verify_sees_a_removal_that_commits_meanwhile_completely_or_not_at_all(
    migrated_db: HubDatabase, writer: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The removal commits between the verification's read of the anchor (none yet) and its read of the chain: in one
    `REPEATABLE READ` snapshot the verification still checks the chain before the removal, not its gaps without an
    anchor (which would be a false break)."""
    _fill(writer)
    real = query.read_anchor
    applied: list[prune.Applied] = []

    def read_then_remove(connection: psycopg.Connection[Any]) -> AuditAnchor | None:
        found = real(connection)
        applied.append(_apply(migrated_db))  # another session commits the removal and the anchor now
        return found

    monkeypatch.setattr(query, "read_anchor", read_then_remove)
    during = _check(migrated_db, writer)
    assert applied[0].created is True
    assert (during["ok"], during["proof"], during["head"]["seq"]) == (True, "full", 8)
    monkeypatch.setattr(query, "read_anchor", real)
    after = _check(migrated_db, writer)
    assert (after["ok"], after["proof"]) == (True, "from_anchor")


def test_verify_needs_a_connection_outside_a_transaction(
    migrated_db: HubDatabase, writer: psycopg.Connection[Any]
) -> None:
    with writer.transaction(force_rollback=True):
        writer.execute("SELECT 1")
        with pytest.raises(psycopg.errors.ActiveSqlTransaction):
            _check(migrated_db, writer)


def test_a_checkpoint_of_a_removed_row_verifies_by_its_signature(
    migrated_db: HubDatabase, writer: psycopg.Connection[Any]
) -> None:
    stored = _fill(writer)
    signer = _signer(migrated_db)
    old = sign_checkpoint(signer, 6, stored[5].hash, OLD)
    made = _apply(migrated_db).anchor
    assert made is not None
    assert checkpoint_valid(writer, old, signer.public_key, made) is True
    assert checkpoint_valid(writer, old, signer.public_key) is False  # without the anchor a missing row fails
    assert checkpoint_valid(writer, replace(old, hash="1" * 64), signer.public_key, made) is False  # not signed so
    outside = sign_checkpoint(signer, 9, "2" * 64, NOW)  # no row and outside the removed range
    assert checkpoint_valid(writer, outside, signer.public_key, made) is False
    with migrated_db.admin() as admin:
        admin.execute(
            "INSERT INTO hub.audit_checkpoint (hub_key_id, seq, hash, published_at, signature)"
            " VALUES (%s, %s, %s, %s, %s)",
            (old.hub_key_id, old.seq, old.hash, old.published_at, old.signature),
        )
    assert _check(migrated_db, writer)["ok"] is True  # the newest checkpoint names a removed row


# --- the verification on any copy of the rows -------------------------------------------------------------------------


def _rows(writer: psycopg.Connection[Any]) -> list[StoredAudit]:
    return list(read_audit(writer))


def _anchored(migrated_db: HubDatabase, writer: psycopg.Connection[Any]) -> tuple[list[StoredAudit], AuditAnchor]:
    _fill(writer)
    made = _apply(migrated_db).anchor
    assert made is not None
    for _ in range(2):
        append_audit(writer, row("read.me", NOW))
    return _rows(writer), made


def test_verify_anchored_on_a_copy(migrated_db: HubDatabase, writer: psycopg.Connection[Any]) -> None:
    rows, made = _anchored(migrated_db, writer)
    assert verify_anchored(rows, made).ok is True
    assert verify_anchored(rows[:4], made).ok is True  # up to the anchor's row
    assert verify_anchored(rows, None).broken_seq == 2  # without the anchor the gap at seq 2 fails
    assert verify_anchored([], made).broken_seq == 8  # no row up to the anchor
    assert verify_anchored(rows[:3], made).broken_seq == 8  # the anchor's row missing, the copy ends
    assert verify_anchored([*rows[:3], *rows[4:]], made).broken_seq == 8  # the anchor's row missing, rows follow
    assert verify_anchored([rows[0], rows[0], *rows[1:]], made).broken_seq == 1  # a row twice
    assert verify_anchored([rows[0], rows[2], *rows[3:]], made).broken_seq == 8  # a kept row missing in the gap
    gap_outside = replace(made, removed_first=3)  # the gap at seq 2 lies outside the range
    assert verify_anchored(rows, gap_outside).broken_seq == 5
    gap_end = replace(made, removed_last=5)  # the gap 6 lies outside the range
    assert verify_anchored(rows, gap_end).broken_seq == 7
    linked = replace(rows[3], prev_hash="3" * 64, hash="3" * 64)  # the anchor's row links wrong after a kept row
    assert verify_anchored([*rows[:3], linked], made).broken_seq == 8
    wrong_digest = replace(made, kept_digest="4" * 64)
    assert verify_anchored(rows, wrong_digest).broken_seq == 8
    wrong_count = replace(made, kept=5, removed=3)
    assert verify_anchored(rows, wrong_count).broken_seq == 8
    unbalanced = replace(made, removed=5)  # kept + removed is not the anchor's seq
    assert verify_anchored(rows, unbalanced).broken_seq == 8
    first = replace(rows[0], prev_hash="5" * 64)  # the first row must link to nothing
    assert verify_anchored([first, *rows[1:]], made).broken_seq == 1
    # a row whose own hash is consistent but whose link to its kept predecessor is not
    relinked = replace(first, hash=audit_hash(1, first.row, first.prev_hash))
    assert verify_anchored([relinked, *rows[1:]], made).broken_seq == 1


def test_the_kept_seal_and_the_signed_text() -> None:
    seal = KeptSeal()
    for seq, digest in ((1, "c" * 64), (5, "d" * 64)):
        seal.add(StoredAudit(seq=seq, row=row("read.me", OLD), prev_hash=None, hash=digest))
    expected = hashlib.sha256(b"agent-audit-kept-v1\n1 " + b"c" * 64 + b"\n5 " + b"d" * 64 + b"\n").hexdigest()
    assert (seal.count, seal.hexdigest()) == (2, expected)
    made = AuditAnchor(
        seq=8,
        hash="a" * 64,
        kept=4,
        kept_digest="b" * 64,
        removed=4,
        removed_first=2,
        removed_last=6,
        session_reads_before=SESSION_READS_BEFORE,
        device_reads_before=DEVICE_READS_BEFORE,
        hub_key_id="hub-test",
        published_at=NOW,
        signature=b"",
    )
    assert anchor_text(made) == (
        b"agent-audit-anchor-v1\nhub-test\n8\n" + b"a" * 64 + b"\n4\n" + b"b" * 64 + b"\n4\n2\n6\n"
        b"2026-12-14T07:04:42.000Z\n2026-12-14T23:32:57.000Z\n2026-12-15T14:00:00.123Z"
    )
    signer = HubSigner.from_seed_hex("hub-test", "22" * 32)
    signed = sign_anchor(signer, replace(made, hub_key_id="ignored", published_at=NOW))
    assert (signed.hub_key_id, signed.published_at) == ("hub-test", NOW.replace(microsecond=123000))
    assert anchor_signature_valid(signer.public_key, signed) is True
    assert anchor_signature_valid(signer.public_key[:31], signed) is False  # a malformed key
    assert anchor_signature_valid(signer.public_key, replace(signed, signature=signed.signature[:63])) is False
    assert anchor_signature_valid(signer.public_key, replace(signed, hub_key_id="ü")) is False  # outside ASCII
    assert anchor_valid(signed, "other-key", signer.public_key) is False
    assert removed_by(None, 3) is False
    assert [removed_by(signed, seq) for seq in (1, 2, 6, 7)] == [False, True, True, False]


def test_removable_follows_action_and_time() -> None:
    def stored(action: str, at: datetime) -> StoredAudit:
        return StoredAudit(seq=1, row=row(action, at), prev_hash=None, hash="0" * 64)

    just = timedelta(milliseconds=1)
    assert anchor.removable(stored("read.device.pull", DEVICE_READS_BEFORE - just)) is True
    assert anchor.removable(stored("read.device.pull", DEVICE_READS_BEFORE)) is False
    assert anchor.removable(stored("read.session.get_operation", SESSION_READS_BEFORE - just)) is True
    assert anchor.removable(stored("read.session.get_subagent_result", SESSION_READS_BEFORE)) is False
    assert anchor.removable(stored("read.me", OLD)) is False
