"""U-RUN-central-session (rule E-62, ADR-538 section 4b, step P4 part 4): the session device's part of the operation
protocol - it asks the hub's route and checks the named executor against its own confirmed executors, hands the key
to the guest and sends the guest's `params` item with its own `gitstate` item, reads, verifies, opens and takes the
pre-check answer, signs the registration's boot key, and delivers a result: the git metadata answer first, then the
result through the guest, a re-delivery at the hub's `lost`, at a value that does not verify and at a stale seal, and
`gone` only from the hub (rule E-76). It is not wired yet: nothing calls it.

The hub is a double of the protocol's routes whose requests and answers are held against their contracts; the guest
is a double of its control routes that seals and opens with the real formats and the session's boot key, its requests
and answers held against the guest contracts. One test per direction runs the central executor's own code
(`agent_runner.central.operations.Executor`) against the same hub double, so both sides read each other's values; the
executor keeps what it keeps in a real migrated store.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Coroutine, Mapping
from typing import Any, cast

import pytest

from agent_runner.central import handover, role
from agent_runner.central import operations as ops
from agent_runner.central import session as side
from agent_runner.crypto import keys
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.guestlink.errors import GuestRefused
from agent_runner.reconcile import wire
from agent_runner.store.pool import open_pool
from agent_runner.sync.http import HubRefusal, HubTransportError
from tests.platform.contracts.harness import Contracts

Json = dict[str, Any]
CONTRACTS = Contracts.load()
SESSION = "01a27f01-0000-7000-8000-000000000001"
OPERATION = "01a27f01-0000-7000-8000-000000000002"
EXECUTOR = "01a27f01-0000-7000-8000-000000000003"
DEVICE = "01a27f01-0000-7000-8000-000000000004"
SEQ = 7
PARAMS = {"repo": "example-org/example-repo", "number": 42}
GITSTATE = {
    "base_sha": "a" * 40,
    "merge_prep": {"changed": ["README.md"], "markers": ["<<<<<<< pull request (feature/x)"]},
    "modes_kept": True,
    "workspace_digest": b64u_encode(b"\x01" * 32),
}
HUB_CONTRACTS = {
    side.ROUTE: "device-central-checks-route",
    side.CHECKS: "device-central-checks-post",
    ops.PEEK: "device-central-transfers-peek",
    ops.TAKE: "device-central-transfers-take",
    ops.ANSWER: "device-central-transfers-answer",
    side.REDELIVER: "device-central-transfers-redeliver",
}


def identity() -> keys.Identity:
    return keys.Identity.from_raw(os.urandom(32), os.urandom(32))


class Hub:
    """A double of the protocol's routes: `route` answers `routed`, `peek` answers `values` or `{pending}`, `take`
    drops the value; every request and answer is held against its contract, and a target in `fail` raises once."""

    def __init__(self) -> None:
        self.routed: Json = {"executor_id": EXECUTOR, "seq": SEQ, "channel": None}
        self.values: dict[tuple[str, str], Json] = {}
        self.calls: list[tuple[str, Json]] = []
        self.fail: dict[str, Exception] = {}

    async def request(self, method: str, target: str, body: object) -> dict[str, object]:
        assert method == "POST"
        sent = cast(Json, body)
        name = HUB_CONTRACTS[target]
        CONTRACTS.validate(f"api/{name}.request.json", sent)
        self.calls.append((target, sent))
        if target in self.fail:
            raise self.fail.pop(target)
        answer: Json = {}
        if target == side.ROUTE:
            answer = self.routed
        elif target == ops.PEEK:
            answer = self.values.get((sent["operation_id"], sent["kind"]), {"pending": True})
        elif target == ops.TAKE:
            self.values.pop((sent["operation_id"], sent["kind"]), None)
        elif target == ops.ANSWER:
            kind = sent["kind"]
            self.values[(sent["operation_id"], kind)] = {name: sent[name] for name in ("sealed", "sig")}
        CONTRACTS.validate(f"api/{name}.response.json", answer)
        return dict(answer)

    def targets(self) -> list[str]:
        return [target for target, _ in self.calls]

    def sent(self, target: str) -> list[Json]:
        return [body for found, body in self.calls if found == target]


class Guest:
    """A double of the guest's control routes of a handed-over operation: it keeps the executor it was handed in memory
    only, seals the `params` item to it and opens a result with its boot key (`stale` for a seal it cannot open); an
    operation without its executor is `409 state_conflict`, as the real routes answer (`agent_guest.control_routes.
    handover`); `restart` drops every executor and draws a new boot key, as a new start of the guest does; `answer`
    replaces the result route's answer."""

    def __init__(self, boot: keys.Identity) -> None:
        self.boot = boot
        self.executors: dict[tuple[str, str], Json] = {}
        self.calls: list[str] = []
        self.answer: Json | None = None
        self.fail: Exception | None = None

    def restart(self) -> keys.Identity:
        self.executors.clear()
        self.boot = identity()
        return self.boot

    @property
    def handed(self) -> Json | None:
        return self.executors.get((SESSION, OPERATION))

    def _executor(self, session_id: str, operation_id: str) -> Json:
        found = self.executors.get((session_id, operation_id))
        if found is None:
            raise GuestRefused("handover", 409, "state_conflict")
        return found

    async def handover_executor(self, session_id: str, operation_id: str, request: Mapping[str, Any]) -> None:
        CONTRACTS.validate("guest/session-handover.request.json", dict(request))
        self.calls.append("executor")
        self.executors[(session_id, operation_id)] = dict(request)

    async def handover_params(self, session_id: str, operation_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        CONTRACTS.validate("guest/session-handover-params.request.json", {"params": dict(params)})
        self.calls.append("params")
        if self.fail is not None:
            raise self.fail
        handed = self._executor(session_id, operation_id)
        fields = handover.item_fields(kind="params", operation_id=operation_id, session_id=session_id)
        item = handover.seal_item(
            b64u_decode(handed["kem"], 32),
            fields,
            {"params": dict(params)},
            executor=handed["executor"],
            seq=handed["seq"],
        )
        answer = {"item": item}
        CONTRACTS.validate("guest/session-handover-params.response.json", answer)
        return answer

    async def handover_result(self, session_id: str, operation_id: str, sealed: str) -> dict[str, Any]:
        CONTRACTS.validate("guest/session-handover-result.request.json", {"sealed": sealed})
        self.calls.append("result")
        self._executor(session_id, operation_id)
        answer = self.answer if self.answer is not None else self._opened(session_id, operation_id, sealed)
        CONTRACTS.validate("guest/session-handover-result.response.json", answer)
        return answer

    def _opened(self, session_id: str, operation_id: str, sealed: str) -> Json:
        fields = handover.result_fields(
            executor=EXECUTOR, operation_id=operation_id, session_id=session_id, recipient=handover.BOOT
        )
        try:
            op_type, result = handover.open_result(self.boot.kem, fields, b64u_decode(sealed))
        except CryptoError:  # the guest's `Stale`: a seal this start's boot key cannot open
            return {"state": "stale", "boot_key": b64u_encode(self.boot.kem_public())}
        return {"state": "opened", "type": op_type, "result": result}


class Rig:
    def __init__(self) -> None:
        self.executor_keys = identity()
        self.device_keys = identity()
        self.boot = identity()
        self.hub = Hub()
        self.guest = Guest(self.boot)
        self.lines: list[str] = []
        self.executor = role.Executor(EXECUTOR, self.executor_keys.kem_public(), self.executor_keys.sig_public(), SEQ)
        self.confirmed = {EXECUTOR: self.executor}
        self.device = side.SessionDevice(
            device=DEVICE,
            kem=self.device_keys.kem,
            signing=self.device_keys.sig,
            request=self.hub.request,
            log=self.lines.append,
        )

    @property
    def boot_key(self) -> str:
        return b64u_encode(self.boot.kem_public())

    def sign(self, kind: str, sealed: bytes, signer: keys.Identity | None = None) -> str:
        return handover.sign_answer(
            (signer or self.executor_keys).sig,
            executor=EXECUTOR,
            kind=kind,
            operation_id=OPERATION,
            session_id=SESSION,
            sealed=sealed,
        )

    def answer(self, kind: str, body: Json, *, signer: keys.Identity | None = None) -> None:
        """A pre-check or git metadata answer sealed to the device's key and signed, held by the hub."""
        ids = handover.answer_fields(executor=EXECUTOR, operation_id=OPERATION, session_id=SESSION)
        sealed = handover.seal_answer(self.device_keys.kem_public(), kind, ids, body)
        self.hub.values[(OPERATION, kind)] = {"sealed": b64u_encode(sealed), "sig": self.sign(kind, sealed, signer)}

    def result(self, op_type: str, result: object, *, boot: keys.Identity | None = None) -> None:
        """A result sealed to the boot key (or another one) and signed, held by the hub."""
        fields = handover.result_fields(
            executor=EXECUTOR, operation_id=OPERATION, session_id=SESSION, recipient=handover.BOOT
        )
        sealed = handover.seal_result((boot or self.boot).kem_public(), fields, op_type=op_type, result=result)
        self.hub.values[(OPERATION, "result")] = {"sealed": b64u_encode(sealed), "sig": self.sign("result", sealed)}

    async def request_check(self, gitstate: Json | None = None, op_type: str = "github.commit") -> side.Requested:
        return await self.device.request_check(
            self.guest,
            self.confirmed,
            operation=OPERATION,
            session=SESSION,
            op_type=op_type,
            params=PARAMS,
            gitstate=gitstate,
        )

    async def check_answer(self) -> side.Answered:
        return await self.device.check_answer(self.executor, operation=OPERATION, session=SESSION)

    async def deliver(self, op_type: str = "github.commit", boot_key: str | None = None) -> side.Delivery:
        handed = side.Handed(OPERATION, SESSION, op_type, self.executor, boot_key or self.boot_key)
        return await self.device.deliver(self.guest, handed)


def run(body: Callable[[Rig], Coroutine[Any, Any, None]]) -> None:
    asyncio.run(body(Rig()))


# -- the route and the pre-check request -----------------------------------------------------------------------------


def test_the_route_parses_the_hubs_answer() -> None:
    assert side.parse_route({"executor_id": None, "seq": None, "channel": None}) is None
    assert side.parse_route({"executor_id": EXECUTOR, "seq": 0, "channel": "https://x.example"}) == side.Route(
        EXECUTOR, 0, "https://x.example"
    )
    for wrong in (
        {"executor_id": EXECUTOR, "seq": 1},
        {"executor_id": EXECUTOR, "seq": 1, "channel": 5},
        {"executor_id": EXECUTOR, "seq": None, "channel": None},
        {"executor_id": None, "seq": 1, "channel": None},
        {"executor_id": EXECUTOR, "seq": True, "channel": None},
        {"executor_id": EXECUTOR, "seq": -1, "channel": None},
        {"executor_id": "not-a-uuid", "seq": 1, "channel": None},
    ):
        with pytest.raises(wire.ResponseInvalid):
            side.parse_route(wrong)


def test_the_named_executor_counts_only_at_its_confirmed_certification() -> None:
    rig = Rig()
    assert side.named(rig.confirmed, side.Route(EXECUTOR, SEQ, None)) is rig.executor
    assert side.named(rig.confirmed, side.Route(EXECUTOR, SEQ + 1, None)) is None
    assert side.named(rig.confirmed, side.Route(DEVICE, SEQ, None)) is None


def test_a_precheck_request_hands_the_key_and_sends_both_items() -> None:
    async def body(rig: Rig) -> None:
        requested = await rig.request_check(GITSTATE)
        assert requested == side.Requested("sent", rig.executor, side.Route(EXECUTOR, SEQ, None))
        assert rig.guest.handed == {
            "executor": EXECUTOR,
            "seq": SEQ,
            "kem": b64u_encode(rig.executor_keys.kem_public()),
            "type": "github.commit",
        }
        assert rig.hub.targets() == [side.ROUTE, side.CHECKS]
        assert rig.hub.sent(side.ROUTE) == [{"operation_id": OPERATION, "session_id": SESSION, "type": "github.commit"}]
        [sent] = rig.hub.sent(side.CHECKS)
        opened = [
            handover.open_item(
                rig.executor_keys.kem, item, operation_id=OPERATION, session_id=SESSION, executor=EXECUTOR, seq=SEQ
            )
            for item in sent["items"]
        ]
        assert opened == [("params", {"params": PARAMS}), ("gitstate", GITSTATE)]
        assert rig.lines == [f"check_sent operation={OPERATION} type=github.commit items=2"]

    run(body)


def test_a_precheck_request_without_git_metadata_sends_the_params_item_only() -> None:
    async def body(rig: Rig) -> None:
        assert (await rig.request_check(op_type="github.get_pull_request")).state == "sent"
        [sent] = rig.hub.sent(side.CHECKS)
        assert [item["fields"]["kind"] for item in sent["items"]] == ["params"]

    run(body)


def test_no_route_or_an_unverified_executor_sends_nothing() -> None:
    async def body(rig: Rig) -> None:
        rig.hub.routed = {"executor_id": None, "seq": None, "channel": None}
        assert await rig.request_check() == side.Requested("unrouted")
        rig.hub.routed = {"executor_id": EXECUTOR, "seq": SEQ + 1, "channel": None}
        assert await rig.request_check() == side.Requested("unverified", route=side.Route(EXECUTOR, SEQ + 1, None))
        assert rig.hub.targets() == [side.ROUTE, side.ROUTE]
        assert rig.guest.calls == []
        assert rig.lines == [
            f"check_unrouted operation={OPERATION} type=github.commit",
            f"check_unverified operation={OPERATION} executor={EXECUTOR} seq={SEQ + 1}",
        ]

    run(body)


def test_a_failed_step_of_the_request_raises_and_sends_nothing_further() -> None:
    async def body(rig: Rig) -> None:
        rig.guest.fail = GuestRefused("handover", 413, "size_exceeded")
        with pytest.raises(GuestRefused):
            await rig.request_check()
        rig.guest.fail = None
        rig.hub.fail[side.CHECKS] = HubRefusal(404, "not_found")
        with pytest.raises(HubRefusal):
            await rig.request_check()
        assert rig.hub.targets() == [side.ROUTE, side.ROUTE, side.CHECKS]

    run(body)


# -- the pre-check answer --------------------------------------------------------------------------------------------


def test_the_precheck_answer_is_verified_opened_and_taken() -> None:
    async def body(rig: Rig) -> None:
        assert await rig.check_answer() == side.Answered("pending")
        data = {"dedupe": {"tree": "b" * 40}, "identity": "octo-cat"}
        rig.answer("check", {"data": data, "outcome": "passed"})
        assert await rig.check_answer() == side.Answered("verdict", ops.Verdict("passed", data))
        assert rig.hub.targets() == [ops.PEEK, ops.PEEK, ops.TAKE]
        assert (OPERATION, "check") not in rig.hub.values
        assert rig.lines == [f"check_answered operation={OPERATION} outcome=passed"]

    run(body)


def test_a_lost_or_unverified_precheck_answer_fails_retryable() -> None:
    async def body(rig: Rig) -> None:
        rig.hub.values[(OPERATION, "check")] = {"lost": "params_lost"}
        assert await rig.check_answer() == side.Answered("lost", code="params_lost", message=side.CHECK_LOST)
        rig.hub.values[(OPERATION, "check")] = {"gone": True}
        assert await rig.check_answer() == side.Answered("lost", code="check_lost", message=side.CHECK_LOST)
        lost = side.Answered("lost", code="check_lost", message=side.CHECK_UNVERIFIED)
        rig.answer("check", {"data": {}, "outcome": "passed"}, signer=identity())
        assert await rig.check_answer() == lost
        rig.answer("check", {"data": {}, "outcome": "maybe"})
        assert await rig.check_answer() == lost
        rig.answer("check", {"data": [], "outcome": "held"})
        assert await rig.check_answer() == lost
        assert ops.TAKE not in rig.hub.targets()
        assert rig.lines[-1] == f"check_unverified operation={OPERATION} code=header_invalid"

    run(body)


def test_a_failed_take_keeps_the_answer() -> None:
    async def body(rig: Rig) -> None:
        rig.answer("check", {"data": {"error": {"code": "rights_denied", "message": "No."}}, "outcome": "rejected"})
        rig.hub.fail[ops.TAKE] = HubRefusal(404, "not_found")
        assert (await rig.check_answer()).state == "verdict"
        rig.answer("check", {"data": {}, "outcome": "held"})
        rig.hub.fail[ops.TAKE] = HubTransportError("hub_unreachable")
        assert (await rig.check_answer()).verdict == ops.Verdict("held", {})
        assert rig.lines == [
            f"take_failed operation={OPERATION} kind=check error=HubRefusal code=not_found",
            f"check_answered operation={OPERATION} outcome=rejected",
            f"take_failed operation={OPERATION} kind=check error=HubTransportError",
            f"check_answered operation={OPERATION} outcome=held",
        ]

    run(body)


# -- the registration ------------------------------------------------------------------------------------------------


def test_the_registration_names_the_boot_key_with_the_devices_signature() -> None:
    rig = Rig()
    fields = rig.device.registration(operation=OPERATION, session=SESSION, boot_key=rig.boot_key)
    assert set(fields) == {"handover", "boot_key", "boot_sig"}
    assert fields["handover"] is True
    assert fields["boot_key"] == rig.boot_key
    handover.verify_boot(
        rig.device_keys.sig_public(),
        boot_key=rig.boot_key,
        operation_id=OPERATION,
        session_id=SESSION,
        boot_sig=fields["boot_sig"],
    )


# -- the delivery ----------------------------------------------------------------------------------------------------


def test_the_git_metadata_comes_first_and_both_are_taken_once_the_guest_opened_the_result() -> None:
    async def body(rig: Rig) -> None:
        assert await rig.deliver() == side.Delivery("pending", "github.commit")
        rig.answer("gitstate", GITSTATE)
        assert await rig.deliver() == side.Delivery("pending", "github.commit")
        assert (OPERATION, "gitstate") in rig.hub.values  # held unapplied, not taken before the result
        rig.result("github.commit", {"sha": "c" * 40})
        found = await rig.deliver()
        assert found == side.Delivery("opened", "github.commit", {"sha": "c" * 40}, GITSTATE)
        assert not found.merge_unknown
        assert rig.hub.targets()[-4:] == [ops.PEEK, ops.PEEK, ops.TAKE, ops.TAKE]
        assert [body["kind"] for body in rig.hub.sent(ops.TAKE)] == ["result", "gitstate"]
        assert rig.hub.values == {}
        assert rig.lines[-1] == f"delivery_opened operation={OPERATION} gitstate=True"

    run(body)


def test_an_operation_without_git_metadata_reads_the_result_only() -> None:
    async def body(rig: Rig) -> None:
        rig.result("github.get_pull_request", {"number": 42})
        found = await rig.deliver("github.get_pull_request")
        assert found == side.Delivery("opened", "github.get_pull_request", {"number": 42}, None)
        assert [body["kind"] for body in rig.hub.sent(ops.PEEK)] == ["result"]
        assert [body["kind"] for body in rig.hub.sent(ops.TAKE)] == ["result"]

    run(body)


def test_a_lost_value_is_asked_for_again_with_the_current_boot_key() -> None:
    async def body(rig: Rig) -> None:
        rig.hub.values[(OPERATION, "gitstate")] = {"lost": "gitstate_lost"}
        assert await rig.deliver() == side.Delivery("asked", "github.commit")
        rig.answer("gitstate", GITSTATE)
        rig.hub.values[(OPERATION, "result")] = {"lost": "result_lost"}
        assert await rig.deliver() == side.Delivery("asked", "github.commit")
        for sent in rig.hub.sent(side.REDELIVER):
            assert (sent["operation_id"], sent["boot_key"]) == (OPERATION, rig.boot_key)
            handover.verify_boot(
                rig.device_keys.sig_public(),
                boot_key=rig.boot_key,
                operation_id=OPERATION,
                session_id=SESSION,
                boot_sig=sent["boot_sig"],
            )
        assert len(rig.hub.sent(side.REDELIVER)) == 2
        assert ops.TAKE not in rig.hub.targets()
        assert f"delivery_lost operation={OPERATION} kind=result code=result_lost" in rig.lines

    run(body)


def test_a_value_that_does_not_verify_counts_as_lost() -> None:
    async def body(rig: Rig) -> None:
        rig.answer("gitstate", GITSTATE, signer=identity())
        assert await rig.deliver() == side.Delivery("asked", "github.commit")
        rig.answer("gitstate", GITSTATE)
        rig.result("github.commit", {"sha": "c" * 40})
        rig.hub.values[(OPERATION, "result")]["sig"] = rig.sign("result", b"another value")
        assert await rig.deliver() == side.Delivery("asked", "github.commit")
        assert rig.guest.calls == []
        assert rig.lines[0] == f"delivery_unverified operation={OPERATION} kind=gitstate code=signature_invalid"
        assert f"delivery_unverified operation={OPERATION} kind=result code=signature_invalid" in rig.lines

    run(body)


def test_a_stale_seal_is_asked_for_again_with_the_guests_boot_key() -> None:
    async def body(rig: Rig) -> None:
        earlier = identity()
        rig.result("github.get_pull_request", {"number": 42}, boot=earlier)
        found = await rig.deliver("github.get_pull_request", boot_key=b64u_encode(earlier.kem_public()))
        assert found == side.Delivery("asked", "github.get_pull_request")
        [sent] = rig.hub.sent(side.REDELIVER)
        assert sent["boot_key"] == rig.boot_key
        assert ops.TAKE not in rig.hub.targets()
        rig.guest.answer = {"state": "stale"}
        with pytest.raises(wire.ResponseInvalid):
            await rig.deliver("github.get_pull_request")

    run(body)


def test_a_restarted_guest_gets_its_executor_again_and_the_result_for_its_new_boot_key() -> None:
    """The guest keeps the executor only in memory: after a restart (or a move of the session) its result route
    answers `409 state_conflict` until it is handed the executor again, and its new boot key cannot open the seal made
    for the earlier one. The delivery hands the executor again, asks for the result with the new boot key and opens
    what the executor sealed to it."""

    async def body(rig: Rig) -> None:
        assert (await rig.request_check(GITSTATE)).state == "sent"
        rig.answer("gitstate", GITSTATE)
        rig.result("github.commit", {"sha": "c" * 40})
        new = rig.guest.restart()
        with pytest.raises(GuestRefused) as refused:  # what the real route answers without the PUT
            await rig.guest.handover_result(SESSION, OPERATION, "c2VhbGVk")
        assert (refused.value.status, refused.value.error) == (409, "state_conflict")
        new_key = b64u_encode(new.kem_public())
        assert await rig.deliver() == side.Delivery("asked", "github.commit")
        [sent] = rig.hub.sent(side.REDELIVER)
        assert sent["boot_key"] == new_key
        handover.verify_boot(
            rig.device_keys.sig_public(),
            boot_key=new_key,
            operation_id=OPERATION,
            session_id=SESSION,
            boot_sig=sent["boot_sig"],
        )
        assert ops.TAKE not in rig.hub.targets()
        rig.answer("gitstate", GITSTATE)  # the executor answers the re-delivery: both again, the result to the new key
        rig.result("github.commit", {"sha": "c" * 40}, boot=new)
        found = await rig.deliver(boot_key=new_key)
        assert found == side.Delivery("opened", "github.commit", {"sha": "c" * 40}, GITSTATE)
        assert rig.guest.calls == ["executor", "params", "result", "executor", "result", "executor", "result"]
        assert rig.guest.handed == {
            "executor": EXECUTOR,
            "seq": SEQ,
            "kem": b64u_encode(rig.executor_keys.kem_public()),
            "type": "github.commit",
        }

    run(body)


def test_gone_ends_the_operation_and_marks_the_merge_state_unknown() -> None:
    async def body(rig: Rig) -> None:
        rig.hub.values[(OPERATION, "gitstate")] = {"gone": True}
        gone = await rig.deliver("github.merge_base")
        assert gone == side.Delivery("gone", "github.merge_base")
        assert gone.merge_unknown
        rig.answer("gitstate", GITSTATE)
        rig.hub.values[(OPERATION, "result")] = {"gone": True}
        assert (await rig.deliver("github.merge_base")).merge_unknown
        rig.hub.values.clear()
        rig.hub.values[(OPERATION, "result")] = {"gone": True}
        other = await rig.deliver("github.get_pull_request")
        assert other == side.Delivery("gone", "github.get_pull_request")
        assert not other.merge_unknown
        assert rig.guest.calls == []
        assert not {ops.TAKE, side.REDELIVER} & set(rig.hub.targets())

    run(body)


def test_the_chunked_form_waits_for_the_archive_channel() -> None:
    async def body(rig: Rig) -> None:
        large = {"large": {"bytes": 300000, "parts": 1, "sha256": b64u_encode(b"\x02" * 32)}}
        rig.answer("gitstate", large)
        assert await rig.deliver() == side.Delivery("transfer", "github.commit")
        rig.answer("gitstate", GITSTATE)
        rig.result("github.commit", {"sha": "c" * 40})
        for state in ("archive", "large"):
            rig.guest.answer = {"state": state, "type": "github.commit"}
            assert await rig.deliver() == side.Delivery("transfer", "github.commit")
        assert ops.TAKE not in rig.hub.targets()
        assert (
            rig.lines
            == [f"delivery_transfer operation={OPERATION} kind=gitstate"]
            + [f"delivery_transfer operation={OPERATION} kind=result"] * 2
        )

    run(body)


def test_an_answer_of_the_guest_of_another_type_or_state_is_refused() -> None:
    async def body(rig: Rig) -> None:
        rig.result("github.get_pull_request", {"number": 42})
        for answer in ({"state": "opened", "type": "github.commit", "result": {}}, {"state": "opened"}):
            rig.guest.answer = answer
            with pytest.raises(wire.ResponseInvalid):
                await rig.deliver("github.get_pull_request")
        assert ops.TAKE not in rig.hub.targets()

    run(body)


# -- both sides of the protocol --------------------------------------------------------------------------------------


def executor_of(rig: Rig, prechecks: Mapping[str, ops.Precheck], kept: ops.Kept) -> ops.Executor:
    """The central executor's own code (`agent_runner.central.operations`) on the same hub double, keeping what it keeps
    in a real store."""
    known = {DEVICE: ops.DeviceKeys(rig.device_keys.kem_public(), rig.device_keys.sig_public())}
    return ops.Executor(
        device=EXECUTOR,
        seq=SEQ,
        kem=rig.executor_keys.kem,
        signing=rig.executor_keys.sig,
        devices=known.get,
        relay=ops.Relay(rig.hub.request),
        wall=lambda: 1000.0,
        memory=ops.Memory(),
        kept=kept,
        log=lambda _text: None,
        prechecks=prechecks,
    )


def both(dsn: str, body: Callable[[Rig, ops.Kept], Coroutine[Any, Any, None]]) -> None:
    """Run `body` with a rig and the executor's store in the migrated database `dsn`."""

    async def main() -> None:
        pool = await open_pool(dsn, min_size=1, max_size=2)
        try:
            await body(Rig(), ops.Kept(pool))
        finally:
            await pool.close()

    asyncio.run(main())


def test_the_executors_precheck_answer_reaches_the_session_device(store_dsn: str) -> None:
    async def body(rig: Rig, kept: ops.Kept) -> None:
        seen: list[tuple[Json, Json | None]] = []

        async def precheck(_check: ops.Check, params: Any, gitstate: Any) -> ops.Verdict:
            seen.append((dict(params), None if gitstate is None else dict(gitstate)))
            return ops.Verdict("passed", {"dedupe": {"tree": "b" * 40}})

        assert (await rig.request_check(GITSTATE)).state == "sent"
        [sent] = rig.hub.sent(side.CHECKS)
        rig.hub.values[(OPERATION, "params")] = {"items": sent["items"]}
        executor = executor_of(rig, {"github.commit": precheck}, kept)
        found = ops.Check(operation=OPERATION, session=SESSION, device=DEVICE, type="github.commit", at="t")
        assert await executor.check(found)
        assert seen == [(PARAMS, GITSTATE)]
        answered = await rig.check_answer()
        assert answered == side.Answered("verdict", ops.Verdict("passed", {"dedupe": {"tree": "b" * 40}}))

    both(store_dsn, body)


def test_the_executors_result_reaches_the_guest_through_the_session_device(store_dsn: str) -> None:
    async def body(rig: Rig, kept: ops.Kept) -> None:
        executor = executor_of(rig, {}, kept)
        fields = rig.device.registration(operation=OPERATION, session=SESSION, boot_key=rig.boot_key)
        routed = ops.Routed(
            operation=OPERATION,
            session=SESSION,
            device=DEVICE,
            type="github.commit",
            boot_key=rig.boot_key,
            boot_sig=cast(str, fields["boot_sig"]),
        )
        assert await executor.deliver(routed, result={"sha": "c" * 40}, gitstate=GITSTATE) == "delivered"
        found = await rig.deliver()
        assert found == side.Delivery("opened", "github.commit", {"sha": "c" * 40}, GITSTATE)

    both(store_dsn, body)
