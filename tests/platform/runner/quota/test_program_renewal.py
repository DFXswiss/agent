"""U-RUN-quota: the renewal of the second agent program's subscription login (`quota.program_renewal`; owner decision of
2026-12-14: renewed exactly like the first program's logins, `quota.renewal` - one renewing party, store first, a write
pinned to the replaced refresh token, never a rotation without the write path).

The owner's record (`credentials.cache`: fetch, open, seal, the renewal write) and the pending row
(`runner.credential_renewal`) are fakes in memory; the token endpoint is an `httpx.MockTransport` that answers what the
pinned program's token endpoint answers (openai/codex tag `rust-v0.166.0`, `codex-rs/login/src/auth/manager.rs`
lines 1705-1792).
"""

from __future__ import annotations

import asyncio
import base64
import json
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
API = {"subscriptions": {"api": program_renewal.RENEWAL_API}}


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


def record(version: int, body: dict[str, Any]) -> dict[str, Any]:
    """A fake sealed record: its header and, in place of the ciphertext, the body."""
    return {"header": {"id": "record-1", "version": version}, "body": dict(body)}


class Log:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def write(self, text: str) -> None:
        self.lines.append(text)

    def flush(self) -> None:
        return None


class Hub:
    """The owner's records at the hub, the device's pending rows and every step, in order."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, bodies: dict[str, dict[str, Any]]) -> None:
        self.records = {owner: record(1, body) for owner, body in bodies.items()}
        self.rows: dict[str, program_renewal.Pending] = {}
        self.steps: list[str] = []
        self.fail: Exception | None = None
        self.conflict_with: dict[str, Any] | None = None
        self.epoch = 1
        """The owner's newest `CK` epoch: the device seals under it, the hub refuses an older one (`epoch_stale`)."""
        self.rotate_on_put = False
        """Rotate the key once, between a seal and its write."""
        hub = self

        async def fetch(_context: Any, owner: str, kind: str) -> dict[str, Any] | None:
            assert kind == "openai_subscription"
            return hub.records.get(owner)

        async def open_record(_context: Any, owner: str, kind: str, found: Any) -> dict[str, Any]:
            return dict(found["body"])

        async def seal(_context: Any, owner: str, kind: str, record_id: str, *, version: int, body: Any) -> Any:
            hub.steps.append(f"seal {version + 1}")
            return {"header": {"id": record_id, "version": version + 1, "epoch": hub.epoch}, "body": dict(body)}

        async def put_renewal(_context: Any, owner: str, kind: str, sealed: Any, expected: int) -> int | None:
            hub.steps.append(f"put {expected}")
            if hub.fail is not None:
                raise hub.fail
            if hub.rotate_on_put:
                hub.rotate_on_put = False
                hub.epoch += 1
            if sealed["header"]["epoch"] < hub.epoch:  # checked before the version, as the hub does
                raise cache.CredentialUnavailable("refused", "epoch_stale")
            if hub.conflict_with is not None:  # another write reached the hub first
                hub.records[owner] = record(hub.records[owner]["header"]["version"] + 1, hub.conflict_with)
                hub.conflict_with = None
            current = hub.records[owner]["header"]["version"]
            if current != expected:
                return None
            hub.records[owner] = {"header": dict(sealed["header"]), "body": dict(sealed["body"])}
            return expected + 1

        async def pending(_context: Any, owner: str) -> program_renewal.Pending | None:
            return hub.rows.get(owner)

        async def keep(_context: Any, item: program_renewal.Pending) -> None:
            hub.steps.append("keep")
            hub.rows[item.owner] = item

        async def drop(_context: Any, owner: str, reason: str) -> None:
            hub.steps.append(f"drop {reason}")
            hub.rows.pop(owner, None)

        monkeypatch.setattr(cache, "fetch", fetch)
        monkeypatch.setattr(cache, "open_record", open_record)
        monkeypatch.setattr(cache, "seal", seal)
        monkeypatch.setattr(cache, "put_renewal", put_renewal)
        monkeypatch.setattr(program_renewal, "pending", pending)
        monkeypatch.setattr(program_renewal, "_keep", keep)
        monkeypatch.setattr(program_renewal, "_drop", drop)

    def body(self, owner: str = OWNER) -> dict[str, Any]:
        return dict(self.records[owner]["body"])


