"""The wake of an idle main session for a subagent or an operation it waits for (`pings.wake`, 05-runner.md section
9): found from the undelivered pings themselves, handed over while the session is idle or suspended, stored as a prompt
of the platform only when its hand-over is attempted, never for a subagent, a ping that must not wake, an operation of
the class `ask` or one a mode's driver wakes for, and tried again by the reconcile runs while the ping is young."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from agent_runner.billing import pause as credit
from agent_runner.credentials import acting
from agent_runner.errors import RunnerError
from agent_runner.modes import drivers, state
from agent_runner.pings import note, op_finished, same_end, subagent_finished, wake
from agent_runner.pings.send import stable_ping_id
from agent_runner.prompts import speaker
from agent_runner.prompts import wake as prompts_wake
from agent_runner.prompts.resume import RESUMED
from agent_runner.sessions import records
from agent_runner.subagents.extensions import FinishedPing
from tests.platform.runner.modes.support import CHILD, CHOOSER, MAIN, OWNER, TASK, session

ROOT = Path(__file__).resolve().parents[4]
REF = "0193000c-0000-7000-8000-000000000040"
OTHER_REF = "0193000c-0000-7000-8000-000000000041"
PING = "0193000c-0000-7000-8000-0000000000a1"
OTHER_PING = "0193000c-0000-7000-8000-0000000000a2"
ROW = SimpleNamespace(id="vm-00000001")
NOW = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)


class Env:
    def __init__(self, pool: AsyncConnectionPool[Any]) -> None:
        self.pool = pool
        self.context = SimpleNamespace(pool=pool)
        self.desired: dict[str, Any] = {}
        self.prompts: list[tuple[str, str, str, str | None]] = []
        self.failure: Exception | None = None
        self.lines: list[str] = []
        self.row: Any = ROW
        """The running VM of the session (`prompts.wake.vm_running`); None: none."""

    def log(self, line: str) -> None:
        self.lines.append(line)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncConnection[Any]]:
        async with self.pool.connection() as conn:
            yield conn

    async def client(self, _row: Any) -> Any:
        env = self

        class Guest:
            async def __aenter__(self) -> Guest:
                return self

            async def __aexit__(self, *_exc: object) -> None:
                return None

            async def register_prompt(
                self, session_id: str, prompt_id: str, text: str, line: str | None = None
            ) -> None:
                if env.failure is not None:
                    raise env.failure
                env.prompts.append((session_id, prompt_id, text, line))

        return Guest()


class Deliverer:
    """The deliverer's parts the wake uses."""

    def __init__(self, env: Env) -> None:
        self.env = env
        self.outcome = RESUMED
        self.resumed: list[str] = []
        self.reasons: list[str | None] = []
        self.resumer = self
        self.wanted: dict[str, int] = {}

    def lock(self, _session_id: str) -> Any:
        return asyncio.Lock()

    async def resume(
        self, found: Any, amend: Any = None, reason: str | None = None, *, waits_for_room: bool = False
    ) -> str:
        assert waits_for_room  # nothing of the hub follows this wake: no room never ends the session
        self.resumed.append(found.id)
        self.reasons.append(reason)
        return self.outcome

    wake = resume  # `prompts.wake.wake_vm` resumes through `Resumer.wake`


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """Sessions a credit or model pause holds (`billing.pause.deferred`, its own suite); the person of the turn still
    writes in the workgroup unless named in `left` (`acting.still_acting`, its own suite)."""
    holding: set[str] = set()
    monkeypatch.setattr(credit, "deferred", lambda _env, found: found.id in holding)

    async def still_acting(_context: Any, _conn: Any, _session_id: str, person: str | None) -> str | None:
        return person

    monkeypatch.setattr(acting, "still_acting", still_acting)
    return holding


Body = Callable[[AsyncConnectionPool[Any], Env, Deliverer], Awaitable[None]]


