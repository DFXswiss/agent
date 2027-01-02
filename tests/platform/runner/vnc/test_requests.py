"""U-RUN-vnc (handler): `vnc.open` (ADR-106) with the VNC double behind the screen and the hub's real relay in
memory - the owner's agent is served like the owner, a malformed body, no screen and a server that does not start
fail, and the connection ends with every reason the final response names: `ended`, `idle`, `closed`, `unpaired`,
`timeout`, `broken`, `unreachable`; the VNC server is stopped on every path and the password never reaches the log."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Mapping, Sequence
from types import SimpleNamespace
from typing import Any

import pytest
from websockets.exceptions import ConnectionClosed

from agent_runner.crypto.encoding import b64u_decode
from agent_runner.login.container import DockerError, login_screen
from agent_runner.mac.screen import MacScreen
from agent_runner.requests.service import EXPIRY_S, RequestClosed
from agent_runner.vnc import requests as vnc_requests
from agent_runner.vnc.requests import VncOptions, WsSocket, target, vnc_open
from agent_runner.vnc.screens import screens_for
from agent_runner.vnc.tunnel import CLIENT, SocketClosed, Tunnel
from agent_runner.workvm.jobs import ShellResult

from .double import DoubleScreen, VncServer, view_and_click
from .kit import FakeFlow, Wire

LOGIN = "01930060-0000-7000-8000-000000000301"
SESSION = "01930060-0000-7000-8000-000000000302"
BROWSER = "br-0123456789ab"


def run(main: Callable[[], Coroutine[Any, Any, None]]) -> None:
    asyncio.run(main())


def opts(wire: Wire | None = None, **values: Any) -> VncOptions:
    connect = (wire or Wire()).connector("device")
    return VncOptions(**{"idle": 5.0, "pair_wait": 5.0, "check": 0.05, "connect": connect, **values})


def final(flow: FakeFlow) -> dict[str, Any]:
    body, done = flow.responses[-1]
    assert done
    return body


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"kind": "login"},
        {"kind": "desktop", "id": LOGIN},
        {"kind": "login", "id": "nope"},
        {"kind": "login", "id": LOGIN, "x": 1},
        {"kind": "login", "id": LOGIN, "browser_id": BROWSER},  # only a session has a browser
        {"kind": "session", "id": SESSION, "browser_id": None},
        {"kind": "session", "id": SESSION, "browser_id": "br-1"},
        {"kind": "session", "browser_id": BROWSER},
    ],
)
def test_a_malformed_body_is_upstream_error(body: dict[str, Any]) -> None:
    flow = FakeFlow(body)
    run(lambda: vnc_open(flow))  # type: ignore[arg-type]
    assert flow.responses == [({"step": "failed", "code": "upstream_error"}, True)]
    assert target({"kind": "session", "id": SESSION}) == ("session", SESSION, None)
    assert target({"kind": "session", "id": SESSION, "browser_id": BROWSER}) == ("session", SESSION, BROWSER)


def test_the_owners_agent_gets_the_owners_screen_and_no_other() -> None:
    """ADR-106 section 3b: the request acts for the agent's user (`user`), whose login offers the screen; the screen of
    another user stays `no_screen` for the agent, and the log names who asked."""
    flow = FakeFlow({"kind": "login", "id": LOGIN}, requester="alice-agent")
    flow.context.vnc_options = opts()
    assert _reason(flow, VncServer()) == "ended"
    assert flow.responses[0][0]["step"] == "vnc"
    assert "runner.vnc offered kind=login by=agent" in flow.log()
    person = FakeFlow({"kind": "login", "id": LOGIN})
    person.context.vnc_options = opts()
    assert _reason(person, VncServer()) == "ended"
    assert "runner.vnc offered kind=login by=person" in person.log()

    async def main() -> None:
        other = FakeFlow({"kind": "login", "id": LOGIN}, user="bob", requester="bob-agent")
        screen = DoubleScreen(VncServer())
        screens_for(other.context).offer("login", LOGIN, "alice", screen)
        await vnc_open(other)  # type: ignore[arg-type]
        assert other.responses == [({"step": "failed", "code": "no_screen"}, True)]
        assert screen.starts == 0

    run(main)


@pytest.mark.parametrize(("requester", "person"), [("admin", True), ("admin-agent", False)])
def test_an_admin_and_the_admins_agent_get_the_screen_of_the_organizations_login(requester: str, person: bool) -> None:
    """ADR-1892: the login of an organization's subscription offers its screen under the organization; an active
    admin's `vnc.open`, or that of the admin's agent, acts for the organization (`user`), so it finds that offer and the
    screen starts (here a server that fails, which shows the offer was found)."""

    async def main() -> None:
        flow = FakeFlow({"kind": "login", "id": LOGIN}, user="org", requester=requester, person=person)
        screens_for(flow.context).offer("login", LOGIN, "org", DoubleScreen(VncServer(), fail=True))
        await vnc_open(flow)  # type: ignore[arg-type]
        assert flow.responses == [({"step": "failed", "code": "screen_not_started"}, True)]
        assert "runner.vnc start_failed reason=screen_not_started" in flow.log()

    run(main)


def test_no_screen_of_the_owner_is_no_screen_and_a_server_that_does_not_start_fails() -> None:
    async def main() -> None:
        flow = FakeFlow({"kind": "login", "id": LOGIN}, user="bob", requester="bob")
        screens_for(flow.context).offer("login", LOGIN, "alice", DoubleScreen(VncServer()))
        await vnc_open(flow)  # type: ignore[arg-type]
        assert flow.responses == [({"step": "failed", "code": "no_screen"}, True)]
        broken = FakeFlow({"kind": "login", "id": LOGIN})
        screens_for(broken.context).offer("login", LOGIN, "alice", DoubleScreen(VncServer(), fail=True))
        await vnc_open(broken)  # type: ignore[arg-type]
        assert broken.responses == [({"step": "failed", "code": "screen_not_started"}, True)]
        assert "runner.vnc start_failed reason=screen_not_started" in broken.log()

    run(main)


@pytest.mark.parametrize(
    ("reason", "code"),
    [
        ("docker_timeout", "screen_unreachable"),
        ("docker_unavailable", "screen_unreachable"),
        ("docker_output", "upstream_error"),
    ],
)
def test_a_login_container_that_starts_no_screen_is_answered_with_a_code_of_the_contract(
    reason: str, code: str
) -> None:
    async def call(*_args: Any, **_options: Any) -> Any:
        raise DockerError(reason)

    async def main() -> None:
        flow = FakeFlow({"kind": "login", "id": LOGIN})
        screens_for(flow.context).offer("login", LOGIN, "alice", login_screen(call, call, "box"))
        await vnc_open(flow)  # type: ignore[arg-type]
        assert flow.responses == [({"step": "failed", "code": code}, True)]
        assert f"runner.vnc start_failed reason={reason}" in flow.log()

    run(main)


def test_a_dedicated_mac_that_starts_no_screen_is_answered_with_a_code_of_the_contract() -> None:
    async def shell(*_args: Any, **_options: Any) -> ShellResult:
        return ShellResult(1, b"", False)

    async def spawn(_argv: Sequence[str]) -> Any:
        raise AssertionError("no connection without a server")

    async def main() -> None:
        flow = FakeFlow({"kind": "login", "id": LOGIN})
        screens_for(flow.context).offer("login", LOGIN, "alice", MacScreen(shell, list, spawn))
        await vnc_open(flow)  # type: ignore[arg-type]
        assert flow.responses == [({"step": "failed", "code": "screen_not_started"}, True)]
        assert "runner.vnc start_failed reason=mac_screen_failed" in flow.log()

    run(main)


def test_a_newer_request_for_a_screen_keeps_its_server_when_the_replaced_one_cleans_up() -> None:
    """A newer `vnc.open` of the same screen cancels the running flow at once: the former flow's clean-up neither runs
    beside the new server's start nor stops the new server afterwards."""

    class SlowScreen(DoubleScreen):
        busy = False

        async def start(self, password: str) -> None:
            assert not self.busy
            self.busy = True
            await asyncio.sleep(0.05)
            await super().start(password)
            self.busy = False

        async def stop(self) -> None:
            assert not self.busy  # a stop beside a start ends the server that is coming up
            await super().stop()

    async def main() -> None:
        former = FakeFlow({"kind": "login", "id": LOGIN})
        former.context.vnc_options = opts()
        newer = FakeFlow({"kind": "login", "id": LOGIN})
        newer.context = former.context
        screens = screens_for(former.context)
        screen = SlowScreen(VncServer())
        first = screens.offer("login", LOGIN, "alice", screen)
        running = asyncio.ensure_future(vnc_open(former))  # type: ignore[arg-type]
        while not former.responses:
            await asyncio.sleep(0.01)
        second = screens.offer("login", LOGIN, "alice", screen)
        replacing = asyncio.ensure_future(vnc_open(newer))  # type: ignore[arg-type]
        await asyncio.sleep(0.01)  # the new server starts
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
        while not newer.responses:
            await asyncio.sleep(0.01)
        assert first is not second
        assert (screen.starts, screen.stops) == (2, 0)
        assert screen.server.password == newer.responses[0][0]["password"]
        second.ended.set()
        await replacing
        assert (screen.starts, screen.stops) == (2, 1)
        assert (screens.turns, screens.newest) == ({}, {})

    run(main)


