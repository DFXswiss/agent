"""U-RUN-operations: inbound data of the pipeline - the `operation.request` journal handler, the verified
`settings.workgroup` and `operation.result` events (05-runner.md sections 2.4 and 12 steps 2-3; 03-api.md sections
7.2, 9, 10; ADR-039)."""

from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_runner.contexts import env as context_env
from agent_runner.contexts import gittree
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log import vectors
from agent_runner.operations import journal, records, results, settings
from agent_runner.operations.settings import DEFAULTS, UNREADABLE, SettingsInvalid, WorkgroupSettings
from agent_runner.operations.stored import open_stored
from agent_runner.queries import device_api
from agent_runner.sessions.journal import JournalRecordInvalid

from ..reconcile.rig import Rig, pid, seal
from ..sessions.kit import ORG, TASK, WG, WG_OTHER, session_id
from ..sync.fakehub import CONTRACTS
from .kit import REQUESTED_AT, OKit, Rounds, pull, run, setup

REPO = "example-org/example-repo"
TAG = "q2-ZbJp1y8xN0vT4kLm7Wc3sRf5Hd9Ge6Ua2Yo0PiaQ"
"""A dedupe tag (b64u of 32 bytes) of a request."""
OTHER_TAG = "A" * 43


async def count(env: Any) -> int:
    rows = await env.rows("SELECT count(*) FROM runner.operation")
    return int(rows[0][0])


def body_of(**changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "pending_id": uuid7(),
        "operation_id": uuid7(),
        "type": "task.set_title",
        "params": {"title": "x"},
        "requested_at": REQUESTED_AT,
    }
    found.update(changes)
    return {k: v for k, v in found.items() if v is not None}


# -- journal handler ---------------------------------------------------------------------------------------------


def test_a_request_is_recorded_once_and_notified_after_the_commit(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env)
        sid = await kit_.session()
        async with await psycopg.AsyncConnection.connect(env.context.dsn, autocommit=True) as listener:
            await listener.execute(f"LISTEN {journal.CHANNEL}")
            request = body_of(idempotency_key="k1")
            await kit_.journal(sid, request)
            notes = [n async for n in listener.notifies(timeout=30.0, stop_after=1)]
            assert [n.channel for n in notes] == [journal.CHANNEL]
            # the same record again (a re-read page): nothing new, no notification
            kit_.seq -= 1
            await kit_.journal(sid, request)
            assert [n async for n in listener.notifies(timeout=0.2, stop_after=1)] == []
        assert await count(env) == 1
        op = await kit_.op(request["operation_id"])
        assert (op.state, op.session_id, op.task_id, op.wg_id, op.org_id) == ("received", sid, TASK, WG, ORG)
        assert (op.pending_id, op.idempotency_key, op.local_error) == (request["pending_id"], "k1", None)
        assert op.vm_id == (await kit_.vm()).id
        assert op.requested_at == REQUESTED_AT

    run(rig, body)


def test_requests_of_sessions_not_on_this_vm_are_ignored(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env)
        await kit_.session()
        await kit_.journal(session_id(7), body_of())
        await kit_.journal(None, body_of())
        assert await count(env) == 0
        assert sum("foreign_session" in line for line in kit_.lines) == 2

    run(rig, body)


@pytest.mark.parametrize(
    "changes",
    [
        {"pending_id": "x"},
        {"operation_id": None},
        {"type": ""},
        {"type": "t" * 129},
        {"params": []},
        {"requested_at": 5},
        {"requested_at": "yesterday"},
        {"idempotency_key": ""},
        {"idempotency_key": 3},
        {"local_check": "maybe"},
        {"extra": 1},
    ],
)
def test_malformed_requests_are_skipped(rig: Rig, changes: dict[str, Any]) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env)
        sid = await kit_.session()
        await kit_.journal(sid, body_of(**changes))
        assert await count(env) == 0
        assert any("record_skipped" in line and "JournalRecordInvalid" in line for line in kit_.lines)

    run(rig, body)


def test_local_rejections_keep_a_well_formed_error() -> None:
    assert journal.local_error({}) is None
    assert journal.local_error({"local_check": "passed"}) is None
    assert journal.local_error({"local_check": "rejected"}) == {"code": "params_invalid"}
    assert journal.local_error({"local_check": "rejected", "local_error": {"code": "Bad Code"}}) == {
        "code": "params_invalid"
    }
    # the guest's message reaches the result event with the pointers (the incident of 2026-12-15)
    good = {"code": "params_invalid", "pointers": ["/params/repo"], "message": "The parameters do not match."}
    assert journal.local_error({"local_check": "rejected", "local_error": good}) == {
        "code": "params_invalid",
        "message": "The parameters do not match.",
        "pointers": ["/params/repo"],
    }
    # a message outside the contract is left out; a pointer outside it is left out alone
    mixed = {"code": "params_invalid", "pointers": [1, "no-slash", "/params/body"], "message": "non-ASCII ü"}
    assert journal.local_error({"local_check": "rejected", "local_error": mixed}) == {
        "code": "params_invalid",
        "pointers": ["/params/body"],
    }
    for pointers in ([], ["no-slash"], [1], "x", ["/" + "a" * 300]):
        error = {"code": "unknown_type", "pointers": pointers}
        assert journal.local_error({"local_check": "rejected", "local_error": error}) == {"code": "unknown_type"}
    with pytest.raises(JournalRecordInvalid):
        journal.local_error({"local_check": True})


# -- settings ------------------------------------------------------------------------------------------------------


def test_settings_parse_only_the_contract_shape() -> None:
    found = settings.parse({"repositories": [REPO], "protected_branches": ["main", "hot/*"], "pr_draft_default": False})
    assert found == WorkgroupSettings(frozenset({REPO}), ("main", "hot/*"), False)
    assert found.allows("Example-Org/Example-Repo")
    assert not found.allows("other/repo")
    # KOR-30: without a list every repository is allowed; unreadable stored settings allow none (fail closed)
    assert DEFAULTS.allows(REPO)
    assert not DEFAULTS.restricted
    assert UNREADABLE.restricted
    assert not UNREADABLE.allows(REPO)
    for bad in (
        {},
        {"repositories": [REPO], "protected_branches": [], "pr_draft_default": "yes"},
        {"repositories": ["Upper/Case"], "protected_branches": [], "pr_draft_default": True},
        {"repositories": REPO, "protected_branches": [], "pr_draft_default": True},
        {"repositories": [REPO] * 501, "protected_branches": [], "pr_draft_default": True},
        {"repositories": [], "protected_branches": ["a b"], "pr_draft_default": True},
        {"repositories": [], "protected_branches": [], "pr_draft_default": True, "x": 1},
    ):
        with pytest.raises(SettingsInvalid):
            settings.parse(bad)


def test_the_latest_verified_settings_event_wins(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env)
        async with env.pool.connection() as conn:
            assert await settings.load(conn, env.sync.storage_key, WG) == DEFAULTS
        await kit_.settings([REPO], ["main"], draft=False)
        await kit_.settings(["a/b", REPO], ["trunk"])
        async with env.pool.connection() as conn:
            found = await settings.load(conn, env.sync.storage_key, WG)
            assert found == WorkgroupSettings(frozenset({"a/b", REPO}), ("trunk",), True)
            # an older event never replaces a later one
            rows = await env.rows("SELECT event_id::text, author_sig, sealed FROM runner.workgroup_settings")
            event_id, sig, sealed = rows[0]
            stored = await settings.keep(
                conn, org_id=ORG, wg_id=WG, event_id=event_id, scope_seq=1, author_sig=sig, sealed=sealed
            )
            assert stored is False
        # the stored event is ciphertext, never the repository names
        assert REPO not in str(rows)

    run(rig, body)


