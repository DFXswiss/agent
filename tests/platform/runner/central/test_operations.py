"""U-RUN-central-operations (rule E-62, ADR-538 section 4b, step P4 part 3): the central executor's part of the
operation protocol over the hub's transfer relay - it answers a pre-check with the sealed items it opened and kept,
delivers a result sealed to the session's boot key and the git metadata sealed to the session device's key, each
signed, keeps its own copies and serves a re-delivery from them, and answers what it cannot serve (`params_lost`,
`params_invalid`, `upstream_error`, `result_gone`). The reconcile step `central_operations` runs it with the
execution (`agent_runner.central.execution.run`, tests in `test_execution.py`) while a valid central certificate names
the installation.

The hub is a double of the relay's routes; what the executor keeps is in a real migrated store
(`runner.central_kept_copy`, `runner.central_kept_params`), and a restart of the daemon - a new process with a new
pool and an empty memory - loses none of it."""

from __future__ import annotations

import asyncio
import io
import os
from collections.abc import Callable, Coroutine
from types import SimpleNamespace
from typing import Any, cast

import pytest
from psycopg import sql

from agent_runner.central import execution, handover, role
from agent_runner.central import operations as ops
from agent_runner.crypto import keys
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.orgs.db import session
from agent_runner.reconcile import wire
from agent_runner.store.pool import open_pool
from agent_runner.sync.http import HubRefusal, HubTransportError

Json = dict[str, Any]
SESSION = "01a27ea7-0000-7000-8000-000000000001"
OPERATION = "01a27ea7-0000-7000-8000-000000000002"
EXECUTOR = "01a27ea7-0000-7000-8000-000000000003"
DEVICE = "01a27ea7-0000-7000-8000-000000000004"
MOVED = "01a27ea7-0000-7000-8000-000000000005"
OTHER_OPERATION = "01a27ea7-0000-7000-8000-000000000006"
SEQ = 7
AT = "2026-12-16T10:00:00.000Z"
PARAMS = {"repo": "example-org/example-repo", "number": 42}
GITSTATE = {
    "base_sha": "a" * 40,
    "merge_prep": {"changed": ["README.md"], "markers": ["<<<<<<< pull request (feature/x)"]},
    "modes_kept": True,
    "workspace_digest": b64u_encode(b"\x01" * 32),
}


def identity() -> keys.Identity:
    return keys.Identity.from_raw(os.urandom(32), os.urandom(32))


class Hub:
    """A double of the relay's routes: `peek` answers `values` or `{pending}`, `answer` and `take` are recorded; a
    target in `fail` raises its error once."""

    def __init__(self) -> None:
        self.values: dict[tuple[str, str], Json] = {}
        self.calls: list[tuple[str, Json]] = []
        self.fail: dict[str, Exception] = {}

    async def request(self, method: str, target: str, body: object) -> dict[str, object]:
        assert method == "POST"
        sent = cast(Json, body)
        self.calls.append((target, sent))
        if target in self.fail:
            raise self.fail.pop(target)
        if target == ops.PEEK:
            return self.values.get((sent["operation_id"], sent["kind"]), {"pending": True})
        if target == ops.TAKE:
            self.values.pop((sent["operation_id"], sent["kind"]), None)
        return {}

    def targets(self) -> list[str]:
        return [target for target, _ in self.calls]

    def answers(self, kind: str | None = None) -> list[Json]:
        return [body for target, body in self.calls if target == ops.ANSWER and kind in (None, body["kind"])]


class Rig:
    def __init__(self, pool: Any) -> None:
        self.kept = ops.Kept(pool)
        self.executor_keys = identity()
        self.device_keys = identity()
        self.moved_keys = identity()
        self.boot = identity()
        self.hub = Hub()
        self.now = [1000.0]
        self.lines: list[str] = []
        self.known = {
            DEVICE: ops.DeviceKeys(self.device_keys.kem_public(), self.device_keys.sig_public()),
            MOVED: ops.DeviceKeys(self.moved_keys.kem_public(), self.moved_keys.sig_public()),
        }
        self.prechecked: list[tuple[ops.Check, Json, Json | None]] = []
        self.items: list[tuple[str, Json]] = []
        self.executor = self.started(self.kept)

    async def enqueue(self, conn: Any, kind: str, body: Any) -> int:
        """The outbox of the installation: records each item written in the caller's transaction."""
        assert conn is not None
        self.items.append((kind, dict(body)))
        return len(self.items)

    def started(self, kept: ops.Kept) -> ops.Executor:
        """The executor of a daemon that just started: an empty memory, what `kept` holds in the store."""
        return ops.Executor(
            device=EXECUTOR,
            seq=SEQ,
            kem=self.executor_keys.kem,
            signing=self.executor_keys.sig,
            devices=self.known.get,
            relay=ops.Relay(self.hub.request),
            wall=lambda: self.now[0],
            memory=ops.Memory(),
            kept=kept,
            log=self.lines.append,
            prechecks={"github.get_pull_request": self.precheck},
        )

    async def copy(self, operation: str = OPERATION) -> ops.Copy:
        """The kept copy of `operation`, read from the store; it must be there."""
        found = await self.kept.copy(operation)
        assert found is not None
        return found

    async def ids(self, table: str) -> list[str]:
        """The operations of the rows of `table` in the store."""
        query = sql.SQL("SELECT operation_id::text FROM runner.{} ORDER BY operation_id").format(sql.Identifier(table))
        async with session(self.kept.pool) as conn:
            cur = await conn.execute(query)
            return [row[0] for row in await cur.fetchall()]

    async def precheck(self, check: ops.Check, params: Any, gitstate: Any) -> ops.Verdict:
        self.prechecked.append((check, dict(params), None if gitstate is None else dict(gitstate)))
        return ops.Verdict("passed", {"dedupe": {"repo": params["repo"]}, "identity": "octo-cat"})

    def item(self, kind: str, body: Json, *, executor: str = EXECUTOR, seq: int = SEQ) -> Json:
        fields = handover.item_fields(kind=kind, operation_id=OPERATION, session_id=SESSION)
        return handover.seal_item(self.executor_keys.kem_public(), fields, body, executor=executor, seq=seq)

    def offer(self, *items: Json) -> None:
        self.hub.values[(OPERATION, "params")] = {"items": list(items)}

    def boot_sig(self, signer: keys.Identity, boot: keys.Identity, operation: str = OPERATION) -> str:
        return handover.sign_boot(
            signer.sig, boot_key=b64u_encode(boot.kem_public()), operation_id=operation, session_id=SESSION
        )

    def routed(self, op_type: str = "github.get_pull_request", **more: Any) -> ops.Routed:
        found = {
            "operation": OPERATION,
            "session": SESSION,
            "device": DEVICE,
            "type": op_type,
            "boot_key": b64u_encode(self.boot.kem_public()),
            "boot_sig": self.boot_sig(self.device_keys, self.boot),
        }
        return ops.Routed(**(found | more))

    def opened_check(self, body: Json) -> Json:
        sealed = b64u_decode(body["sealed"])
        handover.verify_answer(
            self.executor_keys.sig_public(),
            executor=EXECUTOR,
            kind="check",
            operation_id=OPERATION,
            session_id=SESSION,
            sealed=sealed,
            sig=body["sig"],
        )
        ids = handover.answer_fields(executor=EXECUTOR, operation_id=OPERATION, session_id=SESSION)
        return handover.open_answer(self.device_keys.kem, "check", ids, sealed)

    def opened_result(self, body: Json, boot: keys.Identity) -> tuple[str, object]:
        sealed = b64u_decode(body["sealed"])
        handover.verify_answer(
            self.executor_keys.sig_public(),
            executor=EXECUTOR,
            kind="result",
            operation_id=OPERATION,
            session_id=SESSION,
            sealed=sealed,
            sig=body["sig"],
        )
        fields = handover.result_fields(
            executor=EXECUTOR, operation_id=OPERATION, session_id=SESSION, recipient=handover.BOOT
        )
        return handover.open_result(boot.kem, fields, sealed)

    def opened_gitstate(self, body: Json, device: keys.Identity) -> Json:
        sealed = b64u_decode(body["sealed"])
        handover.verify_answer(
            self.executor_keys.sig_public(),
            executor=EXECUTOR,
            kind="gitstate",
            operation_id=OPERATION,
            session_id=SESSION,
            sealed=sealed,
            sig=body["sig"],
        )
        ids = handover.answer_fields(executor=EXECUTOR, operation_id=OPERATION, session_id=SESSION)
        return handover.open_answer(device.kem, "gitstate", ids, sealed)


