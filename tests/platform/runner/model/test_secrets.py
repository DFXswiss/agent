"""U-RUN-hygiene for model access and quotas: the owner's API key and subscription token and the platform key never
reach a log line, the outbox, the hub, the store in plaintext or the session request; they go only to the gateway
(`PUT .../credential`) and to the usage endpoints (05-runner.md sections 2.6, 10.2, 10.6; repository rule: no
secrets in output).

Sessions of every kind are started, their usage is journaled, the credential is renewed and withdrawn, quotas and the
platform spend are polled against the usage double and the outbox is pushed; afterwards every log line, every outbox
body (opened), every item and request the hub received and every row of every table of the runner schema are scanned
for the secrets' markers.

The same proof holds for the second agent program's direct path (owner decision of 2026-12-14: its key and its
subscription login get every protection the first program's credentials have): its sessions run on the owner's
`openai_api_key` and `openai_subscription`, and the login is renewed at the program's token endpoint
(`quota.program_renewal`) instead of the first program's quota poll. The record kinds of the family are admitted with
`with_family_kinds` (the closed list is the hub's side, PR-A/B).
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from agent_runner import registry
from agent_runner.credentials import cache
from agent_runner.model.reconcile import STEPS
from agent_runner.orgs.book import book_for
from agent_runner.quota import program_renewal
from agent_runner.quota.openrouter import SpendPoller
from agent_runner.quota.subscription import SubscriptionPoller
from agent_runner.reconcile.engine import Run
from agent_runner.sessions.consume import VmJournal
from agent_runner.sessions.start import Starter
from agent_runner.vm import records as vm_records

from ..credentials.kit import with_family_kinds
from ..quota.double import USAGE_PATH, UsageDouble
from ..sessions.kit import KEY, desired, session_id
from .kit import (
    ALICE,
    API_KEY,
    MARKERS,
    OPENAI_KEY,
    OPENAI_TOKEN,
    RECORD_KINDS,
    SECOND,
    TOKEN,
    Env,
    Kit,
    api_key_body,
    attach,
    model_env,
    model_kit,
    openai_key_body,
    openai_login_body,
    own_records,
    program_fields,
    store_record,
    subscription_body,
)

NOW = 1_795_000_000.0
USAGE = {"model": "claude-opus-5-5", "input_tokens": 10, "output_tokens": 2, "cache_read_tokens": 0,
         "cache_write_tokens": 0, "thinking_tokens": 0, "context_window_tokens": 1_000_000, "request_bytes": 1,
         "response_bytes": 1, "status": 200}  # fmt: skip
RENEWED_TOKEN = "test-program-token-2-TOKENMARKER-0123456789abcdef"
RENEWED_REFRESH = "test-program-refresh-2-SECRETMARKER-0123456789abcdef"


async def journal_usage(found: Kit, row: Any, sessions: int) -> None:
    for n in range(1, sessions + 1):
        found.guest.emit(session_id(n), "usage", {"request_id": f"r{n}", **USAGE})
    stopping = asyncio.Event()
    reader = VmJournal(found.session_env, row, handlers=registry.journal_handlers())
    task = asyncio.ensure_future(reader.run(stopping))
    for _ in range(6000):  # up to 30 s (a loaded device), returns as soon as reached
        if found.guest.acked == found.guest.records[-1].seq:
            break
        await asyncio.sleep(0.005)
    stopping.set()
    await task


async def scanned(found: Kit, env: Env) -> list[str]:
    """Every log line, outbox body, hub item and request, store row and session request as text."""
    texts = [*found.lines, env.log()]
    texts += [json.dumps(body) for _kind, body in await found.outbox()]
    texts += [json.dumps(item) for item in env.hub.items()]
    texts += [request.raw.decode("utf-8", "replace") + json.dumps(request.body) for request in env.hub.requests]
    tables = [row[0] for row in await env.rows(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'runner'")]  # fmt: skip
    for table in tables:
        texts += [str(row[0]) for row in await env.rows(f"SELECT row_to_json(t)::text FROM runner.{table} t")]
    texts += [json.dumps(value) for name, value in found.guest.calls if name == "create_session"]
    return texts


async def started(env: Env, program: str | None) -> Kit:
    """The owner's records of the program's family, a session on each own access (and, for the first program, one on
    the platform's), their usage journaled."""
    own_records(env, program)
    found = await model_kit(env)
    attach(found)
    starter = Starter(found.session_env)
    preferences = ("subscription", "api_key", "platform") if program is None else ("subscription", "api_key")
    for n, preference in enumerate(preferences, start=1):
        own = preference != "platform"
        wanted = desired(n, model_access_pref=preference, **(program_fields(program) if own else {}))
        assert (await starter.start(wanted)).started
    row = await vm_records.get(env.pool, "vm-00000001")
    assert row is not None
    await journal_usage(found, row, len(preferences))
    return found


async def renew_the_program_login(env: Env) -> None:
    """The second program's quota side: its subscription login is renewed at the program's token endpoint (the
    provider rotates the refresh token) and written to the hub as the one renewing device."""
    env.hub.renewers.add(ALICE)
    seen: list[httpx.Request] = []

    def endpoint(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"access_token": RENEWED_TOKEN, "refresh_token": RENEWED_REFRESH})

    renewer = program_renewal.ProgramRenewer(
        context=env.context, client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(endpoint))
    )
    assert await renewer.renew(ALICE, NOW, force=True)
    assert len(seen) == 1