OPEN = {"repositories": [], "protected_branches": [], "pr_draft_default": True, "unsigned_commits": True}
STRICT = {
    "repositories": [REPO],
    "protected_branches": ["main"],
    "pr_draft_default": True,
    "unsigned_commits": False,
    "merge_criteria": {"passed_verdicts": 1},
}
SIG = vectors.sig_pk("alice")
STRICT_SETTINGS = WorkgroupSettings(
    frozenset({REPO}), ("main",), True, merge_criteria=settings.MergeCriteria(passed_verdicts=1)
)


def settings_event(env: Any, label: str, ts: str, body: dict[str, Any]) -> dict[str, Any]:
    return seal(env.world.orgs[ORG], "alice", "settings.workgroup", label=label, body=body, ts=ts)


async def stored_settings(env: Any) -> tuple[WorkgroupSettings, list[Any]]:
    async with env.pool.connection() as conn:
        found = await settings.load(conn, env.sync.storage_key, WG)
    return found, await env.rows("SELECT event_id::text, scope_seq FROM runner.workgroup_settings")


def test_the_signed_time_orders_settings_events_not_their_scope_position(rig: Rig) -> None:
    async def body(env: Any) -> None:
        await setup(env)
        earlier = settings_event(env, "earlier", "2026-11-21T12:20:00.000Z", OPEN)
        later = settings_event(env, "later", "2026-11-21T12:40:00.000Z", STRICT)
        env.world.add_event(WG, 1, later)
        env.world.add_event(WG, 2, earlier)
        assert await pull(env) == 2
        found, rows = await stored_settings(env)
        assert found == STRICT_SETTINGS
        assert rows == [(later["header"]["id"], 1)]

    run(rig, body)


def test_an_earlier_settings_event_served_again_after_a_restart_changes_nothing(rig: Rig) -> None:
    async def body(env: Any) -> None:
        await setup(env)
        earlier = settings_event(env, "earlier", "2026-11-21T12:20:00.000Z", OPEN)
        later = settings_event(env, "later", "2026-11-21T12:40:00.000Z", STRICT)
        env.world.add_event(WG, 1, earlier)
        env.world.add_event(WG, 2, later)
        await pull(env)
        assert (await stored_settings(env))[0] == STRICT_SETTINGS
        env.context.inbox = None  # a new daemon: a new inbox that has handled no event yet
        env.world.add_event(WG, 3, earlier)
        assert await pull(env) == 1
        found, rows = await stored_settings(env)
        assert found == STRICT_SETTINGS
        assert rows == [(later["header"]["id"], 2)]

    run(rig, body)


def test_a_row_kept_by_the_scope_order_gives_way_to_the_next_later_signed_event(rig: Rig) -> None:
    async def body(env: Any) -> None:
        await setup(env)
        # the device handled `handled` (signed 12:30) at position 1, then the scope order kept `kept` (position 2),
        # although a writer whose clock was behind signed it at 12:20
        handled = settings_event(env, "handled", "2026-11-21T12:30:00.000Z", STRICT)
        env.world.add_event(WG, 1, handled)
        await pull(env)
        kept = settings_event(env, "kept", "2026-11-21T12:20:00.000Z", OPEN)
        env.world.add_event(WG, 2, kept)
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.workgroup_settings")
            stored = await settings.keep(
                conn, org_id=ORG, wg_id=WG, event_id=kept["header"]["id"], scope_seq=2, author_sig=SIG, sealed=kept
            )
        assert stored is True
        assert await pull(env) == 1  # position 2 is handled again: the row stays as it is
        found, rows = await stored_settings(env)
        assert found.repositories == frozenset()
        assert rows == [(kept["header"]["id"], 2)]
        # the next save of any writer is signed after the newest event it shows (`handled`) and replaces the row
        later = settings_event(env, "after", "2026-11-21T12:30:00.001Z", STRICT)
        env.world.add_event(WG, 3, later)
        await pull(env)
        found, rows = await stored_settings(env)
        assert found == STRICT_SETTINGS
        assert rows == [(later["header"]["id"], 3)]

    run(rig, body)


def test_settings_events_signed_at_the_same_time_are_ordered_by_event_id(rig: Rig) -> None:
    async def body(env: Any) -> None:
        await setup(env)
        ts = "2026-11-21T12:40:00.000Z"
        one, two = settings_event(env, "same-a", ts, OPEN), settings_event(env, "same-b", ts, STRICT)
        low, high = sorted((one, two), key=lambda sealed: uuid.UUID(sealed["header"]["id"]))
        env.world.add_event(WG, 1, high)
        env.world.add_event(WG, 2, low)
        await pull(env)
        assert (await stored_settings(env))[1] == [(high["header"]["id"], 1)]

    run(rig, body)


def test_a_settings_event_signed_ahead_of_its_receipt_is_refused_and_audited(rig: Rig) -> None:
    async def body(env: Any) -> None:
        await setup(env)
        kept = settings_event(env, "kept", "2026-11-21T12:20:00.000Z", STRICT)
        ahead = settings_event(env, "ahead", "9999-12-31T23:59:59.999Z", OPEN)
        env.world.add_event(WG, 1, kept, received_at="2026-11-21T12:20:00.000Z")
        env.world.add_event(WG, 2, ahead, received_at="2026-11-21T12:21:00.000Z")
        await pull(env)
        found, rows = await stored_settings(env)
        assert found == STRICT_SETTINGS
        assert rows == [(kept["header"]["id"], 1)]
        (audit,) = await env.audits()
        assert audit["detail"] == {"source": "setting", "code": "time_skew"}

    run(rig, body)


def test_a_row_kept_before_the_window_and_signed_far_ahead_gives_way_to_the_next_event(rig: Rig) -> None:
    async def body(env: Any) -> None:
        await setup(env)
        # a row the scope order kept before the window applied, signed far ahead of every clock
        ahead = settings_event(env, "ahead", "9999-12-31T23:59:59.999Z", OPEN)
        async with env.pool.connection() as conn:
            stored = await settings.keep(
                conn, org_id=ORG, wg_id=WG, event_id=ahead["header"]["id"], scope_seq=1, author_sig=SIG, sealed=ahead
            )
        assert stored is True
        env.world.add_event(WG, 1, ahead, received_at="2026-11-21T12:10:00.000Z")
        assert await pull(env) == 1  # position 1 is refused now (`time_skew`); the row stays until the next event
        assert (await stored_settings(env))[1] == [(ahead["header"]["id"], 1)]
        later = settings_event(env, "later", "2026-11-21T12:20:00.000Z", STRICT)
        env.world.add_event(WG, 2, later, received_at="2026-11-21T12:20:00.000Z")
        assert await pull(env) == 1
        found, rows = await stored_settings(env)
        assert found == STRICT_SETTINGS
        assert rows == [(later["header"]["id"], 2)]

    run(rig, body)


def test_the_signed_time_may_be_up_to_two_minutes_after_the_receipt() -> None:
    received = "2026-11-21T12:20:00.000Z"
    assert settings.signed_in_time("2026-11-21T12:22:00.000Z", received)
    assert not settings.signed_in_time("2026-11-21T12:22:00.001Z", received)
    assert settings.signed_in_time("2026-11-21T12:00:00.000Z", received)
    assert not settings.signed_in_time("2026-11-21T12:00:00.000Z", "yesterday")


def test_invalid_settings_events_are_refused_and_audited(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env)
        org = env.world.orgs[ORG]
        bad = {"repositories": ["x"], "protected_branches": [], "pr_draft_default": True}
        env.world.add_event(WG, 1, seal(org, "alice", "settings.workgroup", label="bad", body=bad))
        await pull(env)
        assert await env.rows("SELECT * FROM runner.workgroup_settings") == []
        (audit,) = await env.audits()
        assert audit["detail"] == {"source": "setting", "code": "settings_invalid"}
        assert kit_.pipeline is not None

    run(rig, body)


