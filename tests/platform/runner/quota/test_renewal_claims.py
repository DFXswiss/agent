"""U-RUN-quota (ADR-092 section 2, 05-runner.md section 10.6; `quota.claims`): one device at a time renews a
subscription login at the provider, for either agent program, a person's or an organization's, primary or further.

Two devices with a store each share one hub and one provider that replaces the refresh token with every renewal and
refuses one it has seen. Their rounds overlap while the election moves from the one to the other: whichever of them asks
the provider, it is asked once and the login stays. A hub without claims, a refusal and a broken connection are cases of
their own."""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest

from agent_cli.pg import create_database, drop_database
from agent_runner.quota import claims, program_quota
from agent_runner.quota.renewal import EARLY_RETRY_S
from agent_runner.reconcile import state
from agent_runner.store.migrate import migrate
from agent_runner.sync.http import HubTransportError

from ..credentials.kit import Env, kit_env
from ..credentials.subscription_kit import KIND, PROGRAM_KIND, SubscriptionHub
from .test_passing_renewal_failures import EVERY_LOGIN, NOW, PRIMARY, Provider, Scene, is_primary, login_of

ASKS_THE_STATE = claims.named_now
"""The real reading of an older hub's election, taken before the suites' fixture replaces it."""
REFRESH = re.compile(rb"refresh-\w+")
Round = Callable[[], Awaitable[None]]


@dataclass
class Rotating(Provider):
    """A provider that takes every refresh token once; `meanwhile` runs while the next renewal is under way, `between`
    after the next reading was refused and before its answer arrives."""

    seen: list[bytes] = field(default_factory=list)
    twice: list[bytes] = field(default_factory=list)
    meanwhile: Round | None = None
    between: Round | None = None

    async def answer(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            found = self.handler(request)
            if self.between is not None:
                happens, self.between = self.between, None
                await happens()
            return found
        [token] = REFRESH.findall(request.content)
        if token in self.seen:
            self.twice.append(token)
            return httpx.Response(400, json={"error": "invalid_grant"})
        self.seen.append(token)
        if self.meanwhile is not None:
            happens, self.meanwhile = self.meanwhile, None
            await happens()
        return self.handler(request)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.answer))


@dataclass
class Election:
    """The hub of both devices: whom it elects, and the claims it gives (`agent_hub.credentials.claims`)."""

    elected: str = "a"
    held: str | None = None
    asked: list[tuple[str, int, bool]] = field(default_factory=list)
    """`(device, version, claimed)` of every claim, in order."""
    failure: tuple[int, dict[str, Any]] | None = None
    states: int = 0

    def install(self, env: Env, hub: SubscriptionHub, device: str, owner: str) -> None:
        original = env.hub.route

        def route(method: str, target: str, body: Any) -> tuple[int, dict[str, Any]]:
            path = urlsplit(target).path
            if (method, path) == ("POST", claims.TARGET):
                env.hub.check("api/device-renewal-claims-post.request.json", body)
                if self.failure is not None:
                    return self.failure
                version = hub.served[body["subscription_id"]].record["header"]["version"]
                claimed = self.elected == device and body["version"] == version and self.held in (None, device)
                self.asked.append((device, body["version"], claimed))
                if claimed:
                    self.held = device
                answer = {"claimed": claimed}
                env.hub.check("api/device-renewal-claims-post.response.json", answer)
                return 200, answer
            status, found = original(method, target, body)
            if (method, path) == ("GET", "/v1/device/state") and status == 200:
                self.states += 1
                found = {**found, "quota_poll_owners": [owner] if self.elected == device else []}
            return status, found

        env.hub.route = route  # type: ignore[method-assign]


@dataclass
class Pair:
    """Two devices that read the same login."""

    a: Scene
    b: Scene
    provider: Rotating
    election: Election

    async def moved(self) -> None:
        """The election names the other device, which makes a whole round at once."""
        self.election.elected = "b"
        await self.b.tick(NOW + 1)


