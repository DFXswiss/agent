"""The tool's end of a tunnel at the hub (`agent_platform.hubend`, ADR-5285): a refused or lost upgrade is tried
again with a new signature, what still fails names the hub's status, and `vnc.take_over` then asks for the screen
once more."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
from collections.abc import AsyncIterator, Mapping
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_platform import hubend, vnc
from agent_platform.errors import PlatformError
from agent_platform.hubend import Unjoined, steady
from agent_platform.wsclient import HandshakeFailed
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.crypto.ids import uuid7
from agent_runner.vnc.tunnel import new_key

OFFER = {"step": "vnc", "key": b64u_encode(new_key()), "password": "Ab3dEf7h", "idle_seconds": 900}


class Hub:
    """A hub that answers the upgrades with `errors` in turn and then takes them; the signatures it was sent."""

    def __init__(self, *errors: Exception) -> None:
        self.errors = list(errors)
        self.signatures: list[str] = []
        self.closed = 0
        self.numbers = itertools.count(1)

    def upgrade(self, path: str = "/v1/vnc/a") -> tuple[str, dict[str, str]]:
        return "ws://hub.test" + path, {"Agent-Key": f"signature-{next(self.numbers)}"}

    @contextlib.asynccontextmanager
    async def connect(self, url: str, headers: Mapping[str, str]) -> AsyncIterator[Any]:
        self.signatures.append(headers["Agent-Key"])
        if self.errors:
            raise self.errors.pop(0)
        try:
            yield SimpleNamespace(url=url)
        finally:
            self.closed += 1


async def _hold(hub: Hub, inside: Exception | None = None) -> str:
    async with steady(hub.upgrade, hub.connect, pauses=(0.0, 0.0))(*hub.upgrade()) as socket:
        if inside is not None:
            raise inside
        return str(cast(Any, socket).url)


def test_a_refused_or_lost_upgrade_is_tried_again_with_a_new_signature() -> None:
    hub = Hub(HandshakeFailed(403), TimeoutError())
    assert asyncio.run(_hold(hub)) == "ws://hub.test/v1/vnc/a"
    assert hub.signatures == ["signature-1", "signature-2", "signature-3"]
    assert hub.closed == 1


@pytest.mark.parametrize(("last", "status"), [(HandshakeFailed(403), 403), (OSError("down"), 0)])
def test_the_last_refusal_names_the_hubs_status(last: Exception, status: int) -> None:
    hub = Hub(OSError("down"), HandshakeFailed(502), last, OSError("never asked"))
    with pytest.raises(Unjoined) as unjoined:
        asyncio.run(_hold(hub))
    assert unjoined.value.status == status
    assert len(hub.errors) == 1


def test_an_error_of_the_open_tunnel_is_no_reason_to_connect_again() -> None:
    hub = Hub()
    with pytest.raises(OSError, match="inside"):
        asyncio.run(_hold(hub, OSError("inside")))
    assert (len(hub.signatures), hub.closed) == (1, 1)


def _screen(monkeypatch: pytest.MonkeyPatch, hub: Hub, *words: dict[str, Any]) -> list[str]:
    """The device offers the screen to every request and then says the next of `words`; the requests."""
    sent: list[str] = []
    left = list(words)

    def submit(account: Any, target: Any, kind: str, body: Any, **named: Any) -> dict[str, Any]:
        sent.append(uuid7())
        return {"id": sent[-1], "device": target[0]}

    def wait(account: Any, prepared: Any, seconds: int, steps: Any) -> dict[str, Any]:
        return dict(OFFER) if steps == vnc.STEPS else left.pop(0)

    monkeypatch.setattr(hubend, "PAUSES", (0.0,))
    monkeypatch.setattr(vnc, "submit", submit)
    monkeypatch.setattr(vnc, "wait", wait)
    return sent


def _take(hub: Hub) -> dict[str, Any]:
    account = cast(Any, SimpleNamespace(upgrade=hub.upgrade))
    return vnc.take_over(
        account,
        "session",
        uuid7(),
        "device",
        cast(Any, "keys"),
        opener=lambda port, password: None,
        connect=hub.connect,
    )


def test_a_screen_the_hub_did_not_join_is_asked_for_once_more(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hub = Hub(HandshakeFailed(403), HandshakeFailed(403))
    sent = _screen(monkeypatch, hub, {"step": "done", "reason": "unreachable"}, {"step": "done", "reason": "closed"})

    async def bridged(url: str, headers: Any, key: bytes, request: str, password: str, **named: Any) -> Any:
        async with named["connect"](url, headers):
            return "viewer_closed", None

    monkeypatch.setattr(vnc, "bridge", bridged)
    taken = _take(hub)
    assert (taken["request_id"], taken["reason"], taken["local"]) == (sent[1], "closed", "viewer_closed")
    assert len(sent) == 2
    assert "asking for it once more" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("word", "failure"),
    [
        ({"step": "done", "reason": "unreachable"}, "unreachable"),
        ({"step": "failed", "code": "timeout"}, "timeout"),
        (dict(OFFER), "waiting"),
    ],
)
def test_a_screen_the_hub_never_joins_names_the_status_and_the_devices_word(
    word: dict[str, Any], failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = Hub(*(HandshakeFailed(403) for _ in range(4)))
    sent = _screen(monkeypatch, hub, word, word)
    with pytest.raises(PlatformError) as refused:
        _take(hub)
    found = refused.value.to_json()
    assert (found["error"], found["reason"]) == ("device_request_failed", "not_joined")
    assert (found["failure"], found["hub_status"], found["request_id"]) == (failure, 403, sent[1])
    assert "hub_status" in str(found["next"])
    assert str(OFFER["password"]) not in repr(found)


def test_another_failure_is_not_asked_for_again(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _screen(monkeypatch, Hub())
    monkeypatch.setattr(vnc, "wait", lambda *_args: {"step": "failed", "code": "no_screen"})
    with pytest.raises(PlatformError) as refused:
        _take(Hub())
    assert (refused.value.fields["failure"], len(sent)) == ("no_screen", 1)