def test_the_dedicated_mac_of_a_session_is_a_target(monkeypatch: pytest.MonkeyPatch) -> None:
    """`{kind: "mac", id}` (ADR-325 section 4): the Mac's offer comes from `mac.screen.mac_offer`; without one the
    answer is `no_screen`, with one the server starts and stops like any screen."""
    asked: list[tuple[str, float]] = []
    screen = DoubleScreen(VncServer(), fail=True)

    async def mac_offer(flow: Any, session_id: str, check: float) -> Any:
        asked.append((session_id, check))
        if len(asked) == 1:
            return None
        offer = screens_for(flow.context).offer("mac", session_id, flow.user, screen)

        async def watch() -> None:
            await asyncio.sleep(10)

        return offer, watch

    monkeypatch.setattr(vnc_requests, "mac_offer", mac_offer)

    async def main() -> None:
        missing = FakeFlow({"kind": "mac", "id": SESSION})
        await vnc_open(missing)  # type: ignore[arg-type]
        assert final(missing)["code"] == "no_screen"
        found = FakeFlow({"kind": "mac", "id": SESSION})
        await vnc_open(found)  # type: ignore[arg-type]
        assert final(found)["code"] == "screen_not_started"  # the double's server does not start
        assert "runner.vnc start_failed reason=screen_not_started" in found.log()

    run(main)
    assert [session for session, _check in asked] == [SESSION, SESSION]
    assert target({"kind": "mac", "id": SESSION}) == ("mac", SESSION, None)


