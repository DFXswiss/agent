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

from agent_platform import cli, creds
from agent_platform.devicereq import PROGRAM_LOGIN, PROGRAM_LOGIN_PURPOSE

ORG = "0193002d-0000-7000-8000-000000000042"
DEVICE = "0193002d-0000-7000-8000-0000000000d1"


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any, Any]]:
    found: list[tuple[str, Any, Any]] = []

    def org_device(_account: Any, org: str, device: Any, purpose: str) -> tuple[str, Any, list[str]]:
        assert (org, device, purpose) == (ORG, None, PROGRAM_LOGIN_PURPOSE)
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


def _run(*argv: str) -> dict[str, Any]:
    args = cli.build_parser().parse_args(["program", "login", *argv])
    context = SimpleNamespace(environ={}, read_stdin=lambda: "")
    return creds.program_login(SimpleNamespace(), args, context)  # type: ignore[arg-type]


def test_an_admin_logs_the_organizations_subscription_in(sent: list[tuple[str, Any, Any]]) -> None:
    assert _run("--org", ORG, "--wait", "5")["step"] == "done"
    assert sent == [(PROGRAM_LOGIN, {"kind": creds.PROGRAM_KIND, "owner": ORG}, ORG)]


def test_without_the_organization_the_login_stays_the_owners_own(sent: list[tuple[str, Any, Any]]) -> None:
    assert _run("--wait", "5")["step"] == "done"
    assert sent == [(PROGRAM_LOGIN, {"kind": creds.PROGRAM_KIND}, None)]
