"""Who opened a pull request found again (`agent_runner.operations.creations`), through the executor
`github.create_pull_request` against a mock of GitHub: what the device keeps of every `POST`, whose creation a find is,
and when an undecided one is decided."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from psycopg.types.json import Jsonb

from agent_runner.crypto.ids import uuid7
from agent_runner.github import pulls
from agent_runner.github.client import GitHubError, GitHubOptions
from agent_runner.github.executors import EXECUTORS
from agent_runner.operations import creations, records
from agent_runner.operations.extensions import OperationFailed
from agent_runner.orgs.db import session

from ..credentials.kit import ALICE, Env, github_body, kit_env, make_record
from .run10_kit import rest_only
from .test_executors import AT, context_for

TYPE = "github.create_pull_request"
PARAMS = {"repo": "o/r", "head": "h", "base": "main", "title": "T", "draft": True}
EXISTS = {"message": "A pull request already exists for o:h."}
Post = httpx.Response | Exception | Callable[[], Awaitable[httpx.Response]]


def pull(at: datetime, author: int = 101, number: int = 7) -> dict[str, Any]:
    """An open pull request as GitHub lists it, opened at `at` by account `author`; its ID is ten times its number."""
    stamp = at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"number": number, "html_url": f"https://github.com/o/r/pull/{number}", "id": number * 10, "draft": True,
            "user": {"id": author, "login": "octo-user"}, "created_at": stamp}  # fmt: skip


def lost() -> httpx.Response:
    return httpx.Response(502, json={"message": "Bad Gateway"})


class World:
    """The device and its GitHub: `open` is what the list of open pull requests names, `lists` what it names before
    that (an answer each), `posts` how each `POST` ends."""

    def __init__(self, env: Env) -> None:
        self.env = env
        self.open: list[dict[str, Any]] = []
        self.lists: list[Any] = []
        self.posts: list[Post] = []

    def handle(self, request: httpx.Request) -> Any:
        if request.method == "POST":
            post = self.posts.pop(0)
            if isinstance(post, Exception):
                raise post
            return post if isinstance(post, httpx.Response) else post()
        answer = self.lists.pop(0) if self.lists else list(self.open)
        return answer if isinstance(answer, httpx.Response) else httpx.Response(200, json=answer)

    async def run(self, session_id: str, attempt: int = 1, operation_id: str | None = None) -> dict[str, Any]:
        found = context_for(self.env, dict(PARAMS), attempt=attempt)
        operation = SimpleNamespace(
            **{
                **vars(found.operation),
                "id": operation_id or uuid7(),
                "session_id": session_id,
                "created_at": datetime.now(UTC),
            }
        )
        result: dict[str, Any] = await EXECUTORS[TYPE](replace(found, operation=operation))  # type: ignore[arg-type]
        return result

    async def fails(self, session_id: str, post: Post | None = None, operation_id: str | None = None) -> None:
        """An attempt of `session_id` that failed: with `post` at its `POST`, without one at its first list."""
        if post is None:
            self.lists.append(lost())
        else:
            self.lists.append([])
            self.posts.append(post)
        with pytest.raises(OperationFailed):
            await self.run(session_id, operation_id=operation_id)

    async def kept(self, session_id: str, state: str, result: dict[str, Any] | None = None) -> str:
        """A stored operation of `session_id`; its ID."""
        ident = uuid7()
        async with session(self.env.context.pool) as conn:
            await records.insert(conn, operation_id=ident, session_id=session_id, task_id=uuid7(), wg_id=uuid7(),
                                 org_id=uuid7(), vm_id="vm-00000001", pending_id=uuid7(), op_type=TYPE,
                                 params=dict(PARAMS), requested_at=AT, idempotency_key=None, local_error=None,
                                 actor_id=ALICE)  # fmt: skip
        await self.store(ident, state, result)
        return ident

    async def store(self, operation_id: str, state: str, result: dict[str, Any] | None) -> None:
        async with session(self.env.context.pool) as conn:
            await conn.execute(
                "UPDATE runner.operation SET state = %s, result = %s, updated_at = now() WHERE id = %s",
                (state, None if result is None else Jsonb(result), operation_id),
            )

    async def rows(self, query: str) -> list[Any]:
        async with session(self.env.context.pool) as conn:
            return [row[0] for row in await (await conn.execute(query)).fetchall()]

    async def creators(self) -> list[str]:
        """The sessions whose stored operation is a creation as every reader counts it: without `existing`."""
        return await self.rows(
            "SELECT session_id::text FROM runner.operation WHERE state = 'succeeded'"
            " AND (result->'existing') IS DISTINCT FROM 'true'::jsonb"
        )

    async def outcomes(self) -> list[str]:
        return await self.rows("SELECT outcome FROM runner.creation_post ORDER BY sent_at, id")


@asynccontextmanager
async def world(dsn: str) -> AsyncIterator[World]:
    async with kit_env(dsn, github_url="https://api.mock") as env:
        made = World(env)
        env.context.github_options = GitHubOptions(transport=rest_only(made.handle))
        env.hub.records[(ALICE, "github")] = make_record(github_body())
        await env.add_ck()
        yield made


def adopted(result: dict[str, Any]) -> bool:
    """Somebody else's pull request, decided."""
    return result.get("existing") is True and creations.UNDECIDED not in result


