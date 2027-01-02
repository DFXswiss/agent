"""U-RUN-quota (ADR-1882, "Built: the need of every login"; `quota.renewal`, step 5a): the usage endpoint refuses the
access token of a login (`401`) and its renewal fails. Only the provider's own refusal says that the login needs a
person: of the renewal, or of the renewed login. A renewal that failed for a passing reason - a network error, a
timeout, `429`, `5xx` - reports nothing, so the record stays in service, and what was reported before stays; the
monitoring counts the time, the login is read and renewed again soon, and the first reading after that withdraws a
need. A `403` of the usage endpoint proves no dead login: it reports no need.

Every test runs the pollers of the task `quota` for the subscriptions of the first program, a person's primary one
(`PRIMARY`) and the further ones, and for the records of the second one, a person's primary and further one
(`PROGRAM_FURTHER`) and an organization's, against one transport that plays both provider endpoints.

The parts below: one device at a time renews (`quota.claims`), an answered renewal is kept whatever fails after it
(`quota.renewal`, step 3), and a record that stays closed is named to the hub (`quota.unopened`)."""

from __future__ import annotations

import asyncio
import contextlib
import io
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest

from agent_runner import lifecycle
from agent_runner.credentials import cache, program_records, subscriptions
from agent_runner.crypto.ids import uuid7
from agent_runner.login.full_login import MAX_SCOPES
from agent_runner.login.program_login import PROGRAM_REFRESH_AGE
from agent_runner.quota import (
    after_limit,
    after_login,
    claims,
    need,
    program_quota,
    program_renewal,
    refusals,
    renewal,
    tasks,
    unopened,
)
from agent_runner.quota.further import FurtherPoller, owners
from agent_runner.quota.renewal import EARLY_RETRY_S, REFUSED_AGAIN_S, RETRY_S
from agent_runner.quota.subscription import POLL_S, SubscriptionPoller
from agent_runner.reconcile import state
from agent_runner.sessions.records import time_text
from agent_runner.subscription_kinds import SUBSCRIPTION_KINDS
from agent_runner.supervisor import Supervisor, SupervisorPolicy
from agent_runner.sync.http import HubTransportError
from tests.platform.contracts.harness import Contracts

from ..credentials.identity_kit import ORG_A
from ..credentials.kit import ALICE, WALL, Env, kit_env, make_record
from ..credentials.subscription_kit import KIND, PROGRAM_KIND, SubscriptionHub
from ..storecopy import store_copy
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
    named: bool = True
    """The hub names this device for the owner in `quota_poll_owners`."""
    claims: bool = False
    """The hub gives the claims of the renewals and takes the records a device could not open."""
    addresses: bool = False
    """The hub takes the need `address_unknown`, so a login waits for the address round (`need.waits`)."""
    lead: int | None = None
    """How early the hub wants to hear of the end of a login (`need.lead`)."""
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
        self.renewing.central = self.program.central = lambda *_args: self.central
        self.program.settle = self.renewing.usage_settled

    @property
    def record_kind(self) -> str:
        return record_kind(self.kind)

    @property
    def primary(self) -> bool:
        return is_primary(self.kind, self.owner)

    def store_login(self, body: dict[str, object], version: int, *, epoch: int = 1) -> None:
        """The hub stores another login under the ID of the record."""
        self.hub.add(
            body,
            owner=self.owner,
            kind=self.record_kind,
            primary=self.primary,
            version=version,
            epoch=epoch,
            record_id=self.id,
        )

    async def notice(self) -> None:
        """The device reads the record again, as after the hub's notice of a change."""
        if self.primary:
            await cache.fetch(self.env.context, self.owner, self.record_kind)
        else:
            await subscriptions.fetch(self.env.context, self.id, self.record_kind)

    async def tick(self, at: float) -> None:
        section: dict[str, object] = {"api": self.api, **({"primary_renewal": True} if self.takes else {})}
        if self.claims:
            section["renewal_claims"] = True
        if self.addresses:
            section["addresses"] = True
        if self.lead is not None:
            section["login_ends_lead_s"] = self.lead
        desired = {"quota_poll_owners": [self.owner] if self.named else [], "subscriptions": section}
        if self.kind == PRIMARY:
            await self.first.tick(desired, at)
        elif self.kind == KIND:
            await self.further.tick(desired, at)
        else:
            await self.renewing.tick(desired, at)
            await self.program.tick(desired, at)
        await unopened.refused(self.env.context, desired, owners(desired), at)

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
def test_a_login_that_stays_refused_is_read_every_round_and_renewed_again_only_after_a_day(
    store_dsn: str, kind: str, owner: str
) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused |= {"access-1", "access-2"}
        for at in range(int(NOW), int(NOW + 3600), 30):
            await scene.tick(float(at))
        assert (provider.asked, provider.reads) == (1, ["access-0", *4 * ["access-1"]])
        assert set(await scene.causes()) == {"renewal_failed"}
        await scene.tick(NOW + 30 + REFUSED_AGAIN_S)
        await scene.tick(NOW + 60 + REFUSED_AGAIN_S)
        assert (provider.asked, provider.reads[5:]) == (2, ["access-1", "access-2"])

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_403_of_the_usage_endpoint_reports_no_need_and_asks_for_no_renewal(
    store_dsn: str, kind: str, owner: str
) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused, provider.forbidden = set(), {"access-0"}
        for at in range(int(NOW), int(NOW + 3600), 30):
            await scene.tick(float(at))
        assert (provider.asked, provider.reads) == (0, 4 * ["access-0"])
        items = await scene.items()  # the renewal of the second program reports the need once with an item of its own
        assert (set(items), len(items)) == ({(False, None)}, 5 if scene.record_kind == PROGRAM_KIND else 4)
        [(record, since, wanted)] = need.unmeasurable(scene.env.context)
        assert (record, since, wanted.cause) == (scene.id, NOW, "token_refused")
        provider.forbidden.clear()
        await scene.tick(NOW + 3600)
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
        await scene.tick(NOW + POLL_S)
        assert provider.reads == ["access-0", "access-0"]
        reports = [item for item in await quota_items(scene.env) if "family" not in item]
        assert reports[-1]["need"]["cause"] == "renewal_failed"
        [(record, since, _wanted)] = need.unmeasurable(scene.env.context)
        assert (record, since) == (scene.id, NOW)

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_the_end_of_a_login_never_takes_the_place_of_another_cause(store_dsn: str, kind: str, owner: str) -> None:
    """`login_ending` says that the login works, so it needs a reading that worked: neither a `403` nor a start of the
    daemon before its first reading gives it, and the cause the hub keeps of the refused login stays."""
    ends = time_text(NOW + DAY)

    async def body(scene: Scene, provider: Provider) -> None:
        scene.lead = 5 * 86_400
        provider.refused, provider.forbidden = set(), {"access-0"}
        await scene.tick(NOW)
        assert await scene.items()
        assert await scene.causes() == []
        provider.refused, provider.forbidden = {"access-0"}, set()
        provider.broken = httpx.Response(401, json={"error": "refresh_token_reused"})
        await scene.tick(NOW + POLL_S)
        assert set(await scene.causes()) == {"renewal_failed"}
        sent = await scene.items()
        scene.start()
        provider.down = True
        for after in (1, 2):
            await scene.tick(NOW + POLL_S + after)
        assert await scene.items() == sent
        provider.refused, provider.down, provider.broken = set(), False, None
        await scene.tick(NOW + 3 * POLL_S)
        assert (await scene.causes())[len([cause for _windows, cause in sent if cause]) :] == ["login_ending"]
        # every reading names the end; of the second program the needs are items of their own, without a family
        readings = [item for item in await quota_items(scene.env) if scene.record_kind == KIND or "family" in item]
        assert {item["login_ends_at"] for item in readings} == {ends}
        await scene.env.sync.pusher.drain()  # the items pass the contract at the hub

    run(store_dsn, kind, owner, body, login={**login_of(kind, "0"), "login_ends_at": ends})


