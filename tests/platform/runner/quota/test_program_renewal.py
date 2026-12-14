"""U-RUN-quota: the renewal of the second agent program's subscription login (`quota.program_renewal`; owner decision of
2026-12-14: renewed like the first program's logins - one renewing party, the refresh token rotates).

The owner's record (`credentials.cache`) is a fake in memory; the token endpoint is an `httpx.MockTransport` that
answers what the pinned program's token endpoint answers (openai/codex tag `rust-v0.166.0`,
`codex-rs/login/src/auth/manager.rs` lines 1705-1792).
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_runner.config import DEFAULT_OPENAI_OAUTH_CLIENT_ID, DEFAULT_OPENAI_TOKEN_URL
from agent_runner.credentials import cache
from agent_runner.login.program_login import PROGRAM_REFRESH_AGE
from agent_runner.quota import program_renewal, renewal
from agent_runner.sessions.records import time_text
from agent_runner.sync.http import HubTransportError

OWNER = "01930001-0000-7000-8000-0000000000aa"
OTHER = "01930001-0000-7000-8000-0000000000bb"
NOW = 1_000_000.0
EXP = 4_102_444_800


def jwt(payload: dict[str, Any]) -> str:
    raw = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    return f"e30.{raw}.sig"


def login(expires: float = NOW + 60, **changes: Any) -> dict[str, Any]:
    return {
        "token": "old-access",
        "refresh_token": "old-refresh",
        "account_id": "acct-1",
        "expires_at": time_text(expires),
        "kind": "oauth_login",
        **changes,
    }


class Log:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def write(self, text: str) -> None:
        self.lines.append(text)

    def flush(self) -> None:
        return None


class Records:
    """The owner's `openai_subscription` records as `credentials.cache` serves and stores them."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, bodies: dict[str, dict[str, Any]]) -> None:
        self.bodies = bodies
        self.versions = dict.fromkeys(bodies, 1)
        self.writes: list[tuple[str, dict[str, Any], str | None]] = []
        self.fail: Exception | None = None
        records = self

        @asynccontextmanager
        async def opened(_context: Any, owner: str, kind: str) -> AsyncIterator[dict[str, Any]]:
            assert kind == "openai_subscription"
            if owner not in records.bodies:
                raise cache.CredentialUnavailable("missing")
            yield dict(records.bodies[owner])

        async def current_slot(_context: Any, owner: str, kind: str) -> tuple[int, str]:
            return records.versions[owner], "record-1"

        async def put(
            context: Any, owner: str, kind: str, body: dict[str, Any], request_id: str | None, *, slot: Any = None
        ) -> int:
            assert kind == "openai_subscription"
            if records.fail is not None:
                raise records.fail
            if slot is not None:
                _version, _id, body = await slot()
            records.writes.append((owner, dict(body), request_id))
            records.bodies[owner] = dict(body)
            records.versions[owner] += 1
            return records.versions[owner]

        monkeypatch.setattr(cache, "opened", opened)
        monkeypatch.setattr(cache, "current_slot", current_slot)
        monkeypatch.setattr(cache, "put", put)


def renewer(answers: list[httpx.Response], seen: list[httpx.Request]) -> program_renewal.ProgramRenewer:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answers.pop(0)

    context = SimpleNamespace(log=Log(), config=SimpleNamespace(openai_token_url=DEFAULT_OPENAI_TOKEN_URL))
    return program_renewal.ProgramRenewer(
        context=context, client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )


def desired(*owners: str) -> dict[str, Any]:
    return {"quota_poll_owners": list(owners)}


def test_a_due_login_is_renewed_with_the_programs_grant_and_the_rotated_token_is_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    records = Records(monkeypatch, {OWNER: login()})
    seen: list[httpx.Request] = []
    new = jwt({"exp": EXP})
    found = renewer([httpx.Response(200, json={"access_token": new, "refresh_token": "new-refresh"})], seen)
    asyncio.run(found.tick(desired(OWNER), NOW))
    [request] = seen
    assert str(request.url) == "https://auth.openai.com/oauth/token"
    assert json.loads(request.content) == {
        "grant_type": "refresh_token",
        "client_id": DEFAULT_OPENAI_OAUTH_CLIENT_ID,
        "refresh_token": "old-refresh",
    }
    [(owner, body, request_id)] = records.writes
    assert (owner, request_id) == (OWNER, None)  # a renewal: no request (`renewal: true`)
    assert body == {
        "token": new,
        "refresh_token": "new-refresh",
        "account_id": "acct-1",
        "expires_at": time_text(EXP),
        "kind": "oauth_login",
    }
    text = "".join(found.context.log.lines)
    for secret in ("old-refresh", "new-refresh", new):
        assert secret not in text


