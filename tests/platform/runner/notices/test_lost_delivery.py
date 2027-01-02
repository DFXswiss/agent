"""A notice whose session took the prompt but whose `delivered` was lost still reaches the hub (ADR-1417 section 5).

The hub lists a job only while its session has ended its turn, so the listing ends with the hand-over, and a lost report
was forgotten with it. At each later turn end the job was handed again, the guest refused the prompt it had accepted
(`state_conflict`), and the device reported `held`, while the undelivered job held the task's other pull requests
(`agent_hub.coordinator.store._one_job`).

Every case runs `delivery.run_once` with the real hand-over on the runner's store; only the guest, the session's VM and
the hub are stood in for.
"""

from __future__ import annotations

import asyncio
import io
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest
from psycopg import AsyncConnection, OperationalError
from psycopg_pool import AsyncConnectionPool

from agent_runner.credentials import acting
from agent_runner.credentials import session_state as credentials_state
from agent_runner.github import events
from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.notices import delivery, session_state, tasks
from agent_runner.sessions import records
from agent_runner.sessions.consume import VmJournal
from agent_runner.subagents import guest_features
from agent_runner.sync.http import HubRefusal, HubTransportError
from tests.platform.runner.modes.support import MAIN
from tests.platform.runner.modes.test_drivers import Env, _run
from tests.platform.runner.notices.test_early_stop_hand_over import (
    KEY,
    LINE,
    PROMPT,
    TEXT,
    VM,
    Locking,
    _accepted,
    _context,
    _idle,
    hub,
    rig,
)

__all__ = ["hub", "rig"]  # the fixtures of the early stop's hand-over
JOB = {"id": KEY, "kind": "coordinator", "session_id": MAIN, "prompt_id": PROMPT, "text": TEXT, "line": LINE}
LOST = (HubRefusal(503, "unavailable"), HubTransportError("unreachable"))
KINDS = ("coordinator", "pull", "supervision", "monitor")
TAKEN = {"state": "delivered"}
LATE = str(UUID(int=UUID(KEY).int ^ 1))
"""An older item that reached the hub after the prompt was handed."""
OTHER_SESSION = str(UUID(int=UUID(MAIN).int ^ 1))
THIRD, NEWEST = (str(UUID(int=UUID(KEY).int ^ item)) for item in (2, 4))  # 3 would be `PROMPT`


def _listed(kind: str) -> list[Any]:
    return [{**JOB, "kind": kind, "covers": [KEY]}]


def _jobs(*jobs: str, prompt: str = PROMPT) -> list[Any]:
    """The listing of one prompt with these jobs of the coordinator, named after the first one; its text names them, as
    the hub's does (`agent_hub.coordinator.texts`)."""
    return [{**JOB, "id": jobs[0], "prompt_id": prompt, "covers": list(jobs), "text": " ".join((TEXT, *jobs))}]


def _reported(found: Any) -> list[tuple[str, list[str]]]:
    return [(body["outcome"], body["covers"]) for body in found.reports]


def _outcomes(found: Any) -> list[str]:
    return [body["outcome"] for body in found.reports]


class Once(Env):
    """The guest takes a prompt once and never replaces its text: a registration with another text is `409
    id_conflict`, one of a prompt its session accepted `409 state_conflict`, in this order
    (`agent_guest.prompts.PromptRegistry.register`). `answers` False: it takes the registration, and its answer is
    lost; with `failure` the registration never reaches it."""

    def __init__(self, pool: AsyncConnectionPool[Any], *, answers: bool = True) -> None:
        super().__init__(pool)
        self.answers = answers
        self.refused = 0
        self.held: dict[str, str] = {}
        self.attempts: list[str | None] = []
        """The attempt each registration named (`guest_features.JOBS_ATTEMPT`)."""

    async def client(self, row: Any) -> Any:
        guest = await super().client(row)
        take = guest.register_prompt

        async def register_prompt(
            session_id: str, prompt_id: str, text: str, line: str | None = None, *, attempt: str | None = None
        ) -> None:
            self.attempts.append(attempt)
            async with self.pool.connection() as conn:
                cursor = await conn.execute(
                    "SELECT accepted_at FROM runner.platform_prompt WHERE prompt_id = %s", (prompt_id,)
                )
                stored = await cursor.fetchone()
            other = self.failure is None and self.held.get(prompt_id, text) != text
            if other or (stored is not None and stored[0] is not None):
                self.refused += 1
                raise GuestRefused("prompts", 409, "id_conflict" if other else "state_conflict")
            await take(session_id, prompt_id, text, line)
            self.held[prompt_id] = text
            if not self.answers:
                raise GuestUnreachable("prompts")

        guest.register_prompt = register_prompt
        return guest


async def _ended(pool: AsyncConnectionPool[Any]) -> None:
    """The session took the prompt, did it and ended its turn."""
    await _accepted(pool, PROMPT)
    async with pool.connection() as conn:
        await records.update(conn, MAIN, state="idle")


@pytest.mark.parametrize("lost", LOST, ids=["busy", "unreachable"])
def test_a_lost_delivery_of_a_job_is_reported_while_its_session_works(
    store_dsn: str, rig: Any, hub: Any, lost: Exception
) -> None:
    """The report fails and the hub stops listing the job, as its session works: the next fetch reports it again."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        found = hub([_listed("coordinator"), [], []], [lost, TAKEN])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        await _accepted(pool, PROMPT)
        assert await delivery.run_once(ctx) == 0
        assert _outcomes(found) == ["delivered", "delivered"]
        assert await delivery.run_once(ctx) == 0  # the hub took it: nothing more
        assert (_outcomes(found), len(env.prompts)) == (["delivered", "delivered"], 1)

    _run(store_dsn, body)


def _order(*covers: str) -> list[Any]:
    """The listing of one notice of an open pull request: its order `KEY` and the marks of the rows its text names."""
    return [{**JOB, "kind": "pull", "covers": [KEY, *covers]}]


async def _open(pool: AsyncConnectionPool[Any]) -> str | None:
    """The notice whose `delivered` the runner's store still owes the hub."""
    async with pool.connection() as conn:
        query = "SELECT notice_unreported::text FROM runner.platform_prompt WHERE prompt_id = %s"
        row = await (await conn.execute(query, (PROMPT,))).fetchone()
    assert row is not None
    return None if row[0] is None else str(row[0])


@pytest.mark.parametrize("restarted", [False, True], ids=["same daemon", "restarted"])
@pytest.mark.parametrize("answers", [True, False], ids=["registered", "lost answer"])
@pytest.mark.parametrize("taken", [TAKEN, HubRefusal(404, "not_found")], ids=["taken", "gone"])
def test_the_delivery_of_an_order_the_hub_took_back_is_reported_until_the_hub_took_it(
    store_dsn: str, rig: Any, hub: Any, *, taken: Any, answers: bool, restarted: bool
) -> None:
    """The first report does not reach the hub, or the guest's answer did not reach the runner. Meanwhile the guard
    took the order back, so the hub never lists it again: its own ID and `covers` are reported once the session took the
    prompt, also by a daemon that remembers nothing, and nothing is handed a second time."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool, answers=answers)
        rig(Locking(env))
        first = HubTransportError("unreachable") if answers else {"state": "open"}
        found = hub([_order(LATE), [], [], []], [first, HubRefusal(503, "unavailable"), taken])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        await _accepted(pool, PROMPT)
        for still_open in (KEY, KEY, None):
            assert await _open(pool) == still_open
            assert await delivery.run_once(_context() if restarted else ctx) == 0
        outcomes = ["delivered" if answers else "held", "delivered", "delivered"]
        assert _reported(found) == [(outcome, [KEY, LATE]) for outcome in outcomes]
        assert {body["kind"] for body in found.reports} == {"pull"}
        assert (len(env.prompts), env.refused) == (1, 0)

    _run(store_dsn, body)


def test_an_order_its_session_has_not_taken_yet_is_reported_after_a_restart_only_with_the_acceptance(
    store_dsn: str, rig: Any, hub: Any
) -> None:
    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        found = hub([_order(), [], []], [HubRefusal(503, "unavailable"), TAKEN])
        await _idle(pool)
        assert await delivery.run_once(_context()) == 1
        restarted = _context()
        assert await delivery.run_once(restarted) == 0
        assert len(found.reports) == 1
        await _accepted(pool, PROMPT)
        assert await delivery.run_once(restarted) == 0
        assert _reported(found) == [("delivered", [KEY])] * 2

    _run(store_dsn, body)


def test_an_order_listed_again_is_reported_with_the_rows_its_session_got(store_dsn: str, rig: Any, hub: Any) -> None:
    """A row refused after the hand-over stands in `covers` by now, and one of the handed text does no more."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        found = hub([_order(LATE), _order(THIRD)], [HubRefusal(503, "unavailable"), TAKEN])
        await _idle(pool)
        assert await delivery.run_once(_context()) == 1
        await _ended(pool)
        assert await delivery.run_once(_context()) == 1
        assert _reported(found) == [("delivered", [KEY, LATE])] * 2
        assert (len(env.prompts), env.refused, await _open(pool)) == (1, 0, None)

    _run(store_dsn, body)


def test_no_number_of_refusals_gives_an_open_report_of_the_store_up(store_dsn: str, rig: Any, hub: Any) -> None:
    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        tries = delivery.UNREPORTED_TRIES + 2
        found = hub([_order(), *[[]] * (tries + 1)], [HubRefusal(503, "unavailable")] * (tries + 1) + [TAKEN])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        await _accepted(pool, PROMPT)
        for _fetch in range(tries + 1):
            assert await _open(pool) == KEY
            assert await delivery.run_once(ctx) == 0
        assert (len(found.reports), await _open(pool)) == (tries + 2, None)

    _run(store_dsn, body)


