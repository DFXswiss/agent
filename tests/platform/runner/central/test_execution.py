"""U-RUN-central-execution (rule E-62, ADR-538 section 4b, step P4 part 6): the central executor takes every operation
the hub routed to it with the hand-over and ends it once, visibly, with the result event and the step in its own
outbox - `params_invalid` for a boot key that does not verify or items that do not belong to it, `params_lost` when it
kept no items of the operation's pre-check, `upstream_error` for an upward transfer and for a type it does not execute
yet (every type in this part). It writes nothing for an operation whose result it keeps or that it ended already,
waits for a device its platform log does not certify, and the reconcile step `central_operations` does nothing while
no valid central certificate names the installation.

The hub is a double of the relay's routes and the outbox a recorder of the items written in the store's transaction;
what the executor keeps and ended is in a real migrated store, and the items are checked against the contracts."""

from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.central import execution, handover
from agent_runner.central import operations as ops
from agent_runner.central.reconcile import STEPS
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.operations.failures import OPERATION_ERROR_CODES
from agent_runner.orgs.db import session
from agent_runner.reconcile import wire
from agent_runner.sync import outbox
from tests.platform.contracts.harness import Contracts
from tests.platform.runner.central.test_operations import (
    DEVICE,
    EXECUTOR,
    OPERATION,
    PARAMS,
    SESSION,
    Rig,
    check,
    identity,
    installed,
    run,
)

Json = dict[str, Any]
ORG = "01a27ea7-0000-7000-8000-0000000000a1"
WG = "01a27ea7-0000-7000-8000-0000000000a2"
TASK = "01a27ea7-0000-7000-8000-0000000000a3"
TYPE = "github.get_pull_request"


def entry(rig: Rig, **more: Any) -> Json:
    """An entry of `central.operations` with the hand-over, as the hub lists it (`api` 3)."""
    found = {
        "operation_id": OPERATION,
        "org_id": ORG,
        "wg_id": WG,
        "task_id": TASK,
        "session_id": SESSION,
        "device_id": DEVICE,
        "type": TYPE,
        "state": "accepted",
        "params_event_id": "01a27ea7-0000-7000-8000-0000000000a4",
        "github_identity": None,
        "triggered_by": None,
        "handover": True,
        "boot_key": b64u_encode(rig.boot.kem_public()),
        "boot_sig": rig.boot_sig(rig.device_keys, rig.boot),
        "decided_at": "2026-12-19T10:00:00.000Z",
    }
    return found | more


def desired(*entries: Json, api: int = 3) -> Json:
    return {"central": {"api": api, "operations": list(entries)}}


def part(rig: Rig, notified: list[str] | None = None) -> execution.Execution:
    """The execution part of `rig`'s executor with the outbox recorder and its own record of ended operations."""
    found = notified if notified is not None else []
    return execution.Execution(rig.executor, execution.Ended(rig.kept.pool), rig.enqueue, lambda: found.append("push"))


async def kept_items(rig: Rig, *items: Json, op_type: str = TYPE) -> None:
    """Items of the operation's pre-check, as the protocol keeps them."""
    rig.offer(*items)
    await rig.executor.checks([check(op_type)])
    rig.executor.memory.answered.clear()
    rig.hub.calls.clear()


async def ended_rows(rig: Rig) -> list[tuple[str, str, str]]:
    async with session(rig.kept.pool) as conn:
        cur = await conn.execute(
            "SELECT operation_id::text, session_id::text, error_code FROM runner.central_ended ORDER BY operation_id"
        )
        return [(row[0], row[1], row[2]) for row in await cur.fetchall()]


def ended_with(rig: Rig) -> tuple[str, bool, str]:
    """The code, retryability and message of the one operation ended, from its outbox items, each checked against the
    contracts: the event draft as the outbox takes it, its body as `operation.result`, the transition as an item."""
    (event_kind, draft), (transition_kind, transition) = rig.items
    assert (event_kind, transition_kind) == ("event", "operation_transition")
    outbox.check_item("event", draft)
    contracts = Contracts.load()
    header, body = draft["header"], draft["body"]
    contracts.validate("events/operation.result.json", body)
    contracts.validate("outbox/item.json", {"origin_seq": 1, "item_kind": "operation_transition", "body": transition})
    assert {key: header[key] for key in ("org", "scope", "scope_id", "wg", "task", "session", "kind", "ref")} == {
        "org": ORG,
        "scope": "wg",
        "scope_id": WG,
        "wg": WG,
        "task": TASK,
        "session": SESSION,
        "kind": "operation.result",
        "ref": OPERATION,
    }
    error = body["error"]
    assert body == {"operation_id": OPERATION, "status": "failed", "error": error}
    assert transition == {
        "operation_id": OPERATION,
        "state": "failed",
        "error_code": error["code"],
        "retryable": error["retryable"],
        "result_event_id": header["id"],
        "at": header["ts"],
    }
    assert error["code"] in OPERATION_ERROR_CODES
    return error["code"], error["retryable"], error["message"]


