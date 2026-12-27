"""U-HUB-audit (chain part, R-6.7): gapless `seq` under parallel writers, the hash formula of 02-data-model.md
section 2.9 against hand-computed vectors, tamper detection on a copy and in the database, row form."""

from __future__ import annotations

import asyncio
import contextvars
import json
import re
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.pq import TransactionStatus

from agent_hub.audit import chain
from agent_hub.audit.actions import AUDIT_ACTIONS
from agent_hub.audit.chain import (
    AuditIsolationError,
    AuditRow,
    AuditRowInvalid,
    ChainCheck,
    append_audit,
    audit_hash,
    hash_text,
    read_audit,
    row_json,
    validate_row,
    verify_chain,
    verify_rows,
)
from agent_hub.crypto.errors import CryptoError
from agent_hub.http import timing
from tests.platform.contracts.harness import Contracts
from tests.platform.hub.conftest import FixedClock, HubDatabase


def uid(n: int) -> UUID:
    return UUID(f"0190f0f0-0000-7000-8000-{n:012d}")


AT_1 = datetime(2026, 11, 21, 12, 0, 0, 123456, tzinfo=UTC)
REFUSED = {"code": "signature_invalid", "key_id": None}
ROW_1 = AuditRow(at=AT_1, actor_kind="hub", action="read.me", result="ok")
ROW_2 = AuditRow(
    at=datetime(2026, 11, 21, 13, 0, 1, tzinfo=timezone(timedelta(hours=1))),
    actor_kind="session",
    action="hook.denied",
    result="denied",
    actor_id=uid(1),
    org_id=uid(2),
    wg_id=uid(3),
    task_id=uid(4),
    session_id=uid(5),
    device_id=uid(6),
    target_kind="tool",
    target_id="Bash",
    detail={"tool": "Bash", "rule": 3},
    event_id=uid(7),
)

# Hand-written canonical rows and their SHA-256 (computed outside the code under test).
CANONICAL_1 = (
    '{"action":"read.me","actor_id":null,"actor_kind":"hub","at":"2026-11-21T12:00:00.123Z","detail":{},'
    '"device_id":null,"event_id":null,"org_id":null,"result":"ok","seq":1,"session_id":null,"target_id":null,'
    '"target_kind":null,"task_id":null,"wg_id":null}'
)
HASH_1 = "d204d9d6cdff5623521e13fc5a453761ab235d17073a7d65363e524736eca8ac"
CANONICAL_2 = (
    '{"action":"hook.denied","actor_id":"0190f0f0-0000-7000-8000-000000000001","actor_kind":"session",'
    '"at":"2026-11-21T12:00:01.000Z","detail":{"rule":3,"tool":"Bash"},'
    '"device_id":"0190f0f0-0000-7000-8000-000000000006","event_id":"0190f0f0-0000-7000-8000-000000000007",'
    '"org_id":"0190f0f0-0000-7000-8000-000000000002","result":"denied","seq":2,'
    '"session_id":"0190f0f0-0000-7000-8000-000000000005","target_id":"Bash","target_kind":"tool",'
    '"task_id":"0190f0f0-0000-7000-8000-000000000004","wg_id":"0190f0f0-0000-7000-8000-000000000003"}'
)
HASH_2 = "9cf2f5da10c84c6d759de781aec7d87c17c782eeb16cfd4c445fc3b975989958"


def test_hash_text_and_hash_match_the_hand_computed_vectors() -> None:
    assert hash_text(1, ROW_1, None) == f"agent-audit-v1\n1\n{CANONICAL_1}\n-".encode()
    assert audit_hash(1, ROW_1, None) == HASH_1
    assert hash_text(2, ROW_2, HASH_1) == f"agent-audit-v1\n2\n{CANONICAL_2}\n{HASH_1}".encode()
    assert audit_hash(2, ROW_2, HASH_1) == HASH_2


