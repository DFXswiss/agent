"""U-RUN-central-operations (rule E-62, ADR-538 section 4b, step P4 part 3): the central executor's part of the
operation protocol over the hub's transfer relay - it answers a pre-check with the sealed items it opened and kept,
delivers a result sealed to the session's boot key and the git metadata sealed to the session device's key, each
signed, keeps its own copies and serves a re-delivery from them, and answers what it cannot serve (`params_lost`,
`params_invalid`, `upstream_error`, `result_gone`). The switch is off: `run` does nothing.

The hub is a double of the relay's routes; no store is needed."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Coroutine
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.central import handover, role
from agent_runner.central import operations as ops
from agent_runner.crypto import keys
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.reconcile import wire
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
    def __init__(self) -> None:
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
        self.executor = ops.Executor(
            device=EXECUTOR,
            seq=SEQ,
            kem=self.executor_keys.kem,
            signing=self.executor_keys.sig,
            devices=self.known.get,
            relay=ops.Relay(self.hub.request),
            wall=lambda: self.now[0],
            memory=ops.Memory(),
            log=self.lines.append,
            prechecks={"github.get_pull_request": self.precheck},
        )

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


def run(body: Callable[[Rig], Coroutine[Any, Any, None]]) -> None:
    asyncio.run(body(Rig()))


def check(op_type: str = "github.get_pull_request", *, at: str = AT, device: str = DEVICE) -> ops.Check:
    return ops.Check(operation=OPERATION, session=SESSION, device=device, type=op_type, at=at)


# -- the switch ------------------------------------------------------------------------------------------------------


def test_the_switch_is_off_and_run_touches_nothing() -> None:
    assert ops.ENABLED is False
    desired = {"central": {"api": 3, "checks": [{"operation_id": OPERATION}]}}
    asyncio.run(ops.run(object(), desired))  # an object with no attribute: nothing of it is read


def test_switched_on_it_still_waits_for_api_3_and_the_role(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ops, "ENABLED", True)
    asked: list[object] = []

    def acting(context: object, desired: object) -> bool:
        asked.append(desired)
        return False

    monkeypatch.setattr(role, "acting", acting)
    asyncio.run(ops.run(object(), {"central": {"api": 2}}))
    asyncio.run(ops.run(object(), None))
    assert asked == []
    asyncio.run(ops.run(object(), {"central": {"api": 3}}))
    assert asked == [{"central": {"api": 3}}]  # not a central executor now: no round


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


def test_a_pre_check_opens_keeps_answers_then_takes() -> None:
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
        kept = rig.executor.memory.kept.params[OPERATION]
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

    run(body)


def test_a_new_attempt_of_the_same_operation_is_answered_again() -> None:
    async def body(rig: Rig) -> None:
        rig.offer(rig.item("params", {"params": PARAMS}))
        await rig.executor.checks([check()])
        rig.offer(rig.item("params", {"params": PARAMS}))
        await rig.executor.checks([check(at="2026-12-16T10:01:00.000Z")])
        assert len(rig.hub.answers("check")) == 2

    run(body)


def test_a_type_without_a_central_pre_check_is_rejected_upstream_error() -> None:
    async def body(rig: Rig) -> None:
        rig.offer(rig.item("params", {"params": PARAMS}))
        await rig.executor.checks([check("mail.find")])
        assert rig.opened_check(rig.hub.answers("check")[0]) == {
            "data": {"error": {"code": "upstream_error", "message": ops.UNSUPPORTED}},
            "outcome": "rejected",
        }
        assert rig.prechecked == []
        assert rig.hub.targets()[-1] == ops.TAKE

    run(body)


def test_lost_items_are_rejected_params_lost_and_nothing_is_taken() -> None:
    async def body(rig: Rig) -> None:
        rig.hub.values[(OPERATION, "params")] = {"lost": "params_lost"}
        await rig.executor.checks([check()])
        assert rig.hub.targets() == [ops.PEEK, ops.ANSWER]
        assert rig.opened_check(rig.hub.answers("check")[0])["data"]["error"]["code"] == "params_lost"
        assert OPERATION not in rig.executor.memory.kept.params

    run(body)


def test_pending_items_are_asked_for_again_with_the_next_round() -> None:
    async def body(rig: Rig) -> None:
        await rig.executor.checks([check()])
        assert rig.hub.targets() == [ops.PEEK]
        assert rig.executor.memory.answered == set()
        rig.offer(rig.item("params", {"params": PARAMS}))
        await rig.executor.checks([check()])
        assert rig.hub.targets() == [ops.PEEK, ops.PEEK, ops.ANSWER, ops.TAKE]

    run(body)


@pytest.mark.parametrize(
    ("named", "why"),
    [({"executor": MOVED}, "another executor"), ({"seq": SEQ + 1}, "another certification")],
)
def test_an_item_for_another_executor_is_rejected_params_invalid(named: Json, why: str) -> None:
    async def body(rig: Rig) -> None:
        rig.offer(rig.item("params", {"params": PARAMS}, **named))
        await rig.executor.checks([check()])
        verdict = rig.opened_check(rig.hub.answers("check")[0])
        assert verdict["data"]["error"]["code"] == "params_invalid", why
        assert rig.prechecked == []
        assert OPERATION not in rig.executor.memory.kept.params
        assert rig.lines[0] == f"check_refused operation={OPERATION} code=params_invalid"

    run(body)


def test_a_broken_or_incomplete_set_of_items_is_rejected_params_invalid() -> None:
    async def body(rig: Rig) -> None:
        broken = rig.item("params", {"params": PARAMS})
        broken["content"] = b64u_encode(b"\x00" * 64)
        for items in ([broken], [rig.item("gitstate", GITSTATE)], [rig.item("params", {"params": PARAMS})] * 2):
            rig.offer(*items)
            assert (await rig.executor._verdict(check(), {"items": items})).data["error"]["code"] == "params_invalid"
        assert (await rig.executor._verdict(check(), {"items": "none"})).data["error"]["code"] == "params_invalid"

    run(body)


def test_an_upward_transfer_waits_for_the_archive_channel() -> None:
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

    run(body)


def test_a_device_unknown_to_the_platform_log_waits() -> None:
    async def body(rig: Rig) -> None:
        rig.offer(rig.item("params", {"params": PARAMS}))
        await rig.executor.checks([check(device=OTHER_OPERATION)])
        assert rig.hub.calls == []
        assert rig.lines == [f"check_waiting operation={OPERATION} reason=device_unknown"]

    run(body)


def test_a_failed_answer_keeps_the_items_and_is_tried_again() -> None:
    async def body(rig: Rig) -> None:
        rig.offer(rig.item("params", {"params": PARAMS}))
        rig.hub.fail[ops.ANSWER] = HubTransportError("hub_unreachable")
        await rig.executor.checks([check()])
        assert rig.hub.targets() == [ops.PEEK, ops.ANSWER]
        assert (OPERATION, "params") in rig.hub.values
        assert rig.lines == [f"check_failed operation={OPERATION} error=HubTransportError"]
        await rig.executor.checks([check()])
        assert rig.hub.targets()[2:] == [ops.PEEK, ops.ANSWER, ops.TAKE]

    run(body)


def test_a_refused_peek_and_a_failed_take_are_logged() -> None:
    async def body(rig: Rig) -> None:
        rig.hub.fail[ops.PEEK] = HubRefusal(404, "not_found")
        await rig.executor.checks([check()])
        assert rig.lines == [f"check_failed operation={OPERATION} error=HubRefusal code=not_found"]
        rig.offer(rig.item("params", {"params": PARAMS}))
        rig.hub.fail[ops.TAKE] = HubTransportError("hub_unreachable")
        await rig.executor.checks([check()])
        assert rig.lines[-1] == f"take_failed operation={OPERATION} error=HubTransportError"
        assert rig.executor.memory.answered == {(OPERATION, AT)}  # answered: the hub drops the items at the end

    run(body)


def test_a_pre_check_answer_above_the_relays_bound_is_refused_size_exceeded() -> None:
    async def body(rig: Rig) -> None:
        async def large(found: ops.Check, params: Any, gitstate: Any) -> ops.Verdict:
            return ops.Verdict("passed", {"blob": "x" * (handover.RELAY_BYTES + 1)})

        rig.executor.prechecks = {"github.get_pull_request": large}
        rig.offer(rig.item("params", {"params": PARAMS}))
        await rig.executor.checks([check()])
        assert rig.opened_check(rig.hub.answers("check")[0])["data"]["error"]["code"] == "size_exceeded"

    run(body)


# -- the results -----------------------------------------------------------------------------------------------------


def test_a_result_is_sealed_to_the_boot_key_signed_and_kept() -> None:
    async def body(rig: Rig) -> None:
        result = {"number": 42, "state": "open", "title": "Grüsse aus Zürich"}
        assert await rig.executor.deliver(rig.routed(), result=result, gitstate=None) == "delivered"
        [answer] = rig.hub.answers()
        assert answer["kind"] == "result"
        assert rig.opened_result(answer, rig.boot) == ("github.get_pull_request", result)
        copy = rig.executor.memory.kept.copies[OPERATION]
        own = handover.result_fields(executor=EXECUTOR, operation_id=OPERATION, session_id=SESSION, recipient=EXECUTOR)
        assert handover.open_result(rig.executor_keys.kem, own, copy.result) == ("github.get_pull_request", result)
        assert copy.gitstate is None
        with pytest.raises(CryptoError):  # the copy is sealed to the executor alone
            handover.open_result(rig.boot.kem, own, copy.result)

    run(body)


def test_the_git_metadata_answer_goes_before_the_result_to_the_device_key() -> None:
    async def body(rig: Rig) -> None:
        outcome = await rig.executor.deliver(rig.routed("github.commit"), result={"sha": "c" * 40}, gitstate=GITSTATE)
        assert outcome == "delivered"
        first, second = rig.hub.answers()
        assert (first["kind"], second["kind"]) == ("gitstate", "result")
        assert rig.opened_gitstate(first, rig.device_keys) == GITSTATE
        assert rig.executor.memory.kept.copies[OPERATION].gitstate is not None

    run(body)


@pytest.mark.parametrize(("op_type", "gitstate"), [("github.commit", None), ("github.get_pull_request", GITSTATE)])
def test_git_metadata_comes_exactly_with_the_operations_that_change_git_state(op_type: str, gitstate: Any) -> None:
    async def body(rig: Rig) -> None:
        assert await rig.executor.deliver(rig.routed(op_type), result={}, gitstate=gitstate) == "gitstate_missing"
        assert rig.hub.calls == []

    run(body)


def test_a_boot_key_the_registering_device_did_not_sign_gets_nothing() -> None:
    async def body(rig: Rig) -> None:
        stranger = identity()
        forged = rig.routed(boot_key=b64u_encode(stranger.kem_public()))
        assert await rig.executor.deliver(forged, result={}, gitstate=None) == "boot_invalid"
        other = rig.routed(boot_sig=rig.boot_sig(rig.device_keys, rig.boot, OTHER_OPERATION))
        assert await rig.executor.deliver(other, result={}, gitstate=None) == "boot_invalid"
        signed_by_other = rig.routed(boot_sig=rig.boot_sig(rig.moved_keys, rig.boot))
        assert await rig.executor.deliver(signed_by_other, result={}, gitstate=None) == "boot_invalid"
        assert rig.hub.calls == []
        assert rig.executor.memory.kept.copies == {}
        unknown = rig.routed(device=OTHER_OPERATION)
        assert await rig.executor.deliver(unknown, result={}, gitstate=None) == "device_unknown"

    run(body)


def test_a_result_above_the_relays_bound_waits_for_the_chunked_form() -> None:
    async def body(rig: Rig) -> None:
        large = {"body": "x" * handover.RELAY_BYTES}
        assert await rig.executor.deliver(rig.routed(), result=large, gitstate=None) == "size_exceeded"
        assert rig.hub.calls == []
        assert rig.executor.memory.kept.copies == {}

    run(body)


def test_a_failed_post_keeps_the_copy_for_a_re_delivery() -> None:
    async def body(rig: Rig) -> None:
        rig.hub.fail[ops.ANSWER] = HubRefusal(503, "unavailable")
        assert await rig.executor.deliver(rig.routed(), result={"n": 1}, gitstate=None) == "post_failed"
        assert OPERATION in rig.executor.memory.kept.copies
        assert rig.lines == [f"result_failed operation={OPERATION} error=HubRefusal code=unavailable"]

    run(body)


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


def test_a_re_delivery_after_a_move_seals_the_copies_anew_for_the_new_device() -> None:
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

    run(body)


def test_a_re_delivery_without_a_copy_or_with_a_foreign_boot_key_is_gone() -> None:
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

    run(body)


def test_a_re_delivery_for_an_unknown_device_waits_and_a_failed_gone_is_tried_again() -> None:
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

    run(body)


# -- what it keeps ---------------------------------------------------------------------------------------------------


def test_the_kept_values_end_after_keep_s_and_beyond_kept_max() -> None:
    kept = ops.Kept()
    kept.params["old"] = ops.Params(SESSION, "github.commit", [], 0.0)
    kept.copies["new"] = ops.Copy(SESSION, "github.commit", b"", None, ops.KEEP_S - 1.0)
    assert kept.prune(ops.KEEP_S) == 1
    assert (list(kept.params), list(kept.copies)) == ([], ["new"])
    for index in range(ops.KEPT_MAX + 2):
        kept.params[f"p{index}"] = ops.Params(SESSION, "github.commit", [], float(ops.KEEP_S + index))
    assert kept.prune(ops.KEEP_S) == 3
    assert "new" not in kept.copies
    assert "p0" not in kept.params
    assert "p1" not in kept.params
    assert len(kept.params) + len(kept.copies) == ops.KEPT_MAX


# -- the lists of the desired state ----------------------------------------------------------------------------------


def test_a_round_reads_the_lists_and_skips_a_malformed_entry() -> None:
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

    run(body)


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
    ("answer", "state"),
    [
        ({"pending": True}, "pending"),
        ({"gone": True}, "gone"),
        ({"lost": "result_lost"}, "lost"),
        ({"items": []}, "value"),
        ({"sealed": "AA", "sig": "s"}, "value"),
        ({"sealed": "AA", "sig": "s", "key": {}}, "value"),
    ],
)
def test_a_peek_answer_of_each_form(answer: Json, state: str) -> None:
    assert ops._peeked(answer).state == state


@pytest.mark.parametrize(
    "answer", [{}, {"pending": False}, {"lost": "other"}, {"items": {}}, {"sealed": 1, "sig": "s"}, {"gone": 1}]
)
def test_a_peek_answer_of_another_form_is_refused(answer: Json) -> None:
    with pytest.raises(wire.ResponseInvalid):
        ops._peeked(answer)