def test_a_store_that_cannot_be_read_ends_only_the_reports_it_keeps(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The daemon still reports what it remembers itself."""

    async def broken(_context: Any) -> list[delivery.Notice]:
        raise RuntimeError("store gone")

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        found = hub([_order(), []], [HubRefusal(503, "unavailable"), TAKEN])
        await _idle(pool)
        ctx = SimpleNamespace(log=io.StringIO())
        monkeypatch.setattr(delivery, "unreported", broken)
        assert await delivery.run_once(ctx) == 1
        assert await delivery.run_once(ctx) == 0
        assert _outcomes(found) == ["delivered", "delivered"]
        assert ctx.log.getvalue().count("unreported_failed error=RuntimeError") == 2

    _run(store_dsn, body)


def test_the_open_reports_are_read_by_their_index_page_by_page(store_dsn: str, rig: Any) -> None:
    """Many accepted prompts without an open report: the planner as it is reads only the open ones, and each page
    follows the one before."""
    page = delivery.BOUND_LIMIT
    insert = (
        "INSERT INTO runner.platform_prompt (prompt_id, session_id, cause, accepted_at, notice_unreported)"
        " SELECT gen_random_uuid(), %s, 'mode', now(), CASE WHEN item <= %s THEN gen_random_uuid() END"
        " FROM generate_series(1, 20000) item"
    )

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        rig(Locking(Once(pool)))
        async with pool.connection() as conn:
            await conn.execute(insert, (MAIN, page + 1))
            await conn.execute("ANALYZE runner.platform_prompt")
            values = (*delivery._FIRST, page)
            plan = str(await (await conn.execute("EXPLAIN (ANALYZE) " + delivery._UNREPORTED, values)).fetchall())
        assert "platform_prompt_unreported" in plan
        assert "Seq Scan" not in plan
        assert "Rows Removed" not in plan
        ctx = _context()
        pages = [await delivery.unreported(ctx) for _ in range(3)]
        assert [len(found) for found in pages] == [page, 1, page]
        assert len({notice.id for found in pages[:2] for notice in found}) == page + 1
        assert all(notice.covers == (notice.id,) for notice in pages[0])

    _run(store_dsn, body)


def test_a_job_already_handed_is_not_handed_again_by_the_listing_that_retries_its_report(
    store_dsn: str, rig: Any, hub: Any
) -> None:
    """The hub never learned of the first prompt and lists its two jobs as two prompts: the report of the first one is
    taken in that round, but the second one of the same listing still holds a job the session got."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        first = {**JOB, "covers": [KEY, LATE]}
        split = [{**JOB, "covers": [KEY]}, {**JOB, "id": LATE, "prompt_id": LATE, "covers": [LATE]}]
        found = hub([[first], split, []], [HubRefusal(503, "unavailable"), TAKEN])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        await _ended(pool)
        assert await delivery.run_once(ctx) == 2
        assert await delivery.run_once(ctx) == 0
        assert [(body["outcome"], body["covers"]) for body in found.reports] == [("delivered", [KEY, LATE])] * 2
        assert (len(env.prompts), env.refused) == (1, 0)

    _run(store_dsn, body)


@pytest.mark.parametrize("kind", KINDS)
def test_a_notice_its_session_took_is_reported_delivered_when_the_hub_lists_it_again(
    store_dsn: str, rig: Any, hub: Any, kind: str
) -> None:
    """The report is lost and the daemon restarts; the session did the job and ended its turn, so the hub lists it
    again: the device hands nothing and reports `delivered`, never `held`."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        found = hub([_listed(kind), _listed(kind)], [HubRefusal(503, "unavailable"), TAKEN])
        await _idle(pool)
        assert await delivery.run_once(_context()) == 1
        await _ended(pool)
        assert await delivery.run_once(_context()) == 1  # a daemon after its restart: nothing in its memory
        assert _outcomes(found) == ["delivered", "delivered"]
        assert (len(env.prompts), env.refused) == (1, 0)

    _run(store_dsn, body)


@pytest.mark.parametrize("restarted", [True, False], ids=["restarted", "same daemon"])
@pytest.mark.parametrize("kind", ["note", "monitor"])
def test_an_item_that_arrived_after_the_hand_over_is_never_reported_delivered(
    store_dsn: str, rig: Any, hub: Any, kind: str, restarted: bool
) -> None:
    """The ID and the prompt ID are those of the newest item, so an older one that arrives late joins `covers` under the
    same prompt: the session never got it, and the hub must list it again."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        grown = [{**JOB, "kind": kind, "covers": [KEY, LATE]}]
        found = hub([_listed(kind), grown], [HubRefusal(503, "unavailable"), TAKEN])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        await _ended(pool)
        assert await delivery.run_once(_context() if restarted else ctx) == 1
        assert [(body["outcome"], body["covers"]) for body in found.reports] == [("delivered", [KEY])] * 2
        assert (len(env.prompts), env.refused) == (1, 0)

    _run(store_dsn, body)


def test_after_a_restart_every_job_of_a_prompt_is_reported_and_a_later_one_is_handed(
    store_dsn: str, rig: Any, hub: Any
) -> None:
    """#4699: one prompt held three jobs, its report was lost and the daemon restarted: all three are reported, not the
    oldest alone, so none is handed a second time. A job that came later was in no prompt and is still handed."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        listings = [_jobs(KEY, LATE, THIRD), _jobs(KEY, LATE, THIRD, NEWEST), _jobs(NEWEST, prompt=NEWEST)]
        found = hub(listings, [HubRefusal(503, "unavailable"), TAKEN, TAKEN])
        await _idle(pool)
        assert await delivery.run_once(_context()) == 1
        await _ended(pool)
        restarted = _context()
        assert await delivery.run_once(restarted) == 1
        assert (len(env.prompts), env.refused) == (1, 0)
        assert await delivery.run_once(restarted) == 1
        assert _reported(found) == [("delivered", [KEY, LATE, THIRD])] * 2 + [("delivered", [NEWEST])]
        assert (len(env.prompts), env.refused) == (2, 0)

    _run(store_dsn, body)


def test_a_job_is_found_in_its_prompt_when_the_oldest_job_of_that_prompt_ended(
    store_dsn: str, rig: Any, hub: Any
) -> None:
    """#4699: the hub names a prompt after its oldest job. That job ended before the report, so the hub lists the others
    under another ID and beside a newer one: what the session got is reported, and nothing is handed twice."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        later = _jobs(NEWEST, THIRD, LATE, prompt=NEWEST)
        found = hub([_jobs(KEY, LATE, THIRD), later], [HubRefusal(503, "unavailable"), TAKEN])
        await _idle(pool)
        assert await delivery.run_once(_context()) == 1
        await _ended(pool)
        assert await delivery.run_once(_context()) == 1
        assert _reported(found)[1] == ("delivered", [THIRD, LATE])
        assert (found.reports[1]["session_id"], len(env.prompts), env.refused) == (MAIN, 1, 0)

    _run(store_dsn, body)


def test_a_job_the_guest_may_never_have_got_is_handed_again(store_dsn: str, rig: Any, hub: Any) -> None:
    """#4699: the answer of the first registration was lost, and the guest refused the second one, whose prompt held
    one job more (`id_conflict`): the session took the first, so the further job is not reported."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool, answers=False)
        rig(Locking(env))
        found = hub([_jobs(KEY), _jobs(KEY, LATE), _jobs(KEY, LATE)], [{"state": "open"}, {"state": "open"}, TAKEN])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        assert await delivery.run_once(ctx) == 1
        await _ended(pool)
        assert await delivery.run_once(_context()) == 1
        assert (_reported(found)[-1], env.refused) == (("delivered", [KEY]), 1)

    _run(store_dsn, body)


UNSENT = GuestUnreachable("prompts")
INACTIVE = GuestRefused("prompts", 409, "state_conflict")
UNKNOWN = GuestRefused("prompts", 404, "not_found")
"""What becomes of a registration: lost on the way there, or refused by a session that is not active or not known."""


@pytest.mark.parametrize(
    ("tries", "kept"),
    [
        # the answer to the first registration was lost, and the guest answers the second one
        ([("lost", (KEY, LATE)), (None, (KEY,))], [KEY, LATE]),  # `id_conflict`: it still holds the first text
        ([("lost", (KEY,)), (None, (KEY, LATE))], [KEY]),
        ([(UNSENT, (KEY, LATE)), (None, (KEY,))], [KEY]),  # `2xx`: the first one never reached it
        ([(UNSENT, (KEY,)), (None, (KEY, LATE))], [KEY, LATE]),
        # nothing tells which text it holds: only what both lists name
        ([("lost", (KEY, LATE)), (UNSENT, (KEY,))], [KEY]),
        ([("lost", (KEY,)), (UNSENT, (KEY, LATE))], [KEY]),
        ([("lost", (KEY, LATE)), (INACTIVE, (KEY,))], [KEY]),
        # refused at the first try: the prompt holds nothing
        ([(UNKNOWN, (KEY, LATE))], []),
        ([(INACTIVE, (KEY, LATE))], []),
    ],
)
def test_the_guest_s_answer_tells_which_jobs_its_prompt_holds(
    store_dsn: str, rig: Any, tries: list[tuple[Any, tuple[str, ...]]], kept: list[str]
) -> None:
    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        await _idle(pool)
        for fate, jobs in tries:
            env.answers, env.failure = fate != "lost", fate if isinstance(fate, Exception) else None
            notice = delivery.notice_of(_jobs(*jobs)[0])
            assert notice is not None
            await delivery.hand(_context(), notice)
        async with pool.connection() as conn:
            query = "SELECT notice_covers::text[] FROM runner.platform_prompt WHERE prompt_id = %s"
            assert await (await conn.execute(query, (PROMPT,))).fetchone() == (kept,)

    _run(store_dsn, body)


@pytest.mark.parametrize(
    ("first", "second", "kept"),
    [
        ("lost", None, [KEY, LATE]),  # `id_conflict`: the guest still holds the first text
        ("lost", UNSENT, [KEY]),  # nothing tells which text it holds: only what both name
        ("lost", INACTIVE, [KEY]),
        (UNSENT, None, [KEY, THIRD]),  # `2xx`: the first text never reached it
        (UNKNOWN, "lost", [KEY, THIRD]),  # the guest refused the first text, so it holds nothing of it
    ],
    ids=["id_conflict", "both unknown", "state_conflict", "second taken", "first refused"],
)
def test_a_notice_of_an_open_pull_request_reports_only_the_marks_its_session_surely_got(  # noqa: PLR0917 - the cases
    store_dsn: str, rig: Any, hub: Any, first: Any, second: Any, kept: list[str]
) -> None:
    """The order is listed again before its session took it, and its text names another refused row by now. The report
    from the runner's store names the rows by what the guest answered, also after a restart of the daemon."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        found = hub([[]], [TAKEN])
        await _idle(pool)
        for fate, mark in ((first, LATE), (second, THIRD)):
            env.answers, env.failure = fate != "lost", fate if isinstance(fate, Exception) else None
            notice = delivery.notice_of({**_order(mark)[0], "text": f"{TEXT} {mark}"})
            assert notice is not None
            await delivery.hand(_context(), notice)
        await _accepted(pool, PROMPT)
        assert await _open(pool) == KEY
        assert await delivery.run_once(_context()) == 0
        assert _reported(found) == [("delivered", kept)]
        assert (found.reports[0]["kind"], await _open(pool)) == ("pull", None)

    _run(store_dsn, body)


@pytest.mark.parametrize("answer", [None, INACTIVE, UNSENT], ids=["id_conflict", "state_conflict", "lost"])
def test_a_job_added_after_an_update_is_not_reported_with_the_prompt_of_the_older_runner(
    store_dsn: str, rig: Any, hub: Any, answer: Exception | None
) -> None:
    """An older runner registered a prompt with one job and kept no list; the runner was updated before the acceptance
    was stored. The new one registers it again with a job more, and the guest does not take that text: whatever it
    answers, the acceptance delivers the first job alone, and the further one is handed."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool, answers=False)
        rig(Locking(env))
        both, opened = _jobs(KEY, LATE), {"state": "open"}
        found = hub([_jobs(KEY), both, both, _jobs(LATE, prompt=LATE)], [opened, opened, TAKEN, TAKEN])
        await _idle(pool)
        assert await delivery.run_once(_context()) == 1
        async with pool.connection() as conn:
            await conn.execute("UPDATE runner.platform_prompt SET notice_covers = NULL")
        updated = _context()
        env.answers, env.failure = True, answer
        assert await delivery.run_once(updated) == 1
        env.failure = None
        await _ended(pool)
        assert await delivery.run_once(updated) == 1
        assert await delivery.run_once(updated) == 1
        assert _reported(found)[2:] == [("delivered", [KEY]), ("delivered", [LATE])]
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT, LATE]

    _run(store_dsn, body)


@pytest.mark.parametrize(("holds_jobs", "kept"), [(True, [KEY, LATE]), (False, [KEY])], ids=["this", "older"])
def test_a_prompt_stored_and_never_sent_keeps_its_first_list_whole(
    store_dsn: str, rig: Any, holds_jobs: bool, kept: list[str]
) -> None:
    """The prompt was stored and its registration did not go out, as no VM ran. This runner knows that nothing was
    sent, so a lost answer to the first registration loses no job of it; of an older runner's prompt nothing is
    known."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool, answers=False)
        rig(Locking(env))
        await _idle(pool)
        async with pool.connection() as conn:
            await acting.continuation(
                conn, session_id=MAIN, prompt_id=PROMPT, actor_id=None, cause="mode", holds_jobs=holds_jobs
            )
        notice = delivery.notice_of(_jobs(KEY, LATE)[0])
        assert notice is not None
        assert await delivery.hand(_context(), notice) == delivery.HELD
        async with pool.connection() as conn:
            query = "SELECT notice_covers::text[] FROM runner.platform_prompt WHERE prompt_id = %s"
            assert await (await conn.execute(query, (PROMPT,))).fetchone() == (kept,)

    _run(store_dsn, body)


async def _took(pool: AsyncConnectionPool[Any], job: str) -> None:
    """The session accepted this job before, under a prompt of its own; its report never reached the hub."""
    async with pool.connection() as conn, conn.transaction():
        await acting.continuation(conn, session_id=MAIN, prompt_id=job, actor_id=None, cause="mode", holds_jobs=True)
        await conn.execute(
            "UPDATE runner.platform_prompt SET notice_covers = ARRAY[%s]::uuid[] WHERE prompt_id = %s", (job, job)
        )
        await acting.prompt_accepted(conn, MAIN, job)


@pytest.mark.parametrize("leaves", [True, False], ids=["hub lists the rest", "hub lists both again"])
def test_the_loop_fetches_the_rest_of_a_prompt_at_once_after_a_report_of_a_part(
    store_dsn: str, rig: Any, hub: Any, leaves: bool
) -> None:
    """The session took only one of two listed jobs before: once the hub took that report, the loop fetches again and
    hands the other one, without a hint and without a tick. It does so once per report: a hub that lists both again
    does not make it spin."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        both = _jobs(KEY, LATE)
        found = hub([both, _jobs(KEY) if leaves else both, []], [TAKEN, TAKEN])
        await _idle(pool)
        await _took(pool, LATE)
        sleeps: list[float] = []

        async def never(seconds: float) -> None:
            sleeps.append(seconds)
            await asyncio.Event().wait()

        ctx = SimpleNamespace(log=io.StringIO(), stopping=asyncio.Event(), host=SimpleNamespace(sleep=never))
        task = asyncio.ensure_future(delivery.run(ctx))
        try:
            await _until(lambda: len(sleeps) == 1)
            delivery.wake(ctx)
            await _until(lambda: len(sleeps) == 2)  # the loop rests again
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert _reported(found) == [("delivered", [LATE]), ("delivered", [KEY] if leaves else [LATE])]
        assert [prompt for _session, prompt, _text in env.prompts] == ([PROMPT] if leaves else [])
        assert (found.listed, ctx.log.getvalue()) == ([[]], "")

    _run(store_dsn, body)


def test_a_report_of_a_part_is_tried_once_per_fetch(store_dsn: str, rig: Any, hub: Any) -> None:
    """The hub lists the two jobs under the ID of the one the session did not take: a failed report of the other one is
    not tried a second time in the same fetch, but with the next one."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        found = hub([_jobs(KEY, LATE)] * 2, [HubTransportError("unreachable"), TAKEN])
        await _idle(pool)
        await _took(pool, LATE)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        assert _reported(found) == [("delivered", [LATE])]
        assert not delivery._wake(ctx).is_set()  # nothing was told yet
        assert await delivery.run_once(ctx) == 1
        assert _reported(found) == [("delivered", [LATE])] * 2
        assert delivery._wake(ctx).is_set()  # taken now: the other job is fetched at once
        assert env.prompts == []

    _run(store_dsn, body)


@pytest.mark.parametrize("listed", [True, False], ids=["listed under another ID", "no longer listed"])
def test_no_number_of_fetches_drops_the_hub_s_time_of_a_report_of_a_part(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch, listed: bool
) -> None:
    """The clock stands still while more unrelated hints than `UNREPORTED_TRIES` wake the fetch: the report waits for
    the hub's `Retry-After` to the second and is then sent once."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        clock = [1000.0]
        monkeypatch.setattr(delivery, "_now", lambda: clock[0])
        both, hints = _jobs(KEY, LATE), delivery.UNREPORTED_TRIES + 1
        refusal = HubRefusal(503, "unavailable", retry_after=120)
        found = hub([both, *[both if listed else []] * (hints + 2)], [refusal, TAKEN])
        await _idle(pool)
        await _took(pool, LATE)
        ctx = _context()
        for _fetch in range(1 + hints):
            await delivery.run_once(ctx)
        clock[0] += 119
        await delivery.run_once(ctx)
        kept = delivery.memory(ctx)
        assert (len(found.reports), kept.not_before, kept.tries) == (1, {(LATE, MAIN): 1120.0}, {})
        clock[0] += 1
        await delivery.run_once(ctx)
        assert _reported(found) == [("delivered", [LATE])] * 2
        assert (kept.unreported, kept.not_before, env.prompts) == ({}, {}, [])

    _run(store_dsn, body)


def test_a_job_of_the_text_the_guest_still_holds_is_never_handed_twice(store_dsn: str, rig: Any, hub: Any) -> None:
    """The answer of the first registration was lost, and the second one named one job less: the guest answers
    `id_conflict`, so the job only the first list named waits for the prompt and is reported once it is accepted."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool, answers=False)
        rig(Locking(env))
        late = _jobs(LATE, prompt=LATE)
        found = hub([_jobs(KEY, LATE), _jobs(KEY), late, late], [{"state": "open"}, TAKEN])
        await _idle(pool)
        ctx = _context()
        for _fetch in range(3):
            assert await delivery.run_once(ctx) == 1
        assert _reported(found) == [("held", [KEY, LATE])]  # the same outcome is told once
        await _ended(pool)
        assert await delivery.run_once(ctx) == 1
        assert _reported(found)[1:] == [("delivered", [LATE])]
        assert (len(env.prompts), env.refused) == (1, 1)

    _run(store_dsn, body)


def test_a_job_is_handed_again_when_no_answer_tells_which_text_the_guest_holds(
    store_dsn: str, rig: Any, hub: Any
) -> None:
    """The limit ADR-3486 states: the answer to the second registration is lost as well, so a job only one of the two
    lists named is not held back."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool, answers=False)
        rig(Locking(env))
        listings = [_jobs(KEY, LATE), _jobs(KEY), _jobs(LATE, prompt=LATE)]
        found = hub(listings, [{"state": "open"}, TAKEN])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        env.failure = UNSENT
        assert await delivery.run_once(ctx) == 1
        env.answers, env.failure = True, None
        assert await delivery.run_once(ctx) == 1
        assert _reported(found)[1:] == [("delivered", [LATE])]
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT, LATE]

    _run(store_dsn, body)


def test_the_loop_fetches_at_the_end_of_the_wait(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a wake the loop sleeps the tick, but never past the end of the wait: the job is handed right then."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        clock = [1000.0]
        slept: list[float] = []
        monkeypatch.setattr(delivery, "_now", lambda: clock[0])
        whole, rest = divmod(delivery.PENDING_S, events.TICK_S)
        expected = [events.TICK_S] * (int(whole) + 1) + [rest]  # the first one before the wait begins
        later = _jobs(LATE, prompt=LATE)
        hub([_jobs(KEY, LATE), *[later] * len(expected)], [HubRefusal(503, "unavailable"), TAKEN])
        await _idle(pool)
        assert await delivery.run_once(_context()) == 1
        ctx = SimpleNamespace(log=io.StringIO(), stopping=asyncio.Event())

        async def sleep(seconds: float) -> None:
            assert len(env.prompts) == 1  # not handed before the last sleep ended
            slept.append(seconds)
            clock[0] += seconds
            if len(slept) == len(expected):
                ctx.stopping.set()

        ctx.host = SimpleNamespace(sleep=sleep)
        await delivery.run(ctx)
        assert slept == expected
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT, LATE]

    _run(store_dsn, body)


def test_the_loop_fetches_again_at_once_when_the_wait_ended_during_the_fetch(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second of the wait is left when the fetch looks at it, and the hand-over of another notice then takes 30: the
    job is handed with one more fetch at once, not after a tick, and the ended wait makes the loop spin no further."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        clock = [1000.0]
        monkeypatch.setattr(delivery, "_now", lambda: clock[0])
        late = _jobs(LATE, prompt=LATE)
        slow = {**JOB, "id": NEWEST, "kind": "pull", "prompt_id": NEWEST, "covers": [NEWEST]}
        hub([_jobs(KEY, LATE), [*late, slow], late, []], [HubRefusal(503, "unavailable"), TAKEN, TAKEN])
        await _idle(pool)
        assert await delivery.run_once(_context()) == 1
        reach = env.client

        async def slowly(row: Any) -> Any:
            clock[0] += 30
            return await reach(row)

        monkeypatch.setattr(env, "client", slowly)
        slept: list[float] = []
        ctx = SimpleNamespace(log=io.StringIO(), stopping=asyncio.Event())

        async def sleep(seconds: float) -> None:
            slept.append(seconds)
            if len(slept) == 3:
                ctx.stopping.set()

        ctx.host = SimpleNamespace(sleep=sleep)
        delivery.memory(ctx).waits[PROMPT] = delivery.Wait(MAIN, since=clock[0] - (delivery.PENDING_S - 1))
        await delivery.run(ctx)
        assert slept == [1, 0, events.TICK_S]
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT, NEWEST, LATE]

    _run(store_dsn, body)


def test_a_prompt_handed_before_its_jobs_were_kept_is_reported_by_its_own_id(
    store_dsn: str, rig: Any, hub: Any
) -> None:
    """A prompt an older runner handed names no list: only the job that names it was surely in it."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        found = hub([_jobs(KEY, LATE)] * 2, [HubRefusal(503, "unavailable"), TAKEN])
        await _idle(pool)
        assert await delivery.run_once(_context()) == 1
        await _ended(pool)
        async with pool.connection() as conn:
            await conn.execute("UPDATE runner.platform_prompt SET notice_covers = NULL")
        assert await delivery.run_once(_context()) == 1
        assert _reported(found)[-1] == ("delivered", [KEY])

    _run(store_dsn, body)


def _pending(monkeypatch: pytest.MonkeyPatch, hub: Any) -> tuple[Any, list[float]]:
    """A prompt with two jobs whose report is lost, and then the listing of its second job alone, whose oldest one
    ended; with the clock of the daemon's loop."""
    clock = [1000.0]
    monkeypatch.setattr(delivery, "_now", lambda: clock[0])
    later = _jobs(LATE, prompt=LATE)
    return hub([_jobs(KEY, LATE), *[later] * 4], [HubRefusal(503, "unavailable"), TAKEN]), clock


ANSWERS = {True: "prompt_accepted", False: "prompt_refused"}


async def _observe(conn: AsyncConnection[Any], ctx: Any, record: dict[str, Any]) -> VmJournal:
    """The journal hands the guest's record to the observer, in the transaction of its page; the caller tells the
    journal once that is committed (`VmJournal.committed`)."""
    found = await records.get(conn, MAIN)
    assert found is not None
    env: Any = SimpleNamespace(context=ctx)
    page = VmJournal(env, cast(Any, SimpleNamespace(id=VM)), handlers={})
    await session_state.observe(page, conn, found, record)
    return page


async def _state(pool: AsyncConnectionPool[Any], ctx: Any, state: str) -> None:
    """The guest reports that the session works or rests."""
    async with pool.connection() as conn, conn.transaction():
        await records.update(conn, MAIN, state=state)
        page = await _observe(conn, ctx, {"state": state})
    page.committed()


async def _refusal(pool: AsyncConnectionPool[Any], ctx: Any, attempt: str | None) -> None:
    """The journal reads the guest's refusal of `PROMPT`, which names the registration it refused, or none."""
    record = {"state": "prompt_refused", "prompt_id": PROMPT, "reason": "delivery_failed"}
    if attempt is not None:
        record["attempt"] = attempt
    async with pool.connection() as conn, conn.transaction():
        found = await records.get(conn, MAIN)
        assert found is not None
        await credentials_state.observe(None, conn, found, record)
        page = await _observe(conn, ctx, record)
    page.committed()


async def _until(reached: Callable[[], bool]) -> None:
    for _ in range(3000):  # up to 30 s (a loaded device), returns as soon as reached
        if reached():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("not reached")


def test_a_job_waits_for_the_registered_prompt_that_holds_it(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The daemon restarts after the registration and before the session took the prompt: its second job, listed under
    an ID of its own by now, is neither handed nor reported until the acceptance is read, and then reported."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        found, _clock = _pending(monkeypatch, hub)
        await _idle(pool)
        assert await delivery.run_once(_context()) == 1
        restarted = _context()
        assert await delivery.run_once(restarted) == 1
        assert (_reported(found), len(env.prompts)) == ([("delivered", [KEY, LATE])], 1)
        await _ended(pool)
        assert await delivery.run_once(restarted) == 1
        assert _reported(found)[1:] == [("delivered", [LATE])]
        assert (len(env.prompts), env.refused) == (1, 0)

    _run(store_dsn, body)


def test_a_job_of_a_refused_prompt_is_handed_again_at_once(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        found, _clock = _pending(monkeypatch, hub)
        await _idle(pool)
        assert await delivery.run_once(_context()) == 1
        async with pool.connection() as conn:
            await acting.prompt_refused(conn, MAIN, PROMPT)
        assert await delivery.run_once(_context()) == 1
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT, LATE]
        assert _reported(found)[1:] == [("delivered", [LATE])]

    _run(store_dsn, body)


def test_a_job_of_a_lost_prompt_is_handed_again_once_its_session_rested(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guest lost the prompt without a word: the job is handed again after `PENDING_S` of rest. The log names the
    wait once, not with every fetch."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        _found, clock = _pending(monkeypatch, hub)
        await _idle(pool)
        assert await delivery.run_once(_context()) == 1
        ctx = SimpleNamespace(log=io.StringIO())
        assert await delivery.run_once(ctx) == 1
        clock[0] += delivery.PENDING_S - 1
        assert await delivery.run_once(ctx) == 1
        assert len(env.prompts) == 1
        clock[0] += 1
        assert await delivery.run_once(ctx) == 1
        assert len(env.prompts) == 2
        assert ctx.log.getvalue() == f"runner.notices notice_waits id={LATE} prompt_id={PROMPT}\n"

    _run(store_dsn, body)


@pytest.mark.parametrize("fetched", [False, True], ids=["not listed", "fetched at work"])
def test_two_short_rests_with_a_turn_between_add_up(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch, fetched: bool
) -> None:
    """A busy session never rests `PENDING_S` in a row: its rests add up, and its turn, however long, does not count,
    whether a fetch falls into it or not."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        _found, clock = _pending(monkeypatch, hub)
        await _idle(pool)
        assert await delivery.run_once(_context()) == 1
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        clock[0] += delivery.PENDING_S - 1
        await _state(pool, ctx, "working")
        clock[0] += delivery.PENDING_S
        if fetched:
            assert await delivery.run_once(ctx) == 1
            clock[0] += delivery.PENDING_S
        await _state(pool, ctx, "idle")
        assert await delivery.run_once(ctx) == 1
        assert len(env.prompts) == 1
        clock[0] += 1
        assert await delivery.run_once(ctx) == 1
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT, LATE]

    _run(store_dsn, body)


def test_the_loop_hands_the_job_in_a_short_rest_without_a_tick_and_without_a_hint(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The session rested almost long enough and then works: its next rest needs only the few seconds that are left. No
    tick ever comes; the beginning of that rest wakes the loop, which then sleeps exactly those seconds."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        _found, clock = _pending(monkeypatch, hub)
        await _idle(pool)
        assert await delivery.run_once(_context()) == 1
        slept: list[float] = []

        async def sleep(seconds: float) -> None:
            slept.append(seconds)
            if seconds >= events.TICK_S:
                await asyncio.Event().wait()
            clock[0] += seconds

        host = SimpleNamespace(sleep=sleep)
        ctx = SimpleNamespace(log=io.StringIO(), stopping=asyncio.Event(), host=host)
        task = asyncio.ensure_future(delivery.run(ctx))
        try:
            await _until(lambda: len(slept) == 1)
            delivery.wake(ctx)  # the listing that begins the wait
            await _until(lambda: len(slept) == 2)  # the loop sleeps again
            assert "notice_waits" in ctx.log.getvalue()
            clock[0] += delivery.PENDING_S - 5
            await _state(pool, ctx, "working")
            clock[0] += delivery.PENDING_S
            assert len(env.prompts) == 1
            await _state(pool, ctx, "idle")
            await _until(lambda: len(env.prompts) == 2)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert [seconds for seconds in slept if seconds < events.TICK_S] == [5]
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT, LATE]

    _run(store_dsn, body)


@pytest.mark.parametrize("named", [True, False], ids=["names the attempt", "older guest"])
def test_the_refusal_of_an_earlier_registration_releases_no_job_of_the_newer_one(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch, named: bool
) -> None:
    """The guest refused the first registration, whose answer was lost, and took the second one; the runner reads that
    refusal only now. The second job, listed under an ID of its own by now, still waits for the newer registration: only
    its own refusal releases it, and with a guest that names no attempt the end of the wait."""

    async def current(_conn: Any, vm_id: str | None, feature: Any) -> bool:
        assert (vm_id, feature) == (VM, guest_features.JOBS_ATTEMPT)
        return named

    monkeypatch.setattr(delivery, "current_guest", current)

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool, answers=False)
        rig(Locking(env))
        clock = [1000.0]
        monkeypatch.setattr(delivery, "_now", lambda: clock[0])
        both, late = _jobs(KEY, LATE), _jobs(LATE, prompt=LATE)
        hub([both, both, late, late], [{"state": "open"}, TAKEN])
        await _idle(pool)
        ctx = _context()
        for _fetch in range(2):
            assert await delivery.run_once(ctx) == 1
        first, newest = env.attempts
        await _refusal(pool, ctx, first)
        assert await delivery.run_once(ctx) == 1
        assert len(env.prompts) == 2  # both of `PROMPT`
        if named:
            assert first is not None
            assert newest is not None
            assert first < newest
            await _refusal(pool, ctx, newest)
        else:
            assert (first, newest) == (None, None)
            clock[0] += delivery.PENDING_S
        env.answers = True
        assert await delivery.run_once(ctx) == 1
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT, PROMPT, LATE]

    _run(store_dsn, body)


def test_a_registration_the_guest_refused_itself_leaves_the_earlier_attempt_bound(
    store_dsn: str, rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guest still holds the first text (`id_conflict`), so the refusal of the first registration still counts."""

    async def current(_conn: Any, _vm_id: str | None, _feature: Any) -> bool:
        return True

    monkeypatch.setattr(delivery, "current_guest", current)

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool, answers=False)
        rig(Locking(env))
        await _idle(pool)
        ctx = _context()
        for jobs in ((KEY, LATE), (KEY,)):
            notice = delivery.notice_of(_jobs(*jobs)[0])
            assert notice is not None
            assert await delivery.hand(ctx, notice) == delivery.HELD
        first, second = env.attempts
        assert env.refused == 1
        query = "SELECT notice_attempt::text, refused_at IS NOT NULL FROM runner.platform_prompt WHERE prompt_id = %s"
        await _refusal(pool, ctx, second)
        async with pool.connection() as conn:
            assert await (await conn.execute(query, (PROMPT,))).fetchone() == (first, False)
        await _refusal(pool, ctx, first)
        async with pool.connection() as conn:
            assert await (await conn.execute(query, (PROMPT,))).fetchone() == (first, True)

    _run(store_dsn, body)


def _named(monkeypatch: pytest.MonkeyPatch, named: bool) -> None:
    """Whether the guest names the attempt in its refusals."""

    async def current(_conn: Any, _vm_id: str | None, _feature: Any) -> bool:
        return named

    monkeypatch.setattr(delivery, "current_guest", current)


async def _acceptance(pool: AsyncConnectionPool[Any], ctx: Any, attempt: str | None) -> None:
    """The journal reads that the session took `PROMPT`, in a record that names the registration it took, or none."""
    record = {"state": "prompt_accepted", "prompt_id": PROMPT}
    if attempt is not None:
        record["attempt"] = attempt
    async with pool.connection() as conn, conn.transaction():
        found = await records.get(conn, MAIN)
        assert found is not None
        await credentials_state.observe(None, conn, found, record)
        page = await _observe(conn, ctx, record)
    page.committed()


@pytest.mark.parametrize(
    ("rows", "arrives", "accepts", "got"),
    [
        (((), (LATE,)), 1, 1, [KEY, LATE]),  # red before: the further row was not reported, so it woke a second time
        (((LATE,), ()), 0, 0, [KEY, LATE]),
        (((LATE,), ()), 1, 1, [KEY]),
        (((), (LATE,)), 1, None, [KEY]),  # the record names no registration: only what both named
        (((), (LATE,)), 1, 2, [KEY]),  # one this runner did not send
    ],
    ids=["a row more", "a row less, never sent", "a row less", "older guest", "unknown registration"],
)
def test_the_acceptance_tells_which_registration_s_rows_are_reported(
    store_dsn: str,
    rig: Any,
    hub: Any,
    monkeypatch: pytest.MonkeyPatch,
    *,
    rows: tuple[tuple[str, ...], tuple[str, ...]],
    arrives: int,
    accepts: int | None,
    got: list[str],
) -> None:
    """Two registrations of one order, whose refused rows changed between them. One never reaches the guest, the guest
    takes the other one, and its answer is lost. The daemon restarts, and the hub lists the order no more: what the
    session got is reported, no row less and none too many."""
    _named(monkeypatch, True)

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool, answers=False)
        rig(Locking(env))
        found = hub([*(_order(*marks) for marks in rows), []], [{"state": "open"}, TAKEN])
        await _idle(pool)
        ctx = _context()
        for index in range(2):
            env.failure = None if index == arrives else UNSENT
            assert await delivery.run_once(ctx) == 1
        attempts = [*env.attempts, delivery._attempt()]
        await _acceptance(pool, ctx, None if accepts is None else attempts[accepts])
        assert await delivery.run_once(_context()) == 0
        assert _reported(found)[-1] == ("delivered", got)
        assert await _open(pool) is None

    _run(store_dsn, body)


def test_an_acceptance_read_while_the_retry_is_answered_keeps_what_the_session_got(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The session takes the first registration, whose answer was lost, just before the guest answers the second one,
    which names a row less, `state_conflict`: that answer knows less than the acceptance and changes nothing."""
    _named(monkeypatch, True)

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool, answers=False)
        rig(Locking(env))
        found = hub([_order(LATE), _order()], [{"state": "open"}, TAKEN])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        register = env.client

        async def client(row: Any) -> Any:
            guest = await register(row)
            take = guest.register_prompt

            async def register_prompt(*args: Any, **values: Any) -> None:
                await _acceptance(pool, ctx, env.attempts[0])
                await take(*args, **values)

            guest.register_prompt = register_prompt
            return guest

        monkeypatch.setattr(env, "client", client)
        assert await delivery.run_once(ctx) == 1
        assert env.refused == 1
        assert _reported(found)[-1] == ("delivered", [KEY, LATE])

    _run(store_dsn, body)


def test_what_the_registrations_named_is_kept_in_their_order_and_bounded() -> None:
    first, second, third = (delivery._attempt() for _ in range(3))
    sent = acting.sent_with(None, first, [KEY])
    sent = acting.sent_with(sent, second, [KEY])
    assert sent == [{"first": first, "last": second, "covers": [KEY]}]  # one entry for the same rows
    assert acting.sent_with(sent, None, [LATE]) == sent
    sent = acting.sent_with(sent, third, [LATE])
    assert [acting.named_by(sent, one) for one in (first, second, third.upper())] == [[KEY], [KEY], [LATE]]
    assert acting.named_by(None, first) is None
    later = [(delivery._attempt(), [KEY, (THIRD, NEWEST)[index % 2]]) for index in range(acting.SENT_ITEMS)]
    for attempt, covers in later:
        sent = acting.sent_with(sent, attempt, covers)
    assert len(sent) == acting.SENT_ITEMS
    # the earliest ones and the newest one exactly; of the three that share an entry only what all of them named
    assert [acting.named_by(sent, one) for one in (first, second, third)] == [[KEY], [KEY], [LATE]]
    exact = [covers for _attempt, covers in later]
    assert [acting.named_by(sent, attempt) for attempt, _covers in later] == [*exact[:-4], *[[KEY]] * 3, exact[-1]]


@pytest.mark.parametrize("refused", [True, False], ids=["refused", "lost"])
def test_many_changed_retries_do_not_forget_what_the_taken_registration_named(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch, refused: bool
) -> None:
    """The first registration never reaches the guest. The second one brings a further row and the guest takes it, but
    its answer is lost. Then more retries than `SENT_ITEMS`, each with other rows, are refused (`id_conflict`) or lost
    on their way, before the runner reads the acceptance of the second one. Red before: they pushed it out, so the
    further row was not reported and woke the session a second time."""
    _named(monkeypatch, True)
    retries = acting.SENT_ITEMS + 2

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool, answers=False)
        rig(Locking(env))
        rows: list[tuple[str, ...]] = [(), (LATE,), *[((), (THIRD,))[index % 2] for index in range(retries)]]
        listings = [[{**_order(*marks)[0], "text": f"{TEXT} {index}"}] for index, marks in enumerate(rows)]
        found = hub([*listings, []], [{"state": "open"}, TAKEN])
        await _idle(pool)
        ctx = _context()
        for index in range(len(rows)):
            lost = index == 0 or (index > 1 and not refused)
            env.failure = UNSENT if lost else None
            assert await delivery.run_once(ctx) == 1
        assert (len(env.prompts), env.refused) == (1, retries if refused else 0)
        async with pool.connection() as conn:
            query = "SELECT jsonb_array_length(notice_attempts) FROM runner.platform_prompt WHERE prompt_id = %s"
            kept = await (await conn.execute(query, (PROMPT,))).fetchone()
        assert kept == (2 if refused else acting.SENT_ITEMS,)
        await _acceptance(pool, ctx, env.attempts[1])
        assert await delivery.run_once(_context()) == 0
        assert _reported(found)[-1] == ("delivered", [KEY, LATE])

    _run(store_dsn, body)


def test_a_new_job_beside_a_refused_list_is_not_handed_twice(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The runner read the refusal of the first registration, which names its attempt. The second one brings a new job,
    and its answer is lost: the guest may hold that job, so it waits under its own ID and is reported with the
    acceptance."""
    _named(monkeypatch, True)

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool, answers=False)
        rig(Locking(env))
        late = _jobs(LATE, prompt=LATE)
        found = hub([_jobs(KEY), _jobs(KEY, LATE), late, late], [{"state": "open"}, TAKEN])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        await _refusal(pool, ctx, env.attempts[0])
        env.held.clear()  # the guest dropped what it refused
        assert await delivery.run_once(ctx) == 1
        env.answers = True
        assert await delivery.run_once(ctx) == 1
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT, PROMPT]
        await _ended(pool)
        assert await delivery.run_once(ctx) == 1
        assert _reported(found)[-1] == ("delivered", [LATE])
        assert len(env.prompts) == 2

    _run(store_dsn, body)