def test_a_pull_request_the_session_opened_before_its_answer_was_lost_is_no_adoption(store_dsn: str) -> None:
    """D-12, CI-02: a retry, or a later operation of the same session after a restart, that finds the pull request an
    earlier `POST` of the session opened answers it without `existing`, so its link is sealed as created. A pull request
    of another account, one opened outside the span of that `POST`, and one the session has as its creation already stay
    `existing`."""

    async def main() -> None:
        async with world(store_dsn) as w:
            mine, start = uuid7(), datetime.now(UTC)
            await w.fails(mine, lost())
            assert await w.outcomes() == ["sent"]
            w.open = [pull(start + timedelta(seconds=1))]
            assert "existing" not in await w.run(mine, attempt=2)
            assert "existing" not in await w.run(mine)
            assert adopted(await w.run(uuid7()))  # another session, which sent nothing
            others = [
                pull(start + timedelta(seconds=1), author=102),
                pull(start - timedelta(seconds=creations.OWN_SKEW_S + 5)),
                pull(start + timedelta(hours=2)),
            ]
            # no time GitHub vouches for
            others += [{**pull(start), "created_at": stamp} for stamp in ("not a time", "2026-12-06T00:00:00", None)]
            for other in others:
                w.open = [other]
                assert adopted(await w.run(mine, attempt=2)), other
            w.open = [pull(start + timedelta(seconds=1))]
            await w.kept(mine, "succeeded", {"number": 7})
            assert adopted(await w.run(mine))

    asyncio.run(main())


def test_a_post_whose_end_was_never_kept_proves_nothing_for_its_own_session(store_dsn: str) -> None:
    """The daemon stopped while the `POST` was on its way: its row has no end. Its session adopts what it finds, and a
    session that lost an answer itself waits for it, for what GitHub created within `creations.SENT_SPAN_S`."""

    async def main() -> None:
        async with world(store_dsn) as w:
            mine, other, start = uuid7(), uuid7(), datetime.now(UTC)
            async with session(w.env.context.pool) as conn:
                await creations.begin(conn, operation_id=uuid7(), session_id=mine, repo="O/R", head="h", base="main")
            w.open = [pull(start + timedelta(seconds=1))]
            assert adopted(await w.run(mine))
            await w.fails(other, lost())
            assert len((await w.run(other, attempt=2))[creations.UNDECIDED]) == 1
            assert adopted(await w.run(mine))

    asyncio.run(main())


