"""U-RUN-operate: `browser.operate` (ADR-5285; docs/platform/spec/13-work-vm.md section 13) with the store, the browser
double and the hub's real relay in memory: a person's tool opens, operates and closes the browser of its session through
the encrypted tunnel; the steps run with the checks and records of a session's call; the files of a step travel over the
tunnel only; a vault secret arrives sealed and is in no record; every refusal and every end names its cause."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.ids import uuid7
from agent_runner.errors import RunnerError
from agent_runner.sessions import moving, records
from agent_runner.store.migrate import migrate
from agent_runner.vnc.messages import MESSAGE_MAX, Channel, ChannelEnded
from agent_runner.vnc.tunnel import CLIENT, DEVICE, SocketClosed, Tunnel, TunnelBroken, new_key
from agent_runner.workvm import browser, requests
from agent_runner.workvm.browser import Browsers
from agent_runner.workvm.jobs import ShellResult
from agent_runner.workvm.manager import CallFailed, WorkVms
from agent_runner.workvm.requests import OperateOptions, StepInvalid, browser_operate, parse_step
from tests.platform.runner.vnc.kit import FakeFlow, Wire

from .kit import OWNER, PAGE_URL, SESSION, START, TASK, World, browser_answer, pack_tar, session
from .test_browser import conforms, events, make

SEALED = "A" * 128
UPLOAD = {"tool": "browser_upload", "arguments": {"target": "e1", "paths": ["a"]}}
SHOT = {"path": "/var/lib/workvm-browser/screenshots/1-ab.png", "name": "1-ab.png", "bytes": 4}


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path) -> Iterator[World]:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)
    yield created
    for _identity, kind, body in created.events:  # every record follows the contracts
        conforms(f"events/{kind}.json", body)


@dataclass
class Flow(FakeFlow):
    """The view of a `browser.operate` flow the handler uses."""

    slept: list[float] = field(default_factory=list)

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        await asyncio.sleep(0)


class Tool:
    """The person's end of the conversation."""

    def __init__(self, channel: Channel) -> None:
        self.channel = channel
        self.files: list[bytes] = []

    async def ask(self, tool: str, arguments: dict[str, Any] | None = None, *files: tuple[str, bytes]) -> Any:
        message: dict[str, Any] = {"tool": tool, "arguments": arguments or {}}
        if files:
            message["files"] = [{"name": name, "bytes": len(data)} for name, data in files]
        await self.channel.send(message)
        for _name, data in files:
            await self.channel.write(data)
        return await self.answer()

    async def answer(self) -> Any:
        answer = await self.channel.receive()
        if "file" in answer:
            self.files.append(b"".join([piece async for piece in self.channel.read(answer["file"]["bytes"])]))
        return answer


Talk = Callable[[Tool], Awaitable[Any]]


def a_flow(**changes: Any) -> Flow:
    return Flow({"session": SESSION}, **{"requester": OWNER, "user": OWNER, **changes})


async def served(
    monkeypatch: pytest.MonkeyPatch,
    vms: WorkVms,
    talk: Talk | None,
    *,
    flow: Flow | None = None,
    browsers: Browsers | None = None,
    local: Any = None,
    wire: Wire | None = None,
    **limits: Any,
) -> tuple[Flow, Any]:
    """Run the handler for the session while `talk` holds the person's end; the flow and what `talk` returned."""
    wire = wire or Wire()
    flow, found = flow or a_flow(), session() if local is None else local
    flow.context.pool = vms.deps.db
    flow.context.operate_options = OperateOptions(
        **{"connect": wire.connector(DEVICE), "session_wait": 1.0, "pauses": (), **limits}
    )

    async def get(_conn: Any, session_id: str) -> Any:
        return (found() if callable(found) else found) if session_id == SESSION else None

    monkeypatch.setattr(records, "get", get)
    monkeypatch.setattr(requests, "browsers_for", lambda _context: browsers or make(vms))
    handler = asyncio.ensure_future(browser_operate(flow))  # type: ignore[arg-type]
    while not flow.responses and not handler.done():
        await asyncio.sleep(0.01)
    offer = flow.responses[0][0]
    result = None
    if talk is not None and offer["step"] == "operate":
        async with wire.connector(CLIENT)(f"ws://hub.test/v1/vnc/{flow.id}", {}) as socket:
            assert await socket.recv() == '{"type":"paired"}'
            result = await talk(Tool(Channel(socket, Tunnel(b64u_decode(offer["key"], 32), flow.id, CLIENT))))
            await handler
    await handler
    return flow, result