@pytest.mark.parametrize("named", [True, False], ids=["names the attempt", "older guest"])
def test_a_refusal_without_an_attempt_does_not_make_a_new_job_count_as_delivered(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch, named: bool
) -> None:
    """A runner from before the attempts registered the prompt several times: the guest refused one of them and holds
    another, both with the first job alone. The next registration brings a second job, and its answer is lost. Red
    before: the old refusal counted as proof that the guest holds nothing, so the acceptance of the first text reported
    the second job too, which the session never got."""
    _named(monkeypatch, False)

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool, answers=False)
        rig(Locking(env))
        both = _jobs(KEY, LATE)
        found = hub([_jobs(KEY), both, both, _jobs(LATE, prompt=LATE)], [{"state": "open"}, TAKEN, TAKEN])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        await _refusal(pool, ctx, None)
        assert PROMPT in env.held  # of the other registration
        _named(monkeypatch, named)
        env.failure = UNSENT
        assert await delivery.run_once(ctx) == 1
        await _ended(pool)
        env.answers, env.failure = True, None
        assert await delivery.run_once(ctx) == 1
        assert _reported(found)[1:] == [("delivered", [KEY])]
        assert await delivery.run_once(ctx) == 1
        assert _reported(found)[2:] == [("delivered", [LATE])]
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT, LATE]

    _run(store_dsn, body)