@pytest.mark.parametrize("restarted", [False, True], ids=["same-attempt", "after-a-restart"])
def test_an_answer_the_store_did_not_take_makes_no_find_the_session_s_own(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, *, restarted: bool
) -> None:
    """GitHub answered the `POST` with the `422` of a pull request that exists, and the store did not take that end:
    what the session finds then, in the same attempt or with a later operation after a restart, is an adoption. Once
    an answer of the session was lost and that is kept, its find is its own again."""

    async def main() -> None:
        async with world(store_dsn) as w:
            mine, start = uuid7(), datetime.now(UTC)
            end = creations.end

            async def fails(*_args: Any, **_kept: Any) -> None:
                raise OSError("the store is gone")

            monkeypatch.setattr(creations, "end", fails)
            w.open = [pull(start + timedelta(seconds=1))]
            w.lists.append([])
            w.posts.append(httpx.Response(422, json=EXISTS))
            found = await w.run(mine)
            assert await w.rows("SELECT outcome FROM runner.creation_post WHERE ended_at IS NULL") == ["sent"]
            monkeypatch.setattr(creations, "end", end)
            assert adopted(await w.run(mine, attempt=2) if restarted else found)
            await w.fails(mine, lost())
            assert "existing" not in await w.run(mine, attempt=2)

    asyncio.run(main())


@pytest.mark.parametrize("post", [None, httpx.ConnectError("refused")], ids=["list", "connect"])
def test_an_attempt_that_sent_nothing_opened_nothing(store_dsn: str, post: Post | None) -> None:
    """An attempt that failed at its first list, or whose `POST` never left the device, opened no pull request: neither
    the next attempt nor a later operation of the session has one found open as its own."""

    async def main() -> None:
        async with world(store_dsn) as w:
            mine, start = uuid7(), datetime.now(UTC)
            await w.fails(mine, post)
            assert await w.outcomes() == ([] if post is None else ["refused"])
            w.open = [pull(start + timedelta(seconds=1))]
            assert adopted(await w.run(mine, attempt=2))
            assert adopted(await w.run(mine))

    asyncio.run(main())


@pytest.mark.parametrize("state", ["executing", "failed", "duplicate", "rejected", "denied", "expired"])
def test_an_operation_of_another_session_that_sent_nothing_excludes_nothing(store_dsn: str, state: str) -> None:
    async def main() -> None:
        async with world(store_dsn) as w:
            mine, start = uuid7(), datetime.now(UTC)
            await w.kept(uuid7(), state)
            await w.fails(mine, lost())
            w.open = [pull(start + timedelta(seconds=1))]
            assert "existing" not in await w.run(mine, attempt=2)

    asyncio.run(main())


def test_what_an_earlier_post_may_have_opened_stands_whatever_its_operation_opens_later(store_dsn: str) -> None:
    """The `POST` of each of two sessions lost its answer and one pull request is open, so the find of the second is
    undecided. That pull request is closed, and the first session's next attempt opens another one: this says nothing
    about the first, and the second session is not its creator."""

    async def main() -> None:
        async with world(store_dsn) as w:
            first, second, start = uuid7(), uuid7(), datetime.now(UTC)
            running = await w.kept(first, "executing")
            await w.fails(first, lost(), running)
            await w.fails(second, lost())
            w.open = [pull(start + timedelta(seconds=1))]
            found = await w.run(second, attempt=2)
            assert found["existing"] is True
            assert len(found[creations.UNDECIDED]) == 1
            await w.kept(second, "succeeded", found)
            w.open = []
            w.posts.append(httpx.Response(201, json=pull(datetime.now(UTC), number=8)))
            opened = await w.run(first, attempt=2, operation_id=running)
            assert (opened["number"], "existing" in opened) == (8, False)
            await w.store(running, "succeeded", opened)
            async with session(w.env.context.pool) as conn:
                assert await creations.settle(conn) == 0
            assert await w.creators() == [first]
            assert await w.outcomes() == ["sent", "sent", "opened"]

    asyncio.run(main())