def test_the_hash_of_a_prepared_row_is_the_audit_hash() -> None:
    """`append_audits` hashes its checked rows without the second check of `canonical` (`chain._prepared_hash`): the
    hash is byte for byte `audit_hash`, for the hand-computed vectors and for rows with every kind of value the checks
    let through (an agent and the person it acted for, the shortest and the longest target, the largest safe integer,
    nulls); a `seq` outside the safe range is refused as `audit_hash` refuses it."""
    assert chain._prepared_hash(1, chain._prepared(ROW_1), None) == HASH_1
    assert chain._prepared_hash(2, chain._prepared(ROW_2), HASH_1) == HASH_2
    rows = [
        replace(ROW_2, actor_kind="main_agent", agent_id=uid(8), on_behalf_of=uid(9)),
        replace(ROW_2, action="read.session.get_context", target_id="~" * 128, detail={"result_count": 2**53 - 1}),
        replace(ROW_2, action="read.session.get_context", target_id=" ", detail={"result_count": 0}),
        replace(ROW_1, action="device.enroll", detail={"device_kind": "org", "state": "active"}),
    ]
    for seq, row in enumerate(rows, start=3):
        prepared = chain._prepared(row)
        assert chain._prepared_hash(seq, prepared, HASH_2) == audit_hash(seq, prepared, HASH_2)
        assert chain._prepared_hash(2**53 - 1, prepared, None) == audit_hash(2**53 - 1, prepared, None)
    with pytest.raises(CryptoError):
        chain._prepared_hash(2**53, chain._prepared(ROW_1), None)


def test_constants() -> None:
    assert chain.AUDIT_LOCK == 742180101
    assert chain.HASH_LABEL == "agent-audit-v1"


def test_row_json_matches_the_audit_row_contract() -> None:
    contracts = Contracts.load()
    rows = [row_json(1, ROW_1), row_json(2, ROW_2)]
    contracts.validate("api/org-audit.response.json", {"rows": rows, "next_before": None})


def test_appended_rows_link_and_verify(writer: psycopg.Connection[Any]) -> None:
    first = append_audit(writer, ROW_1)
    second = append_audit(writer, ROW_2)
    assert (first.seq, first.prev_hash, first.hash) == (1, None, HASH_1)
    assert (second.seq, second.prev_hash, second.hash) == (2, HASH_1, HASH_2)
    assert first.row.at == datetime(2026, 11, 21, 12, 0, 0, 123000, tzinfo=UTC)
    stored = list(read_audit(writer))
    assert stored == [first, second]
    assert verify_chain(writer) == ChainCheck(ok=True, head_seq=2, head_hash=HASH_2, broken_seq=None)


def test_stored_columns(writer: psycopg.Connection[Any]) -> None:
    append_audit(writer, ROW_2)
    row = writer.execute(
        "SELECT at, detail, prev_hash, hash, target_kind, event_id FROM hub.audit WHERE seq = 1"
    ).fetchone()
    assert row is not None
    assert row[0] == datetime(2026, 11, 21, 12, 0, 1, tzinfo=UTC)
    assert row[1] == {"tool": "Bash", "rule": 3}
    assert row[2] is None
    assert row[4:] == ("tool", uid(7))


def test_clock_fixture_times_are_kept_to_the_millisecond(writer: psycopg.Connection[Any], clock: FixedClock) -> None:
    refused = AuditRow(at=clock(), actor_kind="anonymous", action="auth.refused", result="denied", detail=REFUSED)
    stored = append_audit(writer, refused)
    clock.advance(0.0005)
    later = append_audit(writer, replace(refused, at=clock()))
    assert stored.row.at == later.row.at == datetime(2026, 11, 21, 12, 0, 0, 123000, tzinfo=UTC)
    assert verify_chain(writer).ok


def test_a_rolled_back_append_leaves_no_gap(writer: psycopg.Connection[Any]) -> None:
    append_audit(writer, ROW_1)

    def append_then_fail() -> None:
        with writer.transaction():
            append_audit(writer, ROW_2)
            raise RuntimeError("abort")

    with pytest.raises(RuntimeError):
        append_then_fail()
    again = append_audit(writer, ROW_2)
    assert (again.seq, again.hash) == (2, HASH_2)