def test_a_new_job_beside_a_list_an_older_guest_refused_is_handed_again(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The limit ADR-3486 states: the refusal names no attempt, and the answer to the next registration is lost. The
    runner cannot tell whether the guest got the new job with it, so it hands the job rather than lose it."""
    _named(monkeypatch, False)

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool, answers=False)
        rig(Locking(env))
        hub([_jobs(KEY), _jobs(KEY, LATE), _jobs(LATE, prompt=LATE)], [{"state": "open"}, TAKEN])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        await _refusal(pool, ctx, None)
        env.held.clear()  # the guest dropped what it refused
        assert await delivery.run_once(ctx) == 1
        env.answers = True
        assert await delivery.run_once(ctx) == 1
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT, PROMPT, LATE]

    _run(store_dsn, body)


def test_a_job_of_a_refused_list_waits_for_nothing_when_the_guest_does_not_know_the_session(
    store_dsn: str, rig: Any, hub: Any
) -> None:
    """The runner read the refusal of the first registration, and the guest answers the second one `not_found`: it holds
    neither, so the job the hub lists under another ID by now is handed at once."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        both = _jobs(KEY, LATE)
        hub([both, both, _jobs(LATE, prompt=LATE)], [HubRefusal(503, "unavailable"), {"state": "open"}, TAKEN])
        await _idle(pool)
        assert await delivery.run_once(_context()) == 1
        ctx = _context()
        await _refusal(pool, ctx, None)
        env.held.clear()
        env.failure = UNKNOWN
        assert await delivery.run_once(ctx) == 1
        env.failure = None
        assert await delivery.run_once(ctx) == 1
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT, LATE]
        assert delivery.memory(ctx).waits == {}

    _run(store_dsn, body)