def test_stored_settings_that_no_longer_open_or_parse_allow_no_repository(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env)
        await kit_.settings([REPO])
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.workgroup_settings SET author_sig = %s", ("A" * 43,))
            assert await settings.load(conn, env.sync.storage_key, WG) == UNREADABLE
        # a stored body of the wrong shape (only possible by tampering with the store)
        org = env.world.orgs[ORG]
        sealed = seal(org, "alice", "settings.workgroup", label="odd", body={"repositories": "x"})
        from agent_runner.crypto.log import vectors as v  # noqa: PLC0415

        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.workgroup_settings")
            await settings.keep(
                conn, org_id=ORG, wg_id=WG, event_id=uuid7(), scope_seq=9, author_sig=v.sig_pk("alice"), sealed=sealed
            )
            assert await settings.load(conn, env.sync.storage_key, WG) == UNREADABLE

    run(rig, body)


async def _unopenable() -> None:
    # no header epoch: refused before any store access
    assert await open_stored(None, b"k", WG, {"header": {"epoch": "1"}}, "sig") is None  # type: ignore[arg-type]
    assert await open_stored(None, b"k", WG, "not an event", "sig") is None  # type: ignore[arg-type]


def test_open_stored_without_the_epoch_key(rig: Rig) -> None:
    async def body(env: Any) -> None:
        await setup(env)
        org = env.world.orgs[ORG]
        sealed = seal(org, "alice", "settings.workgroup", label="e9", epoch=9, key=bytes(32), body={})
        async with env.pool.connection() as conn:
            assert await open_stored(conn, env.sync.storage_key, WG, sealed, "x") is None

    run(rig, body)


# -- operation results -----------------------------------------------------------------------------------------


def result_event(kit_: OKit, seq: int, label: str, body: dict[str, Any], ref: str) -> None:
    org = kit_.env.world.orgs[ORG]
    kit_.env.world.add_event(WG, seq, seal(org, "rdev", "operation.result", label=label, body=body, ref=ref))


def test_verified_result_events_are_kept_once_per_author_and_the_first_counts(rig: Rig) -> None:
    """One row per operation and author (migration `0080_operation_result_per_event`): a second result of the same
    device is dropped, so the rows of an operation stay bounded; another device's result is kept beside it."""

    async def body(env: Any) -> None:
        kit_ = await setup(env)
        op = uuid7()
        result_event(
            kit_, 1, "r1", {"operation_id": op, "status": "succeeded", "dedupe_tag": TAG, "result": {"a": 1}}, op
        )
        result_event(
            kit_, 2, "r2", {"operation_id": op, "status": "succeeded", "dedupe_tag": TAG, "result": {"a": 2}}, op
        )
        await pull(env)
        async with env.pool.connection() as conn:
            found = await results.original_outcome(conn, env.sync.storage_key, op, wg_id=WG, tag=TAG)
        assert found == results.Outcome("succeeded", result={"a": 1})
        org = kit_.env.world.orgs[ORG]
        assert await env.rows("SELECT event_id::text FROM runner.operation_result") == [(pid(f"event/{org.label}/r1"),)]

    run(rig, body)


@pytest.mark.parametrize(
    ("result_body", "ref_same"),
    [
        ({"status": "succeeded", "result": {}}, False),  # ref names another operation
        ({"status": "succeeded"}, True),
        ({"status": "succeeded", "result": [], "x": 1}, True),
        ({"status": "failed", "error": {"code": "Bad"}}, True),
        ({"status": "failed", "error": {"code": "timeout"}, "result": {}}, True),
        ({"status": "pending"}, True),
        ({"status": "succeeded", "result": {}, "dedupe_tag": "not a tag"}, True),
        ({"status": "failed", "error": {"code": "timeout"}, "dedupe_tag": 7}, True),
    ],
)
def test_invalid_result_events_are_refused_and_audited(rig: Rig, result_body: dict[str, Any], ref_same: bool) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env)
        op = uuid7()
        result_event(kit_, 1, "bad", {"operation_id": op, **result_body}, op if ref_same else uuid7())
        await pull(env)
        assert await env.rows("SELECT * FROM runner.operation_result") == []
        (audit,) = await env.audits()
        assert audit["detail"] == {"source": "event", "code": "result_invalid"}

    run(rig, body)


def test_result_bodies_and_outcomes() -> None:
    op = "01930009-0000-7000-8000-000000000001"
    assert results.valid({"ref": op}, {"operation_id": op, "status": "expired", "error": {"code": "timeout"}})
    assert not results.valid({"ref": "x"}, {"operation_id": "x", "status": "failed", "error": {"code": "timeout"}})
    assert not results.valid({}, {"operation_id": op, "status": "failed", "error": {"code": "timeout"}})
    assert results.outcome_of({"operation_id": op, "status": "denied", "error": {"code": "rights_denied"}}) == (
        results.Outcome("denied", error={"code": "rights_denied"})
    )
    assert results.outcome_of({"operation_id": op, "status": "failed", "error": "timeout"}) is None
    # the dedupe tag is optional and, when present, exactly the b64u text of 32 bytes
    tagged = {"operation_id": op, "status": "succeeded", "dedupe_tag": TAG, "result": {"x": 1}}
    assert results.valid({"ref": op}, tagged)
    assert results.outcome_of(tagged) == results.Outcome("succeeded", result={"x": 1})
    failed = {"operation_id": op, "status": "failed", "dedupe_tag": TAG, "error": {"code": "timeout"}}
    assert results.outcome_of(failed) == results.Outcome("failed", error={"code": "timeout"})
    for bad in (None, 7, TAG[:-1], TAG + "A", TAG[:-1] + "B", TAG[:-1] + "="):
        assert results.outcome_of({**tagged, "dedupe_tag": bad}) is None


def test_original_outcomes_from_local_rows_and_stored_events(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env)
        sid = await kit_.session()
        op_id = await kit_.request(sid, "task.set_title", {"title": "x"})
        key = env.sync.storage_key
        scope: dict[str, Any] = {"wg_id": WG, "tag": TAG}
        async with env.pool.connection() as conn:
            await records.update(conn, op_id, dedupe_tag=TAG)
            assert await results.original_outcome(conn, key, op_id, **scope) is None  # received, nothing stored
            await records.update(conn, op_id, state="failed", error_code="timeout", retryable=True)
            assert await results.original_outcome(conn, key, op_id, **scope) == results.Outcome(
                "failed", error={"code": "timeout", "retryable": True}
            )
            await records.update(conn, op_id, state="succeeded", result={"x": 1})
            assert await results.original_outcome(conn, key, op_id, **scope) == results.Outcome(
                "succeeded", result={"x": 1}
            )
            # another request's tag, another workgroup, or a request without a tag: the hub's original is never used
            assert await results.original_outcome(conn, key, op_id, wg_id=WG, tag=OTHER_TAG) is None
            assert await results.original_outcome(conn, key, op_id, wg_id=uuid7(), tag=TAG) is None
            assert await results.original_outcome(conn, key, op_id, wg_id=WG, tag=None) is None
            await records.update(conn, op_id, state="executing")
        # an executing local row falls back to a stored result event (another device finished it)
        result_event(
            kit_, 1, "r9", {"operation_id": op_id, "status": "succeeded", "dedupe_tag": TAG, "result": {"y": 2}}, op_id
        )
        await pull(env)
        async with env.pool.connection() as conn:
            assert await results.original_outcome(conn, key, op_id, **scope) == results.Outcome(
                "succeeded", result={"y": 2}
            )
            await conn.execute("UPDATE runner.operation_result SET author_sig = %s", ("A" * 43,))
            assert await results.original_outcome(conn, key, op_id, **scope) is None

    run(rig, body)


