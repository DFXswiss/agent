"""The laptop bridge from a session (ADR-5429): the person's hosted orchestrator sets the switch and the release of its
person's bridge at the hub with the commands its person uses, and serves no bridge itself."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_platform import hostbridge, hostchrome, hostgate, relay
from agent_platform.state import Home
from tests.platform.tool.test_hostbridge import FakeAccount, view

WG = "01930060-0000-7000-8000-000000000501"
RELAY = {relay.RELAY_ENV: "/run/agent/relay.sock"}


@pytest.fixture
def guest(tmp_path: Path) -> Home:
    found = Home(tmp_path / "guest", "/nonexistent/security", keychain=False)
    found.ensure_dir()
    return found


def test_host_off_in_a_session_is_the_switch_at_the_hub_alone(guest: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    """The guest of a session is no laptop of the person: nothing of a bridge is stopped or marked there, and the one
    request is the switch. On the person's laptop the command still stops the bridge of that laptop first."""
    closing: list[Any] = []
    monkeypatch.setattr(hostchrome, "close_all", lambda *args, **options: closing.append(args))
    account: Any = FakeAccount(guest, {("PUT", "/v1/me/host"): view(False)})
    context: Any = SimpleNamespace(environ=RELAY)
    with relay.session_mode(RELAY):
        assert hostbridge._off(account, SimpleNamespace(), context)["enabled"] is False
    assert account.calls == [("PUT", "/v1/me/host", {"enabled": False})]
    assert closing == []
    assert not hostgate.is_off(guest)
    with relay.session_mode({}):
        local: Any = SimpleNamespace(environ={})
        assert hostbridge._off(account, SimpleNamespace(), local)["enabled"] is False
    assert len(closing) == 1
    assert hostgate.is_off(guest)


@pytest.mark.parametrize("off", [False, True])
def test_host_release_in_a_session_is_the_release_at_the_hub(guest: Home, off: bool) -> None:
    path = f"/v1/workgroups/{WG}/host"
    account: Any = FakeAccount(guest, {("PUT", path): {"wg_id": WG, "enabled": not off, "set_at": "t"}})
    context: Any = SimpleNamespace(environ=RELAY)
    with relay.session_mode(RELAY):
        found = hostbridge._release(account, SimpleNamespace(wg=WG, off=off), context)
    assert found["enabled"] is not off
    assert account.calls == [("PUT", path, {"enabled": not off})]


@pytest.mark.parametrize(
    "argv",
    [["host", "on"], ["host", "on", "--once"], ["host", "confirm", "off"], ["host", "allow"], ["host", "revoke"]],
    ids=" ".join,
)
def test_a_session_serves_no_bridge_and_sets_no_gate_of_the_laptop(argv: list[str]) -> None:
    assert relay.refused_in_session(argv) is True
    assert relay.refused_in_session(["host", "off"]) is False
    assert relay.refused_in_session(["host", "release", "--wg", WG]) is False
