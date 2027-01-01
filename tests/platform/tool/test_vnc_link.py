"""The helper of the web's button "Bildschirm übernehmen" (`agent_platform.screenlink`, ADR-106 section 3a): it takes
only the exact form of the link, hands it to a process of its own on stdin, connects only to the hub this computer is
paired with, sends the pass as a header, and starts the viewer once the device's screen answered."""

from __future__ import annotations

import io
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_platform import screenlink
from agent_platform.errors import PlatformError
from agent_platform.wsclient import HandshakeFailed
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.vnc.tunnel import TunnelBroken

from .conftest import Tool
from .test_vnc import KEY, OK, PASSWORD, Device, viewer

REQUEST = "0193a000-0000-7000-8000-0000000000b1"
PASS = b64u_encode(bytes(range(32)))
LINK = f"dfx-agent://screen?request={REQUEST}&pass={PASS}&key={b64u_encode(KEY)}"
HOME = cast(Any, SimpleNamespace(load=lambda: {"hub": "https://hub.example"}))


def test_the_link_names_the_request_the_pass_and_the_key() -> None:
    assert screenlink.parse(LINK) == (REQUEST, PASS, KEY)


@pytest.mark.parametrize(
    "link",
    [
        "",
        LINK + "&hub=https://evil.example",  # an address is never taken from a link
        LINK + "\n",
        LINK.replace("dfx-agent://screen", "dfx-agent://open"),
        LINK.replace("request=", "Request="),
        LINK.replace(REQUEST, "0193a000-0000-4000-8000-0000000000b1"),  # no UUIDv7
        LINK.replace(PASS, PASS[:-1]),
        LINK.replace(PASS, PASS[:-1] + "9"),  # no base64url of 32 bytes
        LINK + "x" * screenlink.LINK_CHARS,
    ],
)
def test_every_other_link_is_refused(link: str) -> None:
    for run in (
        lambda: screenlink.parse(link),
        lambda: screenlink.start("/bin/agent-platform", HOME, link, popen=_no_process),
        lambda: screenlink.serve(HOME, link, connect=cast(Any, _no_process)),
    ):
        with pytest.raises(PlatformError) as refused:
            run()
        assert (refused.value.code, refused.value.fields["reason"]) == ("invalid_argument", "link_invalid")


def _no_process(*_args: Any, **_options: Any) -> Any:
    raise AssertionError("nothing may be started")


class Child:
    """The process `start` begins: what it was given, and the lines it says."""

    def __init__(self, says: str, *, gone: bool = False) -> None:
        self.argv: list[str] = []
        self.options: dict[str, Any] = {}
        self.given = ""
        self.stdout = io.StringIO(says)
        child = self

        class Stdin:
            def write(self, text: str) -> None:
                if gone:
                    raise BrokenPipeError
                child.given += text

            def close(self) -> None:
                pass

        self.stdin = Stdin()

    def __call__(self, argv: list[str], **options: Any) -> Child:
        self.argv, self.options = argv, options
        return self


def test_the_link_goes_to_a_process_of_its_own_on_stdin() -> None:
    child = Child("opened\n")
    found = screenlink.start("/bin/agent-platform", HOME, LINK, popen=child)
    assert found == {"request_id": REQUEST, "opened": "screen_sharing"}
    assert child.argv == ["/bin/agent-platform", "window", "url", "-"]  # neither the pass nor the key
    assert child.given == LINK
    assert child.options["start_new_session"] is True


@pytest.mark.parametrize("child", [Child(""), Child('{"error":"invalid_argument"}\n'), Child("opened\n", gone=True)])
def test_a_helper_that_opened_nothing_is_said(child: Child) -> None:
    with pytest.raises(PlatformError) as failed:
        screenlink.start("/bin/agent-platform", HOME, LINK, popen=child)
    assert (failed.value.code, failed.value.fields["reason"]) == ("invalid_argument", "screen_not_opened")