def test_parallel_writers_get_gapless_seq(migrated_db: HubDatabase) -> None:
    writers, per_writer = 8, 25
    barrier = threading.Barrier(writers)
    errors: list[BaseException] = []

    def work(index: int) -> None:
        try:
            with migrated_db.connect(migrated_db.writer_role) as connection:
                barrier.wait()
                for n in range(per_writer):
                    with connection.transaction():
                        append_audit(
                            connection,
                            AuditRow(
                                at=AT_1,
                                actor_kind="device",
                                action="event.append",
                                result="ok",
                                detail={"kind": "prompt", "scope": "wg", "scope_seq": n + 1, "ct_bytes": index},
                            ),
                        )
        except BaseException as error:  # collected and re-raised in the test thread
            errors.append(error)

    threads = [threading.Thread(target=work, args=(index,)) for index in range(writers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    with migrated_db.connect(migrated_db.writer_role) as connection:
        seqs = [row[0] for row in connection.execute("SELECT seq FROM hub.audit ORDER BY seq").fetchall()]
        assert seqs == list(range(1, writers * per_writer + 1))
        check = verify_chain(connection)
    assert check.ok
    assert check.head_seq == writers * per_writer


def _three(writer: psycopg.Connection[Any]) -> list[chain.StoredAudit]:
    append_audit(writer, ROW_1)
    append_audit(writer, ROW_2)
    append_audit(writer, replace(ROW_1, action="read.org"))
    return list(read_audit(writer))


def test_tampering_with_a_copy_is_detected(writer: psycopg.Connection[Any]) -> None:
    rows = _three(writer)
    assert verify_rows(rows, 1, None).ok
    tampered_detail = [rows[0], replace(rows[1], row=replace(rows[1].row, detail={"tool": "Read"})), rows[2]]
    assert verify_rows(tampered_detail, 1, None).broken_seq == 2
    tampered_result = [rows[0], replace(rows[1], row=replace(rows[1].row, result="ok")), rows[2]]
    assert verify_rows(tampered_result, 1, None).broken_seq == 2
    rehashed = replace(rows[1], row=replace(rows[1].row, result="ok"))
    rehashed = replace(rehashed, hash=audit_hash(2, rehashed.row, rehashed.prev_hash))
    assert verify_rows([rows[0], rehashed, rows[2]], 1, None) == ChainCheck(
        ok=False, head_seq=2, head_hash=rehashed.hash, broken_seq=3
    )
    assert verify_rows([rows[0], rows[2]], 1, None).broken_seq == 2
    assert verify_rows([rows[1], rows[0], rows[2]], 1, None).broken_seq == 1
    assert verify_rows([replace(rows[0], prev_hash="0" * 64), *rows[1:]], 1, None).broken_seq == 1
    assert verify_rows(rows[1:], 2, "f" * 64) == ChainCheck(ok=False, head_seq=1, head_hash="f" * 64, broken_seq=2)
    assert verify_rows(rows[1:], 2, rows[0].hash).ok
    assert verify_rows([], 5, "e" * 64) == ChainCheck(ok=True, head_seq=4, head_hash="e" * 64, broken_seq=None)


def test_tampering_in_the_database_is_detected(migrated_db: HubDatabase, writer: psycopg.Connection[Any]) -> None:
    _three(writer)
    with migrated_db.admin() as admin:
        admin.execute("ALTER TABLE hub.audit DISABLE TRIGGER audit_no_change")
        admin.execute('UPDATE hub.audit SET detail = \'{"tool": "Read"}\' WHERE seq = 2')
    assert verify_chain(writer) == ChainCheck(ok=False, head_seq=1, head_hash=HASH_1, broken_seq=2)
    assert verify_chain(writer, 3).ok
    with migrated_db.admin() as admin:
        admin.execute("DELETE FROM hub.audit WHERE seq = 2")
    assert verify_chain(writer, 3) == ChainCheck(ok=False, head_seq=2, head_hash=None, broken_seq=2)
    assert verify_chain(writer, 1, 1).ok
    assert verify_chain(writer).broken_seq == 2


def test_verify_ranges(writer: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    assert verify_chain(writer) == ChainCheck(ok=True, head_seq=0, head_hash=None, broken_seq=None)
    rows = _three(writer)
    monkeypatch.setattr(chain, "READ_BATCH", 2)
    assert [s.seq for s in read_audit(writer)] == [1, 2, 3]
    assert [s.seq for s in read_audit(writer, 2, 2)] == [2]
    assert [s.seq for s in read_audit(writer, 1, 2)] == [1, 2]
    assert verify_chain(writer, 2, 3) == ChainCheck(ok=True, head_seq=3, head_hash=rows[2].hash, broken_seq=None)
    assert verify_chain(writer, 4) == ChainCheck(ok=True, head_seq=3, head_hash=rows[2].hash, broken_seq=None)
    with pytest.raises(ValueError, match="from_seq"):
        verify_chain(writer, 0)


def test_read_audit_reads_batches_bounded_by_bytes(
    writer: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = _three(writer)
    statements: list[str] = []
    execute = psycopg.Connection.execute

    def counted(self: psycopg.Connection[Any], query: Any, *args: Any, **kwargs: Any) -> Any:
        statements.append(str(query))
        return execute(self, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Connection, "execute", counted)
    assert list(read_audit(writer)) == rows
    assert len(statements) == 3  # the sizes, one batch of three rows, the sizes after the head
    statements.clear()
    monkeypatch.setattr(chain, "READ_BYTES", 1)  # every row is larger: one row per batch
    assert list(read_audit(writer)) == rows
    assert len(statements) == 7
    assert verify_chain(writer).ok


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"actor_kind": "robot"}, "actor_kind"),
        ({"action": "Auth.Login"}, "action"),
        ({"action": "a" * 97}, "action"),
        ({"action": "auth.unknown"}, "action"),
        ({"actor_id": UUID("6f1c2c38-3a5e-4b53-9b3a-3d8f7d5f6b01")}, "actor_id"),
        ({"detail": {"title": "x"}}, "detail"),
        ({"detail": {"prompt_text": "x"}}, "detail"),
        ({"detail": {"repo": "x"}}, "detail"),
        ({"action": "auth..login"}, "action"),
        ({"result": "maybe"}, "result"),
        ({"org_id": "0190f0f0-0000-7000-8000-000000000002"}, "org_id"),
        ({"event_id": 7}, "event_id"),
        ({"target_kind": "Tool"}, "target_kind"),
        ({"target_id": ""}, "target_id"),
        ({"target_id": "café"}, "target_id"),
        ({"detail": [("a", 1)]}, "detail"),
        ({"detail": {f"k{n}": n for n in range(33)}}, "detail"),
        ({"detail": {"Key": 1}}, "detail"),
        ({"detail": {"k": 1.5}}, "detail"),
        ({"detail": {"k": 2**53}}, "detail"),
        ({"detail": {"k": "x" * 257}}, "detail"),
        ({"detail": {"k": "café"}}, "detail"),
        ({"detail": {"k": {"nested": 1}}}, "detail"),
        ({"detail": {1: 1}}, "detail"),
        ({"at": datetime(2026, 11, 21, 12, 0)}, "at"),
    ],
)
def test_invalid_rows_are_refused(writer: psycopg.Connection[Any], change: dict[str, Any], field: str) -> None:
    row = replace(ROW_2, **change)
    with pytest.raises(AuditRowInvalid, match=f"^{field}"):
        validate_row(row)
    with pytest.raises(AuditRowInvalid):
        append_audit(writer, row)
    assert writer.execute("SELECT count(*) FROM hub.audit").fetchone() == (0,)