COPIES, PARAMS_TABLE = "central_kept_copy", "central_kept_params"


def run(dsn: str, body: Callable[[Rig], Coroutine[Any, Any, None]]) -> None:
    async def main() -> None:
        pool = await open_pool(dsn, min_size=1, max_size=2)
        try:
            await body(Rig(pool))
        finally:
            await pool.close()

    asyncio.run(main())


def check(op_type: str = "github.get_pull_request", *, at: str = AT, device: str = DEVICE) -> ops.Check:
    return ops.Check(operation=OPERATION, session=SESSION, device=device, type=op_type, at=at)


# -- the installation ------------------------------------------------------------------------------------------------


class Installation:
    """A context of an installation for `run`: its identity, its log, its store and the sync runtime with the hub
    double."""

    def __init__(self, rig: Rig) -> None:
        keys_ = SimpleNamespace(kem_key=lambda: rig.executor_keys.kem, signing_key=lambda: rig.executor_keys.sig)
        self.identity = SimpleNamespace(device=SimpleNamespace(device_id=EXECUTOR), keys=keys_)
        self.log = io.StringIO()
        self.pool = rig.kept.pool


def installed(
    monkeypatch: pytest.MonkeyPatch, rig: Rig, *, acting: bool = True, sync: bool = True, own: bool = True
) -> Installation:
    """Make the real `executor_for` find `rig`'s keys, the hub double and the verified platform log of `rig`."""
    context = Installation(rig)
    certified = role.Executor(EXECUTOR, rig.executor_keys.kem_public(), rig.executor_keys.sig_public(), SEQ)
    monkeypatch.setattr(role, "acting", lambda found, desired: acting)
    monkeypatch.setattr(role, "executors", lambda found, desired: {EXECUTOR: certified} if own else {})
    runtime = SimpleNamespace(
        client=SimpleNamespace(request=rig.hub.request),
        wall=lambda: rig.now[0],
        enqueue=rig.enqueue,
        pusher=SimpleNamespace(notify=lambda: rig.lines.append("pushed")),
    )
    monkeypatch.setattr(ops, "runtime", lambda found: runtime if sync else None)
    monkeypatch.setattr(execution, "runtime", lambda found: runtime if sync else None)
    monkeypatch.setattr(ops, "device_keys", lambda found: rig.known.get)
    return context


