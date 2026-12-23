"""`agent-platform program login --org <org>` (ADR-1882 as amended on 2026-12-21, ADR-1892): an admin's login of the
organization's subscription of the second agent program. The request names the organization - `owner` in the sealed
body, `org_id` in plaintext - and goes to a device that reads the organization's credential key
(`devicereq.org_serving_device`); without `--org` the login stays the owner's own, as before. The device choice and
the send are replaced here (the routing of the requests is `test_devicereq`'s); the command line is the real parser's.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from agent_platform import cli, creds, devicereq
from agent_platform.devicereq import PROGRAM_LOGIN, PROGRAM_LOGIN_PURPOSE
from agent_platform.errors import PlatformError

ORG = "0193002d-0000-7000-8000-000000000042"
DEVICE = "0193002d-0000-7000-8000-0000000000d1"


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any, Any]]:
    found: list[tuple[str, Any, Any]] = []

    def org_device(_account: Any, org: str, device: Any, purpose: str, *, relay: bool) -> tuple[str, Any, list[str]]:
        # only a central executor with its model relay serves the organization's login (DFXswiss/intern#787)
        assert (org, device, purpose, relay) == (ORG, None, PROGRAM_LOGIN_PURPOSE, True)
        return DEVICE, ("kem", "sig"), [purpose]

    def own_device(_account: Any, device: Any, purpose: str, *, assign: bool) -> tuple[str, Any, list[str]]:
        assert (device, purpose, assign) == (None, PROGRAM_LOGIN_PURPOSE, True)
        return DEVICE, ("kem", "sig"), [purpose]

    def submit(_account: Any, target: Any, kind: str, body: Any, *, org: Any = None) -> dict[str, Any]:
        found.append((kind, body, org))
        return {"id": "r1", "kind": kind, "device": target[0], "keys": target[1]}

    monkeypatch.setattr(creds, "multi_agent_on", lambda _account: True)
    monkeypatch.setattr(creds, "org_serving_device", org_device)
    monkeypatch.setattr(creds, "serving_device", own_device)
    monkeypatch.setattr(creds, "submit", submit)
    monkeypatch.setattr(creds, "wait", lambda _account, _prepared, _wait, _steps: {"step": "done"})
    monkeypatch.setattr(creds, "finish", lambda prepared, found: {**found, "request_id": prepared["id"]})
    return found


def _run(*argv: str, account: Any = None) -> dict[str, Any]:
    args = cli.build_parser().parse_args(["program", "login", *argv])
    context = SimpleNamespace(environ={}, read_stdin=lambda: "")
    return creds.program_login(account or SimpleNamespace(), args, context)  # type: ignore[arg-type]


REQUEST = "0193002d-0000-7000-8000-0000000000e1"


@pytest.fixture
def resumed(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    """The follow-up `program login --request <id>` through the real `devicereq.resume`: the hub's view of an admin's
    login names the organization (`org_id`), and the device's keys are read for the organization or for the user."""
    found: list[tuple[str, Any]] = []

    def org_keys(_account: Any, org: str, device: str) -> tuple[str, str]:
        found.append(("org", (org, device)))
        return ("kem", "sig")

    def own_keys(_account: Any, device: str) -> tuple[str, str]:
        found.append(("own", device))
        return ("kem", "sig")

    monkeypatch.setattr(creds, "multi_agent_on", lambda _account: True)
    monkeypatch.setattr(devicereq, "org_device_keys", org_keys)
    monkeypatch.setattr(devicereq, "device_keys", own_keys)
    monkeypatch.setattr(creds, "wait", lambda _account, _prepared, _wait, _steps: {"step": "done"})
    monkeypatch.setattr(creds, "finish", lambda prepared, found: {**found, "org": prepared["org"]})
    return found


def _viewing(org: str | None) -> Any:
    view = {"kind": PROGRAM_LOGIN, "device_id": DEVICE, "org_id": org}
    return SimpleNamespace(
        call=lambda method, path: view if (method, path) == ("GET", f"/v1/device-requests/{REQUEST}") else {}
    )


def test_the_follow_up_of_an_admins_login_finds_the_organizations_device_without_org(
    resumed: list[tuple[str, Any]],
) -> None:
    """Review 2 of #1979 at 56955b9: `program.login` is a kind of the organization's subscription
    (`devicereq.ORG_SUBSCRIPTION_KINDS`), so `program login --request <id> --wait 120` without `--org` takes the
    organization from the hub's view and reads the device's keys for it - the device holds the organization's key."""
    assert _run("--request", REQUEST, "--wait", "120", account=_viewing(ORG)) == {"step": "done", "org": ORG}
    assert resumed == [("org", (ORG, DEVICE))]


