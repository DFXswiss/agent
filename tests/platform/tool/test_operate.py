"""`agent-platform browser open|close|run|handover` and the actions against the hub double and a double of the device's
end of the tunnel (ADR-5285; 11-agent-access.md section 8.4): a sandbox is opened and closed without a prompt, steps and
files go through the tunnel only, a vault value is sealed for the browser and never shown, a check for humans is named,
every failure names its cause, and a sandbox that stands still is replaced."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
from collections.abc import AsyncIterator, Callable, Mapping
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_platform import devicereq, hubend, operate, tasks, upkeep, vault, vnc
from agent_platform.errors import PlatformError
from agent_platform.hub import AgentClient, refused
from agent_platform.operate import Local, Options, checked_step, parse_steps, web_address
from agent_platform.sessions import session_row
from agent_platform.wsclient import HandshakeFailed
from agent_runner.crypto import hpke
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.keys import Identity, x25519_public_raw
from agent_runner.sync import http
from agent_runner.vnc.messages import Channel, ChannelEnded
from agent_runner.vnc.tunnel import DEVICE, SocketClosed, Tunnel, new_key

from .conftest import Tool
from .fakes.relay import opened, relay, respond
from .fakes.sessions import add_session, state_of
from .hubfake import HubFake, User
from .seeding import assign_device, new_task
from .test_vault import opened as opened_item
from .test_vnc import OFFER as SCREEN
from .test_vnc import Device as Screen
from .test_vnc import viewer

KEY = new_key()
OFFER = ({"step": "operate", "key": b64u_encode(KEY)}, False)
BROWSER = "br-00000000000a"
CLOSES = "2027-01-01T20:00:00.000Z"
CLOSED = object()


def page(**changes: Any) -> dict[str, Any]:
    """The answer of an action, as the device sends it."""
    result = {
        "ok": True,
        "browser_id": BROWSER,
        "url": "https://a.test/",
        "title": "A",
        "snapshot": '- button "Go" [ref=e1]',
        "human_check": None,
        "error": None,
        "closes_at": CLOSES,
    }
    return {"ok": True, "result": {**result, **changes}}


def refusal(code: str, message: str = "why") -> dict[str, Any]:
    return {"ok": False, "error": {"code": code, "message": message}}


class End:
    """One end of an in-memory WebSocket."""

    def __init__(self, inbox: asyncio.Queue[Any], outbox: asyncio.Queue[Any]) -> None:
        self.inbox = inbox
        self.outbox = outbox

    async def recv(self) -> Any:
        found = await self.inbox.get()
        if found is CLOSED:
            raise SocketClosed
        return found

    async def send(self, record: Any) -> None:
        self.outbox.put_nowait(record)


class Device:
    """The device's end of every conversation: keeps the steps with their files and answers each with the next of
    `answers` - `(answer, bytes)`, a function of the step, or None, which ends the connection instead."""

    def __init__(self, hub: HubFake) -> None:
        self.hub = hub
        self.answers: list[Any] = []
        self.steps: list[dict[str, Any]] = []
        self.files: list[bytes] = []
        self.paired = vnc.PAIRED
        self.refusals: list[Exception] = []
        self.reason: str | None = "closed"
        self.prepare: Callable[[], None] = lambda: None
        """What the client does before its connection starts."""

    @contextlib.asynccontextmanager
    async def connect(
        self, url: str, headers: Mapping[str, str], *, start: Callable[[], None] = lambda: None
    ) -> AsyncIterator[End]:
        self.prepare()
        start()
        if self.refusals:
            raise self.refusals.pop(0)
        request = url.rsplit("/", 1)[1]
        to_tool: asyncio.Queue[Any] = asyncio.Queue()
        to_device: asyncio.Queue[Any] = asyncio.Queue()
        to_tool.put_nowait(self.paired)
        channel = Channel(End(to_device, to_tool), Tunnel(KEY, request, DEVICE))
        serving = asyncio.ensure_future(self.serve(channel, to_tool))
        try:
            yield End(to_tool, to_device)
            await serving
        finally:
            serving.cancel()
            await asyncio.gather(serving, return_exceptions=True)
            if self.reason is not None:
                respond(self.hub, request, {"step": "done", "reason": self.reason}, final=True)

    async def serve(self, channel: Channel, to_tool: asyncio.Queue[Any]) -> None:
        while True:
            try:
                step = await channel.receive()
            except ChannelEnded:
                return
            self.steps.append(step)
            for file in step.get("files", []):
                self.files.append(b"".join([piece async for piece in channel.read(file["bytes"])]))
            answer = self.answers.pop(0) if self.answers else page()
            if callable(answer):
                answer = answer(step)
            if answer is None:
                to_tool.put_nowait(CLOSED)
                return
            body, data = answer if isinstance(answer, tuple) else (answer, b"")
            await channel.send(body)
            await channel.write(data)


@pytest.fixture
def device(hub: HubFake, monkeypatch: pytest.MonkeyPatch) -> Device:
    found = Device(hub)
    monkeypatch.setattr(operate, "OPTIONS", Options(connect=found.connect, poll=0.01, answer=5.0))
    monkeypatch.setattr(operate, "REASON_SECONDS", 0.05)
    monkeypatch.setattr(hubend, "PAUSES", (0.0,))
    monkeypatch.setattr(devicereq, "POLL_S", 0.01)
    return found


def offered(hub: HubFake, times: int = 1) -> None:
    relay(hub).script[devicereq.OPERATE_KIND] = [[OFFER] for _ in range(times)]


@pytest.fixture
def session(tool: Tool, hub: HubFake, account: User) -> str:
    """A session of the user on a device that serves the conversations, with its offer for the next 20."""
    _org, wg, platform = assign_device(tool, hub, account)
    relay(hub).features[platform] = [operate.FEATURE, "vnc"]
    offered(hub, 20)
    return add_session(hub, new_task(tool, wg), device=platform)


def act(tool: Tool, session: str, name: str, *argv: str, stdin: str = "") -> tuple[int, dict[str, Any]]:
    return tool.run("browser", name, "--session", session, *argv, stdin=stdin)


# --- actions ---


@pytest.mark.parametrize(
    ("argv", "tool_name", "arguments"),
    [
        (("navigate", "--url", "https://a.test/"), "browser_navigate", {"url": "https://a.test/"}),
        (("navigate", "--history", "back", "--wait-until", "load"), "browser_navigate",
         {"history": "back", "wait_until": "load"}),
        (("snapshot",), "browser_snapshot", {}),
        (("click", "--target", "e1", "--no-snapshot"), "browser_click", {"target": "e1", "snapshot": False}),
        (("click", "--at", "0", "20", "--double", "--button", "right"), "browser_click",
         {"x": 0, "y": 20, "double": True, "button": "right"}),
        (("hover", "--target", "e1"), "browser_hover", {"target": "e1"}),
        (("type", "--target", "e1", "--text", "", "--submit"), "browser_type",
         {"target": "e1", "text": "", "submit": True}),
        (("select", "--target", "e1", "--value", "CH", "--value", "DE"), "browser_select",
         {"target": "e1", "values": ["CH", "DE"]}),
        (("press", "--key", "Enter"), "browser_press", {"key": "Enter"}),
        (("scroll", "--dy", "-600"), "browser_scroll", {"dy": -600}),
        (("wait", "--text", "Hi", "--timeout-ms", "500"), "browser_wait", {"text": "Hi", "timeout_ms": 500}),
        (("tabs", "--action", "select", "--index", "0"), "browser_tabs", {"action": "select", "index": 0}),
        (("evaluate", "--expression", "1+1"), "browser_evaluate", {"expression": "1+1"}),
        (("dialog", "--action", "accept", "--text", "yes"), "browser_dialog", {"action": "accept", "text": "yes"}),
    ],
)  # fmt: skip
def test_every_action_is_one_step_of_the_device(
    argv: tuple[str, ...],
    tool_name: str,
    arguments: dict[str, Any],
    *,
    tool: Tool,
    hub: HubFake,
    device: Device,
    session: str,
) -> None:
    code, found = act(tool, session, *argv)
    assert code == 0, found
    assert device.steps == [{"tool": tool_name, "arguments": arguments}]
    assert (found["session_id"], found["page_url"], found["closes_at"]) == (session, "https://a.test/", CLOSES)
    assert found["snapshot"] == '- button "Go" [ref=e1]'
    assert "human_note" not in found
    [request] = [row for row in relay(hub).requests.values() if row["kind"] == devicereq.OPERATE_KIND]
    assert opened(hub, request["request_id"]) == {"session": session}  # nothing of the step is in the request


def test_texts_come_from_stdin_as_well(tool: Tool, device: Device, session: str) -> None:
    act(tool, session, "type", "--target", "e1", "--text", "-", stdin="typed")
    act(tool, session, "evaluate", "--expression", "-", stdin="2+2")
    assert [step["arguments"] for step in device.steps] == [{"target": "e1", "text": "typed"}, {"expression": "2+2"}]


def test_files_go_through_the_tunnel(tool: Tool, device: Device, session: str, tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_bytes(b"A" * 70_000)
    (tmp_path / "b.txt").write_bytes(b"")
    files = ("--file", str(tmp_path / "a.txt"), "--file", str(tmp_path / "b.txt"))
    code, found = act(tool, session, "upload", "--target", "e1", *files)
    assert code == 0, found
    assert device.steps[0]["arguments"] == {"target": "e1", "paths": ["a.txt", "b.txt"]}
    assert device.files == [b"A" * 70_000, b""]
    picture = b"\x89PNG" + bytes(70_000)
    device.answers = [({**page(), "file": {"name": "1-ab.png", "bytes": len(picture)}}, picture)]
    code, found = act(tool, session, "screenshot", "--output", str(tmp_path / "page.png"), "--full-page")
    assert code == 0, found
    assert (tmp_path / "page.png").read_bytes() == picture
    assert found["file"]["name"] == "1-ab.png"
    assert device.steps[1]["arguments"] == {"full_page": True}
    device.answers = [({**page(), "file": {"name": "r.pdf", "bytes": 3}}, b"PDF")]
    act(tool, session, "download", "--target", "e2", "--output", str(tmp_path / "r.pdf"))
    assert (tmp_path / "r.pdf").read_bytes() == b"PDF"
    code, found = act(tool, session, "upload", "--target", "e1", "--file", str(tmp_path / "missing"))
    assert (found["error"], found["reason"]) == ("invalid_argument", "file_unreadable")
    (tmp_path / "folder").mkdir()  # it is there when the steps are checked and cannot be read when it is sent
    code, found = act(tool, session, "upload", "--target", "e1", "--file", str(tmp_path / "folder"))
    assert (code, found["error"], found["reason"]) == (1, "invalid_argument", "file_unreadable")
    assert len(device.steps) == 3


def test_several_steps_are_one_conversation(
    tool: Tool, hub: HubFake, device: Device, session: str, tmp_path: Path
) -> None:
    (tmp_path / "cv.pdf").write_bytes(b"CV")
    device.answers = [page(), page(human_check="widget"), page(), ({**page(), "file": {"name": "s", "bytes": 1}}, b"S")]
    steps = [
        {"do": "navigate", "url": "https://a.test/"},
        {"do": "upload", "target": "e1", "files": ["cv.pdf"]},
        {"do": "snapshot"},
        {"do": "screenshot", "output": "shot.png"},
    ]
    argv = ("--file", str(tmp_path / "cv.pdf"), "--output", str(tmp_path / "out"))
    code, found = act(tool, session, "run", *argv, stdin=json.dumps(steps))
    assert code == 0, found
    assert [entry["do"] for entry in found["steps"]] == ["navigate", "upload", "snapshot", "screenshot"]
    assert [step["arguments"].get("snapshot") for step in device.steps] == [False, False, None, None]
    assert (tmp_path / "out" / "shot.png").read_bytes() == b"S"
    assert (found["human_check"], found["browser_id"], found["closes_at"]) == ("widget", BROWSER, CLOSES)
    assert f"browser handover --session {session}" in found["steps"][1]["human_note"]
    assert len([row for row in relay(hub).requests.values() if row["kind"] == devicereq.OPERATE_KIND]) == 1


def test_the_first_step_that_fails_ends_the_run(tool: Tool, device: Device, session: str) -> None:
    device.answers = [page(), page(ok=False, error="No element matches e9.")]
    steps = [{"do": "press", "key": "Tab"}, {"do": "click", "target": "e9"}, {"do": "press", "key": "Enter"}]
    code, found = act(tool, session, "run", stdin=json.dumps(steps))
    assert (code, found["error"], found["reason"], found["message"]) == (
        1,
        "browser_failed",
        "action_failed",
        "No element matches e9.",
    )
    assert (found["step"], [entry["do"] for entry in found["steps"]]) == (2, ["press"])
    assert found["failed"]["page_url"] == "https://a.test/"
    assert len(device.steps) == 2


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("no json", "steps"),
        ("{}", "steps"),
        ("[]", "steps"),
        ("[1]", "step_unknown"),
        ('[{"do": "open"}]', "step_unknown"),
        ('[{"do": 1}]', "step_unknown"),
        ('[{"do": "press"}]', "step_field"),
        ('[{"do": "press", "key": "a", "more": 1}]', "step_field"),
        ('[{"do": "snapshot", "snapshot": true}]', "step_field"),
        ('[{"do": "screenshot", "output": "a.png"}]', "step_output"),
        ('[{"do": "upload", "target": "e1", "files": ["/etc/passwd"]}]', "step_file"),
        ('[{"do": "upload", "target": "e1", "files": ["a"]}]', "step_file"),
        ('[{"do": "upload", "target": "e1", "files": []}]', "step_file"),
        ('[{"do": "upload", "target": "e1", "files": "a"}]', "step_file"),
        ('[{"do": "type", "target": "e1"}]', "type_source"),
        ('[{"do": "type", "target": "e1", "text": "a", "item": "b"}]', "type_source"),
        ('[{"do": "type", "target": "e1", "text": "a", "field": "b"}]', "type_source"),
        ('[{"do": "type", "target": 7, "item": "01a2d277-c955-7e7a-ac3f-badcac16e368"}]', "step_value"),
    ],
)
def test_steps_are_checked_before_the_first_one_runs(text: str, reason: str) -> None:
    with pytest.raises(PlatformError) as wrong:
        parse_steps(text, Local())
    assert (wrong.value.code, wrong.value.fields["reason"]) == ("invalid_argument", reason)


@pytest.mark.parametrize(
    "step",
    [
        {"do": "click"},
        {"do": "click", "x": 1},
        {"do": "click", "target": "e1", "x": 1, "y": 1},
        {"do": "click", "x": 1280, "y": 1},
        {"do": "navigate"},
        {"do": "navigate", "url": "https://a.test/", "history": "back"},
        {"do": "navigate", "url": "file:///etc/passwd"},
        {"do": "wait"},
        {"do": "wait", "timeout_ms": 5},
        {"do": "wait", "ms": 20001},
        {"do": "download", "output": "a"},
        {"do": "press", "key": 7},
        {"do": "press", "key": "a\0"},
        {"do": "select", "target": "e1", "values": []},
        {"do": "tabs", "action": "shut"},
        {"do": "type", "target": "e1", "text": "a", "submit": "yes"},
        {"do": "press", "key": "a", "snapshot": 1},
    ],
)
def test_a_step_the_device_would_refuse_stops_the_run_before_its_first(
    step: dict[str, Any], *, tool: Tool, hub: HubFake, device: Device, session: str, tmp_path: Path
) -> None:
    steps = json.dumps([{"do": "press", "key": "Enter"}, step])
    code, found = act(tool, session, "run", "--output", str(tmp_path / "out"), stdin=steps)
    assert (code, found["error"], found["reason"], found["step"]) == (1, "invalid_argument", "step_value", 2)
    assert device.steps == []
    assert not (tmp_path / "out").exists()
    assert not [row for row in relay(hub).requests.values() if row["kind"] == devicereq.OPERATE_KIND]


def test_every_saved_file_is_a_new_one(tool: Tool, device: Device, session: str, tmp_path: Path) -> None:
    run = json.dumps([{"do": "screenshot", "output": "a"}])
    out = tmp_path / "out"
    out.mkdir()
    for argv, text in (
        (("screenshot", "--output", str(out / "a")), ""),
        (("download", "--target", "e1", "--output", str(out / "a")), ""),
        (("run", "--output", str(out)), run),
    ):
        former, other = out / "a", out / "other"
        for path in (former, other):
            path.unlink(missing_ok=True)
        former.write_bytes(b"former content")
        former.chmod(0o644)
        other.hardlink_to(former)
        device.answers = [({**page(), "file": {"name": "s", "bytes": 3}}, b"new")]
        code, found = act(tool, session, *argv, stdin=text)
        assert code == 0, found
        assert (former.read_bytes(), former.stat().st_mode & 0o777) == (b"new", 0o600)
        assert other.read_bytes() == b"former content"
        assert sorted(path.name for path in out.iterdir()) == ["a", "other"]


def test_a_file_that_cannot_be_saved_names_the_step_and_those_before(
    tool: Tool, device: Device, session: str, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    (out / "folder").mkdir(parents=True)
    (out / "target").write_bytes(b"kept")
    (out / "link").symlink_to(out / "target")
    for name in ("link", "folder"):
        device.answers = [page(), ({**page(), "file": {"name": "s", "bytes": 1}}, b"S")]
        steps = [{"do": "press", "key": "Tab"}, {"do": "screenshot", "output": name}]
        code, found = act(tool, session, "run", "--output", str(out), stdin=json.dumps(steps))
        assert (code, found["reason"], found["step"], len(found["steps"])) == (1, "output_unwritable", 2, 1)
    assert (out / "target").read_bytes() == b"kept"
    assert sorted(path.name for path in out.iterdir()) == ["folder", "link", "target"]


def test_a_new_file_that_cannot_take_its_place_leaves_the_former_one(
    tool: Tool, device: Device, session: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / "a").write_bytes(b"former content")
    written: list[bytes] = []

    replace = os.replace

    def full(part: str, path: str) -> None:
        if Path(path) != out / "a":
            return replace(part, path)
        written.append(Path(part).read_bytes())
        raise OSError("no space")

    device.answers = [({**page(), "file": {"name": "s", "bytes": 3}}, b"new")]
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", full)
        code, found = act(tool, session, "screenshot", "--output", str(out / "a"))
    assert (code, found["error"], found["reason"]) == (1, "invalid_argument", "output_unwritable")
    assert written == [b"new"]
    assert [(path.name, path.read_bytes()) for path in out.iterdir()] == [("a", b"former content")]


def test_a_file_name_of_a_step_leads_nowhere_else(tmp_path: Path) -> None:
    (tmp_path / "one").mkdir()
    for path in (tmp_path / "a", tmp_path / "one" / "a"):
        path.write_bytes(b"")
    twice = Local((str(tmp_path / "a"), str(tmp_path / "one" / "a")), str(tmp_path), several=True)
    for entry in (
        {"do": "upload", "target": "e1", "files": ["a"]},  # two files of that name
        {"do": "screenshot", "output": "../a.png"},
        {"do": "screenshot", "output": ".."},
        {"do": "screenshot", "output": 7},
    ):
        with pytest.raises(PlatformError) as wrong:
            checked_step(entry, twice)
        assert wrong.value.fields["reason"] == "step_file"
    large = tmp_path / "large"
    with large.open("wb") as sparse:
        sparse.truncate(operate.UPLOAD_BYTES + 1)
    with pytest.raises(PlatformError):
        checked_step({"do": "upload", "target": "e1", "files": ["large"]}, Local((str(large),)))


# --- secrets ---


def _sealed(private: X25519PrivateKey, step: dict[str, Any]) -> Any:
    return json.loads(hpke.open_(private, operate.SECRET_INFO, b64u_decode(step["arguments"]["secret"])))


def test_one_item_fills_the_password_and_its_confirmation_unseen(
    tool: Tool, hub: HubFake, account: User, device: Device, session: str
) -> None:
    argv = ("--kind", "login", "--name", "shop", "--generate", "--username", "ada", "--url", "https://Shop.test/new")
    _code, added = tool.run("vault", "add", *argv)
    item = added["item_id"]
    password = opened_item(hub, account, item)["fields"]["password"]
    private = X25519PrivateKey.generate()
    device.answers = [{"ok": True, "result": {"key": b64u_encode(x25519_public_raw(private))}}]
    steps = [
        {"do": "type", "target": "#user", "item": item, "field": "username"},
        {"do": "type", "target": "#pw", "item": item},
        {"do": "type", "target": "#pw2", "item": item, "submit": True},
    ]
    code, found = act(tool, session, "run", stdin=json.dumps(steps))
    assert code == 0, found
    assert [step["tool"] for step in device.steps] == ["key", "browser_type", "browser_type", "browser_type"]
    url = "https://Shop.test/new"  # its origin is read by the browser alone
    assert [_sealed(private, step) for step in device.steps[1:]] == [
        {"url": url, "value": "ada"},
        {"url": url, "value": password},
        {"url": url, "value": password},
    ]
    assert device.steps[3]["arguments"]["submit"] is True
    assert password not in repr([added, found, device.steps])


def test_an_item_that_cannot_be_typed_is_refused_before_anything_runs(
    tool: Tool, hub: HubFake, device: Device, session: str
) -> None:
    def item(*argv: str, kind: str = "login", stdin: str = "") -> str:
        return str(tool.run("vault", "add", "--kind", kind, "--name", "x", *argv, stdin=stdin)[1]["item_id"])

    good = item("--generate", "--url", "https://a.test")
    plain = item("--generate", "--url", "http://a.test")
    past = item("--generate", "--url", "https://a.test", "--expires", "2020-01-01T00:00:00.000Z")
    revoked = item("--generate", "--url", "https://a.test")
    tool.run("vault", "revoke", "--id", revoked)
    for argv, reason in (
        ((plain,), "item_url"),
        ((past,), "item_ended"),
        ((revoked,), "item_ended"),
        ((good, "--field", "username"), "item_field"),
        ((good, "--field", "url"), "item_field"),
    ):
        _code, found = act(tool, session, "type", "--target", "e1", "--item", *argv)
        assert (found["error"], found["reason"]) == ("invalid_argument", reason), argv
    assert device.steps == []
    device.answers = [{"ok": True, "result": {"key": "short"}}]
    assert act(tool, session, "type", "--target", "e1", "--item", good)[1]["reason"] == "answer_invalid"


def test_an_item_the_tool_cannot_prove_is_never_typed(
    tool: Tool, device: Device, session: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = str(
        tool.run("vault", "add", "--kind", "login", "--name", "x", "--generate", "--url", "https://a.test")[1][
            "item_id"
        ]
    )

    def unproven(_account: Any, _meta: Any) -> Any:
        raise vault.Unverifiable("signature_invalid")

    with monkeypatch.context() as patch:
        patch.setattr(vault, "open_item", unproven)
        found = act(tool, session, "type", "--target", "e1", "--item", item)[1]
        assert (found["error"], found["reason"]) == ("hub_refused", "signature_invalid")
    read = vault.fetch
    monkeypatch.setattr(vault, "fetch", lambda account, name: {**read(account, name), "expires_at": "soon"})
    found = act(tool, session, "type", "--target", "e1", "--item", item)[1]
    assert (found["error"], found["reason"]) == ("hub_refused", "response_invalid")
    assert device.steps == []


@pytest.mark.parametrize("value", ["", "x" * 4097, "\U0001f600" * 2049, "\x01" * 4096])
def test_a_value_of_no_length_the_browser_takes_stops_the_run_before_its_first_step(
    value: str, *, tool: Tool, hub: HubFake, device: Device, session: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    argv = ("--kind", "login", "--name", "x", "--generate", "--url", "https://a.test")
    item = str(tool.run("vault", "add", *argv)[1]["item_id"])
    open_item = vault.open_item

    def holding(account: Any, meta: Any) -> Any:
        header, body = open_item(account, meta)
        return header, {**body, "fields": {**body["fields"], "password": value}}

    monkeypatch.setattr(vault, "open_item", holding)
    steps = [{"do": "click", "target": "e1"}, {"do": "type", "target": "e2", "item": item}]
    code, found = act(tool, session, "run", stdin=json.dumps(steps))
    assert (code, found["error"], found["reason"], found["item_id"]) == (1, "invalid_argument", "item_length", item)
    assert device.steps == []
    assert not [row for row in relay(hub).requests.values() if row["kind"] == devicereq.OPERATE_KIND]


@pytest.mark.parametrize("value", ["x", "\u00fc" * 4096, "\U0001f600" * 2048])
def test_the_longest_value_the_browser_takes_is_typed(value: str) -> None:
    secret = operate.Secret("https://a.test/", value)
    assert operate._typable(secret)
    sealed = operate.seal_secret(b64u_encode(x25519_public_raw(X25519PrivateKey.generate())), secret)
    assert len(b64u_decode(sealed)) == len(operate._plaintext(secret)) + operate.SEAL_BYTES


@pytest.mark.parametrize(
    ("url", "valid"),
    [
        ("https://a.test/login?x=1", True),
        ("https://[::1]/", True),
        ("https://straße.test/", True),
        ("http://a.test/", False),
        ("https:///x", False),
        ("https://[::1", False),
        ("a.test", False),
        (None, False),
    ],
)
def test_only_an_https_address_can_take_an_item(url: object, valid: bool) -> None:
    assert web_address(url) is valid


# --- failures ---


def test_the_device_names_why_a_step_did_not_run(tool: Tool, device: Device, session: str) -> None:
    for answer, reason in (
        (refusal("not_found"), "no_browser"),
        (refusal("params_invalid"), "step_invalid"),
        (refusal("unavailable"), "refused"),
        ({"ok": True, "result": None}, "answer_invalid"),
        ({"ok": False, "error": "x"}, "refused"),
    ):
        device.answers = [answer]
        code, found = act(tool, session, "snapshot")
        assert (code, found["error"], found["reason"], found["step"]) == (1, "browser_failed", reason, 1)
        assert found["next"]


def test_a_conversation_that_breaks_off_names_the_devices_word(tool: Tool, device: Device, session: str) -> None:
    device.answers, device.reason = [None], "timeout"
    found = act(tool, session, "press", "--key", "Enter")[1]
    assert (found["reason"], found["failure"], found["may_have_run"]) == ("conversation_ended", "timeout", True)
    assert "hub_status" not in found
    device.paired, device.reason = "other", None  # no pairing, and the device says nothing
    found = act(tool, session, "press", "--key", "Enter")[1]
    assert (found["failure"], found["may_have_run"]) == ("unreachable", False)


def test_a_hub_that_cannot_be_read_leaves_the_end_without_a_word(
    tool: Tool, device: Device, session: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unread(_account: Any, _prepared: Any) -> Any:
        raise PlatformError("hub_unreachable")

    def lost(_step: dict[str, Any]) -> None:
        monkeypatch.setattr(operate, "read", unread)

    device.answers = [lost]
    found = act(tool, session, "press", "--key", "Enter")[1]
    assert (found["reason"], found["failure"]) == ("conversation_ended", "unreachable")


def test_a_tunnel_that_is_gone_after_the_last_answer_changes_nothing() -> None:
    class Gone:
        async def send(self, _record: Any) -> None:
            raise SocketClosed

        async def recv(self) -> Any:
            raise SocketClosed

    asyncio.run(operate._leave(Channel(Gone(), Tunnel(KEY, uuid7(), DEVICE))))


def test_a_tunnel_the_hub_refuses_is_tried_again_and_then_named(tool: Tool, device: Device, session: str) -> None:
    device.refusals = [HandshakeFailed(403)]
    assert act(tool, session, "snapshot")[0] == 0
    device.refusals = [HandshakeFailed(403), HandshakeFailed(403)]
    found = act(tool, session, "snapshot")[1]
    assert (found["reason"], found["hub_status"], found["may_have_run"]) == ("conversation_ended", 403, False)


def test_a_device_that_offers_nothing_names_its_cause(
    tool: Tool, hub: HubFake, device: Device, session: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    relay(hub).script[devicereq.OPERATE_KIND] = [[({"step": "failed", "code": "no_session"}, True)]]
    found = act(tool, session, "snapshot")[1]
    assert (found["reason"], found["failure"]) == ("not_offered", "no_session")
    monkeypatch.setattr(operate, "OFFER_SECONDS", 0.02)
    relay(hub).script[devicereq.OPERATE_KIND] = []
    assert act(tool, session, "snapshot")[1]["failure"] == "timeout"
    with monkeypatch.context() as patch:
        patch.setattr(operate, "device_keys", lambda *_: None)
        found = act(tool, session, "snapshot")[1]
        assert (found["error"], found["reason"]) == ("no_device", "device_not_assigned")
    platform = state_of(hub).rows[session]["device_id"]
    relay(hub).features[platform] = ["vnc"]
    found = act(tool, session, "snapshot")[1]
    assert (found["error"], found["reason"]) == ("no_device", "device_outdated")
    state_of(hub).rows[session]["state"] = "stopped"
    assert act(tool, session, "snapshot")[1]["reason"] == "session_not_running"


# --- opening and closing ---


@pytest.fixture
def sandboxes(hub: HubFake, session: str, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The sandboxes `browser open` creates: the hub places each on the device of `session` at once."""
    made: list[dict[str, Any]] = []
    create = tasks.task_create
    platform = state_of(hub).rows[session]["device_id"]

    def created(account: Any, wg: str, text: Any, **named: Any) -> Any:
        assert text is None  # no prompt, so no model works in it
        found = create(account, wg, text, **named)
        row = add_session(hub, found["task_id"], device=platform, state="starting")
        rows = state_of(hub).rows
        rows[found["session_id"]] = {**rows.pop(row), "session_id": found["session_id"]}
        made.append(found)
        return found

    monkeypatch.setattr(tasks, "task_create", created)
    return made


