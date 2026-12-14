"""The runner never touches the model-access records of the family `google` (ADR-1027; ADR-538 sections 1 to 4, rule
E-62, owner decision 1 of 2026-12-12: no exception).

Since the owner decision of 2026-12-14 the second agent program's credentials (`openai_api_key`,
`openai_subscription`) are handled exactly like the first program's: records under the owner's `CK` that every device
the owner's `CK` reaches opens (`agent_runner.crypto.credential.KINDS`, `test_the_second_program_kinds_are_ck_records`).
The net below keeps the family `google` where it was.

The kinds `google_api_key` and `google_subscription` (and the rows of the family `openai` written before that decision)
are sealed only to the central executors' device keys (`agent_hub.model_credentials`); their check (`model.check`) and
subscription login
(`model.login`) go to a central executor only. A central executor is a runner process with `CENTRAL_EXECUTOR=on`
(ADR-538 step P2), so the code that opens, checks and stores such a record lives in the runner package - but only in
the modules of `CENTRAL_ONLY`, each of which refuses on any other device before it reads anything. A runner device
cannot open, check, store, announce or provision one, and this net keeps it so:

- no other module of `agent_runner` (and none of the guest agent, which a runner provisions) names one of the kinds,
  the request kinds, the hub's routes or table of these records, or the announcement `credential.openai` an earlier
  draft added;
- every handler of `central_models` refuses with `forbidden` on a device that is no central executor, before it
  fetches, opens or calls anything, and none of them is discovered by a runner device's request service;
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
from agent_runner.central_models import handlers as central_handlers
from agent_runner.central_models import records as central_records
from agent_runner.crypto import credential as runner_credential
from agent_runner.login import requests as login_requests
from agent_runner.model import provision
from agent_runner.sync import ws

ROOT = Path(__file__).resolve().parents[3]
KINDS = ("google_api_key", "google_subscription")
CK_KINDS = ("openai_api_key", "openai_subscription")
"""The second agent program's kinds: records under the owner's `CK` like the first program's (owner decision of
2026-12-14)."""
REQUEST_KINDS = ("model.check", "model.login")
FORBIDDEN = re.compile(
    r"google_api_key|google_subscription|model\.check|model\.login"
    r"|model-credentials|central_credential|credential\.openai|credential\.google|model_credentials"
)
PACKAGES = ("agent_runner", "agent_guest")
CENTRAL_ONLY = (
    "src/agent_runner/central_models/",
    "src/agent_runner/crypto/central_credential.py",
    "src/agent_runner/relay/",
)
"""The modules that run only in a central executor (`CENTRAL_EXECUTOR=on`): the check, login and opening of these
records (`central_models`), the copy of their form (`crypto.central_credential`, which holds no key) and the central
model relay of ADR-538 step P3, into which ADR-1027 registers the families `openai` and `google`. Nothing else joins
this list."""


def _sources() -> list[Path]:
    paths = (path for package in PACKAGES for path in (ROOT / "src" / package).rglob("*.py"))
    return sorted(path for path in paths if not path.relative_to(ROOT).as_posix().startswith(CENTRAL_ONLY))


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


def test_the_second_program_kinds_are_ck_records() -> None:
    """The reader set of the second program's records is exactly the first program's: the runner opens them under the
    owner's `CK` like `anthropic_api_key` and `claude_subscription` (owner decision of 2026-12-14)."""
    for kind in CK_KINDS:
        assert kind in runner_credential.KINDS
        assert not FORBIDDEN.search(f'x = "{kind}"'), kind
    assert {"anthropic_api_key", "claude_subscription"} <= runner_credential.KINDS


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


class _Refused(_Flow):
    """A flow on a runner device: its context has no `CENTRAL_EXECUTOR`."""

    def __init__(self, body: dict[str, Any]) -> None:
        super().__init__(body)
        self.context.config = type("Config", (), {"central_executor": False})()
        self.context.model_logins = None


@pytest.mark.parametrize("request_kind", REQUEST_KINDS)
def test_the_central_handlers_refuse_on_a_runner_device(request_kind: str, monkeypatch: Any) -> None:
    """The central part of the runner package refuses on a runner device before it fetches, opens or calls."""
    touched: list[str] = []

    async def fetch(*_args: Any) -> None:
        touched.append("fetch")

    monkeypatch.setattr(central_records, "fetch", fetch)
    flow = _Refused({"kind": "openai_subscription"})
    asyncio.run(central_handlers.HANDLERS[request_kind](flow))  # type: ignore[arg-type]
    assert flow.answers == [({"step": "failed", "code": "forbidden"}, True)]
    assert touched == []
    for work in (
        lambda: asyncio.run(central_records.opened(flow.context, "o", "openai_api_key")),
        lambda: central_records.open_record(flow.context, "o", "openai_api_key", {}),
        lambda: central_records.executors(flow.context, []),
    ):
        with pytest.raises(central_records.NotCentral):
            work()
    assert set(central_handlers.HANDLERS) == set(REQUEST_KINDS)
    assert not (ROOT / "src" / "agent_runner" / "central_models" / "requests.py").exists()
