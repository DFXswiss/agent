"""U-RUN-quota: the renewal of the second agent program's subscription login (`quota.program_renewal`; owner decision of
2026-12-14: renewed exactly like the first program's logins, `quota.renewal` - one renewing party, store first, a write
pinned to the replaced refresh token, never a rotation without the write path).

Built like `test_renewal.py` of the first program: the runner's store (`runner.credential_renewal` for primary records,
`runner.program_renewal` for the further ones of an organization or a person, ADR-1882 as amended on 2026-12-24 and
2026-12-27), its credential cache,
keys and seal are real. Replaced is only what lies outside
the runner: the program's token endpoint (an `httpx.MockTransport` that answers what the pinned program's token
endpoint answers, openai/codex tag `rust-v0.166.0`, `codex-rs/login/src/auth/manager.rs` lines 1705-1792) and the hub
at the sync client's HTTP level (`CredHub` of the credentials kit, with the renewal rule the hub must keep). The record
kinds of the family are in the closed list of credential kinds (`crypto.credential.KINDS`, `common.json`, #1071).
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from agent_runner.config import PROGRAM_OAUTH_CLIENT_ID, PROGRAM_TOKEN_URL
from agent_runner.credentials import cache, program_records, subscriptions
from agent_runner.crypto import credential as credential_format
from agent_runner.crypto.encoding import parse_json
from agent_runner.login import unattended
from agent_runner.login.program_login import KIND, PROGRAM_REFRESH_AGE
from agent_runner.quota import need, program_account, program_quota, program_renewal, renewal
from agent_runner.quota.own_logins import RETRY_S
from agent_runner.quota.renewal import Outcome
from agent_runner.quota.subscription import POLL_S
from agent_runner.sessions.records import time_text
from agent_runner.sync.outbox import open_item

from ..credentials.identity_kit import ORG_A
from ..credentials.kit import ALICE, BOB, Env, ck, kit_env, make_record, pid
from ..credentials.subscription_kit import SubscriptionHub
from .test_need import MAILBOX, Logins

NOW = 1_000_000.0
EXP = 4_102_444_800
RECORD_ID = "01930001-0000-7000-8000-0000000000aa"
OLD_ACCESS, OLD_REFRESH = "old-access-SECRETMARK-1", "old-refresh-SECRETMARK-1"
NEW_ACCESS, NEW_REFRESH = "new-access-SECRETMARK-2", "new-refresh-SECRETMARK-2"
SECRETS = (OLD_ACCESS, OLD_REFRESH, NEW_ACCESS, NEW_REFRESH)
Answer = httpx.Response | Callable[[], httpx.Response]
Body = Callable[[Env, "Endpoint"], Awaitable[None]]


def jwt(payload: dict[str, Any]) -> str:
    raw = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    return f"e30.{raw}.sig"


def login(expires: float = NOW + 60, **changes: Any) -> dict[str, Any]:
    return {
        "token": OLD_ACCESS,
        "refresh_token": OLD_REFRESH,
        "account_id": "acct-1",
        "expires_at": time_text(expires),
        "kind": "oauth_login",
        **changes,
    }


def tokens(access: str = NEW_ACCESS, refresh: str | None = NEW_REFRESH) -> httpx.Response:
    """The token endpoint's `200` of a renewal (the provider rotates the refresh token)."""
    answer: dict[str, Any] = {"access_token": access, "token_type": "Bearer", "expires_in": 3600}
    if refresh is not None:
        answer["refresh_token"] = refresh
    return httpx.Response(200, json=answer)


class Endpoint:
    """The program's token endpoint: each request takes the next answer (a callable runs first - another write that
    reaches the hub while the provider answers)."""

    def __init__(self) -> None:
        self.answers: list[Answer] = []
        self.seen: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        answer = self.answers.pop(0)
        return answer if isinstance(answer, httpx.Response) else answer()


def run(dsn: str, body: Body) -> None:
    async def main() -> None:
        async with kit_env(dsn) as env:
            await env.add_ck()
            env.hub.renewers.add(ALICE)
            await body(env, Endpoint())

    asyncio.run(main())


def renewer(env: Env, endpoint: Endpoint) -> program_renewal.ProgramRenewer:
    return program_renewal.ProgramRenewer(
        context=env.context, client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(endpoint.handler))
    )


def desired(*owners: str, api: int = program_renewal.RENEWAL_API) -> dict[str, Any]:
    return {"quota_poll_owners": list(owners), "subscriptions": {"api": api}}


def add(env: Env, body: dict[str, Any], *, version: int = 1, epoch: int = 1, author: str = "alice") -> dict[str, Any]:
    """The owner's record at the hub (written by the owner unless `author` says otherwise)."""
    record = make_record(body, kind=KIND, version=version, epoch=epoch, author=author, record_id=RECORD_ID)
    env.hub.records[(ALICE, KIND)] = record
    return record


def device_body(env: Env, record: dict[str, Any]) -> dict[str, Any]:
    """The body of a record this device wrote, opened with the owner's key - independently of the code under test."""
    header = record["header"]
    assert header["author"] == pid("rdev")
    plain = credential_format.open_credential(ck(ALICE, int(header["epoch"])), record, env.hub.device_public)
    return cast(dict[str, Any], parse_json(plain))


def hub_body(env: Env) -> dict[str, Any]:
    return device_body(env, env.hub.records[(ALICE, KIND)])


ROWS = "base_version, base_record, record, base_record::text || record::text"


async def rows(env: Env) -> list[tuple[Any, ...]]:
    """Every pending renewal: those of the primary records, then those of the further ones by ID."""
    primary = await env.rows(
        f"SELECT owner_id::text, record->'header'->>'id', {ROWS} FROM runner.credential_renewal ORDER BY created_at"
    )
    return primary + await env.rows(
        f"SELECT owner_id::text, id::text, {ROWS} FROM runner.program_renewal ORDER BY created_at, id"
    )


async def found_by_the_release_before(env: Env, owner: str) -> list[tuple[Any, ...]]:
    """What a runner of the release before reads as the owner's pending renewal: its own statement."""
    return await env.rows(
        "SELECT base_version, base_record, record FROM runner.credential_renewal WHERE owner_id = %s AND kind = %s",
        owner,
        KIND,
    )


def puts(env: Env) -> list[dict[str, Any]]:
    return [r.body for r in env.hub.requests if r.method == "PUT"]


def renewed_body(**changes: Any) -> dict[str, Any]:
    return {
        "token": NEW_ACCESS,
        "refresh_token": NEW_REFRESH,
        "account_id": "acct-1",
        "expires_at": time_text(NOW + PROGRAM_REFRESH_AGE),
        "kind": "oauth_login",
        **changes,
    }


def assert_no_secret(env: Env) -> None:
    for secret in SECRETS:
        assert secret not in env.log()


def test_without_the_write_path_the_provider_is_never_asked(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())
        found = renewer(env, endpoint)
        for state in (desired(ALICE, api=6), {"quota_poll_owners": [ALICE]}, None):
            await found.tick(state, NOW)
        assert endpoint.seen == []
        assert puts(env) == []
        assert await rows(env) == []
        assert not program_renewal.accepted({"subscriptions": {"api": True}})

    run(store_dsn, body)