def _run(store_dsn: str, monkeypatch: pytest.MonkeyPatch, body: Body, *, deliverer: bool = True) -> None:
    async def main() -> None:
        async with AsyncConnectionPool(store_dsn, open=False, kwargs={"autocommit": True}) as pool:
            await pool.open()
            env = Env(pool)
            found = Deliverer(env)

            async def vm_running(_env: Any, _session: Any) -> Any:
                return env.row

            monkeypatch.setattr(prompts_wake, "vm_running", vm_running)
            monkeypatch.setattr(wake, "deliverer_for", lambda _c: found if deliverer else None)
            await body(pool, env, found)

    asyncio.run(main())


async def _rows(pool: AsyncConnectionPool[Any], query: str, *params: Any) -> list[tuple[Any, ...]]:
    async with pool.connection() as conn:
        cursor = await conn.execute(query, params)
        return list(await cursor.fetchall())


async def _main(pool: AsyncConnectionPool[Any], state_: str = "idle", *, actor: str | None = OWNER) -> None:
    async with pool.connection() as conn:
        await session(conn)
        await records.update(conn, MAIN, state=state_)
        await conn.execute("UPDATE runner.session SET turn_actor = %s WHERE id = %s", (actor, MAIN))


async def _ping(
    pool: AsyncConnectionPool[Any],
    ping_id: str = PING,
    *,
    sid: str = MAIN,
    kind: str = note.SUBAGENT,
    ref: str = CHILD,
    age_s: float = 0,
    wakes: bool = True,
) -> None:
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.ping (id, session_id, kind, level, ref, created_at, wake) VALUES (%s, %s, %s, %s, %s,"
            " now() - make_interval(secs => %s), %s)",
            (ping_id, sid, kind, "task" if kind == wake.STEP else None, ref, age_s, wakes),
        )


async def _wait_rows(pool: AsyncConnectionPool[Any]) -> int:
    """The stored wakes: only those whose hand-over was attempted."""
    [(count,)] = await _rows(pool, "SELECT count(*) FROM runner.platform_prompt WHERE cause = %s", wake.CAUSE)
    return int(count)


def test_the_texts_the_line_and_the_ask_class() -> None:
    assert wake.TEXTS[note.SUBAGENT].format(ref=CHILD) == (
        f"A turn of your subagent {CHILD} ended. Read its answer with get_subagent_result and continue."
    )
    assert wake.TEXTS[note.OPERATION].format(ref=REF) == (
        f"Operation {REF} finished. Read its result with get_operation and continue."
    )
    assert wake.LINE == speaker.PLATFORM_WAIT
    assert wake.LINE.startswith(speaker.PLATFORM)  # `speaker.register` marks a look-alike in the text
    assert wake.CAUSE in acting.CAUSES
    assert wake.wake_id(PING) == stable_ping_id(wake.KIND, PING) != stable_ping_id(drivers.WAKE_KIND, PING)
    classes = json.loads((ROOT / "contracts" / "ops" / "classes.json").read_text(encoding="utf-8"))
    assert {name for name, found in classes["types"].items() if found == "ask"} == note.ASK


def test_wakes_wait_behind_the_continuation_of_a_refused_turn(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, held: set[str]
) -> None:
    """Two pings while the platform still continues a turn the model provider refused (`model.retry`): neither starts a
    turn, which the provider would refuse as well; once the continuation went, one of them wakes the session."""

    async def body(pool: AsyncConnectionPool[Any], env: Env, deliverer: Deliverer) -> None:
        await _main(pool)
        await _ping(pool)
        await _ping(pool, OTHER_PING, ref=OTHER_REF)
        async with pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.turn_retry (session_id, stop_error, failed_at, due_at)"
                " VALUES (%s, 'rate_limit', now(), now() + interval '10 minutes')",
                (MAIN,),
            )
        assert not await wake.expect(None, MAIN, PING, note.SUBAGENT, CHILD)
        assert await wake.run_once(None) == 0
        assert env.prompts == []
        assert await _wait_rows(pool) == 0
        async with pool.connection() as conn:
            await conn.execute("UPDATE runner.turn_retry SET continued_at = now()")
        assert await wake.run_once(None) == 1
        assert len(env.prompts) == 1

    _run(store_dsn, monkeypatch, body)


