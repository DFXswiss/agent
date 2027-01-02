"""U-RUN-profile: the device request `process.profile` (05-runner.md section 5.6, ADR-465), against the real store
and the platform log the device verified from the hub double (`reconcile/rig.py`). Only the request of a platform
operator is served, signed by the operator or by the operator's agent with full access that the device's own verified
log proves (ADR-5431); the profile comes back as gzip chunks and a checked `done`; one capture per target at a time;
never local variables. The guest (`FakeGuest` of the session kit) and the runner's root wrapper are the external
parts and are stood in for."""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519, x25519

from agent_guest import profiler
from agent_guest.schema import SchemaSet
from agent_platform import devicereq
from agent_runner.crypto import request as request_format
from agent_runner.crypto.encoding import b64u_decode, body_json
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log import vectors as v
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.orgs.book import book_for
from agent_runner.profiling import requests
from agent_runner.requests.service import RequestClosed, full_agent_of
from agent_runner.sync import http
from agent_runner.vm import tasks as vm_tasks
from agent_runner.vm.records import VmRow

from ..reconcile.rig import Env, Rig, org_log, pid, standard_world, wrap_for
from ..sessions.kit import ORG, WG, FakeGuest, Kit, kit

OPERATOR = pid("olga")
STRANGER = pid("alice")
AGENT = pid("olga/agent")
SIGNS_AS = {AGENT: "olga/agent", pid("zoe/agent"): "zoe/agent"}
"""The label under whose keys the request of an agent of these tests was verified."""
SCHEMAS = SchemaSet(Path(__file__).resolve().parents[4] / "contracts")


@dataclass
class ProfileGuest(FakeGuest):
    """The guest of the session kit with `POST /v1/profile` (05-runner.md section 5.6)."""

    profile_answer: dict[str, Any] | BaseException | None = None

    async def profile(self, request: dict[str, Any]) -> dict[str, Any]:
        self._call("profile", dict(request))
        if isinstance(self.profile_answer, BaseException):
            raise self.profile_answer
        assert self.profile_answer is not None
        return self.profile_answer


class Flow:
    """The handler's view of one root request (`requests.service.Flow`: `id`, `user`, `requester`, `body`,
    `context`, `respond`); every answer is checked against `requests/process.profile.response.json`."""

    def __init__(
        self,
        env: Env,
        body: dict[str, Any],
        user: str = OPERATOR,
        requester: str | None = None,
        closed: str | None = None,
    ) -> None:
        self.id = "0192f3a4-0000-7000-8000-0000000000f1"
        self.user = user
        self.requester = requester or user
        self.body = body
        self.context = env.context
        self.answers: list[tuple[dict[str, Any], bool]] = []
        self.closed = closed
        self.asked = 0

    def full_agent(self) -> bool:
        """As `requests.service.Flow.full_agent` decides it: from the logs this device verified."""
        found = v.pub(SIGNS_AS.get(self.requester, "olga"))
        sig, kem = b64u_decode(found["sig"]), b64u_decode(found["kem"])
        return full_agent_of(book_for(self.context), self.requester, self.user, sig=sig, kem=kem)

    async def confirm(self) -> None:
        """The hub's answer whether it still serves the request (`closed`: the code it ended it with, or the code of
        a hub that gave no answer)."""
        self.asked += 1
        if self.closed is not None:
            raise RequestClosed(self.closed)

    async def respond(self, body: dict[str, Any], *, final: bool = False) -> None:
        assert SCHEMAS.errors("requests/process.profile.response.json", body) == [], body
        self.answers.append((dict(body), final))


def operator_world() -> Any:
    """One org; `olga` holds the platform role `operator` in the root-signed platform log."""
    world = standard_world()
    world.platform.add("user_certify", user=OPERATOR, pub=v.pub("olga"))
    world.platform.add("role_grant", subject=OPERATOR, role="operator")
    return world


def home_world(access: str | None = "full", owner: str = "olga", agent: str = "olga/agent") -> Any:
    """`operator_world` and the private organization of `owner` on this device, whose log names `agent` as an agent
    of `owner` with the kind of access `access` (None: the log proves no kind)."""
    world = operator_world()
    home = world.add_org(org_log(f"{owner}-home", founder=owner, extra_wg=False))
    home.log.agent_add(owner, agent, owner, 1, alongside=True, access=access)
    world.wraps.append(wrap_for(owner, "wg", home.default_wg, 1))
    world.wraps.append(wrap_for(owner, "org", home.org, 1))
    return world