def _opened(vm: str | None = "running", **changes: Any) -> dict[str, Any]:
    answer = page(**changes)
    answer["result"] |= {"session_vm": vm, "created": True, "idle_seconds": 600}
    return answer


def test_a_sandbox_opens_and_closes_without_a_prompt(
    tool: Tool, hub: HubFake, device: Device, sandboxes: list[dict[str, Any]]
) -> None:
    device.answers = [_opened()]
    code, found = tool.run("browser", "open", "--url", "https://a.test/", "--idle", "900")
    assert code == 0, found
    [made] = sandboxes
    assert (found["session_id"], found["task_id"]) == (made["session_id"], made["task_id"])
    assert (found["browser_id"], found["page_url"], found["closes_at"]) == (BROWSER, "https://a.test/", CLOSES)
    assert device.steps == [{"tool": "open", "arguments": {"url": "https://a.test/", "idle_seconds": 900}}]
    code, closed = tool.run("browser", "close", "--session", made["session_id"])
    assert code == 0, closed
    assert (closed["closed"], closed["task_closed"]) == (True, True)
    assert hub.tasks[made["task_id"]]["task"]["state"] == "closed"
    assert len(device.steps) == 1  # the end of the task ends the browser


def test_the_first_page_is_answered_with_its_check_for_humans_or_its_failure(
    tool: Tool, hub: HubFake, device: Device, session: str, sandboxes: list[dict[str, Any]]
) -> None:
    device.answers = [_opened(human_check="page")]
    code, found = tool.run("browser", "open", "--url", "https://a.test/")
    assert (code, found["human_check"], found["snapshot"]) == (0, "page", '- button "Go" [ref=e1]')
    assert f"browser handover --session {found['session_id']}" in found["human_note"]
    assert "ok" not in found or found["ok"] is True
    device.answers = [_opened(ok=False, error="net::ERR_NAME_NOT_RESOLVED")]
    code, found = tool.run("browser", "open", "--url", "https://nowhere.test/")
    assert (code, found["error"], found["reason"]) == (1, "browser_failed", "action_failed")
    assert found["message"] == "net::ERR_NAME_NOT_RESOLVED"
    made = sandboxes[1]
    assert (found["session_id"], found["task_id"]) == (made["session_id"], made["task_id"])
    assert found["failed"]["closes_at"] == CLOSES
    assert hub.tasks[made["task_id"]]["task"]["state"] != "closed"  # the browser is open
    device.answers = [_opened(ok=False, error="A person has the screen.")]
    found = tool.run("browser", "open", "--session", session)[1]
    assert (found["reason"], found["session_id"]) == ("action_failed", session)