def test_a_ping_wakes_an_idle_main_session(store_dsn: str, monkeypatch: pytest.MonkeyPatch, held: set[str]) -> None:
    async def body(pool: AsyncConnectionPool[Any], env: Env, deliverer: Deliverer) -> None:
        await _main(pool)
        await _ping(pool)
        assert await wake.expect(None, MAIN, PING, note.SUBAGENT, CHILD)
        prompt_id = wake.wake_id(PING)
        text = wake.TEXTS[note.SUBAGENT].format(ref=CHILD)
        assert env.prompts == [(MAIN, prompt_id, text, speaker.PLATFORM_WAIT)]
        # the platform's prompt with the person of the session's last turn: its turn is never an instruction
        stored = "SELECT session_id::text, actor_id::text, cause FROM runner.platform_prompt WHERE prompt_id = %s"
        assert await _rows(pool, stored, prompt_id) == [(MAIN, OWNER, wake.CAUSE)]
        assert f"runner.pings woken session_id={MAIN} ping_id={PING} kind={note.SUBAGENT}" in env.lines
        assert deliverer.resumed == []
        async with pool.connection() as conn:  # the guest accepted it: it is never handed over again
            await acting.prompt_accepted(conn, MAIN, prompt_id)
        assert not await wake.hand_over(deliverer, MAIN, PING, note.SUBAGENT, CHILD)
        assert len(env.prompts) == 1

    _run(store_dsn, monkeypatch, body)


def test_a_suspended_session_is_resumed_for_its_wake(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, held: set[str]
) -> None:
    async def body(pool: AsyncConnectionPool[Any], env: Env, deliverer: Deliverer) -> None:
        await _main(pool, "suspended", actor=None)
        await _ping(pool, kind=note.OPERATION, ref=REF)
        # the notifier's loop never waits for a resume: the wake is left to the reconcile run, nothing is stored
        assert not await wake.expect(None, MAIN, PING, note.OPERATION, REF)
        assert (deliverer.resumed, env.prompts, await _wait_rows(pool)) == ([], [], 0)
        deliverer.outcome = "retry"  # the resume must be tried again: the wake waits for the next run
        assert await wake.run_once(None) == 0
        assert (deliverer.resumed, await _wait_rows(pool)) == ([MAIN], 0)
        deliverer.outcome = RESUMED
        assert await wake.run_once(None) == 1
        assert deliverer.resumed == [MAIN, MAIN]
        # resumed for a platform prompt: the journal makes it `idle` once its agent is ready (ADR-1495 section 7)
        assert deliverer.reasons == [records.PLATFORM_WAKE, records.PLATFORM_WAKE]
        [(_sid, _prompt, text, _line)] = env.prompts
        assert text == wake.TEXTS[note.OPERATION].format(ref=REF)
        stored = "SELECT actor_id FROM runner.platform_prompt WHERE prompt_id = %s"
        assert await _rows(pool, stored, wake.wake_id(PING)) == [(None,)]  # that turn had no acting user

    _run(store_dsn, monkeypatch, body)


