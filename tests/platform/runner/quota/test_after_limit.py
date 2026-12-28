"""U-RUN-quota (KOR-50, ADR-081 section 2; KONZEPT E-73, ADR-818 sections 6 and 10): after a `429` of the provider
on a subscription access this device reads the quota of that access at once and reports it with the items of the
quota polls - measurement only. It marks nothing, moves no session and touches no order; the read keeps its limits
(one per access per minute, the wait the usage endpoint demands after its own `429`, no read of a refused token) and
an unanswered one is asked for again until the endpoint answered or 900 s passed.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.model import access, limits, operator
from agent_runner.quota import after_limit, program_quota, tasks
from agent_runner.quota import operator as operator_quota
from agent_runner.quota.further import FurtherPoller
from agent_runner.quota.subscription import OwnerState, SubscriptionPoller
from agent_runner.sync.outbox import open_item

from ..model.fallback_kit import T0, FKit, fallback_kit, listed, on_file, order, state, usage_document
from ..model.kit import ALICE, TOKEN, model_env
from ..model.test_operator import pool_dir, token
from ..model.test_orders import own_record, started
from ..quota.double import USAGE_PATH, Answer

Body = Callable[[FKit], Awaitable[None]]
RECORD = "01930060-0000-7000-8000-000000000060"
KEY_A = limits.operator_key("a")


def run(dsn: str, tmp_path: Path, body: Body) -> None:
    async def main() -> None:
        async with model_env(dsn) as env, fallback_kit(env, pool_dir(tmp_path)) as found:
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


def reads(found: FKit, secret: str) -> int:
    wanted = f"Bearer {secret}"
    return sum(
        1 for path, headers in found.quotas.requests if path == USAGE_PATH and headers.get("authorization") == wanted
    )


async def limited(found: FKit, sid: str, status: int = 429) -> None:
    """The gateway's record of one request the provider answered with `status`, through the real journal."""
    found.emit(status, sid)
    await found.consume()
    await after_limit.settle(found.context)


