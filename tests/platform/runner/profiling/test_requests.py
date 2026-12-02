"""U-RUN-profile: the device request `process.profile` (05-runner.md section 5.6, ADR-465). Only a platform operator
signing the request itself is served; the profile comes back as gzip chunks and a checked `done`; one capture per
target at a time; never local variables."""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import io
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_guest import profiler
from agent_guest.schema import SchemaSet
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.profiling import requests
from agent_runner.vm import records
from agent_runner.vm.records import VmRow

OPERATOR = "0192f3a4-0000-7000-8000-0000000000a1"
STRANGER = "0192f3a4-0000-7000-8000-0000000000a2"
AGENT = "0192f3a4-0000-7000-8000-0000000000a3"
REPO = Path(__file__).resolve().parents[4]
SCHEMAS = SchemaSet(REPO / "contracts")


class Platform:
    def __init__(self, roles: set[tuple[str, str]]) -> None:
        self.roles = roles

    def has_role(self, user: str, role: str) -> bool:
        return (user, role) in self.roles


class Flow:
    def __init__(self, body: dict[str, Any], user: str = OPERATOR, requester: str | None = None) -> None:
        self.id = "0192f3a4-0000-7000-8000-0000000000f1"
        self.user = user
        self.requester = requester or user
        self.body = body
        self.context = SimpleNamespace(log=io.StringIO(), pool=object())
        self.answers: list[tuple[dict[str, Any], bool]] = []

    async def respond(self, body: dict[str, Any], *, final: bool = False) -> None:
        assert SCHEMAS.errors("requests/process.profile.response.json", body) == [], body
        self.answers.append((dict(body), final))

    @property
    def log(self) -> str:
        return str(self.context.log.getvalue())


@pytest.fixture(autouse=True)
def platform(monkeypatch: pytest.MonkeyPatch) -> Iterator[Platform]:
    state = Platform({(OPERATOR, "operator")})
    monkeypatch.setattr(requests, "book_for", lambda _context: SimpleNamespace(platform_state=state))
    yield state
    assert not requests.CAPTURES.busy("runner")


def run(flow: Flow, **kwargs: Any) -> Flow:
    asyncio.run(requests.capture(flow, **kwargs))
    return flow


def runner_returning(data: bytes | Exception) -> Any:
    calls: list[profiler.Options] = []

    async def capture(options: profiler.Options) -> bytes:
        calls.append(options)
        if isinstance(data, Exception):
            raise data
        return data

    capture.calls = calls  # type: ignore[attr-defined]
    return capture


def joined(flow: Flow) -> bytes:
    chunks = [body for body, _final in flow.answers if body["step"] == "chunk"]
    assert [body["index"] for body in chunks] == list(range(len(chunks)))
    return gzip.decompress(b"".join(base64.b64decode(body["data"]) for body in chunks))


def test_the_handler_is_registered() -> None:
    assert {"process.profile": requests.capture} == requests.HANDLERS


def test_an_operator_profiles_the_runner() -> None:
    capture = runner_returning(b'{"profiles": []}')
    flow = run(Flow({"target": "runner", "mode": "record", "seconds": 5, "gil": True}), runner=capture)
    assert capture.calls == [profiler.Options("record", 5, 100, ("gil",))]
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
    ) in flow.log


def test_a_large_profile_comes_in_several_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(requests, "CHUNK_BYTES", 64)
    data = bytes(range(256)) * 8
    flow = run(Flow({"target": "runner", "mode": "dump"}), runner=runner_returning(data))
    assert flow.answers[-1][0]["chunks"] == len(flow.answers) - 1 > 1
    assert joined(flow) == data
    assert flow.answers[-1][0]["format"] == "text"


def test_a_profile_beyond_the_chunks_of_one_request_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(requests, "CHUNK_BYTES", 16)
    monkeypatch.setattr(requests, "MAX_CHUNKS", 2)
    flow = run(Flow({"target": "runner", "mode": "dump"}), runner=runner_returning(bytes(range(256))))
    assert flow.answers == [({"step": "failed", "code": "upstream_error"}, True)]
    assert "result=too_large" in flow.log


@pytest.mark.parametrize(
    ("flow", "reason"),
    [
        (Flow({"target": "runner", "mode": "dump"}, user=STRANGER), "refused"),
        # the operator's own agent (a session, also a hosted orchestrator) never starts a capture
        (Flow({"target": "runner", "mode": "dump"}, requester=AGENT), "refused"),
    ],
)
def test_anyone_but_an_operator_signing_for_themselves_is_refused(flow: Flow, reason: str) -> None:
    capture = runner_returning(b"x")
    run(flow, runner=capture)
    assert flow.answers == [({"step": "failed", "code": "forbidden"}, True)]
    assert capture.calls == []
    assert f"runner.profile capture user={flow.requester} result={reason}" in flow.log