@EVERY_LOGIN
def test_the_end_of_a_login_is_told_after_the_reading_that_worked(store_dsn: str, kind: str, owner: str) -> None:
    """The hub drops `login_ending` while it keeps the refused reading before (`unreadable`), and a device tells a need
    once. So the reading that ends the refusal never leaves after the need, nor with a later time, also where the need
    is an item of its own."""

    async def body(scene: Scene, provider: Provider) -> None:
        scene.lead = 5 * 86_400
        provider.refused, provider.forbidden = set(), {"access-0"}
        await scene.tick(NOW)
        before = len(await quota_items(scene.env))
        provider.forbidden.clear()
        await scene.tick(NOW + 3600)
        sent = (await quota_items(scene.env))[before:]
        [worked] = [place for place, item in enumerate(sent) if "windows" in item]
        [told] = [place for place, item in enumerate(sent) if item.get("need", {}).get("cause") == "login_ending"]
        assert worked <= told
        assert sent[worked]["fetched_at"] <= sent[told]["fetched_at"]

    run(store_dsn, kind, owner, body, login={**login_of(kind, "0"), "login_ends_at": time_text(NOW + DAY)})


@EVERY_LOGIN
def test_a_renewal_that_fails_after_a_403_tells_no_end_before_a_reading_worked(
    store_dsn: str, kind: str, owner: str
) -> None:
    """A `403`, then a `401` whose renewal fails for a passing reason: no reading worked yet, so the end of the login is
    told only after the one that does."""

    async def body(scene: Scene, provider: Provider) -> None:
        scene.lead = 5 * 86_400
        provider.refused, provider.forbidden = set(), {"access-0"}
        await scene.tick(NOW)
        provider.refused, provider.forbidden = {"access-0"}, set()
        provider.broken = httpx.Response(503)
        for after in (0, 1, 2):
            await scene.tick(NOW + POLL_S + after)
        assert provider.asked == 1
        assert await scene.causes() == []
        [(record, since, _wanted)] = need.unmeasurable(scene.env.context)
        assert (record, since) == (scene.id, NOW)
        before = len(await quota_items(scene.env))
        provider.refused, provider.broken = set(), None
        await scene.tick(NOW + 3 * POLL_S)
        sent = (await quota_items(scene.env))[before:]
        [worked] = [place for place, item in enumerate(sent) if "windows" in item]
        [told] = [place for place, item in enumerate(sent) if item.get("need", {}).get("cause") == "login_ending"]
        assert worked <= told
        assert need.unmeasurable(scene.env.context) == []

    run(store_dsn, kind, owner, body, login={**login_of(kind, "0"), "login_ends_at": time_text(NOW + DAY)})


@EVERY_LOGIN
def test_the_end_of_a_login_is_told_again_while_it_lasts(store_dsn: str, kind: str, owner: str) -> None:
    """The hub accepts the item and still leaves the need out while it keeps the refusal another device reported, and
    the device never learns of it: told once, the warning would stay away after the recovery."""

    async def body(scene: Scene, provider: Provider) -> None:
        scene.lead = 5 * 86_400
        provider.refused = set()
        await scene.tick(NOW)
        assert await scene.causes() == ["login_ending"]
        await scene.tick(NOW + need.REPEAT_S - 1)
        assert await scene.causes() == ["login_ending"]
        await scene.tick(NOW + need.REPEAT_S)
        assert await scene.causes() == 2 * ["login_ending"]

    run(store_dsn, kind, owner, body, login={**login_of(kind, "0"), "login_ends_at": time_text(NOW + DAY)})


@EVERY_LOGIN
def test_the_end_a_renewal_tells_counts_from_its_own_request(store_dsn: str, kind: str, owner: str) -> None:
    """What comes before the request in its round - here a slow reading - is no part of the lifetime."""

    async def body(scene: Scene, provider: Provider) -> None:
        wall = [NOW]
        scene.env.sync.wall = lambda: wall[0]

        def slow() -> None:
            wall[0] += 40

        provider.reading = slow
        tokens = {"access_token": "access-1", "refresh_token": "refresh-1", "expires_in": 30 * DAY}
        provider.renewals.append(httpx.Response(200, json={**tokens, "refresh_token_expires_in": 60 * DAY}))
        await scene.tick(NOW)
        stored = scene.hub.opened(scene.id)
        assert (stored["token"], stored["login_ends_at"]) == ("access-1", time_text(NOW + 40 + 60 * DAY))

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
        provider.refused = set()
        ends = {**login_of(kind, "0"), "expires_at": time_text(NOW + 3600)}
        del ends["refresh_token"]
        scene.store_login(ends, 2)
        if kind == PRIMARY:
            await scene.notice()
        await scene.tick(NOW)
        assert await scene.causes() == ["token_expiring"]
        before = await scene.items()
        scene.store_login(login_of(kind, "new"), 3, epoch=2)
        if kind == PRIMARY:
            await scene.notice()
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
        again = NOW + 1 + REFUSED_AGAIN_S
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


# U-RUN-quota (ADR-092 section 2, 05-runner.md section 10.6; `quota.claims`): one device at a time renews a subscription
# login at the provider, for either agent program, a person's or an organization's, primary or further.
#
# Two devices with a store each share one hub and one provider that replaces the refresh token with every renewal and
# refuses one it has seen. Their rounds overlap while the election moves from the one to the other: whichever of them
# asks the provider, it is asked once and the login stays. A hub without claims, a refusal and a broken connection are
# cases of their own.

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
    claim_id: str = ""
    """The identifier of the newest claim it gave: every return names it."""
    returned: list[tuple[str, int]] = field(default_factory=list)
    """`(device, version)` of every claim given back."""
    replaced: bool = False
    """The state this hub answers announces the claims, whatever a round began with."""
    states: int = 0

    def install(self, env: Env, hub: SubscriptionHub, device: str, owner: str) -> None:
        original = env.hub.route

        def route(method: str, target: str, body: Any) -> tuple[int, dict[str, Any]]:
            path = urlsplit(target).path
            if (method, path) == ("POST", claims.TARGET):
                env.hub.check("api/device-renewal-claims-post.request.json", body)
                if self.failure is not None:
                    return self.failure
                if body.get("returned"):
                    assert body["claim_id"] == self.claim_id
                    self.returned.append((device, body["version"]))
                    self.held = None if self.held == device else self.held
                    return 200, {"claimed": False}
                version = hub.served[body["subscription_id"]].record["header"]["version"]
                claimed = self.elected == device and body["version"] == version and self.held in (None, device)
                self.asked.append((device, body["version"], claimed))
                answer: dict[str, Any] = {"claimed": claimed}
                if claimed:
                    self.held, self.claim_id = device, uuid7()
                    answer["claim_id"] = self.claim_id
                env.hub.check("api/device-renewal-claims-post.response.json", answer)
                return 200, answer
            status, found = original(method, target, body)
            if (method, path) == ("GET", "/v1/device/state") and status == 200:
                self.states += 1
                found = {**found, "quota_poll_owners": [owner] if self.elected == device else []}
                if self.replaced:
                    found["subscriptions"] = {**found["subscriptions"], claims.FLAG: True}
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


@contextlib.asynccontextmanager
async def _pair(dsns: tuple[str, str], kind: str, owner: str, *, announced: bool) -> AsyncIterator[Pair]:
    provider, election = Rotating(refused={"access-0"}), Election()
    async with kit_env(dsns[0]) as first, kit_env(dsns[1]) as second:
        scenes: list[Scene] = []
        stored = record_kind(kind)
        api = program_records.PERSONAL_API if kind == PROGRAM_FURTHER else program_quota.RECORDS_API
        record = ""
        for name, env in (("a", first), ("b", second)):
            await env.add_ck(owner=owner)
            env.hub.renewers.add(owner)
            env.context.config.claude_token_url = "https://token.example.test/oauth/token"
            env.context.config.claude_oauth_client_id = "client"
            hub = SubscriptionHub(env.hub, state_api=api).install()
            if scenes:  # one hub: both devices read and write the same records
                hub.served, env.hub.records = scenes[0].hub.served, scenes[0].env.hub.records
            else:
                record = hub.add(login_of(kind, "0"), owner=owner, kind=stored, primary=is_primary(kind, owner))
            election.install(env, hub, name, owner)
            scenes.append(Scene(env, hub, provider, kind, owner, record, api, claims=announced))
            if kind == PRIMARY:
                await scenes[-1].notice()
        yield Pair(scenes[0], scenes[1], provider, election)


