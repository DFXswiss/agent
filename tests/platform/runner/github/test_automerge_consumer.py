"""The auto-merge reads are their own consumer (incident of 2026-12-15, `agent_runner.github.automerge`, "Consumer"):
the round's facts reads are the background work `auto_merge` (`watch._auto_merge`), and an attempt is
`auto_merge_attempt` in the read lane without a session, one of `quota.UNFRESH_KINDS`.

On 2026-12-15 the App installation's `core` budget (7 850 an hour) was used up twice. The watch read the facts of
every auto-merge candidate after the link's round had reset its type of work, so the meter counted them as `other`
and the scheduler held them only at the reads' floor, never at the background floor. Red on the old state: the reads
ran as `other` in the read lane.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_runner.github import automerge, checks_rule, merge, migration_numbers, quota, review_rule, watch
from agent_runner.github.client import GitHubClient, RateGate
from tests.platform.runner.github.test_automerge import (
    ATTEMPT,
    HEAD,
    ORDER,
    REPO,
    SESSION,
    TARGET,
    Merger,
    with_env,
)

LOCKED = [False]
"""Whether `github.merge`'s lock of the base is held now (`attempt_world`)."""


def attempt_world(monkeypatch: pytest.MonkeyPatch, on_read: Any) -> Merger:
    """The merge account's client whose read of the pull request under the lock (`automerge.still`) calls
    `on_read(under the lock)`, with `github.merge`'s lock watched and the rules of every merge that are proved in
    their own tests passing."""
    merger = Merger()
    merger.install(monkeypatch)
    locked = LOCKED
    locked[0] = False
    real_still = automerge.still

    def still(pull: Any, attempt: Any, base_ref: str) -> bool:
        on_read(locked[0])
        return real_still(pull, attempt, base_ref)

    monkeypatch.setattr(automerge, "still", still)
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


def test_an_attempt_under_the_lock_does_not_wait_at_the_background_floor(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the budget below the background floor (40 %) and above the read floor (15 %), a read of the round's
    `auto_merge` work waits until the reset, but the attempt's read under `github.merge`'s lock goes at once:
    `carry_out` runs in the read lane without a session, also inside the watch's `auto_merge` work
    (`watch._auto_merge`), and gives that back afterwards. Red with the attempt in the background lane: its read would
    hold the base's lock until the reset. (The device reads no facts any more, ADR-1316 P5: the round's read here is one
    of its other reads of the link, for example the settling of an outcome.)"""
    now = 1_000_000.0
    budget = quota.Budget(limit=100, remaining=30, reset=now + 1800)  # 30 %: between the two floors
    held: list[tuple[bool, str, str | None, float | None]] = []

    def on_read(locked: bool) -> None:
        kind, session = quota.CALLER.get()
        held.append((locked, kind, session, budget.hold(quota.lane_of("GET", kind), session, now)))

    merger = attempt_world(monkeypatch, on_read)

    async def body(env: Any) -> None:
        env.desired = None  # a hub that names no release branches (`merge_release.release_names`)
        caller = quota.CALLER.set((automerge.KIND, SESSION))  # as `watch._auto_merge` sets it for the whole item
        try:
            on_read(LOCKED[0])  # a read of the round's `auto_merge` work
            assert await automerge.carry_out(env, TARGET, ORDER, ATTEMPT) == automerge.MERGED
            assert quota.CALLER.get() == (automerge.KIND, SESSION)  # given back after the attempt
        finally:
            quota.CALLER.reset(caller)

    with_env(store_dsn, body)
    assert held == [
        (False, automerge.KIND, SESSION, 1800.0),  # the round's read waits for the reset
        (True, automerge.ATTEMPT_KIND, None, None),  # the attempt's read under the lock goes now
    ]
    assert merger.puts() == [{"sha": HEAD, "merge_method": "merge"}]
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


def test_an_attempt_asks_github_for_an_answer_the_round_takes_fresh() -> None:
    """Through the real client: a kept answer of the checks of the head, fresh for the round's `auto_merge` reads, is
    asked for again by a read of the attempt (`ATTEMPT_KIND`), as the meter's outcomes show."""
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(200, json={"sha": HEAD, "statuses": []}, headers={"ETag": '"a"'})

    meter = quota.Meter()

    async def body() -> None:
        async def sleep(seconds: float) -> None:
            return None

        client = GitHubClient(
            api_url="https://api.github.test",
            web_url="https://github.test",
            token="t",
            wall=lambda: 1_000_000.0,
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


def replace_link(link: Any, auto_merge: object) -> Any:
    return SimpleNamespace(**{**vars(link), "auto_merge": auto_merge})


def test_the_auto_merge_reads_are_their_own_background_consumer(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, str | None]] = []

    async def item(env: Any, target: Any, raw: object, heads: Any = None) -> dict[str, Any]:
        seen.append(quota.CALLER.get())
        if raw == "fails":
            raise RuntimeError("records")
        return {"attempt": None}

    monkeypatch.setattr(automerge, "item", item)
    lines: list[str] = []
    env: Any = SimpleNamespace(log=lines.append, context=SimpleNamespace())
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
        assert await watch._auto_merge(env, link) == {"attempt": None}
        assert await watch._auto_merge(env, replace_link(link, "fails")) == {"facts": None, "attempt": None}

    asyncio.run(body())
    assert seen == [(automerge.KIND, SESSION)] * 2
    assert quota.CALLER.get() == ("other", None)  # the type of work ends with the call, also after a failure
    assert lines == [f"auto_merge_failed session_id={SESSION} error=RuntimeError"]
    assert automerge.KIND in quota.BACKGROUND_KINDS
    assert quota.lane_of("GET", automerge.KIND) == "background"
    assert quota.lane_of("PUT", automerge.KIND) == "write"


def test_the_auto_merge_reads_count_for_no_sessions_fair_share() -> None:
    """Background work done for a session is not the session's own (`quota.Budget.spend`): the auto-merge reads never
    use up the fair share of the session whose link they read."""
    budget = quota.Budget(limit=100, remaining=50, reset=2_000_000.0)
    budget.spend(automerge.KIND, SESSION, quota.lane_of("GET", automerge.KIND))
    assert budget.spent == {}
    assert budget.counted == {"background": 1}