def test_without_a_verified_platform_log_nobody_is_an_operator(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(requests, "book_for", lambda _context: SimpleNamespace(platform_state=None))
    flow = run(Flow({"target": "runner", "mode": "dump"}), runner=runner_returning(b"x"))
    assert flow.answers == [({"step": "failed", "code": "forbidden"}, True)]


@pytest.mark.parametrize(
    "body",
    [
        {"target": "runner", "mode": "dump", "vm": "arp-12345678"},
        {"target": "control", "mode": "dump"},
        {"target": "control", "mode": "dump", "vm": "ARP!"},
        {"target": "control", "mode": "dump", "vm": 5},
        {"target": "shell", "mode": "dump"},
        {"target": "runner", "mode": "record", "seconds": 301},
        {"target": "runner", "mode": "record", "rate": 0},
        {"target": "runner", "mode": "dump", "gil": True},
        {"target": "runner", "mode": "dump", "locals": True},
    ],
)
def test_a_body_outside_the_contract_fails(body: dict[str, Any]) -> None:
    capture = runner_returning(b"x")
    flow = run(Flow(body), runner=capture)
    assert flow.answers == [({"step": "failed", "code": "upstream_error"}, True)]
    assert capture.calls == []
    assert "result=request_invalid" in flow.log


def test_a_runner_capture_that_fails_is_reported() -> None:
    flow = run(Flow({"target": "runner", "mode": "dump"}), runner=runner_returning(profiler.ProfileError("timeout")))
    assert flow.answers == [({"step": "failed", "code": "upstream_error"}, True)]
    assert "target=runner vm=- mode=dump flags=- result=timeout" in flow.log


def test_a_second_capture_of_the_same_target_is_busy() -> None:
    requests.CAPTURES.acquire("runner")
    try:
        flow = run(Flow({"target": "runner", "mode": "dump"}), runner=runner_returning(b"x"))
    finally:
        requests.CAPTURES.release("runner")
    assert flow.answers == [({"step": "failed", "code": "busy"}, True)]
    assert "result=busy" in flow.log


# --- the guest's processes -------------------------------------------------------------------------------------------


def vm_row(vm_id: str = "vm-0000abcd", lima: str = "arp-48c7da54") -> VmRow:
    now = datetime(2026, 12, 2, tzinfo=UTC)
    return VmRow(vm_id, lima, "g1", "wg", "org", "running", "h" * 64, 12, 32768, now, now, None)


class Guest:
    def __init__(self, answer: dict[str, Any] | Exception) -> None:
        self.answer = answer
        self.asked: list[dict[str, Any]] = []

    async def __aenter__(self) -> Guest:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def profile(self, request: dict[str, Any]) -> dict[str, Any]:
        self.asked.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def guest_world(monkeypatch: pytest.MonkeyPatch) -> Any:
    world = SimpleNamespace(rows=[vm_row()], guest=Guest({}), client_error=None)

    async def live(_db: Any, *states: str) -> list[VmRow]:
        assert states == ("running",)
        return list(world.rows)

    async def client(_row: VmRow) -> Guest:
        if world.client_error is not None:
            raise world.client_error
        return cast(Guest, world.guest)

    monkeypatch.setattr(records, "live", live)
    monkeypatch.setattr(requests, "manager_for", lambda _context: SimpleNamespace(client=client))
    return world


@pytest.mark.parametrize("name", ["arp-48c7da54", "vm-0000abcd"])
def test_an_operator_profiles_a_guest_process_by_vm_id_or_lima_name(guest_world: Any, name: str) -> None:
    data = b"Thread 1 (idle): MainThread\n"
    options = profiler.Options("dump", flags=("native",))
    guest_world.guest = Guest({"process": "server", "mode": "dump", "pid": 9, **profiler.pack(data, options)})
    flow = run(Flow({"target": "server", "vm": name, "mode": "dump", "native": True}))
    assert guest_world.guest.asked == [{"process": "server", "mode": "dump", "native": True}]
    assert joined(flow) == data
    assert flow.answers[-1][0]["vm"] == name
    assert f"target=server vm={name} mode=dump flags=native result=ok bytes={len(data)}" in flow.log
    assert not requests.CAPTURES.busy(f"{name}/server")


@pytest.mark.parametrize(
    ("answer", "code", "reason"),
    [
        (GuestRefused("profile", 409, "state_conflict"), "busy", "guest_state_conflict"),
        (GuestRefused("profile", 404, "not_found"), "upstream_error", "guest_not_found"),
        (GuestUnreachable("profile"), "upstream_error", "guest_unreachable"),
        ({"bytes": 1, "sha256": "0" * 64, "data": ""}, "upstream_error", "guest_answer_invalid"),
    ],
)
def test_guest_failures_are_reported(guest_world: Any, answer: Any, code: str, reason: str) -> None:
    guest_world.guest = Guest(answer)
    flow = run(Flow({"target": "control", "vm": "arp-48c7da54", "mode": "record", "seconds": 2}))
    assert flow.answers == [({"step": "failed", "code": code}, True)]
    assert f"result={reason}" in flow.log
    assert not requests.CAPTURES.busy("arp-48c7da54/control")


def test_a_vm_that_does_not_run_here_or_has_no_token_fails(guest_world: Any) -> None:
    flow = run(Flow({"target": "control", "vm": "arp-00000000", "mode": "dump"}))
    assert flow.answers == [({"step": "failed", "code": "upstream_error"}, True)]
    assert "result=vm_unknown" in flow.log
    guest_world.client_error = RunnerError("vm_token_mismatch")
    flow = run(Flow({"target": "control", "vm": "arp-48c7da54", "mode": "dump"}))
    assert "result=vm_token_mismatch" in flow.log
