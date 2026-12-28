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

    def org_device(_account: Any, org: str, device: Any, purpose: str) -> tuple[str, Any, list[str]]:
        assert (org, device, purpose) == (ORG, None, PROGRAM_LOGIN_PURPOSE)
        return DEVICE, ("kem", "sig"), [purpose]

    def own_device(
        _account: Any, device: Any, purpose: str, *, assign: bool, feature: str | None
    ) -> tuple[str, Any, list[str]]:
        assert (device, purpose, assign, feature) == (None, PROGRAM_LOGIN_PURPOSE, True, None)
        return DEVICE, ("kem", "sig"), [purpose]

    def submit(
        _account: Any, target: Any, kind: str, body: Any, *, org: Any = None, slot: Any = None
    ) -> dict[str, Any]:
        assert slot is None  # `program login` names no subscription: every device takes it
        found.append((kind, body, org))
        return {"id": "r1", "kind": kind, "device": target[0], "keys": target[1]}

    monkeypatch.setattr(creds, "multi_agent_on", lambda _account: True)
    monkeypatch.setattr(creds, "org_serving_device", org_device)
    monkeypatch.setattr(creds, "serving_device", own_device)
    monkeypatch.setattr(creds, "loses_unnamed", lambda _account, _kind: False)  # tested in `test_subscriptions`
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
    """An organization without a subscription yet: the login first reads the organization's list for a record an older
    device would write anew (`orgsubs.losing_record`, its cases are `test_org_program_commands`'s), finds none and names
    none. The hub's view of the request does not name the record of the login, as an older hub's."""
    read: list[tuple[str, str]] = []

    def call(method: str, path: str) -> dict[str, Any]:
        read.append((method, path))
        return {"subscriptions": [], "records": [], "kas": None} if path == listed else {}

    listed = f"/v1/orgs/{ORG}/subscriptions?records=sealed&list=one"
    assert _run("--org", ORG, "--wait", "5", account=SimpleNamespace(call=call))["step"] == "done"
    assert sent == [(PROGRAM_LOGIN, {"kind": creds.PROGRAM_KIND, "owner": ORG}, ORG)]
    assert read == [("GET", listed), ("GET", "/v1/device-requests/r1")]


def test_without_the_organization_the_login_stays_the_owners_own(sent: list[tuple[str, Any, Any]]) -> None:
    assert _run("--wait", "5")["step"] == "done"
    assert sent == [(PROGRAM_LOGIN, {"kind": creds.PROGRAM_KIND}, None)]