# -- the entries of the desired state --------------------------------------------------------------------------------


def test_only_well_formed_entries_with_a_hand_over_are_taken() -> None:
    rig = Rig(None)
    good = entry(rig)
    found = execution.assigned(good)
    assert found == execution.Assigned(
        ops.Routed(OPERATION, SESSION, DEVICE, TYPE, good["boot_key"], good["boot_sig"]), ORG, WG, TASK
    )
    assert execution.assigned(entry(rig, handover=False, boot_key=None, boot_sig=None)) is None
    assert execution.assigned(entry(rig, state="executing")) is not None
    for broken in ({"state": "succeeded"}, {"state": None}, {"wg_id": "x"}, {"org_id": None}, {"task_id": 7}):
        with pytest.raises(wire.ResponseInvalid):
            execution.assigned(entry(rig, **broken))
    entries: list[object] = [good, entry(rig, state="failed"), entry(rig, handover=False), "not an object"]
    listed = {"central": {"api": 3, "operations": entries}}
    assert execution.listed(listed) == [found]
    assert execution.listed({"central": {"api": 3, "operations": "x"}}) == []
    assert execution.listed(None) == []


# -- why an operation ends -------------------------------------------------------------------------------------------


def test_an_operation_of_a_type_not_executed_yet_ends_retryable_once(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        await kept_items(rig, rig.item("params", {"params": PARAMS}))
        notified: list[str] = []
        found = part(rig, notified)
        await found.round(desired(entry(rig)))
        assert ended_with(rig) == ("upstream_error", True, execution.NOT_EXECUTED)
        assert notified == ["push"]
        assert rig.lines[-1] == f"operation_ended operation={OPERATION} type={TYPE} code=upstream_error"
        assert await ended_rows(rig) == [(OPERATION, SESSION, "upstream_error")]
        assert await rig.kept.params(OPERATION) is None  # nothing needs the items any more
        assert rig.hub.calls == []  # the execution makes no call of the hub
        rig.items.clear()
        await found.round(desired(entry(rig)))  # still listed until the outbox is pushed: nothing again
        await part(rig).round(desired(entry(rig)))  # a restarted daemon: the store says it ended
        assert (rig.items, notified) == ([], ["push"])

    run(store_dsn, body)


def test_an_operation_without_kept_items_ends_params_lost(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        await part(rig).round(desired(entry(rig)))
        assert ended_with(rig) == ("params_lost", True, execution.PARAMS_LOST)

    run(store_dsn, body)


@pytest.mark.parametrize("case", ["session", "type"])
def test_items_of_another_session_or_type_end_params_invalid(store_dsn: str, case: str) -> None:
    async def body(rig: Rig) -> None:
        await kept_items(rig, rig.item("params", {"params": PARAMS}))
        other = "01a27ea7-0000-7000-8000-0000000000b1"
        held = await rig.kept.params(OPERATION)
        assert held is not None
        if case == "session":
            held.session = other
        else:
            held.type = "mail.find"
        await rig.kept.keep_params(OPERATION, held)
        await part(rig).round(desired(entry(rig)))
        assert ended_with(rig) == ("params_invalid", False, execution.PARAMS_INVALID)

    run(store_dsn, body)


def test_items_that_do_not_open_for_this_operation_end_params_invalid(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        stranger = identity()
        fields = handover.item_fields(kind="params", operation_id=OPERATION, session_id=SESSION)
        foreign = handover.seal_item(stranger.kem_public(), fields, {"params": PARAMS}, executor=EXECUTOR, seq=7)
        await rig.kept.keep_params(OPERATION, ops.Params(SESSION, TYPE, [foreign], rig.now[0]))
        await part(rig).round(desired(entry(rig)))
        assert ended_with(rig) == ("params_invalid", False, execution.PARAMS_INVALID)
        assert rig.lines[0].startswith(f"operation_refused operation={OPERATION} code=")
        rig.items.clear()
        async with session(rig.kept.pool) as conn:
            await conn.execute("DELETE FROM runner.central_ended")
        gitstate = {"base_sha": None, "merge_prep": None, "modes_kept": None, "workspace_digest": None}
        alone = rig.item("gitstate", gitstate)  # opens, but no `params` item: not the items of a pre-check
        await rig.kept.keep_params(OPERATION, ops.Params(SESSION, TYPE, [alone], rig.now[0]))
        await part(rig).round(desired(entry(rig)))
        assert ended_with(rig) == ("params_invalid", False, execution.PARAMS_INVALID)
        assert rig.lines[-2] == f"operation_refused operation={OPERATION} code=header_invalid"

    run(store_dsn, body)


def test_a_boot_key_whose_signature_fails_ends_params_invalid(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        await kept_items(rig, rig.item("params", {"params": PARAMS}))
        forged = b64u_encode(identity().kem_public())
        await part(rig).round(desired(entry(rig, boot_key=forged)))
        assert ended_with(rig) == ("params_invalid", False, execution.BOOT_INVALID)
        assert await rig.kept.params(OPERATION) is None

    run(store_dsn, body)


def test_an_upward_transfer_ends_until_the_archive_channel_exists(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        snapshot = b"tar of the snapshot"
        for kind, item_kind in (("commit_snapshot", "params"), ("gitstate", "gitstate")):
            header = handover.transfer_header(
                direction="up",
                kind=kind,
                operation_id=OPERATION,
                session_id=SESSION,
                size=len(snapshot),
                parts=1,
                sha256=handover.digest(snapshot),
            )
            key = handover.seal_key(rig.executor_keys.kem_public(), header, EXECUTOR, handover.new_key())
            transfer = {"transfer": handover.envelope(header, key)}
            if item_kind == "gitstate":
                items = [rig.item("params", {"params": PARAMS}), rig.item("gitstate", transfer)]
            else:
                items = [rig.item("params", {"params": PARAMS, **transfer})]
            # kept as they came: the pre-check answers such items before it keeps them, the execution refuses anyway
            await rig.kept.keep_params(OPERATION, ops.Params(SESSION, TYPE, items, rig.now[0]))
            async with session(rig.kept.pool) as conn:
                await conn.execute("DELETE FROM runner.central_ended")
            rig.items.clear()
            await part(rig).round(desired(entry(rig)))
            assert ended_with(rig) == ("upstream_error", True, ops.NO_CHANNEL)

    run(store_dsn, body)


def test_a_git_metadata_item_without_a_transfer_ends_not_executed(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        gitstate = {"base_sha": None, "merge_prep": None, "modes_kept": None, "workspace_digest": None}
        items = (rig.item("params", {"params": PARAMS}), rig.item("gitstate", gitstate))
        await kept_items(rig, *items, op_type="github.commit")
        await part(rig).round(desired(entry(rig, type="github.commit")))
        assert ended_with(rig) == ("upstream_error", True, execution.NOT_EXECUTED)

    run(store_dsn, body)


# -- what the execution leaves alone ---------------------------------------------------------------------------------


def test_nothing_is_written_while_the_device_is_unknown_or_a_result_is_kept(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        await kept_items(rig, rig.item("params", {"params": PARAMS}))
        unknown = "01a27ea7-0000-7000-8000-0000000000c1"
        notified: list[str] = []
        await part(rig, notified).round(desired(entry(rig, device_id=unknown)))
        assert rig.lines[-1] == f"operation_waiting operation={OPERATION} reason=device_unknown"
        await rig.executor.deliver(rig.routed(), result={"n": 1}, gitstate=None)  # the protocol loop owns it now
        rig.hub.calls.clear()
        await part(rig, notified).round(desired(entry(rig)))
        assert (rig.items, notified, await ended_rows(rig), rig.hub.calls) == ([], [], [], [])
        assert await rig.kept.params(OPERATION) is not None

    run(store_dsn, body)


def test_an_end_another_round_wrote_first_is_not_written_again(store_dsn: str) -> None:
    """Two rounds that both found the operation open: the row of the first decides, the second writes nothing."""

    async def body(rig: Rig) -> None:
        ended = execution.Ended(rig.kept.pool)
        listed = execution.assigned(entry(rig))
        assert listed is not None
        assert await ended.end(listed, execution.LOST, rig.now[0], rig.enqueue)
        rig.items.clear()

        class Late(execution.Ended):
            async def known(self, operation: str) -> bool:
                return False  # it looked before the first round's end was committed

        late = execution.Execution(rig.executor, Late(rig.kept.pool), rig.enqueue, lambda: None)
        assert not await late.take(listed)
        assert rig.items == []
        assert await ended_rows(rig) == [(OPERATION, SESSION, "params_lost")]

    run(store_dsn, body)


def test_an_outbox_that_fails_leaves_nothing_and_the_next_round_ends_it(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        async def failing(conn: Any, kind: str, body: Any) -> int:
            await rig.enqueue(conn, kind, body)
            if kind == "operation_transition":
                raise RuntimeError("outbox")
            return 1

        broken = execution.Execution(rig.executor, execution.Ended(rig.kept.pool), failing, lambda: None)
        await kept_items(rig, rig.item("params", {"params": PARAMS}))
        with pytest.raises(RuntimeError):
            await broken.round(desired(entry(rig)))
        assert await ended_rows(rig) == []  # the transaction rolled back: row and items as before
        assert await rig.kept.params(OPERATION) is not None
        rig.items.clear()
        await part(rig).round(desired(entry(rig)))
        assert ended_with(rig)[0] == "upstream_error"

    run(store_dsn, body)


# -- the record of ended operations ----------------------------------------------------------------------------------


def test_an_ended_row_goes_keep_s_after_a_whole_list_no_longer_names_it(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        ended = execution.Ended(rig.kept.pool)
        first = execution.assigned(entry(rig))
        second = execution.assigned(entry(rig, operation_id="01a27ea7-0000-7000-8000-0000000000d1"))
        assert first is not None
        assert second is not None
        assert await ended.end(first, execution.LOST, 100.0, rig.enqueue)
        assert await ended.end(second, execution.LOST, 200.0, rig.enqueue)
        late = 100.0 + ops.KEEP_S
        assert await ended.prune(None, 10 * late) == 0  # no whole list: nothing tells which ended
        assert await ended.prune(frozenset({OPERATION}), late) == 0  # still listed
        assert await ended.prune(frozenset(), late - 1.0) == 0  # not old enough
        assert await ended.prune(frozenset(), late) == 1
        assert [row[0] for row in await ended_rows(rig)] == [second.routed.operation]
        notified: list[str] = []
        rig.now[0] = 200.0 + ops.KEEP_S
        await part(rig, notified).round(desired())
        assert (await ended_rows(rig), notified) == ([], [])
        assert rig.lines[-1] == "ended_pruned count=1"

    run(store_dsn, body)


# -- the installation and its reconcile step -------------------------------------------------------------------------


def test_the_reconcile_step_does_nothing_without_a_certificate(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(None)  # nothing reaches the store
    *_, step = STEPS
    assert (step.order, step.name) == (76, "central_operations")

    async def once(context: object, found: Json | None) -> None:
        await step.run(cast(Any, SimpleNamespace(context=context, desired=found)))

    for case in ({"acting": False}, {"sync": False}, {"own": False}):
        context = installed(monkeypatch, rig, **case)
        asyncio.run(once(context, desired(entry(rig))))
    asyncio.run(once(object(), None))
    asyncio.run(once(object(), desired(entry(rig), api=2)))
    assert (rig.hub.calls, rig.items) == ([], [])


def test_the_reconcile_step_ends_a_routed_operation_with_the_installations_outbox(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(rig: Rig) -> None:
        context = installed(monkeypatch, rig)
        assert isinstance(context.log, io.StringIO)
        *_, step = STEPS
        await step.run(cast(Any, SimpleNamespace(context=context, desired=desired(entry(rig)))))
        assert ended_with(rig) == ("params_lost", True, execution.PARAMS_LOST)
        assert rig.lines == ["pushed"]  # the pusher of the installation was told
        assert context.log.getvalue() == (
            f"runner.central operation_ended operation={OPERATION} type={TYPE} code=params_lost\n"
        )

    run(store_dsn, body)