@pytest.fixture
def two_stores(store_dsn: str, runner_pg_admin: str, runner_template: str) -> Iterator[tuple[str, str]]:
    with store_copy(runner_pg_admin, runner_template) as other:
        yield store_dsn, other


def duo(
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

    duo(two_stores, kind, owner, body)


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

    duo(two_stores, kind, owner, body)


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

    duo(two_stores, kind, owner, body)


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

    duo(two_stores, kind, owner, body, announced=False)


@EVERY_LOGIN
def test_a_round_begun_before_the_hub_was_replaced_claims_the_renewal(
    two_stores: tuple[str, str], monkeypatch: pytest.MonkeyPatch, kind: str, owner: str
) -> None:
    """The state of the round named no claims, the one read right before the request does: the first device claims, so
    the other one, elected during the request, does not send the same refresh token."""
    monkeypatch.setattr(claims, "named_now", ASKS_THE_STATE)

    async def body(pair: Pair) -> None:
        pair.election.replaced = True
        pair.b.claims = True
        pair.provider.meanwhile = pair.moved
        await pair.a.tick(NOW)
        assert pair.election.asked == [("a", 1, True), ("b", 1, False)]
        assert (pair.provider.asked, pair.provider.twice) == (1, [])
        assert pair.a.hub.served[pair.a.id].record["header"]["version"] == 2

    duo(two_stores, kind, owner, body, announced=False)


@EVERY_LOGIN
@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.Response(503, text="unavailable")], ids=["lost", "503"])
def test_a_request_without_a_new_login_gives_its_claim_back(
    two_stores: tuple[str, str], kind: str, owner: str, failure: Answer
) -> None:
    """Nobody holds a new login then, so the next elected device renews at once."""

    async def body(pair: Pair) -> None:
        pair.provider.renewals.append(failure)
        await pair.a.tick(NOW)
        assert (pair.election.asked, pair.election.returned) == ([("a", 1, True)], [("a", 1)])
        pair.provider.seen.clear()  # the provider replaced nothing
        await pair.moved()
        assert pair.election.asked[-1] == ("b", 1, True)
        assert (pair.provider.asked, pair.provider.twice, pair.election.returned) == (2, [], [("a", 1)])
        assert pair.a.hub.served[pair.a.id].record["header"]["version"] == 2

    duo(two_stores, kind, owner, body)


@EVERY_LOGIN
@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.Response(503, text="unavailable")], ids=["lost", "503"])
def test_a_claim_of_a_round_begun_before_the_hub_was_replaced_is_given_back(
    two_stores: tuple[str, str], monkeypatch: pytest.MonkeyPatch, kind: str, owner: str, failure: Answer
) -> None:
    """The state of the round named no claims, but the device claimed on the one it read right before the request, so it
    gives that claim back as every other one."""
    monkeypatch.setattr(claims, "named_now", ASKS_THE_STATE)

    async def body(pair: Pair) -> None:
        pair.election.replaced = True
        pair.provider.renewals.append(failure)
        await pair.a.tick(NOW)
        assert (pair.election.asked, pair.election.returned) == ([("a", 1, True)], [("a", 1)])
        assert pair.election.held is None

    duo(two_stores, kind, owner, body, announced=False)


@EVERY_LOGIN
def test_a_renewal_that_waits_for_its_write_keeps_its_claim(two_stores: tuple[str, str], kind: str, owner: str) -> None:
    async def body(pair: Pair) -> None:
        scene = pair.a
        (scene.env.hub if scene.primary else scene.hub).put_refusals.append((503, {"error": "unavailable"}))
        await scene.tick(NOW)
        await pair.moved()
        assert (pair.election.asked, pair.election.returned) == ([("a", 1, True), ("b", 1, False)], [])
        assert (pair.provider.asked, pair.provider.twice) == (1, [])

    duo(two_stores, kind, owner, body)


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

    duo(two_stores, kind, owner, body, announced=False)