@pytest.mark.parametrize("storing", [False, True], ids=["stored", "being stored"])
def test_a_refusal_read_while_the_retry_is_answered_releases_the_jobs(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch, storing: bool
) -> None:
    """The guest answers the second registration `id_conflict` and refuses the first one right after, by its attempt;
    the runner reads that refusal before it stored the answer, or is storing it just then. The prompt is refused, and
    its second job, listed under an ID of its own by now, is handed at once. A refusal that names no attempt may be an
    old one and releases nothing (`test_a_refusal_without_an_attempt_releases_no_job_the_guest_may_hold`)."""
    _named(monkeypatch, True)

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool, answers=False)
        locking = Locking(env)
        rig(locking)
        found = hub([_jobs(KEY, LATE), _jobs(KEY), _jobs(LATE, prompt=LATE)], [{"state": "open"}] * 2 + [TAKEN])
        await _idle(pool)
        ctx = _context()
        stored: list[asyncio.Future[None]] = []
        assert await delivery.run_once(ctx) == 1
        register = env.client

        async def client(row: Any) -> Any:
            guest = await register(row)
            take = guest.register_prompt

            async def refused(*args: Any, **values: Any) -> None:
                try:
                    await take(*args, **values)
                except GuestRefused:
                    locked = asyncio.Event()
                    stored.append(asyncio.ensure_future(store(locked)))
                    await (locked.wait() if storing else stored[0])
                    raise

            guest.register_prompt = refused
            return guest

        async def store(locked: asyncio.Event) -> None:
            async with pool.connection() as conn, conn.transaction():

                async def execute(query: Any, values: Any) -> Any:
                    found = await conn.execute(query, values)
                    if query.startswith("UPDATE"):  # it marked no row, and the runner does not know that yet
                        locked.set()
                        await asyncio.sleep(0.2 if storing else 0)  # the answer waits for this transaction
                    return found

                slow = cast(Any, SimpleNamespace(execute=execute))
                await acting.prompt_refused(slow, MAIN, PROMPT, env.attempts[0])

        monkeypatch.setattr(env, "client", client)
        assert await delivery.run_once(ctx) == 1
        await asyncio.gather(*stored)
        monkeypatch.setattr(env, "client", register)
        assert (env.refused, acting.RETRIES) == (1, {})
        assert delivery._wake(ctx).is_set()  # red before: the jobs it releases waited for the next tick
        env.answers = True
        assert await delivery.run_once(ctx) == 1
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT, LATE]
        assert _reported(found)[-1] == ("delivered", [LATE])

    _run(store_dsn, body)