def test_no_wake_is_stored_where_none_is_wanted(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, held: set[str]
) -> None:
    released, asked, driven, stored = (f"0193000c-0000-7000-8000-0000000000b{n}" for n in range(1, 5))

    async def body(pool: AsyncConnectionPool[Any], env: Env, deliverer: Deliverer) -> None:
        assert not await wake.expect(None, MAIN, PING, note.SUBAGENT, CHILD)  # no such session
        await _main(pool)
        async with pool.connection() as conn:
            await session(conn, CHILD, depth=1)
            await records.update(conn, CHILD, state="idle")
            main = await records.get(conn, MAIN)
            assert main is not None
            question = await drivers.request(conn, main, OWNER, "human.question", {"question": "Which one?"})
            mode = state.TaskMode(TASK, "test", CHOOSER, None)
            await drivers._save(conn, mode, step="woken", counters={}, next_at=None, at=NOW, wake_ref=REF)
            await acting.continuation(
                conn, session_id=MAIN, prompt_id=drivers.wake_id(OTHER_REF), actor_id=CHOOSER, cause=drivers.CAUSE
            )
        await _ping(pool, OTHER_PING, sid=CHILD, kind=note.OPERATION, ref=REF)
        assert not await wake.expect(None, CHILD, OTHER_PING, note.OPERATION, REF)  # a subagent waits by itself
        await _ping(pool, released, wakes=False)  # the end of a child whose VM moved
        assert not await wake.expect(None, MAIN, released, note.SUBAGENT, CHILD)
        await _ping(pool, asked, kind=note.OPERATION, ref=question)  # the person's answer comes as a prompt
        assert not await wake.expect(None, MAIN, asked, note.OPERATION, question)
        # an operation a mode's driver wakes for: its wake still waits, or it was stored
        await _ping(pool, driven, kind=note.OPERATION, ref=REF)
        assert not await wake.expect(None, MAIN, driven, note.OPERATION, REF)
        await _ping(pool, stored, kind=note.OPERATION, ref=OTHER_REF)
        assert not await wake.expect(None, MAIN, stored, note.OPERATION, OTHER_REF)
        assert await wake.run_once(None) == 0
        async with pool.connection() as conn:
            await records.update(conn, MAIN, state="stopped")
        assert not await wake.expect(None, MAIN, PING, note.SUBAGENT, CHILD)  # ended
        assert (await _wait_rows(pool), env.prompts, deliverer.resumed) == (0, [], [])

    _run(store_dsn, monkeypatch, body)


def test_a_closed_open_step_wakes_the_session_that_recorded_it(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, held: set[str]
) -> None:
    """ADR-2911: the `whiteboard.entry` ping names the task of the open step once the person closed it; it wakes the
    idle session that recorded the step, once. An entry (its reference is the entry) and a task the session did not
    record wake nobody: the session sees them with its next prompt."""
    entry_ping, other_ping, step_ping = (f"0193000c-0000-7000-8000-0000000000d{n}" for n in range(1, 4))
    params = {"person": OWNER, "title": "Sign in", "text": "Sign in at the bank.", "reason": "sign_in"}

    async def body(pool: AsyncConnectionPool[Any], env: Env, _deliverer: Deliverer) -> None:
        await _main(pool)
        async with pool.connection() as conn:
            main = await records.get(conn, MAIN)
            assert main is not None
            recorded = await drivers.request(conn, main, OWNER, "person.request", params)
            await conn.execute(
                "UPDATE runner.operation SET registration = %s WHERE id = %s",
                (json.dumps({"person_request": {"task_id": REF}}), recorded),
            )
        await _ping(pool, entry_ping, kind=wake.STEP, ref=OTHER_REF)
        assert not await wake.expect(None, MAIN, entry_ping, wake.STEP, OTHER_REF)
        await _ping(pool, other_ping, kind=wake.STEP, ref=TASK)
        assert not await wake.expect(None, MAIN, other_ping, wake.STEP, TASK)
        assert await wake.run_once(None) == 0
        assert (await _wait_rows(pool), env.prompts) == (0, [])
        await _ping(pool, step_ping, kind=wake.STEP, ref=REF)
        assert await wake.run_once(None) == 1
        text = wake.TEXTS[wake.STEP].format(ref=REF)
        assert env.prompts == [(MAIN, wake.wake_id(step_ping), text, speaker.PLATFORM_WAIT)]
        async with pool.connection() as conn:
            await acting.prompt_accepted(conn, MAIN, wake.wake_id(step_ping))
        assert await wake.run_once(None) == 0  # accepted: never again

    _run(store_dsn, monkeypatch, body)


HUB_TURNS = {"answer_turn_end": False, "quiet_operations": ["subagent.stop"], "wake_on_stopped_child": False}
"""The turn rules the hub sends with the coordinator mode (`agent_hub.coordinator.turns`)."""