def test_the_follow_up_with_the_same_org_resumes_and_a_contradicting_org_is_refused(
    resumed: list[tuple[str, Any]],
) -> None:
    assert _run("--org", ORG, "--request", REQUEST, "--wait", "5", account=_viewing(ORG))["org"] == ORG
    other = "0193002d-0000-7000-8000-000000000043"
    with pytest.raises(PlatformError) as refused:
        _run("--org", other, "--request", REQUEST, "--wait", "5", account=_viewing(ORG))
    assert (refused.value.code, refused.value.fields.get("reason")) == ("invalid_argument", "org")
    assert resumed == [("org", (ORG, DEVICE))]


def test_the_follow_up_of_an_owners_own_login_stays_the_owners(resumed: list[tuple[str, Any]]) -> None:
    assert _run("--request", REQUEST, "--wait", "5", account=_viewing(None)) == {"step": "done", "org": None}
    assert resumed == [("own", DEVICE)]


def test_an_admin_logs_the_organizations_subscription_in(sent: list[tuple[str, Any, Any]]) -> None:
    assert _run("--org", ORG, "--wait", "5")["step"] == "done"
    assert sent == [(PROGRAM_LOGIN, {"kind": creds.PROGRAM_KIND, "owner": ORG}, ORG)]


def test_without_the_organization_the_login_stays_the_owners_own(sent: list[tuple[str, Any, Any]]) -> None:
    assert _run("--wait", "5")["step"] == "done"
    assert sent == [(PROGRAM_LOGIN, {"kind": creds.PROGRAM_KIND}, None)]


def test_an_executor_that_answers_relay_missing_ends_the_command_at_once(
    sent: list[tuple[str, Any, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """DFXswiss/intern#787: the central executor without its model relay answers the organization's login `failed`
    `relay_missing`; the command fails at once with that reason and its next step (the real `finish`), never `waiting`
    until the request expires."""
    monkeypatch.setattr(
        creds, "wait", lambda _account, _prepared, _wait, _steps: {"step": "failed", "code": "relay_missing"}
    )
    monkeypatch.setattr(creds, "finish", devicereq.finish)
    with pytest.raises(PlatformError) as failed:
        _run("--org", ORG, "--wait", "120")
    shown = failed.value.to_json()
    assert (shown["error"], shown["failure"], shown["reason"], shown["request_id"]) == (
        "device_request_failed",
        "relay_missing",
        "relay_missing",
        "r1",
    )
    assert "model relay is not configured" in str(shown["next"])
    assert sent == [(PROGRAM_LOGIN, {"kind": creds.PROGRAM_KIND, "owner": ORG}, ORG)]


ROW = {"device_id": DEVICE, "kind": "platform", "can": [PROGRAM_LOGIN_PURPOSE], "online": True}


@pytest.mark.parametrize(
    ("features", "relay", "refused"),
    [
        (["login.program", "central.requests"], True, True),  # no relay announced: refused before anything is sent
        (["login.program", "central.relay"], True, False),
        (None, True, False),  # a hub that names no features: the device itself answers
        (["login.program"], False, False),  # another purpose of the organization: no relay needed
    ],
)
def test_the_organizations_device_without_its_relay_is_no_device(
    monkeypatch: pytest.MonkeyPatch, features: list[str] | None, relay: bool, refused: bool
) -> None:
    row = dict(ROW) if features is None else {**ROW, "features": features}
    account: Any = SimpleNamespace()
    monkeypatch.setattr(devicereq, "for_purpose", lambda _account, _purpose, *, org: ([row], DEVICE))
    monkeypatch.setattr(devicereq, "org_device_keys", lambda _account, _org, _device: (b"kem", b"sig"))
    if not refused:
        found = devicereq.org_serving_device(account, ORG, None, PROGRAM_LOGIN_PURPOSE, relay=relay)
        assert found == (DEVICE, (b"kem", b"sig"), [PROGRAM_LOGIN_PURPOSE])
        return
    with pytest.raises(PlatformError) as missing:
        devicereq.org_serving_device(account, ORG, None, PROGRAM_LOGIN_PURPOSE, relay=relay)
    shown = missing.value.to_json()
    assert (shown["error"], shown["reason"], shown["device_id"]) == ("no_device", "relay_missing", DEVICE)
    assert "has no model relay configured" in str(shown["next"])


def test_another_failure_names_no_reason() -> None:
    with pytest.raises(PlatformError) as failed:
        devicereq.finish({"id": "r1", "device": DEVICE}, {"step": "failed", "code": "timeout"})
    assert failed.value.fields == {"failure": "timeout", "request_id": "r1"}
    assert devicereq.response_body(PROGRAM_LOGIN, {"step": "failed", "code": "relay_missing"}) is not None
