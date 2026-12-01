"""U-RUN-model (ADR-081 section 3): a burst of starts between two quota readings spreads over the files of the
operator's pool with room - the bindings since the last reading and the other bound sessions count towards a file's
estimated load; a full file takes nothing, a single file with room takes every start, and the exclusions (used up,
blocked, deferred, a refused model - HOT-26) are those of before."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from agent_runner.model import exhaustion, limits, operator
from agent_runner.model.limits import EXHAUSTED, Limit
from agent_runner.model.operator import Pool
from agent_runner.quota.reader import Reading

from .fallback_kit import AT, HOUR, T0
from .kit import Env
from .test_operator import ORG, make, pool_dir, put, token
from .test_operator_limits import install, run

FREE = {"a": 98.0, "b": 76.0, "c": 60.0, "d": 51.0, "e": 48.0}
"""A pool of five files: per file the share of its fullest window that is free."""


def session(n: int) -> str:
    return f"01930005-0000-7000-8000-{n:012d}"


def files(tmp_path: Path, names: list[str]) -> Path:
    directory = pool_dir(tmp_path)
    for n, name in enumerate(names, start=1):
        put(directory, name, token(n))
    return directory


def measured(pool: Pool, free: dict[str, float]) -> None:
    for name, room in free.items():
        pool.measure(name, 100.0 - room)


async def burst(env: Env, pool: Pool, starts: int, model: str | None = None) -> Counter[str]:
    """`starts` new sessions within a few minutes, each bound to the file `pick` chose (no reading in between)."""
    chosen: Counter[str] = Counter()
    for n in range(1, starts + 1):
        pool.clock.now += 20  # type: ignore[attr-defined]
        found = await operator.pick(env.context, ORG, model)
        assert found is not None
        await operator.bind(env.context, pool, session(n), found[0])
        chosen[found[0]] += 1
    return chosen


def test_eleven_starts_of_the_morning_spread_over_several_files(store_dsn: str, tmp_path: Path) -> None:
    async def body(env: Env) -> None:
        pool = install(env, files(tmp_path, list(FREE)))
        await operator.load(env.context, pool)
        measured(pool, FREE)
        chosen = await burst(env, pool, 11)
        # before: {"a": 11}; now the levels fill up like water (used 2, 24, 40, 49, 52 + 10 per start)
        assert chosen == {"a": 5, "b": 3, "c": 2, "d": 1}

    run(store_dsn, body)


def test_a_single_file_with_room_takes_every_start(store_dsn: str, tmp_path: Path) -> None:
    async def body(env: Env) -> None:
        pool = install(env, files(tmp_path, list(FREE)))
        await operator.load(env.context, pool)
        measured(pool, FREE)
        for name in ("a", "b", "c", "d"):  # a full five-hour window: 0 % free, used up until its reset
            await limits.mark(env.context, Limit(limits.operator_key(name), EXHAUSTED, AT + HOUR, True, T0))
        assert await burst(env, pool, 11) == {"e": 11}  # no cap: the estimate never excludes a file

    run(store_dsn, body)


def test_a_reading_with_a_full_five_hour_window_takes_the_file_out(store_dsn: str, tmp_path: Path) -> None:
    async def body(env: Env) -> None:
        pool = install(env, files(tmp_path, ["a", "b"]))
        await operator.load(env.context, pool)
        pool.scan()
        measured(pool, {"b": 40.0})
        windows = ({"window": "five_hour", "used_percent": 100, "resets_at": "2026-11-30T12:00:00Z"},)
        reading = Reading(readable=True, windows=windows, fetched_at=T0)
        exhaustion.note_quota(env.context, limits.operator_key("a"), reading)
        await limits.apply(env.context, limits.operator_key("a"), reading)
        assert pool.state("a") == operator.EXHAUSTED
        assert await burst(env, pool, 5) == {"b": 5}

    run(store_dsn, body)


def test_a_file_without_a_reading_takes_its_share_of_a_burst(store_dsn: str, tmp_path: Path) -> None:
    async def body(env: Env) -> None:
        pool = install(env, files(tmp_path, ["a", "b", "x"]))
        await operator.load(env.context, pool)
        pool.scan()
        measured(pool, {"a": 90.0, "b": 70.0})  # used 10 and 30
        # `x` cannot be read (the usage endpoint refused its token): no figure, the mean of the others (20) instead
        exhaustion.note_quota(env.context, limits.operator_key("x"), Reading(readable=False, fetched_at=T0))
        assert "x" not in pool.quota
        assert pool.load("x") == 20.0
        chosen = await burst(env, pool, 6)
        # levels: a 10 -> 20 -> 30 -> 40, x 20 -> 30, b 30 -> 40; the unreadable file is no last resort
        assert chosen == {"a": 3, "x": 2, "b": 1}
        assert pool.load("x") == 20.0 + 2 * operator.START_SHARE

    run(store_dsn, body)


def test_a_new_reading_replaces_the_estimate(tmp_path: Path) -> None:
    pool = make(files(tmp_path, ["a", "b"]))
    pool.scan()
    measured(pool, {"a": 90.0, "b": 80.0})
    for n in range(3):  # three sessions bound to `a` since its reading
        pool.clock.now += 1  # type: ignore[attr-defined]
        pool.bindings[session(n)] = "a"
        pool.bound_at[session(n)] = pool.clock()
    assert pool.load("a") == 10.0 + 3 * operator.START_SHARE
    assert pool.choose() == "b"
    pool.clock.now += 1  # type: ignore[attr-defined]
    pool.measure("a", 12.0)  # the figure contains them now: they count as live sessions
    assert pool.load("a") == 12.0 + 3 * operator.LIVE_SHARE
    assert pool.choose() == "a"
    pool.measure("a", None)  # no longer readable: the mean of the others (`b`: 20), its sessions count in full
    assert pool.load("a") == 20.0 + 3 * operator.START_SHARE
    assert pool.choose() == "b"
    pool.measure("b", None)  # no reading anywhere: from 0, the sessions alone decide
    assert pool.load("b") == 0.0
    assert pool.choose() == "b"


def test_live_sessions_count_a_binding_of_the_store_is_older_than_any_reading(tmp_path: Path) -> None:
    pool = make(files(tmp_path, ["a", "b"]))
    pool.scan()
    measured(pool, {"a": 70.0, "b": 72.0})  # used 30 and 28
    pool.bindings = {session(n): "b" for n in range(2)}  # loaded from the store: no binding time
    assert pool.load("b") == 28.0 + 2 * operator.LIVE_SHARE
    assert pool.choose() == "a"


def test_the_exclusions_are_unchanged(tmp_path: Path) -> None:
    pool = make(files(tmp_path, ["a", "b", "c", "d", "e"]))
    pool.scan()
    measured(pool, {"a": 98.0, "b": 76.0, "c": 60.0, "d": 51.0, "e": 48.0})
    used_up = {"a"}
    pool.exhausted = lambda name: name in used_up
    held = pool.current("b")
    assert held is not None
    pool.blocked["b"] = held[1]
    pool.deferred["c"] = pool.clock() + operator.DEFER_S
    pool.refuses = lambda name, model: name == "d" and model == "claude-opus-5-5"  # HOT-26
    assert pool.choose(org_id=ORG, model="claude-opus-5-5") == "e"
    assert pool.choose(org_id=ORG) == "d"
    assert pool.choose(org_id="00000000-0000-4000-8000-000000000000") is None
    assert pool.choose(exclude=["d", "e"]) is None