class Pairing:
    """The account of this computer's pairing: it signs the upgrade at its own hub."""

    closed = False

    def upgrade(self, path: str) -> tuple[str, dict[str, str]]:
        return f"wss://hub.example{path}", {"Signature": "signed"}

    def close(self) -> None:
        self.closed = True


def _pairing(home: Any) -> Any:
    return Pairing()


def test_the_helper_bridges_the_one_screen_with_the_pass() -> None:
    device = Device()
    urls: list[tuple[str, dict[str, str]]] = []
    said: list[str] = []
    seen: list[bytes] = []

    def connect(url: str, headers: Mapping[str, str]) -> Any:
        urls.append((url, dict(headers)))
        return device.connect(url, headers)

    pairing = Pairing()
    found = screenlink.serve(
        HOME, LINK, opener=viewer(seen), connect=connect, say=said.append, paired=lambda home: cast(Any, pairing)
    )
    assert found == {"request_id": REQUEST, "local": "peer_closed"}
    # the hub of the pairing, whatever a page wants, signed with its key; the pass is a header, so in no access log
    assert urls == [(f"wss://hub.example/v1/vnc/{REQUEST}", {"Signature": "signed", "Agent-Screen-Pass": PASS})]
    assert pairing.closed
    assert said == ["opened"]
    assert seen == [OK + b"hello"]
    assert device.authenticated
    assert PASSWORD not in LINK


def test_the_helpers_result_names_a_viewers_failed_handshake() -> None:
    seen: list[bytes] = []
    found = screenlink.serve(
        HOME, LINK, opener=viewer(seen, "Wr0ngPw1"), connect=Device().connect, say=lambda line: None, paired=_pairing
    )
    handshake = {"step": "password", "reason": "refused"}
    assert found == {"request_id": REQUEST, "local": "password", "handshake": handshake}


def _raises(error: Exception) -> Any:
    def connect(url: str, headers: Mapping[str, str]) -> Any:
        raise error

    return connect


def test_a_refused_pass_an_unreachable_hub_and_a_missing_viewer_open_nothing() -> None:
    said: list[str] = []
    handshake = HandshakeFailed.__new__(HandshakeFailed)
    for connect, opener in (
        (_raises(handshake), None),
        (_raises(OSError()), None),
        (lambda url, headers: Device().connect(url, headers), lambda port: None),
    ):
        with pytest.raises(PlatformError) as failed:
            screenlink.serve(HOME, LINK, opener=opener, connect=connect, say=said.append, paired=_pairing)
        assert failed.value.fields["reason"] == "screen_not_opened"
    assert said == []


def test_a_damaged_tunnel_ends_as_broken() -> None:
    broken = _raises(TunnelBroken("order"))
    found = screenlink.serve(HOME, LINK, connect=broken, say=lambda line: None, paired=_pairing)
    assert found == {"request_id": REQUEST, "local": "broken"}


def test_window_url_takes_the_buttons_link(tool: Tool, monkeypatch: pytest.MonkeyPatch) -> None:
    code, refused = tool.run("window", "url", LINK)  # not paired: said at once, no process was started
    assert (code, refused["error"]) == (1, "not_paired")
    started: list[str] = []

    def start(program: str, home: Any, link: str) -> dict[str, Any]:
        started.append(link)
        return {"request_id": REQUEST, "opened": "screen_sharing"}

    monkeypatch.setattr(screenlink, "start", start)
    monkeypatch.setattr(screenlink, "serve", lambda home, link: {"request_id": REQUEST, "local": link})
    code, found = tool.run("window", "url", LINK)
    assert (code, found["opened"], started) == (0, "screen_sharing", [LINK])
    code, found = tool.run("window", "url", "-", stdin=LINK)
    assert (code, found["local"]) == (0, LINK)


def test_the_line_the_parent_waits_for_is_written_at_once(capsys: pytest.CaptureFixture[str]) -> None:
    screenlink._say(screenlink.OPENED)
    assert capsys.readouterr().out == "opened\n"
