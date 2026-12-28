"""U-RUN-quota (KOR-50, ADR-081 section 2; KONZEPT E-73, ADR-818 sections 6 and 10): after a `429` of the provider
on a subscription access this device reads the quota of that access at once and reports it with the items of the
quota polls - measurement only. It marks nothing, moves no session and touches no order; the read keeps its limits
(one per access per minute, the wait the usage endpoint demands after its own `429`) and an
unanswered one is asked for again until the endpoint answered or 900 s passed.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.model import access, limits
from agent_runner.quota import after_limit, program_quota, tasks
from agent_runner.quota.further import FurtherPoller
from agent_runner.quota.subscription import OwnerState, SubscriptionPoller
from agent_runner.sync.outbox import open_item

from ..credentials.kit import BOB
from ..model.fallback_kit import ENTRY_A, T0, FKit, fallback_kit, listed, order, state, usage_document
from ..model.kit import ALICE, TOKEN, model_env
from ..model.test_orders import own_record, started
from ..quota.double import USAGE_PATH, Answer

Body = Callable[[FKit], Awaitable[None]]
RECORD = "01930060-0000-7000-8000-000000000060"
KEY_A = limits.operator_key(ENTRY_A)
TOKEN_FILE = limits.operator_key("seat")
"""The access key of a token file: a session of an earlier runner may still carry one (ADR-538)."""
OWN = order(1, "subscription", "own")
POLLED = {**state(listed(1, OWN)), "quota_poll_owners": [ALICE]}
"""The device state of a session on the owner's own subscription which this device polls."""


def run(dsn: str, body: Body) -> None:
    async def main() -> None:
        async with model_env(dsn) as env, fallback_kit(env) as found:
            await body(found)

    asyncio.run(main())


def rounds(found: FKit) -> tasks.Round:
    """The rounds of the task `quota` as its `run` sets them up."""
    url = found.context.config.anthropic_usage_url
    found.context.config.openrouter_key_file = None  # no spend of a platform key in these suites
    made = tasks.Round(found.context, SubscriptionPoller(context=found.context, url=url), found.wall)
    setattr(found.context, after_limit.ROUND, made)
    return made


async def items(found: FKit, kind: str) -> list[dict[str, Any]]:
    rows = await found.env.rows("SELECT origin_seq, item_kind, body_ct FROM runner.outbox ORDER BY origin_seq")
    key = found.env.sync.storage_key
    return [open_item(key, seq, item, bytes(blob)) for seq, item, blob in rows if item == kind]


async def own_key(found: FKit) -> str:
    """The access key of the owner's own subscription."""
    return limits.operator_key("sub-" + await own_record(found))


def reads(found: FKit, secret: str) -> int:
    wanted = f"Bearer {secret}"
    return sum(
        1 for path, headers in found.quotas.requests if path == USAGE_PATH and headers.get("authorization") == wanted
    )


async def limited(found: FKit, sid: str, status: int = 429, served: str | None = None) -> None:
    """The gateway's record of one request the provider answered with `status`, through the real journal; `served`: the
    subscription record it names."""
    found.emit(status, sid)
    if served is not None:
        last = found.guest.records[-1]
        found.guest.records[-1] = dataclasses.replace(last, body={**last.body, "subscription_id": served})
    await found.consume()
    await after_limit.settle(found.context)


