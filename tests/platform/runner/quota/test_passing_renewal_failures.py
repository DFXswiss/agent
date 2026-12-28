"""U-RUN-quota (ADR-1882, "Built: the need of every login"; `quota.renewal`, step 5a): the usage endpoint refuses the
access token of a login (`401`) and its renewal fails. Only the provider's own refusal says that the login needs a
person: of the renewal, or of the renewed login. A renewal that failed for a passing reason - a network error, a
timeout, `429`, `5xx` - reports nothing, so the record stays in service, and what was reported before stays; the
monitoring counts the time, the login is read and renewed again soon, and the first reading after that withdraws a
need. A `403` of the usage endpoint proves no dead login: it reports no need.

Every test runs the pollers of the task `quota` for the subscriptions of the first program, a person's primary one
(`PRIMARY`) and the further ones, and for the records of the second one, a person's primary and further one
(`PROGRAM_FURTHER`) and an organization's, against one transport that plays both provider endpoints."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import httpx
import pytest

from agent_runner.credentials import cache, program_records, subscriptions
from agent_runner.quota import need, program_quota, program_renewal
from agent_runner.quota.further import FurtherPoller
from agent_runner.quota.renewal import EARLY_RETRY_S, RETRY_S
from agent_runner.quota.subscription import POLL_S, UNAVAILABLE_S, SubscriptionPoller
from agent_runner.sessions.records import time_text

from ..credentials.identity_kit import ORG_A
from ..credentials.kit import ALICE, Env, kit_env
from ..credentials.subscription_kit import KIND, PROGRAM_KIND, SubscriptionHub
from .test_program_quota import USAGE, quota_items

NOW = 1_000_000.0
DAY = 86_400.0
PRIMARY = "first-primary"
"""The `kind` of a scene for a person's primary record of the first program."""
PROGRAM_FURTHER = "second-further"
"""The `kind` of a scene for a person's further record of the second program, which a hub names from
`program_records.PERSONAL_API` on."""
USAGE_URL = "https://usage.example.test/api/oauth/usage"
FIRST_WINDOWS = {
    "five_hour": {"utilization": 12.0, "resets_at": "2027-01-01T00:00:00+00:00"},
    "seven_day": {"utilization": 30.0, "resets_at": "2027-01-05T00:00:00+00:00"},
}
Answer = httpx.Response | type[httpx.TransportError]


@dataclass
class Provider:
    """The usage and the token endpoint of either program: `refused` access tokens get `401`, `forbidden` ones `403`;
    each renewal takes the next of `renewals` (an error class is raised), and without one gives the next login."""

    refused: set[str] = field(default_factory=set)
    forbidden: set[str] = field(default_factory=set)
    during: Callable[[], object] | None = None
    """What happens at the hub while the next renewal is under way."""
    reading: Callable[[], object] | None = None
    """What happens at the hub while the next reading is under way."""
    empty: bool = False
    """The usage document names no window."""
    renewals: list[Answer] = field(default_factory=list)
    broken: Answer | None = None
    """The answer to every renewal while it is set."""
    down: bool = False
    """The usage endpoint is not reached."""
    reads: list[str] = field(default_factory=list)
    asked: int = 0
    given: int = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return self.usage(request)
        self.asked += 1
        if self.during is not None:
            happens, self.during = self.during, None
            happens()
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
        if self.down:
            raise httpx.ConnectError("down", request=request)
        token = request.headers["authorization"].removeprefix("Bearer ")
        self.reads.append(token)
        if self.reading is not None:
            happens, self.reading = self.reading, None
            happens()
        if token in self.refused:
            return httpx.Response(401, json={"error": {"type": "authentication_error"}})
        if token in self.forbidden:
            return httpx.Response(403, json={"error": {"type": "permission_error"}})
        if self.empty:
            return httpx.Response(200, json={})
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
    api: int = program_quota.RECORDS_API
    takes: bool = True
    """The hub takes the renewal of a first-program primary login."""
    central: bool = True
    """This device is a central executor."""
    first: SubscriptionPoller = field(init=False)
    further: FurtherPoller = field(init=False)
    renewing: program_renewal.ProgramRenewer = field(init=False)
    program: program_quota.ProgramQuotaPoller = field(init=False)

    def __post_init__(self) -> None:
        self.start()

    def start(self) -> None:
        """A start of the daemon: only the store stays."""
        context, client = self.env.context, self.provider.client
        need.watch_for(context, "further").since.clear()
        need.watch_for(context, "primary").since.clear()
        need.watch_for(context, "program").since.clear()
        self.first = SubscriptionPoller(context=context, url=USAGE_URL, client=client)
        self.further = FurtherPoller(context=context, url=USAGE_URL, client=client)
        self.renewing = program_renewal.ProgramRenewer(context=context, client=client)
        self.program = program_quota.ProgramQuotaPoller(context=context, client=client)
        self.first.central = self.renewing.central = self.program.central = lambda *_args: self.central
        self.program.settle = self.renewing.usage_settled

    @property
    def record_kind(self) -> str:
        return record_kind(self.kind)

    @property
    def primary(self) -> bool:
        return is_primary(self.kind, self.owner)

    def store_login(self, body: dict[str, object], version: int) -> None:
        """The hub stores another login under the ID of the record."""
        self.hub.add(
            body, owner=self.owner, kind=self.record_kind, primary=self.primary, version=version, record_id=self.id
        )

    async def notice(self) -> None:
        """The device reads the record again, as after the hub's notice of a change."""
        if self.primary:
            await cache.fetch(self.env.context, self.owner, self.record_kind)
        else:
            await subscriptions.fetch(self.env.context, self.id, self.record_kind)

    async def tick(self, at: float) -> None:
        section = {"api": self.api, **({"primary_renewal": True} if self.takes else {})}
        desired = {"quota_poll_owners": [self.owner], "subscriptions": section}
        if self.kind == PRIMARY:
            await self.first.tick(desired, at)
            return
        if self.kind == KIND:
            await self.further.tick(desired, at)
            return
        await self.renewing.tick(desired, at)
        await self.program.tick(desired, at)

    async def items(self) -> list[tuple[bool, str | None]]:
        """`(it carries windows, the cause of its need)` of every item sent, all of this record."""
        found = await quota_items(self.env)
        # an item without an ID is one of the owner's primary record
        assert {item.get("subscription_id", self.id) for item in found} <= {self.id}
        return [("windows" in item, item["need"]["cause"] if "need" in item else None) for item in found]

    async def causes(self) -> list[str]:
        return [cause for _windows, cause in await self.items() if cause is not None]