def final(flow: Flow) -> dict[str, Any]:
    body, done = flow.responses[-1]
    assert done
    return body


def test_a_person_opens_operates_and_closes_the_browser_of_a_session(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.browser.script = [
        browser_answer(human_check="page"),
        browser_answer(human_check="widget"),
        browser_answer(ok=False, error="no"),
    ]

    async def talk(tool: Tool) -> list[Any]:
        found = [await tool.ask("browser_snapshot")]  # no browser is opened by an action
        found.append(await tool.ask("open", {"url": "https://a.test/", "idle_seconds": 120}))
        found.append(await tool.ask("browser_click", {"target": "e1"}))
        found.append(await tool.ask("browser_press", {"key": "Enter"}))
        found.append(await tool.ask("close"))
        found.append(await tool.ask("close"))
        await tool.channel.end()
        return found

    async def body(vms: WorkVms) -> tuple[Flow, Any]:
        return await served(monkeypatch, vms, talk)

    flow, (none, opened, clicked, failed, closed, again) = world.run(body)
    assert none == {"ok": False, "error": {"code": "not_found", "message": browser.NO_BROWSER}}
    assert (opened["ok"], opened["result"]["created"], opened["result"]["url"]) == (True, True, PAGE_URL)
    closes = (START + timedelta(seconds=120)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    assert (opened["result"]["idle_seconds"], opened["result"]["closes_at"]) == (120, closes)
    first = opened["result"]  # the page is told like that of an action
    assert (first["ok"], first["human_check"], first["snapshot"]) == (True, "page", clicked["result"]["snapshot"])
    result = clicked["result"]
    assert (result["ok"], result["human_check"], result["idle_seconds"], result["closes_at"]) == (
        True,
        "widget",
        120,
        closes,
    )
    assert (failed["ok"], failed["result"]["ok"], failed["result"]["error"]) == (True, False, "no")
    assert closed["result"]["reason"] == "browser_closed"
    assert again["result"]["closed"] is False
    assert final(flow) == {"step": "done", "reason": "closed"}
    # the same records as a session's own calls, and nothing of a page in the log or in a stored response
    assert [(found["tool"], found["ok"]) for found in events(world, "browser.action")] == [
        ("browser_navigate", True),
        ("browser_click", True),
        ("browser_press", False),
    ]
    assert [found["state"] for found in events(world, "browser.state")] == ["starting", "open", "closed"]
    assert all(found["implicit"] for found in events(world, "browser.state"))
    assert "a.test" not in flow.log() + repr(flow.responses)
    assert "runner.operate offered" in flow.log()
    assert "runner.operate closed reason=closed" in flow.log()


def test_an_action_of_a_persons_tool_counts_for_a_move_and_a_moving_task_takes_none(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    flow = a_flow()
    moves = moving.moves_of(flow.context)

    async def talk(tool: Tool) -> list[Any]:
        await tool.ask("open")
        await tool.ask("browser_press", {"key": "Enter"})
        found: list[Any] = [moves.effects_of(TASK), moves.calls_ended(TASK)]
        moves.gated.add(TASK)
        found.append(await tool.ask("browser_press", {"key": "Enter"}))
        moves.gated.discard(TASK)
        await tool.channel.end()
        return found

    async def body(vms: WorkVms) -> tuple[Flow, Any]:
        return await served(monkeypatch, vms, talk, flow=flow)

    _flow, (effects, ended, refused) = world.run(body)
    assert (effects, ended) == (2, 2)  # the page of the opened browser and the key
    assert refused["error"] == {"code": "unavailable", "message": moving.MOVING}


def test_files_travel_over_the_tunnel_only(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    large = b"\x89PNG" + bytes(300_000)
    world.browser.script = [
        browser_answer(),  # the page of the opened browser
        browser_answer(),
        browser_answer(file=SHOT),
        browser_answer(file={**SHOT, "path": "/var/lib/workvm-browser/downloads/1/r.pdf", "name": "r.pdf"}),
        browser_answer(file=SHOT),
    ]

    async def talk(tool: Tool) -> list[Any]:
        await tool.ask("open")
        found = [
            await tool.ask(
                "browser_upload",
                {"target": "e1", "paths": ["a.txt", "b.txt"]},
                ("a.txt", b"A" * 200_000),
                ("b.txt", b""),
            )
        ]
        found.append(await tool.ask("browser_screenshot"))
        world.packfile = pack_tar({browser.HANDED: large})
        found.append(await tool.ask("browser_download", {"target": "e2"}))
        world.packfile = pack_tar({"other": b"x"})  # a helper that hands over another file than it named
        found.append(await tool.ask("browser_screenshot"))
        await tool.channel.end()
        return [found, tool.files]

    async def body(vms: WorkVms) -> tuple[Flow, Any]:
        return await served(monkeypatch, vms, talk)

    _flow, ((uploaded, shot, download, odd), files) = world.run(body)
    assert uploaded["result"]["ok"] is True
    [(destination, sent)] = world.browser.uploads
    assert sent == {"0/a.txt": b"A" * 200_000, "1/b.txt": b""}
    request = world.browser.requests[1][1]
    assert request["arguments"]["files"] == [f"{destination}/0/a.txt", f"{destination}/1/b.txt"]
    assert "paths" not in request["arguments"]
    assert shot["file"] == {"name": "1-ab.png", "bytes": 4}
    assert download["file"] == {"name": "r.pdf", "bytes": len(large)}
    assert files == [b"\x89PNG", large]
    assert (odd["ok"], odd["result"]["ok"], "file" in odd) == (True, False, False)
    assert world.imports == []  # nothing reached the session's workspace
    assert world.packed_as == [browser.HANDED] * 3  # the name of a file is in no command line


def test_a_first_page_that_does_not_load_is_told_with_its_cause(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.browser.script = [browser_answer(ok=False, error="net::ERR_NAME_NOT_RESOLVED")]

    async def talk(tool: Tool) -> Any:
        found = await tool.ask("open", {"url": "https://nowhere.test/"})
        await tool.channel.end()
        return found["result"]

    async def body(vms: WorkVms) -> tuple[Flow, Any]:
        return await served(monkeypatch, vms, talk)

    _flow, found = world.run(body)
    assert (found["ok"], found["error"], found["state"]) == (False, "net::ERR_NAME_NOT_RESOLVED", "open")


def test_the_files_of_a_step_may_take_longer_than_the_idle_time(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The time without a byte ends the conversation, not the time of the whole transfer."""

    async def main() -> bytes:
        client, device, pipe = ends()
        step = parse_step({**UPLOAD, "files": [{"name": "a", "bytes": 4}]})

        async def slowly() -> None:
            for piece in (b"1", b"2", b"3", b"4"):
                await asyncio.sleep(0.06)
                await client.write(piece)

        receive = pipe.recv

        async def waiting() -> bytes:
            while not pipe.records:
                await asyncio.sleep(0.005)
            return await receive()

        monkeypatch.setattr(pipe, "recv", waiting)
        sending = asyncio.ensure_future(slowly())
        [path] = await requests._take_files(device, step, tmp_path, 0.2)
        await sending
        taken = path.read_bytes()
        with pytest.raises(TimeoutError):
            await requests._take_files(device, step, tmp_path, 0.02)
        return taken

    assert asyncio.run(main()) == b"1234"


def test_an_upload_the_vm_does_not_take_is_a_failed_action(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.browser.upload_result = ShellResult(1, b"", False)

    async def talk(tool: Tool) -> Any:
        await tool.ask("open")
        found = await tool.ask("browser_upload", {"target": "e1", "paths": ["a"]}, ("a", b"x"))
        await tool.channel.end()
        return found

    async def body(vms: WorkVms) -> tuple[Flow, Any]:
        return await served(monkeypatch, vms, talk)

    _flow, found = world.run(body)
    assert found["result"]["error"] == "The files could not be copied into the browser VM."


def test_a_vault_secret_is_handed_on_sealed_and_recorded_as_a_mask(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    public = "B" * 43
    world.browser.script = [
        browser_answer(),  # the page of the opened browser
        browser_answer(result=public),
        browser_answer(masked=True),
        browser_answer(ok=False, error='Unknown tool "browser_key".'),
        browser_answer(ok=False, error="timeout"),
        browser_answer(result=None),
    ]

    async def talk(tool: Tool) -> list[Any]:
        found = [await tool.ask("key")]  # no browser
        await tool.ask("open")
        found.append(await tool.ask("key"))
        found.append(await tool.ask("browser_type", {"target": "#pw", "secret": SEALED}))
        found += [await tool.ask("key") for _ in range(3)]
        await tool.channel.end()
        return found

    async def body(vms: WorkVms) -> tuple[Flow, Any]:
        return await served(monkeypatch, vms, talk)

    flow, (none, key, typed, outdated, slow, empty) = world.run(body)
    assert none["error"]["code"] == "not_found"
    assert key == {"ok": True, "result": {"key": public}}
    assert typed["result"]["ok"] is True
    assert [failed["error"]["message"] for failed in (outdated, slow, empty)] == [
        browser.NO_SECRETS,
        "timeout",
        browser.FAILED_ERROR,
    ]
    assert world.browser.requests[2][1]["arguments"] == {"target": "#pw", "secret": SEALED}
    [_opened, action] = events(world, "browser.action")  # asking for the key is no action of the page
    assert (action["action"], action["target"], action["text"]) == ("type", "#pw", browser.MASK)
    assert SEALED not in repr(world.events) + flow.log() + repr(world.logs)


def test_the_key_and_the_actions_wait_for_a_lost_browser_to_come_back(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def talk(tool: Tool) -> list[Any]:
        opened = await tool.ask("open")
        world.dead.add(opened["result"]["workvm_id"])
        lost = await tool.ask("browser_press", {"key": "Enter"})
        world.fail.add("clone")
        found = [lost, await tool.ask("key"), await tool.ask("browser_snapshot"), await tool.ask("open")]
        world.fail.clear()
        found.append(await tool.ask("browser_snapshot"))
        world.dead.add(events(world, "browser.state")[-1]["workvm_id"])
        await tool.ask("browser_press", {"key": "Enter"})
        found.append(await tool.ask("key"))  # started again for the key: its page is gone
        await tool.channel.end()
        return found

    async def body(vms: WorkVms) -> tuple[Flow, Any]:
        return await served(monkeypatch, vms, talk)

    _flow, (lost, key, snapshot, opened, back, renewed) = world.run(body)
    assert renewed["error"] == {"code": "unavailable", "message": browser.RESTARTED_ERROR}
    assert lost["result"]["error"] == browser.LOST_ERROR
    for failed in (key, snapshot):
        assert failed["error"]["code"] == "unavailable"
        assert failed["error"]["message"].startswith("The browser VM could not be started again: ")
    assert opened["ok"] is False  # the cause of an opening that failed
    assert opened["error"]["message"]
    assert back["result"]["error"] == browser.RESTARTED_ERROR
    assert browser.RESTART_NOTICE in back["result"]["notice"]


def test_a_failure_of_the_runner_names_its_code(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    class Broken:
        def __init__(self, vms: WorkVms, error: Exception) -> None:
            self.workvms = vms
            self.error = error
            self.receiving = Browsers(vms).receiving

        async def close_for(self, _session: Any) -> Any:
            raise self.error

    async def talk(tool: Tool) -> Any:
        found = await tool.ask("close")
        await tool.channel.end()
        return found

    async def body(vms: WorkVms) -> list[Any]:
        found = []
        for error in (RunnerError("lima_failed"), CallFailed("unavailable", "why")):
            broken: Any = Broken(vms, error)
            found.append((await served(monkeypatch, vms, talk, browsers=broken))[1]["error"])
        return found

    assert world.run(body) == [
        {"code": "lima_failed", "message": "lima_failed"},
        {"code": "unavailable", "message": "why"},
    ]


@pytest.mark.parametrize("body", [{}, {"session": "nope"}, {"session": SESSION, "x": 1}, {"session": 7}])
def test_a_malformed_request_is_refused(body: dict[str, Any]) -> None:
    flow = Flow(body)
    asyncio.run(browser_operate(flow))  # type: ignore[arg-type]
    assert flow.responses == [({"step": "failed", "code": "upstream_error"}, True)]
    assert requests.options(flow.context) == OperateOptions()


def test_only_the_owner_of_a_running_session_operates_its_browser(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The right of the screen of the same browser: the owner and the owner's agent alike, nobody else."""

    async def leave(tool: Tool) -> None:
        await tool.channel.end()

    async def body(vms: WorkVms) -> list[Any]:
        found: list[Any] = []
        ended = SimpleNamespace(**{**vars(session()), "state": "stopped"})
        for flow, local in (
            (a_flow(user="somebody-else", requester="somebody-else"), None),
            (a_flow(), ended),
            (a_flow(requester="the-owners-agent"), None),
        ):
            served_flow, _ = await served(monkeypatch, vms, leave, flow=flow, local=local)
            found.append((served_flow.responses[0][0]["step"], final(served_flow), served_flow.log()))
        flow = a_flow()
        flow.context.pool = vms.deps.db
        monkeypatch.setattr(requests, "browsers_for", lambda _context: None)  # a device without work VMs
        await browser_operate(flow)  # type: ignore[arg-type]
        found.append(final(flow))
        return found

    other, ended, agent, without = world.run(body)
    assert other[:2] == ended[:2] == ("failed", {"step": "failed", "code": "no_session"})
    assert agent[:2] == ("operate", {"step": "done", "reason": "closed"})
    assert "by=agent" in agent[2]
    assert without == {"step": "failed", "code": "no_session"}


def test_a_session_placed_here_a_moment_ago_is_awaited(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[int] = []

    def arrives() -> Any:
        asked.append(1)
        return session() if len(asked) > 2 else None

    async def leave(tool: Tool) -> None:
        await tool.channel.end()

    async def body(vms: WorkVms) -> tuple[Flow, Any]:
        return await served(monkeypatch, vms, leave, local=arrives)

    flow, _ = world.run(body)
    assert flow.slept == [requests.POLL_SECONDS] * 2
    assert final(flow)["reason"] == "closed"


def test_a_session_that_ends_between_two_steps_ends_the_conversation(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    here = [session()]

    async def talk(tool: Tool) -> Any:
        await tool.ask("open")
        here[0] = None  # type: ignore[call-overload]
        return await tool.ask("browser_snapshot")

    async def body(vms: WorkVms) -> tuple[Flow, Any]:
        return await served(monkeypatch, vms, talk, local=lambda: here[0])

    flow, answer = world.run(body)
    assert answer["error"] == {"code": "not_found", "message": requests.ENDED}
    assert final(flow)["reason"] == "closed"


def test_a_step_outside_its_form_ends_the_conversation(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    async def talk(tool: Tool) -> Any:
        return await tool.ask("browser_click", {"target": 7})

    async def body(vms: WorkVms) -> tuple[Flow, Any]:
        return await served(monkeypatch, vms, talk)

    flow, answer = world.run(body)
    assert answer["error"] == {"code": "params_invalid", "message": requests.INVALID}
    assert final(flow)["reason"] == "closed"


@pytest.mark.parametrize(
    "message",
    [
        {},
        {"tool": "browser_snapshot"},
        {"tool": "browser_snapshot", "arguments": {}, "more": 1},
        {"tool": "browser_key", "arguments": {}},
        {"tool": "workvm_exec", "arguments": {"command": "id"}},
        {"tool": 7, "arguments": {}},
        {"tool": "browser_snapshot", "arguments": []},
        {"tool": "browser_press", "arguments": {"key": "a\0"}},
        {"tool": "browser_type", "arguments": {"target": "e1"}},
        {"tool": "browser_type", "arguments": {"target": "e1", "text": "a", "secret": SEALED}},
        {"tool": "browser_type", "arguments": {"target": "e1", "secret": "short"}},
        {"tool": "open", "arguments": {"idle_seconds": 59}},
        {"tool": "open", "arguments": {"idle_seconds": True}},
        {"tool": "open", "arguments": {"url": "file:///etc/passwd"}},
        {"tool": "browser_snapshot", "arguments": {}, "files": {}},
        {"tool": "browser_snapshot", "arguments": {}, "files": [{"name": "a", "bytes": 1}]},
        {"tool": "browser_upload", "arguments": {"target": "e1", "paths": ["a"]}},
        {**UPLOAD, "files": [{"name": "a"}]},
        {**UPLOAD, "files": [{"name": "b", "bytes": 1}]},
        {**UPLOAD, "files": [{"name": "a", "bytes": -1}]},
        {**UPLOAD, "files": [{"name": "a", "bytes": "1"}]},
    ],
)
def test_the_form_of_a_step_is_checked(message: dict[str, Any]) -> None:
    with pytest.raises(StepInvalid) as invalid:
        parse_step(message)
    assert invalid.value.message == requests.INVALID


def test_the_files_of_a_step_are_bounded_before_they_come() -> None:
    files = [{"name": "a", "bytes": browser.UPLOAD_BYTES + 1}]
    with pytest.raises(StepInvalid) as large:
        parse_step({"tool": "browser_upload", "arguments": {"target": "e1", "paths": ["a"]}, "files": files})
    assert large.value.message == requests.TOO_LARGE
    step = parse_step({"tool": "open", "arguments": {"url": "https://a.test/", "idle_seconds": 60}})
    assert (step.tool, step.sizes) == ("open", [])


def _lost(reply: Any) -> Any:
    """A device's connection whose socket answers `reply` (an exception is raised)."""

    @contextlib.asynccontextmanager
    async def opened(url: str, headers: Mapping[str, str]) -> AsyncIterator[Any]:
        if isinstance(reply, OSError):
            raise reply

        class Socket:
            async def recv(self) -> Any:
                if reply is None:
                    await asyncio.sleep(3600)
                if isinstance(reply, Exception):
                    raise reply
                return reply

        yield Socket()

    return opened


def test_every_end_of_a_conversation_names_its_reason(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    async def silent(tool: Tool) -> None:
        with pytest.raises(SocketClosed):
            await tool.channel.receive()

    async def garbage(tool: Tool) -> None:
        await tool.channel.socket.send(b"no record of this tunnel")

    async def body(vms: WorkVms) -> list[str]:
        found = []
        for talk, flow, limits in (
            (silent, a_flow(), {"idle": 0.05}),
            (silent, a_flow(seconds=5.3), {}),
            (garbage, a_flow(), {}),
            (None, a_flow(), {"connect": _lost(None), "pair_wait": 0.05}),
            (None, a_flow(), {"connect": _lost(SocketClosed())}),
            (None, a_flow(), {"connect": _lost('{"type":"other"}')}),
            (None, a_flow(), {"connect": _lost(OSError("down"))}),
        ):
            await served(monkeypatch, vms, talk, flow=flow, **limits)
            found.append(final(flow)["reason"])
        return found

    assert world.run(body) == ["idle", "timeout", "broken", "unpaired", "closed", "closed", "unreachable"]


def test_the_device_joins_the_tunnel_at_a_later_try(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A hub that did not take the first upgrade does not end the request: the device signs and asks again."""
    flow, refused = a_flow(), [OSError("down"), TimeoutError()]

    async def body(vms: WorkVms) -> Any:
        wire = Wire()

        @contextlib.asynccontextmanager
        async def later(url: str, headers: Mapping[str, str]) -> AsyncIterator[Any]:
            if refused:
                raise refused.pop(0)
            async with wire.connector(DEVICE)(url, headers) as socket:
                yield socket

        async def leave(tool: Tool) -> None:
            await tool.channel.end()

        return await served(monkeypatch, vms, leave, flow=flow, wire=wire, connect=later, pauses=(0.0, 0.0))

    world.run(body)
    assert final(flow) == {"step": "done", "reason": "closed"}
    assert refused == []
    assert flow.log().count("runner.vnc join_failed") == 2


def test_an_opened_browser_names_the_state_of_the_sessions_own_vm(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The browser has a VM of its own; the caller sees at once when the session's VM stands still."""

    async def talk(tool: Tool) -> Any:
        found = await tool.ask("open")
        await tool.channel.end()
        return found["result"]["session_vm"]

    async def body(vms: WorkVms) -> list[Any]:
        found = [(await served(monkeypatch, vms, talk))[1]]
        async with vms.deps.db.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.vm (id, lima_name, golden_version, state, control_token_hash, cpus, memory_mib)"
                " VALUES ('vm-0000000a', 'vm-0000000a', 'g', 'stopped', 'h', 1, 2048)"
            )
            await conn.execute(
                "INSERT INTO runner.session (id, task_id, org_id, wg_id, vm_id, state)"
                " VALUES (%s, %s, %s, %s, 'vm-0000000a', 'working')",
                (SESSION, TASK, uuid7(), uuid7()),
            )
        found.append((await served(monkeypatch, vms, talk))[1])
        return found

    assert world.run(body) == [None, "stopped"]


# -- the messages of a conversation (`agent_runner.vnc.messages`) ------------------------------------------------------


class Pipe:
    """One direction of a tunnel in memory."""

    def __init__(self) -> None:
        self.records: list[bytes] = []

    async def send(self, record: bytes) -> None:
        self.records.append(record)

    async def recv(self) -> bytes:
        return self.records.pop(0)


def ends() -> tuple[Channel, Channel, Pipe]:
    key, pipe = new_key(), Pipe()
    request = "01930060-0000-7000-8000-000000000201"
    return Channel(pipe, Tunnel(key, request, CLIENT)), Channel(pipe, Tunnel(key, request, DEVICE)), pipe


def test_a_message_and_its_bytes_arrive_unchanged_whatever_the_records() -> None:
    async def main() -> None:
        client, device, pipe = ends()
        data = bytes(range(256)) * 1000
        await client.send({"text": "ä\ud800", "n": 1})
        await client.write(data)
        await client.send({"n": 2})
        await client.end()
        assert len(pipe.records) > 3
        assert await device.receive() == {"text": "ä?", "n": 1}
        assert b"".join([piece async for piece in device.read(len(data))]) == data
        assert await device.receive() == {"n": 2}
        with pytest.raises(ChannelEnded):
            await device.receive()

    asyncio.run(main())


def test_a_record_may_carry_a_message_and_its_bytes() -> None:
    async def main() -> None:
        key, pipe = new_key(), Pipe()
        request = "01930060-0000-7000-8000-000000000201"
        sealing, device = Tunnel(key, request, CLIENT), Channel(pipe, Tunnel(key, request, DEVICE))
        pipe.records = [sealing.seal(b'\0\0\0\7{"a":1}AB'), sealing.seal(b"C")]
        assert await device.receive() == {"a": 1}
        assert b"".join([piece async for piece in device.read(3)]) == b"ABC"

    asyncio.run(main())


@pytest.mark.parametrize("body", [b"no json", b"[1]", b"[" * 100_000])
def test_a_message_that_is_no_object_breaks_the_conversation(body: bytes) -> None:
    async def main() -> None:
        client, device, _pipe = ends()
        await client.write(len(body).to_bytes(4, "big") + body)
        with pytest.raises(TunnelBroken):
            await device.receive()

    asyncio.run(main())


def test_a_message_is_bounded_on_both_ends() -> None:
    async def main() -> None:
        client, device, _pipe = ends()
        with pytest.raises(ValueError, match="too large"):
            await client.send({"x": "a" * MESSAGE_MAX})
        await client.write((MESSAGE_MAX + 1).to_bytes(4, "big"))
        with pytest.raises(TunnelBroken):
            await device.receive()

    asyncio.run(main())


def test_the_browser_stays_open_until_the_files_of_a_step_came_and_it_ran(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    passes: list[list[str]] = []
    run = requests.perform

    async def body(vms: WorkVms) -> tuple[Flow, Any]:
        browsers = make(vms)

        async def late(*args: Any) -> dict[str, Any]:
            """The idle pass comes after the last byte and before the step renews the idle time."""
            if args[3].tool == UPLOAD["tool"]:
                passes.append(await browsers.idle_pass())
            return await run(*args)

        monkeypatch.setattr(requests, "perform", late)

        async def talk(tool: Tool) -> Any:
            await tool.ask("open", {"idle_seconds": 60})
            await tool.channel.send({**UPLOAD, "files": [{"name": "a", "bytes": 2}]})
            await tool.channel.write(b"1")
            while not browsers.arriving:
                await asyncio.sleep(0.01)
            world.now += timedelta(seconds=61)
            passes.append(await browsers.idle_pass())
            await tool.channel.write(b"2")
            found = await tool.answer()
            world.now += timedelta(seconds=61)
            passes.append(await browsers.idle_pass())
            await tool.channel.end()
            return found

        return await served(monkeypatch, vms, talk, browsers=browsers)

    _flow, found = world.run(body)
    assert found["result"]["ok"] is True
    assert passes[:2] == [[], []]
    assert [len(ended) for ended in passes[2:]] == [1]