@pytest.mark.parametrize(
    ("end", "creator", "decided"),
    [
        (httpx.Response(422, json=EXISTS), "first", True),
        (httpx.Response(201, json=pull(datetime.now(UTC), number=9)), "first", True),
        (httpx.Response(201, json=pull(datetime.now(UTC))), None, True),
        (httpx.Response(502, json={"message": "Bad Gateway"}), None, False),
    ],
    ids=["refused", "another", "it", "lost"],
)
def test_a_find_is_decided_by_the_end_of_the_post_it_waits_for(
    store_dsn: str, end: httpx.Response, creator: str | None, decided: bool
) -> None:
    """The first session opened the pull request and lost the answer; it finds it while the `POST` of the second is on
    its way. The find names that `POST` and is decided the moment its answer is known, by no later poll: the first is
    the creator unless the second opened it, and nobody where that answer is lost as well."""

    async def main() -> None:
        async with world(store_dsn) as w:
            first, second, start = uuid7(), uuid7(), datetime.now(UTC)
            await w.fails(first, lost())
            sent, answered = asyncio.Event(), asyncio.Event()

            async def on_its_way() -> httpx.Response:
                sent.set()
                await answered.wait()
                return end

            w.lists.append([])
            w.posts.append(on_its_way)
            other = asyncio.create_task(w.run(second))
            await asyncio.wait_for(sent.wait(), 10)
            w.open = [pull(start + timedelta(seconds=1))]
            found = await w.run(first, attempt=2)
            assert found["existing"] is True
            assert len(found[creations.UNDECIDED]) == 1
            assert creations.UNDECIDED not in records.stripped(found)  # no answer, event or sealed result names it
            await w.kept(first, "succeeded", found)
            assert await w.creators() == []
            answered.set()
            ended = (await asyncio.gather(other, return_exceptions=True))[0]
            assert await w.creators() == ([first] if creator else [])
            waiting = await w.rows("SELECT result ? 'undecided_by' FROM runner.operation WHERE state = 'succeeded'")
            assert waiting == [not decided]
            if end.status_code == 422:
                assert adopted(ended)  # type: ignore[arg-type]
                assert adopted(await w.run(second, attempt=2))

    asyncio.run(main())


def test_where_both_sessions_lost_an_answer_nobody_is_the_creator(store_dsn: str) -> None:
    """Whoever asks first: each find names the `POST` of the other, and neither is a proof for the other."""

    async def main() -> None:
        async with world(store_dsn) as w:
            first, second, start = uuid7(), uuid7(), datetime.now(UTC)
            for one in (first, second):
                await w.fails(one, lost())
            w.open = [pull(start + timedelta(seconds=1))]
            for one in (first, second, first):
                found = await w.run(one, attempt=2)
                assert (found["existing"], len(found[creations.UNDECIDED])) == (True, 1)
                await w.kept(one, "succeeded", found)
            async with session(w.env.context.pool) as conn:
                assert await creations.settle(conn) == 0
            assert await w.creators() == []

    asyncio.run(main())


@pytest.mark.parametrize("at_once", [True, False], ids=["decided-at-once", "decided-one-by-one"])
def test_two_undecided_finds_of_one_session_become_one_creation(store_dsn: str, *, at_once: bool) -> None:
    """A session finds the pull request twice while another session's `POST`s are on their way, the second find waiting
    for one more of them: whether one call decides both or each its own, the first find alone becomes the creation and
    the second the find of a pull request the session has already."""

    async def main() -> None:
        async with world(store_dsn) as w:
            mine, other, start = uuid7(), uuid7(), datetime.now(UTC)
            await w.fails(mine, lost())
            w.open = [pull(start + timedelta(seconds=1))]
            posts: list[str] = []
            finds: list[str] = []
            for waits in (1, 2):
                running = await w.kept(other, "executing")
                async with session(w.env.context.pool) as conn:
                    posts.append(
                        await creations.begin(
                            conn, operation_id=running, session_id=other, repo="o/r", head="h", base="main"
                        )
                    )
                found = await w.run(mine, attempt=2)
                assert len(found[creations.UNDECIDED]) == waits
                finds.append(await w.kept(mine, "succeeded", found))
            became = 0
            async with session(w.env.context.pool) as conn:
                for post in posts:
                    await creations.end(conn, post, "refused")
                    became += 0 if at_once else await creations.settle(conn)
                became += await creations.settle(conn)
            assert became == 1
            created = await w.rows(
                "SELECT id::text FROM runner.operation WHERE state = 'succeeded' AND NOT result ? 'existing'"
            )
            assert created == finds[:1]
            assert await w.rows("SELECT id FROM runner.operation WHERE result ? 'undecided_by'") == []

    asyncio.run(main())