def test_boundary_values_pass_the_generic_checks() -> None:
    """The generic form accepts 32 flat keys, safe integers and 256 printable characters; only the action's detail
    schema refuses them then (its message names the first offending property)."""
    boundary = replace(
        ROW_2,
        action="read.session.get_context",
        target_id="~" * 128,
        detail={**{f"k{n}": -(2**53 - 1) for n in range(31)}, "s": " " * 256},
    )
    with pytest.raises(AuditRowInvalid, match=r"^detail\.result_count of read\.session\.get_context$"):
        validate_row(boundary)
    validate_row(replace(boundary, detail={"result_count": 2**53 - 1}))


@pytest.mark.parametrize(
    ("action", "detail", "field"),
    [
        ("auth.login", {}, "passkey_id"),
        ("auth.login", {"passkey_id": "a:b"}, "passkey_id"),
        ("auth.login", {"passkey_id": "AAAA", "kind": "x"}, "kind"),
        ("hook.denied", {"tool": "Bash", "rule": 7}, "rule"),
        ("hook.denied", {"tool": "Bash", "rule": True}, "rule"),
        ("read.me", {"count": 1}, "count"),
        ("device.enroll", {"kind": "org", "state": "active"}, "device_kind"),
        ("device.enroll", {"device_kind": "org", "state": "decertified"}, "state"),
    ],
)
def test_details_outside_the_schema_of_their_action_are_refused(
    writer: psycopg.Connection[Any], action: str, detail: dict[str, Any], field: str
) -> None:
    row = AuditRow(at=AT_1, actor_kind="hub", action=action, result="ok", detail=detail)
    with pytest.raises(AuditRowInvalid, match=f"^detail\\.{field} of {re.escape(action)}$"):
        append_audit(writer, row)
    assert writer.execute("SELECT count(*) FROM hub.audit").fetchone() == (0,)