def test_the_offer_of_a_device_is_asked_for_until_it_comes(monkeypatch: pytest.MonkeyPatch) -> None:
    steps, slept = iter(["waiting", "waiting", "operate"]), list[float]()
    monkeypatch.setattr(operate, "read", lambda *_: {"state": "sent"})
    monkeypatch.setattr(operate, "progress", lambda _: {"step": next(steps)})
    options = Options(clock=lambda: 0.0, sleep=slept.append, poll=0.5)
    account: Any = None
    assert operate._offer(account, {}, 10.0, options) == {"step": "operate"}
    assert slept == [0.5, 0.5]


@pytest.mark.parametrize(
    ("deadline", "device", "read_at"),
    [(3.0, None, [0.0, 2.5]), (2.0, None, [0.0]), (0.5, "late", [0.0]), (0.0, "late", [])],
)
def test_a_late_session_is_neither_read_again_nor_asked_for_its_browser(
    monkeypatch: pytest.MonkeyPatch, deadline: float, device: str | None, read_at: list[float]
) -> None:
    """Each read takes half a second here."""
    now, asked, submitted = [0.0], list[float](), list[Any]()

    def row(*_: Any) -> dict[str, Any]:
        asked.append(now[0])
        now[0] += 0.5
        return {"session": {"device_id": device, "state": "requested"}}

    def sleep(length: float) -> None:
        now[0] += length

    async def talk(_talk: Any) -> dict[str, Any]:
        return {}

    monkeypatch.setattr(operate, "session_row", row)
    monkeypatch.setattr(operate, "_device", lambda *_: ("device", None))
    monkeypatch.setattr(operate, "submit", lambda *named, **_: submitted.append(named))
    options = Options(clock=lambda: now[0], sleep=sleep, poll=1.0)
    account: Any = None
    with pytest.raises(PlatformError) as failed:
        operate._await_session(account, "session", deadline, options)
    assert (failed.value.fields["reason"], asked) == ("session_not_started", read_at)
    with pytest.raises(PlatformError) as failed:
        operate.converse(account, "session", talk, options=options, deadline=deadline)
    assert (failed.value.fields["reason"], failed.value.fields["failure"]) == ("not_offered", "timeout")
    assert (asked, submitted) == (read_at, [])