def test_a_refusal_read_before_the_retry_stays_when_the_guest_does_not_take_it(
    store_dsn: str, rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusal of the first registration is stored before the second one: the guest holds nothing of the first, so
    the jobs of the second are kept whole until its answer, and the refusal counts again when the guest refuses it."""
    _named(monkeypatch, True)
    query = (
        "SELECT notice_covers::text[], notice_attempt::text, refused_at IS NOT NULL FROM runner.platform_prompt"
        " WHERE prompt_id = %s"
    )

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool, answers=False)
        rig(Locking(env))
        await _idle(pool)
        ctx = _context()

        async def hand(*jobs: str) -> Any:
            notice = delivery.notice_of(_jobs(*jobs)[0])
            assert notice is not None
            assert await delivery.hand(ctx, notice) == delivery.HELD
            async with pool.connection() as conn:
                return await (await conn.execute(query, (PROMPT,))).fetchone()

        await hand(KEY)
        first = env.attempts[0]
        await _refusal(pool, ctx, first)
        assert await hand(KEY, LATE) == ([KEY], first, True)  # `id_conflict`
        assert not delivery._wake(ctx).is_set()  # its own `NOTIFY` did it: a prompt refused again never spins the loop
        env.failure = UNSENT
        assert await hand(KEY, LATE) == ([KEY, LATE], env.attempts[-1], False)  # nothing tells whether it has it

    _run(store_dsn, body)


@pytest.mark.parametrize("named", [True, False], ids=["names the attempt", "older guest"])
@pytest.mark.parametrize("accepted", [True, False], ids=["accepted", "rested"])
@pytest.mark.parametrize("taken", [False, True], ids=["id_conflict", "state_conflict"])
@pytest.mark.parametrize("read", [("before",), ("under way",), ("before", "under way"), ("after",)], ids=" and ".join)
def test_a_refusal_without_an_attempt_releases_no_job_the_guest_may_hold(
    store_dsn: str,
    rig: Any,
    hub: Any,
    monkeypatch: pytest.MonkeyPatch,
    *,
    read: tuple[str, ...],
    taken: bool,
    named: bool,
    accepted: bool,
) -> None:
    """A runner from before the attempts registered the prompt several times: the guest refused some of them, and holds
    another with both jobs, or accepted it and the runner has not read that. The old refusals are read before the next
    registration, while it is under way or after its answer, which is `id_conflict` for one job less and
    `state_conflict` for the same text. Red before: the refusal counted, and the second job, listed under an ID of its
    own by now, was handed while the guest has it. It waits for the acceptance, at most `PENDING_S` of rest."""
    _named(monkeypatch, False)

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool, answers=False)
        rig(Locking(env))
        clock = [1000.0]
        monkeypatch.setattr(delivery, "_now", lambda: clock[0])
        late = _jobs(LATE, prompt=LATE)
        again = _jobs(KEY, LATE) if taken else _jobs(KEY)
        found = hub([_jobs(KEY, LATE), again, late, late], [{"state": "open"}, TAKEN])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        if "before" in read:
            await _refusal(pool, ctx, None)
        assert PROMPT in env.held  # of the other registration
        _named(monkeypatch, named)
        register = env.client
        answered: list[str] = []

        async def client(row: Any) -> Any:
            guest = await register(row)
            take = guest.register_prompt

            async def register_prompt(*args: Any, **values: Any) -> None:
                if "under way" in read:
                    await _refusal(pool, ctx, None)
                try:
                    if taken:
                        raise INACTIVE  # as for a text it accepted
                    await take(*args, **values)
                except GuestRefused as refused:
                    answered.append(refused.error)
                    raise

            guest.register_prompt = register_prompt
            return guest

        monkeypatch.setattr(env, "client", client)
        assert await delivery.run_once(ctx) == 1
        assert (answered, acting.RETRIES) == (["state_conflict" if taken else "id_conflict"], {})
        monkeypatch.setattr(env, "client", register)
        if "after" in read:
            await _refusal(pool, ctx, None)
        env.answers = True
        assert await delivery.run_once(ctx) == 1
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT]
        if accepted:
            await _ended(pool)
        else:
            clock[0] += delivery.PENDING_S
        assert await delivery.run_once(ctx) == 1
        assert _reported(found)[1:] == [("delivered", [LATE])]
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT, *([] if accepted else [LATE])]

    _run(store_dsn, body)


@pytest.mark.parametrize("named", [True, False], ids=["names the attempt", "older guest"])
def test_a_refusal_read_after_the_acceptance_was_stored_counts_for_nothing(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch, named: bool
) -> None:
    """While the second registration is under way, the journal stores the acceptance of the first one and then reads a
    refusal that matches it. The row is decided: the registration keeps no version of it (`acting._REFUSED_BEFORE`),
    the acceptance stays, and the second job is reported with it and handed to nobody."""
    _named(monkeypatch, named)

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool, answers=False)
        rig(Locking(env))
        found = hub([_jobs(KEY, LATE), _jobs(KEY), _jobs(LATE, prompt=LATE)], [{"state": "open"}, TAKEN])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        register = env.client
        kept: list[set[str]] = []

        async def client(row: Any) -> Any:
            guest = await register(row)
            take = guest.register_prompt

            async def register_prompt(*args: Any, **values: Any) -> None:
                await _ended(pool)
                await _refusal(pool, ctx, env.attempts[0])
                kept.append(set(acting.RETRIES[PROMPT].refused))
                await take(*args, **values)

            guest.register_prompt = register_prompt
            return guest

        monkeypatch.setattr(env, "client", client)
        assert await delivery.run_once(ctx) == 1
        assert (kept, env.refused, acting.RETRIES) == ([set()], 1, {})
        assert not delivery._wake(ctx).is_set()  # no refusal was stored with the guest's answer
        async with pool.connection() as conn:
            query = "SELECT accepted_at IS NOT NULL, refused_at FROM runner.platform_prompt WHERE prompt_id = %s"
            assert await (await conn.execute(query, (PROMPT,))).fetchone() == (True, None)
        assert await delivery.run_once(ctx) == 1
        assert _reported(found)[1:] == [("delivered", [LATE])]
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT]

    _run(store_dsn, body)


def test_a_job_the_guest_took_with_a_retry_is_not_handed_again_when_storing_that_failed(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first registration never reached the guest, and the guest takes the second one, which has one job more. Red
    before: storing that failed, the prompt kept the jobs of both lists alone, and the further job, listed under an ID
    of its own by then, was handed a second time. While the store still fails, nothing is handed."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        late = _jobs(LATE, prompt=LATE)
        found = hub([_jobs(KEY), _jobs(KEY, LATE), late, late, late], [{"state": "open"}, TAKEN])
        await _idle(pool)
        ctx = _context()
        env.failure = UNSENT
        assert await delivery.run_once(ctx) == 1
        env.failure = None
        kept = delivery._KEEP
        monkeypatch.setattr(delivery, "_KEEP", kept.replace("WHERE", "WHERE 1 / 0 = 1 AND"))
        for _fetch in range(2):
            assert await delivery.run_once(ctx) == 1
        monkeypatch.setattr(delivery, "_KEEP", kept)
        assert await delivery.run_once(ctx) == 1
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT]
        assert delivery.memory(ctx).unstored == {}
        await _ended(pool)
        assert await delivery.run_once(ctx) == 1
        assert _reported(found)[-1] == ("delivered", [LATE])
        assert len(env.prompts) == 1

    _run(store_dsn, body)


class Shut(Once):
    """Its store cannot be opened from the moment the guest got a registration, once `shuts`, until `reopen`."""

    def __init__(self, pool: AsyncConnectionPool[Any], *, answers: bool = True) -> None:
        super().__init__(pool, answers=answers)
        self.shuts = self.shut = False

    def reopen(self) -> None:
        self.shuts = self.shut = False

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncConnection[Any]]:
        if self.shut:
            raise OperationalError("the store cannot be reached")
        async with self.pool.connection() as conn:
            yield conn

    async def client(self, row: Any) -> Any:
        guest = await super().client(row)
        take = guest.register_prompt

        async def register_prompt(*args: Any, **values: Any) -> None:
            self.shut = self.shuts
            await take(*args, **values)

        guest.register_prompt = register_prompt
        return guest


def test_a_job_the_guest_took_is_not_handed_again_when_no_transaction_could_be_opened_for_its_answer(
    store_dsn: str, rig: Any, hub: Any
) -> None:
    """As above, but the store cannot even be reached after the guest took the prompt. Red before: only an open
    transaction told the runner of the answer, so the further job was handed a second time."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Shut(pool)
        rig(Locking(env))
        late = _jobs(LATE, prompt=LATE)
        found = hub([_jobs(KEY), _jobs(KEY, LATE), late, late, late], [{"state": "open"}, TAKEN])
        await _idle(pool)
        ctx = _context()
        env.failure = UNSENT
        assert await delivery.run_once(ctx) == 1
        env.failure, env.shuts = None, True
        for _fetch in range(2):
            assert await delivery.run_once(ctx) == 1
        assert env.shut
        env.reopen()
        assert await delivery.run_once(ctx) == 1
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT]
        assert delivery.memory(ctx).unstored == {}
        await _ended(pool)
        assert await delivery.run_once(ctx) == 1
        assert _reported(found)[-1] == ("delivered", [LATE])
        assert len(env.prompts) == 1

    _run(store_dsn, body)


