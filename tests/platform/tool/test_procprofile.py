"""`agent-platform device profile` (05-runner.md section 5.6, ADR-465): the device request `process.profile` against the
hub double, the chunks joined and checked, the files written and the hottest frames listed; a refusal of the device
(`forbidden` for anyone who is not a platform operator) is the command's error."""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
from argparse import Namespace
from pathlib import Path
from typing import Any

import pytest

from agent_platform import devicereq, procprofile
from agent_platform.errors import PlatformError

from .conftest import Tool
from .fakes.relay import opened, relay, respond
from .fakes.speedscope import DUMP, SPEEDSCOPE
from .hubfake import HubFake, User
from .seeding import assign_device

DOCUMENT = json.dumps(SPEEDSCOPE).encode()


def answers(data: bytes, *, target: str = "control", vm: str | None = "arp-48c7da54", mode: str = "record",
            size: int = 100) -> list[tuple[object, bool]]:  # fmt: skip
    packed = gzip.compress(data, mtime=0)
    parts = [packed[start : start + size] for start in range(0, len(packed), size)]
    chunks: list[tuple[object, bool]] = [
        ({"step": "chunk", "index": index, "data": base64.b64encode(part).decode()}, False)
        for index, part in enumerate(parts)
    ]
    done = {
        "step": "done",
        "target": target,
        "vm": vm,
        "mode": mode,
        "format": "speedscope" if mode == "record" else "text",
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "chunks": len(parts),
    }
    return [*chunks, (done, True)]


