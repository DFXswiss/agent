"""U-GST-control ``POST /v1/profile`` (03-api.md section 7.1, 05-runner.md section 5.6, ADR-465): only the control
socket with the control token serves it - never ``api.sock`` or the API port, so no session can start a capture -,
one capture per process, never local variables, and every capture is journaled."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from agent_guest import profiler
from agent_guest.control import ControlContext
from agent_guest.control_routes import profile
from agent_guest.schema import SchemaSet

from . import pyspy_fake
from .conftest import ControlClient


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(profiler, "PY_SPY", str(pyspy_fake.install(tmp_path)))
    log = tmp_path / "calls.jsonl"
    for name, value in pyspy_fake.environment(log).items():
        monkeypatch.setenv(name, value)
    return log


def test_the_control_process_profiles_itself(
    control_client: ControlClient, fake: Path, schemas: SchemaSet, capsys: pytest.CaptureFixture[str]
) -> None:
    reply = control_client.request("POST", "/v1/profile", {"process": "control", "mode": "record", "seconds": 1})
    assert reply.status == 200, reply.body
    body = reply.json()
    assert schemas.errors("guest/profile.response.json", body) == []
    assert (body["process"], body["mode"], body["format"]) == ("control", "record", "speedscope")
    assert json.loads(profiler.unpack(body)) == pyspy_fake.SPEEDSCOPE
    (call,) = pyspy_fake.calls(fake)
    assert call[2] == str(body["pid"])
    assert "--nonblocking" in call
    line = capsys.readouterr().err
    assert "agent-guest-control: profile process=control mode=record seconds=1 rate=100 flags=- result=ok" in line


def test_the_api_process_is_found_by_its_unit(
    control_client: ControlClient, fake: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(profile, "api_pid", lambda: 4242)
    reply = control_client.request("POST", "/v1/profile", {"process": "server", "mode": "dump", "native": True})
    assert reply.status == 200, reply.body
    assert (reply.json()["pid"], profiler.unpack(reply.json()).decode()) == (4242, pyspy_fake.DUMP)
    # native stacks only by pausing the thread for its sample: no --nonblocking (py-spy refuses the pair)
    assert pyspy_fake.calls(fake) == [["dump", "--pid", "4242", "--native"]]
    assert "profile process=server mode=dump flags=native result=ok" in capsys.readouterr().err


def test_without_an_api_process_nothing_runs(
    control_client: ControlClient, fake: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(profile, "api_pid", lambda: None)
    reply = control_client.request("POST", "/v1/profile", {"process": "server", "mode": "dump"})
    assert (reply.status, reply.json()) == (503, {"error": "unavailable"})
    assert pyspy_fake.calls(fake) == []
    assert "result=not_running" in capsys.readouterr().err


def test_a_second_capture_of_a_process_is_refused_while_one_runs(control_client: ControlClient, fake: Path) -> None:
    profiler.CAPTURES.acquire("control")
    try:
        reply = control_client.request("POST", "/v1/profile", {"process": "control", "mode": "dump"})
    finally:
        profiler.CAPTURES.release("control")
    assert (reply.status, reply.json()) == (409, {"error": "state_conflict"})
    assert pyspy_fake.calls(fake) == []
    assert not profiler.CAPTURES.busy("control")


def test_a_profile_too_large_for_the_answer_is_refused_before_it_is_sent(
    control_client: ControlClient, fake: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(profiler, "MAX_PACKED_BYTES", 8)
    reply = control_client.request("POST", "/v1/profile", {"process": "control", "mode": "dump"})
    assert (reply.status, reply.json()) == (503, {"error": "unavailable"})
    assert "result=too_large" in capsys.readouterr().err
    assert not profiler.CAPTURES.busy("control")


def test_a_failed_capture_frees_the_process(
    control_client: ControlClient, fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_PYSPY_MODE", "fail")
    reply = control_client.request("POST", "/v1/profile", {"process": "control", "mode": "dump"})
    assert (reply.status, reply.json()) == (503, {"error": "unavailable"})
    assert not profiler.CAPTURES.busy("control")


@pytest.mark.parametrize(
    "body",
    [
        {"process": "control", "mode": "record", "locals": True},
        {"process": "control", "mode": "dump", "dump_locals": True},
        {"process": "control", "mode": "record", "seconds": 301},
        {"process": "control", "mode": "record", "seconds": 0},
        {"process": "control", "mode": "record", "rate": 1001},
        {"process": "runner", "mode": "dump"},
        {"process": "control"},
    ],
)
def test_the_contract_refuses_local_variables_and_bounds(
    control_client: ControlClient, fake: Path, body: dict[str, Any]
) -> None:
    reply = control_client.request("POST", "/v1/profile", body)
    assert (reply.status, reply.json()["error"]) == (400, "request_invalid")
    assert pyspy_fake.calls(fake) == []


def test_options_the_mode_does_not_take_are_refused(
    control_client: ControlClient, fake: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    reply = control_client.request("POST", "/v1/profile", {"process": "control", "mode": "dump", "seconds": 5})
    assert (reply.status, reply.json()) == (400, {"error": "request_invalid"})
    assert "profile process=control result=request_invalid" in capsys.readouterr().err


def test_a_command_line_with_local_variables_never_runs(
    control_client: ControlClient, fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = profiler.argv

    def tampered(binary: str, pid: int, options: profiler.Options, output: str | None = None) -> list[str]:
        return profiler.checked([*real(binary, pid, options, output), "--locals"])

    monkeypatch.setattr(profiler, "argv", tampered)
    reply = control_client.request("POST", "/v1/profile", {"process": "control", "mode": "dump"})
    assert (reply.status, reply.json()) == (400, {"error": "request_invalid"})
    assert pyspy_fake.calls(fake) == []


def test_only_the_control_token_reaches_the_route(control_client: ControlClient, fake: Path) -> None:
    for token in (None, "c2Vzc2lvbi10b2tlbi1mb3ItdGVzdHMtb25seS01Njc4"):
        reply = control_client.request("POST", "/v1/profile", {"process": "control", "mode": "dump"}, token=token)
        assert (reply.status, reply.json()) == (401, {"error": "unauthorized"})
    assert pyspy_fake.calls(fake) == []


def test_no_session_socket_offers_a_capture(context: ControlContext, api_port: int) -> None:
    """``api.sock`` (the API process) and the API port (the sessions) have no profile route or op."""
    from agent_guest import registry  # noqa: PLC0415 - the discovered routes and ops of both sides

    assert not any("profile" in name for name in registry.api_ops())
    assert not any(route.path.startswith("/v1/profile") for route in registry.api_routes())
    assert [r.path for r in registry.control_routes() if "profile" in r.path] == ["/v1/profile"]


def test_the_api_pid_comes_from_systemd() -> None:
    def answer(code: int, out: bytes) -> Any:
        def run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
            assert argv == [profile.SYSTEMCTL, "show", "--property=MainPID", "--value", profile.API_UNIT]
            return subprocess.CompletedProcess(argv, code, out, b"")

        return run

    def raises(error: BaseException) -> Any:
        def run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
            raise error

        return run

    assert profile.api_pid(answer(0, b"4242\n")) == 4242
    assert profile.api_pid(answer(0, b"0\n")) is None
    assert profile.api_pid(answer(0, b"x\n")) is None
    assert profile.api_pid(answer(1, b"4242\n")) is None
    assert profile.api_pid(raises(OSError())) is None
    assert profile.api_pid(raises(subprocess.TimeoutExpired("systemctl", 10))) is None


def test_the_control_pid_is_this_process(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "getpid", lambda: 77)
    monkeypatch.setattr(profile, "api_pid", lambda: 88)
    assert (profile.pid_of("control"), profile.pid_of("server")) == (77, 88)