@pytest.mark.parametrize("opens", [True, False], ids=["statement fails", "no transaction"])
def test_a_job_of_the_text_the_guest_kept_is_not_handed_again_when_storing_its_refusal_failed(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch, opens: bool
) -> None:
    """The answer to the first registration was lost, and the guest answers the second one, which has one job less,
    `id_conflict`: it holds both jobs. Red before: storing that failed, the prompt kept the one job of both lists, and
    the other one, listed under an ID of its own by then, was handed a second time, already in the same fetch."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Shut(pool, answers=False)
        rig(Locking(env))
        late = _jobs(LATE, prompt=LATE)
        found = hub([_jobs(KEY, LATE), [*_jobs(KEY), *late], late, late, late], [{"state": "open"}, TAKEN])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        back = delivery._BACK
        if opens:
            monkeypatch.setattr(delivery, "_BACK", back.replace("WHERE", "WHERE 1 / 0 = 1 AND"))
        else:
            env.shuts = True
        assert await delivery.run_once(ctx) == 2
        assert await delivery.run_once(ctx) == 1
        assert env.refused == 1
        monkeypatch.setattr(delivery, "_BACK", back)
        env.reopen()
        assert await delivery.run_once(ctx) == 1
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT]
        assert (delivery.memory(ctx).unstored, acting.RETRIES) == ({}, {})
        await _ended(pool)
        assert await delivery.run_once(ctx) == 1
        assert _reported(found)[-1] == ("delivered", [LATE])
        assert len(env.prompts) == 1

    _run(store_dsn, body)


def test_a_refusal_read_while_the_answer_is_not_stored_yet_releases_the_jobs(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Storing the `id_conflict` of the second registration failed, and the runner reads the refusal of the first one
    only then: it is stored with that answer, and the second job is handed in the same fetch."""
    _named(monkeypatch, True)

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Shut(pool, answers=False)
        rig(Locking(env))
        hub([_jobs(KEY, LATE), _jobs(KEY), _jobs(LATE, prompt=LATE)], [{"state": "open"}, TAKEN])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        env.shuts = True
        assert await delivery.run_once(ctx) == 1
        await _refusal(pool, ctx, env.attempts[0])
        env.reopen()
        env.answers = True
        assert await delivery.run_once(ctx) == 1
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT, LATE]
        assert acting.RETRIES == {}

    _run(store_dsn, body)


@pytest.mark.parametrize("kept", [False, True], ids=["read after the commit", "stored by the commit"])
def test_a_refusal_stays_when_only_the_reply_to_the_commit_of_the_answer_was_lost(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch, kept: bool
) -> None:
    """The guest answers the second registration `id_conflict`, and storing that is committed, but the runner gets an
    error in place of the reply. The refusal of the first registration, whose attempt is bound again by then, marks the
    row, or the lost commit had stored it. Red before: storing the answer once more cleared that refusal, so the second
    job waited for `PENDING_S` of rest instead of going at once. What the refused registration named is in
    `notice_attempts` neither after the lost commit nor after the answer is stored once more."""
    _named(monkeypatch, True)
    query = (
        "SELECT notice_attempt::text, refused_at IS NOT NULL, notice_attempts FROM runner.platform_prompt"
        " WHERE prompt_id = %s"
    )

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Shut(pool, answers=False)
        late = _jobs(LATE, prompt=LATE)
        hub([_jobs(KEY, LATE), _jobs(KEY), *[late] * 2], [{"state": "open"}, TAKEN])
        await _idle(pool)
        ctx = _context()
        opened = env.transaction
        lost: list[bool] = []

        @asynccontextmanager
        async def transaction() -> AsyncIterator[AsyncConnection[Any]]:
            async with opened() as conn:
                yield conn
            if delivery.memory(ctx).unstored and not lost:  # it stored the guest's answer
                lost.append(True)
                raise OperationalError("no reply to the commit")

        monkeypatch.setattr(env, "transaction", transaction)
        rig(Locking(env))
        assert await delivery.run_once(ctx) == 1
        first = env.attempts[0]
        env.shuts = kept  # then the answer is stored only after the refusal was read
        assert await delivery.run_once(ctx) == 1
        assert lost == ([] if kept else [True])
        await _refusal(pool, ctx, first)
        env.reopen()
        if kept:
            assert await delivery.run_once(ctx) == 1
        named = [{"first": first, "last": first, "covers": [KEY, LATE]}]
        async with pool.connection() as conn:
            assert await (await conn.execute(query, (PROMPT,))).fetchone() == (first, True, named)
        assert (len(lost), len(delivery.memory(ctx).unstored), len(env.prompts)) == (1, 1, 1)
        env.answers = True
        assert await delivery.run_once(ctx) == 1
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT, LATE]
        assert (delivery.memory(ctx).unstored, acting.RETRIES) == ({}, {})
        async with pool.connection() as conn:
            assert await (await conn.execute(query, (PROMPT,))).fetchone() == (first, True, named)

    _run(store_dsn, body)


def test_an_acceptance_read_before_the_answer_is_stored_once_more_keeps_what_the_session_got(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guest took the first registration with both jobs, the second one never reached it, and it answers the third
    one `id_conflict`. Storing that is committed, but the reply to the commit is lost. The journal reads the acceptance
    of the first registration, and then the answer is stored once more: it names only the job all lists had in common,
    and the prompt keeps both. So the second job is reported and handed to nobody."""
    _named(monkeypatch, True)
    query = "SELECT notice_covers::text[], notice_attempts FROM runner.platform_prompt WHERE prompt_id = %s"

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool, answers=False)
        found = hub(
            [_jobs(KEY, LATE), _jobs(KEY), _jobs(KEY, THIRD), _jobs(LATE, prompt=LATE)], [{"state": "open"}, TAKEN]
        )
        await _idle(pool)
        ctx = _context()
        opened = env.transaction
        lost: list[bool] = []

        @asynccontextmanager
        async def transaction() -> AsyncIterator[AsyncConnection[Any]]:
            async with opened() as conn:
                yield conn
            if delivery.memory(ctx).unstored and not lost:  # it stored the guest's answer
                lost.append(True)
                raise OperationalError("no reply to the commit")

        async def stored() -> Any:
            async with pool.connection() as conn:
                return await (await conn.execute(query, (PROMPT,))).fetchone()

        monkeypatch.setattr(env, "transaction", transaction)
        rig(Locking(env))
        assert await delivery.run_once(ctx) == 1
        env.failure = UNSENT
        assert await delivery.run_once(ctx) == 1
        env.failure = None
        assert await delivery.run_once(ctx) == 1
        assert (env.refused, lost, len(delivery.memory(ctx).unstored)) == (1, [True], 1)
        first, second, _third = env.attempts
        named = [
            {"first": first, "last": first, "covers": [KEY, LATE]},
            {"first": second, "last": second, "covers": [KEY]},
        ]
        assert await stored() == ([KEY], named)
        await _acceptance(pool, ctx, first)
        assert await stored() == ([KEY, LATE], None)
        assert await delivery.run_once(ctx) == 1
        assert (delivery.memory(ctx).unstored, acting.RETRIES) == ({}, {})
        assert await stored() == ([KEY, LATE], None)
        assert _reported(found)[1:] == [("delivered", [LATE])]
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT]

    _run(store_dsn, body)


@pytest.mark.parametrize("again", [False, True], ids=["rolled back", "read again"])
@pytest.mark.parametrize("savepoint", [True, False], ids=["savepoint", "transaction"])
def test_a_refusal_whose_storing_was_rolled_back_counts_only_once_it_is_read_again(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch, *, again: bool, savepoint: bool
) -> None:
    """The answer of the second registration waits to be stored while the journal reads the refusal of the first one,
    and the record's savepoint or the whole transaction is rolled back. Red before: the refusal counted all the same,
    and the second job was handed although the store knows of none. Read again and committed, it releases the job."""
    _named(monkeypatch, True)

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Shut(pool, answers=False)
        rig(Locking(env))
        late = _jobs(LATE, prompt=LATE)
        hub([_jobs(KEY, LATE), _jobs(KEY), late, late], [{"state": "open"}, TAKEN])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        env.shuts = True
        assert await delivery.run_once(ctx) == 1
        first = env.attempts[0]
        async with (
            pool.connection() as conn,
            conn.transaction(force_rollback=not savepoint),
            conn.transaction(force_rollback=savepoint),
        ):
            await acting.prompt_refused(conn, MAIN, PROMPT, first)
        if again:
            await _refusal(pool, ctx, first)
        env.reopen()
        env.answers = True
        assert await delivery.run_once(ctx) == 1
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT, *([LATE] if again else [])]
        assert acting.RETRIES == {}
        if not again:
            await _refusal(pool, ctx, first)  # the attempt is bound again: the row takes it
            assert await delivery.run_once(ctx) == 1
            assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT, LATE]

    _run(store_dsn, body)


@pytest.mark.parametrize("bound", [None, NEWEST], ids=["none bound", "bound"])
def test_a_refusal_without_a_row_of_its_session_touches_no_registration_under_way(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, bound: str | None
) -> None:
    """What a registration under way keeps of a refusal follows the prompt's row: without one, nothing is kept."""
    retry = acting.Retry(MAIN, bound)
    monkeypatch.setitem(acting.RETRIES, PROMPT, retry)

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        await _idle(pool)
        async with pool.connection() as conn:
            await acting.prompt_refused(conn, MAIN, PROMPT, bound)
        assert not retry.refused

    _run(store_dsn, body)


@pytest.mark.parametrize("named", [True, False], ids=["names the attempt", "older guest"])
def test_a_refusal_counts_only_for_the_session_its_prompt_is_for(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch, named: bool
) -> None:
    """While the second registration is under way, another session reports a refusal that names the same prompt ID. Red
    before: it counted for the prompt, and the second job was handed although the guest still holds it."""
    _named(monkeypatch, named)

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool, answers=False)
        rig(Locking(env))
        hub([_jobs(KEY, LATE), _jobs(KEY), _jobs(LATE, prompt=LATE)], [{"state": "open"}])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        register = env.client

        async def client(row: Any) -> Any:
            guest = await register(row)
            take = guest.register_prompt

            async def register_prompt(*args: Any, **values: Any) -> None:
                async with pool.connection() as conn:
                    await acting.prompt_refused(conn, OTHER_SESSION, PROMPT, env.attempts[0])
                await take(*args, **values)

            guest.register_prompt = register_prompt
            return guest

        monkeypatch.setattr(env, "client", client)
        for _fetch in range(2):
            assert await delivery.run_once(ctx) == 1
        assert env.refused == 1
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT]

    _run(store_dsn, body)