def test_a_due_login_is_stored_before_it_is_written(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        base = add(env, login())
        new = jwt({"exp": EXP})
        endpoint.answers.append(tokens(access=new))
        await renewer(env, endpoint).tick(desired(ALICE), NOW)
        [request] = endpoint.seen
        assert str(request.url) == PROGRAM_TOKEN_URL == "https://auth.openai.com/oauth/token"
        assert json.loads(request.content) == {
            "grant_type": "refresh_token",
            "client_id": PROGRAM_OAUTH_CLIENT_ID,
            "refresh_token": OLD_REFRESH,
        }
        [put] = puts(env)
        assert (put["renewal"], put["expected_version"], "request_id" in put) == (True, 1, False)
        assert put["renewed"] is True
        stored = env.hub.records[(ALICE, KIND)]
        assert (stored["header"]["id"], stored["header"]["version"], stored["header"]["epoch"]) == (RECORD_ID, 2, 1)
        assert hub_body(env) == renewed_body(token=new, expires_at=time_text(EXP))
        assert stored != base
        assert await rows(env) == []  # written: the row went
        assert [(version, record) for _o, _k, version, record in await env.cache_rows()] == [(2, stored)]
        log = env.log()
        order = [
            f"runner.renewal program_renewal_stored owner={ALICE} base=1",
            f"runner.credentials stored owner={ALICE} kind={KIND} version=2 renewal=true",
            f"runner.renewal program_pending_dropped owner={ALICE} reason=written",
            f"runner.renewal program_renewed owner={ALICE} version=2",
        ]
        assert [log.index(line) for line in order] == sorted(log.index(line) for line in order)
        assert_no_secret(env)
        assert new not in log

    run(store_dsn, body)


def test_a_failed_write_keeps_the_row_and_the_next_tick_writes_it_without_asking_again(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        base = add(env, login())
        env.hub.renewers.clear()  # the hub refuses the write (403): the device is not named for the owner yet
        endpoint.answers.append(tokens())
        found = renewer(env, endpoint)
        await found.tick(desired(ALICE), NOW)
        # after the token exchange the rotated token exists only in the row, sealed - never in plaintext
        [(owner, record_id, version, base_record, record, text)] = await rows(env)
        assert (owner, record_id, version, base_record) == (ALICE, RECORD_ID, 1, base)
        assert (record["header"]["id"], record["header"]["version"]) == (RECORD_ID, 2)
        assert device_body(env, record) == renewed_body()
        for secret in SECRETS:
            assert secret not in text
        assert env.hub.records[(ALICE, KIND)] == base
        assert found.retry_at[ALICE] == NOW + renewal.RETRY_S
        assert f"program_pending_kept owner={ALICE} error=CredentialUnavailable" in env.log()
        await found.tick(desired(ALICE), NOW + 1)  # not before the retry time
        assert len(puts(env)) == 1
        env.hub.renewers.add(ALICE)
        await found.tick(desired(ALICE), NOW + renewal.RETRY_S)
        assert len(endpoint.seen) == 1  # the revoked old refresh token is never sent again
        assert hub_body(env) == renewed_body()
        assert await rows(env) == []
        assert ALICE not in found.retry_at
        assert_no_secret(env)

    run(store_dsn, body)


def test_a_lost_answer_finds_its_own_renewal_stored_and_the_row_goes(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub stored the renewal but its answer was lost: the row stays; the next write conflicts with the stored
    version, which no longer holds the replaced refresh token - it is this renewal - and the row goes."""

    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())
        env.hub.put_lost.append("after")
        endpoint.answers.append(tokens())
        found = renewer(env, endpoint)
        await found.tick(desired(ALICE), NOW)
        assert len(await rows(env)) == 1
        assert f"program_pending_kept owner={ALICE} error=HubTransportError" in env.log()
        await found.tick(desired(ALICE), NOW + renewal.RETRY_S)
        assert await rows(env) == []
        assert hub_body(env) == renewed_body()
        assert len(endpoint.seen) == 1

    run(store_dsn, body)


def test_a_pending_row_is_sealed_again_after_a_key_rotation(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 pass 2 (D5): the key rotated while a renewal was pending - the row's record is under an epoch the hub
    refuses (`epoch_stale`). The next write seals it again under the newest epoch, as `quota.renewal.flush` does, and
    the rotated refresh token reaches the hub instead of being retried forever."""

    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())
        env.hub.renewers.clear()
        endpoint.answers.append(tokens())
        found = renewer(env, endpoint)
        await found.tick(desired(ALICE), NOW)
        [row] = await rows(env)
        assert row[4]["header"]["epoch"] == 1  # stored under the epoch of its renewal
        await env.add_ck(epoch=2)  # the owner's CK rotated meanwhile
        env.hub.ck_epoch = 2
        env.hub.renewers.add(ALICE)
        await found.tick(desired(ALICE), NOW + renewal.RETRY_S)
        assert env.hub.records[(ALICE, KIND)]["header"]["epoch"] == 2
        assert hub_body(env) == renewed_body()
        assert await rows(env) == []
        assert len(endpoint.seen) == 1

    run(store_dsn, body)


def test_an_epoch_refusal_is_sealed_again_at_once(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())
        env.hub.put_refusals.append((400, {"error": "epoch_stale"}))
        endpoint.answers.append(tokens())
        await renewer(env, endpoint).tick(desired(ALICE), NOW)
        assert [put["expected_version"] for put in puts(env)] == [1, 1]
        first, second = puts(env)
        assert first["record"]["header"]["salt"] != second["record"]["header"]["salt"]  # sealed anew
        assert f"program_pending_resealed owner={ALICE} reason=epoch_stale" in env.log()
        assert hub_body(env) == renewed_body()
        assert await rows(env) == []

    run(store_dsn, body)


def test_a_conflict_that_kept_the_refresh_token_is_merged_into_the_current_record(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The current record changed another field (still the replaced refresh token): its fields win, the new tokens
    are merged in and written for its version."""

    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())

        def meanwhile() -> httpx.Response:
            add(env, login(note="kept", relogin="x"), version=2)  # the owner changed a field
            return tokens()

        endpoint.answers.append(meanwhile)
        await renewer(env, endpoint).tick(desired(ALICE), NOW)
        assert [put["expected_version"] for put in puts(env)] == [1, 2]
        assert env.hub.records[(ALICE, KIND)]["header"]["version"] == 3
        assert hub_body(env) == renewed_body(note="kept")  # its fields win, `relogin` goes, the new tokens in
        assert await rows(env) == []
        assert f"program_renewed owner={ALICE} version=3" in env.log()

    run(store_dsn, body)


def test_a_newer_login_wins_over_a_pending_renewal(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The current record holds another refresh token: the row goes, nothing overwrites the record."""

    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())
        newer = login(refresh_token="newer-login-refresh", token="newer-login-access")

        def meanwhile() -> httpx.Response:
            add(env, newer, version=2)
            return tokens()

        endpoint.answers.append(meanwhile)
        await renewer(env, endpoint).tick(desired(ALICE), NOW)
        assert len(puts(env)) == 1
        assert await rows(env) == []
        assert f"program_pending_dropped owner={ALICE} reason=newer_login" in env.log()
        assert env.hub.records[(ALICE, KIND)]["header"]["author"] == pid("alice")
        assert env.hub.records[(ALICE, KIND)]["header"]["version"] == 2

    run(store_dsn, body)


def test_a_hub_that_lists_no_records_of_the_kind_proves_none_gone(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hub below `program_records.API` answers the same for a deleted record and for one it hides, and has no list
    that tells them apart: the row stays, the log says why, and the list is not asked."""

    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())

        def meanwhile() -> httpx.Response:
            del env.hub.records[(ALICE, KIND)]
            return tokens()

        endpoint.answers.append(meanwhile)
        found = renewer(env, endpoint)
        await found.tick(desired(ALICE, api=program_records.API - 1), NOW)
        assert [row[1] for row in await rows(env)] == [RECORD_ID]
        assert found.retry_at[ALICE] == NOW + renewal.RETRY_S
        kept = f"program_pending_kept owner={ALICE} error=CredentialUnavailable record=unproven reason=hub_api"
        assert kept in env.log()
        assert [r.target for r in env.hub.requests if r.target.startswith("/v1/device/subscriptions")] == []

    run(store_dsn, body)


def test_conflicts_without_end_keep_the_row_for_later(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())
        env.hub.put_refusals.extend([(409, {"error": "version_conflict", "detail": {"expected": 1}})] * 3)
        endpoint.answers.append(tokens())
        found = renewer(env, endpoint)
        await found.tick(desired(ALICE), NOW)
        assert len(puts(env)) == 3
        [row] = await rows(env)
        assert row[2] == 1  # merged into the unchanged record, kept
        assert device_body(env, row[4]) == renewed_body()
        assert found.retry_at[ALICE] == NOW + renewal.RETRY_S
        assert f"program_pending_kept owner={ALICE} error=attempts" in env.log()

    run(store_dsn, body)


def test_only_the_owners_this_device_measures_are_renewed(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())
        endpoint.answers.append(tokens())
        found = renewer(env, endpoint)
        await found.tick(desired(), NOW)
        await found.tick({"quota_poll_owners": [BOB, "not-an-owner"], "subscriptions": {"api": 7}}, NOW)
        assert [r.target for r in env.hub.requests if f"/{ALICE}/" in r.target] == []
        await found.tick(desired(ALICE), NOW)
        assert len(endpoint.seen) == 1

    run(store_dsn, body)


@pytest.mark.parametrize("marked", [False, True])
@pytest.mark.parametrize("named", [(), (BOB,)])
def test_a_pending_renewal_is_written_after_the_duty_moved(
    store_dsn: str, named: tuple[str, ...], marked: bool
) -> None:
    """The hub names another device for the owner before this one wrote its renewal: the row holds the only copy of
    the rotated refresh token and is still written, as the first program's (`quota.further`), also when the other
    device was refused with the replaced one meanwhile. The provider is not asked again."""

    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())
        env.hub.put_lost.append("before")
        endpoint.answers.append(tokens())
        found = renewer(env, endpoint)
        await found.tick(desired(ALICE), NOW)
        assert len(await rows(env)) == 1
        if marked:
            kept = {name: value for name, value in login().items() if name not in ("token", "refresh_token")}
            add(env, {**kept, "relogin": renewal.RELOGIN}, version=2)
        written = len(puts(env))
        await found.tick(desired(*named), NOW + 1)  # not before the retry time
        assert len(puts(env)) == written
        await found.tick(desired(*named, api=program_renewal.RENEWAL_API - 1), NOW + renewal.RETRY_S)
        assert len(puts(env)) == written  # no write path
        await found.tick(desired(*named), NOW + renewal.RETRY_S)
        assert hub_body(env) == renewed_body()
        assert await rows(env) == []
        assert len(endpoint.seen) == 1
        assert_no_secret(env)

    run(store_dsn, body)


@pytest.mark.parametrize(
    "record",
    [
        login(expires=NOW + renewal.RENEW_BEFORE_S + 60),  # not due yet
        login(kind="setup_token"),
        {k: v for k, v in login().items() if k != "refresh_token"},
    ],
)
def test_a_login_that_is_not_due_or_not_renewable_is_left_alone(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, record: dict[str, Any]
) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, record)
        assert await renewer(env, endpoint).renew(ALICE, NOW) is False
        assert endpoint.seen == []
        assert puts(env) == []
        assert await rows(env) == []

    run(store_dsn, body)


def test_a_forced_renewal_renews_a_login_that_is_not_due(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login(expires=NOW + renewal.RENEW_BEFORE_S + 60))
        endpoint.answers.append(tokens())
        assert await renewer(env, endpoint).renew(ALICE, NOW, force=True) is True
        assert hub_body(env) == renewed_body()

    run(store_dsn, body)


def test_a_missing_record_is_no_failure(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        found = renewer(env, endpoint)
        await found.tick(desired(ALICE), NOW)
        assert endpoint.seen == []
        assert found.retry_at == {}

    run(store_dsn, body)


@pytest.mark.parametrize("case", ["hub_refused", "record_refused", "key_missing"])
def test_a_record_that_cannot_be_read_is_tried_again_later(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        if case == "hub_refused":
            add(env, login())
            env.hub.get_refusals.append((403, {"error": "forbidden"}))
        elif case == "record_refused":
            add(env, login(), author="bob")  # an author not eligible for the owner's CK
        else:
            add(env, login(), epoch=2)  # no CK of the record's epoch on this device
        found = renewer(env, endpoint)
        await found.tick(desired(ALICE), NOW)
        assert endpoint.seen == []
        assert found.retry_at[ALICE] == NOW + renewal.RETRY_S
        assert f"program_renew_failed owner={ALICE} stage=record" in env.log()

    run(store_dsn, body)


def test_a_dead_login_is_marked_for_a_new_login(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())
        endpoint.answers.append(httpx.Response(400, json={"error": "invalid_grant"}))
        await renewer(env, endpoint).tick(desired(ALICE), NOW)
        assert hub_body(env) == {
            "account_id": "acct-1",
            "expires_at": login()["expires_at"],
            "kind": "oauth_login",
            "relogin": renewal.RELOGIN,
        }
        assert puts(env)[0]["renewal"] is True
        assert "renewed" not in puts(env)[0]  # the mark of a refused renewal ends no claim of another device
        assert await rows(env) == []
        assert f"program_relogin owner={ALICE} version=2" in env.log()
        assert_no_secret(env)

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("first", "unanswered"), [(httpx.ReadTimeout("lost"), "yes"), (httpx.ConnectTimeout("never sent"), "no")]
)
def test_a_refusal_after_a_lost_answer_says_so_and_never_the_text_of_the_provider(
    store_dsn: str, first: httpx.HTTPError, unanswered: str
) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        ends = time_text(NOW + 20 * 86_400)
        add(env, login(login_ends_at=ends))

        def lost() -> httpx.Response:
            raise first

        said = {"error": "invalid_grant", "error_description": f"Refresh token expired {OLD_REFRESH}"}
        endpoint.answers += [lost, httpx.Response(400, json=said)]
        found = renewer(env, endpoint)
        await found.tick(desired(ALICE), NOW)
        await found.tick(desired(ALICE), NOW + renewal.RETRY_S)
        assert f"program_renew_failed owner={ALICE} error={type(first).__name__}\n" in env.log()
        refused = f"program_renew_refused owner={ALICE} status=400 cause=expired unanswered={unanswered}\n"
        assert refused in env.log()
        assert_no_secret(env)
        once = renewal.TIMEOUT_S
        wanted = {"connect": once, "read": 2 * once, "write": once, "pool": once}
        assert [request.extensions["timeout"] for request in endpoint.seen] == [wanted, wanted]
        marked = hub_body(env)
        assert (marked["relogin"], marked["login_ends_at"]) == (renewal.RELOGIN, ends)

    run(store_dsn, body)


def test_a_renewal_that_worked_ends_the_note_of_a_lost_answer(store_dsn: str) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        record = add(env, login())
        found = renewer(env, endpoint)
        found.unanswered[ALICE] = (RECORD_ID, 1, record["sig"])
        endpoint.answers.append(tokens())
        await found.tick(desired(ALICE), NOW)
        assert hub_body(env)["token"] == NEW_ACCESS
        assert found.unanswered == {}

    run(store_dsn, body)


def test_the_note_of_a_lost_answer_goes_with_its_login(store_dsn: str) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())
        found = renewer(env, endpoint)
        found.unanswered[ALICE] = (RECORD_ID, 1, "of-the-login-before")
        endpoint.answers.append(httpx.Response(400, json={"error": "invalid_request"}))
        await found.tick(desired(ALICE), NOW)
        assert found.unanswered == {}
        assert "status=400 cause=unknown unanswered=no" in env.log()

    run(store_dsn, body)


SEAT = "seat@example.test"
NAMING = jwt({"exp": EXP, program_account.PROFILE_CLAIM: {"email": SEAT}})
"""A token that alone names the address of its login, as a device stored it before 2026-12-27."""


STORED = pytest.mark.parametrize("stored", [{}, {"email": "former@example.test"}], ids=["no-email", "older-email"])
"""What the record keeps as `email` beside a token that names another address: nothing, or an older one."""


@STORED
def test_a_dead_login_keeps_the_address_only_its_token_named(store_dsn: str, stored: dict[str, Any]) -> None:
    """The mark drops the token; without the address nobody could say later which account the record is of."""

    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login(token=NAMING, **stored))
        endpoint.answers.append(httpx.Response(400, json={"error": "invalid_grant"}))
        await renewer(env, endpoint).tick(desired(ALICE), NOW)
        marked = hub_body(env)
        assert (marked["email"], marked["relogin"], "token" in marked) == (SEAT, renewal.RELOGIN, False)
        assert SEAT not in env.log()

    run(store_dsn, body)


@STORED
def test_a_renewed_login_keeps_the_address_the_new_token_does_not_name(stored: dict[str, Any]) -> None:
    found = program_renewal.renewed(login(token=NAMING, **stored), {"access_token": "opaque"}, NOW)
    assert found is not None
    assert found["email"] == SEAT
    again = program_renewal.renewed(login(token=NAMING, **stored), {"access_token": NAMING}, NOW)
    assert again is not None
    assert again.get("email") == stored.get("email")  # the token names it
    assert program_account.address_of(again) == SEAT


@STORED
@pytest.mark.parametrize("refused", [False, True], ids=["changed", "refused"])
def test_a_merged_renewal_keeps_the_address_the_former_token_named(
    store_dsn: str, stored: dict[str, Any], refused: bool
) -> None:
    """The record changed meanwhile, or another device marked it and kept what it stored as `email` alone."""

    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login(token=NAMING, **stored))

        def meanwhile() -> httpx.Response:
            current = login(token=NAMING, note="kept", **stored)
            if refused:
                current = {name: value for name, value in current.items() if name not in ("token", "refresh_token")}
                current["relogin"] = renewal.RELOGIN
            add(env, current, version=2)
            return tokens()

        endpoint.answers.append(meanwhile)
        await renewer(env, endpoint).tick(desired(ALICE), NOW)
        merged = hub_body(env)
        assert (merged["token"], merged["note"], merged["email"]) == (NEW_ACCESS, "kept", SEAT)
        assert SEAT not in env.log()

    run(store_dsn, body)


@pytest.mark.parametrize("case", ["newer_login", "gone", "refused", "conflicts"])
def test_a_dead_login_is_marked_only_while_the_record_holds_the_refused_token(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())

        def meanwhile() -> httpx.Response:
            if case == "newer_login":
                add(env, login(refresh_token="newer-login-refresh"), version=2)
            elif case == "gone":
                del env.hub.records[(ALICE, KIND)]
            elif case == "refused":
                env.hub.renewers.clear()
            else:
                env.hub.put_refusals.extend([(409, {"error": "version_conflict"})] * 3)
            return httpx.Response(401, json={"error": "invalid_grant"})

        endpoint.answers.append(meanwhile)
        found = renewer(env, endpoint)
        await found.tick(desired(ALICE), NOW)
        assert len(puts(env)) == {"newer_login": 0, "gone": 0, "refused": 1, "conflicts": 3}[case]
        assert f"program_relogin owner={ALICE}" not in env.log()
        if case == "refused":
            assert f"program_relogin_failed owner={ALICE} error=CredentialUnavailable" in env.log()
            assert found.retry_at[ALICE] == NOW + renewal.RETRY_S
        if case == "newer_login":
            assert env.hub.records[(ALICE, KIND)]["header"]["author"] == pid("alice")

    run(store_dsn, body)


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(500, json={}),
        httpx.Response(400, json={"error": "invalid_request"}),
        httpx.Response(200, json={"refresh_token": "r"}),  # no access token
        httpx.Response(200, json={"access_token": "a", "refresh_token": "two words"}),
        httpx.Response(200, content=b"not json"),
        httpx.Response(200, json=["a list"]),
    ],
)
def test_any_other_answer_is_tried_again_later(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, answer: httpx.Response
) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())
        endpoint.answers.append(answer)
        found = renewer(env, endpoint)
        await found.tick(desired(ALICE), NOW)
        assert puts(env) == []
        assert await rows(env) == []
        assert found.retry_at[ALICE] == NOW + renewal.RETRY_S
        await found.tick(desired(ALICE), NOW + 1)
        assert len(endpoint.seen) == 1  # not before the retry time

    run(store_dsn, body)


@pytest.mark.parametrize("error", [httpx.ConnectError("down"), RuntimeError("broken")])
def test_a_failing_token_endpoint_is_tried_again_later(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """A transport error of the token endpoint, and any other error of one owner, never stops the others."""

    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())

        def failing() -> httpx.Response:
            raise error

        endpoint.answers.append(failing)
        found = renewer(env, endpoint)
        await found.tick(desired(ALICE), NOW)
        assert found.retry_at[ALICE] == NOW + renewal.RETRY_S
        assert f"program_renew_failed owner={ALICE} error={type(error).__name__}" in env.log()
        assert await rows(env) == []

    run(store_dsn, body)


def test_the_renewed_body_of_an_answer() -> None:
    body = login(relogin="x")

    def expiry(token: str) -> str:
        found = program_renewal.renewed(body, {"access_token": token}, NOW)
        assert found is not None
        return str(found["expires_at"])

    found = program_renewal.renewed(body, {"access_token": "opaque"}, NOW)
    assert found is not None
    assert found["refresh_token"] == OLD_REFRESH  # an answer without a new one keeps the old one
    assert "relogin" not in found
    assert found["expires_at"] == time_text(NOW + PROGRAM_REFRESH_AGE)
    # no usable `exp`: the program's own renewal age; the provider has rotated the token, so none of them may raise
    for exp in (True, NOW - 1, "soon", float("nan"), float("inf"), 10**400, program_renewal.LAST_TIME + 1):
        assert expiry(jwt({"exp": exp})) == time_text(NOW + PROGRAM_REFRESH_AGE)
    nested = base64.urlsafe_b64encode(b'{"exp":' + b"[" * 12000).decode().rstrip("=")
    assert expiry(f"h.{nested}.s") == time_text(NOW + PROGRAM_REFRESH_AGE)
    assert expiry(jwt({"exp": program_renewal.LAST_TIME})) == time_text(program_renewal.LAST_TIME)
    assert expiry(jwt({"exp": EXP})) == time_text(EXP)
    assert program_renewal.renewed(body, {"access_token": 5}, NOW) is None
    assert program_renewal.renewed(body, {"access_token": "a", "refresh_token": 5}, NOW) is None


def test_the_end_of_a_login_is_kept_where_an_answer_tells_it() -> None:
    def ends(body: dict[str, Any], **answer: Any) -> object:
        found = program_renewal.renewed(body, {"access_token": "opaque", **answer}, NOW)
        assert found is not None
        return found.get("login_ends_at")

    day = 86_400
    before = time_text(NOW + 10 * day)
    for body, kept in ((login(), None), (login(login_ends_at=before), before)):
        assert ends(body) == kept
        assert ends(body, refresh_token_expires_in="soon") == kept
        assert ends(body, refresh_token_expires_in=30 * day) == time_text(NOW + 30 * day)
    # a near end is first believed of a login that is known to have one
    assert ends(login(), refresh_token_expires_in=day) is None
    assert ends(login(login_ends_at=before), refresh_token_expires_in=day) == time_text(NOW + day)


def test_the_renewer_is_one_per_daemon() -> None:
    context = SimpleNamespace()
    assert program_renewal.renewer(context) is program_renewal.renewer(context)
    assert program_renewal.RENEWAL_API == 7


# --- an organization's records by ID (ADR-1882 as amended on 2026-12-24) ---

BY_ID = desired(ORG_A, api=program_records.API)
FURTHER_API = {ORG_A: program_records.API, ALICE: program_records.PERSONAL_API}
"""The hub's level from which it lists the owner's further records: an organization's, and a person's."""
BOTH_OWNERS = pytest.mark.parametrize("owner", [ORG_A, ALICE])


def run_org(dsn: str, body: Callable[[Env, Endpoint, SubscriptionHub], Awaitable[None]]) -> None:
    async def main() -> None:
        async with kit_env(dsn) as env:
            await env.add_ck(owner=ORG_A)
            env.hub.renewers.add(ORG_A)
            await body(env, Endpoint(), SubscriptionHub(env.hub, state_api=program_records.API).install())

    asyncio.run(main())


def org_login(label: str, expires: float = NOW + 60, **changes: Any) -> dict[str, Any]:
    return login(expires, token=f"access-{label}", refresh_token=f"refresh-{label}", **changes)


async def personal(env: Env) -> None:
    """A person's key and renewals beside the organization's (`run_org`)."""
    await env.add_ck()
    env.hub.renewers.add(ALICE)


async def needs(env: Env, owner: str = ORG_A) -> list[tuple[str, dict[str, Any] | None]]:
    """`(record ID, need)` of every report sent to the hub, all of `owner`'s records, in order."""
    found = await env.rows("SELECT origin_seq, item_kind, body_ct FROM runner.outbox ORDER BY origin_seq")
    items = [open_item(env.sync.storage_key, seq, kind, bytes(blob)) for seq, kind, blob in found if kind == "quota"]
    for item in items:
        assert (item["owner_id"], item["unavailable"], "five_hour" in item) == (owner, True, False)
    return [(item["subscription_id"], item.get("need")) for item in items]


def test_two_pending_renewals_of_an_organization_stand_side_by_side(store_dsn: str) -> None:
    """The provider rotated three refresh tokens and the hub took none of the writes: each new token's only copy is a
    row of its own, none overwrites another, and each reaches the hub once the writes are accepted."""

    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        records = [
            hub.add(org_login("a"), owner=ORG_A, kind=KIND, primary=True),
            hub.add(org_login("b"), owner=ORG_A, kind=KIND),
            hub.add(org_login("c"), owner=ORG_A, kind=KIND),
        ]
        env.hub.renewers.clear()

        def rotated() -> httpx.Response:
            asked = json.loads(endpoint.seen[-1].content)["refresh_token"].removeprefix("refresh-")
            return tokens(access=f"new-access-{asked}", refresh=f"new-refresh-{asked}")

        endpoint.answers.extend([rotated] * 3)
        found = renewer(env, endpoint)
        await found.tick(BY_ID, NOW)
        held = {row[1]: row for row in await rows(env)}
        assert sorted(held) == sorted(records)
        for record_id, name in zip(records, "abc", strict=True):
            opened = credential_format.open_credential(ck(ORG_A), held[record_id][4], env.hub.device_public)
            assert cast(dict[str, Any], parse_json(opened))["refresh_token"] == f"new-refresh-{name}"
            assert held[record_id][3]["header"]["id"] == record_id
        env.hub.renewers.add(ORG_A)
        await found.tick(BY_ID, NOW + renewal.RETRY_S)
        assert len(endpoint.seen) == 3  # no replaced refresh token is sent twice
        assert await rows(env) == []
        assert [hub.opened(record_id)["refresh_token"] for record_id in records] == [
            "new-refresh-a",
            "new-refresh-b",
            "new-refresh-c",
        ]
        assert [hub.served[record_id].primary for record_id in records] == [True, False, False]
        assert "refresh-a" not in env.log()

    run_org(store_dsn, body)


@BOTH_OWNERS
def test_a_further_record_is_renewed_by_its_id_only_towards_a_hub_that_takes_it(store_dsn: str, owner: str) -> None:
    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        await personal(env)
        primary = hub.add(org_login("a", NOW + renewal.RENEW_BEFORE_S + 9_000), owner=owner, kind=KIND, primary=True)
        second = hub.add(org_login("b"), owner=owner, kind=KIND)
        found = renewer(env, endpoint)
        await found.tick(desired(owner, api=FURTHER_API[owner] - 1), NOW)
        assert (endpoint.seen, hub.puts) == ([], [])
        assert second not in [record_id for record_id, _need in await needs(env, owner)]
        endpoint.answers.append(tokens())
        await found.tick(desired(owner, api=FURTHER_API[owner]), NOW)
        [put] = hub.puts
        assert (put["expected_version"], "request_id" in put, put["renewed"]) == (1, False, True)
        assert hub.opened(second)["refresh_token"] == NEW_REFRESH
        assert hub.served[primary].record["header"]["version"] == 1
        assert await rows(env) == []

    run_org(store_dsn, body)


@dataclass(frozen=True)
class Due:
    """One record due for renewal, as the tests of its pending row need it."""

    owner: str
    id: str
    primary: bool

    @property
    def key(self) -> str:
        return self.owner if self.primary else self.id

    @property
    def state(self) -> dict[str, Any]:
        return desired(self.owner, api=program_records.API if self.primary else FURTHER_API[self.owner])

    @property
    def listing(self) -> str:
        return f"/v1/device/subscriptions?owner_id={self.owner}&kind={KIND}"

    def __str__(self) -> str:
        """The record as the log names it."""
        return f"owner={self.owner}" + ("" if self.primary else f" id={self.id}")

    def delete(self, env: Env, hub: SubscriptionHub) -> None:
        del hub.served[self.id]
        if self.primary:
            del env.hub.records[(self.owner, KIND)]

    def refuse(self, env: Env, hub: SubscriptionHub, status: int, code: str) -> None:
        """The hub's answer to the next write of the record."""
        (env.hub.put_refusals if self.primary else hub.put_refusals).append((status, {"error": code}))


async def due(env: Env, hub: SubscriptionHub, which: str) -> Due:
    """A further or the primary record of an organization or of a person."""
    owner, primary = ALICE if which.startswith("person") else ORG_A, not which.endswith("further")
    await personal(env)
    return Due(owner, hub.add(org_login("b"), owner=owner, kind=KIND, primary=primary), primary)


EVERY_RECORD = pytest.mark.parametrize("which", ["further", "primary", "person", "person_further"])


@EVERY_RECORD
@pytest.mark.parametrize("others", [True, False])
@pytest.mark.parametrize("answer", ["forbidden", "not_found", "version_conflict"])
def test_a_pending_renewal_of_a_deleted_record_goes(store_dsn: str, answer: str, others: bool, which: str) -> None:
    """The hub answers a write without a request for a record it does not hold with `forbidden`; whatever it answers,
    the row goes with the first write and nothing is written again. The list proves it; an empty one together with the
    device state, which names that the hub serves the kind."""

    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        record = await due(env, hub, which)
        if others:
            hub.add(org_login("c", NOW + renewal.RENEW_BEFORE_S + 90_000), owner=record.owner, kind=KIND)
        before = len(env.hub.requests)

        def deleted() -> httpx.Response:
            record.delete(env, hub)
            record.refuse(env, hub, {"forbidden": 403, "not_found": 404, "version_conflict": 409}[answer], answer)
            return tokens()

        endpoint.answers.append(deleted)
        found = renewer(env, endpoint)
        await found.tick(record.state, NOW)
        assert await rows(env) == []
        assert record.id not in hub.served
        assert record.key not in found.retry_at
        assert f"program_pending_dropped {record} reason=gone" in env.log()
        await found.tick(record.state, NOW + renewal.RETRY_S)
        assert len(puts(env)) == 1
        assert [item.target for item in env.hub.requests[before:]].count(STATE) == (0 if others else 1)

    run_org(store_dsn, body)


@EVERY_RECORD
@pytest.mark.parametrize("case", ["no_key", "no_key_after_a_conflict", "program_off"])
def test_a_pending_renewal_stays_while_the_hub_hides_its_record(store_dsn: str, case: str, which: str) -> None:
    """A device that lost the owner's key, and every device while the hub's `multi_agent` is off, gets the answers of a
    deleted record: the write `forbidden`, the read `404`. The hub still holds the record, so the row, the only copy of
    the rotated token, stays and reaches the hub once it answers again."""

    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        purged: list[str | None] = []

        async def listener(_owner: str, _kind: str, record_id: str | None) -> None:
            purged.append(record_id)

        record = await due(env, hub, which)
        cache.subscribe(env.context, listener)

        def hidden() -> httpx.Response:
            if case == "program_off":
                hub.programs = False
            elif case == "no_key":
                hub.keyless.add(record.owner)
            else:  # the key is lost between the write and the read after its conflict
                record.refuse(env, hub, 409, "version_conflict")
                gone = (404, {"error": "not_found"})
                hub.list_refusals[record.owner] = gone
                if record.primary:
                    env.hub.get_refusals.append(gone)
                else:
                    hub.refusals[record.id] = gone
            return tokens()

        endpoint.answers.append(hidden)
        found = renewer(env, endpoint)
        await found.tick(record.state, NOW)
        assert [row[1] for row in await rows(env)] == [record.id]
        assert found.retry_at[record.key] == NOW + renewal.RETRY_S
        assert f"program_pending_kept {record} error=CredentialUnavailable record=unproven" in env.log()
        if case != "no_key_after_a_conflict":  # that read of the record purges on its `404`, as every one does
            assert purged == []
            async with env.pool.connection() as conn:
                assert await program_records.held(conn, record.owner, KIND, record.id)
        hub.keyless.clear()
        hub.list_refusals.clear()
        hub.refusals.clear()
        hub.programs = True
        await found.tick(record.state, NOW + renewal.RETRY_S)
        assert hub.opened(record.id)["refresh_token"] == NEW_REFRESH
        assert await rows(env) == []
        assert len(endpoint.seen) == 1

    run_org(store_dsn, body)


@EVERY_RECORD
def test_an_empty_list_proves_nothing_while_the_device_state_is_not_read(store_dsn: str, which: str) -> None:
    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        record = await due(env, hub, which)

        def deleted() -> httpx.Response:
            record.delete(env, hub)
            record.refuse(env, hub, 403, "forbidden")
            hub.state_refusals.append((503, {"error": "unavailable"}))
            return tokens()

        endpoint.answers.append(deleted)
        found = renewer(env, endpoint)
        await found.tick(record.state, NOW)
        assert [row[1] for row in await rows(env)] == [record.id]
        assert f"list_unproven owner={record.owner} kind={KIND} reason=HubRefusal" in env.log()
        assert cache.unread(env.context) == {record.owner}
        record.refuse(env, hub, 403, "forbidden")
        await found.tick(record.state, NOW + renewal.RETRY_S)
        assert await rows(env) == []

    run_org(store_dsn, body)


@EVERY_RECORD
@pytest.mark.parametrize("read", ["stored", "failed"])
def test_a_forbidden_write_keeps_the_row_unless_the_record_is_gone(store_dsn: str, read: str, which: str) -> None:
    """`forbidden` also means that this device may not renew the record now: the row, the only copy of the rotated
    token, stays while the hub's list names the record, and while the list cannot be read."""

    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        record = await due(env, hub, which)

        def refused() -> httpx.Response:
            env.hub.renewers.clear()
            if read == "failed":
                hub.list_refusals[record.owner] = (503, {"error": "unavailable"})
            return tokens()

        endpoint.answers.append(refused)
        found = renewer(env, endpoint)
        before = len(env.hub.requests)
        await found.tick(record.state, NOW)
        asked = [item.target for item in env.hub.requests[before:]]
        # once after the refusal, and the regular one of an owner whose further records the hub lists
        assert asked.count(record.listing) == (1 if which == "person" else 2)
        assert STATE not in asked
        assert [row[1] for row in await rows(env)] == [record.id]
        assert found.retry_at[record.key] == NOW + renewal.RETRY_S
        assert f"record={'stored' if read == 'stored' else 'unproven'}" in env.log()
        hub.list_refusals.clear()
        env.hub.renewers.add(record.owner)
        await found.tick(record.state, NOW + renewal.RETRY_S)
        assert hub.opened(record.id)["refresh_token"] == NEW_REFRESH
        assert await rows(env) == []

    run_org(store_dsn, body)


@pytest.mark.parametrize("which", ["primary", "person"])
def test_a_pending_renewal_never_blocks_the_record_that_took_its_place(store_dsn: str, which: str) -> None:
    """The primary record was deleted and another login stored in its place at the same version: the hub refuses the
    write by the record's ID, the list no longer names the old record, so its row goes and the new login is renewed."""

    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        record = await due(env, hub, which)
        placed: list[str] = []

        def replaced() -> httpx.Response:
            record.delete(env, hub)
            placed.append(hub.add(org_login("new"), owner=record.owner, kind=KIND, primary=True))
            record.refuse(env, hub, 400, "request_invalid")
            return tokens()

        endpoint.answers.extend([replaced, tokens(access="access-n2", refresh="refresh-n2")])
        found = renewer(env, endpoint)
        await found.tick(record.state, NOW)
        assert await rows(env) == []
        assert f"program_pending_dropped {record} reason=gone" in env.log()
        await found.tick(record.state, NOW + renewal.RETRY_S)
        assert hub.opened(placed[0])["refresh_token"] == "refresh-n2"

    run_org(store_dsn, body)


@pytest.mark.parametrize("primary", [True, False])
def test_a_pending_renewal_wins_over_a_refusal_of_another_device(store_dsn: str, primary: bool) -> None:
    """Another device asked with the replaced refresh token and marked the record `renewal_refused`: it lost the race,
    and the pending renewal holds the only live login, so nobody has to log in again (as `test_renewal.py`)."""

    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        record = hub.add(org_login("b"), owner=ORG_A, kind=KIND, primary=primary)
        env.hub.renewers.clear()
        endpoint.answers.append(tokens())
        found = renewer(env, endpoint)
        await found.tick(BY_ID, NOW)
        assert [row[1] for row in await rows(env)] == [record]
        marked = {name: value for name, value in org_login("b").items() if name not in ("token", "refresh_token")}
        marked.update({"relogin": renewal.RELOGIN, "name": "Team b"})
        hub.add(marked, owner=ORG_A, kind=KIND, primary=primary, version=2, record_id=record)
        env.hub.renewers.add(ORG_A)
        await found.tick(BY_ID, NOW + renewal.RETRY_S)
        assert hub.served[record].record["header"]["version"] == 3
        assert hub.opened(record) == renewed_body(name="Team b")
        assert await rows(env) == []
        assert len(endpoint.seen) == 1

    run_org(store_dsn, body)


OWNERS = pytest.mark.parametrize("owner", [ALICE, ORG_A], ids=["person", "organization"])
"""A person's records are attended like an organization's (owner order of 2026-12-27)."""


async def attended(env: Env, owner: str) -> dict[str, Any]:
    """The device measures `owner`; the desired state of a hub that lists its records."""
    if owner == ALICE:
        await personal(env)
    return desired(owner, api=program_records.PERSONAL_API)


@pytest.mark.parametrize(("owner", "beside"), [(ALICE, False), (ALICE, True), (ORG_A, True)])
def test_the_need_of_each_record_is_reported_and_cleared_by_its_id(store_dsn: str, owner: str, beside: bool) -> None:
    """The provider refuses one record's refresh token, a person's or an organization's: that record alone is reported
    as needing a login, once; a new login clears it. No reading carries a quota window. `beside`: it is a further one
    beside a primary one that needs nothing."""

    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        await personal(env)
        level = FURTHER_API[owner] if beside else program_records.API
        state, later = desired(owner, api=level), NOW + renewal.RENEW_BEFORE_S + 90_000
        others = [hub.add(org_login("a", later), owner=owner, kind=KIND, primary=True)] if beside else []
        second = hub.add(org_login("b"), owner=owner, kind=KIND, primary=not others)
        endpoint.answers.append(httpx.Response(400, json={"error": "invalid_grant"}))
        found = renewer(env, endpoint)
        for at in (NOW, NOW + 1, NOW + 2):
            await found.tick(state, at)
        sent = await needs(env, owner)
        assert [record_id for record_id, need in sent if record_id != second and need is None] == others
        assert [need for record_id, need in sent if record_id == second][-1] == {
            "cause": "renewal_failed",
            "blocker": "mailbox_missing",
        }
        assert len([wanted for _record_id, wanted in sent if wanted is not None]) == 1
        assert "refresh_token" not in hub.opened(second)
        version = int(hub.served[second].record["header"]["version"])
        again = org_login("again", later)
        hub.add(again, owner=owner, kind=KIND, primary=not others, version=version + 1, record_id=second)
        found.listed.clear()  # the next list of the owner
        await found.tick(state, NOW + 3)
        await found.tick(state, NOW + 4)
        assert (await needs(env, owner))[len(sent) :] == [(second, None)]
        assert len(endpoint.seen) == 1
        assert found.logins == {}  # without a mailbox the platform starts no login

    run_org(store_dsn, body)


@OWNERS
def test_a_persons_further_record_is_renewed_like_an_organizations(store_dsn: str, owner: str) -> None:
    """Renewed by its ID towards a hub that lists it; a person's never towards an older one, which lists none."""

    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        state = await attended(env, owner)
        second = hub.add(org_login("b"), owner=owner, kind=KIND)
        found = renewer(env, endpoint)
        if owner == ALICE:
            await found.tick(desired(owner, api=program_records.PERSONAL_API - 1), NOW)
            assert (endpoint.seen, hub.puts) == ([], [])
        endpoint.answers.append(tokens())
        await found.tick(state, NOW)
        assert hub.opened(second)["refresh_token"] == NEW_REFRESH
        assert (len(endpoint.seen), await rows(env)) == (1, [])

    run_org(store_dsn, body)


@OWNERS
@pytest.mark.parametrize("primary", [True, False], ids=["primary", "further"])
def test_a_record_with_a_mailbox_is_logged_in_again_by_the_platform(store_dsn: str, owner: str, primary: bool) -> None:
    """The first program's twin is `test_need.py`: the platform starts the login itself, one at a time; a check for
    humans goes to the owner and is tried again only after its time; a new login clears it."""

    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        state = await attended(env, owner)
        refused = {"account_id": "acct-1", "kind": "oauth_login", "relogin": renewal.RELOGIN, "mailbox": MAILBOX}
        record = hub.add(refused, owner=owner, kind=KIND, primary=primary)
        logins = Logins(unattended.HUMAN_CHECK, unattended.RENEWED)
        logins.gate.clear()
        found = renewer(env, endpoint)
        elapsed = [0.0]
        found.login, found.clock = logins, lambda: elapsed[0]
        await found.tick(state, NOW)  # starts the login
        await found.tick(state, NOW + 1)
        assert await needs(env, owner) == [(record, {"cause": "renewal_failed", "blocker": None})]
        assert logins.asked == [record]  # one at a time
        elapsed[0] = 500.0
        logins.gate.set()
        await asyncio.wait([task for _version, task in found.logins.values()])
        await found.tick(state, NOW + 501)
        assert (await needs(env, owner))[-1] == (record, {"cause": "renewal_failed", "blocker": "human_check"})
        assert f"own_login_failed id={record} blocker=human_check" in env.log()
        again = NOW + 500 + RETRY_S[unattended.HUMAN_CHECK]  # its time counts from the end of the login
        await found.tick(state, again - 1)
        assert logins.asked == [record]
        await found.tick(state, again)
        assert logins.asked == [record, record]
        await asyncio.wait([task for _version, task in found.logins.values()])
        fresh = org_login("again", again + renewal.RENEW_BEFORE_S + 90_000, mailbox=MAILBOX)
        hub.add(fresh, owner=owner, kind=KIND, primary=primary, version=2, record_id=record)
        found.listed.clear()
        await found.tick(state, again + 1)
        assert (await needs(env, owner))[-1] == (record, None)
        assert (found.logins, found.failed, endpoint.seen) == ({}, {}, [])

    run_org(store_dsn, body)


@pytest.mark.parametrize("end", ["daemon", "owner"])
def test_the_running_logins_end_with_the_daemon_and_with_their_owner(store_dsn: str, end: str) -> None:
    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        refused = {"account_id": "acct-1", "kind": "oauth_login", "relogin": renewal.RELOGIN, "mailbox": MAILBOX}
        hub.add(refused, owner=ORG_A, kind=KIND)
        logins = Logins(unattended.RENEWED)
        logins.gate.clear()
        found = renewer(env, endpoint)
        found.login = logins
        await found.tick(BY_ID, NOW)
        [(_version, task)] = found.logins.values()
        if end == "daemon":
            await found.stop()
        else:  # another device renews for the owner now
            await found.tick(desired(api=program_records.PERSONAL_API), NOW + 1)
            await asyncio.wait([task])
            assert found.logins == {}
        assert task.cancelled()

    run_org(store_dsn, body)


# --- the readings of the usage endpoint (ADR-1882, "Built: the need of every login") ---

LATER = NOW + renewal.RENEW_BEFORE_S + 90_000
RENEWAL_FAILED = {"cause": "renewal_failed", "blocker": "mailbox_missing"}


@dataclass
class Measured:
    """One record a central executor reads: a primary or a further one of a person or of an organization."""

    env: Env
    hub: SubscriptionHub
    found: program_renewal.ProgramRenewer
    owner: str
    primary: bool
    id: str

    async def tick(self, at: float) -> None:
        self.found.listed.clear()  # the next list of the owner
        further = 0 if self.primary else FURTHER_API[self.owner]
        level = max(program_renewal.READING_API, further)
        await self.found.tick(desired(self.owner, api=level), at)

    async def settled(self, at: float, refusal: int | None) -> Outcome:
        record = self.hub.served[self.id].record
        version = int(record["header"]["version"])
        item = subscriptions.Subscription(self.id, self.owner, self.primary, version, record)
        return await self.found.usage_settled(item, at, refusal)

    def login(self, body: dict[str, Any], version: int) -> None:
        self.hub.add(body, owner=self.owner, kind=KIND, primary=self.primary, version=version, record_id=self.id)

    async def needs(self) -> list[dict[str, Any] | None]:
        sent = await needs(self.env, self.owner)
        assert {record_id for record_id, _need in sent} <= {self.id}
        return [need for _record_id, need in sent]


WHOSE = pytest.mark.parametrize("whose", ["person", "person_further", "org_primary", "org_further"])


def run_measured(
    dsn: str, whose: str, first: dict[str, Any], body: Callable[[Measured, Endpoint], Awaitable[None]]
) -> None:
    async def scene(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        await personal(env)
        owner, primary = (ALICE if whose.startswith("person") else ORG_A), not whose.endswith("further")
        record = hub.add(first, owner=owner, kind=KIND, primary=primary)
        found = renewer(env, endpoint)
        found.central = lambda *_args: True
        await body(Measured(env, hub, found, owner, primary, record), endpoint)

    run_org(dsn, scene)


@WHOSE
def test_a_login_the_endpoint_refuses_is_renewed_once_before_it_needs_its_owner(store_dsn: str, whose: str) -> None:
    async def body(record: Measured, endpoint: Endpoint) -> None:
        endpoint.answers.append(tokens())
        await record.tick(NOW)
        assert await record.needs() == []  # only a reading of this version withdraws what a daemon before reported
        assert await record.settled(NOW, 401) is Outcome.RENEWED
        assert (await record.needs(), len(endpoint.seen)) == ([], 1)
        await record.tick(NOW + 1)
        assert record.hub.opened(record.id)["refresh_token"] == NEW_REFRESH
        assert await record.settled(NOW + 1, 401) is Outcome.SETTLED  # the renewed login is refused as well
        assert (await record.needs(), len(endpoint.seen)) == ([RENEWAL_FAILED], 1)
        failed = need.Need("renewal_failed", "mailbox_missing")
        assert need.unmeasurable(record.env.context) == [(record.id, NOW + 1, failed)]
        await record.tick(NOW + 2)
        assert await record.needs() == [RENEWAL_FAILED]
        # a new login ends it with its first reading, not before
        record.login(org_login("again", LATER), 3)
        await record.tick(NOW + 3)
        assert await record.needs() == [RENEWAL_FAILED]
        assert await record.settled(NOW + 3, None) is Outcome.SETTLED
        assert await record.needs() == [RENEWAL_FAILED, None]
        assert need.unmeasurable(record.env.context) == []
        await record.tick(NOW + 4)
        assert await record.needs() == [RENEWAL_FAILED, None]
        # no longer this device's: nothing of it is kept
        await record.found.tick(desired(api=program_renewal.READING_API), NOW + 5)
        assert (record.found.readings, record.found.sent) == ({}, {})

    run_measured(store_dsn, whose, org_login("a", LATER), body)


@WHOSE
@pytest.mark.parametrize(
    "case",
    [
        (LATER, 401, "token_refused"),
        (NOW - 1, 401, "token_expired"),
        (NOW - 1, 403, "token_expired"),
        (NOW + 60, None, "token_expiring"),
    ],
)
def test_each_cause_is_reported_with_the_reading_that_shows_it(
    store_dsn: str, whose: str, case: tuple[float, int | None, str]
) -> None:
    ends, refusal, cause = case
    first = org_login("a", ends)
    del first["refresh_token"]

    async def body(record: Measured, endpoint: Endpoint) -> None:
        await record.tick(NOW)
        assert await record.settled(NOW, refusal) is Outcome.SETTLED
        assert (await record.needs())[-1] == {"cause": cause, "blocker": "mailbox_missing"}
        assert (endpoint.seen, record.hub.puts) == ([], [])
        sent = await record.needs()
        record.found = renewer(record.env, endpoint)  # another start of the daemon withdraws nothing
        record.found.central = lambda *_args: True
        await record.tick(NOW + 1)
        assert None not in (await record.needs())[len(sent) :]

    run_measured(store_dsn, whose, first, body)


@WHOSE
@pytest.mark.parametrize("renewable", [True, False])
def test_a_403_names_no_need_and_only_the_monitoring_counts_it(store_dsn: str, whose: str, renewable: bool) -> None:
    first = org_login("a", LATER)
    if not renewable:
        del first["refresh_token"]

    async def body(record: Measured, endpoint: Endpoint) -> None:
        await record.tick(NOW)
        assert await record.settled(NOW, 403) is Outcome.SETTLED
        await record.tick(NOW + 1)
        # one item without a need: it withdraws what a daemon before reported for another version (`quota.refusals`)
        assert (await record.needs(), endpoint.seen, record.hub.puts) == ([None], [], [])
        assert need.unmeasurable(record.env.context) == [(record.id, NOW, need.UNREADABLE)]
        record.found.central = lambda *_args: False  # another installation reads the quota from here on
        await record.tick(NOW + 2)
        assert (need.unmeasurable(record.env.context), record.found.unread) == ([], {})

    run_measured(store_dsn, whose, first, body)


@pytest.mark.parametrize("elected", [True, False])
def test_the_renewer_takes_the_readings_where_the_poller_reads(store_dsn: str, elected: bool) -> None:
    """On a device that is no central executor: towards a hub that takes the reading from whatever device it elects the
    need of a login follows its readings, as on a central executor; towards an older hub nothing is read here."""

    async def body(env: Env, endpoint: Endpoint) -> None:
        found = renewer(env, endpoint)
        assert found.central is program_quota.here
        state = desired(ALICE, api=program_renewal.READING_API)
        if elected:
            state["subscriptions"]["family_elected"] = True
        await found.tick(state, NOW)
        assert found.measures == (program_renewal.READING_API if elected else 0)

    run(store_dsn, body)


@WHOSE
def test_a_login_without_a_token_needs_nothing_and_withdraws_at_once(store_dsn: str, whose: str) -> None:
    async def body(record: Measured, endpoint: Endpoint) -> None:
        await record.tick(NOW)
        assert await record.needs() == [None]

    run_measured(store_dsn, whose, {"account_id": "acct-1", "kind": "oauth_login", "relogin": "logged_out"}, body)


@WHOSE
def test_a_refused_login_whose_new_token_is_not_written_yet_is_not_reported(store_dsn: str, whose: str) -> None:
    """The renewal before this one waits in the store: the provider is never asked with the replaced refresh token, and
    the login of the waiting row is no refused one."""

    async def body(record: Measured, endpoint: Endpoint) -> None:
        record.env.hub.renewers.clear()
        endpoint.answers.append(tokens())
        await record.tick(NOW)
        assert len(await rows(record.env)) == 1
        assert await record.settled(NOW, 401) is Outcome.WAITS
        record.found.retry_at.clear()
        assert await record.settled(NOW, 401) is Outcome.WAITS
        assert (await record.needs(), len(endpoint.seen)) == ([], 1)

    run_measured(store_dsn, whose, org_login("a"), body)


@WHOSE
def test_a_report_that_fails_never_stops_the_reading(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, whose: str
) -> None:
    first = org_login("a", LATER)
    del first["refresh_token"]

    async def body(record: Measured, endpoint: Endpoint) -> None:
        await record.tick(NOW)

        async def failing(*_args: Any) -> None:
            raise RuntimeError("broken")

        with monkeypatch.context() as patched:
            patched.setattr(record.found, "_report", failing)
            assert await record.settled(NOW, 401) is Outcome.SETTLED
        assert f"program_renew_failed owner={record.owner} step=need error=RuntimeError" in record.env.log()
        await record.tick(NOW + renewal.RETRY_S)
        assert await record.needs() == [{"cause": "token_refused", "blocker": "mailbox_missing"}]

    run_measured(store_dsn, whose, first, body)


def test_a_reading_reports_nothing_towards_a_hub_that_keeps_no_need_by_id(store_dsn: str) -> None:
    async def body(record: Measured, endpoint: Endpoint) -> None:
        await record.found.tick(desired(ALICE, api=program_records.API - 1), NOW)
        assert await record.settled(NOW, 401) is Outcome.SETTLED
        assert (await record.needs(), endpoint.seen, record.found.readings) == ([], [], {})

    run_measured(store_dsn, "person", org_login("a", LATER), body)


@pytest.mark.parametrize("owner", [ALICE, ORG_A])
def test_a_rollback_and_the_upgrade_keep_a_pending_renewal_of_the_primary_record(store_dsn: str, owner: str) -> None:
    """A runner of the release before finds the renewal this one stored for a primary record, a person's or an
    organization's, by its own statement, and so never asks the provider with the replaced refresh token; what stands
    there after the upgrade - or was left by the older runner after a rollback - is written to the hub without asking
    the provider again. The pending renewal of a further record stands beside it."""

    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        await env.add_ck()
        primary = hub.add(login(), owner=owner, kind=KIND, primary=True)
        state = desired(owner, api=program_records.API)
        env.hub.renewers.clear()
        endpoint.answers.append(tokens())
        if owner == ORG_A:
            hub.add(org_login("b"), owner=ORG_A, kind=KIND)
            endpoint.answers.append(tokens(refresh="new-refresh-b"))
        asked = len(endpoint.answers)
        await renewer(env, endpoint).tick(state, NOW)
        [(version, base, record)] = await found_by_the_release_before(env, owner)
        assert (version, base) == (1, env.hub.records[(owner, KIND)])
        assert (record["header"]["id"], record["header"]["version"]) == (primary, 2)
        opened = credential_format.open_credential(ck(owner), record, env.hub.device_public)
        assert cast(dict[str, Any], parse_json(opened))["refresh_token"] == NEW_REFRESH
        assert len(await rows(env)) == asked
        env.hub.renewers.add(owner)
        await renewer(env, endpoint).tick(state, NOW + renewal.RETRY_S)  # another start of the daemon
        assert len(endpoint.seen) == asked
        assert hub.opened(primary)["refresh_token"] == NEW_REFRESH
        assert await rows(env) == []

    run_org(store_dsn, body)


@BOTH_OWNERS
def test_a_further_record_is_sealed_again_after_a_rotation_of_its_owners_key(store_dsn: str, owner: str) -> None:
    """The owner's key rotated: a further record that is not due is sealed again under the newest epoch with the
    same body, and the pending renewal of another one, stored under the old epoch, reaches the hub under the new one."""

    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        await personal(env)
        state = desired(owner, api=FURTHER_API[owner])
        resting = org_login("b", NOW + renewal.RENEW_BEFORE_S + 90_000, name="Team b")
        second = hub.add(resting, owner=owner, kind=KIND)
        third = hub.add(org_login("c"), owner=owner, kind=KIND)
        env.hub.renewers.clear()
        endpoint.answers.append(tokens())
        found = renewer(env, endpoint)
        await found.tick(state, NOW)
        [(_owner, record_id, _version, _base, record, _text)] = await rows(env)
        assert (record_id, record["header"]["epoch"]) == (third, 1)
        await env.add_ck(owner=owner, epoch=2)
        env.hub.ck_epoch = 2
        env.hub.renewers.add(owner)
        await found.tick(state, NOW + POLL_S)
        headers = {name: hub.served[name].record["header"] for name in (second, third)}
        assert [(headers[name]["epoch"], headers[name]["version"]) for name in (second, third)] == [(2, 2), (2, 2)]
        assert hub.opened(second) == resting
        assert hub.opened(third)["refresh_token"] == NEW_REFRESH
        assert await rows(env) == []
        assert len(endpoint.seen) == 1  # the pending one was written, not renewed again
        assert f"resealed id={second} epoch=2" in env.log()

    run_org(store_dsn, body)


@BOTH_OWNERS
@pytest.mark.parametrize("change", ["newer_login", "logout"])
def test_a_newer_login_or_a_logout_wins_over_a_pending_renewal_of_a_further_record(
    store_dsn: str, change: str, owner: str
) -> None:
    """An admin or the person logs one further record in again or out while its renewal is pending: the row goes,
    nothing overwrites that version, and the owner's other record is renewed as before."""

    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        await personal(env)
        state = desired(owner, api=FURTHER_API[owner])
        second = hub.add(org_login("b"), owner=owner, kind=KIND)
        env.hub.renewers.clear()
        endpoint.answers.append(tokens())
        found = renewer(env, endpoint)
        await found.tick(state, NOW)
        assert [row[1] for row in await rows(env)] == [second]
        later = NOW + renewal.RENEW_BEFORE_S + 90_000
        if change == "newer_login":
            won = org_login("again", later)
        else:
            won = {"account_id": "acct-1", "kind": "oauth_login", "relogin": "logged_out"}
        hub.add(won, owner=owner, kind=KIND, version=2, record_id=second)
        third = hub.add(org_login("c"), owner=owner, kind=KIND)
        env.hub.renewers.add(owner)
        endpoint.answers.append(tokens(access="access-c2", refresh="refresh-c2"))
        found.listed.clear()  # the next list of the owner
        await found.tick(state, NOW + renewal.RETRY_S)
        assert await rows(env) == []
        assert f"program_pending_dropped owner={owner} id={second} reason=newer_login" in env.log()
        header = hub.served[second].record["header"]
        assert (header["version"], header["author"]) == (2, pid("alice"))
        assert hub.opened(third)["refresh_token"] == "refresh-c2"
        assert [json.loads(request.content)["refresh_token"] for request in endpoint.seen] == ["refresh-b", "refresh-c"]

    run_org(store_dsn, body)


FOLLOWS = desired(api=program_records.API)  # the hub names this device for no owner
LIST = f"/v1/device/subscriptions?owner_id={ORG_A}&kind={KIND}"
PRIMARY = f"/v1/device/credentials/{ORG_A}/{KIND}"
STATE = "/v1/device/state"


def by_id(record_id: str) -> str:
    return f"/v1/device/subscriptions/{record_id}"


async def org_token(env: Env, record_id: str) -> str:
    async with program_records.opened(env.context, ORG_A, KIND, record_id) as (_header, body):
        return str(body["token"])


def test_a_device_that_does_not_renew_reads_a_missed_change_with_its_next_regular_list(store_dsn: str) -> None:
    """The hub's notice of a change was cleared before this device read it. A device that holds the organization's key
    and renews nothing reads the list every `POLL_S` and what it names in another version: both changes and a deletion
    reach it. When nothing changed the list is all; it never asks the provider and writes nothing."""

    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        primary = hub.add(org_login("a"), owner=ORG_A, kind=KIND, primary=True)
        second = hub.add(org_login("b"), owner=ORG_A, kind=KIND)
        third = hub.add(org_login("c"), owner=ORG_A, kind=KIND)
        found = renewer(env, endpoint)

        async def asked(at: float) -> list[str]:
            before = len(env.hub.requests)
            await found.tick(FOLLOWS, at)
            return [item.target for item in env.hub.requests[before:]]

        assert await asked(NOW) == [LIST, *sorted([by_id(second), by_id(third)]), PRIMARY]
        assert await asked(NOW + POLL_S - 1) == []
        assert await asked(NOW + POLL_S) == [LIST]
        hub.add(org_login("a2"), owner=ORG_A, kind=KIND, primary=True, version=2, record_id=primary)
        hub.add(org_login("b2"), owner=ORG_A, kind=KIND, version=2, record_id=second)
        del hub.served[third]
        assert await asked(NOW + 2 * POLL_S - 1) == []
        assert [await org_token(env, record_id) for record_id in (primary, second)] == ["access-a", "access-b"]
        assert await asked(NOW + 2 * POLL_S) == [LIST, by_id(second), PRIMARY]
        assert [await org_token(env, record_id) for record_id in (primary, second)] == ["access-a2", "access-b2"]
        async with env.pool.connection() as conn:
            assert not await program_records.held(conn, ORG_A, KIND, third)
        assert (endpoint.seen, hub.puts, await rows(env), await needs(env)) == ([], [], [], [])
        found = renewer(env, endpoint)  # another start of the daemon
        assert await asked(NOW + 2 * POLL_S + 1) == [LIST]

    run_org(store_dsn, body)


def test_the_regular_list_decides_whether_the_primary_record_is_read(store_dsn: str) -> None:
    """Read when this device caches none, when another record took its place, whatever its version, and when it is gone,
    which purges it; not when the list names the cached one, nor when neither has one."""

    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        first = hub.add(org_login("a"), owner=ORG_A, kind=KIND, primary=True)
        found = renewer(env, endpoint)

        async def asked() -> list[str]:
            found.listed.clear()  # the next regular list
            before = len(env.hub.requests)
            await found.tick(FOLLOWS, NOW)
            return [item.target for item in env.hub.requests[before:]]

        assert [await asked(), await asked()] == [[LIST, PRIMARY], [LIST]]
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.credential_cache WHERE owner_id = %s", (ORG_A,))
        assert [await asked(), await asked()] == [[LIST, PRIMARY], [LIST]]
        assert await org_token(env, first) == "access-a"
        del hub.served[first]
        other = hub.add(org_login("b"), owner=ORG_A, kind=KIND, primary=True)
        assert [await asked(), await asked()] == [[LIST, PRIMARY], [LIST]]
        assert await org_token(env, other) == "access-b"
        del hub.served[other], env.hub.records[(ORG_A, KIND)]
        # an empty list counts once the state says that the hub serves the kind
        assert [await asked(), await asked()] == [[LIST, STATE, PRIMARY], [LIST]]
        assert await env.cache_rows() == []

    run_org(store_dsn, body)


def test_a_regular_list_that_fails_leaves_the_primary_record_unread(store_dsn: str) -> None:
    """The read of the primary record would clear a notice of the further ones; the next reconcile reads both."""

    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        hub.add(org_login("a"), owner=ORG_A, kind=KIND, primary=True)
        hub.list_refusals[ORG_A] = (503, {"error": "unavailable"})
        before = len(env.hub.requests)
        await renewer(env, endpoint).tick(FOLLOWS, NOW)
        assert [item.target for item in env.hub.requests[before:]] == [LIST]
        assert cache.unread(env.context) == {ORG_A}

    run_org(store_dsn, body)


def test_an_empty_regular_list_purges_only_from_a_hub_that_serves_the_kind(store_dsn: str) -> None:
    """The hub's `multi_agent` went off after this device's last desired state: the list is empty although the hub holds
    the records. The cached ones stay; the next reconcile, with the new state, decides. A deletion purges as before."""

    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        second = hub.add(org_login("b"), owner=ORG_A, kind=KIND)
        found = renewer(env, endpoint)

        async def asked() -> list[str]:
            found.listed.clear()  # the next regular list
            before = len(env.hub.requests)
            await found.tick(FOLLOWS, NOW)
            return [item.target for item in env.hub.requests[before:]]

        async def held() -> bool:
            async with env.pool.connection() as conn:
                return await program_records.held(conn, ORG_A, KIND, second)

        assert await asked() == [LIST, by_id(second)]
        hub.programs = False
        assert (await asked(), await held()) == ([LIST, STATE], True)
        assert cache.unread(env.context) == {ORG_A}
        assert f"list_unproven owner={ORG_A} kind={KIND} reason=kind_off" in env.log()
        hub.programs = True
        del hub.served[second]
        assert (await asked(), await held()) == ([LIST, STATE], False)

    run_org(store_dsn, body)


def test_nothing_is_read_regularly_from_an_older_hub_or_without_the_organizations_key(store_dsn: str) -> None:
    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        hub.add(org_login("a"), owner=ORG_A, kind=KIND, primary=True)
        before = len(env.hub.requests)
        await renewer(env, endpoint).tick(desired(api=program_records.API - 1), NOW)
        assert env.hub.requests[before:] == []
        assert await program_records.holding(env.context) == [ORG_A]
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.scope_key WHERE scope = 'cred' AND scope_id = %s", (ORG_A,))
        assert await program_records.is_org(env.context, ORG_A)
        await renewer(env, endpoint).tick(FOLLOWS, NOW)
        assert env.hub.requests[before:] == []

    run_org(store_dsn, body)


UNKNOWN = {"cause": "address_unknown", "blocker": "manual"}
INCOMPLETE = {"cause": "login_incomplete", "blocker": "manual", "version": 1}
DEAD = {"account_id": "acct-1", "kind": "oauth_login", "relogin": renewal.RELOGIN}


def addressed(owner: str) -> dict[str, Any]:
    """The state of a hub that takes the need `address_unknown` (ADR-1892 section 6e)."""
    return {"quota_poll_owners": [owner], "subscriptions": {"api": program_records.API, "addresses": True}}


def test_an_unknown_address_of_an_organizations_record_is_reported_by_its_id(store_dsn: str) -> None:
    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        primary = hub.add(org_login("a", LATER), owner=ORG_A, kind=KIND, primary=True)
        second = hub.add(org_login("b", LATER), owner=ORG_A, kind=KIND)
        need.unnamed(env.context)[ORG_A] = {second: (1, None)}
        found = renewer(env, endpoint)
        await found.tick(BY_ID, NOW)  # a hub that does not take it
        assert dict(await needs(env)) == {primary: None, second: None}
        await found.tick(addressed(ORG_A), NOW + 1)
        await found.tick(addressed(ORG_A), NOW + 2)
        assert (await needs(env))[2:] == [(second, UNKNOWN)]
        need.unnamed(env.context)[ORG_A] = {}
        await found.tick(addressed(ORG_A), NOW + 3)
        assert (await needs(env))[3:] == [(second, None)]
        assert endpoint.seen == []

    run_org(store_dsn, body)


def test_a_login_that_ends_soon_is_reported_by_the_id_of_its_record(store_dsn: str) -> None:
    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        day = 86_400
        end = NOW + 10 * day
        told = org_login("a", NOW + 30 * day, login_ends_at=time_text(end))
        ending = hub.add(told, owner=ORG_A, kind=KIND, primary=True)
        other = hub.add(org_login("b", NOW + 30 * day), owner=ORG_A, kind=KIND)
        state = {**BY_ID, "subscriptions": {**BY_ID["subscriptions"], "login_ends_lead_s": 5 * day}}
        found = renewer(env, endpoint)
        await found.tick(state, NOW)
        assert dict(await needs(env)) == {ending: None, other: None}
        for at in (end - 5 * day, end - 5 * day + 30):
            await found.tick(state, at)
        assert (await needs(env))[2:] == [(ending, {"cause": "login_ending", "blocker": "manual"})]
        assert need.unmeasurable(env.context) == []
        await found.tick(BY_ID, end - 5 * day + 60)  # a hub that does not take it
        assert (await needs(env))[3:] == [(ending, None)]
        assert endpoint.seen == []

    run_org(store_dsn, body)


@pytest.mark.parametrize(("dead", "told"), [(False, [None, UNKNOWN]), (True, [RENEWAL_FAILED])])
def test_the_missing_address_of_a_persons_login_is_reported_unless_its_token_needs_more(
    store_dsn: str, dead: bool, told: list[dict[str, Any] | None]
) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, DEAD if dead else login(LATER))
        need.unnamed(env.context)[ALICE] = {RECORD_ID: (1, None)}
        found = renewer(env, endpoint)
        await found.tick(desired(ALICE, api=program_records.API), NOW)  # a hub that does not take the address
        await found.tick(addressed(ALICE), NOW + 1)
        await found.tick(addressed(ALICE), NOW + 2)
        assert await needs(env, ALICE) == [(RECORD_ID, wanted) for wanted in told]

    run(store_dsn, body)


def test_a_refused_login_nobody_names_keeps_its_need_and_its_record(store_dsn: str) -> None:
    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        dead = hub.add(DEAD, owner=ORG_A, kind=KIND, primary=True)
        need.unnamed(env.context)[ORG_A] = {dead: (1, None)}
        found = renewer(env, endpoint)
        await found.tick(BY_ID, NOW)
        await found.tick(addressed(ORG_A), NOW + 1)
        await found._report(ORG_A, [dead], NOW + 86_400)
        assert await needs(env) == [(dead, RENEWAL_FAILED)]

    run_org(store_dsn, body)


def test_the_version_named_is_the_judged_one(store_dsn: str) -> None:
    """A login stored between the judgement and the report never names its own version, nor is it reported."""

    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        record = hub.add({"kind": "oauth_login", "name": "Seat"}, owner=ORG_A, kind=KIND)
        found = renewer(env, endpoint)
        await found.tick(addressed(ORG_A), NOW)
        assert found.facts[record][1].empty
        hub.add(org_login("new", LATER), owner=ORG_A, kind=KIND, version=2, record_id=record)
        found.sent.clear()
        await found._report(ORG_A, [record], NOW + 1)
        assert await needs(env) == [(record, INCOMPLETE)]

    run_org(store_dsn, body)


def test_a_record_of_the_second_program_waits_for_the_address_round_and_counts_as_unfinished(store_dsn: str) -> None:
    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        record = hub.add({"kind": "oauth_login", "name": "Seat"}, owner=ORG_A, kind=KIND)
        need.judged(env.context)[ORG_A] = {}
        found = renewer(env, endpoint)
        await found.tick(addressed(ORG_A), NOW)
        assert await needs(env) == []
        need.judged(env.context)[ORG_A] = {record: (1, None)}
        await found._report(ORG_A, [record], NOW + 1)
        await found._report(ORG_A, [record], NOW + 2)
        assert await needs(env) == [(record, INCOMPLETE)]
        await found._report(ORG_A, [record], NOW + need.REPEAT_S)
        assert await needs(env) == [(record, INCOMPLETE)]
        # again after `REPEAT_S`: the hub removes the record on a report clearly later than its last write
        await found._report(ORG_A, [record], NOW + 1 + need.REPEAT_S)
        assert await needs(env) == [(record, INCOMPLETE)] * 2

    run_org(store_dsn, body)


def test_a_persons_own_record_of_the_second_program_without_a_login_is_reported_again(store_dsn: str) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, {"kind": "oauth_login", "name": "Seat"})
        found = renewer(env, endpoint)
        for at in (NOW, NOW + 30, NOW + need.REPEAT_S):
            await found.tick(addressed(ALICE), at)
        assert await needs(env, ALICE) == [(RECORD_ID, INCOMPLETE)] * 2

    run(store_dsn, body)


@pytest.mark.parametrize("primary", [False, True])
def test_a_login_stored_again_under_the_same_version_is_never_reported_unfinished(
    store_dsn: str, primary: bool
) -> None:
    """The device judged the record deleted since; the one in its place has the same ID and version."""

    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        unfinished: dict[str, Any] = {"kind": "oauth_login", "name": "Seat"}
        record = hub.add(unfinished, owner=ORG_A, kind=KIND, primary=primary)
        found = renewer(env, endpoint)
        await found.tick(addressed(ORG_A), NOW)
        assert await needs(env) == [(record, INCOMPLETE)]
        hub.add(org_login("new", LATER), owner=ORG_A, kind=KIND, primary=primary, record_id=record)
        await found._report(ORG_A, [record], NOW + need.REPEAT_S)
        assert await needs(env) == [(record, INCOMPLETE)]
        assert not found.facts[record][1].empty
        assert found.items[record].record == hub.served[record].record

    run_org(store_dsn, body)


def test_a_record_the_hub_refuses_is_read_again_with_a_growing_wait(store_dsn: str) -> None:
    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        record = hub.add({"kind": "oauth_login", "name": "Seat"}, owner=ORG_A, kind=KIND)
        found = renewer(env, endpoint)
        await found.tick(addressed(ORG_A), NOW)
        found.sent.clear()
        hub.refusals[record] = (403, {"error": "forbidden"})
        tried = []
        for at in range(0, 1500, 30):
            before = len(hub.asked)
            await found._report(ORG_A, [record], NOW + at)
            tried += [at] * (len(hub.asked) - before)
        assert tried == [0, 30, 90, 210, 450, 1350]

    run_org(store_dsn, body)


@pytest.mark.parametrize("step", ["further", "need"])
def test_a_failing_step_of_an_organization_never_pauses_its_primary_renewal(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    async def body(env: Env, endpoint: Endpoint, hub: SubscriptionHub) -> None:
        primary = hub.add(org_login("a", NOW + renewal.RENEW_BEFORE_S + 5), owner=ORG_A, kind=KIND, primary=True)
        calls: list[str] = []

        async def failing(*_args: Any) -> None:
            calls.append(step)
            raise RuntimeError("broken")

        found = renewer(env, endpoint)
        monkeypatch.setattr(found, {"further": "_further", "need": "_report"}[step], failing)
        await found.tick(BY_ID, NOW)
        assert f"program_renew_failed owner={ORG_A} step={step} error=RuntimeError" in env.log()
        assert found.retry_at == {f"{ORG_A}/{step}": NOW + renewal.RETRY_S}
        endpoint.answers.append(tokens())
        await found.tick(BY_ID, NOW + 6)  # the primary login is due now
        assert hub.opened(primary)["refresh_token"] == NEW_REFRESH
        assert calls == [step]  # the step itself waits for its own retry time

    run_org(store_dsn, body)
