"""The facts of an auto-merge candidate are read again only when something they rest on changed (incident of
2026-12-15, `agent_runner.github.automerge`, "Kept facts"), and their reads are the consumer `auto_merge` in the
background lane (`quota.BACKGROUND_KINDS`, `watch._auto_merge`).

On 2026-12-15 the App installation's `core` budget (7 850 an hour) was used up twice. The watch read every fact of
every auto-merge candidate in every round of the keeper's tick (two minutes) - some thirty requests each - after the
link's round had reset its type of work, so the meter counted them as `other` and the scheduler held them only at the
reads' floor, never at the background floor. Red on the old state: every round read every fact, the reads ran as
`other` in the read lane, and no kept facts were counted.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.github import automerge, checks_rule, merge, migration_numbers, quota, review_rule, watch
from tests.platform.runner.github.test_automerge import (
    ATTEMPT,
    HEAD,
    MERGE,
    ORDER,
    REPO,
    SESSION,
    TARGET,
    Merger,
    pull_data,
    read_as,
    with_env,
)

OWNER = REPO.split("/")[0].lower()
PULL = ("GET", f"/repos/{REPO}/pulls/5")
PATH = f"/repos/{REPO.lower()}"


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def live_merger(monkeypatch: pytest.MonkeyPatch, *, live: bool = True) -> tuple[Merger, Clock, list[int]]:
    """The merge account's client with the daemon's response cache, meter and clock; `read_facts` counts its reads."""
    merger = Merger()
    merger.install(monkeypatch)
    clock = Clock()
    client: Any = merger.client
    client.cache = quota.ResponseCache()
    client.meter = quota.Meter()
    client.wall = clock
    if live:
        client.cache.set_live([OWNER], clock.now + 10 * quota.FRESH_LIVE_S)
    reads: list[int] = []

    async def read_facts(client: Any, *, pool: Any, settings: Any, target: Any, order: Any, gate: Any) -> Any:
        reads.append(1)
        return read_as()

    monkeypatch.setattr(automerge, "read_facts", read_facts)
    return merger, clock, reads


def daemon(merger: Merger) -> Any:
    """The merge account's client with what `live_merger` gave it (its cache, meter and clock)."""
    return merger.client


def env_of() -> Any:
    lines: list[str] = []
    return SimpleNamespace(context=SimpleNamespace(pool="pool"), log=lines.append, lines=lines)


def test_an_unchanged_head_is_not_read_again_while_the_webhooks_are_live(monkeypatch: pytest.MonkeyPatch) -> None:
    merger, _clock, reads = live_merger(monkeypatch)
    env = env_of()

    async def body() -> None:
        first = await automerge.facts_of(env, TARGET, ORDER)
        again = await automerge.facts_of(env, TARGET, ORDER)
        assert first is not None
        assert again is not None
        assert {**again.facts, "head_at": None} == {**first.facts, "head_at": None}
        assert (again.head_sha, again.base_ref) == (first.head_sha, first.base_ref)
        assert len(reads) == 1
        assert daemon(merger).meter.webhooks == {automerge.KEPT_WHAT: 1}
        # each round still asks for the pull request itself (a conditional read GitHub answers `304`, not counted)
        assert merger.client.paths("GET").count(PULL[1]) == 2

    asyncio.run(body())