@pytest.mark.parametrize("first", ["settled", "kept"])
def test_a_find_judged_at_once_and_a_decided_one_become_one_creation(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    """A session has an undecided find; its second find reads no creation of the session yet, then the other session's
    `POST` is refused, and the second find reads only that: it is the creation too. Whether the first find is decided
    before the second one's result is stored or after it, one of them alone stays the creation."""

    async def main() -> None:
        async with world(store_dsn) as w:
            mine, other, start = uuid7(), uuid7(), datetime.now(UTC)
            await w.fails(mine, lost())
            w.open = [pull(start + timedelta(seconds=1))]
            running = await w.kept(other, "executing")
            async with session(w.env.context.pool) as conn:
                post = await creations.begin(
                    conn, operation_id=running, session_id=other, repo="o/r", head="h", base="main"
                )
            early = await w.run(mine, attempt=2)
            assert len(early[creations.UNDECIDED]) == 1
            finds = [await w.kept(mine, "succeeded", early)]
            # between the two reads of `judge`: no creation yet, then the refusal
            monkeypatch.setattr(creations, "CREATED", "SELECT 1 WHERE %(repo)s::text IS NULL")
            async with session(w.env.context.pool) as conn:
                await creations.end(conn, post, "refused")
                if first == "settled":
                    assert await creations.settle(conn) == 1
            late = await w.run(mine, attempt=2)
            assert "existing" not in late
            finds.append(await w.kept(mine, "succeeded", late))
            async with session(w.env.context.pool) as conn, conn.transaction():
                await creations.keep_one(conn, finds[1])  # with the result, as the pipeline stores it
            async with session(w.env.context.pool) as conn:
                assert await creations.settle(conn) == 0
            created = await w.rows(
                "SELECT id::text FROM runner.operation WHERE state = 'succeeded' AND NOT result ? 'existing'"
            )
            assert created == [finds[0 if first == "settled" else 1]]
            assert await w.rows("SELECT id FROM runner.operation WHERE result ? 'undecided_by'") == []

    asyncio.run(main())


async def until_waiting(w: World, count: int = 1) -> None:
    """Return once `count` connections of the test's database wait for a lock."""
    asked = "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
    async with asyncio.timeout(10):
        while (await w.rows(asked))[0] < count:
            await asyncio.sleep(0.002)


@pytest.mark.parametrize("first", ["settled", "kept"])
def test_of_two_that_become_the_creation_at_once_the_later_waits_for_the_earlier(store_dsn: str, first: str) -> None:
    """One transaction decides the session's undecided find, another stores a second find of the same pull request that
    was judged the creation: the one that comes later waits until the earlier one committed (`creations.ARBITER`) and
    then sees its creation, so exactly one stays. Without the lock neither sees the other, and both do."""

    async def main() -> None:
        async with world(store_dsn) as w:
            mine, other = uuid7(), uuid7()
            async with session(w.env.context.pool) as conn:
                post = await creations.begin(
                    conn, operation_id=uuid7(), session_id=other, repo="o/r", head="h", base="main"
                )
                await creations.end(conn, post, "refused")
            found = {"number": 7, "id": 70}
            undecided = {**found, "existing": True, creations.UNDECIDED: [post]}
            early, late = await w.kept(mine, "succeeded", undecided), await w.kept(mine, "executing")

            async def settled(conn: Any) -> None:
                await creations.settle(conn)

            async def kept(conn: Any) -> None:
                await conn.execute(
                    "UPDATE runner.operation SET state = 'succeeded', result = %s WHERE id = %s", (Jsonb(found), late)
                )
                await creations.keep_one(conn, late)

            async def then(change: Callable[[Any], Awaitable[None]]) -> None:
                async with session(w.env.context.pool) as conn, conn.transaction():
                    await change(conn)

            held, waits = (settled, kept) if first == "settled" else (kept, settled)
            async with session(w.env.context.pool) as conn, conn.transaction():
                await held(conn)
                second = asyncio.create_task(then(waits))
                await until_waiting(w)
            await asyncio.wait_for(second, 10)
            created = await w.rows(
                "SELECT id::text FROM runner.operation WHERE state = 'succeeded' AND NOT result ? 'existing'"
            )
            assert created == [early if first == "settled" else late]

    asyncio.run(main())


def test_a_find_stored_while_a_caller_waits_is_left_to_the_next_one(store_dsn: str) -> None:
    """A caller locked the one undecided find and waits for its turn; an older operation stores a second one, which the
    next caller locks before it waits for the first. The first decides only what it locked, so neither waits for the
    other and both finds are decided."""

    async def main() -> None:
        async with world(store_dsn) as w:
            async with session(w.env.context.pool) as conn:
                post = await creations.begin(
                    conn, operation_id=uuid7(), session_id=uuid7(), repo="o/r", head="h", base="main"
                )
                await creations.end(conn, post, "refused")
            waiting = {"existing": True, creations.UNDECIDED: [post]}
            older = await w.kept(uuid7(), "executing")
            await w.kept(uuid7(), "succeeded", {"number": 7, "id": 70, **waiting})

            async def settle() -> int:
                async with session(w.env.context.pool) as conn:
                    return await creations.settle(conn)

            async with session(w.env.context.pool) as conn, conn.transaction():
                await conn.execute(creations.ARBITER)
                first = asyncio.create_task(settle())
                await until_waiting(w)
                await w.store(older, "succeeded", {"number": 8, "id": 80, **waiting})
                second = asyncio.create_task(settle())
                await until_waiting(w, 2)
            assert list(await asyncio.wait_for(asyncio.gather(first, second), 10)) == [1, 1]
            assert len(await w.creators()) == 2

    asyncio.run(main())


def test_only_the_same_pull_request_of_the_same_session_takes_a_creation_back(store_dsn: str) -> None:
    """Another session's creation, one of another ID under the same number (a repository made anew) and one without an
    ID leave a creation as it is."""

    async def main() -> None:
        async with world(store_dsn) as w:
            mine = uuid7()
            await w.kept(uuid7(), "succeeded", {"number": 7, "id": 70})
            await w.kept(mine, "succeeded", {"number": 7, "id": 71})
            await w.kept(mine, "succeeded", {"number": 7})
            await w.kept(mine, "succeeded", {"number": 7, "id": 70, "existing": True})
            for existing in (None, True):  # the first one stays, a second of the same is taken back
                made = await w.kept(mine, "succeeded", {"number": 7, "id": 70})
                async with session(w.env.context.pool) as conn:
                    await creations.keep_one(conn, made)
                found = await w.rows(f"SELECT result->'existing' FROM runner.operation WHERE id = '{made}'")
                assert found == [existing]

    asyncio.run(main())


def test_which_posts_of_another_session_may_have_opened_a_pull_request(store_dsn: str) -> None:
    """One whose answer is missing, or an operation from before the table, unless it ended before GitHub's time or named
    another head; its base does not count. One that opened this pull request decides the find at once: an adoption."""

    async def main() -> None:
        async with world(store_dsn) as w:
            mine, other, start = uuid7(), uuid7(), datetime.now(UTC)
            await w.fails(mine, lost())
            w.open = [pull(start + timedelta(seconds=1))]
            runs, ended = await w.kept(other, "executing"), await w.kept(other, "failed")
            hours, minute = timedelta(hours=2), timedelta(minutes=1)
            base = {"operation_id": ended, "head": "o:h", "base": "main", "sent_at": start, "ended_at": start + minute,
                    "outcome": "sent", "pull_id": None}  # fmt: skip
            cases: list[tuple[dict[str, Any], str]] = [
                ({}, "undecided"),
                ({"outcome": "unknown"}, "undecided"),
                ({"operation_id": runs, "sent_at": start - hours, "ended_at": None}, "undecided"),
                ({"outcome": "opened", "pull_id": 70}, "adopted"),
                ({"outcome": "opened", "pull_id": 71}, "own"),
                ({"outcome": "refused"}, "own"),
                ({"head": "o:other"}, "own"),
                ({"head": "fork:h"}, "own"),
                ({"base": "other"}, "undecided"),  # the base of an open pull request can be changed
                ({"base": "other", "outcome": "opened", "pull_id": 70}, "adopted"),
                ({"base": "other", "outcome": "opened", "pull_id": 71}, "own"),
                ({"base": "other", "outcome": "refused"}, "own"),
                ({"sent_at": start - hours, "ended_at": start - hours + minute}, "own"),
                ({"sent_at": start + hours, "ended_at": start + hours + minute}, "own"),
            ]
            for changes, expected in cases:
                row = {**base, **changes, "id": uuid7(), "session_id": other}
                async with session(w.env.context.pool) as conn:
                    await conn.execute("DELETE FROM runner.creation_post WHERE session_id = %s", (other,))
                    await conn.execute(
                        "INSERT INTO runner.creation_post (id, operation_id, session_id, repo, head, base, sent_at,"
                        " ended_at, outcome, pull_id) VALUES (%(id)s, %(operation_id)s, %(session_id)s, 'o/r',"
                        " %(head)s, %(base)s, %(sent_at)s, %(ended_at)s, %(outcome)s, %(pull_id)s)",
                        row,
                    )
                found = await w.run(mine, attempt=2)
                if expected == "undecided":
                    assert found[creations.UNDECIDED] == [row["id"]], changes
                elif expected == "adopted":
                    assert adopted(found), changes
                else:
                    assert "existing" not in found, changes

    asyncio.run(main())


def test_a_pull_request_found_after_a_422_is_judged_by_the_earlier_posts(store_dsn: str) -> None:
    """The `422` of a pull request that exists answers the attempt's own `POST`, which created nothing: only an earlier
    `POST` of the session whose answer was lost makes what it finds then its own."""

    async def main() -> None:
        async with world(store_dsn) as w:
            start = datetime.now(UTC)
            w.open = [pull(start + timedelta(seconds=1))]
            for lost_before in (False, True):
                mine = uuid7()
                if lost_before:
                    await w.fails(mine, lost())
                w.lists.append([])
                w.posts.append(httpx.Response(422, json=EXISTS))
                found = await w.run(mine, attempt=2)
                assert ("existing" not in found) is lost_before

    asyncio.run(main())


@pytest.mark.parametrize(
    ("error", "nothing"),
    [
        (GitHubError("unprocessable", status=422), True),
        (GitHubError("forbidden", status=403), True),
        (GitHubError("not_found", status=404), True),
        (GitHubError("rate_limited", status=429, retryable=True), True),
        (GitHubError("invalid_response", status=400), True),
        (GitHubError("unreachable", retryable=True, cause="ConnectTimeout"), True),
        (GitHubError("unreachable", retryable=True, cause="ReadTimeout"), False),
        (GitHubError("unreachable", retryable=True, cause="RemoteProtocolError"), False),
        (GitHubError("unreachable", retryable=True), False),
        (GitHubError("server_error", status=502, retryable=True), False),
        (GitHubError("invalid_response", status=201), False),
        (GitHubError("invalid_response"), False),
    ],
)
def test_which_failure_of_a_post_proves_that_it_opened_nothing(error: GitHubError, nothing: bool) -> None:
    assert pulls._opened_nothing(error) is nothing


def test_the_head_is_kept_as_github_labels_it() -> None:
    assert creations.label("Octo-Org/Hello", "fix/A") == "octo-org:fix/A"
    assert creations.label("Octo-Org/Hello", "Fork-Owner:fix/A") == "fork-owner:fix/A"