@pytest.mark.parametrize(
    ("deadline", "began"),
    [
        (1, ["session"]),
        (2, ["session", "keys"]),
        (3, ["session", "keys", "features"]),
        (5, ["session", "keys", "features", "submit", "offer"]),
        (6, ["session", "keys", "features", "submit", "offer", "connect"]),
    ],
)
def test_no_part_of_opening_begins_once_the_time_is_over(
    monkeypatch: pytest.MonkeyPatch, deadline: int, began: list[str]
) -> None:
    """Each part takes a second here, and the connection is refused."""
    now, parts = [0.0], list[str]()

    def part(name: str, answer: Any) -> Any:
        def answered(*_: Any, **_named: Any) -> Any:
            parts.append(name)
            now[0] += 1
            return answer

        return answered

    def closed(*_: Any) -> Any:
        parts.append("connect")
        raise SocketClosed

    class Hub:
        def upgrade(self, _path: str) -> tuple[str, dict[str, str]]:
            return "wss://hub.test", {}

    row = {"session": {"device_id": "device", "state": "vm_ready"}}
    monkeypatch.setattr(operate, "session_row", part("session", row))
    monkeypatch.setattr(operate, "device_keys", part("keys", object()))
    monkeypatch.setattr(operate, "device_features", part("features", [operate.FEATURE]))
    monkeypatch.setattr(operate, "submit", part("submit", {"id": uuid7()}))
    monkeypatch.setattr(operate, "_offer", part("offer", {"step": "operate", "key": b64u_encode(KEY)}))
    monkeypatch.setattr(operate, "read", part("read", {}))
    monkeypatch.setattr(operate, "steady", lambda _renew, _connect: closed)
    monkeypatch.setattr(operate, "progress", lambda _: {"step": "failed", "reason": "timeout"})
    account: Any = Hub()
    with pytest.raises(PlatformError):
        operate.converse(account, "session", AsyncMock(), options=Options(clock=lambda: now[0]), deadline=deadline)
    assert [name for name in parts if name != "read"] == began


