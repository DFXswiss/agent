"""U-RUN-quota (ADR-1882, "every login reports what it needs"; `quota.renewal`, step 5a): the usage endpoint refuses the
access token of a login (`401`) and its renewal fails. Only the provider's own refusal of the renewal says that the
login needs a person. A renewal that failed for a passing reason - a network error, a timeout, `429`, `5xx` - reports
nothing, so the record stays in service, and what was reported before stays; the login is read and renewed again soon,
and the first reading after that withdraws a need.

Every test runs the pollers of the task `quota` for the further subscriptions of the first program and for the records
of the second one, of a person and of an organization, against one transport that plays both provider endpoints."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from agent_runner.quota import need, program_quota, program_renewal
from agent_runner.quota.further import EARLY_RETRY_S, FurtherPoller
from agent_runner.quota.renewal import RETRY_S
from agent_runner.quota.subscription import POLL_S, UNAVAILABLE_S
from agent_runner.sessions.records import time_text

from ..credentials.identity_kit import ORG_A
from ..credentials.kit import ALICE, Env, kit_env
from ..credentials.subscription_kit import KIND, PROGRAM_KIND, SubscriptionHub
from .test_program_quota import USAGE, quota_items

NOW = 1_000_000.0
DAY = 86_400.0
USAGE_URL = "https://usage.example.test/api/oauth/usage"
FIRST_WINDOWS = {
    "five_hour": {"utilization": 12.0, "resets_at": "2027-01-01T00:00:00+00:00"},
    "seven_day": {"utilization": 30.0, "resets_at": "2027-01-05T00:00:00+00:00"},
}
Answer = httpx.Response | type[httpx.TransportError]


@dataclass
class Provider:
    """The usage and the token endpoint of either program: `refused` access tokens get `401`; each renewal takes the
    next of `renewals` (an error class is raised), and without one gives the next login."""

    refused: set[str] = field(default_factory=set)
    renewals: list[Answer] = field(default_factory=list)
    broken: Answer | None = None
    """The answer to every renewal while it is set."""
    reads: list[str] = field(default_factory=list)
    asked: int = 0
    given: int = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return self.usage(request)
        self.asked += 1
        answer = self.broken or (self.renewals.pop(0) if self.renewals else None)
        if answer is None:
            self.given += 1
            tokens = {"access_token": f"access-{self.given}", "refresh_token": f"refresh-{self.given}"}
            return httpx.Response(200, json={**tokens, "token_type": "Bearer", "expires_in": 30 * DAY})
        if isinstance(answer, httpx.Response):
            return httpx.Response(answer.status_code, content=answer.content)
        raise answer("passing", request=request)

    def usage(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/profile"):
            return httpx.Response(404)
        token = request.headers["authorization"].removeprefix("Bearer ")
        self.reads.append(token)
        if token in self.refused:
            return httpx.Response(401, json={"error": {"type": "authentication_error"}})
        return httpx.Response(200, json=USAGE if request.url.host == "chatgpt.com" else FIRST_WINDOWS)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


@dataclass
class Scene:
    """One login of `owner` whose access token the usage endpoint refuses, and the pollers that measure it."""

    env: Env
    hub: SubscriptionHub
    provider: Provider
    kind: str
    owner: str
    id: str
    further: FurtherPoller
    renewing: program_renewal.ProgramRenewer
    program: program_quota.ProgramQuotaPoller

    async def tick(self, at: float) -> None:
        desired = {"quota_poll_owners": [self.owner], "subscriptions": {"api": program_quota.RECORDS_API}}
        if self.kind == KIND:
            await self.further.tick(desired, at)
            return
        await self.renewing.tick(desired, at)
        await self.program.tick(desired, at)

    async def items(self) -> list[tuple[bool, str | None]]:
        """`(it carries windows, the cause of its need)` of every item sent, all of this record."""
        found = await quota_items(self.env)
        assert {item["subscription_id"] for item in found} <= {self.id}
        return [("windows" in item, item["need"]["cause"] if "need" in item else None) for item in found]

    async def causes(self) -> list[str]:
        return [cause for _windows, cause in await self.items() if cause is not None]


Body = Callable[[Scene, Provider], Awaitable[None]]
EVERY_LOGIN = pytest.mark.parametrize(
    ("kind", "owner"),
    [(KIND, ALICE), (KIND, ORG_A), (PROGRAM_KIND, ALICE), (PROGRAM_KIND, ORG_A)],
    ids=["first-person", "first-organization", "second-person", "second-organization"],
)
PASSING = pytest.mark.parametrize(
    "failure",
    [
        httpx.ConnectError,
        httpx.ReadTimeout,
        httpx.Response(500, json={}),
        httpx.Response(503, text="unavailable"),
        httpx.Response(429, json={}),
        httpx.Response(403, text="<html>Just a moment...</html>"),
    ],
    ids=["network", "timeout", "500", "503", "429", "challenge-page"],
)


def run(dsn: str, kind: str, owner: str, body: Body) -> None:
    async def main() -> None:
        async with kit_env(dsn) as env:
            await env.add_ck(owner=owner)
            env.hub.renewers.add(owner)
            env.context.config.claude_token_url = "https://token.example.test/oauth/token"
            env.context.config.claude_oauth_client_id = "client"
            hub = SubscriptionHub(env.hub, state_api=program_quota.RECORDS_API).install()
            login = {
                "token": "access-0",
                "refresh_token": "refresh-0",
                "expires_at": time_text(NOW + 30 * DAY),
                "kind": "oauth_login",
                **({"email": None, "scopes": ["user:profile"]} if kind == KIND else {"account_id": "acct-1"}),
            }
            # a person holds one record of the second program, the primary one
            primary = kind == PROGRAM_KIND and owner == ALICE
            record = hub.add(login, owner=owner, kind=kind, primary=primary)
            provider = Provider(refused={"access-0"})
            further = FurtherPoller(context=env.context, url=USAGE_URL, client=provider.client)
            renewing = program_renewal.ProgramRenewer(context=env.context, client=provider.client)
            program = program_quota.ProgramQuotaPoller(context=env.context, client=provider.client)
            renewing.central = program.central = lambda *_args: True
            program.settle = renewing.usage_settled
            await body(Scene(env, hub, provider, kind, owner, record, further, renewing, program), provider)

    asyncio.run(main())


@EVERY_LOGIN
@PASSING
def test_a_renewal_that_fails_for_a_passing_reason_reports_nothing_and_is_tried_again_soon(
    store_dsn: str, kind: str, owner: str, failure: Answer
) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        provider.renewals.append(failure)
        await scene.tick(NOW)
        assert (provider.reads, provider.asked) == (["access-0"], 1)
        assert await scene.items() == []  # neither a need nor "not readable": the record stays in service
        assert need.unmeasurable(scene.env.context) == []
        await scene.tick(NOW + EARLY_RETRY_S[0])  # read again soon; the renewal itself waits for its own time
        assert (len(provider.reads), provider.asked) == (2, 1)
        later = NOW + EARLY_RETRY_S[0] + EARLY_RETRY_S[1]
        await scene.tick(later)
        assert provider.asked == 2
        await scene.tick(later + 1)
        assert provider.reads[-1] == "access-1"
        assert (True, None) in await scene.items()
        assert await scene.causes() == []

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_an_outage_of_the_token_endpoint_never_takes_the_login_out_of_service(
    store_dsn: str, kind: str, owner: str
) -> None:
    """The outage outlasts the early tries: the login is read with every round then, not once a day, and works again
    with the first round after its end."""

    async def body(scene: Scene, provider: Provider) -> None:
        provider.broken = httpx.Response(503)
        end = int(NOW + 3 * 3600)
        for at in range(int(NOW), end, 30):
            await scene.tick(float(at))
        assert await scene.items() == []
        assert provider.asked < 60  # a few per round, never one per tick
        provider.broken = None
        for at in range(end, int(end + POLL_S + 60), 30):
            await scene.tick(float(at))
        assert provider.reads[-1] == "access-1"
        assert (True, None) in await scene.items()
        assert await scene.causes() == []

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_need_stays_while_the_renewal_fails_for_a_passing_reason_and_ends_with_the_next_reading(
    store_dsn: str, kind: str, owner: str
) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused.add("access-1")
        await scene.tick(NOW)
        if kind == KIND:  # its renewed login is renewed on; only an answer of the token endpoint settles it
            provider.renewals.append(httpx.Response(401, json={"error": "refresh_token_reused"}))
        await scene.tick(NOW + 1)  # the renewed login is refused as well
        assert await scene.causes() == ["renewal_failed"]
        before = await scene.items()
        again = NOW + 1 + UNAVAILABLE_S
        provider.renewals.append(httpx.ConnectError)
        await scene.tick(again)
        assert await scene.items() == before  # neither withdrawn nor reported again
        await scene.tick(again + RETRY_S)
        await scene.tick(again + RETRY_S + 1)
        after = (await scene.items())[len(before) :]
        assert (True, None) in after
        assert [cause for _windows, cause in after] == [None] * len(after)
        assert need.unmeasurable(scene.env.context) == []

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
@pytest.mark.parametrize(
    "answer",
    [httpx.Response(400, json={"error": "invalid_grant"}), httpx.Response(401, json={"error": {"code": "expired"}})],
    ids=["invalid-grant", "401"],
)
def test_a_renewal_the_provider_refuses_is_reported_at_once(
    store_dsn: str, kind: str, owner: str, answer: httpx.Response
) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        provider.broken = answer
        await scene.tick(NOW)
        await scene.tick(NOW + 1)
        assert set(await scene.causes()) == {"renewal_failed"}
        [(record, since, _wanted)] = need.unmeasurable(scene.env.context)
        assert (record, since <= NOW + 1) == (scene.id, True)

    run(store_dsn, kind, owner, body)