def test_the_hub_s_turn_rules_keep_a_stop_from_waking_the_session(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, held: set[str]
) -> None:
    """ADR-1417 addendum: with the hub's turn rules of a mode on for the task (the coordinator mode) neither the end of
    an operation the hub named quiet (`subagent.stop`) nor the end of the child the session stopped wakes the session
    (task 01a2977e, 2026-12-21 07:43Z); a child the session waits for and an operation it waits for still wake it, and
    without the rules a stop wakes as before."""
    stop_ping, child_ping, other_ping, read_ping = (f"0193000c-0000-7000-8000-0000000000c{n}" for n in range(1, 5))

    async def body(pool: AsyncConnectionPool[Any], env: Env, deliverer: Deliverer) -> None:
        await _main(pool)
        async with pool.connection() as conn:
            main = await records.get(conn, MAIN)
            assert main is not None
            stop = await drivers.request(conn, main, OWNER, "subagent.stop", {"session_id": CHILD})
            read = await drivers.request(conn, main, OWNER, "github.get_checks", {"repo": "o/r", "ref": "main"})
            assert not await note.quiet(conn, TASK, "subagent.stop")
            await conn.execute(
                "INSERT INTO runner.task_mode (task_id, mode, version, chosen_by, way, changed_at, turns)"
                " VALUES (%s, 'coordinator', 1, %s, 'web', now(), %s)",
                (TASK, CHOOSER, json.dumps(HUB_TURNS)),
            )
            assert await note.quiet(conn, TASK, "subagent.stop")
            assert not await note.quiet(conn, TASK, "github.get_checks")
            answer = {"state": "pending"}
            assert note.FIELD not in await note.noted(conn, main, answer, note.OPERATION, "subagent.stop")
        await _ping(pool, stop_ping, kind=note.OPERATION, ref=stop)
        assert not await wake.expect(None, MAIN, stop_ping, note.OPERATION, stop)
        await _ping(pool, child_ping, ref=CHILD)  # the end of the child the session stopped
        assert not await wake.expect(None, MAIN, child_ping, note.SUBAGENT, CHILD)
        assert await wake.run_once(None) == 0
        assert (await _wait_rows(pool), env.prompts) == (0, [])
        await _ping(pool, other_ping, ref=OTHER_REF)  # a turn of a child the session waits for, e.g. its reviewer
        assert await wake.expect(None, MAIN, other_ping, note.SUBAGENT, OTHER_REF)
        async with pool.connection() as conn:
            await records.update(conn, MAIN, state="idle")
        await _ping(pool, read_ping, kind=note.OPERATION, ref=read)  # an operation the session waits for
        assert await wake.expect(None, MAIN, read_ping, note.OPERATION, read)
        assert [prompt[1] for prompt in env.prompts] == [wake.wake_id(other_ping), wake.wake_id(read_ping)]
        async with pool.connection() as conn:  # without the mode the stop wakes as before
            await conn.execute("DELETE FROM runner.task_mode WHERE task_id = %s", (TASK,))
            await records.update(conn, MAIN, state="idle")
        assert await wake.expect(None, MAIN, stop_ping, note.OPERATION, stop)

    _run(store_dsn, monkeypatch, body)


def test_without_a_deliverer_nothing_happens(store_dsn: str, monkeypatch: pytest.MonkeyPatch, held: set[str]) -> None:
    async def body(pool: AsyncConnectionPool[Any], env: Env, _deliverer: Deliverer) -> None:
        await _main(pool)
        await _ping(pool)
        assert not await wake.expect(None, MAIN, PING, note.SUBAGENT, CHILD)
        assert await wake.run_once(None) == 0
        assert env.prompts == []

    _run(store_dsn, monkeypatch, body, deliverer=False)