@pytest.mark.parametrize("slow", ["home_wg", "_close_unprompted"])
def test_no_sandbox_is_made_once_the_time_is_over(
    slow: str,
    *,
    tool: Tool,
    hub: HubFake,
    device: Device,
    sandboxes: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    asked = getattr(operate, slow)

    def late(*args: Any) -> Any:
        found = asked(*args)
        now[0] += 10
        return found

    monkeypatch.setattr(operate, slow, late)
    monkeypatch.setattr(operate, "OPTIONS", Options(connect=device.connect, poll=0.01, clock=lambda: now[0]))
    device.answers = [_opened("stopped"), _opened()]  # the first sandbox is gone, so it is closed for another one
    code, found = tool.run("browser", "open", "--wait", "5")
    assert (code, found["reason"], found["failure"]) == (1, "not_offered", "timeout")
    assert len(sandboxes) == (0 if slow == "home_wg" else 1)


@pytest.mark.parametrize("given", [False, True])
def test_no_request_of_opening_starts_once_the_time_is_over(
    *,
    given: bool,
    tool: Tool,
    hub: HubFake,
    device: Device,
    session: str,
    sandboxes: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every request takes a second here, and the time ends after each of them once: also one deep in another module,
    such as a log or the write of the task, starts only before it. What was made is closed again after it. The upkeep
    around every writing command is none of it."""
    now, sent, asked = [0.0], list[tuple[float, str, str]](), AgentClient._request
    ends, bound = list[float](), operate._in_time

    def in_time(deadline: float) -> Callable[[float], None]:
        ends.append(deadline)
        return bound(deadline)

    monkeypatch.setattr(operate, "_in_time", in_time)
    monkeypatch.setattr(upkeep, "around", lambda _account, work: work())
    monkeypatch.setattr("agent_platform.account.PAGE", 1)  # every log has further pages

    def request(client: AgentClient, method: str, path: str, body: object | None) -> Any:
        sent.append((now[0], method, path))
        try:
            return asked(client, method, path, body)
        finally:
            now[0] += 1

    monkeypatch.setattr(AgentClient, "_request", request)
    monkeypatch.setattr(operate, "OPTIONS", Options(connect=device.connect, poll=0.01, clock=lambda: now[0]))
    argv = ("--session", session) if given else ()
    device.answers = [_opened()]
    assert tool.run("browser", "open", *argv)[0] == 0
    needed = len(sent)
    assert [path for _at, _method, path in sent if "/log?after=" in path]
    for seconds in range(1, needed):
        now[0] = 0.0
        sent.clear()
        sandboxes.clear()
        offered(hub, 2)
        device.steps.clear()
        device.answers = [_opened()]
        code, found = tool.run("browser", "open", "--wait", str(seconds), *argv)
        late = [(method, path) for at, method, path in sent if at >= ends[-1]]
        if code == 0:  # a link of the answer is all that the time left out
            assert late == []
            continue
        assert found["error"] == "browser_failed", (seconds, found)
        assert sandboxes or late == [], (seconds, late)
        closing = [f"/v1/tasks/{made['task_id']}/close" for made in sandboxes]
        assert [path for method, path in late if method != "GET"] == closing, (seconds, late)
        assert all(path.startswith(f"/v1/tasks/{made['task_id']}") for made in sandboxes for _method, path in late[:1])
        assert device.steps == [] or found["reason"] == "conversation_ended"
        for made in sandboxes:
            assert hub.tasks[made["task_id"]]["task"]["state"] == "closed"


def test_the_wait_for_the_limit_of_the_key_ends_with_the_time(monkeypatch: pytest.MonkeyPatch) -> None:
    client, asked, slept = AgentClient.__new__(AgentClient), list[float](), list[float]()
    client.wait_rate = True
    monkeypatch.setattr(client, "_request", MagicMock(side_effect=refused("rate_limited", 429, 30, None)))
    monkeypatch.setattr("agent_platform.hub.time.sleep", slept.append)

    def in_time(wait: float) -> None:
        asked.append(wait)
        if wait:
            raise PlatformError("browser_failed")

    client.before_request = in_time
    with pytest.raises(PlatformError, match="browser_failed"):
        client._call_rate("GET", "/v1/me", None)
    assert (asked, slept) == ([0.0, 30.0], [])


@pytest.mark.parametrize(
    ("last", "attempts", "code"), [(3, 2, "hub_unreachable"), (2, 1, "hub_timeout"), (1, 0, "browser_failed")]
)
def test_a_signed_request_and_its_repeat_go_out_only_in_time(
    monkeypatch: pytest.MonkeyPatch, last: int, attempts: int, code: str
) -> None:
    """Every attempt meets a connection the hub had closed, and the signature number `last` takes the time left."""
    sent, signed, sign = list[str](), list[str](), http.Signer.sign

    class Gone(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            sent.append(request.url.path)
            await request.extensions["trace"]("http11.send_request_headers.started", {})
            raise httpx.ReadError("closed")

    def signing(signer: http.Signer, method: str, target: str, body: bytes) -> Any:
        signed.append(target)
        return sign(signer, method, target, body)

    def in_time(_wait: float) -> None:
        if len(signed) >= last:
            raise PlatformError("browser_failed")

    monkeypatch.setattr("agent_platform.hub.relay.transport", Gone)
    monkeypatch.setattr(http.Signer, "sign", signing)
    client = AgentClient("https://hub.test", uuid7(), Identity.generate(), bytes(Identity.generate().sig_public()))
    client.before_request = in_time
    try:
        with pytest.raises(PlatformError) as failed:
            client.call("POST", "/v1/tasks", {})
    finally:
        client.close()
    assert failed.value.code == code
    assert sent == ["/v1/tasks"] * attempts


def test_the_probe_of_the_healing_needs_no_time_and_new_connections_ask_for_it(monkeypatch: pytest.MonkeyPatch) -> None:
    sent, asked = list[str](), list[float]()

    class Gone(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            sent.append(request.url.path)
            raise httpx.ConnectError("closed")

    def late(wait: float) -> None:
        asked.append(wait)
        raise PlatformError("browser_failed")

    monkeypatch.setattr("agent_platform.hub.relay.transport", Gone)
    client = AgentClient("https://hub.test", uuid7(), Identity.generate(), bytes(Identity.generate().sig_public()))
    client.before_request = late
    try:
        signed = client._client
        assert client._loop.run_until_complete(signed._probe()) == "ConnectError"
        assert (len(sent), asked) == (1, [])
        monkeypatch.setattr(signed, "_probe", AsyncMock(return_value=None))
        lane = signed._lanes[http.CONTROL]
        client._loop.run_until_complete(signed._heal(lane, 1.0))
        assert lane.rebuilds == 1
        with pytest.raises(PlatformError, match="browser_failed"):
            client._request("GET", "/v1/me", None)
    finally:
        client.close()
    assert (len(sent), asked) == (1, [0.0])


@pytest.mark.parametrize(("clock", "sent"), [(2.0, 1), (3.0, 0)])
def test_the_step_that_opens_is_sent_only_in_time(monkeypatch: pytest.MonkeyPatch, clock: float, sent: int) -> None:
    talk: Any = AsyncMock()
    talk.ask.return_value = {"ok": True, "error": None}

    def paired(_account: Any, _session: str, conversation: Any, **_: Any) -> Any:
        return asyncio.run(conversation(talk))

    monkeypatch.setattr(operate, "_await_session", lambda *_: None)
    monkeypatch.setattr(operate, "converse", paired)
    monkeypatch.setattr(operate, "OPTIONS", Options(clock=lambda: clock))
    account: Any = None
    with contextlib.nullcontext() if sent else pytest.raises(operate.Ended):
        operate._opened(account, uuid7(), operate.Step("open", {}), 3.0)
    assert talk.ask.await_count == sent


@pytest.mark.parametrize(("seconds", "read_at"), [(2.5, [0.0, 1.0, 2.0]), (2.0, [0.0, 1.0]), (0.0, [])])
def test_nothing_is_read_once_the_time_is_over(
    monkeypatch: pytest.MonkeyPatch, seconds: float, read_at: list[float]
) -> None:
    """Neither the offer nor the device's word for an end is asked for at or after the deadline."""
    now, asked = [0.0], list[float]()

    def read(*_: Any) -> dict[str, Any]:
        asked.append(now[0])
        return {"state": "sent"}

    def sleep(length: float) -> None:
        now[0] += length

    monkeypatch.setattr(operate, "read", read)
    monkeypatch.setattr(operate, "progress", lambda _: {"step": "waiting"})
    options = Options(clock=lambda: now[0], sleep=sleep, poll=1.0)
    account: Any = None
    assert operate._offer(account, {}, 10.0, options, seconds) == {"step": "waiting"}
    assert (asked, now) == (read_at, [seconds])
    now[0] = 0.0
    asked.clear()
    assert operate._why(account, {}, 10.0, options, seconds) == "unreachable"
    assert (asked, now) == (read_at, [seconds])


def test_a_command_without_a_time_asks_a_last_time_when_its_wait_is_over(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [0.0]

    def sleep(length: float) -> None:
        now[0] += length

    def progress(_: Any) -> dict[str, Any]:
        return {"step": "waiting"} if now[0] < 5.0 else {"step": "failed", "reason": "idle"}

    monkeypatch.setattr(operate, "read", lambda *_: {"state": "sent"})
    monkeypatch.setattr(operate, "progress", progress)
    options = Options(clock=lambda: now[0], sleep=sleep, poll=1.0)
    account: Any = None
    assert operate._offer(account, {}, 5.0, options)["step"] == "failed"
    now[0] = 0.0
    assert operate._why(account, {}, 4.5, options) == "idle"


def test_the_browser_of_a_session_opens_and_closes_without_its_task(
    tool: Tool, hub: HubFake, device: Device, session: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    device.answers = [_opened("stopped"), {"ok": True, "result": {"closed": True, "reason": "browser_closed"}}]
    code, found = tool.run("browser", "open", "--session", session)
    assert (code, found["session_id"], found["session_vm"]) == (0, session, "stopped")  # the browser has its own VM
    code, closed = tool.run("browser", "close", "--session", session)
    assert (code, closed["closed"], closed["reason"], closed["task_closed"]) == (0, True, "browser_closed", False)
    relay(hub).script[devicereq.OPERATE_KIND] = [[({"step": "failed", "code": "no_session"}, True)]]
    code, closed = tool.run("browser", "close", "--session", session)  # it may be a session of another person
    assert (code, closed["reason"], closed["failure"]) == (1, "not_offered", "no_session")
    relay(hub).script[devicereq.OPERATE_KIND] = [[({"step": "failed", "code": "no_session"}, True)]]
    with monkeypatch.context() as patch:
        states = iter(["vm_ready", "vm_ready", "stopped"])  # it ends while the device is asked
        read = session_row

        def row(account: Any, session_id: str) -> Any:
            found = read(account, session_id)
            return {**found, "session": {**found["session"], "state": next(states)}}

        patch.setattr(operate, "session_row", row)
        code, closed = tool.run("browser", "close", "--session", session)
    assert (code, closed["closed"], closed["reason"]) == (0, False, "session_ended")
    relay(hub).script[devicereq.OPERATE_KIND] = [[({"step": "failed", "code": "upstream_unreachable"}, True)]]
    assert tool.run("browser", "close", "--session", session)[1]["failure"] == "upstream_unreachable"
    state_of(hub).rows[session]["state"] = "stopped"
    assert tool.run("browser", "close", "--session", session)[1]["reason"] == "session_ended"
    task = state_of(hub).rows[session]["task_id"]
    assert hub.tasks[task]["task"]["state"] != "closed"


def _refuse_writes(monkeypatch: pytest.MonkeyPatch, status: int, code: str) -> None:
    asked = AgentClient._request

    def request(client: AgentClient, method: str, path: str, body: object | None) -> Any:
        if method != "GET":
            raise refused(code, status, None, None)
        return asked(client, method, path, body)

    monkeypatch.setattr(AgentClient, "_request", request)


@pytest.mark.parametrize(("status", "code"), [(403, "forbidden"), (409, "conflict")])
@pytest.mark.parametrize("name", ["open", "close", "snapshot", "run"])
def test_a_request_the_hub_refuses_is_no_success(
    tool: Tool, device: Device, session: str, monkeypatch: pytest.MonkeyPatch, *, name: str, status: int, code: str
) -> None:
    _refuse_writes(monkeypatch, status, code)
    exit_code, found = act(tool, session, name, stdin='[{"do": "snapshot"}]')
    assert (exit_code, found["ok"], found["hub_error"]) == (1, False, code)
    assert device.steps == []


def test_a_sandbox_the_hub_does_not_close_is_no_success(
    tool: Tool, hub: HubFake, device: Device, sandboxes: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    device.answers = [_opened()]
    session = tool.run("browser", "open")[1]["session_id"]
    _refuse_writes(monkeypatch, 403, "forbidden")
    code, found = tool.run("browser", "close", "--session", session)
    assert (code, found["ok"], found["hub_error"]) == (1, False, "forbidden")
    assert hub.tasks[sandboxes[0]["task_id"]]["task"]["state"] != "closed"


def test_a_sandbox_somebody_gave_work_to_stays(
    tool: Tool, hub: HubFake, device: Device, sandboxes: list[dict[str, Any]]
) -> None:
    device.answers = [_opened(), {"ok": True, "result": {"closed": True, "reason": "browser_closed"}}]
    made = tool.run("browser", "open")[1]
    tool.run("task", "prompt", "--task", made["task_id"], "--text", "Go on")
    closed = tool.run("browser", "close", "--session", made["session_id"])[1]
    assert (closed["closed"], closed["task_closed"]) == (True, False)


@pytest.mark.parametrize("vm", ["stopped", "stopping", "deleted"])
def test_a_sandbox_whose_vm_stands_still_is_replaced_once(
    vm: str, tool: Tool, hub: HubFake, device: Device, sandboxes: list[dict[str, Any]]
) -> None:
    device.answers = [_opened(vm), _opened()]
    code, found = tool.run("browser", "open")
    assert code == 0, found
    first, second = sandboxes
    assert (found["session_id"], found["session_vm"]) == (second["session_id"], "running")
    states = [hub.tasks[made["task_id"]]["task"]["state"] for made in (first, second)]
    assert states[0] == "closed"
    assert states[1] != "closed"
    device.answers = [_opened(vm), _opened(vm)]
    assert tool.run("browser", "open")[1]["session_vm"] == vm  # told, not tried for ever
    assert len(sandboxes) == 4


def test_a_sandbox_that_is_gone_is_replaced_and_another_failure_is_not(
    tool: Tool, hub: HubFake, device: Device, sandboxes: list[dict[str, Any]]
) -> None:
    gone: list[tuple[object, bool]] = [({"step": "failed", "code": "no_session"}, True)]
    relay(hub).script[devicereq.OPERATE_KIND] = [gone, [OFFER]]
    device.answers = [_opened()]
    code, found = tool.run("browser", "open")
    assert (code, found["session_id"]) == (0, sandboxes[1]["session_id"])
    assert hub.tasks[sandboxes[0]["task_id"]]["task"]["state"] == "closed"
    relay(hub).script[devicereq.OPERATE_KIND] = [[OFFER]]
    device.answers = [refusal("unavailable", "No room for a browser VM.")]
    code, found = tool.run("browser", "open")
    assert (code, found["reason"], found["message"]) == (1, "refused", "No room for a browser VM.")
    assert (found["task_id"], found["task_closed"]) == (sandboxes[2]["task_id"], True)
    assert len(sandboxes) == 3


def test_a_sandbox_without_a_device_names_how_far_it_came(
    tool: Tool, hub: HubFake, device: Device, sandboxes: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    placed = tasks.task_create

    def waiting(account: Any, wg: str, text: Any, **named: Any) -> Any:
        found = placed(account, wg, text, **named)
        state_of(hub).rows[found["session_id"]] |= {"device_id": None, "state": "requested"}
        return found

    monkeypatch.setattr(tasks, "task_create", waiting)
    code, found = tool.run("browser", "open", "--wait", "1")
    assert (code, found["reason"], found["session_state"]) == (1, "session_not_started", "requested")
    assert found["task_closed"] is True
    monkeypatch.setattr(operate, "task_close", _refuses)
    found = tool.run("browser", "open", "--wait", "1")[1]
    assert found["task_closed"] is False


@pytest.mark.parametrize(("code", "reason"), [("browser_failed", "session_not_started"), ("hub_unreachable", None)])
def test_a_read_that_ends_with_the_time_leaves_the_last_state(
    monkeypatch: pytest.MonkeyPatch, code: str, reason: str | None
) -> None:
    late = PlatformError(code, **({"reason": "not_offered"} if reason else {}))
    read = MagicMock(side_effect=[{"session": {"state": "requested"}}, late])
    monkeypatch.setattr(operate, "session_row", read)
    account: Any = None
    with pytest.raises(PlatformError) as failed:
        operate._await_session(account, uuid7(), 5.0, Options(sleep=lambda _: None, clock=lambda: 0.0))
    found = failed.value
    assert (found.code, found.fields.get("reason"), read.call_count) == (code, reason, 2)
    assert found.fields.get("session_state") == ("requested" if reason else None)


def _refuses(_account: Any, _task: str, **_named: Any) -> None:
    raise PlatformError("hub_unreachable")


def test_an_opening_the_user_stops_leaves_no_sandbox(
    tool: Tool, hub: HubFake, device: Device, sandboxes: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    def stopped(*_args: Any) -> Any:
        raise KeyboardInterrupt

    monkeypatch.setattr(operate, "_opened", stopped)
    with contextlib.suppress(KeyboardInterrupt):
        tool.run("browser", "open")
    assert hub.tasks[sandboxes[0]["task_id"]]["task"]["state"] == "closed"


def test_a_sandbox_needs_a_workgroup(tool: Tool, device: Device, session: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(operate, "home_wg", lambda _account: None)
    assert tool.run("browser", "open")[1]["error"] == "no_org"


def test_the_options_of_open_exclude_each_other(tool: Tool, device: Device, session: str) -> None:
    for argv in (("--wait", "0"), ("--wait", "901"), ("--session", session, "--wg", uuid7())):
        assert tool.run("browser", "open", *argv)[1]["error"] == "invalid_argument"


# --- the hand-over ---


def _viewed(hub: HubFake, monkeypatch: pytest.MonkeyPatch, opener: Callable[..., str | None]) -> Screen:
    relay(hub).script["vnc.open"] = [[(SCREEN, False)]]
    screen = Screen(hub)
    monkeypatch.setattr(vnc, "websocket_connect", screen.connect)
    monkeypatch.setattr(vnc, "open_viewer", opener)
    return screen


def test_the_user_takes_the_same_browser_and_the_agent_goes_on(
    tool: Tool, hub: HubFake, device: Device, session: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[bytes] = []
    screen = _viewed(hub, monkeypatch, viewer(seen))
    device.answers = [page(url="https://a.test/welcome")]
    code, found = act(tool, session, "handover", "--wait", "5")
    assert code == 0, found
    assert screen.authenticated
    assert (found["handed_over"], found["screen"]) == (True, {"reason": "ended", "local": "peer_closed"})
    assert (found["page_url"], found["human_check"], found["closes_at"]) == ("https://a.test/welcome", None, CLOSES)
    assert device.steps == [{"tool": "browser_snapshot", "arguments": {}}]
    [request] = [row for row in relay(hub).requests.values() if row["kind"] == "vnc.open"]
    assert opened(hub, request["request_id"]) == {"kind": "session", "id": session}
    assert str(SCREEN["password"]) not in repr(found)


def test_a_screen_the_user_never_had_is_said(
    tool: Tool, hub: HubFake, device: Device, session: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        vnc, "take_over", lambda *_args, **_named: {"step": "done", "reason": "closed", "local": "not_opened"}
    )
    device.answers = [page(human_check="page")]
    found = act(tool, session, "handover")[1]
    assert (found["handed_over"], found["human_check"]) == (False, "page")
    assert "handover" in found["human_note"]
    assert act(tool, session, "handover", "--wait", "0")[1]["error"] == "invalid_argument"


def test_the_first_page_and_the_idle_time_are_checked_before_a_sandbox_is_made(
    tool: Tool, device: Device, sandboxes: list[dict[str, Any]]
) -> None:
    for argv in (("--url", "a.test"), ("--idle", "59")):
        assert tool.run("browser", "open", *argv)[1]["reason"] == "step_value"
    assert sandboxes == []


def test_the_browser_of_a_session_names_its_task(tool: Tool, hub: HubFake, device: Device, session: str) -> None:
    task = state_of(hub).rows[session]["task_id"]
    device.answers = [_opened(), _opened(ok=False, error="no")]
    assert tool.run("browser", "open", "--session", session)[1]["task_id"] == task
    assert tool.run("browser", "open", "--session", session)[1]["task_id"] == task
    relay(hub).script[devicereq.OPERATE_KIND] = [[({"step": "failed", "code": "no_session"}, True)]]
    assert tool.run("browser", "open", "--session", session)[1]["task_id"] == task


def test_a_prompt_that_arrives_while_the_sandbox_closes_keeps_its_task(
    tool: Tool, hub: HubFake, device: Device, sandboxes: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    device.answers = [_opened(), {"ok": True, "result": {"closed": True, "reason": "browser_closed"}}]
    made = tool.run("browser", "open")[1]
    judge = operate._made_here

    def judged(account: Any, task: str, wg: str) -> bool:
        found = judge(account, task, wg)
        tasks.task_prompt(account, task, "Go on")
        return found

    monkeypatch.setattr(operate, "_made_here", judged)
    code, closed = tool.run("browser", "close", "--session", made["session_id"])
    assert (code, closed["closed"], closed["task_closed"]) == (0, True, False), closed
    assert hub.tasks[made["task_id"]]["task"]["state"] != "closed"


def test_another_persons_sandbox_is_left_to_its_device(
    tool: Tool, hub: HubFake, device: Device, sandboxes: list[dict[str, Any]]
) -> None:
    device.answers = [_opened()]
    made = tool.run("browser", "open")[1]
    hub.tasks[made["task_id"]]["task"]["owner_id"] = uuid7()
    relay(hub).script[devicereq.OPERATE_KIND] = [[({"step": "failed", "code": "no_session"}, True)]]
    code, found = tool.run("browser", "close", "--session", made["session_id"])
    assert (code, found["reason"], found["failure"]) == (1, "not_offered", "no_session")
    assert hub.tasks[made["task_id"]]["task"]["state"] != "closed"


def test_a_window_of_the_same_title_is_no_sandbox(
    tool: Tool, hub: HubFake, device: Device, sandboxes: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    for title in ("Browser of an agent", operate._title(uuid7())):
        device.answers = [_opened(), {"ok": True, "result": {"closed": True, "reason": "browser_closed"}}]
        with monkeypatch.context() as patch:
            patch.setattr(operate, "_title", lambda _task, title=title: title)
            made = tool.run("browser", "open")[1]
        code, closed = tool.run("browser", "close", "--session", made["session_id"])
        assert (code, closed["task_closed"]) == (0, False), closed
        assert hub.tasks[made["task_id"]]["task"]["state"] != "closed"


def test_the_time_to_open_bounds_the_offer_the_other_end_and_the_step(
    tool: Tool, hub: HubFake, device: Device, session: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [0.0]
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    options = Options(connect=device.connect, poll=1.0, answer=5.0, sleep=sleep, clock=lambda: now[0])
    monkeypatch.setattr(operate, "OPTIONS", options)
    relay(hub).script[devicereq.OPERATE_KIND] = []
    assert tool.run("browser", "open", "--session", session, "--wait", "3")[1]["failure"] == "timeout"
    assert sum(slept) <= 4
    offered(hub)
    offer = operate._offer

    def late(*args: Any) -> Any:
        found = offer(*args)
        now[0] += 60
        return found

    monkeypatch.setattr(operate, "_offer", late)
    found = tool.run("browser", "open", "--session", session, "--wait", "3")[1]
    assert (found["reason"], found["may_have_run"]) == ("conversation_ended", False)
    assert device.steps == []


def test_no_further_try_of_the_tunnel_starts_after_a_slow_renewal(
    tool: Tool, device: Device, session: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Signing the second try takes the time that is left, without a pause the clock of the loop could end."""
    now, signed, upgrade = [0.0], list[str](), AgentClient.upgrade

    def slow(client: AgentClient, path: str) -> Any:
        signed.append(path)
        now[0] += 60.0 if len(signed) > 1 else 0.0
        return upgrade(client, path)

    monkeypatch.setattr(AgentClient, "upgrade", slow)
    monkeypatch.setattr(operate, "OPTIONS", Options(connect=device.connect, poll=0.01, clock=lambda: now[0]))
    device.refusals = [HandshakeFailed(403), HandshakeFailed(403)]
    found = tool.run("browser", "open", "--session", session, "--wait", "30")[1]
    assert (found["reason"], found["may_have_run"]) == ("conversation_ended", False)
    assert (len(signed), len(device.refusals)) == (2, 1)
    assert device.steps == []


def test_no_connection_of_the_tunnel_starts_after_a_slow_preparation(
    tool: Tool, device: Device, session: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The TLS context is made in one piece, which the clock of the loop cannot end."""
    now = [0.0]

    def slow() -> None:
        now[0] += 60.0

    device.prepare, device.refusals = slow, [HandshakeFailed(403)]
    monkeypatch.setattr(operate, "OPTIONS", Options(connect=device.connect, poll=0.01, clock=lambda: now[0]))
    found = tool.run("browser", "open", "--session", session, "--wait", "30")[1]
    assert (found["reason"], found["may_have_run"]) == ("conversation_ended", False)
    assert len(device.refusals) == 1  # the connection never started
    assert device.steps == []


def test_the_time_to_open_bounds_the_further_tries_and_the_question_why(
    tool: Tool, device: Device, session: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hubend, "PAUSES", (30.0,))
    monkeypatch.setattr(operate, "REASON_SECONDS", 30.0)
    device.refusals, device.reason = [HandshakeFailed(403), HandshakeFailed(403)], None
    began = time.monotonic()
    found = tool.run("browser", "open", "--session", session, "--wait", "1")[1]
    assert time.monotonic() - began < 15
    assert (found["reason"], found["failure"], found["may_have_run"]) == ("conversation_ended", "unreachable", False)
    assert len(device.refusals) == 1  # no second try
    assert device.steps == []