@asynccontextmanager
async def _pair(dsns: tuple[str, str], kind: str, owner: str, *, announced: bool) -> AsyncIterator[Pair]:
    provider, election = Rotating(refused={"access-0"}), Election()
    async with kit_env(dsns[0]) as first, kit_env(dsns[1]) as second:
        scenes: list[Scene] = []
        stored = PROGRAM_KIND if kind == PROGRAM_KIND else KIND
        record = ""
        for name, env in (("a", first), ("b", second)):
            await env.add_ck(owner=owner)
            env.hub.renewers.add(owner)
            env.context.config.claude_token_url = "https://token.example.test/oauth/token"
            env.context.config.claude_oauth_client_id = "client"
            hub = SubscriptionHub(env.hub, state_api=program_quota.RECORDS_API).install()
            if scenes:  # one hub: both devices read and write the same records
                hub.served, env.hub.records = scenes[0].hub.served, scenes[0].env.hub.records
            else:
                record = hub.add(login_of(kind, "0"), owner=owner, kind=stored, primary=is_primary(kind, owner))
            election.install(env, hub, name, owner)
            scenes.append(Scene(env, hub, provider, kind, owner, record, claims=announced))
            if kind == PRIMARY:
                await scenes[-1].notice()
        yield Pair(scenes[0], scenes[1], provider, election)


@pytest.fixture
def two_stores(store_dsn: str, runner_pg_admin: str) -> Iterator[tuple[str, str]]:
    name = "t_run_" + uuid.uuid4().hex[:12]
    other = create_database(runner_pg_admin, name)
    assert migrate(other).status == "applied"
    yield store_dsn, other
    drop_database(runner_pg_admin, name)


def run(
    dsns: tuple[str, str], kind: str, owner: str, body: Callable[[Pair], Awaitable[None]], *, announced: bool = True
) -> None:
    async def main() -> None:
        async with _pair(dsns, kind, owner, announced=announced) as pair:
            await body(pair)

    asyncio.run(main())


@EVERY_LOGIN
def test_a_renewal_under_way_keeps_the_newly_elected_device_from_asking(
    two_stores: tuple[str, str], kind: str, owner: str
) -> None:
    """The election moves while the first device's request is at the provider. The other device reads the refused login
    and wants to renew it as well: the hub gives it no claim. The first device writes its renewal, the other reads
    it."""

    async def body(pair: Pair) -> None:
        pair.provider.meanwhile = pair.moved
        await pair.a.tick(NOW)
        assert pair.election.asked == [("a", 1, True), ("b", 1, False)]
        assert (pair.provider.asked, pair.provider.twice) == (1, [])
        assert await pair.b.causes() == []  # nothing is known of the login: no need, and it stays in service
        assert pair.a.hub.served[pair.a.id].record["header"]["version"] == 2
        await pair.b.notice()
        await pair.b.tick(NOW + EARLY_RETRY_S[0] + 1)
        await pair.b.tick(NOW + EARLY_RETRY_S[0] + 2)
        assert pair.provider.reads[-1] == "access-1"
        assert (True, None) in await pair.b.items()
        assert (pair.provider.asked, pair.provider.twice) == (1, [])

    run(two_stores, kind, owner, body)


@EVERY_LOGIN
def test_a_refusal_read_before_the_election_moved_renews_nothing_after_it(
    two_stores: tuple[str, str], kind: str, owner: str
) -> None:
    """The first device gets the `401` of a round it began while it was elected; the other one renewed the login in
    between. The first one asks the provider for nothing."""

    async def body(pair: Pair) -> None:
        pair.provider.between = pair.moved
        await pair.a.tick(NOW)
        assert [found for found in pair.election.asked if found[2]] == [("b", 1, True)]
        assert (pair.provider.asked, pair.provider.twice) == (1, [])
        assert await pair.a.causes() == []
        assert pair.a.hub.served[pair.a.id].record["header"]["version"] == 2

    run(two_stores, kind, owner, body)


@EVERY_LOGIN
@pytest.mark.parametrize("failure", [(503, {"error": "unavailable"}), (403, {"error": "forbidden"})])
def test_an_unanswered_claim_is_a_passing_failure(
    two_stores: tuple[str, str], kind: str, owner: str, failure: tuple[int, dict[str, Any]]
) -> None:
    async def body(pair: Pair) -> None:
        pair.election.failure = failure
        await pair.a.tick(NOW)
        assert (pair.provider.asked, await pair.a.items()) == (0, [])
        assert f"runner.renewal renewal_not_claimed id={pair.a.id} version=1 error=" in pair.a.env.log()
        pair.election.failure = None
        await pair.a.tick(NOW + EARLY_RETRY_S[0])
        await pair.a.tick(NOW + EARLY_RETRY_S[0] + EARLY_RETRY_S[1])
        assert (pair.provider.asked, pair.election.asked) == (1, [("a", 1, True)])

    run(two_stores, kind, owner, body)