def test_every_change_the_facts_rest_on_reads_them_again(monkeypatch: pytest.MonkeyPatch) -> None:
    merger, _clock, reads = live_merger(monkeypatch)
    env = env_of()
    cache: quota.ResponseCache = daemon(merger).cache
    other = replace(ORDER, checks=("e2e",))

    async def body() -> None:
        await automerge.facts_of(env, TARGET, ORDER)
        assert len(reads) == 1
        cache.touch(PATH, f"sha:{HEAD}")  # a check run, check suite, workflow run or status of the head (webhook)
        await automerge.facts_of(env, TARGET, ORDER)
        assert len(reads) == 2
        cache.touch(PATH, f"sha:{MERGE}")  # the same of GitHub's merge commit
        await automerge.facts_of(env, TARGET, ORDER)
        assert len(reads) == 3
        cache.touch(PATH)  # a push to any branch of the repository (the base, the default branch's trusted files)
        await automerge.facts_of(env, TARGET, ORDER)
        assert len(reads) == 4
        cache.written(PATH)  # a write of this daemon to the repository
        await automerge.facts_of(env, TARGET, ORDER)
        assert len(reads) == 5
        merger.client.routes[PULL] = pull_data(mergeable_state="blocked")  # a comment, a review, a label, a state
        await automerge.facts_of(env, TARGET, ORDER)
        assert len(reads) == 6
        await automerge.facts_of(env, TARGET, other)  # another order of the hub
        assert len(reads) == 7
        merger.settings = replace(merger.settings, repositories=frozenset({REPO.lower()}))  # the workgroup's settings
        await automerge.facts_of(env, TARGET, other)
        assert len(reads) == 8
        cache.touch(PATH, f"sha:{'d' * 40}")  # a commit the facts do not rest on
        await automerge.facts_of(env, TARGET, other)
        assert len(reads) == 8

    asyncio.run(body())


def test_the_kept_facts_are_read_again_after_the_fresh_window_of_live_webhooks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _merger, clock, reads = live_merger(monkeypatch)
    env = env_of()

    async def body() -> None:
        await automerge.facts_of(env, TARGET, ORDER)
        clock.now += quota.FRESH_LIVE_S - 1
        await automerge.facts_of(env, TARGET, ORDER)
        assert len(reads) == 1
        clock.now += 1  # the slow fallback for a delivery that never came (ADR-798 A1)
        await automerge.facts_of(env, TARGET, ORDER)
        assert len(reads) == 2

    asyncio.run(body())


def test_without_live_webhooks_every_round_reads_the_facts(monkeypatch: pytest.MonkeyPatch) -> None:
    merger, _clock, reads = live_merger(monkeypatch, live=False)
    env = env_of()

    async def body() -> None:
        for _ in range(3):
            assert await automerge.facts_of(env, TARGET, ORDER) == read_as()
        assert len(reads) == 3
        assert daemon(merger).meter.webhooks == {}
        assert merger.client.paths("GET").count(PULL[1]) == 0  # no read of its own: the round reads as before
        assert TARGET.key not in automerge._kept(env.context)

    asyncio.run(body())


def test_failed_facts_are_never_reported_from_the_kept_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    merger, _clock, _reads = live_merger(monkeypatch)
    env = env_of()
    answers: list[Any] = [read_as(), automerge.Unread("x"), read_as()]

    async def read_facts(client: Any, *, pool: Any, settings: Any, target: Any, order: Any, gate: Any) -> Any:
        found = answers.pop(0)
        if isinstance(found, BaseException):
            raise found
        return found

    monkeypatch.setattr(automerge, "read_facts", read_facts)

    async def body() -> None:
        assert await automerge.facts_of(env, TARGET, ORDER) == read_as()
        merger.client.routes[PULL] = RuntimeError("unreachable")
        assert await automerge.facts_of(env, TARGET, ORDER) is None  # the pull request does not read: no facts
        merger.client.routes[PULL] = pull_data(mergeable_state="blocked")
        assert await automerge.facts_of(env, TARGET, ORDER) is None  # changed, and its read fails: no facts
        assert await automerge.facts_of(env, TARGET, ORDER) == read_as()
        assert answers == []
        assert env.lines == [
            f"runner.github auto_merge unread session_id={SESSION} error=RuntimeError",
            f"runner.github auto_merge unread session_id={SESSION} error=Unread",
        ]

    asyncio.run(body())