def test_a_record_writes_the_speedscope_document_and_the_flame_graph(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assign_device(tool, hub, account)
    relay(hub).script["process.profile"] = [answers(DOCUMENT)]
    code, shown = tool.run(
        "device", "profile", "--target", "control", "--vm", "arp-48c7da54", "--seconds", "45", "--gil", "--threads",
        "--out", str(tmp_path), "--wait", "5",
    )  # fmt: skip
    assert code == 0, shown
    assert opened(hub, shown["request_id"]) == {
        "target": "control",
        "vm": "arp-48c7da54",
        "mode": "record",
        "seconds": 45,
        "rate": 100,
        "threads": True,
        "gil": True,
    }
    files = shown["files"]
    assert Path(files["speedscope"]).read_bytes() == DOCUMENT
    assert Path(files["flamegraph"]).read_text().startswith("<svg")
    assert Path(files["speedscope"]).name.startswith("profile-control-arp-48c7da54-")
    assert [row["frame"].split(" ")[0] for row in shown["top"]] == ["wait", "_watch"]
    assert shown["top"][0]["share"] == 66.67
    assert "agent-platform: flamegraph written to" in capsys.readouterr().err


def test_a_dump_of_the_runner_writes_the_text(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    assign_device(tool, hub, account)
    relay(hub).script["process.profile"] = [answers(DUMP.encode(), target="runner", vm=None, mode="dump", size=8)]
    code, shown = tool.run(
        "device", "profile", "--target", "runner", "--mode", "dump", "--native", "--out", str(tmp_path / "out")
    )
    assert code == 0, shown
    assert opened(hub, shown["request_id"]) == {"target": "runner", "mode": "dump", "native": True}
    assert Path(shown["files"]["dump"]).read_text() == DUMP
    assert Path(shown["files"]["dump"]).name.startswith("profile-runner-runner-")
    assert shown["top"] == []


def test_anyone_but_an_operator_is_refused_by_the_device(tool: Tool, hub: HubFake, account: User) -> None:
    assign_device(tool, hub, account)
    relay(hub).script["process.profile"] = [[({"step": "failed", "code": "forbidden"}, True)]]
    code, shown = tool.run("device", "profile", "--target", "runner", "--mode", "dump", "--wait", "5")
    assert (code, shown["error"], shown["failure"]) == (1, "device_request_failed", "forbidden")


@pytest.mark.parametrize(
    "args",
    [
        ("--target", "runner", "--vm", "arp-48c7da54"),
        ("--target", "control"),
        ("--target", "runner", "--seconds", "0"),
        ("--target", "runner", "--seconds", "301"),
        ("--target", "runner", "--rate", "1001"),
        ("--target", "runner", "--mode", "dump", "--gil"),
    ],
)
def test_arguments_the_device_would_refuse_are_refused_here(
    tool: Tool, hub: HubFake, account: User, args: tuple[str, ...]
) -> None:
    assign_device(tool, hub, account)
    code, shown = tool.run("device", "profile", *args)
    assert (code, shown["error"]) == (1, "invalid_argument")
    assert relay(hub).requests == {}


def test_a_capture_that_takes_longer_is_continued_with_its_request(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path
) -> None:
    assign_device(tool, hub, account)
    relay(hub).script["process.profile"] = [[]]
    code, shown = tool.run("device", "profile", "--target", "runner", "--mode", "dump", "--wait", "0")
    assert (code, shown["step"]) == (0, "waiting")
    request = shown["request_id"]  # the command's `then` names the call with --request
    assert relay(hub).requests[request]["slot"] == procprofile.slot_of({"target": "runner"})
    for body, final in answers(b"Thread 1\n", target="runner", vm=None, mode="dump"):
        respond(hub, request, body, final=final)
    code, shown = tool.run(
        "device", "profile", "--target", "runner", "--mode", "dump", "--request", request, "--out", str(tmp_path)
    )
    assert code == 0, shown
    assert Path(shown["files"]["dump"]).read_text() == "Thread 1\n"


def test_captures_of_different_processes_have_their_own_slot(tool: Tool, hub: HubFake, account: User) -> None:
    """The hub keeps one active request per slot: a capture of another process does not end the running one."""
    assign_device(tool, hub, account)
    relay(hub).script["process.profile"] = [[], []]
    first = tool.run("device", "profile", "--target", "control", "--vm", "arp-1", "--mode", "dump", "--wait", "0")[1]
    second = tool.run("device", "profile", "--target", "server", "--vm", "arp-1", "--mode", "dump", "--wait", "0")[1]
    stored = relay(hub).requests
    assert stored[first["request_id"]]["state"] in ("pending", "delivered")
    assert stored[first["request_id"]]["slot"] != stored[second["request_id"]]["slot"]
    assert procprofile.slot_of({"target": "control", "vm": "arp-1"}) == stored[first["request_id"]]["slot"]


def done_of(data: bytes, chunks: int = 1) -> dict[str, Any]:
    return {"chunks": chunks, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def view(*bodies: dict[str, Any], status: str = "verified") -> dict[str, Any]:
    return {"responses": [{"seq": i + 1, "status": status, "body": body} for i, body in enumerate(bodies)]}


def chunk(index: int, data: bytes) -> dict[str, Any]:
    return {"step": "chunk", "index": index, "data": base64.b64encode(data).decode()}


def test_the_chunks_must_be_complete_and_match_done() -> None:
    packed = gzip.compress(b"profile", mtime=0)
    halves = (chunk(0, packed[:10]), chunk(1, packed[10:]))
    assert procprofile.collect(view(*reversed(halves)), done_of(b"profile", 2)) == b"profile"
    bad = [
        (view(halves[0]), done_of(b"profile", 2)),  # a chunk missing
        (view(*halves, status="unverifiable"), done_of(b"profile", 2)),  # never an unverified one
        (view(chunk(0, b"not gzip")), done_of(b"profile")),
        (view(*halves), done_of(b"other", 2)),  # size and digest
        (view(*halves), {**done_of(b"profile", 2), "sha256": "0" * 64}),
    ]
    for answer, done in bad:
        with pytest.raises(PlatformError) as raised:
            procprofile.collect(answer, done)
        assert raised.value.fields.get("reason") == "response_invalid"


def test_a_record_that_is_no_speedscope_document_is_not_written(tmp_path: Path) -> None:
    with pytest.raises(PlatformError):
        procprofile.write(tmp_path, "p", b"[1]", {"format": "speedscope"})
    assert list(tmp_path.iterdir()) == []


def test_the_request_body_is_the_devices_contract() -> None:
    args = Namespace(
        target="server", vm="vm-0000abcd", mode="record", seconds=1, rate=1000, threads=False, gil=False, idle=True,
        native=True, subprocesses=True,
    )  # fmt: skip
    assert procprofile.request_body(args) == {
        "target": "server",
        "vm": "vm-0000abcd",
        "mode": "record",
        "seconds": 1,
        "rate": 1000,
        "idle": True,
        "native": True,
        "subprocesses": True,
    }


def done_body(**changes: Any) -> dict[str, Any]:
    body = {
        "step": "done",
        "target": "control",
        "vm": "arp-48c7da54",
        "mode": "record",
        "format": "speedscope",
        "bytes": 10,
        "sha256": "a" * 64,
        "chunks": 1,
    }
    return {**body, **changes}


def test_the_device_answers_follow_their_contract() -> None:
    good = [
        {"step": "chunk", "index": 0, "data": "AAAA"},
        {"step": "chunk", "index": 23, "data": "A" * 218452 + "AA=="},
        done_body(),
        done_body(target="runner", vm=None, mode="dump", format="text", chunks=24),
        {"step": "failed", "code": "busy"},
    ]
    for body in good:
        assert devicereq.response_body("process.profile", body) == body, body
    bad = [
        {"step": "chunk", "index": 24, "data": "AAAA"},
        {"step": "chunk", "index": True, "data": "AAAA"},
        {"step": "chunk", "index": 0, "data": "AA"},
        {"step": "chunk", "index": 0, "data": "!!!!"},
        {"step": "chunk", "index": 0, "data": "A" * 218460},
        {"step": "chunk", "index": 0, "data": "AAAA", "more": 1},
        done_body(target="shell"),
        done_body(vm="ARP"),
        done_body(mode="trace"),
        done_body(format="text"),
        done_body(bytes=-1),
        done_body(bytes=64 * 1024 * 1024 + 1),
        done_body(bytes="10"),
        done_body(sha256="A" * 64),
        done_body(chunks=0),
        done_body(chunks=25),
        {k: v for k, v in done_body().items() if k != "vm"},
        {"step": "progress"},
    ]
    for body in bad:
        assert devicereq.response_body("process.profile", body) is None, body