def runner_returning(data: bytes | Exception) -> Any:
    calls: list[profiler.Options] = []

    async def capture(options: profiler.Options) -> bytes:
        calls.append(options)
        if isinstance(data, Exception):
            raise data
        return data

    capture.calls = calls  # type: ignore[attr-defined]
    return capture


Body = Callable[[Env, Kit], Awaitable[None]]


def run(rig: Rig, body: Body, *, guest: FakeGuest | None = None, world: Any = None, verified: bool = True) -> None:
    """`body(env, kit)` in a rig whose logs the device verified (the kit's VM manager is the context's)."""

    async def main() -> None:
        async with rig.env(world or operator_world()) as env:
            found = await kit(env, guest=guest or ProfileGuest()) if verified else None
            if found is not None:
                vars(env.context)[vm_tasks.MANAGER_KEY] = found.vms
            await body(env, found)  # type: ignore[arg-type]

    asyncio.run(main())
    assert not requests.CAPTURES.busy("runner")


def joined(flow: Flow) -> bytes:
    chunks = [body for body, _final in flow.answers if body["step"] == "chunk"]
    assert [body["index"] for body in chunks] == list(range(len(chunks)))
    return gzip.decompress(b"".join(base64.b64decode(body["data"]) for body in chunks))


def log_of(env: Env) -> str:
    return str(env.context.log.getvalue())


def test_the_handler_is_registered() -> None:
    assert {"process.profile": requests.capture} == requests.HANDLERS


def test_every_chunk_of_the_largest_answer_fits_one_read_of_the_command_line() -> None:
    """The command line reads every response of a request in one hub answer (at most `MAX_RESPONSE_BYTES`): the
    largest profile - `MAX_CHUNKS` full chunks, really sealed, and `done` - stays below it, and the command line
    accepts exactly as many chunks as the device sends."""
    data = "A" * 218452 + "AA=="
    full = {"step": "chunk", "index": requests.MAX_CHUNKS - 1, "data": data}
    assert len(base64.b64decode(data)) == requests.CHUNK_BYTES
    header = {
        "v": request_format.VERSION,
        "id": uuid7(),
        "user": OPERATOR,
        "device": pid("device"),
        "kind": "process.profile",
        "in_reply_to": uuid7(),
        "seq": requests.MAX_CHUNKS,
        "final": False,
        "ts": "2026-12-02T18:00:00.000Z",
        "enc_alg": request_format.ENC_ALG,
    }
    kem = x25519.X25519PrivateKey.generate().public_key().public_bytes_raw()
    sealed = request_format.seal_response(header, kem, body_json(full), ed25519.Ed25519PrivateKey.generate())
    item = len(json.dumps({"seq": requests.MAX_CHUNKS, "envelope": sealed}))
    assert (requests.MAX_CHUNKS + 1) * item < http.MAX_RESPONSE_BYTES
    assert devicereq.PROFILE_CHUNKS == requests.MAX_CHUNKS


def test_an_operator_profiles_the_runner(rig: Rig) -> None:
    capture = runner_returning(b'{"profiles": []}')

    async def body(env: Env, _kit: Kit) -> None:
        flow = Flow(env, {"target": "runner", "mode": "record", "seconds": 5, "gil": True})
        await requests.capture(flow, runner=capture)
        *chunks, (done, final) = flow.answers
        assert final
        assert not any(last for _body, last in chunks)
        assert done == {
            "step": "done",
            "target": "runner",
            "vm": None,
            "mode": "record",
            "format": "speedscope",
            "bytes": 16,
            "sha256": hashlib.sha256(b'{"profiles": []}').hexdigest(),
            "chunks": 1,
        }
        assert joined(flow) == b'{"profiles": []}'
        assert (
            f"runner.profile capture user={OPERATOR} target=runner vm=- mode=record seconds=5 rate=100 flags=gil "
            f"result=ok bytes=16 request_id={flow.id}"
        ) in log_of(env)

    run(rig, body)
    assert capture.calls == [profiler.Options("record", 5, 100, ("gil",))]