def test_the_read_waits_as_the_usage_endpoint_demands_and_is_repeated_until_answered(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        made = rounds(found)
        sid = await started(found, 1, OWN)
        found.set_desired(POLLED)
        await made.run()
        assert reads(found, TOKEN) == 1
        watch = after_limit.watch_for(found.context)
        # the usage endpoint answers its own `429`: no read before `max(Retry-After, 300 s)`
        found.quotas.documents[TOKEN] = Answer(429, b"{}", {"retry-after": "400"})
        found.wall.now = start = T0 + 100
        await limited(found, sid)
        assert reads(found, TOKEN) == 2
        key = await own_key(found)
        assert watch.pending == {key: start}
        found.quotas.documents[TOKEN] = Answer(500, b"{}")
        found.wall.now = start + 399
        await limited(found, sid)  # a further `429` of the provider reads nothing while the wait holds
        await made.run()
        assert reads(found, TOKEN) == 2
        # the wait is over: the next round reads again; no answer - asked again a minute later
        found.wall.now = start + 400
        await made.run()
        assert reads(found, TOKEN) == 3
        found.wall.now = start + 430
        await made.run()
        assert reads(found, TOKEN) == 3
        found.wall.now = start + 460
        await made.run()
        assert reads(found, TOKEN) == 4
        # a successful request of the session ends the repeats
        await limited(found, sid, 200)
        assert watch.pending == {}
        found.wall.now = start + 600
        await made.run()
        assert reads(found, TOKEN) == 4
        # 900 s after the first `429` an unanswered read is given up; the regular poll goes on
        found.wall.now = begin = start + 700
        await limited(found, sid)
        assert reads(found, TOKEN) == 5
        assert watch.pending == {key: begin}
        found.wall.now = begin + after_limit.REPEAT_S
        await made.run()
        assert watch.pending == {}
        assert await found.limits() == 0

    run(store_dsn, body)


def test_a_429_on_the_own_subscription_is_read_by_the_device_that_polls_the_owner(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        made = rounds(found)
        sid = await started(found, 1, OWN)
        # this device does not poll the owner: its `quota` item would be refused, so nothing is read here
        await made.run()
        await limited(found, sid)
        assert reads(found, TOKEN) == 0
        key = await own_key(found)
        assert key in after_limit.watch_for(found.context).pending
        # the hub names this device for the owner
        found.set_desired(POLLED)
        found.wall.now = T0 + 100
        await made.run()
        assert reads(found, TOKEN) == 1
        found.quotas.documents[TOKEN] = usage_document(five=100.0)
        found.wall.now = T0 + 200
        await limited(found, sid)
        assert reads(found, TOKEN) == 2
        sent = await items(found, "quota")
        assert len(sent) == 2
        assert sent[-1]["owner_id"] == ALICE
        assert max(window["used_percent"] for window in sent[-1]["windows"]) == 100
        assert "limited" not in sent[-1]
        assert await found.limits() == 0
        assert await found.pause_row(sid) is None
        assert (await found.stored(sid)).model_access == "subscription"
        assert f"runner.quota read_after_limit key={key}" in found.log()
        # at most one read per access per minute; the endpoint answered, so nothing is left to repeat
        watch = after_limit.watch_for(found.context)
        await limited(found, sid)
        assert (reads(found, TOKEN), list(watch.pending)) == (2, [key])
        found.wall.now = T0 + 200 + after_limit.CHECK_S
        await made.run()
        assert (reads(found, TOKEN), watch.pending) == (2, {})
        # the usage endpoint refuses the token: a refusal holds no later read back (ADR-1892 section 6f), so the next
        # `429` of a session, which shows that the token works, is followed by a read again
        found.quotas.documents.pop(TOKEN)
        found.wall.now = T0 + 300
        await limited(found, sid)
        assert reads(found, TOKEN) == 3
        found.wall.now = T0 + 400
        await limited(found, sid)
        assert reads(found, TOKEN) == 4
        assert TOKEN not in found.log()

    run(store_dsn, body)


class Fake:
    """A poller that takes every access named in `known`."""

    def __init__(self, *known: str, settled: float = float("-inf")) -> None:
        self.known = set(known)
        self.asked: list[tuple[str, float]] = []
        self.at = settled
        self.records: dict[str, OwnerState] = {}

    def hasten(self, name: str, now: float) -> bool:
        self.asked.append((name, now))
        return name in self.known

    def settled(self, _name: str) -> float:
        return self.at


def fake_round(context: Any, **pollers: Any) -> SimpleNamespace:
    ran: list[float] = []

    async def run_round() -> None:
        ran.append(made.wall())

    made = SimpleNamespace(
        subscriptions=pollers.get("own"),
        further=lambda: pollers.get("further"),
        program=lambda: pollers.get("program", SimpleNamespace(records={})),
        wall=lambda: 1000.0,
        run=run_round,
        ran=ran,
    )
    setattr(context, after_limit.ROUND, made)
    return made


def bare() -> Any:
    lines: list[str] = []
    return SimpleNamespace(log=SimpleNamespace(write=lines.append, flush=lambda: None), lines=lines)


def test_each_access_is_read_by_the_poller_that_measures_it() -> None:
    async def main() -> None:
        context = bare()
        own, shared = Primary({NEXT: ALICE}), Fake(RECORD)
        made = fake_round(context, own=own, further=shared)
        env = SimpleNamespace(context=context)
        for key in (limits.operator_key("sub-" + NEXT), limits.operator_key("sub-" + RECORD), TOKEN_FILE):
            after_limit.observe(env, 429, key)
        await after_limit.settle(context)
        assert (own.asked, shared.asked) == ([(ALICE, 1000.0)], [(RECORD, 1000.0)])
        assert made.ran == [1000.0, 1000.0]  # a token file is no subscription: nothing measures it
        # no fact about a subscription access: nothing is asked
        other_facts: tuple[tuple[object, str | None], ...] = (
            (429, None),
            (429, limits.dfx_key("d")),
            (402, KEY_A),
            (True, KEY_A),
            ("429", KEY_A),
        )
        for status, named in other_facts:
            after_limit.observe(env, status, named)
        after_limit.observe(SimpleNamespace(context=None), 429, KEY_A)
        await after_limit.settle(context)
        assert len(made.ran) == 2
        # a poller that does not exist yet, or does not measure the access: no round
        other = bare()
        fake_round(other, own=Primary({}))
        await after_limit.measure(other, KEY_A)
        assert other.lines == []
        # without the task `quota` nothing measures here
        idle = bare()
        await after_limit.measure(idle, KEY_A)
        assert after_limit.watch_for(idle).pending == {}
        after_limit.recheck(idle, 5.0)

    asyncio.run(main())


NEXT = "01930060-0000-7000-8000-000000000061"
"""The subscription the session of a test runs on after its change; `RECORD` is the one before."""


class Primary(Fake):
    """The poller of the primary records: it knows a record by its owner."""

    def __init__(self, records: dict[str, str]) -> None:
        super().__init__(*records.values())
        self.owners = records

    def owner_of(self, record_id: str) -> str | None:
        return self.owners.get(record_id)


def measured_by(context: Any, poller: str) -> tuple[Any, Any, dict[str, str]]:
    """The round of a device whose `poller` measures both records of a change: it, the round and the name each record
    has there."""
    if poller == "primary":
        names = {RECORD: ALICE, NEXT: BOB}
        found: Any = Primary(names)
        return found, fake_round(context, own=found, further=Fake()), names
    found, names = Fake(RECORD, NEXT), {RECORD: RECORD, NEXT: NEXT}
    if poller == "further":
        return found, fake_round(context, own=Primary({}), further=found), names
    found.records = {RECORD: OwnerState(), NEXT: OwnerState()}
    return found, fake_round(context, own=Primary({}), further=Fake(), program=found), names


EVERY_POLLER = pytest.mark.parametrize("poller", ["primary", "further", "program"])
"""The three pollers: the primary and the further records of the first program, every record of the second one."""


async def changed(found: FKit) -> str:
    """A session that held `RECORD` and then `NEXT`, whose login its gateway has now."""
    sid = await started(found, 1, OWN)
    async with found.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.session SET held_records = %s::text[] WHERE id = %s", ([RECORD, NEXT], sid))
    stamps = access.provisions(found.context).stamps
    stamps[sid] = dataclasses.replace(stamps[sid], record=NEXT, opened=NEXT)
    return sid


@EVERY_POLLER
def test_a_late_429_is_read_for_the_subscription_that_served_the_request(store_dsn: str, poller: str) -> None:
    """The request began before the session moved to another subscription, and its `429` came after: the reading of the
    former subscription is brought forward and not the one of the subscription the session runs on by now."""

    async def body(found: FKit) -> None:
        sid = await changed(found)
        measuring, _round, names = measured_by(found.context, poller)
        await limited(found, sid, served=RECORD)
        assert [name for name, _at in measuring.asked] == [names[RECORD]]
        assert list(after_limit.watch_for(found.context).pending) == [limits.operator_key("sub-" + RECORD)]
        await limited(found, sid, served=NEXT)
        assert [name for name, _at in measuring.asked] == [names[RECORD], names[NEXT]]

    run(store_dsn, body)


@EVERY_POLLER
def test_a_late_success_ends_the_repeats_of_its_own_subscription_alone(store_dsn: str, poller: str) -> None:
    async def body(found: FKit) -> None:
        sid = await changed(found)
        measured_by(found.context, poller)
        watch = after_limit.watch_for(found.context)
        await limited(found, sid, served=NEXT)
        waits = {limits.operator_key("sub-" + NEXT): 1000.0}
        assert watch.pending == waits
        await limited(found, sid, 200, served=RECORD)  # an answer of the subscription the session left
        assert watch.pending == waits
        # a record of a guest that does not name the subscription: which of the two served it is not known
        await limited(found, sid, 200)
        await limited(found, sid)
        assert watch.pending == waits
        await limited(found, sid, 200, served=NEXT)
        assert watch.pending == {}

    run(store_dsn, body)


def test_a_429_of_the_second_program_is_read_by_its_own_poller() -> None:
    async def main() -> None:
        context = bare()
        own, shared, program = Primary({NEXT: ALICE}), Fake(), Fake(RECORD)
        program.records = {RECORD: OwnerState()}
        made = fake_round(context, own=own, further=shared, program=program)
        after_limit.observe(SimpleNamespace(context=context), 429, limits.operator_key("sub-" + RECORD))
        await after_limit.settle(context)
        assert (own.asked, shared.asked, program.asked) == ([], [], [(RECORD, 1000.0)])
        assert made.ran == [1000.0]

    asyncio.run(main())


def test_an_answered_read_is_not_repeated_and_a_failing_one_is_logged() -> None:
    async def main() -> None:
        context = bare()
        shared = Fake(ENTRY_A.removeprefix("sub-"), settled=1000.0)
        fake_round(context, own=Primary({}), further=shared)
        watch = after_limit.watch_for(context)
        watch.pending[KEY_A] = 990.0
        after_limit.recheck(context, 1100.0)  # answered at 1000, after the `429` of 990
        assert (watch.pending, shared.asked) == ({}, [])

        async def broken() -> None:
            raise RuntimeError("round")

        after_limit.schedule(context, broken())
        await after_limit.settle(context)
        assert context.lines == ["runner.quota read_after_limit_failed error=RuntimeError\n"]
        cancelled = asyncio.ensure_future(asyncio.sleep(60))
        after_limit.schedule(context, _wait(cancelled))
        await asyncio.sleep(0)
        for task in list(watch.tasks):
            task.cancel()
        await after_limit.settle(context)
        cancelled.cancel()
        assert len(context.lines) == 1

    asyncio.run(main())


async def _wait(task: asyncio.Future[Any]) -> None:
    await task


def test_a_poller_hastens_only_what_it_measures_and_never_into_a_wait() -> None:
    state = OwnerState(next_at=900.0)
    assert state.hasten(10.0)
    assert state.next_at == 10.0
    state.limited_until = 400.0
    assert not state.hasten(399.0)
    assert state.hasten(400.0)
    state.refused_version = 3  # a refused token holds no read back
    assert state.hasten(500.0)
    context = bare()
    own = SubscriptionPoller(context=context, url="")
    shared = FurtherPoller(context=context, url="")
    assert not own.hasten(ALICE, 1.0)
    assert not shared.hasten(RECORD, 1.0)
    assert (own.settled(ALICE), shared.settled(RECORD)) == (float("-inf"),) * 2
    own.owners[ALICE] = OwnerState(next_at=900.0, settled_at=5.0, record_id=NEXT)
    assert (own.owner_of(NEXT), own.owner_of(RECORD)) == (ALICE, None)
    shared.records[RECORD] = OwnerState(next_at=900.0, settled_at=6.0)
    assert own.hasten(ALICE, 1.0)
    assert shared.hasten(RECORD, 1.0)
    assert (own.owners[ALICE].next_at, shared.records[RECORD].next_at) == (1.0, 1.0)
    assert (own.settled(ALICE), shared.settled(RECORD)) == (5.0, 6.0)


def test_the_round_names_the_pollers_of_the_daemon() -> None:
    context = bare()
    made = tasks.Round(context, SubscriptionPoller(context=context, url=""), lambda: 1.0)
    assert made.further() is None
    shared = FurtherPoller(context=context, url="")
    setattr(context, tasks.FURTHER, shared)
    assert made.further() is shared
    # a record of the second program is read by its own poller, any other further record by the first program's
    program = made.program()
    program.records[RECORD] = program_quota.RecordState(owner="o")
    assert after_limit.poller_of(made, limits.operator_key(f"sub-{RECORD}")) == (program, RECORD)
    assert after_limit.poller_of(made, limits.operator_key("sub-another")) == (shared, "another")
    made.subscriptions.owners["o"] = OwnerState(record_id=NEXT)
    assert after_limit.poller_of(made, limits.operator_key(f"sub-{NEXT}")) == (made.subscriptions, "o")
    assert after_limit.poller_of(made, TOKEN_FILE) == (None, "seat")


def test_a_round_says_that_it_began_once_the_round_before_it_ended(monkeypatch: pytest.MonkeyPatch) -> None:
    """`Round.run(begun)`: a login during a round is not covered by it (`quota.after_login`)."""
    seen: list[str] = []

    async def ticked(*_args: Any) -> None:
        seen.append("tick")

    async def main() -> None:
        context = bare()
        made = tasks.Round(context, SubscriptionPoller(context=context, url=""), lambda: 1.0)
        async with made.lock:
            waiting = asyncio.create_task(made.run(lambda: seen.append("begun")))
            await asyncio.sleep(0)
            assert seen == []
        await waiting
        await made.run()
        assert seen == ["begun", "tick", "tick"]

    monkeypatch.setattr(tasks, "tick", ticked)
    asyncio.run(main())
