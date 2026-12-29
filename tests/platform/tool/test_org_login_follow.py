"""ADR-1892: the steps after an admin's login of an organization's subscription. The hub's view of the request names
its organization (`org_id`), so the tool resumes such a login with the device of the organization's key
(`devicereq.resume`) without `--org`: the code of the relay (`claude login --request --code`), a click or the relay of
`subscriptions check` and the screen take-over (`vnc --login`) name the organization (`owner` in the sealed body,
`org_id` at the hub) and reach that device. A user's own login stays as it was; an `--org` the view contradicts is
refused."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_platform import creds, devicereq, vnc
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7

KEYS = (b"k" * 32, b"s" * 32)


def _account(view: dict[str, Any]) -> Any:
    return SimpleNamespace(call=lambda method, path, body=None: view, identity=object(), user_id=uuid7())


def test_a_resumed_login_names_the_organization_of_its_request(monkeypatch: pytest.MonkeyPatch) -> None:
    org, device, request = uuid7(), uuid7(), uuid7()
    view: dict[str, Any] = {"kind": "claude.login", "device_id": device, "org_id": org}
    monkeypatch.setattr(devicereq, "org_device_keys", lambda account, o, d: KEYS if (o, d) == (org, device) else None)
    monkeypatch.setattr(devicereq, "device_keys", lambda account, d: None)
    found = devicereq.resume(_account(view), request, ("claude.login",))
    assert (found["org"], found["device"], found["keys"]) == (org, device, KEYS)
    assert devicereq.resume(_account(view), request, ("claude.login",), org=org)["org"] == org
    with pytest.raises(PlatformError) as other:
        devicereq.resume(_account(view), request, ("claude.login",), org=uuid7())
    assert other.value.fields["reason"] == "org"
    # a user's own login: the devices of the user's own key, no organization
    monkeypatch.setattr(devicereq, "device_keys", lambda account, d: KEYS)
    own = devicereq.resume(_account({**view, "org_id": None}), request, ("claude.login",))
    assert own["org"] is None
    # an older hub that names no organization: as before
    assert (
        devicereq.resume(_account({"kind": "claude.login", "device_id": device}), request, ("claude.login",))["org"]
        is None
    )


def test_the_code_of_an_admins_login_names_the_organization(monkeypatch: pytest.MonkeyPatch) -> None:
    org, device, request = uuid7(), uuid7(), uuid7()
    prepared: dict[str, Any] = {"id": request, "kind": "claude.login", "device": device, "keys": KEYS, "org": org}
    sent: list[tuple[Any, ...]] = []
    monkeypatch.setattr(creds, "resume", lambda account, found, kinds: prepared)

    def submit(account: Any, target: Any, kind: str, body: dict[str, Any], follows: str = "", **plain: Any) -> Any:
        sent.append((target, kind, body, follows, plain))
        return {**prepared, "id": uuid7()}

    monkeypatch.setattr(creds, "submit", submit)
    monkeypatch.setattr(creds, "wait", lambda account, found, seconds, steps: {"step": "done"})
    context = SimpleNamespace(read_stdin=lambda: "the-code\n")
    args = SimpleNamespace(request=request, code=True, wait=0)
    # the hub's view names no written record (an older hub): nothing to compare
    creds.claude_login(_account({}), args, cast(Any, context))
    assert sent == [((device, KEYS), "claude.login", {"code": "the-code", "owner": org}, request, {"org": org})]
    # a user's own login: the code alone, no organization
    prepared["org"] = None
    sent.clear()
    creds.claude_login(_account({}), args, cast(Any, context))
    assert sent == [((device, KEYS), "claude.login", {"code": "the-code"}, request, {"org": None})]


def test_the_screen_of_an_admins_login_goes_to_the_device_of_the_organizations_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org, device, request = uuid7(), uuid7(), uuid7()
    prepared = {"id": request, "kind": "claude.login", "device": device, "keys": KEYS, "org": org}
    monkeypatch.setattr(vnc, "resume", lambda account, found, kinds: prepared)
    monkeypatch.setattr(vnc, "device_keys", lambda account, d: None)
    monkeypatch.setattr(vnc, "org_device_keys", lambda account, o, d: KEYS if (o, d) == (org, device) else None)
    opened: list[tuple[Any, ...]] = []

    def submit(account: Any, target: Any, kind: str, body: dict[str, Any], **plain: Any) -> Any:
        opened.append((target, kind, body, plain))
        raise PlatformError("no_device")  # the take-over itself is tested in test_vnc.py

    monkeypatch.setattr(vnc, "submit", submit)
    args = SimpleNamespace(login=request, session=None, task=None, mac=None, wait=5)
    with pytest.raises(PlatformError):
        vnc.command(cast(Any, SimpleNamespace(identity=object())), args, cast(Any, None))
    body = {"kind": "login", "id": request, "owner": org}
    assert opened == [((device, KEYS), "vnc.open", body, {"slot": request, "org": org})]