def test_only_the_owners_this_device_measures_are_renewed(monkeypatch: pytest.MonkeyPatch) -> None:
    """One renewing party: an owner the hub does not name for this device is never renewed here."""
    Records(monkeypatch, {OWNER: login(), OTHER: login()})
    seen: list[httpx.Request] = []
    found = renewer([httpx.Response(200, json={"access_token": "a"})], seen)
    asyncio.run(found.tick(desired(OWNER), NOW))
    assert len(seen) == 1
    assert json.loads(seen[0].content)["refresh_token"] == "old-refresh"
    asyncio.run(found.tick(desired(), NOW))
    assert len(seen) == 1


@pytest.mark.parametrize(
    "body",
    [
        login(expires=NOW + renewal.RENEW_BEFORE_S + 60),  # not due yet
        login(kind="setup_token"),
        {k: v for k, v in login().items() if k != "refresh_token"},
    ],
)
def test_a_login_that_is_not_due_or_not_renewable_is_left_alone(
    monkeypatch: pytest.MonkeyPatch, body: dict[str, Any]
) -> None:
    records = Records(monkeypatch, {OWNER: body})
    seen: list[httpx.Request] = []
    asyncio.run(renewer([], seen).tick(desired(OWNER), NOW))
    assert seen == []
    assert records.writes == []


def test_a_missing_record_is_no_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    Records(monkeypatch, {})
    seen: list[httpx.Request] = []
    found = renewer([], seen)
    asyncio.run(found.tick(desired(OWNER), NOW))
    assert seen == []
    assert found.retry_at == {}


def test_a_dead_login_is_marked_for_a_new_login(monkeypatch: pytest.MonkeyPatch) -> None:
    records = Records(monkeypatch, {OWNER: login()})
    seen: list[httpx.Request] = []
    found = renewer([httpx.Response(400, json={"error": "invalid_grant"})], seen)
    asyncio.run(found.tick(desired(OWNER), NOW))
    [(_owner, body, request_id)] = records.writes
    assert request_id is None
    assert "token" not in body
    assert "refresh_token" not in body
    assert body["relogin"] == "renewal_refused"
    assert body["account_id"] == "acct-1"


def test_a_refused_token_that_another_renewal_replaced_is_not_marked(monkeypatch: pytest.MonkeyPatch) -> None:
    records = Records(monkeypatch, {OWNER: login()})
    seen: list[httpx.Request] = []
    found = renewer([httpx.Response(401, json={"error": "invalid_grant"})], seen)

    async def run() -> bool:
        records.bodies[OWNER]["refresh_token"] = "newer"  # a newer login meanwhile
        return await found._refused(OWNER, login(), NOW)

    assert asyncio.run(run()) is False
    assert records.writes == []


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(500, json={}),
        httpx.Response(200, json={"refresh_token": "r"}),  # no access token
        httpx.Response(200, json={"access_token": "a", "refresh_token": "two words"}),
        httpx.Response(200, content=b"not json"),
    ],
)
def test_any_other_answer_is_tried_again_later(monkeypatch: pytest.MonkeyPatch, answer: httpx.Response) -> None:
    records = Records(monkeypatch, {OWNER: login()})
    seen: list[httpx.Request] = []
    found = renewer([answer], seen)
    asyncio.run(found.tick(desired(OWNER), NOW))
    assert records.writes == []
    assert found.retry_at[OWNER] == NOW + renewal.RETRY_S
    asyncio.run(found.tick(desired(OWNER), NOW + 1))
    assert len(seen) == 1  # not before the retry time


def test_a_failed_write_keeps_the_rotated_token_and_writes_it_before_asking_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The provider rotated the refresh token: the new body exists nowhere else, so the next tick writes it and never
    calls the token endpoint with the old, revoked refresh token."""
    records = Records(monkeypatch, {OWNER: login()})
    records.fail = HubTransportError("hub_unreachable")
    seen: list[httpx.Request] = []
    found = renewer([httpx.Response(200, json={"access_token": "a2", "refresh_token": "r2"})], seen)
    asyncio.run(found.tick(desired(OWNER), NOW))
    assert records.writes == []
    assert OWNER in found.unwritten
    records.fail = None
    asyncio.run(found.tick(desired(OWNER), NOW + renewal.RETRY_S))
    assert len(seen) == 1
    [(_owner, body, _request)] = records.writes
    assert (body["token"], body["refresh_token"]) == ("a2", "r2")
    assert found.unwritten == {}


def test_the_renewed_body_of_an_answer() -> None:
    body = login(relogin="x")
    found = program_renewal.renewed(body, {"access_token": "opaque"}, NOW)
    assert found is not None
    assert found["refresh_token"] == "old-refresh"  # an answer without a new one keeps the old one
    assert "relogin" not in found
    assert found["expires_at"] == time_text(NOW + PROGRAM_REFRESH_AGE)
    assert program_renewal.renewed(body, {"access_token": 5}, NOW) is None


def test_the_renewer_is_one_per_daemon() -> None:
    context = SimpleNamespace()
    assert program_renewal.renewer(context) is program_renewal.renewer(context)