Body = Callable[[Scene, Provider], Awaitable[None]]
EVERY_LOGIN = pytest.mark.parametrize(
    ("kind", "owner"),
    [
        (PRIMARY, ALICE),
        (KIND, ALICE),
        (KIND, ORG_A),
        (PROGRAM_KIND, ALICE),
        (PROGRAM_FURTHER, ALICE),
        (PROGRAM_KIND, ORG_A),
    ],
    ids=[
        "first-primary",
        "first-person",
        "first-organization",
        "second-primary",
        "second-person",
        "second-organization",
    ],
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


def is_primary(kind: str, owner: str) -> bool:
    """A person's record of the second program is the primary one, unless the scene is `PROGRAM_FURTHER`."""
    return kind == PRIMARY or (kind == PROGRAM_KIND and owner == ALICE)


def record_kind(kind: str) -> str:
    """The kind of the record a scene of `kind` measures."""
    return PROGRAM_KIND if kind in (PROGRAM_KIND, PROGRAM_FURTHER) else KIND


def login_of(kind: str, label: str) -> dict[str, object]:
    """A full login of the program `kind` that is not due."""
    return {
        "token": f"access-{label}",
        "refresh_token": f"refresh-{label}",
        "expires_at": time_text(NOW + 30 * DAY),
        "kind": "oauth_login",
        **({"email": None, "scopes": ["user:profile"]} if record_kind(kind) == KIND else {"account_id": "acct-1"}),
    }


def run(dsn: str, kind: str, owner: str, body: Body, *, login: dict[str, object] | None = None) -> None:
    async def main() -> None:
        async with kit_env(dsn) as env:
            await env.add_ck(owner=owner)
            env.hub.renewers.add(owner)
            env.context.config.claude_token_url = "https://token.example.test/oauth/token"
            env.context.config.claude_oauth_client_id = "client"
            api = program_records.PERSONAL_API if kind == PROGRAM_FURTHER else program_quota.RECORDS_API
            hub = SubscriptionHub(env.hub, state_api=api).install()
            stored, primary = record_kind(kind), is_primary(kind, owner)
            record = hub.add(login or login_of(kind, "0"), owner=owner, kind=stored, primary=primary)
            provider = Provider(refused={"access-0"})
            scene = Scene(env, hub, provider, kind, owner, record, api)
            if kind == PRIMARY:
                await scene.notice()
            await body(scene, provider)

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
        assert need.unmeasurable(scene.env.context) == [(scene.id, NOW, need.WAITING)]  # the monitoring alone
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
    """The outage outlasts the early tries: the login is read with every round then, not once a day and without another
    early sequence, and works again with the first round after its end. The monitoring counts from its first moment
    (alert after 30 minutes)."""

    async def body(scene: Scene, provider: Provider) -> None:
        provider.broken = httpx.Response(503)
        end = int(NOW + 3 * 3600)
        read: list[int] = []
        for at in range(int(NOW), end, 30):
            before = len(provider.reads)
            await scene.tick(float(at))
            read.extend([at - int(NOW)] * (len(provider.reads) - before))
        assert read == [0, 30, 90, 210, 450, *range(450 + int(POLL_S), 3 * 3600, int(POLL_S))]
        assert await scene.items() == []
        assert provider.asked <= len(read)
        assert need.unmeasurable(scene.env.context) == [(scene.id, NOW, need.WAITING)]
        provider.broken = None
        for at in range(end, int(end + POLL_S + 60), 30):
            await scene.tick(float(at))
        assert provider.reads[-1] == "access-1"
        assert (True, None) in await scene.items()
        assert await scene.causes() == []
        assert need.unmeasurable(scene.env.context) == []

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_login_that_stays_refused_is_renewed_once_and_then_only_after_a_day(
    store_dsn: str, kind: str, owner: str
) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused |= {"access-1", "access-2"}
        for at in range(int(NOW), int(NOW + 3600), 30):
            await scene.tick(float(at))
        assert (provider.asked, provider.reads) == (1, ["access-0", "access-1"])
        assert await scene.causes() == ["renewal_failed"]
        await scene.tick(NOW + 30 + UNAVAILABLE_S)
        await scene.tick(NOW + 60 + UNAVAILABLE_S)
        assert (provider.asked, provider.reads[2:]) == (2, ["access-1", "access-2"])

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_403_of_the_usage_endpoint_reports_no_need_and_asks_for_no_renewal(
    store_dsn: str, kind: str, owner: str
) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused, provider.forbidden = set(), {"access-0"}
        for at in range(int(NOW), int(NOW + 3600), 30):
            await scene.tick(float(at))
        assert (provider.asked, provider.reads) == (0, ["access-0"])
        items = await scene.items()  # the renewal of the second program reports the need with an item of its own
        assert (set(items), len(items)) == ({(False, None)}, 2 if scene.record_kind == PROGRAM_KIND else 1)
        [(record, since, wanted)] = need.unmeasurable(scene.env.context)
        assert (record, since, wanted.cause) == (scene.id, NOW, "token_refused")
        provider.forbidden.clear()
        await scene.tick(NOW + UNAVAILABLE_S)
        assert (True, None) in await scene.items()
        assert need.unmeasurable(scene.env.context) == []

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_403_withdraws_no_need_the_provider_proved_before(store_dsn: str, kind: str, owner: str) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        provider.broken = httpx.Response(401, json={"error": "refresh_token_reused"})
        await scene.tick(NOW)
        assert await scene.causes() == ["renewal_failed"]
        provider.refused, provider.forbidden = set(), {"access-0"}
        await scene.tick(NOW + UNAVAILABLE_S)
        assert provider.reads == ["access-0", "access-0"]
        reports = [item for item in await quota_items(scene.env) if "family" not in item]
        assert reports[-1]["need"]["cause"] == "renewal_failed"
        [(record, since, _wanted)] = need.unmeasurable(scene.env.context)
        assert (record, since) == (scene.id, NOW)

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_newer_login_that_wins_over_a_refused_renewal_is_not_reported(store_dsn: str, kind: str, owner: str) -> None:
    """The owner logs in again while the renewal of the old login is refused: the refusal is about the old one."""

    async def body(scene: Scene, provider: Provider) -> None:
        provider.renewals.append(httpx.Response(400, json={"error": "invalid_grant"}))
        provider.during = lambda: scene.store_login(login_of(kind, "new"), 2)
        for at in range(int(NOW), int(NOW + POLL_S + 60), 30):
            await scene.tick(float(at))
        assert await scene.causes() == []
        assert (True, None) in await scene.items()
        assert need.unmeasurable(scene.env.context) == []

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_new_login_that_does_not_open_is_not_judged_by_the_one_before(store_dsn: str, kind: str, owner: str) -> None:
    """A login without a refresh token ends soon, and a new one is stored under a key this device does not hold. The end
    of the old one is no need of the new one: the hub would count it for that (`agent_hub.models.access.LOGIN_CAUSES`)
    and cross from an own login to the organization's subscriptions without a consent."""

    async def body(scene: Scene, provider: Provider) -> None:
        async def store(login: dict[str, object], version: int, epoch: int) -> None:
            stored, primary = scene.record_kind, scene.primary
            scene.hub.add(
                login, owner=owner, kind=stored, primary=primary, version=version, epoch=epoch, record_id=scene.id
            )
            if kind == PRIMARY:  # the pollers of the other records read them again themselves
                await scene.notice()

        provider.refused = set()
        ends = {**login_of(kind, "0"), "expires_at": time_text(NOW + 3600)}
        del ends["refresh_token"]
        await store(ends, 2, 1)
        await scene.tick(NOW)
        assert await scene.causes() == ["token_expiring"]
        before = await scene.items()
        await store(login_of(kind, "new"), 3, 2)
        for at in range(int(NOW + POLL_S), int(NOW + 7200), 300):
            await scene.tick(float(at))
        assert await scene.items() == before

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_need_stays_while_the_renewal_fails_for_a_passing_reason_and_ends_with_the_next_reading(
    store_dsn: str, kind: str, owner: str
) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused.add("access-1")
        await scene.tick(NOW)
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