async def _offered(
    flow: FakeFlow, server: VncServer, client: Callable[[dict[str, Any]], Awaitable[Any]] | None = None
) -> tuple[DoubleScreen, Any]:
    """Offer the double's screen for the flow's login, run the handler and, once it offered the connection, `client`
    with the `vnc` body; the screen and what `client` returned."""
    screen = DoubleScreen(server)
    offer = screens_for(flow.context).offer("login", LOGIN, flow.user, screen)
    handler = asyncio.ensure_future(vnc_open(flow))  # type: ignore[arg-type]
    for _ in range(500):
        if flow.responses:
            break
        await asyncio.sleep(0.01)
    body = flow.responses[0][0]
    assert body["step"] == "vnc"
    assert body["idle_seconds"] >= 1
    result = None if client is None else await client(body)
    offer.ended.set() if client is None else None
    await handler
    return screen, result


def _client(wire: Wire, flow: FakeFlow, act: Callable[[Any, Tunnel], Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    async def client(body: dict[str, Any]) -> Any:
        tunnel = Tunnel(b64u_decode(body["key"], 32), flow.id, CLIENT)
        async with wire.connector(CLIENT)(f"ws://hub.test/v1/vnc/{flow.id}", {}) as socket:
            assert await socket.recv() == '{"type":"paired"}'
            return await act(socket, tunnel)

    return client


async def nobody(body: dict[str, Any]) -> None:
    """A client that never joins the tunnel."""


def _reason(flow: FakeFlow, server: VncServer, client: Any = None) -> str:
    async def main() -> None:
        await server.start()
        try:
            await _offered(flow, server, client)
        finally:
            await server.stop()

    run(main)
    return str(final(flow)["reason"])


def test_the_connection_ends_when_the_check_passes() -> None:
    server, wire = VncServer(), Wire()
    flow = FakeFlow({"kind": "login", "id": LOGIN})
    flow.context.vnc_options = opts(wire)

    async def act(socket: Any, tunnel: Tunnel) -> Any:
        version = tunnel.open(await socket.recv())  # the VNC server speaks first
        assert version == b"RFB 003.008\n"
        offer = screens_for(flow.context).find("login", LOGIN, "alice")
        assert offer is not None
        assert offer.viewers == 1
        screens_for(flow.context).withdraw(offer)  # the check passed: the process goes on
        with contextlib.suppress(Exception):
            while True:
                await socket.recv()
        return "left"

    assert _reason(flow, server, _client(wire, flow, act)) == "ended"
    assert [action for action, _ in wire.audits] == ["vnc.connect", "vnc.close"]
    assert flow.responses[0][0]["password"] not in flow.log()
    assert "runner.vnc vnc_connected" in flow.log()
    assert "runner.vnc closed reason=ended" in flow.log()


def test_a_connection_without_input_ends_idle_and_a_viewer_that_leaves_closes_it() -> None:
    server, wire = VncServer(), Wire()
    flow = FakeFlow({"kind": "login", "id": LOGIN})
    flow.context.vnc_options = opts(wire, idle=0.2)

    async def silent(socket: Any, tunnel: Tunnel) -> Any:
        with contextlib.suppress(Exception):
            while True:
                await socket.recv()

    assert _reason(flow, server, _client(wire, flow, silent)) == "idle"
    server, wire = VncServer(), Wire()
    flow = FakeFlow({"kind": "login", "id": LOGIN})
    flow.context.vnc_options = opts(wire)

    async def leaves(socket: Any, tunnel: Tunnel) -> Any:
        await socket.recv()
        await socket.send(tunnel.seal(b""))  # the viewer closed

    assert _reason(flow, server, _client(wire, flow, leaves)) == "closed"


def test_a_silent_viewer_keeps_its_screen_for_the_whole_time_of_the_request() -> None:
    """ADR-106 section 4c: a viewer whose person only looks at a still picture sends nothing; it was cut off after
    120 s. The connection ends as `timeout` when only the margin for the clean-up is left."""
    assert VncOptions().idle == EXPIRY_S
    server, wire = VncServer(), Wire()
    flow = FakeFlow({"kind": "login", "id": LOGIN}, seconds=vnc_requests.MARGIN_SECONDS + 0.5)
    flow.context.vnc_options = VncOptions(connect=wire.connector("device"))
    assert vnc_requests.usable(flow) == 0.5  # type: ignore[arg-type]
    lasted: list[float] = []

    async def silent(socket: Any, tunnel: Tunnel) -> Any:
        joined = asyncio.get_running_loop().time()
        with contextlib.suppress(Exception):
            while True:
                await socket.recv()
        lasted.append(asyncio.get_running_loop().time() - joined)

    assert _reason(flow, server, _client(wire, flow, silent)) == "timeout"
    assert flow.responses[0][0]["idle_seconds"] == EXPIRY_S
    assert 0.3 < lasted[0] < vnc_requests.MARGIN_SECONDS


def test_a_forged_record_breaks_and_a_wrong_pairing_closes() -> None:
    server, wire = VncServer(), Wire()
    flow = FakeFlow({"kind": "login", "id": LOGIN})
    flow.context.vnc_options = opts(wire)

    async def forged(socket: Any, tunnel: Tunnel) -> Any:
        await socket.send(b"x" * 40)

    assert _reason(flow, server, _client(wire, flow, forged)) == "broken"

    @contextlib.asynccontextmanager
    async def odd(url: str, headers: Mapping[str, str]) -> AsyncIterator[Any]:
        class Socket:
            async def recv(self) -> str:
                return '{"type":"other"}'

        yield Socket()

    flow = FakeFlow({"kind": "login", "id": LOGIN})
    flow.context.vnc_options = opts(connect=odd)
    assert _reason(flow, VncServer(), nobody) == "closed"


def test_without_a_client_the_offer_ends_or_the_pairing_times_out() -> None:
    flow = FakeFlow({"kind": "login", "id": LOGIN})
    flow.context.vnc_options = opts()
    assert _reason(flow, VncServer()) == "ended"  # `_offered` withdraws the offer while nobody joined
    flow = FakeFlow({"kind": "login", "id": LOGIN}, seconds=5.2)
    flow.context.vnc_options = opts()
    server = VncServer()

    async def main() -> None:
        await server.start()
        screen = DoubleScreen(server)
        screens_for(flow.context).offer("login", LOGIN, "alice", screen)
        await vnc_open(flow)  # type: ignore[arg-type]
        await server.stop()
        assert screen.stops == 1

    run(main)
    assert final(flow)["reason"] == "unpaired"


def test_the_owners_agent_joins_the_screen_its_person_opened() -> None:
    """ADR-5429: while the person's screen is offered, the follow-up `{join: true}` of the owner's agent is answered
    with the offer itself after the hub was asked once more, and the agent's client end is the one the device serves;
    the answer is not final and neither key nor password reaches the log."""
    server, wire = VncServer(), Wire()
    flow = FakeFlow({"kind": "login", "id": LOGIN})
    flow.context.vnc_options = opts(wire)
    asked: list[Any] = []

    async def act(socket: Any, tunnel: Tunnel) -> Any:
        assert tunnel.open(await socket.recv()) == b"RFB 003.008\n"
        await socket.send(tunnel.seal(b""))

    async def agent(offered: dict[str, Any]) -> Any:
        asked.append(flow.follow_up({"join": True}))
        for _ in range(500):
            if flow.answered:
                break
            await asyncio.sleep(0.01)
        follow_up, body, done = flow.answered[0]
        assert (follow_up, body, done) == (asked[0], offered, False)
        return await _client(wire, flow, act)(body)  # the key of the answer opens the tunnel's records

    assert _reason(flow, server, agent) == "closed"
    assert flow.confirmed == asked
    assert "runner.vnc joined by=agent" in flow.log()
    assert flow.answered[0][1]["password"] not in flow.log()
    assert flow.answered[0][1]["key"] not in flow.log()
    assert [action for action, _ in wire.audits] == ["vnc.connect", "vnc.close"]


@pytest.mark.parametrize(
    ("requester", "body", "closed", "answer", "line"),
    [
        # a screen an agent opened is that agent's alone (ADR-106 section 3b)
        ("alice-agent", {"join": True}, None, {"step": "failed", "code": "forbidden"}, "join_refused reason=forbidden"),
        # a follow-up that asks for anything else
        ("alice", {"join": False}, None, {"step": "failed", "code": "forbidden"}, "join_refused reason=forbidden"),
        ("alice", {"kind": "login", "id": LOGIN}, None, {"step": "failed", "code": "forbidden"}, "join_refused"),
        ("alice", {"join": True, "x": 1}, None, {"step": "failed", "code": "forbidden"}, "join_refused"),
        # the hub no longer serves the follow-up: its agent was revoked since, or the request was altered or replayed
        ("alice", {"join": True}, RequestClosed("forbidden"), None, "join_refused reason=closed"),
        # the hub could not be reached: nobody was refused, the one who asked hears that the answer is missing
        (
            "alice",
            {"join": True},
            RequestClosed("hub_unreachable"),
            {"step": "failed", "code": "upstream_error"},
            "join_unanswered reason=hub_unreachable",
        ),
    ],
)
def test_a_follow_up_that_may_not_join_gets_no_key(
    requester: str, body: dict[str, Any], closed: Exception | None, answer: dict[str, Any] | None, line: str
) -> None:
    flow = FakeFlow({"kind": "login", "id": LOGIN}, requester=requester, gone=closed)
    flow.context.vnc_options = opts()

    async def asks(offered: dict[str, Any]) -> None:
        flow.follow_up(body)
        for _ in range(500):
            if line in flow.log():
                break
            await asyncio.sleep(0.01)
        offer = screens_for(flow.context).find("login", LOGIN, "alice")
        assert offer is not None
        screens_for(flow.context).withdraw(offer)

    assert _reason(flow, VncServer(), asks) == "ended"
    assert [(found, done) for _to, found, done in flow.answered] == ([] if answer is None else [(answer, False)])
    assert all("key" not in found for _to, found, _done in flow.answered)
    assert line in flow.log()
    assert ("join_refused" in flow.log()) is line.startswith("join_refused")
    assert "runner.vnc joined" not in flow.log()


def test_the_requests_time_and_an_unreachable_hub_end_the_connection() -> None:
    server, wire = VncServer(), Wire()
    flow = FakeFlow({"kind": "login", "id": LOGIN}, seconds=6.0)
    flow.context.vnc_options = opts(wire)

    async def waits(socket: Any, tunnel: Tunnel) -> Any:
        with contextlib.suppress(Exception):
            while True:
                await socket.recv()

    assert _reason(flow, server, _client(wire, flow, waits)) == "timeout"

    class Refused:
        async def __aenter__(self) -> Any:
            raise OSError("refused")

        async def __aexit__(self, *error: object) -> None:
            return None

    flow = FakeFlow({"kind": "login", "id": LOGIN})
    flow.context.vnc_options = opts(connect=lambda url, headers: Refused(), pauses=(0.0, 0.0))
    assert _reason(flow, VncServer(), nobody) == "unreachable"
    assert flow.log().count("join_failed error=OSError") == 2  # three tries, each signed anew


def test_the_websockets_closed_signal_becomes_the_tunnels() -> None:
    class Closed:
        async def send(self, message: bytes) -> None:
            raise ConnectionClosed(None, None)

        async def recv(self) -> str:
            raise ConnectionClosed(None, None)

    class Open:
        def __init__(self) -> None:
            self.sent: list[bytes] = []

        async def send(self, message: bytes) -> None:
            self.sent.append(message)

        async def recv(self) -> str:
            return "message"

    async def main() -> None:
        with pytest.raises(SocketClosed):
            await WsSocket(Closed()).send(b"x")
        with pytest.raises(SocketClosed):
            await WsSocket(Closed()).recv()
        opened = Open()
        await WsSocket(opened).send(b"x")
        assert opened.sent == [b"x"]
        assert await WsSocket(opened).recv() == "message"

    run(main)

    @contextlib.asynccontextmanager
    async def closing(url: str, headers: Mapping[str, str]) -> AsyncIterator[Any]:
        yield Closed()

    flow = FakeFlow({"kind": "login", "id": LOGIN})
    flow.context.vnc_options = opts(connect=closing)
    assert _reason(flow, VncServer(), nobody) == "closed"  # the hub closed before the pairing


class Browsers:
    """The platform browser of `SESSION` (`running` answers the given VMs in turn, the last one repeated)."""

    def __init__(self, owner: str | None, *found: Any) -> None:
        self.found = list(found)
        self.owner = owner
        self.shell_calls: list[list[str]] = []

        async def shell(argv: Any, **kw: Any) -> ShellResult:
            assert self.held == [SESSION]  # the session stands still as long as the screen is served
            self.shell_calls.append(list(argv))
            return ShellResult(0, b'{"ok":true}', False)

        self.workvms = SimpleNamespace(deps=SimpleNamespace(shell_for=lambda vm: shell))
        self.db = self
        self.held: list[str] = []

    @contextlib.asynccontextmanager
    async def person(self, session_id: str) -> AsyncIterator[None]:
        self.held.append(session_id)
        yield
        self.held.remove(session_id)

    async def running(self, session_id: str) -> Any:
        assert session_id == SESSION
        return self.found.pop(0) if len(self.found) > 1 else self.found[0]

    @contextlib.asynccontextmanager
    async def connection(self) -> AsyncIterator[Any]:
        yield None


def _session(monkeypatch: pytest.MonkeyPatch, browsers: Browsers | None, **named: str) -> FakeFlow:
    async def get(conn: Any, session_id: str) -> Any:
        if browsers is None or browsers.owner is None:
            return None
        return SimpleNamespace(owner_id=browsers.owner)

    monkeypatch.setattr(vnc_requests, "browsers_for", lambda context: browsers)
    monkeypatch.setattr("agent_runner.sessions.records.get", get)
    flow = FakeFlow({"kind": "session", "id": SESSION, **named})
    flow.context.vnc_options = opts()
    run(lambda: vnc_open(flow))  # type: ignore[arg-type]
    return flow


def test_the_platform_browser_of_a_session_is_offered_to_its_task_owner_only(monkeypatch: pytest.MonkeyPatch) -> None:
    vm = SimpleNamespace(id="wvm-1")
    assert final(_session(monkeypatch, None))["code"] == "no_screen"  # a device without work VMs
    assert final(_session(monkeypatch, Browsers("alice", None)))["code"] == "no_screen"  # no open browser
    assert final(_session(monkeypatch, Browsers(None, (None, vm))))["code"] == "no_screen"  # an unknown session
    assert final(_session(monkeypatch, Browsers("bob", (None, vm))))["code"] == "no_screen"  # another task owner
    other = SimpleNamespace(id="wvm-2")
    browsers = Browsers("alice", (None, vm), (None, vm), (None, other))
    flow = _session(monkeypatch, browsers)
    assert flow.responses[0][0]["step"] == "vnc"
    assert final(flow) == {"step": "done", "reason": "ended"}  # the browser session lost its VM
    assert browsers.shell_calls == [
        ["sudo", "-n", "/usr/local/bin/workvm-vnc", "start"],
        ["sudo", "-n", "/usr/local/bin/workvm-vnc", "stop"],
    ]
    assert browsers.held == []
    gone = Browsers("alice", (None, vm), None)
    assert final(_session(monkeypatch, gone)) == {"step": "done", "reason": "ended"}  # the browser session closed


def test_a_request_that_names_a_browser_gets_that_browser_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-106 section 3a: the person pressed the button at one browser session; another one that took its place before
    the device answers is never offered, and nothing starts in it."""
    vm = SimpleNamespace(id="wvm-1")
    replaced = Browsers("alice", (SimpleNamespace(browser_id="br-ba9876543210"), vm))
    assert final(_session(monkeypatch, replaced, browser_id=BROWSER))["code"] == "no_screen"
    assert replaced.shell_calls == []
    shown = Browsers("alice", (SimpleNamespace(browser_id=BROWSER), vm), None)
    flow = _session(monkeypatch, shown, browser_id=BROWSER)
    assert flow.responses[0][0]["step"] == "vnc"
    assert final(flow) == {"step": "done", "reason": "ended"}


def test_the_viewer_double_authenticates_and_clicks() -> None:
    async def main() -> None:
        clicked: list[tuple[int, int]] = []

        async def on_click(x: int, y: int) -> None:
            clicked.append((x, y))

        server = VncServer(on_click=on_click)
        port = await server.start()
        server.password = "Ab3dEf7h"
        assert await view_and_click(port, "wrong123", 1, 2) == {"refused": True}
        seen = await view_and_click(port, "Ab3dEf7h", 112, 112, key=0x61)
        assert seen == {"width": 1280, "height": 800, "name": "agent-vnc-double"}
        for _ in range(200):
            if clicked:
                break
            await asyncio.sleep(0.01)
        assert clicked == [(112, 112)]
        assert server.keys == [0x61]
        assert server.refused == 1
        await server.stop()

    run(main)