def test_kept_facts_carry_the_time_of_the_round_when_their_head_at_was_a_read_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`head_at` is the time of the read when GitHub names no push time (`head_time`); kept, it would let a quiet time
    pass that the module docstring keeps closed, so kept facts carry the time of the round instead."""
    merger, _clock, _reads = live_merger(monkeypatch)
    env = env_of()
    head_ats = ["2099-01-01T00:00:00.000Z", "2026-12-11T10:00:00.000Z"]

    async def read_facts(client: Any, *, pool: Any, settings: Any, target: Any, order: Any, gate: Any) -> Any:
        found = read_as()
        return replace(found, facts={**found.facts, "head_at": head_ats.pop(0)})

    monkeypatch.setattr(automerge, "read_facts", read_facts)

    async def body() -> None:
        first = await automerge.facts_of(env, TARGET, ORDER)
        kept = await automerge.facts_of(env, TARGET, ORDER)
        assert first is not None
        assert kept is not None
        assert first.facts["head_at"] == "2099-01-01T00:00:00.000Z"
        assert kept.facts["head_at"] != first.facts["head_at"]  # a time after the read began is the read's own
        assert {**kept.facts, "head_at": None} == {**first.facts, "head_at": None}
        daemon(merger).cache.touch(PATH)
        pushed = await automerge.facts_of(env, TARGET, ORDER)
        again = await automerge.facts_of(env, TARGET, ORDER)
        assert pushed is not None
        assert again is not None
        assert again.facts["head_at"] == pushed.facts["head_at"] == "2026-12-11T10:00:00.000Z"  # a push time stays

    asyncio.run(body())


def test_forget_drops_the_kept_facts_of_a_link(monkeypatch: pytest.MonkeyPatch) -> None:
    """`forget` drops the kept facts of a link, so its next read reads the facts in full, not the kept ones."""
    merger, _clock, reads = live_merger(monkeypatch)
    env = env_of()

    async def body() -> None:
        await automerge.facts_of(env, TARGET, ORDER)
        assert TARGET.key in automerge._kept(env.context)
        automerge.forget(env.context, TARGET)
        assert TARGET.key not in automerge._kept(env.context)
        await automerge.facts_of(env, TARGET, ORDER)
        assert len(reads) == 2
        automerge.forget(SimpleNamespace(), TARGET)  # a daemon that kept nothing yet
        automerge.forget(None, TARGET)

    asyncio.run(body())


def attempt_world(monkeypatch: pytest.MonkeyPatch, on_read: Any) -> Merger:
    """A live merger whose `read_facts` calls `on_read(under the lock)`, with `github.merge`'s lock watched and the
    rules of every merge that are proved in their own tests passing."""
    merger, _clock, _reads = live_merger(monkeypatch)
    locked = [False]

    async def read_facts(client: Any, *, pool: Any, settings: Any, target: Any, order: Any, gate: Any) -> Any:
        on_read(locked[0])
        return read_as()

    monkeypatch.setattr(automerge, "read_facts", read_facts)
    serialised = merge.serialised

    @asynccontextmanager
    async def watched(pool: Any, key: str, base_ref: str) -> AsyncIterator[None]:
        async with serialised(pool, key, base_ref):
            locked[0] = True
            try:
                yield
            finally:
                locked[0] = False

    monkeypatch.setattr(merge, "serialised", watched)

    async def passes(*args: Any, **kwargs: Any) -> None:
        return None

    # the review rule and the light-check rule of every merge are proved in their own tests
    monkeypatch.setattr(review_rule, "refusal", passes)
    monkeypatch.setattr(checks_rule, "refusal", passes)

    async def declared(client: Any, repo: str, ref: str) -> tuple[Any, ...]:
        return ("runner",)

    monkeypatch.setattr(migration_numbers, "read_series", declared)
    return merger


def test_an_attempt_reads_the_facts_in_full_under_the_lock(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """An attempt never merges on kept facts: `_carried` forgets them under `github.merge`'s lock, so the default
    reader of `carry_out` (`facts_of`) reads the facts in full there, although the round kept them a moment before
    and nothing they rest on changed. Red without the `forget` in `_carried`: the read under the lock reports the
    kept facts and counts one more `auto_merge_kept`."""
    reads: list[bool] = []
    merger = attempt_world(monkeypatch, reads.append)

    async def body(env: Any) -> None:
        assert await automerge.facts_of(env, TARGET, ORDER) == read_as()
        assert await automerge.facts_of(env, TARGET, ORDER) is not None  # the round's kept facts
        assert reads == [False]
        assert daemon(merger).meter.webhooks == {automerge.KEPT_WHAT: 1}
        assert await automerge.carry_out(env, TARGET, ORDER, ATTEMPT) == automerge.MERGED  # the default reader
        assert reads == [False, True]  # read in full, under the lock
        assert daemon(merger).meter.webhooks == {automerge.KEPT_WHAT: 1}  # no kept facts for the attempt
        assert merger.puts() == [{"sha": HEAD, "merge_method": "merge"}]

    with_env(store_dsn, body)


def test_an_attempt_under_the_lock_does_not_wait_at_the_background_floor(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the budget below the background floor (40 %) and above the read floor (15 %), the round's facts read waits
    until the reset, but the attempt's read under `github.merge`'s lock goes at once: `carry_out` runs in the read
    lane without a session, also inside the watch's `auto_merge` work (`watch._auto_merge`), and gives that back
    afterwards. Red with the attempt in the background lane: its read would hold the base's lock until the reset."""
    now = 1_000_000.0
    budget = quota.Budget(limit=100, remaining=30, reset=now + 1800)  # 30 %: between the two floors
    held: list[tuple[bool, str, str | None, float | None]] = []

    def on_read(locked: bool) -> None:
        kind, session = quota.CALLER.get()
        held.append((locked, kind, session, budget.hold(quota.lane_of("GET", kind), session, now)))

    attempt_world(monkeypatch, on_read)

    async def body(env: Any) -> None:
        caller = quota.CALLER.set((automerge.KIND, SESSION))  # as `watch._auto_merge` sets it for the whole item
        try:
            await automerge.facts_of(env, TARGET, ORDER)  # the round's read
            assert await automerge.carry_out(env, TARGET, ORDER, ATTEMPT) == automerge.MERGED
            assert quota.CALLER.get() == (automerge.KIND, SESSION)  # given back after the attempt
        finally:
            quota.CALLER.reset(caller)

    with_env(store_dsn, body)
    assert held == [
        (False, automerge.KIND, SESSION, 1800.0),  # the round's read waits for the reset
        (True, automerge.ATTEMPT_KIND, None, None),  # the attempt's read under the lock goes now
    ]
    assert automerge.ATTEMPT_KIND not in quota.BACKGROUND_KINDS
    assert automerge.ATTEMPT_KIND not in quota.WRITE_KINDS