def test_a_large_profile_comes_in_several_chunks(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(requests, "CHUNK_BYTES", 64)
    data = bytes(range(256)) * 8

    async def body(env: Env, _kit: Kit) -> None:
        flow = Flow(env, {"target": "runner", "mode": "dump"})
        await requests.capture(flow, runner=runner_returning(data))
        assert flow.answers[-1][0]["chunks"] == len(flow.answers) - 1 > 1
        assert joined(flow) == data
        assert flow.answers[-1][0]["format"] == "text"

    run(rig, body)


def test_a_profile_beyond_the_chunks_of_one_request_fails(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(profiler, "MAX_PACKED_BYTES", 32)

    async def body(env: Env, _kit: Kit) -> None:
        flow = Flow(env, {"target": "runner", "mode": "dump"})
        await requests.capture(flow, runner=runner_returning(bytes(range(256))))
        assert flow.answers == [({"step": "failed", "code": "upstream_error"}, True)]
        assert "result=too_large" in log_of(env)

    run(rig, body)


def test_a_cancelled_capture_is_journaled(rig: Rig) -> None:
    """The request service cancels a flow that a newer request for the same process replaced, that ran past the
    request's 15 minutes, or at shutdown: the journal still names who, what and that it ended."""

    async def body(env: Env, _kit: Kit) -> None:
        started = asyncio.Event()

        async def hangs(_options: profiler.Options) -> bytes:
            started.set()
            await asyncio.Event().wait()
            return b""

        flow = Flow(env, {"target": "runner", "mode": "record", "seconds": 9})
        running = asyncio.create_task(requests.capture(flow, runner=hangs))
        await started.wait()
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert flow.answers == []
        assert (
            f"runner.profile capture user={OPERATOR} target=runner vm=- mode=record seconds=9 rate=100 flags=- "
            f"result=cancelled request_id={flow.id}"
        ) in log_of(env)
        assert not requests.CAPTURES.busy("runner")

    run(rig, body)


def test_an_operators_agent_with_full_access_profiles_the_runner(rig: Rig) -> None:
    """ADR-5431 (D11): the agent to which an operator gave full access captures from the request to the checked
    `done`, as the operator does; the device asks the hub once more right before the capture, and the journal names
    the agent and the person it acted for."""
    capture = runner_returning(b'{"profiles": []}')

    async def body(env: Env, _kit: Kit) -> None:
        flow = Flow(env, {"target": "runner", "mode": "record", "seconds": 5}, requester=AGENT)
        await requests.capture(flow, runner=capture)
        assert flow.asked == 1
        assert flow.answers[-1] == (
            {
                "step": "done",
                "target": "runner",
                "vm": None,
                "mode": "record",
                "format": "speedscope",
                "bytes": 16,
                "sha256": hashlib.sha256(b'{"profiles": []}').hexdigest(),
                "chunks": 1,
            },
            True,
        )
        assert joined(flow) == b'{"profiles": []}'
        assert (
            f"runner.profile capture user={AGENT} person={OPERATOR} target=runner vm=- mode=record seconds=5 rate=100 "
            f"flags=- result=ok bytes=16 request_id={flow.id}"
        ) in log_of(env)

    run(rig, body, world=home_world())
    assert capture.calls == [profiler.Options("record", 5, 100, ())]


def test_an_agent_the_hub_no_longer_serves_starts_no_capture(rig: Rig) -> None:
    """An agent revoked after the device fetched the request: the hub ended the request, the device learns it right
    before the capture and starts none."""
    capture = runner_returning(b"x")

    async def body(env: Env, _kit: Kit) -> None:
        flow = Flow(env, {"target": "runner", "mode": "dump"}, requester=AGENT, closed="key_revoked")
        await requests.capture(flow, runner=capture)
        assert flow.asked == 1
        assert flow.answers == [({"step": "failed", "code": "forbidden"}, True)]
        assert f"capture user={AGENT} person={OPERATOR} target=runner vm=- mode=dump flags=- result=closed" in log_of(
            env
        )

    run(rig, body, world=home_world())
    assert capture.calls == []


@pytest.mark.parametrize("code", ["hub_unreachable", "unavailable", "rate_limited"])
def test_a_hub_that_gives_no_answer_is_unreachable_and_no_refusal_for_want_of_a_right(rig: Rig, code: str) -> None:
    """Without an answer of the hub there is no capture, but nobody was refused: the answer is
    `upstream_unreachable`, never `forbidden`."""
    capture = runner_returning(b"x")

    async def body(env: Env, _kit: Kit) -> None:
        flow = Flow(env, {"target": "runner", "mode": "dump"}, requester=AGENT, closed=code)
        await requests.capture(flow, runner=capture)
        assert flow.asked == 1
        assert flow.answers == [({"step": "failed", "code": "upstream_unreachable"}, True)]
        assert "mode=dump flags=- result=hub_unanswered" in log_of(env)

    run(rig, body, world=home_world())
    assert capture.calls == []


def revoked_world() -> Any:
    """`home_world`, and the operator then removed the agent in the log."""
    world = home_world()
    world.orgs[pid("olga-home/org")].log.add("remove", "olga", subject=AGENT)
    return world


def strangers_world() -> Any:
    """The operator has no agent; `zoe`, who holds no role, has one with full access in a private organization."""
    return home_world(owner="zoe", agent="zoe/agent")


@pytest.mark.parametrize(
    ("world", "user", "requester", "line"),
    [
        # a user without the role
        (operator_world, STRANGER, STRANGER, f"user={STRANGER} result=refused"),
        # the operator's agent where no log of a private organization of the operator names it
        (operator_world, OPERATOR, AGENT, f"user={AGENT} person={OPERATOR} result=refused"),
        # the agent of a session, and an agent whose log proves no kind of access
        (lambda: home_world("session"), OPERATOR, AGENT, f"user={AGENT} person={OPERATOR} result=refused"),
        (lambda: home_world(None), OPERATOR, AGENT, f"user={AGENT} person={OPERATOR} result=refused"),
        # an agent the operator revoked
        (revoked_world, OPERATOR, AGENT, f"user={AGENT} person={OPERATOR} result=refused"),
        # another person's agent with full access: not for the operator, and its own person holds no role
        (strangers_world, OPERATOR, pid("zoe/agent"), f"user={pid('zoe/agent')} person={OPERATOR} result=refused"),
        (strangers_world, pid("zoe"), pid("zoe/agent"), f"user={pid('zoe/agent')} person={pid('zoe')} result=refused"),
    ],
)
def test_anyone_but_an_operator_or_the_operators_agent_with_full_access_is_refused(
    rig: Rig, world: Callable[[], Any], user: str, requester: str, line: str
) -> None:
    capture = runner_returning(b"x")

    async def body(env: Env, _kit: Kit) -> None:
        flow = Flow(env, {"target": "runner", "mode": "dump"}, user=user, requester=requester)
        await requests.capture(flow, runner=capture)
        assert flow.asked == 0
        assert flow.answers == [({"step": "failed", "code": "forbidden"}, True)]
        assert f"runner.profile capture {line}" in log_of(env)

    run(rig, body, world=world())
    assert capture.calls == []


def test_a_revoked_role_is_refused(rig: Rig) -> None:
    world = operator_world()
    world.platform.add("role_revoke", subject=OPERATOR, role="operator")

    async def body(env: Env, _kit: Kit) -> None:
        flow = Flow(env, {"target": "runner", "mode": "dump"})
        await requests.capture(flow, runner=runner_returning(b"x"))
        assert flow.answers == [({"step": "failed", "code": "forbidden"}, True)]

    run(rig, body, world=world)


def test_without_a_verified_platform_log_nobody_is_an_operator(rig: Rig) -> None:
    async def body(env: Env, _kit: Kit) -> None:
        flow = Flow(env, {"target": "runner", "mode": "dump"})
        await requests.capture(flow, runner=runner_returning(b"x"))
        assert flow.answers == [({"step": "failed", "code": "forbidden"}, True)]

    run(rig, body, verified=False)


@pytest.mark.parametrize(
    "request_body",
    [
        {"target": "runner", "mode": "dump", "vm": "arp-12345678"},
        {"target": "control", "mode": "dump"},
        {"target": "control", "mode": "dump", "vm": "ARP!"},
        {"target": "control", "mode": "dump", "vm": 5},
        {"target": "shell", "mode": "dump"},
        {"target": "runner", "mode": "record", "seconds": 301},
        {"target": "runner", "mode": "record", "seconds": 0},
        {"target": "runner", "mode": "record", "rate": 0},
        {"target": "runner", "mode": "dump", "gil": True},
        {"target": "runner", "mode": "dump", "locals": True},
    ],
)
def test_a_body_outside_the_contract_fails(rig: Rig, request_body: dict[str, Any]) -> None:
    capture = runner_returning(b"x")

    async def body(env: Env, _kit: Kit) -> None:
        flow = Flow(env, request_body)
        await requests.capture(flow, runner=capture)
        assert flow.answers == [({"step": "failed", "code": "upstream_error"}, True)]
        assert "result=request_invalid" in log_of(env)

    run(rig, body)
    assert capture.calls == []


def test_a_runner_capture_that_fails_is_reported(rig: Rig) -> None:
    async def body(env: Env, _kit: Kit) -> None:
        flow = Flow(env, {"target": "runner", "mode": "dump"})
        await requests.capture(flow, runner=runner_returning(profiler.ProfileError("timeout")))
        assert flow.answers == [({"step": "failed", "code": "upstream_error"}, True)]
        assert "target=runner vm=- mode=dump flags=- result=timeout" in log_of(env)

    run(rig, body)


def test_a_second_capture_of_the_same_target_is_busy(rig: Rig) -> None:
    async def body(env: Env, _kit: Kit) -> None:
        release = asyncio.Event()

        async def slow(_options: profiler.Options) -> bytes:
            await release.wait()
            return b"x"

        first = Flow(env, {"target": "runner", "mode": "dump"})
        running = asyncio.create_task(requests.capture(first, runner=slow))
        await asyncio.sleep(0)
        second = Flow(env, {"target": "runner", "mode": "dump"})
        await requests.capture(second, runner=slow)
        assert second.answers == [({"step": "failed", "code": "busy"}, True)]
        release.set()
        await running
        assert first.answers[-1][0]["step"] == "done"
        assert "result=busy" in log_of(env)

    run(rig, body)


# --- the guest's processes -------------------------------------------------------------------------------------------


async def running_vm(found: Kit) -> VmRow:
    """A running VM of the workgroup in the store (`runner.vm`)."""
    return await found.vms.ensure_vm(ORG, WG)


@pytest.mark.parametrize("by", ["lima_name", "id"])
def test_an_operator_profiles_a_guest_process_by_vm_id_or_lima_name(rig: Rig, by: str) -> None:
    data = b"Thread 1 (idle): MainThread\n"
    options = profiler.Options("dump", flags=("native",))
    guest = ProfileGuest(profile_answer={"process": "server", "mode": "dump", "pid": 9, **profiler.pack(data, options)})

    async def body(env: Env, found: Kit) -> None:
        row = await running_vm(found)
        name = getattr(row, by)
        flow = Flow(env, {"target": "server", "vm": name, "mode": "dump", "native": True})
        await requests.capture(flow)
        assert joined(flow) == data
        assert flow.answers[-1][0]["vm"] == name
        assert f"target=server vm={name} mode=dump flags=native result=ok bytes={len(data)}" in log_of(env)
        assert not requests.CAPTURES.busy(f"{name}/server")

    run(rig, body, guest=guest)
    assert [value for name, value in guest.calls if name == "profile"] == [
        {"process": "server", "mode": "dump", "native": True}
    ]


@pytest.mark.parametrize(
    ("answer", "code", "reason"),
    [
        (GuestRefused("profile", 409, "state_conflict"), "busy", "guest_state_conflict"),
        (GuestRefused("profile", 404, "not_found"), "upstream_error", "guest_not_found"),
        (GuestUnreachable("profile"), "upstream_error", "guest_unreachable"),
        ({"bytes": 1, "sha256": "0" * 64, "data": ""}, "upstream_error", "guest_answer_invalid"),
    ],
)
def test_guest_failures_are_reported(rig: Rig, answer: Any, code: str, reason: str) -> None:
    async def body(env: Env, found: Kit) -> None:
        row = await running_vm(found)
        flow = Flow(env, {"target": "control", "vm": row.lima_name, "mode": "record", "seconds": 2})
        await requests.capture(flow)
        assert flow.answers == [({"step": "failed", "code": code}, True)]
        assert f"result={reason}" in log_of(env)
        assert not requests.CAPTURES.busy(f"{row.lima_name}/control")

    run(rig, body, guest=ProfileGuest(profile_answer=answer))


def test_a_vm_that_does_not_run_here_or_has_no_token_fails(rig: Rig) -> None:
    async def body(env: Env, found: Kit) -> None:
        row = await running_vm(found)
        # another VM's name, while this one runs
        flow = Flow(env, {"target": "control", "vm": "arp-00000000", "mode": "dump"})
        await requests.capture(flow)
        assert flow.answers == [({"step": "failed", "code": "upstream_error"}, True)]
        assert "vm=arp-00000000 mode=dump flags=- result=vm_unknown" in log_of(env)
        # this VM, once it no longer runs
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'stopped' WHERE id = %s", (row.id,))
        flow = Flow(env, {"target": "control", "vm": row.lima_name, "mode": "dump"})
        await requests.capture(flow)
        assert flow.answers == [({"step": "failed", "code": "upstream_error"}, True)]
        assert f"vm={row.lima_name} mode=dump flags=- result=vm_unknown" in log_of(env)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'running' WHERE id = %s", (row.id,))
        found.vms.client_error = RunnerError("vm_token_mismatch")
        flow = Flow(env, {"target": "control", "vm": row.id, "mode": "dump"})
        await requests.capture(flow)
        assert flow.answers == [({"step": "failed", "code": "upstream_error"}, True)]
        assert "result=vm_token_mismatch" in log_of(env)

    run(rig, body)
