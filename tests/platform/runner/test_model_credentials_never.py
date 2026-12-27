"""The runner never touches the model-access records of the family `google`; the family `openai` takes the first
program's path (ADR-1027; ADR-538 sections 1 to 4, rule E-62; owner decision of 2026-12-14).

Owner decision of 2026-12-14 (recorded in ADR-1027 and ADR-538 by PR-0): the second agent program runs exactly like the
first, and its credentials are handled exactly like the first program's. Its kinds `openai_api_key` and
`openai_subscription` are owner records under `CK`, which the runner opens and provisions like `anthropic_api_key` and
`claude_subscription` (`model.provision.CREDENTIAL_KINDS`, `SECRET_FIELDS`), whose subscription login it answers like
`claude.login` (`program.login`, `login.program_login`) and renews like the first program's logins
(`quota.program_renewal`). The family `google` (`antigravity-cli`) stays relay-only: `google_api_key` and
`google_subscription` are sealed only to the central executors' device keys (`agent_hub.model_credentials`); their
check (`model.check`) and subscription login go to a central executor only. A central executor is a runner process with
`CENTRAL_EXECUTOR=on` (ADR-538 step P2), so the code that opens, checks and stores such a record lives in the runner
package - but only in the modules of `CENTRAL_ONLY`, each of which refuses on any other device before it reads
anything. This net keeps it so:

- no other module of `agent_runner` (and none of the guest agent) names one of the family `google`'s kinds, the
  central request kind `model.check`, the hub's routes or table of the central records, or the announcements
  `credential.openai` / `credential.google`;
- the second program's kinds are records under the owner's `CK` that the runner opens like the first program's
  (`agent_runner.crypto.credential.KINDS`, `test_the_second_program_kinds_are_ck_records`);
- every handler of `central_models` refuses with `forbidden` on a device that is no central executor, before it
  fetches, opens or calls anything, and none of them is discovered by a runner device's request service; `model.login`
  is only that handler's - the login area handles the second program's login as its own kind `program.login`;
- the runner's closed lists hold the family `openai` exactly where the first program's kinds are (the kinds it
  provisions; of the kinds `credential.check` checks, `login.requests.CHECK_KINDS`, its subscription, as ADR-1027's
  amendment of 2026-12-14 names that path for both programs and ADR-1882's of 2026-12-27 builds it) and never the
  family `google`: the kinds it checks and provisions, the device requests it handles and the features it announces;
- `credential.check` of any other of these kinds (`UNCHECKED`) fails at once, before any credential is read or any
  provider called.
"""

from __future__ import annotations

import asyncio
import importlib
import pkgutil
import re
from pathlib import Path
from typing import Any

import pytest

import agent_runner
from agent_runner.central_models import handlers as central_handlers
from agent_runner.central_models import records as central_records
from agent_runner.crypto import credential as runner_credential
from agent_runner.login import program_login
from agent_runner.login import requests as login_requests
from agent_runner.model import provision
from agent_runner.sync import ws

ROOT = Path(__file__).resolve().parents[3]
CENTRAL_KINDS = ("google_api_key", "google_subscription")
"""The kinds that stay the central executor's (the relay-only family)."""
DIRECT_KINDS = ("openai_api_key", "openai_subscription")
"""The second program's kinds, handled like the first program's (owner decision of 2026-12-14)."""
UNCHECKED = ("openai_api_key", *CENTRAL_KINDS)
"""The kinds no `credential.check` takes: the central executor's, and the second program's API key, whose check is not
built."""
CK_KINDS = DIRECT_KINDS
"""The second agent program's kinds: records under the owner's `CK` like the first program's (owner decision of
2026-12-14)."""
REQUEST_KINDS = ("model.check", "model.login")
FORBIDDEN = re.compile(
    r"google_api_key|google_subscription|model\.check"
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
        *CENTRAL_KINDS,
        "model.check",
        "credential.openai",
        "/v1/device/model-credentials/",
        "hub.central_credential",
    ):
        assert FORBIDDEN.search(f'x = "{name}"'), name
    for name in DIRECT_KINDS:  # the second program's kinds are the runner's now (module docstring)
        assert not FORBIDDEN.search(f'x = "{name}"'), name