def test_actions_equal_the_contract(repo_root: Path) -> None:
    listed = json.loads((repo_root / "contracts/enums/audit-actions.json").read_text())["actions"]
    assert {entry["action"] for entry in listed} == AUDIT_ACTIONS
    assert len(listed) == len(AUDIT_ACTIONS)


def test_append_refuses_a_snapshot_isolation(writer: psycopg.Connection[Any]) -> None:
    def append_in_repeatable_read() -> None:
        with writer.transaction():
            writer.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            append_audit(writer, ROW_1)

    with pytest.raises(AuditIsolationError):
        append_in_repeatable_read()
    assert writer.execute("SELECT count(*) FROM hub.audit").fetchone() == (0,)


def test_an_append_inside_a_transaction_joins_it_without_a_savepoint(
    writer: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Inside the caller's transaction the rows join it as they are - no savepoint around them, and they are rolled
    back with it; outside one they are appended and committed in a transaction of their own."""
    sent: list[str] = []
    original = writer._exec_command

    def recorded(command: Any, *args: Any, **kwargs: Any) -> Any:
        sent.append(repr(command).upper())
        return original(command, *args, **kwargs)

    monkeypatch.setattr(writer, "_exec_command", recorded)
    with writer.transaction(force_rollback=True):
        append_audit(writer, ROW_1)
        assert writer.execute("SELECT count(*) FROM hub.audit").fetchone() == (1,)
    assert sent
    assert not [command for command in sent if "SAVEPOINT" in command]
    assert writer.execute("SELECT count(*) FROM hub.audit").fetchone() == (0,)
    append_audit(writer, ROW_1)
    assert writer.info.transaction_status == TransactionStatus.IDLE
    assert writer.execute("SELECT count(*) FROM hub.audit").fetchone() == (1,)


def test_rows_that_cannot_be_hashed_are_reported_not_raised(writer: psycopg.Connection[Any]) -> None:
    rows = _three(writer)
    for detail in ({"k": 1.5}, {"k": "café"}, ["not", "an", "object"]):
        broken = replace(rows[1], row=replace(rows[1].row, detail=detail))  # type: ignore[arg-type]
        assert verify_rows([rows[0], broken, rows[2]], 1, None).broken_seq == 2


def test_a_cut_off_tail_does_not_verify(writer: psycopg.Connection[Any]) -> None:
    rows = _three(writer)
    assert verify_chain(writer, 1, 5) == ChainCheck(ok=False, head_seq=3, head_hash=rows[2].hash, broken_seq=4)
    assert verify_chain(writer, 1, 3).ok


# ------------------------------------------------------------------------------------- rows held for the next append


def _appends(writer: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The heads of the statements that take the audit lock: one per append."""
    sent: list[str] = []
    original = writer.execute

    def recorded(query: Any, *args: Any, **kwargs: Any) -> Any:
        if "pg_advisory_xact_lock" in str(query):
            sent.append("append")
        return original(query, *args, **kwargs)

    monkeypatch.setattr(writer, "execute", recorded)
    return sent


def test_a_held_row_joins_the_next_append_before_its_rows(
    writer: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Inside `held` a row of `hold` waits; the next append on the connection writes it first, in the same append, and
    answers its own rows alone - the chain is the one two appends in that order would have written."""
    appends = _appends(writer, monkeypatch)
    with writer.transaction(), chain.held(writer):
        chain.hold(writer, ROW_1)
        assert writer.execute("SELECT count(*) FROM hub.audit").fetchone() == (0,)
        (second,) = chain.append_audits(writer, [ROW_2])
    assert appends == ["append"]
    assert (second.seq, second.prev_hash, second.hash) == (2, HASH_1, HASH_2)
    assert [stored.hash for stored in read_audit(writer)] == [HASH_1, HASH_2]
    assert verify_chain(writer).ok


def test_a_held_row_is_appended_at_the_end_of_the_block(
    writer: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row no later append took is appended when the block ends; a block that keeps nothing appends nothing."""
    appends = _appends(writer, monkeypatch)
    with writer.transaction(), chain.held(writer):
        chain.hold(writer, ROW_1)
    assert appends == ["append"]
    with writer.transaction(), chain.held(writer):
        pass
    assert appends == ["append"]
    assert [stored.hash for stored in read_audit(writer)] == [HASH_1]


def test_a_held_row_is_dropped_when_the_block_fails(writer: psycopg.Connection[Any]) -> None:
    def fail() -> None:
        with writer.transaction(), chain.held(writer):
            chain.hold(writer, ROW_1)
            raise RuntimeError("abort")

    with pytest.raises(RuntimeError):
        fail()
    assert writer.execute("SELECT count(*) FROM hub.audit").fetchone() == (0,)
    assert chain.append_audit(writer, ROW_1).seq == 1  # nothing held is left over for a later append


def test_hold_appends_at_once_outside_a_block_and_for_another_connection(
    writer: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    chain.hold(writer, ROW_1)
    assert writer.execute("SELECT count(*) FROM hub.audit").fetchone() == (1,)
    with migrated_db.connect(migrated_db.writer_role) as other:
        with other.transaction(), chain.held(other):
            chain.hold(writer, ROW_2)  # not the block's connection: appended at once
            assert writer.execute("SELECT count(*) FROM hub.audit").fetchone() == (2,)
            chain.append_audits(writer, [])  # nothing held for this connection: nothing appended
        assert writer.execute("SELECT count(*) FROM hub.audit").fetchone() == (2,)
    assert verify_chain(writer).ok


def test_a_savepoint_inside_the_block_never_takes_a_kept_row_along(
    writer: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`held_within`: the rows kept before a savepoint are appended before it opens, so its rollback leaves them in the
    chain; a row kept inside a savepoint that fails is dropped with the savepoint's own work; one kept inside a
    savepoint that succeeds joins the block's end."""
    appends = _appends(writer, monkeypatch)

    def undone() -> None:
        with chain.held_within(writer), writer.transaction():
            assert appends == ["append"]  # the kept row went in before the savepoint
            chain.hold(writer, ROW_2)
            raise RuntimeError("the savepoint's work is undone")

    with writer.transaction(), chain.held(writer):
        chain.hold(writer, ROW_1)
        with pytest.raises(RuntimeError):
            undone()
        with chain.held_within(writer), writer.transaction():
            assert appends == ["append"]  # nothing kept: no append before this savepoint
            chain.hold(writer, ROW_2)
    assert appends == ["append", "append"]
    assert [stored.hash for stored in read_audit(writer)] == [HASH_1, HASH_2]
    assert verify_chain(writer).ok


def test_held_within_does_nothing_outside_a_block_or_for_another_connection(
    writer: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    with pytest.raises(RuntimeError), chain.held_within(writer):
        raise RuntimeError("no block: nothing kept, nothing dropped")
    with (
        migrated_db.connect(migrated_db.writer_role) as other,
        other.transaction(),
        chain.held(other),
        chain.held_within(writer),
    ):
        chain.hold(writer, ROW_1)  # not the block's connection: appended at once
    assert [stored.hash for stored in read_audit(writer)] == [HASH_1]


def test_a_recheck_runs_under_the_lock_and_rolls_the_write_back(
    writer: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """`rechecked`: the check sees the transaction that appends, with the audit lock held; what it raises undoes the
    write. Without a check, after the block and for an append that does not wait, nothing runs."""
    seen: list[bool] = []

    def refuse(connection: psycopg.Connection[Any]) -> None:
        with migrated_db.connect(migrated_db.writer_role) as other:
            row = other.execute(chain.TRY_AUDIT_LOCK, (chain.AUDIT_LOCK,)).fetchone()
        seen.append(connection is writer and row == (False,))
        raise RuntimeError("the state changed")

    with chain.rechecked(refuse):
        with pytest.raises(RuntimeError, match="the state changed"):
            chain.append_audit(writer, ROW_1)
        with chain.rechecked(None):
            assert chain.append_audit(writer, ROW_1).seq == 1  # the refused row left no gap
        found = chain.try_append_audits(writer, [ROW_2])
        assert found is not None
    assert seen == [True]
    assert chain.append_audit(writer, ROW_1).seq == 3
    assert verify_chain(writer).ok


def test_the_row_of_a_refusal_is_appended_without_the_check(writer: psycopg.Connection[Any]) -> None:
    """A refusal is no write; beside a row of a write, in one append or held for it, it is checked with that row."""

    def refuse(_connection: psycopg.Connection[Any]) -> None:
        raise RuntimeError("the state changed")

    denied = replace(ROW_1, result=chain.REFUSED)

    def held() -> None:
        with writer.transaction(), chain.held(writer):
            chain.hold(writer, denied)
            chain.hold(writer, ROW_1)

    with chain.rechecked(refuse):
        assert chain.append_audit(writer, denied).seq == 1
        with pytest.raises(RuntimeError, match="the state changed"):
            chain.append_audits(writer, [denied, ROW_1])
        with pytest.raises(RuntimeError, match="the state changed"):
            held()
    assert [stored.row.result for stored in read_audit(writer)] == ["denied"]


def test_a_worker_keeps_the_check_when_its_request_is_cancelled(writer: psycopg.Connection[Any]) -> None:
    """The worker thread outlives the block of `rechecked`, and its transaction may still commit."""
    begun, go = threading.Event(), threading.Event()
    refused: list[str] = []

    def refuse(_connection: psycopg.Connection[Any]) -> None:
        raise RuntimeError("the state changed")

    def write() -> None:
        begun.set()
        assert go.wait(30)
        try:
            chain.append_audit(writer, ROW_1)
        except RuntimeError as error:
            refused.append(str(error))

    async def request() -> None:
        with chain.rechecked(refuse):
            await asyncio.to_thread(write)

    async def cancelled() -> None:
        running = asyncio.create_task(request())
        assert await asyncio.to_thread(begun.wait, 30)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        go.set()

    asyncio.run(cancelled())  # it joins the worker thread at its end
    assert (refused, list(read_audit(writer))) == (["the state changed"], [])


def test_a_task_that_outlives_a_request_runs_without_its_check(writer: psycopg.Connection[Any]) -> None:
    def refuse(_connection: psycopg.Connection[Any]) -> None:
        raise RuntimeError("the state changed")

    with chain.rechecked(refuse):
        assert timing.owned_context("task", "y").run(chain.append_audit, writer, ROW_1).seq == 1
        with pytest.raises(RuntimeError, match="the state changed"):
            contextvars.copy_context().run(chain.append_audit, writer, ROW_1)


def test_a_held_row_is_checked_when_it_is_held(writer: psycopg.Connection[Any]) -> None:
    with writer.transaction(), chain.held(writer):
        with pytest.raises(AuditRowInvalid):
            chain.hold(writer, replace(ROW_1, action="no.such_action"))
        chain.hold(writer, ROW_1)
        with pytest.raises(AuditRowInvalid):
            chain.append_audits(writer, [replace(ROW_1, result="maybe")])
    assert [stored.hash for stored in read_audit(writer)] == [HASH_1]  # the refused append left the held row kept