def test_a_stored_result_counts_only_with_the_requests_tag(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env)
        key = env.sync.storage_key
        tagged, other, untagged = uuid7(), uuid7(), uuid7()
        result_event(
            kit_, 1, "t1", {"operation_id": tagged, "status": "succeeded", "dedupe_tag": TAG, "result": {}}, tagged
        )
        result_event(
            kit_, 2, "t2", {"operation_id": other, "status": "succeeded", "dedupe_tag": OTHER_TAG, "result": {}}, other
        )
        result_event(kit_, 3, "t3", {"operation_id": untagged, "status": "succeeded", "result": {}}, untagged)
        await pull(env)
        assert len(await env.rows("SELECT * FROM runner.operation_result")) == 3  # all kept: valid results
        async with env.pool.connection() as conn:
            found = [
                await results.original_outcome(conn, key, op, wg_id=WG, tag=TAG) for op in (tagged, other, untagged)
            ]
        assert found == [results.Outcome("succeeded", result={}), None, None]

    run(rig, body)


def test_records_refuse_unknown_columns_and_states(rig: Rig) -> None:
    async def body(env: Any) -> None:
        await setup(env)
        async with env.pool.connection() as conn:
            choices: list[dict[str, object]] = [{"params": {}}, {}, {"state": "lost"}]
            for fields in choices:
                with pytest.raises(ValueError, match=r"not updatable|unknown operation state"):
                    await records.update(conn, uuid7(), **fields)
            assert await records.get(conn, uuid7()) is None

    run(rig, body)


def test_pending_work_lists_open_and_unanswered_operations(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env)
        sid = await kit_.session()
        received = await kit_.request(sid, "task.set_title", {"title": "a"})
        answered = await kit_.request(sid, "task.set_title", {"title": "b"})
        old = await kit_.request(sid, "task.set_title", {"title": "c"})
        duplicate = await kit_.request(sid, "task.set_title", {"title": "d"})
        async with env.pool.connection() as conn:
            await records.update(conn, answered, state="succeeded", answer={"x": 1}, answered_at=kit_.pipeline.now())
            await records.update(conn, old, state="succeeded", answer={"x": 1})
            await records.update(conn, duplicate, state="duplicate")
        await kit_.age(old, 3600)
        async with env.pool.connection() as conn:
            assert await records.pending_work(conn, 900) == [received, duplicate]

    run(rig, body)


def commit_result(sha: str, **extra: Any) -> dict[str, Any]:
    """A `github.commit` result of the contract's shape (`result_github_commit`)."""
    return {"commit_sha": sha, "parent_sha": "0" * 40, "tree_sha": "1" * 40, "files_changed": 1, **extra}


def rebase_result(sha: str, commits: Any, **extra: Any) -> dict[str, Any]:
    """A `github.rebase` result of the contract's shape (`result_github_rebase`)."""
    return {
        "branch": "feat",
        "onto": "develop",
        "upstream": "example-org/example-repo",
        "old_sha": "2" * 40,
        "new_sha": sha,
        "base_sha": "3" * 40,
        "commits": commits,
        "up_to_date": commits == 0,
        "url": "https://github.example/example-user/example-repo/tree/feat",
        **extra,
    }


def checkout_result(sha: str) -> dict[str, Any]:
    """A `github.checkout` result: it names the commit it downloaded, which the task did not create."""
    return {"bytes": 10, "commit_sha": sha, "dir": "repos/example-org/example-repo", "files": 3, "repo": REPO}


def test_task_commits(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env)
        sid = await kit_.session()
        op_id = await kit_.request(sid, "github.commit", {})
        rebased = await kit_.request(sid, "github.rebase", {})
        idle = await kit_.request(sid, "github.rebase", {})
        checkout = await kit_.request(sid, "github.checkout", {})
        async with env.pool.connection() as conn:
            assert await records.task_commits(conn, TASK) == set()
            await records.update(conn, op_id, state="succeeded", result=commit_result("f" * 40))
            await records.update(conn, rebased, state="succeeded", result=rebase_result("e" * 40, 2))
            # a rebase that wrote nothing names the old head, never a commit of its own
            await records.update(conn, idle, state="succeeded", result=rebase_result("d" * 40, 0))
            # never a commit of the task, also when it succeeded
            await records.update(conn, checkout, state="succeeded", result=checkout_result("c" * 40))
            assert await records.task_commits(conn, TASK) == {"f" * 40, "e" * 40}

    run(rig, body)


def test_created_commit_names_only_commits_the_operation_wrote() -> None:
    commit = "github.commit"
    assert records.created_commit(commit, commit_result("a" * 40)) == "a" * 40
    assert records.created_commit(commit, commit_result("a" * 40, fork="u/r", merge_parent="4" * 40)) == "a" * 40
    assert records.created_commit(commit, commit_result(5)) is None  # type: ignore[arg-type]
    assert records.created_commit("github.rebase", rebase_result("b" * 40, 1)) == "b" * 40
    assert records.created_commit("github.rebase", rebase_result("b" * 40, 1, written=[])) == "b" * 40
    assert records.created_commit("github.rebase", rebase_result("b" * 40, 0)) is None
    assert records.created_commit("github.rebase", rebase_result("b" * 40, True)) is None
    assert records.created_commit("github.rebase", {"new_sha": "b" * 40}) is None
    # another type never names a commit of the task
    assert records.created_commit("github.checkout", checkout_result("c" * 40)) is None


def test_a_result_shows_its_type_by_its_shape() -> None:
    commit = "github.commit"
    assert records.shaped(commit, commit_result("a" * 40))
    assert records.shaped(commit, commit_result("a" * 40, fork="u/r", merge_parent="4" * 40))
    assert records.shaped("github.rebase", rebase_result("b" * 40, 1, written=[]))
    # a checkout called a commit, a key missing or added, another type
    assert not records.shaped(commit, checkout_result("c" * 40))
    assert not records.shaped(commit, {"commit_sha": "c" * 40})
    assert not records.shaped(commit, commit_result("c" * 40, repo=REPO))
    assert not records.shaped("github.rebase", commit_result("c" * 40))
    assert not records.shaped("github.checkout", checkout_result("c" * 40))


def test_the_result_shapes_are_the_contract_s() -> None:
    """`records.RESULT_KEYS` follows `contracts/ops/objects.json`; no other result there has any of these shapes."""
    objects = json.loads((CONTRACTS / "ops" / "objects.json").read_text(encoding="utf-8"))["$defs"]
    for op_type, (required, optional) in records.RESULT_KEYS.items():
        found = objects["result_" + op_type.replace(".", "_")]
        assert found["additionalProperties"] is False
        assert set(found["required"]) == set(required)
        assert set(found["properties"]) - set(found["required"]) == set(optional)
    for op_type, (required, _optional) in records.RESULT_KEYS.items():
        own = "result_" + op_type.replace(".", "_")
        others = [value for name, value in objects.items() if name.startswith("result_") and name != own]
        assert not any(required <= set(value.get("properties", {})) for value in others), op_type


OTHER_TASK = "01930009-0000-7000-8000-0000000000aa"


def remote_result(
    kit_: OKit, seq: int, outcome: dict[str, Any], *, task: str = TASK, second: int = 0, event_id: str = ""
) -> str:
    """The verified `operation.result` event another device of the workgroup wrote for one of its operations (the
    signed header names `task`), signed at `second`; the operation's ID."""
    org = kit_.env.world.orgs[ORG]
    op = uuid7()
    body = {"operation_id": op, **outcome}
    ts = f"2026-11-21T12:30:{second:02}.000Z"
    named: dict[str, Any] = {"ref": op, "task": task, "event_id": event_id}
    kit_.env.world.add_event(WG, seq, seal(org, "rdev", "operation.result", label=f"r{seq}", body=body, ts=ts, **named))
    return op