def test_a_refusal_of_an_older_guest_counts_again_after_one_that_was_read(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guest names no attempt. The runner read the refusal of the first registration, so the second one is as a
    first one: the guest takes it and refuses it later, and its second job, listed under an ID of its own by then, is
    handed at once and not only after the rest."""
    _named(monkeypatch, False)

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool, answers=False)
        rig(Locking(env))
        both = _jobs(KEY, LATE)
        hub([both, both, _jobs(LATE, prompt=LATE)], [{"state": "open"}, TAKEN, TAKEN])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        await _refusal(pool, ctx, None)
        env.held.clear()  # the guest dropped what it refused
        env.answers = True
        assert await delivery.run_once(ctx) == 1
        await _refusal(pool, ctx, None)
        assert await delivery.run_once(ctx) == 1
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT, PROMPT, LATE]

    _run(store_dsn, body)


@pytest.mark.parametrize("fails", [False, True], ids=["stored", "not stored"])
def test_the_wait_for_a_prompt_starts_anew_with_its_retry_also_when_its_answer_is_not_stored(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    """The second job waits for the prompt almost to the end of the rest, and then the prompt is registered again. The
    guest takes it, and the transaction that stores its answer is rolled back: the job waits from this registration on,
    since the session may still do it with that prompt."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool, answers=False)
        rig(Locking(env))
        clock = [1000.0]
        monkeypatch.setattr(delivery, "_now", lambda: clock[0])
        both, late = _jobs(KEY, LATE), _jobs(LATE, prompt=LATE)
        hub([both, late, both, late, late, late], [{"state": "open"}] * 2 + [TAKEN] * 2)
        await _idle(pool)
        ctx = _context()
        for _fetch in range(2):
            assert await delivery.run_once(ctx) == 1
        clock[0] += delivery.PENDING_S - 1
        env.answers = True
        kept = delivery._KEEP
        if fails:
            monkeypatch.setattr(delivery, "_KEEP", kept.replace("WHERE", "WHERE 1 / 0 = 1 AND"))
        await delivery.run_once(ctx)
        monkeypatch.setattr(delivery, "_KEEP", kept)
        assert (len(env.prompts), acting.RETRIES) == (2, {})  # both of `PROMPT`
        clock[0] += 1
        await delivery.run_once(ctx)
        clock[0] += delivery.PENDING_S - 1
        await delivery.run_once(ctx)
        assert len(env.prompts) == 2
        clock[0] += 1
        await delivery.run_once(ctx)
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT, PROMPT, LATE]

    _run(store_dsn, body)


@pytest.mark.parametrize("accepted", [True, False], ids=["accepted", "refused"])
def test_the_guest_s_answer_to_the_other_prompt_ends_the_wait_at_once(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch, accepted: bool
) -> None:
    """Rule E-105: the daemon task runs, and no tick and no hint ever comes. Once the journal stored the acceptance or
    the refusal of the prompt waited for, the job is reported or handed."""

    async def never(_seconds: float) -> None:
        await asyncio.Event().wait()

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        found, _clock = _pending(monkeypatch, hub)
        await _idle(pool)
        assert await delivery.run_once(_context()) == 1
        host = SimpleNamespace(sleep=never)
        ctx = SimpleNamespace(dsn=store_dsn, log=io.StringIO(), stopping=asyncio.Event(), host=host)
        task = asyncio.ensure_future(tasks.run_notices(ctx))
        try:
            await _until(lambda: "notice_waits" in ctx.log.getvalue())
            assert (len(found.reports), len(env.prompts)) == (1, 1)
            async with pool.connection() as conn, conn.transaction():
                if accepted:
                    await acting.prompt_accepted(conn, MAIN, PROMPT)
                else:
                    await acting.prompt_refused(conn, MAIN, PROMPT)
                page = await _observe(conn, ctx, {"state": ANSWERS[accepted], "prompt_id": PROMPT})
            page.committed()
            await _until(lambda: len(found.reports) == 2)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert _reported(found)[1:] == [("delivered", [LATE])]
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT, *([] if accepted else [LATE])]

    _run(store_dsn, body)


def test_the_wait_for_a_lost_prompt_goes_on_when_the_hub_names_the_jobs_anew(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second job ends as well while the third one waits, so the hub lists that one under a further ID: the time
    already waited for the lost prompt counts, and it is handed at the end of the one wait."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        rig(Locking(env))
        clock = [1000.0]
        monkeypatch.setattr(delivery, "_now", lambda: clock[0])
        both, last = _jobs(LATE, THIRD, prompt=LATE), _jobs(THIRD, prompt=THIRD)
        found = hub([_jobs(KEY, LATE, THIRD), both, last, last], [HubRefusal(503, "unavailable"), TAKEN])
        await _idle(pool)
        assert await delivery.run_once(_context()) == 1
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        clock[0] += delivery.PENDING_S - 1
        assert await delivery.run_once(ctx) == 1
        assert len(env.prompts) == 1
        clock[0] += 1
        assert await delivery.run_once(ctx) == 1
        assert [prompt for _session, prompt, _text in env.prompts] == [PROMPT, THIRD]
        assert _reported(found)[1:] == [("delivered", [THIRD])]

    _run(store_dsn, body)


@pytest.mark.parametrize("query", ["_TAKEN", "_PENDING"])
def test_the_prompts_of_a_job_are_read_by_the_job_however_long_the_history_of_the_session(
    store_dsn: str, query: str
) -> None:
    """One session with many prompts, the planner as it is: the read touches the one prompt that holds the job and drops
    no other one of the session."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        values = {"prompt": PROMPT, "session": MAIN, "covers": [KEY]}
        read = getattr(delivery, query)
        async with pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.platform_prompt (prompt_id, session_id, cause, notice_covers, accepted_at)"
                " SELECT gen_random_uuid(), %s, 'mode', ARRAY[gen_random_uuid(), gen_random_uuid()],"
                " CASE WHEN item %% 2 = 0 THEN now() END FROM generate_series(1, 20000) item",
                (MAIN,),
            )
            await conn.execute(
                "INSERT INTO runner.platform_prompt (prompt_id, session_id, cause, notice_covers, accepted_at)"
                " VALUES (%s, %s, 'mode', ARRAY[%s, %s]::uuid[], CASE WHEN %s THEN now() END)",
                (LATE, MAIN, KEY, LATE, query == "_TAKEN"),
            )
            await conn.execute("ANALYZE runner.platform_prompt")
            assert len(await (await conn.execute(read, values)).fetchall()) == 1
            plan = str(await (await conn.execute("EXPLAIN (ANALYZE) " + read, values)).fetchall())
        assert "platform_prompt_jobs" in plan
        assert "Seq Scan" not in plan
        assert "Rows Removed" not in plan

    _run(store_dsn, body)


def test_a_job_whose_registration_lost_its_answer_is_delivered_once_the_session_took_it(
    store_dsn: str, rig: Any, hub: Any
) -> None:
    """The guest took the prompt and its answer was lost: `held` for now, and `delivered` once the session took it."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool, answers=False)
        rig(Locking(env))
        found = hub([_listed("coordinator")] * 2, [{"state": "open"}, TAKEN])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        await _ended(pool)
        assert await delivery.run_once(ctx) == 1
        assert (_outcomes(found), env.refused) == (["held", "delivered"], 0)

    _run(store_dsn, body)


def test_a_job_no_session_took_is_handed_again(store_dsn: str, rig: Any, hub: Any) -> None:
    """Stored and never accepted - the guest could not be reached: the next listing hands it, as before."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Once(pool)
        env.failure = GuestUnreachable("prompts")
        rig(Locking(env))
        found = hub([_listed("coordinator")] * 2, [{"state": "open"}, TAKEN])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        env.failure = None
        assert await delivery.run_once(ctx) == 1
        assert (_outcomes(found), len(env.prompts)) == (["held", "delivered"], 1)

    _run(store_dsn, body)


def test_without_a_deliverer_no_prompt_was_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(delivery, "deliverer_for", lambda _context: None)
    notice = delivery.notice_of(_listed("coordinator")[0])
    assert notice is not None
    assert asyncio.run(delivery.taken(_context(), notice)) == ()
    assert asyncio.run(delivery.pending(_context(), notice)) is False
    assert asyncio.run(delivery.unreported(_context())) == []
    asyncio.run(delivery.cleared(_context(), notice))