def test_a_429_on_a_token_file_reads_its_quota_at_once_and_marks_nothing(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        context = found.context
        made = rounds(found)
        sid = await started(found, 1, on_file("a"))
        await made.run()  # the regular round: every file once
        assert (reads(found, token(1)), reads(found, token(2))) == (1, 1)
        found.quotas.documents[token(1)] = usage_document(five=100.0)
        found.wall.now = T0 + 120
        await limited(found, sid)
        # only the limited access was read again, and its windows went out with the existing snapshot item
        assert (reads(found, token(1)), reads(found, token(2))) == (2, 1)
        sent = await items(found, "operator_quota")
        [entry] = [entry for entry in sent[-1]["subscriptions"] if entry["name"] == "a"]
        assert max(window["used_percent"] for window in entry["windows"]) == 100
        assert (entry["limited_at"], entry["until"]) == (None, None)
        assert f"runner.quota read_after_limit key={KEY_A}" in found.log()
        # measurement only: no mark, no move, the session stays where the hub ordered it
        assert await found.limits() == 0
        assert found.pool.state("a") == operator.USABLE
        assert await found.pause_row(sid) is None
        assert await operator.bound(context, sid) == "a"
        assert (await found.stored(sid)).model_access == "subscription"
        # at most one read per access per minute
        await limited(found, sid)
        assert reads(found, token(1)) == 2
        found.wall.now += after_limit.CHECK_S
        await limited(found, sid)
        assert reads(found, token(1)) == 3
        # the endpoint answered: nothing is left to repeat, and a successful request ends it as well
        watch = after_limit.watch_for(context)
        assert list(watch.pending) == [KEY_A]
        found.wall.now += after_limit.CHECK_S
        await made.run()
        assert watch.pending == {}
        assert reads(found, token(1)) == 3
        assert token(1) not in found.log()

    run(store_dsn, tmp_path, body)


def test_the_read_waits_as_the_usage_endpoint_demands_and_is_repeated_until_answered(
    store_dsn: str, tmp_path: Path
) -> None:
    async def body(found: FKit) -> None:
        made = rounds(found)
        sid = await started(found, 1, on_file("a"))
        await made.run()
        watch = after_limit.watch_for(found.context)
        # the usage endpoint answers its own `429`: no read before `max(Retry-After, 300 s)`
        found.quotas.documents[token(1)] = Answer(429, b"{}", {"retry-after": "400"})
        found.wall.now = start = T0 + 100
        await limited(found, sid)
        assert reads(found, token(1)) == 2
        assert watch.pending == {KEY_A: start}
        found.quotas.documents[token(1)] = Answer(500, b"{}")
        found.wall.now = start + 399
        await limited(found, sid)  # a further `429` of the provider reads nothing while the wait holds
        await made.run()
        assert reads(found, token(1)) == 2
        # the wait is over: the next round reads again; no answer - asked again a minute later
        found.wall.now = start + 400
        await made.run()
        assert reads(found, token(1)) == 3
        found.wall.now = start + 430
        await made.run()
        assert reads(found, token(1)) == 3
        found.wall.now = start + 460
        await made.run()
        assert reads(found, token(1)) == 4
        # a successful request of the session ends the repeats
        await limited(found, sid, 200)
        assert watch.pending == {}
        found.wall.now = start + 600
        await made.run()
        assert reads(found, token(1)) == 4
        # 900 s after the first `429` an unanswered read is given up; the regular poll goes on
        found.wall.now = begin = start + 700
        await limited(found, sid)
        assert reads(found, token(1)) == 5
        assert watch.pending == {KEY_A: begin}
        found.wall.now = begin + after_limit.REPEAT_S
        await made.run()
        assert watch.pending == {}
        assert await found.limits() == 0

    run(store_dsn, tmp_path, body)


def test_a_429_on_the_own_subscription_is_read_by_the_device_that_polls_the_owner(
    store_dsn: str, tmp_path: Path
) -> None:
    async def body(found: FKit) -> None:
        made = rounds(found)
        sid = await started(found, 1, order(1, "subscription", "own"))
        key = limits.own_key(ALICE)
        # this device does not poll the owner: its `quota` item would be refused, so nothing is read here
        await made.run()
        await limited(found, sid)
        assert reads(found, TOKEN) == 0
        assert f"{key}/{await own_record(found)}" in after_limit.watch_for(found.context).pending
        # the hub names this device for the owner
        found.set_desired({**state(listed(1, order(1, "subscription", "own"))), "quota_poll_owners": [ALICE]})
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
        # the usage endpoint refuses the token: the record is not read again, whatever the provider answers
        found.quotas.documents.pop(TOKEN)
        found.wall.now = T0 + 300
        await limited(found, sid)
        assert reads(found, TOKEN) == 3
        found.wall.now = T0 + 400
        await limited(found, sid)
        assert reads(found, TOKEN) == 3
        assert TOKEN not in found.log()

    run(store_dsn, tmp_path, body)


class Fake:
    """A poller that takes every access named in `known`."""

    def __init__(self, *known: str, settled: float = float("-inf")) -> None:
        self.known = self.records = set(known)
        self.asked: list[tuple[str, float]] = []
        self.at = settled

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
        operator=lambda: pollers.get("files"),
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
        own, shared, files = Fake(ALICE), Fake(RECORD), Fake("a")
        made = fake_round(context, own=own, further=shared, files=files)
        env = SimpleNamespace(context=context)
        for key in (limits.own_key(ALICE), limits.operator_key("sub-" + RECORD), KEY_A):
            after_limit.observe(env, 429, key)
        await after_limit.settle(context)
        assert (own.asked, shared.asked, files.asked) == ([(ALICE, 1000.0)], [(RECORD, 1000.0)], [("a", 1000.0)])
        assert made.ran == [1000.0, 1000.0, 1000.0]
        # an own subscription this device measures by its ID is read by it, any other by its owner
        after_limit.observe(env, 429, limits.own_key(ALICE), RECORD)
        after_limit.observe(env, 429, limits.own_key(ALICE), "another")
        await after_limit.settle(context)
        assert (own.asked[1:], shared.asked[1:]) == ([(ALICE, 1000.0)], [(RECORD, 1000.0)])
        assert set(after_limit.watch_for(context).pending) == {
            limits.own_key(ALICE),
            f"{limits.own_key(ALICE)}/{RECORD}",
            f"{limits.own_key(ALICE)}/another",
            limits.operator_key("sub-" + RECORD),
            KEY_A,
        }
        after_limit.observe(env, 200, limits.own_key(ALICE), RECORD)  # a success ends the repeats of its record alone
        assert f"{limits.own_key(ALICE)}/{RECORD}" not in after_limit.watch_for(context).pending
        assert f"{limits.own_key(ALICE)}/another" in after_limit.watch_for(context).pending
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
        assert len(made.ran) == 5
        # a poller that does not exist yet, or does not measure the access: no round
        other = bare()
        fake_round(other, own=Fake())
        await after_limit.measure(other, KEY_A)
        await after_limit.measure(other, limits.own_key(ALICE))
        assert other.lines == []
        # without the task `quota` nothing measures here
        idle = bare()
        await after_limit.measure(idle, KEY_A)
        assert after_limit.watch_for(idle).pending == {}
        after_limit.recheck(idle, 5.0)

    asyncio.run(main())


def test_a_429_is_read_for_the_record_the_sessions_login_was_opened_from(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stamp of a session's access names the record its login was opened from; a token file and a session no
    provisioning is known of name none."""
    seen: list[tuple[object, ...]] = []
    monkeypatch.setattr(after_limit, "observe", lambda _env, *fact: seen.append(fact))

    async def body(found: FKit) -> None:
        sid = await started(found, 1, on_file("a"))
        await limited(found, sid)
        stamps = access.provisions(found.context).stamps
        stamps[sid] = dataclasses.replace(stamps[sid], record=RECORD)
        await limited(found, sid)
        del stamps[sid]
        await limited(found, sid)
        assert seen == [(429, KEY_A, None), (429, KEY_A, RECORD), (429, KEY_A, None)]

    run(store_dsn, tmp_path, body)


@pytest.mark.parametrize(
    "access_of", [(limits.own_key(ALICE), RECORD), (limits.operator_key("sub-" + RECORD),)], ids=["own", "shared"]
)
def test_a_429_of_the_second_program_is_read_by_its_own_poller(access_of: tuple[str, ...]) -> None:
    async def main() -> None:
        context = bare()
        own, shared, program = Fake(ALICE), Fake(), Fake(RECORD)
        made = fake_round(context, own=own, further=shared, program=program)
        after_limit.observe(SimpleNamespace(context=context), 429, *access_of)
        await after_limit.settle(context)
        assert (own.asked, shared.asked, program.asked) == ([], [], [(RECORD, 1000.0)])
        assert made.ran == [1000.0]

    asyncio.run(main())


def test_an_answered_read_is_not_repeated_and_a_failing_one_is_logged() -> None:
    async def main() -> None:
        context = bare()
        files = Fake("a", settled=1000.0)
        fake_round(context, files=files)
        watch = after_limit.watch_for(context)
        watch.pending[KEY_A] = 990.0
        after_limit.recheck(context, 1100.0)  # answered at 1000, after the `429` of 990
        assert (watch.pending, files.asked) == ({}, [])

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
    files = operator_quota.OperatorPoller(context=context)
    assert not own.hasten(ALICE, 1.0)
    assert not shared.hasten(RECORD, 1.0)
    assert not files.hasten("a", 1.0)
    assert (own.settled(ALICE), shared.settled(RECORD), files.settled("a")) == (float("-inf"),) * 3
    own.owners[ALICE] = OwnerState(next_at=900.0, settled_at=5.0)
    shared.records[RECORD] = OwnerState(next_at=900.0, settled_at=6.0)
    files.next_at["a"] = (900.0, (1, 2, 3, 4))
    files.answered["a"] = 7.0
    files.waits["a"] = 300.0
    assert own.hasten(ALICE, 1.0)
    assert shared.hasten(RECORD, 1.0)
    assert not files.hasten("a", 299.0)
    assert files.hasten("a", 300.0)
    assert (own.owners[ALICE].next_at, shared.records[RECORD].next_at, files.next_at) == (1.0, 1.0, {})
    assert (own.settled(ALICE), shared.settled(RECORD), files.settled("a")) == (5.0, 6.0, 7.0)


def test_the_round_names_the_pollers_of_the_daemon() -> None:
    context = bare()
    made = tasks.Round(context, SubscriptionPoller(context=context, url=""), lambda: 1.0)
    assert (made.further(), made.operator()) == (None, None)
    shared = FurtherPoller(context=context, url="")
    files = operator_quota.OperatorPoller(context=context)
    setattr(context, tasks.FURTHER, shared)
    setattr(context, tasks.OPERATOR, files)
    assert (made.further(), made.operator()) == (shared, files)
    # a record of the second program is read by its own poller, any other further record by the first program's
    program = made.program()
    program.records[RECORD] = program_quota.RecordState(owner="o")
    assert after_limit.poller_of(made, limits.operator_key(f"sub-{RECORD}")) == (program, RECORD)
    assert after_limit.poller_of(made, limits.operator_key("sub-another")) == (shared, "another")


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