async def event_of(env: Any, operation_id: str) -> str:
    rows = await env.rows("SELECT event_id::text FROM runner.operation_result WHERE operation_id = %s", operation_id)
    return str(rows[0][0])


def succeeded(result: dict[str, Any]) -> dict[str, Any]:
    return {"status": "succeeded", "result": result}


def test_task_commits_follow_the_task_to_another_device(rig: Rig) -> None:
    """A session that moved devices: its commits and rebases ran on the old device, so this device holds no row of
    them; the hub's registration names them (`attested`) and the kept result events name the commits."""

    async def body(env: Any) -> None:
        kit_ = await setup(env)
        commit = remote_result(kit_, 1, succeeded(commit_result("a" * 40)))
        rebase = remote_result(kit_, 2, succeeded(rebase_result("b" * 40, 2)))
        idle = remote_result(kit_, 3, succeeded(rebase_result("c" * 40, 0)))
        checkout = remote_result(kit_, 4, succeeded(checkout_result("d" * 40)))
        failed = remote_result(kit_, 5, {"status": "failed", "error": {"code": "timeout"}})
        other = remote_result(kit_, 6, succeeded(commit_result("e" * 40)), task=OTHER_TASK)
        relabelled = remote_result(kit_, 7, succeeded(checkout_result("f" * 40)))
        await pull(env)
        key = env.sync.storage_key
        ops = [
            (commit, "github.commit"),
            (rebase, "github.rebase"),
            (idle, "github.rebase"),
            (checkout, "github.checkout"),  # a checkout names a commit it did not create
            (failed, "github.commit"),
            (other, "github.commit"),  # the hub names it for this task, the signed header for another one
            (relabelled, "github.commit"),  # a hub that calls a checkout a commit: the signed shape says otherwise
        ]
        attested = [records.Attested(op, op_type, await event_of(env, op)) for op, op_type in ops]
        async with env.pool.connection() as conn:
            found = await results.task_commits(conn, TASK, wg_id=WG, storage_key=key, attested=attested)
            assert found == {"a" * 40, "b" * 40}
            # result events alone attribute nothing: a device of the workgroup cannot make a commit the task's own
            assert await results.task_commits(conn, TASK, wg_id=WG, storage_key=key) == set()
            # the hub must name exactly the kept event of the operation, in the task's workgroup
            wrong = [records.Attested(commit, "github.commit", await event_of(env, rebase))]
            assert await results.task_commits(conn, TASK, wg_id=WG, storage_key=key, attested=wrong) == set()
            # two attested operations with each other's events: neither pair is a kept one
            crossed = [
                records.Attested(commit, "github.commit", await event_of(env, rebase)),
                records.Attested(rebase, "github.rebase", await event_of(env, commit)),
            ]
            assert await results.task_commits(conn, TASK, wg_id=WG, storage_key=key, attested=crossed) == set()
            assert await results.task_commits(conn, TASK, wg_id=WG_OTHER, storage_key=key, attested=attested) == set()
            # a stored result that no longer opens counts for nothing
            await conn.execute("UPDATE runner.operation_result SET author_sig = %s", ("A" * 43,))
            assert await results.task_commits(conn, TASK, wg_id=WG, storage_key=key, attested=attested) == set()

    run(rig, body)


def test_a_stored_result_must_name_its_own_operation(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env)
        first = remote_result(kit_, 1, succeeded(commit_result("a" * 40)))
        second = remote_result(kit_, 2, succeeded(commit_result("b" * 40)))
        await pull(env)
        event = await event_of(env, first)
        async with env.pool.connection() as conn:
            # only by tampering with the store: the sealed result of one operation filed under the other
            await conn.execute("DELETE FROM runner.operation_result WHERE operation_id = %s", (second,))
            await conn.execute("UPDATE runner.operation_result SET operation_id = %s", (second,))
            attested = [records.Attested(second, "github.commit", event)]
            found = await results.task_commits(
                conn, TASK, wg_id=WG, storage_key=env.sync.storage_key, attested=attested
            )
            assert found == set()

    run(rig, body)


def test_own_commits_ask_the_hub_only_for_a_commit_this_device_does_not_know(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env)
        sid = await kit_.session()
        local = await kit_.request(sid, "github.commit", {})
        remote = remote_result(kit_, 1, succeeded(commit_result("a" * 40)))
        await pull(env)
        asked: list[tuple[str, tuple[str, ...]]] = []
        answer = [records.Attested(remote, "github.commit", await event_of(env, remote))]

        async def hub(_context: Any, task_id: str, types: Any) -> list[records.Attested]:
            asked.append((task_id, tuple(types)))
            return answer

        monkeypatch.setattr(device_api, "succeeded_operations", hub)
        async with env.pool.connection() as conn:
            await records.update(conn, local, state="succeeded", result=commit_result("f" * 40))
        key = env.sync.storage_key
        mine = await results.own_commits(None, env.pool, TASK, wg_id=WG, storage_key=key, needed="f" * 40)
        assert (mine, asked) == ({"f" * 40}, [])  # known here: no hub read
        mine = await results.own_commits(None, env.pool, TASK, wg_id=WG, storage_key=key, needed="a" * 40)
        assert mine == {"f" * 40, "a" * 40}
        assert asked == [(TASK, records.TASK_COMMIT_TYPES)]
        answer.clear()  # the hub answers nothing (unreachable, refused): this device's own commits only
        assert await results.own_commits(None, env.pool, TASK, wg_id=WG, storage_key=key) == {"f" * 40}

    run(rig, body)