@pytest.mark.parametrize("program", [None, SECOND])
def test_no_secret_leaves_the_gateway_path(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, program: str | None
) -> None:
    secrets = (KEY, API_KEY, TOKEN) if program is None else (KEY, OPENAI_KEY, OPENAI_TOKEN, RENEWED_TOKEN)
    assert all(any(marker in secret for marker in MARKERS) for secret in (*secrets, RENEWED_REFRESH))
    kinds = RECORD_KINDS[program]
    if program is not None:
        with_family_kinds(monkeypatch)

    async def main() -> None:
        async with model_env(store_dsn) as env:
            found = await started(env, program)
            # renewal with a new version, then withdrawal of the subscription
            renewed = api_key_body(API_KEY + "-2") if program is None else openai_key_body(OPENAI_KEY + "-2")
            store_record(env, kinds["api_key"], renewed, version=2)
            await cache.refresh_owner(env.context, ALICE)
            run = Run(context=env.context, sync=env.sync, book=book_for(env.context))
            run.desired = {}
            await STEPS[0].run(run)
            del env.hub.records[(ALICE, kinds["subscription"])]
            await cache.refresh_owner(env.context, ALICE)
            assert (await found.stored(session_id(1))).state == "failed"  # withdrawn
            # quota and spend polling, and for the second program the renewal of its login
            login = subscription_body() if program is None else openai_login_body()
            store_record(env, kinds["subscription"], login, version=2)
            await cache.refresh_owner(env.context, ALICE)
            if program is not None:
                await renew_the_program_login(env)
            with UsageDouble(TOKEN, offset=3) as double:
                if program is None:
                    polls = SubscriptionPoller(context=env.context, url=double.url + USAGE_PATH)
                    await polls.tick({"quota_poll_owners": [ALICE]}, NOW)
                double.token = KEY
                spend = SpendPoller(context=env.context, upstream=double.url + "/api", key=lambda: KEY)
                await spend.tick(NOW)
                assert len(double.requests) == (2 if program is None else 1)
                assert spend.fetched_at == NOW
            await env.sync.pusher.drain()

            sent = [json.dumps(value) for name, value in found.guest.calls if name == "put_credential"]
            for secret in secrets[1:3]:  # the owner's key and login token went to the gateway (and only there)
                assert any(secret in text for text in sent)
            if program is None:
                assert any(KEY in text for text in sent)
            texts = await scanned(found, env)
            assert len(texts) > 20
            assert [kind for kind, _body in await found.outbox()].count("quota") == (1 if program is None else 0)
            assert not [text for text in texts if any(marker in text for marker in MARKERS)]

    asyncio.run(main())
