"""U-RUN-quota (ADR-1882, amendment of 2026-12-27): a login brings the first reading of its subscription with it
(`quota.after_login`); before, it waited for the next round of the task `quota`."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_runner.central import role
from agent_runner.credentials import program_records
from agent_runner.credentials.hints import HANDLERS
from agent_runner.credentials.reconcile import step
from agent_runner.login.program_login import KIND
from agent_runner.model import gateways
from agent_runner.quota import after_limit, after_login, program_quota

from ..credentials.identity_kit import ORG_A
from ..credentials.kit import ALICE, WALL, Env, kit_env
from ..credentials.subscription_kit import SubscriptionHub
from .test_program_quota import NOW, USAGE, central, desired, login, quota_items

STATE = desired(ORG_A, api=program_quota.RECORDS_API)


class Rounds:
    """The rounds of the task `quota`, counted."""

    def __init__(self) -> None:
        self.ran = 0
        self.gate = asyncio.Event()
        self.gate.set()

    async def run(self, begun: Callable[[], None]) -> None:
        begun()
        self.ran += 1
        await self.gate.wait()


class Log(list[str]):
    def write(self, text: str) -> None:
        self.append(text)

    def flush(self) -> None:
        return None


def scene(
    monkeypatch: pytest.MonkeyPatch, *, before: dict[str, Any], after: dict[str, Any] | None = None, acts: bool = True
) -> tuple[SimpleNamespace, Rounds, list[str]]:
    """A daemon whose last desired state is `before` and whose newer one is `after`; the state reads are counted."""
    rounds, begun = Rounds(), []
    service = SimpleNamespace(env=SimpleNamespace(desired=before))
    context = SimpleNamespace(log=Log(), service=service)
    setattr(context, after_limit.ROUND, rounds)

    async def begin() -> None:
        begun.append("begin")
        if after is None:
            raise RuntimeError
        service.env.desired = after

    monkeypatch.setattr(after_login, "running_service", lambda _context: service)
    monkeypatch.setattr(after_login, "engine_for", lambda _context: SimpleNamespace(begin=begin))
    monkeypatch.setattr(role, "current", lambda _context: acts)
    return context, rounds, begun


def test_a_device_that_measures_the_owner_reads_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    async def main() -> None:
        context, rounds, begun = scene(monkeypatch, before=STATE)
        after_login.soon(context, ORG_A)
        after_login.soon(context, ORG_A)  # covered by the one that waits
        await after_limit.settle(context)
        assert (rounds.ran, begun) == (1, [])
        after_login.soon(context, ORG_A)
        await after_limit.settle(context)
        assert rounds.ran == 2

    asyncio.run(main())


def test_a_login_during_a_round_gets_a_round_of_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    async def main() -> None:
        context, rounds, _begun = scene(monkeypatch, before=STATE)
        rounds.gate.clear()
        after_login.soon(context, ORG_A)
        while rounds.ran == 0:
            await asyncio.sleep(0)
        for _notice in range(5):  # the running round may have passed the record already: one more serves them all
            after_login.soon(context, ORG_A)
        rounds.gate.set()
        await after_limit.settle(context)
        assert rounds.ran == 2

    asyncio.run(main())


@pytest.mark.parametrize(
    ("after", "acts", "ran", "begun"),
    [
        (STATE, True, 1, ["begin"]),  # the owner's first subscription: the newer state names this device
        (desired(ALICE), True, 0, ["begin"]),
        (STATE, False, 0, []),  # no central executor: its next regular round reads what is its own
    ],
    ids=["named-now", "still-another-device", "no-central-executor"],
)
def test_the_first_subscription_of_an_owner_is_read_by_the_state_that_names_the_device(
    monkeypatch: pytest.MonkeyPatch, after: dict[str, Any], acts: bool, ran: int, begun: list[str]
) -> None:
    async def main() -> None:
        context, rounds, seen = scene(monkeypatch, before=desired(ALICE), after=after, acts=acts)
        after_login.soon(context, ORG_A)
        await after_limit.settle(context)
        assert (rounds.ran, seen) == (ran, begun)

    asyncio.run(main())


def test_a_failure_is_logged_and_leaves_the_next_login_its_round(monkeypatch: pytest.MonkeyPatch) -> None:
    async def main() -> None:
        context, rounds, _begun = scene(monkeypatch, before=desired(ALICE))
        after_login.soon(context, ORG_A)
        await after_limit.settle(context)
        assert context.log == ["runner.quota read_after_login_failed error=RuntimeError\n"]
        assert rounds.ran == 0
        context.service.env.desired = STATE
        after_login.soon(context, ORG_A)
        await after_limit.settle(context)
        assert rounds.ran == 1

    asyncio.run(main())


def test_many_first_subscriptions_share_one_state_read_and_one_round(monkeypatch: pytest.MonkeyPatch) -> None:
    both = {**STATE, "quota_poll_owners": [ORG_A, ALICE]}

    async def main() -> None:
        context, rounds, begun = scene(monkeypatch, before={**STATE, "quota_poll_owners": []}, after=both)
        after_login.soon(context, ORG_A)
        after_login.soon(context, ALICE)
        await after_limit.settle(context)
        assert (rounds.ran, begun) == (1, ["begin"])

    asyncio.run(main())


def test_a_notice_during_the_state_read_waits_for_the_next_one(monkeypatch: pytest.MonkeyPatch) -> None:
    async def main() -> None:
        context, rounds, _begun = scene(monkeypatch, before={**STATE, "quota_poll_owners": []})
        reads: list[list[str]] = []

        async def begin() -> None:
            reads.append(sorted(after_login._pass(context).waiting))
            if len(reads) == 1:
                after_login.soon(context, ALICE)  # its owner is not named by the state this read brings
                context.service.env.desired = STATE
            else:
                context.service.env.desired = {**STATE, "quota_poll_owners": [ORG_A, ALICE]}

        monkeypatch.setattr(after_login, "engine_for", lambda _context: SimpleNamespace(begin=begin))
        after_login.soon(context, ORG_A)
        await after_limit.settle(context)
        assert (len(reads), rounds.ran) == (2, 2)  # the round of the first owner, then one for the later notice
        assert not after_login._pass(context).waiting

    asyncio.run(main())


@pytest.mark.parametrize("begins", [True, False], ids=["in-the-round", "before-it-began"])
def test_a_round_that_fails_is_never_tried_in_a_circle(monkeypatch: pytest.MonkeyPatch, begins: bool) -> None:
    async def main() -> None:
        context, _rounds, _begun = scene(monkeypatch, before=STATE)
        tried: list[str] = []

        async def fails(begun: Callable[[], None]) -> None:
            tried.append("run")
            if begins:
                begun()
            raise ValueError

        setattr(context, after_limit.ROUND, SimpleNamespace(run=fails))
        after_login.soon(context, ORG_A)
        await after_limit.settle(context)
        assert (tried, after_login._pass(context)) == (["run"], after_login.Pass())
        assert context.log == ["runner.quota read_after_login_failed error=ValueError\n"]

    asyncio.run(main())


def test_an_owner_named_no_more_when_the_round_begins_is_asked_for_again(monkeypatch: pytest.MonkeyPatch) -> None:
    async def main() -> None:
        context, rounds, begun = scene(monkeypatch, before=STATE, after=desired(ALICE))
        plain = rounds.run

        async def later(start: Callable[[], None]) -> None:
            context.service.env.desired = desired(ALICE)  # a newer state came while the round before still ran
            await plain(start)

        setattr(context, after_limit.ROUND, SimpleNamespace(run=later))
        after_login.soon(context, ORG_A)
        await after_limit.settle(context)
        assert (rounds.ran, begun, after_login._pass(context).waiting) == (1, ["begin"], set())

    asyncio.run(main())


def test_nothing_happens_without_the_task_or_an_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    async def main() -> None:
        bare = SimpleNamespace()
        after_login.soon(bare, ORG_A)  # not enrolled: no task `quota`
        assert not after_limit.watch_for(bare).tasks
        context, rounds, _begun = scene(monkeypatch, before=STATE)
        monkeypatch.setattr(after_login, "running_service", lambda _context: None)
        monkeypatch.setattr(after_login, "engine_for", lambda _context: None)
        after_login.soon(context, ORG_A)
        await after_limit.settle(context)
        assert rounds.ran == 0

    asyncio.run(main())


@pytest.mark.parametrize("way", ["hint", "reconcile"])
def test_a_further_subscription_is_measured_by_the_notice_of_its_login(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    """The measured defect of 2026-12-27: a further subscription of an organization that had one already kept
    `reading: null`. The notice of its login alone reads and reports it, without another tick - also when the record was
    removed and stored again at the version this device holds, which the list of the hub does not tell."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        asked: list[str] = []

        def answer(request: httpx.Request) -> httpx.Response:
            asked.append(request.headers["authorization"])
            return httpx.Response(200, json=USAGE)

        found = program_quota.ProgramQuotaPoller(
            context=env.context,
            client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(answer)),
            central=central,
            clock=lambda: 0.0,
        )

        async def read(begun: Callable[[], None] = lambda: None) -> None:
            begun()
            await found.tick(STATE, NOW)

        service = SimpleNamespace(env=SimpleNamespace(desired=STATE))
        monkeypatch.setattr(gateways, "running_service", lambda _context: service)
        monkeypatch.setattr(after_login, "running_service", lambda _context: service)
        setattr(env.context, after_limit.ROUND, SimpleNamespace(run=read))
        first = hub.add(login(token="access-a"), owner=ORG_A, kind=KIND, primary=True)
        await program_records.reread(env.context, ORG_A, STATE)
        await read()

        async def noticed() -> None:
            if way == "hint":
                await HANDLERS["credentials"](env.context, {"owner_id": ORG_A})
            else:
                changed: Any = SimpleNamespace(context=env.context, desired={**STATE, "credentials_changed": [ORG_A]})
                await step(changed)
            await after_limit.settle(env.context)

        further = hub.add(login(token="access-b"), owner=ORG_A, kind=KIND)
        await noticed()
        assert asked == ["Bearer access-a", "Bearer access-b"]
        assert [item["subscription_id"] for item in await quota_items(env)] == [first, further]
        hub.add(login(token="access-c"), owner=ORG_A, kind=KIND, record_id=further, ts=WALL + 1)
        await noticed()
        assert asked == ["Bearer access-a", "Bearer access-b", "Bearer access-c"]
        assert [item["subscription_id"] for item in await quota_items(env)] == [first, further, further]

    async def main() -> None:
        async with kit_env(store_dsn) as env:
            await env.add_ck(owner=ORG_A)
            await body(env, SubscriptionHub(env.hub, state_api=program_quota.RECORDS_API).install())

    asyncio.run(main())