def test_the_closed_lists_of_the_runner_hold_only_the_direct_family() -> None:
    assert set(login_requests.CHECK_KINDS) == {"anthropic_api_key", "claude_subscription", "openai_subscription"}
    assert not set(UNCHECKED) & set(login_requests.CHECK_KINDS)
    for kind in CENTRAL_KINDS:
        assert kind not in runner_credential.KINDS
        assert all(kind not in kinds.values() for kinds in provision.CREDENTIAL_KINDS.values())
        assert kind not in provision.SECRET_FIELDS
    assert provision.CREDENTIAL_KINDS[provision.OPENAI] == {
        "api_key": "openai_api_key",
        "subscription": "openai_subscription",
    }
    assert {provision.SECRET_FIELDS[kind] for kind in DIRECT_KINDS} == {"key", "token"}
    assert provision.family_of("antigravity-cli") is None  # relay-only: no direct path
    assert not any(FORBIDDEN.search(feature) for feature in ws.FEATURES)


def test_the_second_program_kinds_are_ck_records() -> None:
    """The reader set of the second program's records is exactly the first program's: the runner opens them under the
    owner's `CK` like `anthropic_api_key` and `claude_subscription` (owner decision of 2026-12-14)."""
    for kind in CK_KINDS:
        assert kind in runner_credential.KINDS
        assert not FORBIDDEN.search(f'x = "{kind}"'), kind
    assert {"anthropic_api_key", "claude_subscription"} <= runner_credential.KINDS


def _handled_kinds() -> dict[str, Any]:
    kinds: dict[str, Any] = {}
    for info in pkgutil.iter_modules(agent_runner.__path__):
        name = f"agent_runner.{info.name}.requests"
        if not info.ispkg or importlib.util.find_spec(name) is None:
            continue
        kinds.update(getattr(importlib.import_module(name), "HANDLERS", {}))
    return kinds


def test_the_runner_handles_the_programs_login_and_no_central_request() -> None:
    handled = _handled_kinds()
    assert "credential.check" in handled  # the scan reaches the login area
    assert "model.check" not in handled
    assert "model.login" not in handled  # only the central handler's (`central_models.handlers`)
    assert handled["program.login"] is program_login.program_login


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


@pytest.mark.parametrize("kind", UNCHECKED)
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
    monkeypatch.setattr(login_requests, "AsyncClient", Client)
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
    flow = _Refused({"kind": "google_subscription"})
    asyncio.run(central_handlers.HANDLERS[request_kind](flow))  # type: ignore[arg-type]
    assert flow.answers == [({"step": "failed", "code": "forbidden"}, True)]
    assert touched == []
    for work in (
        lambda: asyncio.run(central_records.opened(flow.context, "o", "google_api_key")),
        lambda: central_records.open_record(flow.context, "o", "google_api_key", {}),
        lambda: central_records.executors(flow.context, []),
    ):
        with pytest.raises(central_records.NotCentral):
            work()
    assert set(central_handlers.HANDLERS) == set(REQUEST_KINDS)
    assert not (ROOT / "src" / "agent_runner" / "central_models" / "requests.py").exists()


@pytest.mark.parametrize("body", [{"kind": "google_subscription"}, {"kind": "openai_subscription", "x": 1}, {}])
def test_the_programs_login_refuses_every_other_body_before_it_reads_anything(body: dict[str, Any]) -> None:
    """`program.login` runs only `{kind: "openai_subscription"}`; any other body - the held family's kind too - fails
    at once, before any program starts or any record is touched, and never reaches the central handler."""
    flow = _Refused(body)
    asyncio.run(program_login.program_login(flow))  # type: ignore[arg-type]
    assert flow.answers == [({"step": "failed", "code": "upstream_error"}, True)]
    assert not any("google" in line for line in flow.context.log.lines)