def test_the_reads_of_an_attempt_always_ask_github() -> None:
    """An attempt reads the gates of a merge as they are now, like `github.merge` (`quota.UNFRESH_KINDS`): no fresh
    answer of the repository or of the checks of a commit, also while the owner's webhooks are live; the round's reads
    keep their fresh windows."""
    checks = f"/repos/{REPO}/commits/{HEAD}/check-runs"
    status = f"/repos/{REPO}/commits/{HEAD}/status"
    assert automerge.ATTEMPT_KIND in quota.UNFRESH_KINDS
    for path in (f"/repos/{REPO}", checks, status):
        for live in (False, True):
            assert quota.fresh_for("GET", path, automerge.ATTEMPT_KIND, live=live) == 0.0
            assert quota.fresh_for("GET", path, "github.merge", live=live) == 0.0
            assert quota.fresh_for("GET", path, automerge.KIND, live=live) > 0.0


def test_an_attempt_asks_github_for_a_kept_answer_the_round_takes_fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    """Through the real client: a kept answer of the checks of the head, fresh for the round's `auto_merge` reads, is
    asked for again by a read of the attempt (`ATTEMPT_KIND`), as the meter's outcomes show."""
    import httpx  # noqa: PLC0415 - only this test drives the real client

    from agent_runner.github.client import GitHubClient, RateGate  # noqa: PLC0415

    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(200, json={"sha": HEAD, "statuses": []}, headers={"ETag": '"a"'})

    clock = Clock()
    meter = quota.Meter()

    async def body() -> None:
        async def sleep(seconds: float) -> None:
            return None

        client = GitHubClient(
            api_url="https://api.github.test",
            web_url="https://github.test",
            token="t",
            wall=clock,
            sleep=sleep,
            gate=RateGate(),
            transport=httpx.MockTransport(answer),
            meter=meter,
            cache=quota.ResponseCache(),
            fresh=True,
        )
        path = f"/repos/{REPO}/commits/{HEAD}/status"
        try:
            for kind in (automerge.KIND, automerge.KIND, automerge.ATTEMPT_KIND):
                caller = quota.CALLER.set((kind, None))
                try:
                    await client.request("GET", path)
                finally:
                    quota.CALLER.reset(caller)
        finally:
            await client.aclose()

    asyncio.run(body())
    assert len(asked) == 2  # the round's second read was fresh; the attempt asked GitHub
    outcomes = {(kind, outcome) for (kind, _endpoint, outcome) in meter.calls}
    assert (automerge.KIND, "fresh") in outcomes
    assert all(outcome != "fresh" for kind, outcome in outcomes if kind == automerge.ATTEMPT_KIND)


