"""U-RUN-login (checks): `credential.check` against the model double's `count_tokens` (per credential kind)
and a fake of the second program's usage endpoint, and `mailbox.check` against the mail double's IMAPS (05-runner.md
section 11, `contracts/requests/`); answers never hold a secret."""

from __future__ import annotations

import copy
import imaplib
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_cli.account_login import Mailbox
from agent_doubles.model.access import Access
from agent_doubles.model.scenario import parse_scenario
from agent_doubles.model.server import ModelDouble
from agent_runner.config import PROGRAM_USAGE_URL
from agent_runner.login import requests as login_requests
from agent_runner.quota import reader

from ..credentials.kit import Env
from .conftest import Login, Run, mailbox_body, run_request

API_KEY = "test-api-key-run13"  # not a secret: the model double only compares it
SUB_TOKEN = "test-subscription-token-run13"
PROGRAM_TOKEN = "test-program-token-run13"
PROGRAM_REFRESH = "test-program-refresh-run13"
PROGRAM_ACCOUNT = "test-program-account-run13"
SECRETS = (API_KEY, SUB_TOKEN, PROGRAM_TOKEN, PROGRAM_REFRESH, PROGRAM_ACCOUNT, "mailbox-password")
PROGRAM = "openai_subscription"
RECORDS: dict[str, dict[str, Any]] = {
    "anthropic_api_key": {"key": API_KEY},
    "claude_subscription": {"token": SUB_TOKEN, "email": None, "kind": "setup_token"},
    PROGRAM: {
        "token": PROGRAM_TOKEN,
        "refresh_token": PROGRAM_REFRESH,
        "account_id": PROGRAM_ACCOUNT,
        "expires_at": "2026-12-01T00:00:00.000Z",
        "kind": "oauth_login",
    },
}
"""A stored credential of every kind `credential.check` takes; the second program's access token ran out by its own
date, which the check neither reads nor repairs."""
KINDS = tuple(RECORDS)
SECRET_FIELD = {"anthropic_api_key": "key", "claude_subscription": "token", PROGRAM: "token"}


@pytest.fixture
def model() -> Iterator[Callable[[Access], ModelDouble]]:
    started: list[ModelDouble] = []

    def start(access: Access) -> ModelDouble:
        double = ModelDouble(
            parse_scenario(
                {"name": "run13-check", "steps": [{"reply": {"content": [{"type": "text", "text": "ok"}]}}]}
            ),
            access=access,
        ).start()
        started.append(double)
        return double

    yield start
    for double in started:
        double.stop()


def _check(dsn: str, tmp_path: Path, body: dict[str, Any], expected: dict[str, Any], **kw: Any) -> None:
    """The one answer of a check, without a secret; the stored records are the same afterwards and nothing is
    reported to the hub: a check renews, writes and measures nothing."""
    before: list[dict[Any, Any]] = []

    async def check(run: Run) -> None:
        await run.settle()
        assert run.bodies() == [expected]
        assert run.finals(run.root) == [True]
        run.secrets_absent(*SECRETS)
        assert run.env.hub.records == before[0]
        assert await run.env.rows("SELECT item_kind FROM runner.outbox WHERE item_kind = 'quota'") == []

    def keep(env: Env) -> None:
        before.append(copy.deepcopy(env.hub.records))

    run_request(dsn, tmp_path, kw.pop("kind", "credential.check"), body, check, before=keep, **kw)