@EVERY_LOGIN
def test_an_older_hub_is_asked_for_its_election_right_before_the_renewal(
    two_stores: tuple[str, str], monkeypatch: pytest.MonkeyPatch, kind: str, owner: str
) -> None:
    """Mixed operation, a new runner and a hub without claims: the state of the round named this device, the one the hub
    answers now names the other. No renewal, and none on a state that does not come; the elected device renews."""
    monkeypatch.setattr(claims, "named_now", ASKS_THE_STATE)

    async def body(pair: Pair) -> None:
        pair.provider.between = pair.moved
        await pair.a.tick(NOW)
        assert (pair.provider.asked, pair.provider.twice, pair.election.asked) == (1, [], [])
        assert pair.a.hub.served[pair.a.id].record["header"]["version"] == 2
        assert pair.election.states >= 1

    run(two_stores, kind, owner, body, announced=False)


@EVERY_LOGIN
def test_a_state_an_older_hub_does_not_answer_renews_nothing(
    two_stores: tuple[str, str], monkeypatch: pytest.MonkeyPatch, kind: str, owner: str
) -> None:
    monkeypatch.setattr(claims, "named_now", ASKS_THE_STATE)

    async def body(pair: Pair) -> None:
        async def broken(*_args: Any, **_options: Any) -> None:
            raise HubTransportError("down")

        with monkeypatch.context() as patch:
            patch.setattr(state, "fetch_state", broken)
            await pair.a.tick(NOW)
        assert (pair.provider.asked, await pair.a.items()) == (0, [])

    run(two_stores, kind, owner, body, announced=False)


@pytest.mark.parametrize(
    ("answer", "after", "expected"),
    [
        ({"claimed": True}, 0.0, True),
        ({"claimed": True}, claims.USE_S - 1, True),
        ({"claimed": True}, claims.USE_S, False),  # the device slept: another one may have taken the claim over
        ({"claimed": True}, -1.0, False),  # its clock was set back
        ({"claimed": False}, 0.0, False),
        ({}, 0.0, False),
        ({"claimed": 1}, 0.0, False),
    ],
)
def test_a_claim_is_used_at_once_or_not_at_all(
    monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any], after: float, expected: bool
) -> None:
    clock = [NOW]
    sent: list[tuple[str, str, Any]] = []

    async def request(method: str, target: str, body: Any) -> dict[str, Any]:
        sent.append((method, target, body))
        clock[0] += after
        return answer

    sync = SimpleNamespace(wall=lambda: clock[0], client=SimpleNamespace(request=request))
    context = SimpleNamespace(log=SimpleNamespace(write=lambda _text: None, flush=lambda: None))
    monkeypatch.setattr(claims, "runtime", lambda _context: sync)
    desired = {"subscriptions": {claims.FLAG: True}}
    assert asyncio.run(claims.allowed(context, desired, owner="o", record_id="r", version=3)) is expected
    assert sent == [("POST", claims.TARGET, {"owner_id": "o", "subscription_id": "r", "version": 3})]
    # a device that is not enrolled has no hub to ask
    monkeypatch.setattr(claims, "runtime", lambda _context: None)
    assert not asyncio.run(claims.allowed(context, desired, owner="o", record_id="r", version=3))
    monkeypatch.setattr(claims, "named_now", ASKS_THE_STATE)
    assert not asyncio.run(claims.allowed(context, None, owner="o", record_id="r", version=3))


@pytest.mark.parametrize(
    ("desired", "expected"),
    [
        (None, False),
        ({}, False),
        ({"subscriptions": None}, False),
        ({"subscriptions": {"api": 11}}, False),
        ({"subscriptions": {"renewal_claims": 1}}, False),
        ({"subscriptions": {"renewal_claims": True}}, True),
    ],
)
def test_the_hub_that_gives_claims_says_so(desired: dict[str, Any] | None, expected: bool) -> None:
    assert claims.announced(desired) is expected
