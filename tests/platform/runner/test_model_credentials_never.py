"""The runner never touches the model-access records of the families `openai` and `google` (ADR-1027; ADR-538
sections 1 to 4, rule E-62, owner decision 1 of 2026-12-12: no exception).

The kinds `openai_api_key`, `openai_subscription`, `google_api_key` and `google_subscription` are sealed only to the
central executors' device keys (`agent_hub.model_credentials`); their check (`model.check`) and subscription login
(`model.login`) go to a central executor only. The runner therefore has no code of them at all - it cannot open, check,
store, announce or provision one - and this net keeps it so:

- no module of `agent_runner` (and of the guest agent, which a runner provisions) names one of the kinds, the request
  kinds, the hub's routes or table of these records, or the announcement `credential.openai` an earlier draft added;
- the runner's closed lists stay without them: the credential record kinds it opens (`crypto.credential.KINDS`), the
  kinds `credential.check` checks (`login.requests.CHECK_KINDS`), the kinds it provisions
  (`model.provision.CREDENTIAL_KINDS`, `SECRET_FIELDS`), the device requests it handles (every area's
  `requests.HANDLERS`) and the features it announces (`sync.ws.FEATURES`);
- `credential.check` of such a kind fails at once, before any credential is read or any provider called.
"""

from __future__ import annotations

import asyncio
import importlib
import pkgutil
import re
from pathlib import Path
from typing import Any

import httpx
import pytest

import agent_runner
from agent_runner.crypto import credential as runner_credential
from agent_runner.login import requests as login_requests
from agent_runner.model import provision
from agent_runner.sync import ws

ROOT = Path(__file__).resolve().parents[3]
KINDS = ("openai_api_key", "openai_subscription", "google_api_key", "google_subscription")
REQUEST_KINDS = ("model.check", "model.login")
FORBIDDEN = re.compile(
    r"openai_api_key|openai_subscription|google_api_key|google_subscription|model\.check|model\.login"
    r"|model-credentials|central_credential|credential\.openai|credential\.google|model_credentials"
)
PACKAGES = ("agent_runner", "agent_guest")


def _sources() -> list[Path]:
    return sorted(path for package in PACKAGES for path in (ROOT / "src" / package).rglob("*.py"))


def test_no_runner_or_guest_module_names_these_records() -> None:
    found = [
        f"{path.relative_to(ROOT)}:{number}"
        for path in _sources()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if FORBIDDEN.search(line)
    ]
    assert found == []


def test_the_scan_finds_a_mention() -> None:
    """The pattern of the net matches every name it guards (so an empty finding means something)."""
    for name in (
        *KINDS,
        *REQUEST_KINDS,
        "credential.openai",
        "/v1/device/model-credentials/",
        "hub.central_credential",
    ):
        assert FORBIDDEN.search(f'x = "{name}"'), name


def test_the_closed_lists_of_the_runner_stay_without_them() -> None:
    for kind in KINDS:
        assert kind not in runner_credential.KINDS
        assert kind not in login_requests.CHECK_KINDS
        assert kind not in provision.CREDENTIAL_KINDS.values()
        assert kind not in provision.SECRET_FIELDS
    assert not any(FORBIDDEN.search(feature) for feature in ws.FEATURES)


def _handled_kinds() -> set[str]:
    kinds: set[str] = set()
    for info in pkgutil.iter_modules(agent_runner.__path__):
        name = f"agent_runner.{info.name}.requests"
        if not info.ispkg or importlib.util.find_spec(name) is None:
            continue
        kinds |= set(getattr(importlib.import_module(name), "HANDLERS", {}))
    return kinds


def test_the_runner_handles_no_such_device_request() -> None:
    handled = _handled_kinds()
    assert "credential.check" in handled  # the scan reaches the login area
    assert not set(REQUEST_KINDS) & handled


class _Log:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def write(self, text: str) -> None:
        self.lines.append(text)

    def flush(self) -> None:
        return None


class _Flow:
    """The parts of a request flow `credential_check` reads (`agent_runner.requests.service.Flow`)."""

    def __init__(self, body: dict[str, Any]) -> None:
        self.id = "request-1"
        self.user = "user-1"
        self.body = body
        self.context = type("Context", (), {"log": _Log(), "config": None})()
        self.answers: list[tuple[dict[str, Any], bool]] = []

    async def respond(self, body: dict[str, Any], *, final: bool, to: Any = None) -> None:
        self.answers.append((body, final))


@pytest.mark.parametrize("kind", KINDS)
def test_a_check_of_such_a_kind_is_refused_before_any_credential(kind: str, monkeypatch: Any) -> None:
    """Even a `credential.check` that names such a kind (the hub never routes one to a runner; only a forged body
    inside the sealed envelope could) fails at once: the runner opens no record and calls no provider."""
    touched: list[str] = []

    def opened(*_args: Any) -> Any:
        touched.append("opened")
        raise AssertionError("no record is opened")

    class Client:
        def __init__(self, **_options: Any) -> None:
            touched.append("provider")

    monkeypatch.setattr(login_requests, "opened", opened)
    monkeypatch.setattr(httpx, "AsyncClient", Client)
    flow = _Flow({"kind": kind})
    asyncio.run(login_requests.credential_check(flow))  # type: ignore[arg-type]
    assert flow.answers == [({"step": "failed", "code": "upstream_error"}, True)]
    assert touched == []
    assert not any(kind in line for line in flow.context.log.lines)