def test_a_wake_waits_while_the_session_cannot_take_it(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, held: set[str]
) -> None:
    """Working, a delivered ping, a credit or model pause, an instruction of a person, no VM, an unreachable guest: the
    wake is not handed over now, and stays for the next reconcile run."""

    async def body(pool: AsyncConnectionPool[Any], env: Env, deliverer: Deliverer) -> None:
        await _main(pool, "working")
        await _ping(pool)
        assert not await wake.expect(None, MAIN, PING, note.SUBAGENT, CHILD)  # working: its next tool call shows it
        assert not await wake.hand_over(deliverer, MAIN, PING, note.SUBAGENT, CHILD)
        async with pool.connection() as conn:
            await records.update(conn, MAIN, state="idle")
        held.add(MAIN)
        assert not await wake.hand_over(deliverer, MAIN, PING, note.SUBAGENT, CHILD)
        held.clear()
        deliverer.wanted[MAIN] = 1  # an instruction of a person waits for the session's lock: it goes first
        assert not await wake.hand_over(deliverer, MAIN, PING, note.SUBAGENT, CHILD)
        assert f"runner.pings wake_deferred session_id={MAIN} ping_id={PING}" in env.lines
        deliverer.wanted.clear()
        env.row = None
        assert not await wake.hand_over(deliverer, MAIN, PING, note.SUBAGENT, CHILD)
        assert await _wait_rows(pool) == 0  # no attempt yet: nothing stored
        env.row = ROW
        env.failure = RunnerError("guest_unreachable", "x")
        assert not await wake.hand_over(deliverer, MAIN, PING, note.SUBAGENT, CHILD)
        assert f"runner.pings wake_failed session_id={MAIN} ping_id={PING} code=guest_unreachable" in env.lines
        assert await _wait_rows(pool) == 1  # attempted: stored, and a repeated attempt is the same prompt
        env.failure = None
        async with pool.connection() as conn:
            await conn.execute("UPDATE runner.ping SET delivered_at = now() WHERE id = %s", (PING,))
        assert not await wake.hand_over(deliverer, MAIN, PING, note.SUBAGENT, CHILD)  # it saw the ping already
        assert env.prompts == []

    _run(store_dsn, monkeypatch, body)


def test_the_reconcile_run_hands_over_what_waited(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, held: set[str]
) -> None:
    """Once per session and run, only for young undelivered pings of idle or suspended main sessions that may wake."""
    released = "0193000c-0000-7000-8000-0000000000a3"
    child_ping = "0193000c-0000-7000-8000-0000000000a4"
    later = "0193000c-0000-7000-8000-0000000000a5"

    async def body(pool: AsyncConnectionPool[Any], env: Env, _deliverer: Deliverer) -> None:
        await _main(pool, "working")
        async with pool.connection() as conn:
            await session(conn, CHILD, depth=1)
            await records.update(conn, CHILD, state="idle")
        await _ping(pool, released, wakes=False)  # never wakes (the end of a child whose VM moved)
        await _ping(pool, PING)
        await _ping(pool, OTHER_PING, ref=CHILD, age_s=wake.WINDOW_S + 60)  # too old: the ping is the fallback
        await _ping(pool, later, kind=note.OPERATION, ref=OTHER_REF)
        await _ping(pool, child_ping, sid=CHILD, kind=note.OPERATION, ref=OTHER_REF)  # a subagent waits by itself
        assert await wake.run_once(None) == 0  # still working
        async with pool.connection() as conn:
            await records.update(conn, MAIN, state="idle")
        assert await wake.run_once(None) == 1  # one wake per session and run: its turn shows every ping
        assert [prompt for _sid, prompt, _text, _line in env.prompts] == [wake.wake_id(PING)]
        async with pool.connection() as conn:
            await acting.prompt_accepted(conn, MAIN, wake.wake_id(PING))
        assert await wake.run_once(None) == 1  # the next run: the next wake
        assert [prompt for _sid, prompt, _text, _line in env.prompts][1:] == [wake.wake_id(later)]
        async with pool.connection() as conn:
            await acting.prompt_accepted(conn, MAIN, wake.wake_id(later))
        assert await wake.run_once(None) == 0
        assert await _wait_rows(pool) == 2  # rows only for the attempted wakes

    _run(store_dsn, monkeypatch, body)