class Provider:
    """The provider of a kind: the model double, or the second program's usage endpoint; `requests` is what it got."""

    def __init__(self, kind: str, model: Callable[[Access], ModelDouble], patch: pytest.MonkeyPatch) -> None:
        self.kind = kind
        self.config: dict[str, Any] = {}
        self.seen: list[httpx.Request] = []
        self.answer: Callable[[httpx.Request], httpx.Response] = self._usage
        if kind == PROGRAM:
            transport = httpx.MockTransport(self._program)
            patch.setattr(reader, "default_client", lambda: httpx.AsyncClient(transport=transport))
        else:
            access = Access("api_key", API_KEY) if kind == "anthropic_api_key" else Access("subscription", SUB_TOKEN)
            self.double = model(access)
            self.config["model_upstream_anthropic"] = self.double.url

    def _program(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        return self.answer(request)

    def _usage(self, request: httpx.Request) -> httpx.Response:
        sent = (request.headers["authorization"], request.headers["chatgpt-account-id"])
        if sent != (f"Bearer {PROGRAM_TOKEN}", PROGRAM_ACCOUNT):
            return httpx.Response(401, json={"detail": "Unauthorized"})
        return httpx.Response(200, json={"rate_limit": {"allowed": True}})

    def requests(self) -> list[tuple[str, str]]:
        if self.kind == PROGRAM:
            return [(request.method, str(request.url)) for request in self.seen]
        return [("POST", entry["path"]) for entry in self.double.journal.records()]

    def expected(self) -> tuple[str, str]:
        if self.kind == PROGRAM:
            return "GET", PROGRAM_USAGE_URL
        return "POST", "/v1/messages/count_tokens"


@pytest.fixture
def provider(model: Callable[[Access], ModelDouble], monkeypatch: pytest.MonkeyPatch) -> Callable[[str], Provider]:
    return lambda kind: Provider(kind, model, monkeypatch)


@pytest.mark.parametrize("kind", KINDS)
def test_a_valid_credential_is_reported_valid(
    store_dsn: str, tmp_path: Path, provider: Callable[[str], Provider], kind: str
) -> None:
    asked = provider(kind)
    _check(
        store_dsn,
        tmp_path,
        {"kind": kind},
        {"step": "done", "valid": True},
        records={kind: RECORDS[kind]},
        config=asked.config,
    )
    assert asked.requests() == [asked.expected()]
    if kind != PROGRAM:
        assert asked.double.journal.records()[0]["body"]["model"] == login_requests.CHECK_MODEL


@pytest.mark.parametrize("kind", KINDS)
def test_a_refused_credential_is_reported_not_valid(
    store_dsn: str, tmp_path: Path, provider: Callable[[str], Provider], kind: str
) -> None:
    """One request, no second one with a renewed login: also a login with a refresh token is only reported."""
    asked = provider(kind)
    _check(
        store_dsn,
        tmp_path,
        {"kind": kind},
        {"step": "done", "valid": False},
        records={kind: {**RECORDS[kind], SECRET_FIELD[kind]: "test-wrong-secret"}},
        config=asked.config,
    )
    assert asked.requests() == [asked.expected()]


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(403, text="<html>challenge</html>"),
        httpx.Response(429, json={"detail": "slow down"}),
        httpx.Response(302, headers={"location": "https://example.com/"}),
    ],
    ids=["403-page", "429", "302"],
)
def test_an_answer_that_says_nothing_about_the_second_programs_login_is_no_verdict(
    store_dsn: str, tmp_path: Path, provider: Callable[[str], Provider], answer: httpx.Response
) -> None:
    asked = provider(PROGRAM)
    asked.answer = lambda _request: answer
    _check(
        store_dsn,
        tmp_path,
        {"kind": PROGRAM},
        {"step": "failed", "code": "upstream_error"},
        records={PROGRAM: RECORDS[PROGRAM]},
    )
    assert asked.requests() == [asked.expected()]


def test_the_catalog_default_model_is_used_for_the_probe(
    store_dsn: str, tmp_path: Path, model: Callable[[Access], ModelDouble]
) -> None:
    catalog = tmp_path / "catalog.json"
    catalog.write_text(
        json.dumps(
            {
                "version": 1,
                "access": {
                    "platform": {"default": "p/m", "allowed": ["p/m"], "providers_allowed": []},
                    "api_key": {"default": "claude-check-model", "allowed": ["claude-check-model"]},
                    "subscription": {"default": None, "allowed": []},
                },
                "models": {
                    "p/m": {"context_window": 1000, "max_output": 100},
                    "claude-check-model": {"context_window": 1000, "max_output": 100},
                },
            }
        )
    )
    double = model(Access("api_key", API_KEY))
    _check(
        store_dsn,
        tmp_path,
        {"kind": "anthropic_api_key"},
        {"step": "done", "valid": True},
        records={"anthropic_api_key": {"key": API_KEY}},
        config={"model_upstream_anthropic": double.url, "model_catalog": catalog},
    )
    assert [e["body"]["model"] for e in double.journal.records() if e["path"].endswith("count_tokens")] == [
        "claude-check-model"
    ]


def test_an_unreadable_catalog_falls_back_to_the_probe_model(
    store_dsn: str, tmp_path: Path, model: Callable[[Access], ModelDouble]
) -> None:
    broken = tmp_path / "broken.json"
    broken.write_text("{")
    double = model(Access("api_key", API_KEY))
    _check(
        store_dsn,
        tmp_path,
        {"kind": "anthropic_api_key"},
        {"step": "done", "valid": True},
        records={"anthropic_api_key": {"key": API_KEY}},
        config={"model_upstream_anthropic": double.url, "model_catalog": broken},
    )


def _failed(code: str) -> dict[str, Any]:
    return {"step": "failed", "code": code}