def renewer(answers: list[httpx.Response], seen: list[httpx.Request]) -> program_renewal.ProgramRenewer:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answers.pop(0)

    context = SimpleNamespace(log=Log(), config=SimpleNamespace(openai_token_url=DEFAULT_OPENAI_TOKEN_URL))
    return program_renewal.ProgramRenewer(
        context=context, client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )


def desired(*owners: str, api: int = program_renewal.RENEWAL_API) -> dict[str, Any]:
    return {"quota_poll_owners": list(owners), "subscriptions": {"api": api}}


def test_without_the_write_path_the_provider_is_never_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = Hub(monkeypatch, {OWNER: login()})
    seen: list[httpx.Request] = []
    found = renewer([], seen)
    for state in (desired(OWNER, api=6), {"quota_poll_owners": [OWNER]}, None):
        asyncio.run(found.tick(state, NOW))
    assert seen == []
    assert hub.steps == []
    assert not program_renewal.accepted({"subscriptions": {"api": True}})


def test_a_due_login_is_stored_before_it_is_written(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = Hub(monkeypatch, {OWNER: login()})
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
    # the rotated token is durable before the write, which seals it again under the newest epoch
    assert hub.steps == ["seal 2", "keep", "seal 2", "put 1", "drop written"]
    assert hub.body() == {
        "token": new,
        "refresh_token": "new-refresh",
        "account_id": "acct-1",
        "expires_at": time_text(EXP),
        "kind": "oauth_login",
    }
    assert hub.rows == {}
    text = "".join(found.context.log.lines)
    for secret in ("old-refresh", "new-refresh", new):
        assert secret not in text


def test_a_failed_write_keeps_the_row_and_the_next_tick_writes_it_without_asking_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hub = Hub(monkeypatch, {OWNER: login()})
    hub.fail = HubTransportError("hub_unreachable")
    seen: list[httpx.Request] = []
    found = renewer([httpx.Response(200, json={"access_token": "a2", "refresh_token": "r2"})], seen)
    asyncio.run(found.tick(desired(OWNER), NOW))
    assert OWNER in hub.rows
    assert hub.body()["refresh_token"] == "old-refresh"
    hub.fail = None
    asyncio.run(found.tick(desired(OWNER), NOW + renewal.RETRY_S))
    assert len(seen) == 1  # the revoked old refresh token is never sent again
    assert (hub.body()["token"], hub.body()["refresh_token"]) == ("a2", "r2")
    assert hub.rows == {}


def test_a_pending_row_is_sealed_again_after_a_key_rotation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 pass 2 (D5): the key rotated while a renewal was pending - the row's record is under an epoch the hub
    refuses (`epoch_stale`). The next write seals it again under the newest epoch, as `quota.renewal.flush` does, and
    the rotated refresh token reaches the hub instead of being retried forever."""
    hub = Hub(monkeypatch, {OWNER: login()})
    hub.fail = HubTransportError("hub_unreachable")
    seen: list[httpx.Request] = []
    found = renewer([httpx.Response(200, json={"access_token": "a2", "refresh_token": "r2"})], seen)
    asyncio.run(found.tick(desired(OWNER), NOW))
    assert hub.rows[OWNER].record["header"]["epoch"] == 1  # stored under the epoch of its renewal
    hub.fail = None
    hub.epoch = 2  # the owner's CK rotated meanwhile
    asyncio.run(found.tick(desired(OWNER), NOW + renewal.RETRY_S))
    assert (hub.body()["token"], hub.body()["refresh_token"]) == ("a2", "r2")
    assert hub.records[OWNER]["header"]["epoch"] == 2
    assert hub.rows == {}
    assert len(seen) == 1


def test_a_rotation_between_seal_and_write_is_sealed_again_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = Hub(monkeypatch, {OWNER: login()})
    hub.rotate_on_put = True
    seen: list[httpx.Request] = []
    found = renewer([httpx.Response(200, json={"access_token": "a2", "refresh_token": "r2"})], seen)
    asyncio.run(found.tick(desired(OWNER), NOW))
    assert hub.steps == ["seal 2", "keep", "seal 2", "put 1", "seal 2", "put 1", "drop written"]
    assert hub.records[OWNER]["header"]["epoch"] == 2
    assert hub.rows == {}


def test_a_conflict_that_kept_the_refresh_token_is_merged_into_the_current_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The current record changed another field (still the replaced refresh token): its fields win, the new tokens
    are merged in and written for its version."""
    hub = Hub(monkeypatch, {OWNER: login()})
    hub.conflict_with = login(note="kept")
    seen: list[httpx.Request] = []
    found = renewer([httpx.Response(200, json={"access_token": "a2", "refresh_token": "r2"})], seen)
    asyncio.run(found.tick(desired(OWNER), NOW))
    assert hub.steps == ["seal 2", "keep", "seal 2", "put 1", "seal 3", "keep", "seal 3", "put 2", "drop written"]
    body = hub.body()
    assert (body["token"], body["refresh_token"], body["note"]) == ("a2", "r2", "kept")


def test_a_newer_login_wins_over_a_pending_renewal(monkeypatch: pytest.MonkeyPatch) -> None:
    """The current record holds another refresh token: a newer login won, the row goes, nothing overwrites it."""
    hub = Hub(monkeypatch, {OWNER: login()})
    hub.conflict_with = login(refresh_token="newer-login", token="newer-access")
    seen: list[httpx.Request] = []
    found = renewer([httpx.Response(200, json={"access_token": "a2", "refresh_token": "r2"})], seen)
    asyncio.run(found.tick(desired(OWNER), NOW))
    assert hub.steps == ["seal 2", "keep", "seal 2", "put 1", "drop newer_login"]
    assert hub.body()["refresh_token"] == "newer-login"
    assert hub.rows == {}


def test_only_the_owners_this_device_measures_are_renewed(monkeypatch: pytest.MonkeyPatch) -> None:
    Hub(monkeypatch, {OWNER: login(), OTHER: login()})
    seen: list[httpx.Request] = []
    found = renewer([httpx.Response(200, json={"access_token": "a"})], seen)
    asyncio.run(found.tick(desired(OWNER), NOW))
    assert len(seen) == 1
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
    hub = Hub(monkeypatch, {OWNER: body})
    seen: list[httpx.Request] = []
    asyncio.run(renewer([], seen).tick(desired(OWNER), NOW))
    assert seen == []
    assert hub.steps == []


def test_a_missing_record_is_no_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    Hub(monkeypatch, {})
    seen: list[httpx.Request] = []
    found = renewer([], seen)
    asyncio.run(found.tick(desired(OWNER), NOW))
    assert seen == []
    assert found.retry_at == {}


def test_a_dead_login_is_marked_for_a_new_login_only_while_it_holds_the_refused_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hub = Hub(monkeypatch, {OWNER: login()})
    seen: list[httpx.Request] = []
    found = renewer([httpx.Response(400, json={"error": "invalid_grant"})], seen)
    asyncio.run(found.tick(desired(OWNER), NOW))
    body = hub.body()
    assert "token" not in body
    assert "refresh_token" not in body
    assert (body["relogin"], body["account_id"]) == ("renewal_refused", "acct-1")
    hub2 = Hub(monkeypatch, {OWNER: login(refresh_token="newer")})
    assert asyncio.run(found._refused(OWNER, "old-refresh", NOW)) is False
    assert hub2.steps == []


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
    hub = Hub(monkeypatch, {OWNER: login()})
    seen: list[httpx.Request] = []
    found = renewer([answer], seen)
    asyncio.run(found.tick(desired(OWNER), NOW))
    assert hub.steps == []
    assert found.retry_at[OWNER] == NOW + renewal.RETRY_S
    asyncio.run(found.tick(desired(OWNER), NOW + 1))
    assert len(seen) == 1  # not before the retry time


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
    assert API["subscriptions"]["api"] == 7