def test_several_ends_that_wait_together_are_one_prompt(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, held: set[str]
) -> None:
    """The ends of several steps the hub listed (ADR-4685) while the session worked start no prompt; once it rests one
    prompt goes out, and its first hook shows the session every ping, so no second one follows."""
    refs = {PING: REF, OTHER_PING: OTHER_REF, "0193000c-0000-7000-8000-0000000000a6": CHILD}

    async def body(pool: AsyncConnectionPool[Any], env: Env, _deliverer: Deliverer) -> None:
        await _main(pool, "working")
        for ping_id, ref in refs.items():
            await _ping(pool, ping_id, kind=note.OPERATION, ref=ref)
        assert await wake.run_once(None) == 0
        assert env.prompts == []  # a working session gets no prompt
        async with pool.connection() as conn:
            await records.update(conn, MAIN, state="idle")
        assert await wake.run_once(None) == 1
        async with pool.connection() as conn:
            await acting.prompt_accepted(conn, MAIN, env.prompts[0][1])
            await conn.execute("UPDATE runner.ping SET delivered_at = now() WHERE session_id = %s", (MAIN,))
        assert await wake.run_once(None) == 0
        assert len(env.prompts) == 1

    _run(store_dsn, monkeypatch, body)


def test_a_restarted_runner_wakes_from_the_stored_ping_alone(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, held: set[str]
) -> None:
    """The ping came while the session still worked, and the runner restarted before the session's turn ended: the new
    process keeps nothing in memory, and its first reconcile run wakes the session from the stored ping (`run_once`),
    also a suspended one. The wake needs nothing of the hub: the stored pings and prompts, the stored verified log
    (`acting.still_acting`) and the guest."""

    async def body(pool: AsyncConnectionPool[Any], env: Env, deliverer: Deliverer) -> None:
        await _main(pool, "working")
        await _ping(pool, kind=note.OPERATION, ref=REF)
        assert not await wake.expect(None, MAIN, PING, note.OPERATION, REF)  # working: nothing now
        restarted = Deliverer(env)  # a new process: no lock, no wanted instruction, nothing remembered
        monkeypatch.setattr(wake, "deliverer_for", lambda _c: restarted)
        async with pool.connection() as conn:
            await records.update(conn, MAIN, state="suspended")  # the idle timer suspended it meanwhile
        assert await wake.run_once(None) == 1
        assert restarted.resumed == [MAIN]
        assert [(sid, prompt) for sid, prompt, _text, _line in env.prompts] == [(MAIN, wake.wake_id(PING))]

    _run(store_dsn, monkeypatch, body)


# -- the notifiers ---------------------------------------------------------------------------------------------------


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    found: list[tuple[str, ...]] = []

    async def send_ping(
        session_id: str, kind: str, _level: Any, ref: str, ping_id: str, *, context: Any, wake: bool = True
    ) -> bool:
        found.append(("ping", session_id, kind, ref, ping_id, str(wake)))
        return True

    async def expect(_context: Any, session_id: str, ping_id: str, kind: str, ref: str) -> bool:
        found.append(("wake", session_id, ping_id, kind, ref))
        return True

    for module in (subagent_finished, op_finished):
        monkeypatch.setattr(module, "send_ping", send_ping)
    monkeypatch.setattr(wake, "expect", expect)
    monkeypatch.setattr(same_end, "pinger_for", lambda _context: None)  # its own suite: `test_same_end.py`
    return found


def test_the_subagent_notifier_stores_whether_its_ping_may_wake(calls: list[tuple[str, ...]]) -> None:
    asyncio.run(subagent_finished.notify(None, FinishedPing(MAIN, CHILD, PING)))
    asyncio.run(subagent_finished.notify(None, FinishedPing(MAIN, CHILD, OTHER_PING, wake=False)))
    assert calls == [
        ("ping", MAIN, note.SUBAGENT, CHILD, PING, "True"),
        ("wake", MAIN, PING, note.SUBAGENT, CHILD),
        ("ping", MAIN, note.SUBAGENT, CHILD, OTHER_PING, "False"),  # the wake finds it is no candidate
        ("wake", MAIN, OTHER_PING, note.SUBAGENT, CHILD),
    ]


def test_the_operation_notifier_tries_the_wake(calls: list[tuple[str, ...]]) -> None:
    ping_id = stable_ping_id(note.OPERATION, REF)
    asyncio.run(op_finished.notify(None, SimpleNamespace(id=REF, session_id=MAIN, type="github.comment")))  # type: ignore[arg-type]
    assert calls == [("ping", MAIN, note.OPERATION, REF, ping_id, "True"), ("wake", MAIN, ping_id, note.OPERATION, REF)]