def test_run_waits_for_api_3_and_the_role(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(None)  # nothing reaches the store
    rig.offer(rig.item("params", {"params": PARAMS}))
    entry = {"operation_id": OPERATION, "session_id": SESSION, "device_id": DEVICE, "type": "mail.find", "at": AT}
    desired = {"central": {"api": 3, "checks": [entry]}}
    for case in ({"acting": False}, {"sync": False}, {"own": False}):
        context = installed(monkeypatch, rig, **case)
        asyncio.run(execution.run(context, desired))
        assert ops.executor_for(context, desired) is None
    asyncio.run(execution.run(object(), {"central": {"api": 2, "checks": [entry]}}))
    asyncio.run(execution.run(object(), None))
    assert rig.hub.calls == []
    assert rig.items == []


def test_run_makes_one_round_with_the_installations_keys_log_and_store(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(rig: Rig) -> None:
        rig.offer(rig.item("params", {"params": PARAMS}))
        entry = {"operation_id": OPERATION, "session_id": SESSION, "device_id": DEVICE, "type": "mail.find", "at": AT}
        desired = {"central": {"api": 3, "checks": [entry]}}
        context = installed(monkeypatch, rig)
        await execution.run(context, desired)
        assert rig.hub.targets() == [ops.PEEK, ops.ANSWER, ops.TAKE]
        assert rig.opened_check(rig.hub.answers("check")[0])["data"]["error"]["code"] == "upstream_error"
        assert (
            context.log.getvalue()
            == f"runner.central check_answered operation={OPERATION} type=mail.find outcome=rejected\n"
        )
        memory = ops.memory_for(context)
        assert memory.answered == {(OPERATION, AT)}
        assert await rig.ids(PARAMS_TABLE) == [OPERATION]  # in the installation's store
        await execution.run(context, desired)  # the same memory: answered once
        assert ops.memory_for(context) is memory
        assert len(rig.hub.calls) == 3
        assert rig.items == []  # no operation was routed to it: the execution wrote nothing

    run(store_dsn, body)


def test_the_keys_of_a_device_come_from_the_verified_platform_log(monkeypatch: pytest.MonkeyPatch) -> None:
    device, gone = identity(), identity()
    certified = {0: SimpleNamespace(**device.public()), 1: SimpleNamespace(**gone.public())}
    state = SimpleNamespace(
        devices={DEVICE: 0, MOVED: 1},
        certifications=certified,
        status=lambda found: "certified" if found == DEVICE else "decertified",
    )
    monkeypatch.setattr(ops, "CERTIFIED", "certified")
    monkeypatch.setattr(ops, "book_for", lambda context: SimpleNamespace(platform_state=state))
    keys_of = ops.device_keys(object())
    assert keys_of(DEVICE) == ops.DeviceKeys(device.kem_public(), device.sig_public())
    assert keys_of(MOVED) is None
    assert keys_of(OPERATION) is None
    monkeypatch.setattr(ops, "book_for", lambda context: SimpleNamespace(platform_state=None))
    assert keys_of(DEVICE) is None


def test_the_hub_lists_the_protocol_only_from_central_api_3() -> None:
    assert ops.takes({"central": {"api": 3}})
    assert not ops.takes({"central": {"api": 2}})
    assert not ops.takes({"central": {"api": True}})
    assert not ops.takes({})
    assert not ops.takes(None)


# -- the pre-checks --------------------------------------------------------------------------------------------------


def test_a_pre_check_opens_keeps_answers_then_takes(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        params, gitstate = rig.item("params", {"params": PARAMS}), rig.item("gitstate", GITSTATE)
        rig.offer(params, gitstate)
        await rig.executor.checks([check()])
        assert rig.hub.targets() == [ops.PEEK, ops.ANSWER, ops.TAKE]
        [answer] = rig.hub.answers("check")
        assert set(answer) == {"operation_id", "kind", "sealed", "sig"}
        assert rig.opened_check(answer) == {
            "data": {"dedupe": {"repo": "example-org/example-repo"}, "identity": "octo-cat"},
            "outcome": "passed",
        }
        assert rig.prechecked == [(check(), PARAMS, GITSTATE)]
        kept = await rig.kept.params(OPERATION)
        assert kept is not None
        assert (kept.session, kept.type, kept.items, kept.kept_at) == (
            SESSION,
            "github.get_pull_request",
            [params, gitstate],
            1000.0,
        )  # as they came: sealed to the executor, never in clear
        assert rig.hub.values == {}
        assert rig.lines == [f"check_answered operation={OPERATION} type=github.get_pull_request outcome=passed"]
        await rig.executor.checks([check()])  # the hub still lists it until its next desired state: not again
        assert len(rig.hub.calls) == 3

    run(store_dsn, body)


def test_a_new_attempt_of_the_same_operation_is_answered_again(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        rig.offer(rig.item("params", {"params": PARAMS}))
        await rig.executor.checks([check()])
        rig.offer(rig.item("params", {"params": PARAMS}))
        await rig.executor.checks([check(at="2026-12-16T10:01:00.000Z")])
        assert len(rig.hub.answers("check")) == 2

    run(store_dsn, body)


def test_a_type_without_a_central_pre_check_is_rejected_upstream_error(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        rig.offer(rig.item("params", {"params": PARAMS}))
        await rig.executor.checks([check("mail.find")])
        assert rig.opened_check(rig.hub.answers("check")[0]) == {
            "data": {"error": {"code": "upstream_error", "message": ops.UNSUPPORTED}},
            "outcome": "rejected",
        }
        assert rig.prechecked == []
        assert rig.hub.targets()[-1] == ops.TAKE

    run(store_dsn, body)


def test_lost_items_are_rejected_params_lost_and_nothing_is_taken(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        rig.hub.values[(OPERATION, "params")] = {"lost": "params_lost"}
        await rig.executor.checks([check()])
        assert rig.hub.targets() == [ops.PEEK, ops.ANSWER]
        assert rig.opened_check(rig.hub.answers("check")[0])["data"]["error"]["code"] == "params_lost"
        assert await rig.kept.params(OPERATION) is None

    run(store_dsn, body)


def test_pending_items_are_asked_for_again_with_the_next_round(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        await rig.executor.checks([check()])
        assert rig.hub.targets() == [ops.PEEK]
        assert rig.executor.memory.answered == set()
        rig.offer(rig.item("params", {"params": PARAMS}))
        await rig.executor.checks([check()])
        assert rig.hub.targets() == [ops.PEEK, ops.PEEK, ops.ANSWER, ops.TAKE]

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("named", "why"),
    [({"executor": MOVED}, "another executor"), ({"seq": SEQ + 1}, "another certification")],
)
def test_an_item_for_another_executor_is_rejected_params_invalid(named: Json, why: str, store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        rig.offer(rig.item("params", {"params": PARAMS}, **named))
        await rig.executor.checks([check()])
        verdict = rig.opened_check(rig.hub.answers("check")[0])
        assert verdict["data"]["error"]["code"] == "params_invalid", why
        assert rig.prechecked == []
        assert await rig.kept.params(OPERATION) is None
        assert rig.lines[0] == f"check_refused operation={OPERATION} code=params_invalid"

    run(store_dsn, body)


def test_a_broken_or_incomplete_set_of_items_is_rejected_params_invalid(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        broken = rig.item("params", {"params": PARAMS})
        broken["content"] = b64u_encode(b"\x00" * 64)
        sets = ([broken], [rig.item("gitstate", GITSTATE)], [rig.item("params", {"params": PARAMS})] * 2)
        for index, items in enumerate(sets):
            rig.offer(*items)
            await rig.executor.checks([check(at=f"2026-12-16T10:0{index}:00.000Z")])
            assert rig.opened_check(rig.hub.answers("check")[-1])["data"]["error"]["code"] == "params_invalid"
        assert len(rig.hub.answers("check")) == 3
        assert await rig.ids(PARAMS_TABLE) == []

    run(store_dsn, body)


@pytest.mark.parametrize(
    "answer", [{"sealed": "AA", "sig": "s"}, {"items": "none"}, {"items": [], "sealed": "AA"}, {"lost": "other"}]
)
def test_a_wrong_shaped_items_answer_ends_only_its_entry(answer: Json, store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        rig.hub.values[(OPERATION, "params")] = answer
        entry = {"operation_id": OPERATION, "session_id": SESSION, "device_id": DEVICE, "type": "mail.find", "at": AT}
        await rig.executor.round({"central": {"api": 3, "checks": [entry]}})
        assert rig.lines == [f"check_failed operation={OPERATION} error=ResponseInvalid"]
        await rig.executor.checks([check(), ops.Check(OTHER_OPERATION, SESSION, DEVICE, "mail.find", AT)])
        assert rig.lines[-2] == f"check_failed operation={OPERATION} error=ResponseInvalid"
        assert rig.hub.targets()[-4:] == [ops.PEEK, ops.PEEK, ops.ANSWER, ops.TAKE]  # the next entry is answered
        assert rig.executor.memory.answered == {(OTHER_OPERATION, AT)}

    def offer_other(rig: Rig) -> Rig:
        fields = handover.item_fields(kind="params", operation_id=OTHER_OPERATION, session_id=SESSION)
        item = handover.seal_item(
            rig.executor_keys.kem_public(), fields, {"params": PARAMS}, executor=EXECUTOR, seq=SEQ
        )
        rig.hub.values[(OTHER_OPERATION, "params")] = {"items": [item]}
        return rig

    async def offered(rig: Rig) -> None:
        await body(offer_other(rig))

    run(store_dsn, offered)


def test_an_upward_transfer_waits_for_the_archive_channel(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        snapshot = b"tar of the snapshot"
        header = handover.transfer_header(
            direction="up",
            kind="commit_snapshot",
            operation_id=OPERATION,
            session_id=SESSION,
            size=len(snapshot),
            parts=1,
            sha256=handover.digest(snapshot),
        )
        key = handover.seal_key(rig.executor_keys.kem_public(), header, EXECUTOR, handover.new_key())
        rig.offer(rig.item("params", {"params": PARAMS, "transfer": handover.envelope(header, key)}))
        await rig.executor.checks([check("github.get_pull_request")])
        assert rig.opened_check(rig.hub.answers("check")[0])["data"]["error"] == {
            "code": "upstream_error",
            "message": ops.NO_CHANNEL,
        }
        assert rig.prechecked == []

    run(store_dsn, body)


def test_a_device_unknown_to_the_platform_log_waits(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        rig.offer(rig.item("params", {"params": PARAMS}))
        await rig.executor.checks([check(device=OTHER_OPERATION)])
        assert rig.hub.calls == []
        assert rig.lines == [f"check_waiting operation={OPERATION} reason=device_unknown"]

    run(store_dsn, body)


def test_a_failed_answer_keeps_the_items_and_is_tried_again(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        rig.offer(rig.item("params", {"params": PARAMS}))
        rig.hub.fail[ops.ANSWER] = HubTransportError("hub_unreachable")
        await rig.executor.checks([check()])
        assert rig.hub.targets() == [ops.PEEK, ops.ANSWER]
        assert (OPERATION, "params") in rig.hub.values
        assert rig.lines == [f"check_failed operation={OPERATION} error=HubTransportError"]
        await rig.executor.checks([check()])
        assert rig.hub.targets()[2:] == [ops.PEEK, ops.ANSWER, ops.TAKE]

    run(store_dsn, body)


def test_a_refused_peek_and_a_failed_take_are_logged(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        rig.hub.fail[ops.PEEK] = HubRefusal(404, "not_found")
        await rig.executor.checks([check()])
        assert rig.lines == [f"check_failed operation={OPERATION} error=HubRefusal code=not_found"]
        rig.offer(rig.item("params", {"params": PARAMS}))
        rig.hub.fail[ops.TAKE] = HubTransportError("hub_unreachable")
        await rig.executor.checks([check()])
        assert rig.lines[-1] == f"take_failed operation={OPERATION} error=HubTransportError"
        assert rig.executor.memory.answered == {(OPERATION, AT)}  # answered: the hub drops the items at the end

    run(store_dsn, body)


def test_a_pre_check_answer_above_the_relays_bound_is_refused_size_exceeded(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        async def large(found: ops.Check, params: Any, gitstate: Any) -> ops.Verdict:
            return ops.Verdict("passed", {"blob": "x" * (handover.RELAY_BYTES + 1)})

        rig.executor.prechecks = {"github.get_pull_request": large}
        rig.offer(rig.item("params", {"params": PARAMS}))
        await rig.executor.checks([check()])
        assert rig.opened_check(rig.hub.answers("check")[0])["data"]["error"]["code"] == "size_exceeded"

    run(store_dsn, body)


# -- the results -----------------------------------------------------------------------------------------------------


def test_a_result_is_sealed_to_the_boot_key_signed_and_kept(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        result = {"number": 42, "state": "open", "title": "Grüsse aus Zürich"}
        assert await rig.executor.deliver(rig.routed(), result=result, gitstate=None) == "delivered"
        [answer] = rig.hub.answers()
        assert answer["kind"] == "result"
        assert rig.opened_result(answer, rig.boot) == ("github.get_pull_request", result)
        copy = await rig.copy()
        own = handover.result_fields(executor=EXECUTOR, operation_id=OPERATION, session_id=SESSION, recipient=EXECUTOR)
        assert handover.open_result(rig.executor_keys.kem, own, copy.result) == ("github.get_pull_request", result)
        assert copy.gitstate is None
        with pytest.raises(CryptoError):  # the copy is sealed to the executor alone
            handover.open_result(rig.boot.kem, own, copy.result)

    run(store_dsn, body)


def test_the_git_metadata_answer_goes_before_the_result_to_the_device_key(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        outcome = await rig.executor.deliver(rig.routed("github.commit"), result={"sha": "c" * 40}, gitstate=GITSTATE)
        assert outcome == "delivered"
        first, second = rig.hub.answers()
        assert (first["kind"], second["kind"]) == ("gitstate", "result")
        assert rig.opened_gitstate(first, rig.device_keys) == GITSTATE
        assert (await rig.copy()).gitstate is not None

    run(store_dsn, body)


@pytest.mark.parametrize(("op_type", "gitstate"), [("github.commit", None), ("github.get_pull_request", GITSTATE)])
def test_git_metadata_comes_exactly_with_the_operations_that_change_git_state(
    op_type: str, gitstate: Any, store_dsn: str
) -> None:
    async def body(rig: Rig) -> None:
        assert await rig.executor.deliver(rig.routed(op_type), result={}, gitstate=gitstate) == "gitstate_missing"
        assert rig.hub.calls == []

    run(store_dsn, body)


def test_a_boot_key_the_registering_device_did_not_sign_gets_nothing(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        stranger = identity()
        forged = rig.routed(boot_key=b64u_encode(stranger.kem_public()))
        assert await rig.executor.deliver(forged, result={}, gitstate=None) == "boot_invalid"
        other = rig.routed(boot_sig=rig.boot_sig(rig.device_keys, rig.boot, OTHER_OPERATION))
        assert await rig.executor.deliver(other, result={}, gitstate=None) == "boot_invalid"
        signed_by_other = rig.routed(boot_sig=rig.boot_sig(rig.moved_keys, rig.boot))
        assert await rig.executor.deliver(signed_by_other, result={}, gitstate=None) == "boot_invalid"
        assert rig.hub.calls == []
        assert await rig.ids(COPIES) == []
        unknown = rig.routed(device=OTHER_OPERATION)
        assert await rig.executor.deliver(unknown, result={}, gitstate=None) == "device_unknown"

    run(store_dsn, body)


def test_a_result_above_the_relays_bound_waits_for_the_chunked_form(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        large = {"body": "x" * handover.RELAY_BYTES}
        assert await rig.executor.deliver(rig.routed(), result=large, gitstate=None) == "size_exceeded"
        assert rig.hub.calls == []
        assert await rig.ids(COPIES) == []

    run(store_dsn, body)


def test_git_metadata_above_the_relays_bound_waits_for_the_chunked_form(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        large = {**GITSTATE, "merge_prep": {"changed": ["x" * handover.RELAY_BYTES], "markers": []}}
        outcome = await rig.executor.deliver(rig.routed("github.commit"), result={}, gitstate=large)
        assert outcome == "size_exceeded"
        assert rig.hub.calls == []
        assert await rig.ids(COPIES) == []
        assert rig.lines == [f"result_refused operation={OPERATION} code=size_exceeded"]

    run(store_dsn, body)


def test_a_failed_post_stays_due_and_the_next_round_posts_it_again_from_the_copy(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        result = {"sha": "c" * 40}
        rig.hub.fail[ops.ANSWER] = HubRefusal(503, "unavailable")
        outcome = await rig.executor.deliver(rig.routed("github.commit"), result=result, gitstate=GITSTATE)
        assert outcome == "post_failed"
        copy = await rig.copy()
        assert copy.due
        assert rig.lines == [f"result_failed operation={OPERATION} error=HubRefusal code=unavailable"]
        rig.hub.calls.clear()
        await rig.executor.round({"central": {"api": 3}})
        first, second = rig.hub.answers()
        assert (first["kind"], second["kind"]) == ("gitstate", "result")
        assert rig.opened_gitstate(first, rig.device_keys) == GITSTATE
        assert rig.opened_result(second, rig.boot) == ("github.commit", result)
        assert (await rig.copy()).due is False
        assert rig.lines[-1] == f"result_delivered operation={OPERATION} gitstate=True"
        await rig.executor.round({"central": {"api": 3}})
        assert len(rig.hub.calls) == 2  # delivered: not again

    run(store_dsn, body)


def test_a_result_whose_git_metadata_came_but_not_the_result_is_posted_again_whole(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        failing = rig.hub.request

        async def second_fails(method: str, target: str, body: object) -> dict[str, object]:
            if cast(Json, body).get("kind") == "result" and not any(
                sent["kind"] == "result" for sent in rig.hub.answers()
            ):
                rig.hub.calls.append((target, cast(Json, body)))
                raise HubTransportError("hub_unreachable")
            return await failing(method, target, body)

        rig.executor.relay = ops.Relay(second_fails)
        assert await rig.executor.deliver(rig.routed("github.commit"), result={}, gitstate=GITSTATE) == "post_failed"
        await rig.executor.post_due()
        assert [sent["kind"] for sent in rig.hub.answers()] == ["gitstate", "result", "gitstate", "result"]
        assert not (await rig.copy()).due

    run(store_dsn, body)


def test_a_due_copy_for_a_device_unknown_to_the_platform_log_waits(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        rig.hub.fail[ops.ANSWER] = HubTransportError("hub_unreachable")
        await rig.executor.deliver(rig.routed(), result={}, gitstate=None)
        del rig.known[DEVICE]
        rig.hub.calls.clear()
        await rig.executor.post_due()
        assert rig.hub.calls == []
        assert rig.lines[-1] == f"result_waiting operation={OPERATION} reason=device_unknown"
        assert (await rig.copy()).due

    run(store_dsn, body)


LISTED = {"central": {"api": 3, "operations": [{"operation_id": OPERATION}]}}
"""A desired state whose `central.operations` lists the operation: it is open."""
ENDED = {"central": {"api": 3, "operations": []}}
"""A desired state whose whole `central.operations` no longer lists it: the hub ended it."""


def test_a_copy_stays_while_its_operation_is_listed_and_30_minutes_after_the_hub_ended_it(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        start = rig.now[0]
        assert await rig.executor.deliver(rig.routed(), result={"n": 1}, gitstate=None) == "delivered"
        for minute in (10, 30, 49):  # listed for 50 minutes: kept, whatever the time since the post
            rig.now[0] = start + minute * 60
            await rig.executor.round(LISTED)
            assert (await rig.copy()).ended_at is None
        rig.now[0] = start + 50 * 60  # the first round that finds it absent: the operation ended here
        await rig.executor.round(ENDED)
        assert (await rig.copy()).ended_at == start + 50 * 60
        rig.hub.calls.clear()
        rig.now[0] = start + 70 * 60  # 20 minutes after the end: a re-delivery is served
        new_boot = identity()
        listed = {
            "operation_id": OPERATION,
            "session_id": SESSION,
            "device_id": MOVED,
            "boot_key": b64u_encode(new_boot.kem_public()),
            "boot_sig": rig.boot_sig(rig.moved_keys, new_boot),
            "at": AT,
        }
        await rig.executor.round({"central": {"api": 3, "operations": [], "redeliveries": [listed]}})
        [answer] = rig.hub.answers()
        assert rig.opened_result(answer, new_boot) == ("github.get_pull_request", {"n": 1})
        assert (await rig.copy()).ended_at == start + 50 * 60  # a re-delivery restarts nothing
        rig.now[0] = start + 79 * 60
        await rig.executor.round(ENDED)
        assert await rig.ids(COPIES) == [OPERATION]
        rig.now[0] = start + 80 * 60  # 30 minutes after the end
        await rig.executor.round(ENDED)
        assert await rig.ids(COPIES) == []
        assert rig.lines[-1] == "kept_pruned count=1"

    run(store_dsn, body)


def test_a_round_without_a_whole_list_of_operations_never_ends_a_copy(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        await rig.executor.deliver(rig.routed(), result={}, gitstate=None)
        full = {"central": {"api": 3, "operations": [{"operation_id": OTHER_OPERATION}] * ops.OPERATIONS_PAGE}}
        for desired in ({"central": {"api": 3}}, full):
            rig.now[0] += 10 * ops.KEEP_S
            await rig.executor.round(desired)
            assert (await rig.copy()).ended_at is None

    run(store_dsn, body)


def test_a_due_copy_is_posted_while_listed_and_after_its_end_until_its_30_minutes_passed(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        start = rig.now[0]
        rig.hub.fail[ops.ANSWER] = HubTransportError("hub_unreachable")
        await rig.executor.deliver(rig.routed(), result={}, gitstate=None)
        rig.now[0] = start + 40 * 60  # still listed at minute 40: kept and due
        rig.hub.fail[ops.ANSWER] = HubTransportError("hub_unreachable")
        await rig.executor.round(LISTED)
        assert (await rig.copy()).due
        rig.now[0] = start + 45 * 60  # the hub ended it (for example `expired`) while the post was due
        rig.hub.fail[ops.ANSWER] = HubTransportError("hub_unreachable")
        await rig.executor.round(ENDED)
        assert (await rig.copy()).due
        rig.hub.calls.clear()
        rig.now[0] = start + 75 * 60  # 30 minutes after the end: dropped unposted
        await rig.executor.round(ENDED)
        assert rig.hub.calls == []
        assert await rig.ids(COPIES) == []
        assert rig.lines[-1] == "kept_pruned count=1"

    run(store_dsn, body)


# -- the re-deliveries -----------------------------------------------------------------------------------------------


def redelivery(rig: Rig, boot: keys.Identity, signer: keys.Identity, device: str) -> ops.Redelivery:
    return ops.Redelivery(
        operation=OPERATION,
        session=SESSION,
        device=device,
        boot_key=b64u_encode(boot.kem_public()),
        boot_sig=rig.boot_sig(signer, boot),
        at=AT,
    )


def test_a_re_delivery_after_a_move_seals_the_copies_anew_for_the_new_device(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        result = {"sha": "c" * 40}
        await rig.executor.deliver(rig.routed("github.commit"), result=result, gitstate=GITSTATE)
        rig.hub.calls.clear()
        new_boot = identity()
        await rig.executor.redeliveries([redelivery(rig, new_boot, rig.moved_keys, MOVED)])
        first, second = rig.hub.answers()
        assert rig.opened_gitstate(first, rig.moved_keys) == GITSTATE
        assert rig.opened_result(second, new_boot) == ("github.commit", result)
        with pytest.raises(CryptoError):
            rig.opened_result(second, rig.boot)
        await rig.executor.redeliveries([redelivery(rig, new_boot, rig.moved_keys, MOVED)])
        assert len(rig.hub.calls) == 2  # answered once per request

    run(store_dsn, body)


def test_a_re_delivery_of_a_result_without_git_metadata_replaces_its_due_post(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        rig.hub.fail[ops.ANSWER] = HubTransportError("hub_unreachable")
        await rig.executor.deliver(rig.routed(), result={"n": 1}, gitstate=None)
        assert (await rig.copy()).due
        rig.hub.calls.clear()
        new_boot = identity()
        entry = vars(redelivery(rig, new_boot, rig.moved_keys, MOVED))
        listed = {
            "operation_id": entry["operation"],
            "session_id": entry["session"],
            "device_id": entry["device"],
            "boot_key": entry["boot_key"],
            "boot_sig": entry["boot_sig"],
            "at": entry["at"],
        }
        await rig.executor.round({"central": {"api": 3, "redeliveries": [listed]}})
        [answer] = rig.hub.answers()
        assert rig.opened_result(answer, new_boot) == ("github.get_pull_request", {"n": 1})
        assert not (await rig.copy()).due
        assert rig.lines[-1] == f"redelivery_delivered operation={OPERATION} gitstate=False"

    run(store_dsn, body)


def test_a_re_delivery_without_a_copy_or_with_a_foreign_boot_key_is_gone(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        new_boot = identity()
        await rig.executor.redeliveries([redelivery(rig, new_boot, rig.moved_keys, MOVED)])
        assert rig.hub.answers() == [{"operation_id": OPERATION, "kind": "result_gone"}]
        assert rig.lines[-1] == f"redelivery_gone operation={OPERATION} reason=no_copy"
        await rig.executor.deliver(rig.routed(), result={}, gitstate=None)
        forged = redelivery(rig, new_boot, rig.device_keys, MOVED)  # signed by a device the entry does not name
        assert await rig.executor.redeliver(forged)
        assert rig.hub.answers()[-1] == {"operation_id": OPERATION, "kind": "result_gone"}
        assert rig.lines[-1] == f"redelivery_gone operation={OPERATION} reason=signature_invalid"

    run(store_dsn, body)


def test_a_waiting_re_delivery_from_an_unknown_device_stops_the_due_post_of_the_old_copy(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        rig.hub.fail[ops.ANSWER] = HubTransportError("hub_unreachable")
        outcome = await rig.executor.deliver(rig.routed("github.commit"), result={}, gitstate=GITSTATE)
        assert outcome == "post_failed"
        rig.hub.calls.clear()
        new_boot = identity()
        listed = {
            "operation_id": OPERATION,
            "session_id": SESSION,
            "device_id": OTHER_OPERATION,  # a device this executor's platform log does not know yet
            "boot_key": b64u_encode(new_boot.kem_public()),
            "boot_sig": rig.boot_sig(rig.moved_keys, new_boot),
            "at": AT,
        }
        await rig.executor.round({"central": {"api": 3, "redeliveries": [listed]}})
        assert rig.hub.calls == []  # neither the old copy's git metadata nor its result
        assert (await rig.copy()).due is False
        assert rig.executor.memory.redelivered == set()  # the request waits for the device and is asked again
        assert rig.lines[-1] == f"redelivery_waiting operation={OPERATION} reason=device_unknown"

    run(store_dsn, body)


def test_a_re_delivery_for_an_unknown_device_waits_and_a_failed_gone_is_tried_again(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        waiting = redelivery(rig, identity(), rig.moved_keys, OTHER_OPERATION)
        assert not await rig.executor.redeliver(waiting)
        assert rig.hub.calls == []
        rig.hub.fail[ops.ANSWER] = HubTransportError("hub_unreachable")
        found = redelivery(rig, identity(), rig.moved_keys, MOVED)
        await rig.executor.redeliveries([found])
        assert rig.executor.memory.redelivered == set()
        await rig.executor.redeliveries([found])
        assert rig.executor.memory.redelivered == {(OPERATION, AT)}

    run(store_dsn, body)


# -- what it keeps ---------------------------------------------------------------------------------------------------


BOOT_KEY = b64u_encode(b"\x02" * 32)
MANY = 300


def op(index: int) -> str:
    return f"01a27ea7-0000-7000-8000-{index + 100:012d}"


def blank(**more: Any) -> ops.Copy:
    return ops.Copy(SESSION, "github.commit", b"\x00", None, DEVICE, BOOT_KEY, **more)


def test_the_kept_values_end_only_after_keep_s_however_many_there_are(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        kept, old, open_ = rig.kept, op(-1), op(-2)
        await kept.keep_params(old, ops.Params(SESSION, "github.commit", [], 0.0))
        await kept.keep(old, blank(), 0.0)
        await kept.mark(frozenset(), 0.0)  # the old copy's operation ended at 0
        await kept.keep(open_, blank(), 0.0)  # still listed: never ends here
        for index in range(MANY):
            await kept.keep_params(op(index), ops.Params(SESSION, "github.commit", [], 1.0))
            await kept.keep(op(MANY + index), blank(), 1.0)
        await kept.mark(frozenset({open_}), 1.0)
        assert await kept.prune(ops.KEEP_S) == 2
        assert (len(await rig.ids(PARAMS_TABLE)), len(await rig.ids(COPIES))) == (MANY, MANY + 1)
        assert await kept.prune(ops.KEEP_S + 1.0) == 2 * MANY
        assert await rig.ids(COPIES) == [open_]
        assert await rig.ids(PARAMS_TABLE) == []
        assert await kept.prune(10 * ops.KEEP_S) == 0

    run(store_dsn, body)


def test_the_end_of_an_operation_is_marked_once_and_cleared_while_it_is_listed(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        kept, a, b = rig.kept, op(1), op(2)
        await kept.keep(a, blank(), 0.0)
        await kept.keep(b, blank(), 0.0)
        await kept.mark(frozenset({a, "x"}), 10.0)  # an ID of another form matches nothing
        assert ((await rig.copy(a)).ended_at, (await rig.copy(b)).ended_at) == (None, 10.0)
        await kept.mark(frozenset({a}), 20.0)
        assert (await rig.copy(b)).ended_at == 10.0  # the first round that found it absent counts
        await kept.mark(frozenset({a, b}), 30.0)
        assert (await rig.copy(b)).ended_at is None  # listed again: open as the hub says
        await kept.mark(frozenset(), 40.0)
        await kept.keep(b, blank(), 50.0)  # a newer result of the operation: kept anew, open and due
        assert ((await rig.copy(a)).ended_at, (await rig.copy(b)).ended_at) == (40.0, None)
        assert [found for found, _ in await kept.due()] == [a, b]
        assert await kept.copy(op(3)) is None
        assert await kept.params(op(3)) is None

    run(store_dsn, body)


def test_due_copies_come_in_the_order_they_were_kept(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        for index, at in ((1, 30.0), (2, 10.0), (3, 20.0)):
            await rig.kept.keep(op(index), blank(), at)
        assert await rig.kept.settle(op(3), await rig.copy(op(3)), False)
        assert [found for found, _ in await rig.kept.due()] == [op(2), op(1)]

    run(store_dsn, body)


def test_the_post_of_an_older_copy_never_settles_a_newer_one(store_dsn: str) -> None:
    """The race set aside in #1462: a copy whose post ran while a newer result of the same operation was kept
    meanwhile notes its post only on its own stored copy (`Copy.version`), so the newer copy stays due."""

    async def body(rig: Rig) -> None:
        older = blank()
        await rig.kept.keep(op(1), older, 1.0)
        assert older.version == 1
        newer = blank()
        await rig.kept.keep(op(1), newer, 2.0)  # a newer result of the operation, kept while the older one posted
        assert (newer.version, (await rig.copy(op(1))).version) == (2, 2)
        assert not await rig.kept.settle(op(1), older, False)  # the older post's note touches nothing
        assert (await rig.copy(op(1))).due
        assert await rig.kept.settle(op(1), newer, False)
        assert not (await rig.copy(op(1))).due

    run(store_dsn, body)


def test_a_post_that_raced_a_newer_result_leaves_that_result_due(store_dsn: str) -> None:
    """The executor's own path of the race: while the post of a copy is under way, a newer result of the operation is
    kept; the end of the older post (delivered or failed) leaves the newer copy due, and the next round posts it."""

    async def body(rig: Rig) -> None:
        await rig.executor.deliver(rig.routed(), result={"n": 1}, gitstate=None)
        older = await rig.copy()
        await rig.executor.deliver(rig.routed(), result={"n": 2}, gitstate=None)
        newer = await rig.copy()
        await rig.kept.settle(OPERATION, newer, True)  # the newer copy's own post is still due
        to_boot, down = rig.executor._sealed(older, OPERATION, rig.known[DEVICE])
        assert await rig.executor._post(OPERATION, older, down, to_boot, "result") == "delivered"
        assert (await rig.copy()).due
        rig.hub.fail[ops.ANSWER] = HubTransportError("down")
        assert await rig.executor._post(OPERATION, older, down, to_boot, "result") == "post_failed"
        assert (await rig.copy()).version == newer.version
        rig.hub.calls.clear()
        await rig.executor.post_due()
        assert [rig.opened_result(body, rig.boot)[1] for body in rig.hub.answers("result")] == [{"n": 2}]
        assert not (await rig.copy()).due

    run(store_dsn, body)


def test_the_store_holds_only_what_is_sealed(store_dsn: str) -> None:
    """Rule E-62: the result, the git metadata and the items are stored as ciphertext only this executor opens."""

    async def body(rig: Rig) -> None:
        secret = "token-value-that-must-not-be-stored-in-clear"
        rig.offer(rig.item("params", {"params": {**PARAMS, "body": secret}}))
        await rig.executor.checks([check()])
        await rig.executor.deliver(rig.routed("github.commit"), result={"body": secret}, gitstate=GITSTATE)
        async with session(rig.kept.pool) as conn:
            copies = await (await conn.execute("SELECT result, gitstate FROM runner.central_kept_copy")).fetchall()
            items = await (await conn.execute("SELECT items::text FROM runner.central_kept_params")).fetchall()
        stored = b"".join(bytes(value) for row in copies for value in row) + items[0][0].encode()
        assert secret.encode() not in stored
        assert b"merge_prep" not in stored
        assert b64u_encode(secret.encode()) not in items[0][0]

    run(store_dsn, body)


def test_a_restart_loses_no_copy_and_no_pre_check(store_dsn: str) -> None:
    """The daemon stops after a failed post and starts again: a new process with a new pool and an empty memory posts
    the due copy from the store, serves a re-delivery from it, still has the pre-check's items and ends the copy
    `KEEP_S` after the hub ended its operation."""

    async def body(rig: Rig) -> None:
        start = rig.now[0]
        params = rig.item("params", {"params": PARAMS})
        rig.offer(params)
        await rig.executor.checks([check()])
        result = {"sha": "c" * 40}
        rig.hub.fail[ops.ANSWER] = HubTransportError("hub_unreachable")
        outcome = await rig.executor.deliver(rig.routed("github.commit"), result=result, gitstate=GITSTATE)
        assert outcome == "post_failed"
        await rig.kept.pool.close()  # the daemon stops

        pool = await open_pool(store_dsn, min_size=1, max_size=2)
        try:
            rig.kept = ops.Kept(pool)
            rig.executor = rig.started(rig.kept)  # it starts again: nothing in memory
            rig.hub.calls.clear()
            rig.now[0] = start + 60
            await rig.executor.round(LISTED)
            first, second = rig.hub.answers()
            assert rig.opened_gitstate(first, rig.device_keys) == GITSTATE
            assert rig.opened_result(second, rig.boot) == ("github.commit", result)
            assert not (await rig.copy()).due
            kept = await rig.kept.params(OPERATION)
            assert kept is not None
            assert kept.items == [params]
            new_boot = identity()
            await rig.executor.redeliveries([redelivery(rig, new_boot, rig.moved_keys, MOVED)])
            assert rig.opened_result(rig.hub.answers()[-1], new_boot) == ("github.commit", result)
            rig.now[0] = start + 120
            await rig.executor.round(ENDED)
            rig.now[0] = start + 120 + ops.KEEP_S
            await rig.executor.round(ENDED)
            assert await rig.ids(COPIES) == []
            assert await rig.ids(PARAMS_TABLE) == []
        finally:
            await pool.close()

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("desired", "found"),
    [
        (None, None),
        ({"central": {"api": 3}}, None),  # no list: an older hub tells nothing about the end
        ({"central": {"operations": "x"}}, None),
        ({"central": {"operations": [{"operation_id": OPERATION}] * ops.OPERATIONS_PAGE}}, None),  # may be cut
        ({"central": {"operations": []}}, frozenset()),
        ({"central": {"operations": [{"operation_id": OPERATION}, {"operation_id": 7}, "x"]}}, frozenset({OPERATION})),
    ],
)
def test_only_a_whole_list_of_operations_tells_which_ended(desired: Any, found: Any) -> None:
    assert ops.operation_ids(desired) == found


# -- the lists of the desired state ----------------------------------------------------------------------------------


def test_a_round_reads_the_lists_and_skips_a_malformed_entry(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        rig.offer(rig.item("params", {"params": PARAMS}))
        listed = {"operation_id": OPERATION, "session_id": SESSION, "device_id": DEVICE, "at": AT}
        desired = {
            "central": {
                "api": 3,
                "checks": [{**listed, "type": "github.get_pull_request"}, {**listed, "operation_id": "x"}, "x"],
                "redeliveries": [{**listed, "device_id": MOVED, "boot_key": "", "boot_sig": "s"}],
            }
        }
        rig.now[0] += ops.KEEP_S
        await rig.executor.round(desired)
        assert rig.hub.targets() == [ops.PEEK, ops.ANSWER, ops.TAKE]

    run(store_dsn, body)


def test_an_operation_entry_names_its_hand_over() -> None:
    entry = {
        "operation_id": OPERATION,
        "session_id": SESSION,
        "device_id": DEVICE,
        "type": "github.commit",
        "handover": True,
        "boot_key": "k",
        "boot_sig": "s",
    }
    assert ops.routed(entry) == ops.Routed(OPERATION, SESSION, DEVICE, "github.commit", "k", "s")
    assert ops.routed({**entry, "handover": False}) is None
    assert ops.routed({k: v for k, v in entry.items() if k != "handover"}) is None
    with pytest.raises(wire.ResponseInvalid):
        ops.routed({**entry, "boot_key": None})


@pytest.mark.parametrize(
    ("answer", "kind", "state"),
    [
        ({"pending": True}, "params", "pending"),
        ({"gone": True}, "result", "gone"),
        ({"lost": "result_lost"}, "result", "lost"),
        ({"items": []}, "params", "value"),
        ({"sealed": "AA", "sig": "s"}, "check", "value"),
        ({"sealed": "AA", "sig": "s", "key": {}}, "result", "value"),
    ],
)
def test_a_peek_answer_of_each_form(answer: Json, kind: str, state: str) -> None:
    assert ops._peeked(answer, kind).state == state


@pytest.mark.parametrize(
    ("answer", "kind"),
    [
        ({}, "params"),
        ({"pending": False}, "params"),
        ({"lost": "other"}, "result"),
        ({"items": {}}, "params"),
        ({"sealed": 1, "sig": "s"}, "result"),
        ({"gone": 1}, "result"),
        ({"lost": []}, "result"),  # unhashable: refused, not a TypeError that would end the round
        ({"lost": {}}, "params"),
        ({"sealed": "AA", "sig": "s"}, "params"),  # a seal is no answer for the items
        ({"items": []}, "result"),  # items are no answer for a seal
    ],
)
def test_a_peek_answer_of_another_form_is_refused(answer: Json, kind: str) -> None:
    with pytest.raises(wire.ResponseInvalid):
        ops._peeked(answer, kind)