def test_the_result_of_a_commit_comes_from_this_device_or_from_the_attested_one(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`results.commit_result` (#2596): this device's row without a hub read, else the signed result of the device that
    made the commit; None for a rebase's commit, a commit no event names, and a hub that answers nothing."""

    async def body(env: Any) -> None:
        kit_ = await setup(env)
        sid = await kit_.session()
        local = await kit_.request(sid, "github.commit", {})
        merge = {**commit_result("a" * 40), "merge_parent": "b" * 40}
        remote = remote_result(kit_, 1, succeeded(merge))
        rebase = remote_result(kit_, 2, succeeded(rebase_result("c" * 40, 2)))
        await pull(env)
        asked: list[tuple[str, tuple[str, ...]]] = []
        ops = [(remote, "github.commit"), (rebase, "github.rebase")]
        answer = [records.Attested(op, op_type, await event_of(env, op)) for op, op_type in ops]

        async def hub(_context: Any, task_id: str, types: Any) -> list[records.Attested]:
            asked.append((task_id, tuple(types)))
            return answer

        monkeypatch.setattr(device_api, "succeeded_operations", hub)
        own = {**commit_result("f" * 40), "fork": "u/r"}
        async with env.pool.connection() as conn:
            await records.update(conn, local, state="succeeded", result=own)

        async def found(sha: str) -> dict[str, Any] | None:
            return await results.commit_result(None, env.pool, TASK, sha, wg_id=WG, storage_key=env.sync.storage_key)

        assert (await found("f" * 40), asked) == (own, [])  # known here: no hub read
        assert await found("a" * 40) == merge
        assert asked == [(TASK, ("github.commit",))]
        assert await found("c" * 40) is None
        assert await found("d" * 40) is None
        answer.clear()
        assert await found("a" * 40) is None

    run(rig, body)


def test_a_commit_is_named_by_no_operation_only_when_the_whole_history_was_read(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`results.commit_result` with `whole`: a hub that does not answer and a result that is not here are `Unread`,
    never a commit the task did not make; a commit that was found needs no other result."""

    async def body(env: Any) -> None:
        kit_ = await setup(env)
        remote = remote_result(kit_, 1, succeeded(commit_result("a" * 40)))
        await pull(env)
        every: list[records.Attested] | None = None

        async def hub(_context: Any, _task_id: str, types: Any) -> list[records.Attested] | None:
            assert tuple(types) == ("github.commit",)
            return every

        monkeypatch.setattr(device_api, "task_operations", hub)

        async def found(sha: str) -> dict[str, Any] | None:
            key = env.sync.storage_key
            return await results.commit_result(None, env.pool, TASK, sha, wg_id=WG, storage_key=key, whole=True)

        with pytest.raises(results.Unread):
            await found("a" * 40)
        every = [records.Attested(remote, "github.commit", await event_of(env, remote))]
        assert await found("a" * 40) == commit_result("a" * 40)
        assert await found("b" * 40) is None
        every.append(records.Attested(uuid7(), "github.commit", uuid7()))
        assert await found("a" * 40) == commit_result("a" * 40)
        with pytest.raises(results.Unread):
            await found("b" * 40)

    run(rig, body)


def push_result(branch: str, where: str, **extra: Any) -> dict[str, Any]:
    """A `github.push` result of the contract's shape (`result_github_push`) of `branch` in the repository `where`."""
    return {"branch": branch, "sha": "a" * 40, "url": f"https://github.example/{where}/tree/{branch}", **extra}


async def unpushed_rest(env: Any, sid: str, commit: str) -> None:
    """The session made `commit` here with `github.commit`, never pushed it, and ended with that answer."""
    async with env.pool.connection() as conn:
        await gittree.record_checkout(conn, sid, gittree.Base("repos/r", REPO, "0" * 40, "main", {}))
        assert await gittree.record_commit(
            conn, sid, directory="repos/r", repo=REPO, branch="work", parent="0" * 40, commit=commit, entries=[]
        )
        await conn.execute(
            "INSERT INTO runner.context_session (session_id, task_id, org_id, wg_id, turn_ended, workspace_state,"
            " last_at) SELECT id, task_id, org_id, wg_id, true, 'git_unsaved', now() FROM runner.session WHERE id = %s",
            (sid,),
        )
        await conn.execute("UPDATE runner.session SET state = 'stopped' WHERE id = %s", (sid,))


@pytest.mark.parametrize(
    ("task", "vm_state", "after"),
    [
        (TASK, "running", (True, True, "git_unsaved")),  # asked again; the answer stays until the new one
        (TASK, "stopped", (True, False, None)),  # unknown until the VM runs, and no request keeps the VM
        (OTHER_TASK, "running", (False, False, "git_unsaved")),
    ],
)
def test_a_push_on_another_device_saves_the_commits_made_here(
    rig: Rig, task: str, vm_state: str, after: tuple[bool, bool, str | None]
) -> None:
    """ADR-4681 section 8: the task moved to another device, which went on from the commit made here and pushed. Red
    before: nobody told this device, so the earlier session held its task until its VM was deleted."""

    async def body(env: Any) -> None:
        kit_ = await setup(env)
        sid = await kit_.session()
        await unpushed_rest(env, sid, "c" * 40)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = %s", (vm_state,))
        checked = {"verified": True, "reason": "valid"}
        commits = [{"sha": sha * 40, "verification": checked} for sha in "ac"]
        remote_result(kit_, 1, succeeded(push_result("work", REPO, commits=commits)), task=task)
        rounds = Rounds(env.pool.conninfo)
        with pytest.MonkeyPatch.context() as patched:
            patched.setattr(context_env, "existing", lambda _context: rounds)
            await pull(env)
        # the export loop runs once the result is committed, not up to 15 seconds later; it finds what is due by then
        assert rounds.due == [{sid} if after[1] else set()]
        rows = await env.rows(
            "SELECT t.pushed, c.due_at IS NOT NULL, c.workspace_state FROM runner.context_session c"
            " JOIN runner.git_tree t ON t.session_id = c.session_id AND t.commit_sha = %s",
            "c" * 40,
        )
        assert rows == [after]

    run(rig, body)


def test_only_the_result_of_a_push_names_pushed_commits() -> None:
    made = push_result("work", REPO, commits=[{"sha": "c" * 40}, "x", {"sha": 7}])
    ref: dict[str, object] = {"ref": OTHER_TASK, "task": TASK}

    def found(header: dict[str, object], outcome: dict[str, Any]) -> results.Pushed | None:
        return results.pushed(header, {"operation_id": OTHER_TASK, **outcome})

    assert found(ref, succeeded(made)) == results.Pushed(TASK, "work", frozenset({"a" * 40, "c" * 40}))
    assert found(ref, succeeded(push_result("work", REPO))) == results.Pushed(TASK, "work", frozenset({"a" * 40}))
    assert found({"ref": OTHER_TASK}, succeeded(made)) is None  # no task
    assert found({**ref, "task": ""}, succeeded(made)) is None
    assert found(ref, succeeded(commit_result("a" * 40))) is None
    assert found(ref, succeeded({**made, "branch": 7})) is None
    assert found(ref, {"status": "failed", "error": {"code": "timeout"}}) is None


def ended(at: int) -> str:
    """The ID of an `operation.result` event of an operation that ended at `at`."""
    return f"01940000-{at:04x}-7000-8000-000000000000"


def test_where_a_branch_was_written_last_is_read_on_whichever_device_it_was(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`results.branch_fork`: the newest write of the branch counts, this device's or an attested push of another one.
    A session that came back to this device (A, B, A) finds older rows here."""

    async def body(env: Any) -> None:
        kit_ = await setup(env)
        sid = await kit_.session()
        repo = "Example-Org/Example-Repo"
        forked = {"fork": "octo-user/example-repo", "fork_of": repo}
        there, here = push_result("work", "octo-user/example-repo", **forked), push_result("work", repo)
        pushes = [
            there,
            push_result("back", "octo-user/example-repo", **forked),
            push_result("back", repo, commits=[], before=None, boundaries=None, base=None),
            push_result("else", "octo-user/other", fork="octo-user/other", fork_of="example-org/other"),
            # the same bare name of another owner, each newer than the branch of this repository
            push_result("twin", repo),
            push_result(
                "twin", "octo-user/example-repo", fork="octo-user/example-repo", fork_of="other-org/example-repo"
            ),
            push_result("twin", "other-org/example-repo"),
            push_result("mine", "octo-user/example-repo-1", fork="octo-user/example-repo-1", fork_of=repo.lower()),
            push_result("older", repo),
            push_result("older", "octo-user/example-repo", fork="octo-user/example-repo"),
        ]
        remote = [
            remote_result(kit_, seq, succeeded(made), event_id=ended(seq * 16)) for seq, made in enumerate(pushes, 1)
        ]
        await pull(env)
        every: list[records.Attested] | None = [
            records.Attested(op, "github.push", await event_of(env, op)) for op in remote
        ]

        async def hub(_context: Any, _task_id: str, types: Any) -> list[records.Attested] | None:
            assert tuple(types) == ("github.push",)
            return every

        monkeypatch.setattr(device_api, "task_operations", hub)

        async def found(branch: str) -> tuple[bool, str] | None:
            key = env.sync.storage_key
            return await results.branch_fork(None, env.pool, TASK, repo, branch, wg_id=WG, storage_key=key)

        async def local(result: dict[str, Any], at: int) -> records.Attested:
            op = await kit_.request(sid, "github.push", {"repo": repo.lower(), "branch": "work"})
            async with env.pool.connection() as conn:
                await records.update(conn, op, state="succeeded", result=result, result_event_id=ended(at))
            return records.Attested(op, "github.push", ended(at))

        # each with the event of the write that decided
        assert await found("work") == (True, ended(1 * 16))
        assert await found("back") == (False, ended(3 * 16))  # its newest push went to the repository
        assert await found("else") is None  # another repository
        assert await found("twin") == (False, ended(5 * 16))  # neither push for the other owner's repository decides
        assert await found("mine") == (True, ended(8 * 16))  # the fork has a name of its own
        with pytest.raises(results.Unread):  # a runner of before `fork_of`: a fork of which repository?
            await found("older")
        assert await found("none") is None

        assert every is not None
        every.append(await local(here, 1))
        assert await found("work") == (True, ended(1 * 16))  # pushed here first, then on the other device
        every.append(await local(here, 100))
        assert await found("work") == (False, ended(100))  # and here again, without an event of this device to open
        unread = records.Attested(uuid7(), "github.push", ended(90))
        every.append(unread)
        assert await found("work") == (False, ended(100))  # older than this device's: it changes nothing
        every[-1] = records.Attested(unread.operation_id, "github.push", ended(200))
        with pytest.raises(results.Unread):  # the newest, and nobody knows of which branch
            await found("work")
        every = None
        with pytest.raises(results.Unread):  # the hub does not answer
            await found("work")

    run(rig, body)


def pull_result(number: int, url: str | None = None, **extra: Any) -> dict[str, Any]:
    """A `github.create_pull_request` result of the contract's shape (`result_github_create_pull_request`)."""
    return {
        "number": number,
        "url": url or f"https://github.example/{REPO}/pull/{number}",
        "id": 77,
        "draft": True,
        **extra,
    }


def test_task_pulls_on_this_device_and_from_the_hub(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-552 (`github.rerun`): the pull requests the task opened or found, here - succeeded, or a duplicate whose
    original with its dedupe tag succeeded - and, with `hub`, those the hub registered for it on another device (the
    repository from the signed result's URL)."""

    async def body(env: Any) -> None:
        kit_ = await setup(env)
        sid = await kit_.session()
        params = {"repo": "Example-Org/Example-Repo", "head": "feat", "base": "develop", "title": "T"}
        opened = await kit_.request(sid, "github.create_pull_request", params)
        found = await kit_.request(sid, "github.create_pull_request", {**params, "repo": "example-org/other"})
        again = await kit_.request(sid, "github.create_pull_request", {**params, "repo": "example-org/third"})
        lost = await kit_.request(sid, "github.create_pull_request", {**params, "repo": "example-org/fourth"})
        failed = await kit_.request(sid, "github.create_pull_request", {**params, "repo": "example-org/fifth"})
        unknown = uuid7()
        async with env.pool.connection() as conn:
            await records.update(conn, opened, state="succeeded", result=pull_result(5))
            await records.update(conn, found, state="succeeded", result=pull_result(6, existing=True), dedupe_tag=TAG)
            # a duplicate takes its tagged original's pull request; one whose original is not known names none
            await records.update(conn, again, state="duplicate", duplicate_of=found, dedupe_tag=TAG)
            await records.update(conn, lost, state="duplicate", duplicate_of=unknown)
            await records.update(conn, failed, state="failed", error_code="not_found")
        remote = remote_result(kit_, 1, succeeded(pull_result(8, f"https://github.example/{REPO}/pull/8", fork="u/r")))
        wrong_number = remote_result(kit_, 2, succeeded(pull_result(9, f"https://github.example/{REPO}/pull/10")))
        not_a_pull = remote_result(kit_, 3, succeeded(pull_result(11, f"https://github.example/{REPO}/issues/11")))
        await pull(env)
        attested = [
            records.Attested(op, "github.create_pull_request", await event_of(env, op))
            for op in (remote, wrong_number, not_a_pull)
        ]
        asked: list[tuple[str, tuple[str, ...]]] = []

        async def hub(_context: Any, task_id: str, types: Any) -> list[records.Attested]:
            asked.append((task_id, tuple(types)))
            return attested

        monkeypatch.setattr(device_api, "succeeded_operations", hub)
        key = env.sync.storage_key
        here = {("example-org/example-repo", 5), ("example-org/other", 6), ("example-org/third", 6)}
        assert await results.task_pulls(None, env.pool, TASK, wg_id=WG, storage_key=key) == here
        assert asked == []
        every = await results.task_pulls(None, env.pool, TASK, wg_id=WG, storage_key=key, hub=True)
        assert every == here | {(REPO, 8)}
        assert asked == [(TASK, ("github.create_pull_request",))]

    run(rig, body)


def verdict_result(head: str, outcome: str = "passed", *, number: int = 1) -> dict[str, Any]:
    """A `review.verdict` result of the contract's shape (`result_review_verdict`)."""
    return {
        "verdict_id": uuid7(),
        "repo": "Example-Org/Example-Repo",
        "number": number,
        "head_sha": head,
        "outcome": outcome,
        "profile": "review",
    }


def test_task_verdicts_come_from_every_device_of_the_workgroup(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """Second live test of the coordinator mode (2026-12-21): `github.list_reviews` listed no verdict of head `bf04fbf`
    although two were recorded - by review subagents on another device. The task's verdicts of any device come from
    the hub's registration and the kept signed results, with the session and time of their headers; a result of
    another shape, of another task or a failed one counts for nothing and makes the list incomplete, as a hub that
    cannot be read does (Review 1 of #1947 on 429f29c: never a silent gap); a hub that registered none is complete."""

    async def body(env: Any) -> None:
        kit_ = await setup(env)
        first = remote_result(kit_, 1, succeeded(verdict_result("a" * 40)))
        second = remote_result(kit_, 2, succeeded(verdict_result("a" * 40, "rejected", number=2)))
        other = remote_result(kit_, 3, succeeded(verdict_result("b" * 40)), task=OTHER_TASK)
        relabelled = remote_result(kit_, 4, succeeded(commit_result("c" * 40)))
        failed = remote_result(kit_, 5, {"status": "failed", "error": {"code": "timeout"}})
        await pull(env)
        attested = [
            records.Attested(op, "review.verdict", await event_of(env, op))
            for op in (second, first, other, relabelled, failed)
        ]
        asked: list[tuple[str, tuple[str, ...]]] = []
        answer: list[list[records.Attested] | None] = [attested]

        async def hub(_context: Any, task_id: str, types: Any) -> list[records.Attested] | None:
            asked.append((task_id, tuple(types)))
            return answer[0]

        monkeypatch.setattr(device_api, "task_operations", hub)
        key = env.sync.storage_key
        verdicts = await results.task_verdicts(None, env.pool, TASK, wg_id=WG, storage_key=key)
        found = verdicts.found
        assert asked == [(TASK, ("review.verdict",))]
        assert sorted(item.operation_id for item in found) == sorted([first, second])
        assert [(item.at, item.operation_id) for item in found] == sorted(
            (item.at, item.operation_id) for item in found
        )
        outcomes = {item.operation_id: (item.result["head_sha"], item.result["outcome"]) for item in found}
        assert outcomes == {first: ("a" * 40, "passed"), second: ("a" * 40, "rejected")}
        assert all(item.type == "review.verdict" and item.at for item in found)
        assert not verdicts.complete  # three registered verdicts did not open as the task's verdicts
        answer[0] = attested[:2]  # only the two that open: complete
        assert await results.task_verdicts(None, env.pool, TASK, wg_id=WG, storage_key=key) == results.TaskVerdicts(
            found, complete=True
        )
        # more registered verdicts than are read (Review 1 of #1947 on 0482dd2): the newest are read, never silently
        monkeypatch.setattr(results, "VERDICTS_READ", 1)
        cut = await results.task_verdicts(None, env.pool, TASK, wg_id=WG, storage_key=key)
        assert ([item.operation_id for item in cut.found], cut.complete) == ([first], False)
        monkeypatch.setattr(results, "VERDICTS_READ", 1000)
        answer[0] = []  # the hub registered none: complete and empty
        empty = results.TaskVerdicts([], complete=True)
        assert await results.task_verdicts(None, env.pool, TASK, wg_id=WG, storage_key=key) == empty
        answer[0] = None  # the hub cannot be read (unreachable, refused): empty and incomplete, never silent
        unread = results.TaskVerdicts([], complete=False)
        assert await results.task_verdicts(None, env.pool, TASK, wg_id=WG, storage_key=key) == unread

    run(rig, body)


def test_a_duplicate_s_original_counts_for_task_pulls_only_with_the_duplicate_s_tag(rig: Rig) -> None:
    """#592 for `task_pulls`: a duplicate's original names the task's pull request only when it carries the dedupe
    tag of the duplicate (local row or stored result event, in the duplicate's workgroup), as in the pipeline."""

    async def body(env: Any) -> None:
        kit_ = await setup(env)
        sid = await kit_.session()
        params = {"head": "feat", "base": "develop", "title": "T"}

        async def request(repo: str) -> str:
            return await kit_.request(sid, "github.create_pull_request", {**params, "repo": repo})

        tagged, untagged = await request("example-org/a"), await request("example-org/b")
        same, other, bare = (
            await request("example-org/a"),
            await request("example-org/b"),
            # a repository of its own: counted wrongly, the untagged duplicate would add ("example-org/e", 5)
            await request("example-org/e"),
        )
        remote_same, remote_other = await request("example-org/c"), await request("example-org/d")
        stored_same = remote_result(kit_, 1, {**succeeded(pull_result(7)), "dedupe_tag": TAG}, task=OTHER_TASK)
        stored_other = remote_result(kit_, 2, {**succeeded(pull_result(8)), "dedupe_tag": OTHER_TAG}, task=OTHER_TASK)
        await pull(env)
        async with env.pool.connection() as conn:
            # originals of another task (dedupe spans the workgroup): only the duplicates belong to this task
            for op, number, tag in ((tagged, 5, TAG), (untagged, 6, OTHER_TAG)):
                await records.update(conn, op, state="succeeded", result=pull_result(number), dedupe_tag=tag)
                await conn.execute("UPDATE runner.operation SET task_id = %s WHERE id = %s", (OTHER_TASK, op))
            # a duplicate whose original carries its tag, one whose original carries another, one without a tag
            await records.update(conn, same, state="duplicate", duplicate_of=tagged, dedupe_tag=TAG)
            await records.update(conn, other, state="duplicate", duplicate_of=untagged, dedupe_tag=TAG)
            await records.update(conn, bare, state="duplicate", duplicate_of=tagged)
            # the same for an original that ran on another device (its stored `operation.result`)
            await records.update(conn, remote_same, state="duplicate", duplicate_of=stored_same, dedupe_tag=TAG)
            await records.update(conn, remote_other, state="duplicate", duplicate_of=stored_other, dedupe_tag=TAG)
        key = env.sync.storage_key
        found = await results.task_pulls(None, env.pool, TASK, wg_id=WG, storage_key=key)
        assert found == {("example-org/a", 5), ("example-org/c", 7)}

    run(rig, body)


def test_the_hub_s_succeeded_operations_of_a_task(monkeypatch: pytest.MonkeyPatch) -> None:
    event = "01930009-0000-7000-8000-0000000000e1"
    rows: list[object] = [
        {"id": OTHER_TASK, "type": "github.commit", "state": "succeeded", "result_event_id": event},
        {"id": OTHER_TASK, "type": "github.commit", "state": "failed", "result_event_id": event},
        {"id": OTHER_TASK, "type": "github.checkout", "state": "succeeded", "result_event_id": event},
        {"id": OTHER_TASK, "type": "github.commit", "state": "succeeded", "result_event_id": None},
        {"id": "x", "type": "github.commit", "state": "succeeded", "result_event_id": event},
        "not a row",
    ]
    oldest = {"id": TASK, "type": "github.commit", "state": "succeeded", "result_event_id": event}
    answers: list[Any] = [
        {"task": {"task_id": TASK}, "operations": rows},
        None,  # 403/404
        {"task": {"task_id": OTHER_TASK}, "operations": rows},  # another task than asked for
        {"task": "x", "operations": rows},
        {"task": {"task_id": TASK}, "operations": "x"},
        device_api.HUB_UNAVAILABLE,
        # more rows than the maximum: the other rows are left out first, so an old commit is still named
        {"task": {"task_id": TASK}, "operations": [rows[0]] + [rows[1]] * device_api.MAX_OPERATIONS},
        # more commits than the maximum, oldest first: the newest are kept
        {"task": {"task_id": TASK}, "operations": [oldest] + [rows[0]] * device_api.MAX_OPERATIONS},
    ]

    async def get(_context: Any, target: str) -> Any:
        assert target == f"/v1/device/tasks/{TASK}"
        found = answers.pop(0)
        if isinstance(found, Exception):
            raise found
        return found

    async def main() -> list[list[records.Attested]]:
        return [await device_api.succeeded_operations(None, TASK, records.TASK_COMMIT_TYPES) for _ in range(8)]

    monkeypatch.setattr(device_api, "_get", get)
    first, *rest, filtered_first, newest_kept = asyncio.run(main())
    commit = records.Attested(OTHER_TASK, "github.commit", event)
    assert first == filtered_first == [commit]
    assert rest == [[]] * 5
    assert newest_kept == [commit] * device_api.MAX_OPERATIONS  # the oldest commit is the one cut


def test_the_task_s_operations_tell_an_unread_hub_from_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #1947 on ea74672f: `task_operations` answers None for every hub it could not read (so
    `github.list_reviews` says `truncated`), `[]` for a task without matching operations, and the whole list, never cut
    (`results.task_verdicts` cuts it and says so)."""
    event = "01930009-0000-7000-8000-0000000000e1"
    verdict = {"id": OTHER_TASK, "type": "review.verdict", "state": "succeeded", "result_event_id": event}
    other = {"id": OTHER_TASK, "type": "github.commit", "state": "succeeded", "result_event_id": event}
    many = device_api.MAX_OPERATIONS + 5
    answers: list[Any] = [
        None,  # 403/404
        {"task": {"task_id": OTHER_TASK}, "operations": [verdict]},  # another task than asked for
        {"task": "x", "operations": [verdict]},  # a malformed task
        {"task": {"task_id": TASK}, "operations": "x"},  # malformed operations
        device_api.HUB_UNAVAILABLE,
        {"task": {"task_id": TASK}, "operations": [other]},  # none of the type
        {"task": {"task_id": TASK}, "operations": [verdict] * many},  # more than the maximum: every one
    ]

    async def get(_context: Any, target: str) -> Any:
        assert target == f"/v1/device/tasks/{TASK}"
        found = answers.pop(0)
        if isinstance(found, Exception):
            raise found
        return found

    async def main() -> list[list[records.Attested] | None]:
        return [await device_api.task_operations(None, TASK, ("review.verdict",)) for _ in range(7)]

    monkeypatch.setattr(device_api, "_get", get)
    *unread, none, every = asyncio.run(main())
    assert unread == [None] * 5
    assert none == []
    assert every == [records.Attested(OTHER_TASK, "review.verdict", event)] * many


def test_without_an_enrolled_device_the_hub_names_no_operation() -> None:
    found = asyncio.run(device_api.succeeded_operations(SimpleNamespace(identity=None), TASK, ("github.commit",)))
    assert found == []


def test_open_stored_refuses_events_it_cannot_open() -> None:
    asyncio.run(_unopenable())