@pytest.mark.parametrize(("kind", "code"), [("mailbox", "upstream_error"), ("github", "forbidden")])
def test_a_check_of_another_kind_is_refused(store_dsn: str, tmp_path: Path, kind: str, code: str) -> None:
    """No other kind is checked; `github` only by the central executor (ADR-3819), which this device is not."""
    _check(store_dsn, tmp_path, {"kind": kind}, _failed(code))


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("case", ["field", "no_record", "no_secret", "unreachable", "other_status"])
def test_credential_check_failures(
    store_dsn: str, tmp_path: Path, provider: Callable[[str], Provider], case: str, kind: str
) -> None:
    asked = provider(kind)
    body, records, code = {"kind": kind}, {kind: RECORDS[kind]}, "upstream_error"
    if case == "field":
        body["x"] = "1"
    elif case == "no_record":
        records, code = {}, "credential_missing"
    elif case == "no_secret":
        secret = SECRET_FIELD[kind]
        records = {kind: {name: value for name, value in RECORDS[kind].items() if name != secret}}
        code = "credential_missing"
    elif case == "unreachable":
        asked.config.clear()  # the closed port of `run_request`
        asked.answer = _unreachable
        code = "upstream_unreachable"
    else:
        asked.answer = lambda _request: httpx.Response(500, text="down")
        if kind != PROGRAM:
            asked.config["model_upstream_anthropic"] += "/elsewhere"
    _check(store_dsn, tmp_path, body, _failed(code), records=records, config=asked.config)


def _unreachable(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused", request=request)


# --- mailbox.check -------------------------------------------------------------------------------------------------


def test_a_working_mailbox_is_reported_valid(store_dsn: str, tmp_path: Path, doubles: Callable[..., Login]) -> None:
    login = doubles()
    _check(
        store_dsn,
        tmp_path,
        {},
        {"step": "done", "valid": True},
        kind="mailbox.check",
        records={"mailbox": mailbox_body(login)},
    )


def test_a_refused_mailbox_login_is_reported_not_valid(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login]
) -> None:
    login = doubles()
    _check(
        store_dsn,
        tmp_path,
        {},
        {"step": "done", "valid": False},
        kind="mailbox.check",
        records={"mailbox": mailbox_body(login, password="test-wrong-password")},
    )


def test_an_unreachable_mailbox_is_upstream_unreachable(store_dsn: str, tmp_path: Path) -> None:
    body = {"imap_host": "127.0.0.1", "imap_port": 9, "imap_user": "u", "imap_password": "p", "email": "u@x.test"}
    _check(
        store_dsn,
        tmp_path,
        {},
        {"step": "failed", "code": "upstream_unreachable"},
        kind="mailbox.check",
        records={"mailbox": body},
    )


def test_a_mailbox_sent_with_the_request_is_checked(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login]
) -> None:
    # ADR-099 section 9: any mailbox of the store, sealed to the device inside the request; no stored record needed
    login = doubles()
    _check(
        store_dsn,
        tmp_path,
        {"mailbox": {**mailbox_body(login), "name": "signup", "use": {"wgs": []}}},
        {"step": "done", "valid": True},
        kind="mailbox.check",
    )


@pytest.mark.parametrize("mailbox", [{"imap_host": "x"}, "not a mailbox"])
def test_a_malformed_mailbox_of_the_request_is_refused(store_dsn: str, tmp_path: Path, mailbox: Any) -> None:
    _check(
        store_dsn,
        tmp_path,
        {"mailbox": mailbox},
        {"step": "failed", "code": "upstream_error"},
        kind="mailbox.check",
    )


@pytest.mark.parametrize(
    ("body", "records", "code"), [({"x": 1}, {}, "upstream_error"), ({}, {}, "credential_missing")]
)
def test_mailbox_check_refusals(
    store_dsn: str, tmp_path: Path, body: dict[str, Any], records: dict[str, Any], code: str
) -> None:
    _check(store_dsn, tmp_path, body, {"step": "failed", "code": code}, kind="mailbox.check", records=records)


class FakeImap:
    def __init__(self, list_status: str, logout_error: bool) -> None:
        self.list_status = list_status
        self.logout_error = logout_error
        self.logged_out = False

    def login(self, user: str, password: str) -> None:
        assert (user, password) == ("u", "p")

    def list(self) -> tuple[str, list[bytes]]:
        return self.list_status, []

    def logout(self) -> None:
        self.logged_out = True
        if self.logout_error:
            raise imaplib.IMAP4.error("bye")


def test_a_failed_list_is_upstream_error_and_logout_errors_are_ignored() -> None:
    box = Mailbox(host="h", user="u", password="p", port=993)
    made: list[FakeImap] = []

    def factory(status: str, error: bool) -> Callable[..., FakeImap]:
        def make(*_a: object, **_k: object) -> FakeImap:
            made.append(FakeImap(status, error))
            return made[-1]

        return make

    with pytest.raises(login_requests.Failed) as failed:
        login_requests.imap_login(box, factory("NO", True))
    assert failed.value.code == "upstream_error"
    assert login_requests.imap_login(box, factory("OK", False)) is True
    assert [m.logged_out for m in made] == [True, True]