@pytest.mark.parametrize(
    ("answer", "after", "expected"),
    [
        ({"claimed": True}, 0.0, True),
        ({"claimed": True}, claims.USE_S - 1, True),
        ({"claimed": True}, claims.USE_S, False),  # the device slept: another one may have taken the claim over
        ({"claimed": True, "claim_id": "c"}, 0.0, True),
        ({"claimed": True, "claim_id": "c"}, claims.USE_S, False),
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
    grant = asyncio.run(claims.allowed(context, desired, owner="o", record_id="r", version=3))
    named = {name: value for name, value in answer.items() if name == "claim_id"}  # an older hub names no claim
    assert grant == (claims.Grant(claimed=True, **named) if expected else None)
    claim = {"owner_id": "o", "subscription_id": "r", "version": 3}
    unused = answer.get("claimed") is True and not expected  # given back, so nobody waits for it
    back = [("POST", claims.TARGET, {**claim, "returned": True, **named})]
    assert sent == [("POST", claims.TARGET, claim), *back * unused]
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


# U-RUN-quota (ADR-092 section 2, 05-runner.md section 10.6; `quota.renewal`, step 3): once the provider answered a
# renewal, the row of the store is the only copy of the new login. Whatever fails after that - the mark of a renewal
# after a `401`, the write to the hub, the end of the connection, the end of the daemon - the login is stored and
# reaches the hub without another request to the provider. What sealing needs is read before the request. One rule for
# every login of either agent program.

SOON = 600
"""Longer than every pause after a failed try together with the early tries of a reading."""


async def passed(scene: Scene, start: int, end: int) -> None:
    for at in range(start, end, 30):
        await scene.tick(NOW + at)


@EVERY_LOGIN
@pytest.mark.parametrize("follow_up", ["mark", "write", "connection"])
def test_a_renewal_whose_follow_up_fails_keeps_the_new_login(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str, owner: str, follow_up: str
) -> None:
    closed: list[bool] = []

    async def broken(*_args: Any, **_options: Any) -> Any:
        raise RuntimeError("follow-up")

    def closing(provider: Provider) -> httpx.AsyncClient:
        class Closing(httpx.MockTransport):
            async def aclose(self) -> None:
                if provider.asked and not closed:
                    closed.append(True)
                    raise RuntimeError("connection")

        return httpx.AsyncClient(transport=Closing(provider.handler))

    if follow_up == "connection":
        monkeypatch.setattr(Provider, "client", closing)

    async def body(scene: Scene, provider: Provider) -> None:
        with monkeypatch.context() as patch:
            if follow_up == "mark":
                patch.setattr(refusals, "note_renewed", broken)
            if follow_up == "write":
                patch.setattr(cache, "put_renewal", broken)
                patch.setattr(subscriptions, "put_sealed", broken)
            with contextlib.suppress(RuntimeError):  # it ends the round of the first program's poller
                await scene.tick(NOW)
        assert provider.asked == 1
        await passed(scene, 30, SOON)
        assert provider.asked == 1
        stored = scene.hub.opened(scene.id)
        assert (stored["token"], stored["refresh_token"]) == ("access-1", "refresh-1")
        assert provider.reads[-1] == "access-1"
        assert await scene.causes() == []
        assert closed == ([True] if follow_up == "connection" else [])
        noted = "runner.renewal renewal_not_noted" in scene.env.log()
        assert noted is (follow_up == "mark")

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_key_that_is_missing_is_found_before_the_provider_is_asked(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str, owner: str
) -> None:
    async def missing(*_args: Any, **_options: Any) -> Any:
        raise cache.CredentialUnavailable("key_missing")

    async def body(scene: Scene, provider: Provider) -> None:
        with monkeypatch.context() as patch:
            patch.setattr(cache, "sealer", missing)
            await scene.tick(NOW)
        assert (provider.asked, await scene.items()) == (0, [])
        assert "stage=key reason=key_missing" in scene.env.log()
        await passed(scene, 30, SOON)
        assert (provider.asked, provider.reads[-1]) == (1, "access-1")
        assert await scene.causes() == []

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_renewal_that_names_too_many_scopes_keeps_a_record_the_contract_takes(
    store_dsn: str, kind: str, owner: str
) -> None:
    """The provider replaced the refresh token, so the login is stored, with the scopes it had: a longer list than the
    contract takes is no list of a login, whichever program it is for."""
    many = " ".join("scope:" + "a" * n for n in range(1, MAX_SCOPES + 2))
    tokens = {"access_token": "access-1", "refresh_token": "refresh-1", "token_type": "Bearer", "expires_in": 30 * DAY}

    async def body(scene: Scene, provider: Provider) -> None:
        provider.renewals.append(httpx.Response(200, json={**tokens, "scope": many}))
        await scene.tick(NOW)
        stored = scene.hub.opened(scene.id)
        assert (stored["token"], stored["refresh_token"]) == ("access-1", "refresh-1")
        assert stored.get("scopes") == login_of(kind, "0").get("scopes")
        assert Contracts.load().errors(f"credentials/{scene.record_kind}.json", stored) == []

    run(store_dsn, kind, owner, body)


def without_tokens(kind: str, relogin: str) -> dict[str, object]:
    """A login that was refused (`renewal_refused`) or that its owner ended (`logged_out`)."""
    kept = {name: value for name, value in login_of(kind, "0").items() if name not in renewal.LOGIN_FIELDS}
    return {**kept, "relogin": relogin}


def version_of(scene: Scene) -> int:
    return int(scene.hub.served[scene.id].record["header"]["version"])


@EVERY_LOGIN
def test_a_waiting_renewal_never_replaces_a_newer_login_that_was_refused(store_dsn: str, kind: str, owner: str) -> None:
    """While the renewal waits the owner logs in again, and the provider refuses that login later: its mark is no word
    about the renewed one, so the old tokens never come back."""

    async def body(scene: Scene, provider: Provider) -> None:
        def meanwhile() -> None:
            scene.store_login(login_of(kind, "new"), 2)
            scene.store_login(without_tokens(kind, renewal.RELOGIN), 3)

        provider.during = meanwhile
        await scene.tick(NOW)
        await passed(scene, 30, SOON)
        stored = scene.hub.opened(scene.id, author="alice")  # `store_login` wrote it, no device since
        assert (version_of(scene), stored["relogin"], "token" in stored) == (3, renewal.RELOGIN, False)
        assert "reason=newer_login" in scene.env.log()
        assert provider.asked == 1

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_waiting_renewal_is_dropped_once_its_record_was_stored_again(store_dsn: str, kind: str, owner: str) -> None:
    """The renewal of version 1 waits for its write. The owner removes the record and stores another login under its ID,
    which this device reads, and the provider refuses that one: its mark has the very version that follows the renewed
    one, but it is the mark of the new login."""

    async def body(scene: Scene, provider: Provider) -> None:
        (scene.env.hub if scene.primary else scene.hub).put_refusals.append((503, {"error": "unavailable"}))
        await scene.tick(NOW)
        assert (version_of(scene), provider.asked) == (1, 1)

        def store(body: dict[str, object], version: int, ts: float) -> None:
            of: dict[str, Any] = {"owner": owner, "kind": scene.record_kind, "primary": scene.primary}
            scene.hub.add(body, version=version, record_id=scene.id, ts=ts, **of)

        store(login_of(kind, "new"), 1, WALL + 10)
        await scene.notice()
        store(without_tokens(kind, renewal.RELOGIN), 2, WALL + 20)
        await passed(scene, 30, SOON)
        stored = scene.hub.opened(scene.id, author="alice")  # no device wrote it since
        assert (version_of(scene), stored["relogin"], "token" in stored) == (2, renewal.RELOGIN, False)
        assert "reason=newer_login" in scene.env.log()
        assert (provider.asked, sum(await rows_waiting(scene))) == (1, 0)

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_waiting_renewal_never_writes_over_a_login_from_before_the_reset(
    store_dsn: str, kind: str, owner: str
) -> None:
    """The renewal waits for its write, and the record is removed and stored again. Then the hub serves the former
    login once more, by mistake: the renewal would sign it anew, with every release its owner withdrew. It waits until
    the hub serves the present login, and ends there."""

    async def body(scene: Scene, provider: Provider) -> None:
        (scene.env.hub if scene.primary else scene.hub).put_refusals.append((503, {"error": "unavailable"}))
        former = scene.hub.served[scene.id].record
        await scene.tick(NOW)
        assert (version_of(scene), provider.asked) == (1, 1)
        of: dict[str, Any] = {"owner": owner, "kind": scene.record_kind, "primary": scene.primary}
        scene.hub.add(login_of(kind, "new"), version=1, record_id=scene.id, ts=WALL + 10, **of)
        await scene.notice()
        scene.hub.served[scene.id].record = former
        if scene.primary:
            scene.env.hub.records[(owner, scene.record_kind)] = former
        await passed(scene, 30, SOON)
        assert scene.hub.served[scene.id].record == former
        assert (provider.asked, sum(await rows_waiting(scene))) == (1, 1)
        scene.hub.add(login_of(kind, "new"), version=2, record_id=scene.id, ts=WALL + 20, **of)
        await passed(scene, SOON, 2 * SOON)
        stored = scene.hub.opened(scene.id, author="alice")  # no device wrote it since
        assert (version_of(scene), stored["token"]) == (2, "access-new")
        assert "reason=newer_login" in scene.env.log()
        assert (provider.asked, sum(await rows_waiting(scene))) == (1, 0)

    run(store_dsn, kind, owner, body)


@pytest.mark.parametrize("reset", [True, False])
def test_after_a_reset_only_the_refresh_token_proves_the_renewed_login(reset: bool) -> None:
    """The mark counts its versions from anew then. The replaced refresh token is the login itself, whose renewal holds
    the only copy of the next one."""
    base, mark = login_of(KIND, "0"), without_tokens(KIND, renewal.RELOGIN)
    assert renewal.follows(base, 1, mark, 2, reset=reset) is not reset
    assert renewal.follows(base, 1, {**base, "name": "Seat"}, 7, reset=reset)
    assert not renewal.follows(base, 1, login_of(KIND, "new"), 2, reset=reset)


@EVERY_LOGIN
@pytest.mark.parametrize(
    ("present", "rotated", "wins"),
    [
        ({"token": "access-later", "expires_at": time_text(NOW + 90 * DAY)}, False, "record"),
        # no proof of a later renewal: the row is written
        ({"token": "access-later"}, False, "row"),  # the very expiry of the row, set in the test
        ({"token": "access-later", "expires_at": time_text(NOW + DAY)}, False, "row"),
        ({"token": "access-later", "expires_at": None}, False, "row"),
        # the token the renewal replaced, under a later expiry: an edit of the record, not a renewal
        ({"token": "access-0", "expires_at": time_text(NOW + 90 * DAY)}, False, "row"),
        # the row holds the only copy of the next refresh token
        ({"token": "access-later", "expires_at": time_text(NOW + 90 * DAY)}, True, "row"),
    ],
    ids=["later", "equal", "earlier", "no-expiry", "replaced-token", "rotated"],
)
def test_a_waiting_renewal_never_replaces_a_later_one_that_kept_the_refresh_token(  # noqa: PLR0917 - the cases
    store_dsn: str, kind: str, owner: str, present: dict[str, Any], rotated: bool, wins: str
) -> None:
    """The provider kept the refresh token, so the record still looks like the login the renewal was made of although
    it was renewed again since. Only a proof of that drops the row."""
    answer = {"access_token": "access-1", "token_type": "Bearer", "expires_in": 30 * DAY}
    if rotated:
        answer["refresh_token"] = "refresh-1"
    lasts = 30 * DAY if record_kind(kind) == KIND else float(PROGRAM_REFRESH_AGE)
    body_now = {**login_of(kind, "0"), "expires_at": time_text(NOW + lasts), **present}
    if body_now["expires_at"] is None:
        del body_now["expires_at"]

    async def body(scene: Scene, provider: Provider) -> None:
        provider.renewals.append(httpx.Response(200, json=answer))
        (scene.env.hub if scene.primary else scene.hub).put_refusals.append((503, {"error": "unavailable"}))
        await scene.tick(NOW)
        assert (version_of(scene), sum(await rows_waiting(scene))) == (1, 1)
        scene.store_login(body_now, 2)
        await passed(scene, 30, SOON)
        assert (provider.asked, sum(await rows_waiting(scene))) == (1, 0)
        if wins == "record":
            assert version_of(scene) == 2
            assert scene.hub.opened(scene.id, author="alice") == body_now  # no device wrote it since
            assert "reason=newer_login" in scene.env.log()  # what an executor confirms as `superseded`
        else:
            stored = scene.hub.opened(scene.id)
            refresh = "refresh-1" if rotated else "refresh-0"
            assert (version_of(scene), stored["token"], stored["refresh_token"]) == (3, "access-1", refresh)
            assert stored["expires_at"] == time_text(NOW + lasts)

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
@pytest.mark.parametrize("then", ["logout", "edit"])
def test_a_second_conflict_is_decided_as_the_first(store_dsn: str, kind: str, owner: str, then: str) -> None:
    """The renewal was merged into the mark of a device that lost the race, and its write failed. Then the owner logs
    out: neither record holds a refresh token, which proves nothing, and the logout stands. An edit of the mark is still
    the mark of the renewed login, which gets its tokens."""

    async def body(scene: Scene, provider: Provider) -> None:
        marked = without_tokens(kind, renewal.RELOGIN)
        provider.during = lambda: scene.store_login(marked, 2)
        conflict = (409, {"error": "version_conflict", "detail": {"expected": 2}})
        failing: list[tuple[int, dict[str, Any]]] = [conflict, (503, {"error": "unavailable"})]
        (scene.env.hub if scene.primary else scene.hub).put_refusals.extend(failing)
        await scene.tick(NOW)
        assert (version_of(scene), provider.asked) == (2, 1)
        edited = without_tokens(kind, "logged_out") if then == "logout" else {**marked, "email": "seat@example.com"}
        scene.store_login(edited, 3)
        await passed(scene, 30, SOON)
        stored = scene.hub.opened(scene.id, author="alice" if then == "logout" else None)
        if then == "logout":
            assert (version_of(scene), stored["relogin"], "token" in stored) == (3, "logged_out", False)
        else:
            assert (version_of(scene), stored["token"], "relogin" in stored) == (4, "access-1", False)
        assert provider.asked == 1

    run(store_dsn, kind, owner, body)


FIRST_RECORD = pytest.mark.parametrize("kind", [PRIMARY, PROGRAM_KIND], ids=["first", "second"])


def use_chosen(scene: Scene, body: dict[str, object], version: int) -> None:
    """The owner chooses the use of the primary record: `body` is stored under its ID, and the mark goes (ADR-1882)."""
    del scene.env.hub.records[(ALICE, scene.record_kind)]
    scene.hub.add(body, owner=ALICE, kind=scene.record_kind, version=version, record_id=scene.id)


async def round_of(scene: Scene, at: float) -> None:
    """One round of every poller, in the order of `quota.tasks.tick`."""
    section: dict[str, object] = {"api": program_records.PERSONAL_API, "primary_renewal": True}
    desired = {"quota_poll_owners": [ALICE], "subscriptions": section}
    await scene.first.tick(desired, at)
    await scene.further.tick(desired, at)
    await scene.renewing.tick(desired, at)
    await scene.program.tick(desired, at)


async def rows_waiting(scene: Scene) -> list[int]:
    found = []
    async with scene.env.pool.connection() as conn:
        for table in ("credential_renewal", "subscription_renewal", "program_renewal"):
            row = await (await conn.execute(f"SELECT count(*) FROM runner.{table}")).fetchone()
            assert row is not None
            found.append(int(row[0]))
    return found


@FIRST_RECORD
@pytest.mark.parametrize("when", ["under-way", "unwritten"])
def test_a_renewal_follows_the_primary_record_whose_use_was_chosen(store_dsn: str, kind: str, when: str) -> None:
    """The write without an ID finds no record any more: the row goes on by the ID, the renewed login lands in the
    record with its use, and the replaced refresh token is not sent a second time."""
    used = {**login_of(kind, "0"), "use": {"pool": False, "orgs": []}}

    async def body(scene: Scene, provider: Provider) -> None:
        scene.hub.state_api = program_records.PERSONAL_API
        if when == "under-way":
            provider.during = lambda: use_chosen(scene, used, 2)
        else:
            scene.env.hub.put_refusals.append((503, {"error": "unavailable"}))
        await round_of(scene, NOW)
        assert provider.asked == 1
        if when == "unwritten":
            assert await rows_waiting(scene) == [1, 0, 0]
            use_chosen(scene, used, 2)
        for at in range(30, SOON, 30):
            await round_of(scene, NOW + at)
        assert (provider.asked, await rows_waiting(scene)) == (1, [0, 0, 0])
        stored = scene.hub.opened(scene.id)
        assert (version_of(scene), stored["token"], stored["refresh_token"]) == (3, "access-1", "refresh-1")
        assert stored["use"] == used["use"]
        assert scene.hub.served[scene.id].primary is False
        assert "pending_moved" in scene.env.log()

    run(store_dsn, kind, ALICE, body)


@FIRST_RECORD
def test_a_login_stored_with_the_chosen_use_is_never_replaced(store_dsn: str, kind: str) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        scene.hub.state_api = program_records.PERSONAL_API
        provider.during = lambda: use_chosen(scene, {**login_of(kind, "new"), "use": {"pool": False, "orgs": []}}, 2)
        await round_of(scene, NOW)
        for at in range(30, SOON, 30):
            await round_of(scene, NOW + at)
        stored = scene.hub.opened(scene.id, author="alice")
        assert (version_of(scene), stored["token"], provider.asked) == (2, "access-new", 1)
        assert await rows_waiting(scene) == [0, 0, 0]
        assert "reason=newer_login" in scene.env.log()

    run(store_dsn, kind, ALICE, body)


@FIRST_RECORD
def test_a_waiting_renewal_of_the_primary_record_counts_for_its_id(store_dsn: str, kind: str) -> None:
    """The list named the record as a further one before the row moved: its refresh token was sent already."""

    async def body(scene: Scene, provider: Provider) -> None:
        scene.hub.state_api = program_records.PERSONAL_API
        scene.env.hub.put_refusals.append((503, {"error": "unavailable"}))
        await round_of(scene, NOW)
        use_chosen(scene, login_of(kind, "0"), 2)
        found = await subscriptions.fetch(scene.env.context, scene.id, scene.record_kind)
        assert found is not None
        assert not found.primary
        asked = scene.further.renewals().pending_of if kind == PRIMARY else scene.renewing._pending
        waiting = await asked(found)
        assert waiting is not None
        assert (waiting.id, waiting.base_version, provider.asked) == (scene.id, 1, 1)

    run(store_dsn, kind, ALICE, body)


async def slot(scene: Scene) -> list[tuple[str, int]]:
    """`(record ID, version)` of the primary record this device holds of the owner's kind."""
    found = await scene.env.rows(
        "SELECT record->'header'->>'id', version FROM runner.credential_cache WHERE kind = %s", scene.record_kind
    )
    return [(record_id, version) for record_id, version in found]


def another_primary(scene: Scene, name: str) -> str:
    """The owner stores another primary record of the kind, as its first version."""
    return scene.hub.add(login_of(scene.kind, name), owner=ALICE, kind=scene.record_kind, primary=True)


@FIRST_RECORD
def test_the_marks_of_the_list_decide_the_primary_record(store_dsn: str, kind: str) -> None:
    """The primary record becomes a further one and another record takes its place at a lower version, before this
    device saw the `404` between them: the list still names the former one, without the mark, and no renewal waits."""

    async def body(scene: Scene, provider: Provider) -> None:
        scene.hub.state_api = program_records.PERSONAL_API
        scene.store_login(login_of(kind, "0"), 5)
        await scene.notice()
        former = scene.id
        assert await slot(scene) == [(former, 5)]
        use_chosen(scene, {**login_of(kind, "0"), "use": {"pool": False, "orgs": []}}, 6)
        placed = another_primary(scene, "new")
        assert await subscriptions.sync_owner(scene.env.context, ALICE, scene.record_kind) is True
        assert await slot(scene) == [(placed, 1)]
        async with cache.opened(scene.env.context, ALICE, scene.record_kind) as opened:
            assert opened["token"] == "access-new"
        listed = await subscriptions.fetch(scene.env.context, former, scene.record_kind)
        assert listed is not None
        assert (listed.version, listed.primary, provider.asked) == (6, False, 0)

    run(store_dsn, kind, ALICE, body)


@FIRST_RECORD
def test_the_new_primary_record_is_read_whether_the_renewal_of_the_former_one_is_written(
    store_dsn: str, kind: str
) -> None:
    """A renewal of the former primary record waits: it goes on by the ID, and the primary record in its place is read
    at once, also while the write of the renewal still fails."""
    used = {**login_of(kind, "0"), "use": {"pool": False, "orgs": []}}

    async def body(scene: Scene, provider: Provider) -> None:
        scene.hub.state_api = program_records.PERSONAL_API
        scene.store_login(login_of(kind, "0"), 5)
        await scene.notice()
        scene.env.hub.put_refusals.append((503, {"error": "unavailable"}))
        await scene.tick(NOW)
        assert (sum(await rows_waiting(scene)), provider.asked) == (1, 1)
        use_chosen(scene, used, 6)
        placed = another_primary(scene, "new")
        scene.hub.put_refusals = [(503, {"error": "unavailable"})]
        await scene.tick(NOW + RETRY_S)
        assert (await slot(scene), sum(await rows_waiting(scene))) == ([(placed, 1)], 1)
        for at in range(1, 5):
            await round_of(scene, NOW + RETRY_S * (1 + at))
        stored = scene.hub.opened(scene.id)
        assert (stored["token"], stored["use"], await rows_waiting(scene)) == ("access-1", used["use"], [0, 0, 0])
        assert (await slot(scene), provider.asked) == ([(placed, 1)], 1)

    run(store_dsn, kind, ALICE, body)


@EVERY_LOGIN
def test_a_renewal_a_withdrawal_overtook_is_sealed_anew(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str, owner: str
) -> None:
    """Right before the renewed login is sent the other cache reads version 5, which withdrew the release, and the hub
    is back at version 2: the renewal is written without the release and is not lost."""
    before, waiting = cache.before_write, [True]
    released, withdrawn = (
        {**login_of(kind, "0"), "use": {"pool": pool, "orgs": orgs}}
        for pool, orgs in ((True, sorted({ORG_A, owner})), (False, [owner]))
    )

    async def body(scene: Scene, provider: Provider) -> None:
        scene.store_login(released, 2)
        await scene.notice()
        base, slot_of = scene.hub.served[scene.id], (owner, scene.record_kind)

        async def overtaken(*args: Any) -> Any:
            if waiting:
                waiting.clear()
                of: dict[str, Any] = {"owner": owner, "kind": scene.record_kind, "primary": not scene.primary}
                scene.hub.add(withdrawn, version=5, record_id=scene.id, ts=WALL + 10, **of)
                if scene.primary:
                    assert await subscriptions.fetch(scene.env.context, scene.id, scene.record_kind) is not None
                    scene.env.hub.records[slot_of] = base.record
                else:
                    assert await cache.fetch(scene.env.context, *slot_of) is not None
                    del scene.env.hub.records[slot_of]
                scene.hub.served[scene.id] = base
            return await before(*args)

        monkeypatch.setattr(cache, "before_write", overtaken)
        await scene.tick(NOW)
        await passed(scene, 30, SOON)
        assert f"write_overtaken id={scene.id} version=3" in scene.env.log()
        stored = scene.hub.opened(scene.id)
        assert (stored["token"], stored["use"]) == ("access-1", withdrawn["use"])
        assert (provider.asked, sum(await rows_waiting(scene))) == (1, 0)

    run(store_dsn, kind, owner, body)


HELD = {"refresh_token": "r"}
MARK = {"relogin": renewal.RELOGIN}


@pytest.mark.parametrize(
    ("base", "current", "version", "expected"),
    [
        (HELD, HELD, 9, True),  # an edit or a rotation, any number of them
        (HELD, {"refresh_token": "other"}, 4, False),
        (HELD, MARK, 4, True),  # the mark that took the place of exactly the renewed version
        (HELD, MARK, 5, False),  # something stood in between
        (HELD, {**MARK, **HELD}, 5, True),
        (HELD, {**MARK, "refresh_token": "other"}, 4, False),
        (HELD, {"relogin": "logged_out"}, 4, False),
        (HELD, {}, 4, False),
        (MARK, MARK, 4, True),
        (MARK, {"relogin": "logged_out"}, 4, False),
        (MARK, {}, 4, False),
        (MARK, HELD, 4, False),
    ],
)
def test_a_conflict_is_decided_by_the_line_of_the_login(
    base: dict[str, str], current: dict[str, str], version: int, expected: bool
) -> None:
    assert renewal.follows(base, 3, current, version) is expected


def held_requests(monkeypatch: pytest.MonkeyPatch) -> tuple[asyncio.Event, asyncio.Event]:
    """`(asked, answers)`: a renewal arrived at the provider, which answers once `answers` is set."""
    asked, answers = asyncio.Event(), asyncio.Event()

    def waiting(provider: Provider) -> httpx.AsyncClient:
        async def handler(request: httpx.Request) -> httpx.Response:
            if request.method != "GET":
                asked.set()
                await answers.wait()
            return provider.handler(request)

        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(Provider, "client", waiting)
    return asked, answers


async def kept_after_the_stop(scene: Scene, provider: Provider) -> None:
    """The next daemon writes the login of the one renewal and never asks the provider again."""
    assert provider.asked == 1
    scene.start()
    await passed(scene, 30, SOON)
    assert provider.asked == 1
    stored = scene.hub.opened(scene.id)
    assert (stored["token"], stored["refresh_token"]) == ("access-1", "refresh-1")
    assert provider.reads[-1] == "access-1"


@EVERY_LOGIN
def test_a_stop_during_the_request_keeps_the_new_login(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str, owner: str
) -> None:
    asked, answers = held_requests(monkeypatch)

    async def body(scene: Scene, provider: Provider) -> None:
        task = asyncio.create_task(scene.tick(NOW))
        await asked.wait()
        task.cancel()
        await asyncio.wait([task], timeout=0.05)
        assert not task.done()
        answers.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        await kept_after_the_stop(scene, provider)

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_refusal_marks_no_login_from_before_a_reset_during_the_request(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str, owner: str
) -> None:
    """While the provider is asked the record is removed and stored again, and then the hub serves the former login once
    more. A mark over that one would keep every release its owner withdrew."""
    asked, answers = held_requests(monkeypatch)

    async def body(scene: Scene, provider: Provider) -> None:
        provider.renewals.append(httpx.Response(400, json={"error": "invalid_grant"}))
        task = asyncio.create_task(scene.tick(NOW))
        await asked.wait()
        former = scene.hub.served[scene.id].record
        of: dict[str, Any] = {"owner": owner, "kind": scene.record_kind, "primary": scene.primary}
        scene.hub.add(login_of(kind, "new"), version=1, record_id=scene.id, ts=WALL + 10, **of)
        await scene.notice()
        scene.hub.served[scene.id].record = former
        if scene.primary:
            scene.env.hub.records[(owner, scene.record_kind)] = former
        answers.set()
        await task
        assert provider.asked == 1
        assert scene.hub.served[scene.id].record == former
        assert "relogin_failed" in scene.env.log()

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
@pytest.mark.parametrize("begun_by", ["limit", "login"])
def test_the_stop_waits_for_a_renewal_of_a_round_begun_at_once(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str, owner: str, begun_by: str
) -> None:
    """The round after a `429` and the one after a login run outside the supervisor. Its stop waits for a renewal under
    way in one of them as for one of a regular round, and leaves the daemon no task to cancel."""
    asked, answers = held_requests(monkeypatch)
    monkeypatch.setattr(after_limit, "ask", lambda *_args: True)
    monkeypatch.setattr(after_login, "_named", lambda _context: {owner})

    async def for_ever(_seconds: float) -> None:
        await asyncio.Event().wait()

    async def body(scene: Scene, provider: Provider) -> None:
        context = scene.env.context
        context.host = SimpleNamespace(sleep=for_ever)
        context.config.anthropic_usage_url = USAGE_URL
        regular = asyncio.Event()

        async def tick(*_args: Any) -> None:
            if regular.is_set():
                await scene.tick(NOW)
            regular.set()  # the regular round finds nothing due

        monkeypatch.setattr(tasks, "tick", tick)
        policy = SupervisorPolicy(stop_timeout=5.0)
        supervisor = Supervisor(
            tasks.TASKS, clock=time.monotonic, sleep=for_ever, policy=policy, log=io.StringIO(), install_signals=False
        )
        before = asyncio.all_tasks()
        daemon = asyncio.create_task(supervisor.run(context))
        await asyncio.wait_for(regular.wait(), 5)
        if begun_by == "limit":
            after_limit.schedule(context, after_limit.measure(context, f"operator:sub-{scene.id}"))
        else:
            after_login.soon(context, owner)
        await asyncio.wait_for(asked.wait(), 5)
        supervisor.request_stop()
        await asyncio.wait([daemon], timeout=0.05)
        assert not daemon.done()
        answers.set()
        assert await daemon == 0
        assert await lifecycle._finish_stray_tasks(0.5, before) == 0
        context.stopping.clear()
        await kept_after_the_stop(scene, provider)

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_no_request_begins_while_the_daemon_stops(store_dsn: str, kind: str, owner: str) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        scene.env.context.stopping = asyncio.Event()
        scene.env.context.stopping.set()
        await scene.tick(NOW)
        assert provider.asked == 0
        assert "reason=stopping" in scene.env.log()
        scene.env.context.stopping.clear()
        await passed(scene, 30, SOON)
        assert (provider.asked, provider.reads[-1]) == (1, "access-1")

    run(store_dsn, kind, owner, body)


@pytest.mark.parametrize("fails", [False, True])
def test_the_storing_ends_although_its_task_is_cancelled(fails: bool) -> None:
    log = io.StringIO()

    async def main() -> None:
        begun, goes_on = asyncio.Event(), asyncio.Event()
        stored: list[bool] = []

        async def storing() -> None:
            begun.set()
            await goes_on.wait()
            if fails:
                raise RuntimeError("store")
            stored.append(True)

        task = asyncio.create_task(renewal.to_end(SimpleNamespace(log=log), storing()))
        await begun.wait()
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        goes_on.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert stored == ([] if fails else [True])
        assert ("renewal_failed_at_stop error=RuntimeError" in log.getvalue()) is fails

    asyncio.run(main())


# U-RUN-quota (ADR-1027 section 2, 05-runner.md section 10.6; `quota.unopened`): the elected device says which record it
# repeatedly cannot open, so the hub can elect one that opens it. The same for every login of either agent program: its
# key may still arrive (`AFTER_S`), a record that stays closed is named once an hour, and a new version, a record that
# opens and an older hub end it. A record the device refuses while it fetches it is never cached; it counts the same.

STEP = 60


async def reported(scene: Scene) -> list[dict[str, Any]]:
    return [item for item in await quota_items(scene.env) if "unopened" in item]


async def rounds(scene: Scene, start: float, end: float) -> None:
    for at in range(int(start), int(end), STEP):
        await scene.tick(float(at))


@EVERY_LOGIN
def test_a_record_that_stays_closed_is_named_with_its_version_once_an_hour(
    store_dsn: str, kind: str, owner: str
) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused = set()
        scene.claims = True
        scene.store_login(login_of(kind, "0"), 2, epoch=2)  # sealed for a key this device does not have
        await scene.notice()
        await rounds(scene, NOW, NOW + unopened.AFTER_S)
        assert await reported(scene) == []  # the key of a new version may only arrive with the next synchronisation
        end = NOW + unopened.AFTER_S + 1200  # the longest time between two tries of a poller is 900 s
        await rounds(scene, NOW + unopened.AFTER_S, end)
        [item] = await reported(scene)
        assert (item["owner_id"], item["subscription_id"], item["unopened"]) == (owner, scene.id, 2)
        assert set(item) == {"owner_id", "subscription_id", "unopened", "fetched_at"}
        Contracts.load().validate("outbox/item.json", {"origin_seq": 1, "item_kind": "quota", "body": item})
        await rounds(scene, end, end + unopened.AGAIN_S + 900)
        assert [found["unopened"] for found in await reported(scene)] == [2, 2]
        assert provider.reads == []
        # a new version that opens: read at once, and nothing is reported any more
        scene.store_login(login_of(kind, "new"), 3)
        await scene.notice()
        later = end + unopened.AGAIN_S + 960
        await rounds(scene, later, later + 2 * unopened.AGAIN_S)
        assert provider.reads[0] == "access-new"
        assert len(await reported(scene)) == 2

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_an_older_hub_gets_no_report(store_dsn: str, kind: str, owner: str) -> None:
    async def body(scene: Scene, _provider: Provider) -> None:
        scene.store_login(login_of(kind, "0"), 2, epoch=2)
        await scene.notice()
        await rounds(scene, NOW, NOW + 3000)
        assert await reported(scene) == []

    run(store_dsn, kind, owner, body)


@pytest.mark.parametrize(("version", "sig"), [(2, "sig"), (3, "newer"), (2, "stored-again")])
def test_the_first_failure_counts_per_login(version: int, sig: str) -> None:
    """A device the duty comes back to says at its first try that the same login still does not open; another version,
    or another record stored under the same ID and version, gets its time again."""

    class Context:
        identity = None

    context = Context()
    unopened._failing(context)["r"] = unopened.Failing((2, "sig"), NOW)

    async def failed() -> float:
        login = ("r", version, sig)
        await unopened.failed(context, None, owner="o", login=login, primary=True, now=NOW + 5000)
        return unopened._failing(context)["r"].since

    assert asyncio.run(failed()) == (NOW if (version, sig) == (2, "sig") else NOW + 5000)
    lower = ("r", 1, "stored-again-later")  # the record was removed and stored again: its versions begin at 1
    asyncio.run(unopened.failed(context, None, owner="o", login=lower, primary=True, now=NOW + 6000))
    assert unopened._failing(context) == {"r": unopened.Failing((1, "stored-again-later"), NOW + 6000)}
    unopened._failing(context)["r"] = unopened.Failing((version, sig), NOW)
    unopened.opened(context, lower)
    assert unopened._failing(context) == {}


@pytest.mark.parametrize("version", [1, 2, 3], ids=["older", "same", "newer"])
@pytest.mark.parametrize("sig", ["sig", None], ids=["signed", "unsigned"])
def test_what_is_cached_says_nothing_about_another_login_the_hub_answered_and_this_device_refused(
    version: int, sig: str | None
) -> None:
    """The record was removed and stored again, so the refused login may have any version, also none that is later. The
    cached login neither ends its failures by opening nor takes their place by failing."""
    context, cached = type("Context", (), {"identity": None})(), ("r", 2, "former")
    refusal = cache.Refusal(ALICE, "r", version, sig=sig)
    cache.refused(context)["r", KIND] = refusal
    asyncio.run(unopened.failed(context, None, owner=ALICE, login=cached, primary=True, now=NOW - 1))
    assert unopened._failing(context) == {}
    asyncio.run(unopened.refused(context, None, {ALICE}, NOW))
    unopened.opened(context, cached)
    asyncio.run(unopened.failed(context, None, owner=ALICE, login=cached, primary=True, now=NOW + 1))
    refusal.counted = False
    asyncio.run(unopened.refused(context, None, {ALICE}, NOW + 900))
    assert unopened._failing(context) == {"r": unopened.Failing((version, sig), NOW)}


def refuse(scene: Scene, reason: str) -> None:
    """The hub's record of the scene is one this device refuses."""
    record = scene.hub.served[scene.id].record
    if reason == "signature_invalid":
        record["sig"] = make_record({"token": "other"})["sig"]
    else:
        record["header"] = {**record["header"], "author": uuid7()}


@EVERY_LOGIN
@pytest.mark.parametrize("reason", ["signature_invalid", "wrap_unauthorized"])
@pytest.mark.parametrize("held", [False, True], ids=["never-cached", "older-one-cached"])
def test_a_record_refused_while_it_is_fetched_is_named_as_one_that_stays_closed(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str, owner: str, *, reason: str, held: bool
) -> None:
    async def refreshed(_poller: SubscriptionPoller) -> bool:
        return True

    monkeypatch.setattr(SubscriptionPoller, "_refresh_logs", refreshed)

    async def body(scene: Scene, provider: Provider) -> None:
        context = scene.env.context
        provider.refused = set()
        scene.claims = True
        if held:
            await scene.notice()
        elif scene.primary:
            await cache.purge(context, owner, scene.record_kind)
        scene.store_login(login_of(kind, "0"), 2)
        refuse(scene, reason)
        with contextlib.suppress(cache.RecordRefused):
            await scene.notice()
        await rounds(scene, NOW, NOW + unopened.AFTER_S)
        assert await reported(scene) == []
        end = NOW + unopened.AFTER_S + 1200
        await rounds(scene, NOW + unopened.AFTER_S, end)
        [item] = await reported(scene)
        assert (item["owner_id"], item["subscription_id"], item["unopened"]) == (owner, scene.id, 2)
        assert f"code={reason}" in scene.env.log()
        assert set(provider.reads) <= ({"access-0"} if held else set())
        # a new version that verifies: fetched with the next round, read, and nothing is reported any more
        scene.store_login(login_of(kind, "new"), 3)
        await rounds(scene, end, end + 2 * unopened.AGAIN_S)
        assert provider.reads[-1] == "access-new"
        assert len(await reported(scene)) == 1
        assert (cache.refused(context), unopened._failing(context)) == ({}, {})

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_refused_record_stored_again_under_the_same_version_is_named_although_the_former_one_opens(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str, owner: str
) -> None:
    """Only the signature tells it from the login this device still caches and reads, and from the one stored after it,
    which has not failed yet and is named after a time of its own."""

    async def refreshed(_poller: SubscriptionPoller) -> bool:
        return True

    monkeypatch.setattr(SubscriptionPoller, "_refresh_logs", refreshed)

    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused = set()
        scene.claims = True
        await scene.notice()
        scene.store_login(login_of(kind, "new"), 1)
        refuse(scene, "signature_invalid")
        with pytest.raises(cache.RecordRefused):
            await scene.notice()
        await rounds(scene, NOW, NOW + 2 * POLL_S)
        assert [(item["subscription_id"], item["unopened"]) for item in await reported(scene)] == [(scene.id, 1)]
        scene.store_login(login_of(kind, "newest"), 1)
        refuse(scene, "signature_invalid")
        own = NOW + 2 * POLL_S + unopened.AFTER_S
        await rounds(scene, NOW + 2 * POLL_S, own)
        assert len(await reported(scene)) == 1
        await rounds(scene, own, NOW + 4 * POLL_S)
        assert len(await reported(scene)) == 2
        assert set(provider.reads) == {"access-0"}

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_refused_fetch_counts_and_is_reported_with_the_time_it_began(store_dsn: str, kind: str, owner: str) -> None:
    """The hub holds a report against the login it stores when the report is not older: a login stored between the fetch
    and the counting has not failed."""

    async def body(scene: Scene, _provider: Provider) -> None:
        context, wall = scene.env.context, [NOW]
        scene.env.sync.wall = lambda: wall[0]
        desired = {"subscriptions": {"api": scene.api, "renewal_claims": True}}
        scene.store_login(login_of(kind, "0"), 2)
        refuse(scene, "signature_invalid")
        for began in (NOW, NOW + unopened.AFTER_S):
            wall[0] = began
            with pytest.raises(cache.RecordRefused):
                await scene.notice()
            wall[0] += 25
            await unopened.refused(context, desired, {owner}, wall[0])
        assert unopened._failing(context)[scene.id].since == NOW
        assert [item["fetched_at"] for item in await reported(scene)] == [time_text(NOW + unopened.AFTER_S)]

    run(store_dsn, kind, owner, body)


@pytest.mark.parametrize("kind", [PRIMARY, PROGRAM_KIND])
def test_a_refusal_under_the_owner_ends_with_a_later_answer_by_the_records_id(store_dsn: str, kind: str) -> None:
    async def body(scene: Scene, _provider: Provider) -> None:
        context, desired = scene.env.context, {"subscriptions": {"api": scene.api, "renewal_claims": True}}
        scene.store_login(login_of(kind, "1"), 1)
        refuse(scene, "signature_invalid")
        with pytest.raises(cache.RecordRefused):
            await scene.notice()
        assert list(cache.refused(context)) == [(ALICE, scene.record_kind)]
        scene.store_login(login_of(kind, "new"), 1)
        assert await subscriptions.fetch(context, scene.id, scene.record_kind) is not None
        assert cache.refused(context) == {}
        assert cache.unread(context) == {ALICE}  # the login cached under the owner is still the one before it
        await unopened.refused(context, desired, {ALICE}, NOW + POLL_S)
        assert (await reported(scene), unopened._failing(context)) == ([], {})

    run(store_dsn, kind, ALICE, body)


@pytest.mark.parametrize("kind", sorted(SUBSCRIPTION_KINDS))
@pytest.mark.parametrize("later", ["verified", "refused"])
def test_the_order_in_which_two_fetches_began_decides_not_the_one_in_which_they_ended(kind: str, later: str) -> None:
    """The fetch under the owner began first and ends last, after the one by the record's ID found another login."""
    context = type("Context", (), {})()
    former = make_record({"token": "former"}, kind=kind)
    record_id = former["header"]["id"]
    present = make_record({"token": "present"}, kind=kind, record_id=record_id)
    first, second, third = (cache.Asked(order, NOW + order) for order in (1, 2, 3))
    if later == "verified":
        cache.answered(context, record_id, record_id, kind, second)
    else:
        cache.note_refused(context, record_id, ALICE, kind, present, code="signature_invalid", asked=second)
    kept = dict(cache.refused(context))
    cache.note_refused(context, ALICE, ALICE, kind, former, code="signature_invalid", asked=first)
    assert (cache.refused(context), cache.unread(context)) == (kept, {ALICE})
    cache.note_refused(context, ALICE, ALICE, kind, present, code="signature_invalid", asked=third)
    assert cache.refused(context)[ALICE, kind].at == third.at


@EVERY_LOGIN
def test_a_refused_record_of_an_owner_the_hub_names_another_device_for_is_not_counted(
    store_dsn: str, kind: str, owner: str
) -> None:
    async def body(scene: Scene, _provider: Provider) -> None:
        scene.claims, scene.named = True, False
        scene.store_login(login_of(kind, "0"), 2)
        refuse(scene, "signature_invalid")
        for at in (NOW, NOW + 1000):
            with pytest.raises(cache.RecordRefused):
                await scene.notice()
            await scene.tick(at)
        assert (await reported(scene), unopened._failing(scene.env.context)) == ([], {})

    run(store_dsn, kind, owner, body)


@pytest.mark.parametrize("kind", [PRIMARY, PROGRAM_KIND])
def test_a_cached_login_is_read_while_the_logs_are_not_reached(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The newer version was refused; the older one, which opens here, is read whether the newer one can be judged again
    or not."""

    async def not_reached(_poller: SubscriptionPoller) -> bool:
        return False

    monkeypatch.setattr(SubscriptionPoller, "_refresh_logs", not_reached)

    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused = set()
        await scene.notice()
        scene.store_login(login_of(kind, "1"), 2)
        refuse(scene, "signature_invalid")
        with pytest.raises(cache.RecordRefused):
            await scene.notice()
        await scene.tick(NOW)
        assert provider.reads == ["access-0"]

    run(store_dsn, kind, ALICE, body)


@pytest.mark.parametrize("kind", cache.KINDS)
def test_only_a_refused_subscription_login_is_counted(kind: str) -> None:
    context = type("Context", (), {"identity": None})()
    cache.refused(context)[ALICE, kind] = cache.Refusal(ALICE, "r", 2)
    asyncio.run(unopened.refused(context, None, {ALICE}, NOW))
    assert ("r" in unopened._failing(context)) is (kind in SUBSCRIPTION_KINDS)


@pytest.mark.parametrize(
    ("record", "code"),
    [
        (None, "header_invalid"),
        ({"header": {"id": "x"}}, "header_invalid"),
        (make_record({"token": "t"}, owner=uuid7()), "header_invalid"),  # the record of somebody else
        (make_record({"token": "t"}), "version_conflict"),  # older than the cached one, which opens
    ],
)
def test_a_record_that_names_no_failure_of_this_device_is_not_kept(record: object, code: str) -> None:
    context = type("Context", (), {})()
    cache.note_refused(context, ALICE, ALICE, "github", record, code=code)
    assert cache.refused(context) == {}