def test_kept_facts_are_pruned_to_the_links_of_the_round() -> None:
    context = SimpleNamespace()
    automerge.prune(context, set())  # nothing kept yet: nothing to prune
    kept = automerge._kept(context)
    kept[TARGET.key] = automerge.Kept("s", read_as(), 0.0, datetime.now(UTC))
    kept[("other", 1, "t")] = automerge.Kept("s", read_as(), 0.0, datetime.now(UTC))
    automerge.prune(context, {TARGET.key})
    assert set(automerge._kept(context)) == {TARGET.key}


def test_the_auto_merge_reads_are_their_own_background_consumer(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, str | None]] = []

    async def item(env: Any, target: Any, raw: object) -> dict[str, Any]:
        seen.append(quota.CALLER.get())
        if raw == "fails":
            raise RuntimeError("records")
        return {"facts": None, "attempt": None}

    monkeypatch.setattr(automerge, "item", item)
    lines: list[str] = []
    env: Any = SimpleNamespace(log=lines.append)
    monkeypatch.setattr(watch, "_line", lambda env, text: lines.append(text))
    link: Any = SimpleNamespace(
        wg_id=TARGET.wg_id,
        epoch=TARGET.epoch,
        tag=TARGET.tag,
        task_id=TARGET.task_id,
        session_id=SESSION,
        repo=REPO,
        number=5,
        merge_keys=TARGET.keys,
        auto_merge={},
    )

    async def body() -> None:
        assert await watch._auto_merge(env, link) == {"facts": None, "attempt": None}
        assert await watch._auto_merge(env, replace_link(link, "fails")) == {"facts": None, "attempt": None}

    asyncio.run(body())
    assert seen == [(automerge.KIND, SESSION)] * 2
    assert quota.CALLER.get() == ("other", None)  # the type of work ends with the call, also after a failure
    assert lines == [f"auto_merge_failed session_id={SESSION} error=RuntimeError"]
    assert automerge.KIND in quota.BACKGROUND_KINDS
    assert quota.lane_of("GET", automerge.KIND) == "background"
    assert quota.lane_of("PUT", automerge.KIND) == "write"


def replace_link(link: Any, auto_merge: object) -> Any:
    return SimpleNamespace(**{**vars(link), "auto_merge": auto_merge})


def test_the_auto_merge_reads_count_for_no_sessions_fair_share() -> None:
    """Background work done for a session is not the session's own (`quota.Budget.spend`): the auto-merge reads never
    use up the fair share of the session whose link they read."""
    budget = quota.Budget(limit=100, remaining=50, reset=2_000_000.0)
    budget.spend(automerge.KIND, SESSION, quota.lane_of("GET", automerge.KIND))
    assert budget.spent == {}
    assert budget.counted == {"background": 1}
