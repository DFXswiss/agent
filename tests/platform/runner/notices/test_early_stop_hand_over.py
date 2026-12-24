"""#2194, Review 2 at 60f3a92, and #2310: the hub's continuation of an early stop goes to its session only while that
session is idle at the very turn it answers (`agent_runner.notices.delivery.IDLE_ONLY`, `at_turn`).

Every case runs the real hand-over - `delivery.hand` and `modes.drivers.deliver` on the runner's store, the turn count
of `agent_runner.sessions.records` - with only the guest and the session's VM stood in for
(`tests/platform/runner/modes/test_drivers.py`): a suspended session is never resumed for it, a waiting instruction of
a person is never handed first and followed by it, an instruction handed to the guest and not accepted yet holds it,
and a turn that began after the reported one - a person's prompt, text typed into the pane or a prompt of the platform,
also one that ended again before the hand-over - leaves the continuation `held`, which the hub then stops listing.
Red on the state of #2194: the hand-over compared the newest accepted prompt of the queue, which a typed turn never
changes, and let an instruction in the queue states `registered` and `typed` pass (Review 2 of #2194, finding 1).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from psycopg_pool import AsyncConnectionPool

from agent_runner.credentials import acting
from agent_runner.credentials import session_state as credentials_state
from agent_runner.crypto.ids import uuid7, uuid7_ms
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestProtocolError, GuestRefused, GuestUnauthorized, GuestUnreachable
from agent_runner.modes import drivers
from agent_runner.notices import delivery
from agent_runner.prompts import wake as prompts_wake
from agent_runner.sessions import records
from agent_runner.subagents import guest_features
from agent_runner.sync.http import HubRefusal, HubTransportError
from tests.platform.runner.modes.support import MAIN, TASK, session
from tests.platform.runner.modes.test_drivers import Deliverer, Env, _run

KEY = "0193000c-0000-7000-8000-0000000000e1"
PROMPT = "0193000c-0000-7000-8000-0000000000e2"
EVENT = "0193000c-0000-7000-8000-0000000000e3"
TEXT = "You ended your turn with a question. Decide it yourself by the principle and go on."
LINE = "the platform continues the work."
AT = "2026-12-23T00:00:00.000Z"
TURN = 1
"""The turn the hub's case names: the session's first accepted prompt (`records.turn_began`)."""
NOTICE = delivery.Notice(KEY, "early_stop", MAIN, PROMPT, TEXT, LINE, (KEY,), TURN)
VM = "vm-00000001"
"""The session's VM (`tests.platform.runner.modes.support.session`)."""
VM2 = "vm-00000002"
"""The VM a resume on another VM moved the session to (`prompts.resume`)."""
OUTSTANDING = ("pending", "registered", "typed")
"""The queue states of an instruction that has not begun its turn (`queue.OPEN`): it waits in the runner, or the guest
holds it and its agent has not accepted it yet."""


class Locking(Deliverer):
    """The deliverer double whose session lock runs `entered` once it is taken: what happened while the hand-over
    waited for it."""

    def __init__(self, env: Env, entered: Callable[[], Awaitable[None]] | None = None) -> None:
        super().__init__(env)
        self.entered = entered

    def lock(self, _session_id: str) -> Any:
        deliverer = self

        @asynccontextmanager
        async def held() -> AsyncIterator[None]:
            if deliverer.entered is not None:
                await deliverer.entered()
            yield

        return held()


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch) -> Callable[[Locking], None]:
    """Routes the hand-over to the deliverer double; the session's VM - the one its record names - runs."""

    async def vm_running(_env: Any, found: Any) -> Any:
        return SimpleNamespace(id=found.vm_id)

    monkeypatch.setattr(prompts_wake, "vm_running", vm_running)

    def use(deliverer: Locking) -> None:
        monkeypatch.setattr(delivery, "deliverer_for", lambda _context: deliverer)
        monkeypatch.setattr(drivers, "deliverer_for", lambda _context: deliverer)

    return use


async def _idle(pool: AsyncConnectionPool[Any], state: str = "idle") -> None:
    """The main session after the turn the case names: one accepted prompt counted, then `state`."""
    async with pool.connection() as conn:
        await session(conn)
        assert await records.turn_began(conn, MAIN) == TURN
        await records.update(conn, MAIN, state=state)


async def _turn(pool: AsyncConnectionPool[Any], *, ended: bool) -> None:
    """A newer turn the session's guest accepted - a person's prompt, typed text or a prompt of the platform, which the
    journal counts alike (`records.turn_began`) - still running, or ended again (`idle`)."""
    async with pool.connection() as conn:
        assert await records.turn_began(conn, MAIN) == TURN + 1
        await records.update(conn, MAIN, state="working")
        if ended:
            await records.update(conn, MAIN, state="idle")


async def _person(pool: AsyncConnectionPool[Any], state: str) -> None:
    """A prompt of a person in the runner's queue in `state` (`OUTSTANDING`, or `accepted`: its turn began)."""
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.prompt_delivery (event_id, session_id, task_id, scope_seq, state)"
            " VALUES (%s, %s, %s, 1, %s)",
            (EVENT, MAIN, TASK, state),
        )


def _context() -> Any:
    return SimpleNamespace(log=SimpleNamespace(write=lambda _text: None, flush=lambda: None))


def test_an_idle_session_at_its_turn_gets_the_continuation(store_dsn: str, rig: Any) -> None:
    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Env(pool)
        rig(Locking(env))
        await _idle(pool)
        assert await delivery.hand(_context(), NOTICE) == delivery.DELIVERED
        assert env.prompts == [(MAIN, PROMPT, TEXT)]

    _run(store_dsn, body)


def test_a_suspended_session_is_never_resumed_for_it(store_dsn: str, rig: Any) -> None:
    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Env(pool)
        deliverer = Locking(env)
        rig(deliverer)
        await _idle(pool, "suspended")
        assert await delivery.hand(_context(), NOTICE) == delivery.HELD
        assert (env.prompts, deliverer.resumed) == ([], [])

    _run(store_dsn, body)


@pytest.mark.parametrize("state", OUTSTANDING)
def test_an_outstanding_instruction_of_a_person_holds_it(store_dsn: str, rig: Any, state: str) -> None:
    """Waiting in the runner (`pending`), or handed to the guest and not accepted by its agent yet (`registered`,
    `typed`): the continuation is neither handed first nor after it."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Env(pool)
        deliverer = Locking(env)
        rig(deliverer)
        await _idle(pool)
        await _person(pool, state)
        assert await delivery.hand(_context(), NOTICE) == delivery.HELD
        assert (env.prompts, deliverer.advanced) == ([], [])

    _run(store_dsn, body)


@pytest.mark.parametrize("queued", [True, False])
def test_a_turn_that_began_and_ended_before_the_hand_over_holds_it(store_dsn: str, rig: Any, queued: bool) -> None:
    """A newer turn ran to its end before the hand-over: a person's prompt through the queue (`queued`, its row
    `accepted`, so nothing waits), or text a person typed into the pane, which no queue row names. The session is
    `idle` again, but at another turn: the continuation answers a turn that is gone."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Env(pool)
        rig(Locking(env))
        await _idle(pool)
        if queued:
            await _person(pool, "accepted")
        await _turn(pool, ended=True)
        assert await delivery.hand(_context(), NOTICE) == delivery.HELD
        assert env.prompts == []

    _run(store_dsn, body)


def test_a_notice_without_a_turn_is_held(store_dsn: str, rig: Any) -> None:
    """A case an older runner reported names no turn: nothing tells which turn it answers, so it is never handed."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Env(pool)
        rig(Locking(env))
        await _idle(pool)
        assert await delivery.hand(_context(), replace(NOTICE, turn=None)) == delivery.HELD
        assert env.prompts == []

    _run(store_dsn, body)


@pytest.mark.parametrize("meanwhile", ["turn", "typed_turn", *OUTSTANDING, "wanted", "suspended"])
def test_what_came_while_the_hand_over_waited_for_the_lock_holds_it(store_dsn: str, rig: Any, meanwhile: str) -> None:
    """Between the check before the lock and the hand-over under it: a newer turn (a person's prompt accepted, or text
    typed into the pane, which ended again), an outstanding instruction, one waiting for the lock itself, or a
    suspension - the continuation is held and stored for nobody."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Env(pool)
        deliverer = Locking(env)

        async def entered() -> None:
            if meanwhile == "turn":
                await _person(pool, "accepted")
                await _turn(pool, ended=False)
            elif meanwhile == "typed_turn":
                await _turn(pool, ended=True)
            elif meanwhile in OUTSTANDING:
                await _person(pool, meanwhile)
            elif meanwhile == "wanted":
                deliverer.wanted[MAIN] = 1
            else:
                async with pool.connection() as conn:
                    await records.update(conn, MAIN, state="suspended")

        deliverer.entered = entered
        rig(deliverer)
        await _idle(pool)
        assert await delivery.hand(_context(), NOTICE) == delivery.HELD
        assert (env.prompts, deliverer.resumed, deliverer.advanced) == ([], [], [])
        async with pool.connection() as conn:
            stored = await conn.execute("SELECT count(*) FROM runner.platform_prompt WHERE prompt_id = %s", (PROMPT,))
            assert await stored.fetchone() == (0,)

    _run(store_dsn, body)


def test_a_working_session_holds_it(store_dsn: str, rig: Any) -> None:
    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Env(pool)
        rig(Locking(env))
        await _idle(pool, "working")
        assert await delivery.hand(_context(), NOTICE) == delivery.HELD
        assert env.prompts == []

    _run(store_dsn, body)


def test_a_prompt_with_still_gives_way_to_a_waiting_instruction_before_the_lock(store_dsn: str, rig: Any) -> None:
    """`drivers.deliver` with `still`: an instruction of a person that waits is neither handed first nor followed; the
    hand-over ends before it takes the session's lock and asks `still` nothing."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Env(pool)
        locked: list[bool] = []
        asked: list[bool] = []

        async def entered() -> None:
            locked.append(True)

        async def still() -> bool:
            asked.append(True)
            return True

        deliverer = Locking(env, entered)
        rig(deliverer)
        await _idle(pool)
        await _person(pool, "pending")
        handed = await drivers.deliver(_context(), MAIN, PROMPT, TEXT, line=LINE, still=still)
        assert (handed, locked, asked, env.prompts, deliverer.advanced) == (False, [], [], [], [])

    _run(store_dsn, body)


@pytest.mark.parametrize("state", [None, "suspended", "resuming", "stopped", "failed"])
def test_running_vm_answers_none_and_never_resumes(store_dsn: str, rig: Any, state: str | None) -> None:
    """`prompts.wake.running_vm`: no VM for a session the runner does not know (None), one that is paused or on its
    way back, and one that ended - and no resume for any of them."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Env(pool)
        deliverer = Locking(env)
        rig(deliverer)
        if state is not None:
            await _idle(pool, state)
        assert await prompts_wake.running_vm(deliverer, MAIN) is None
        assert deliverer.resumed == []

    _run(store_dsn, body)


def test_running_vm_of_an_idle_session_is_its_running_vm(store_dsn: str, rig: Any) -> None:
    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Env(pool)
        deliverer = Locking(env)
        rig(deliverer)
        await _idle(pool)
        found = await prompts_wake.running_vm(deliverer, MAIN)
        assert (found.id, deliverer.resumed) == (VM, [])

    _run(store_dsn, body)


class Counting(Env):
    """The guest of `guest_features.CONTINUATION_TURN` (#2335): it takes a registration with `turn` only while its count
    of accepted prompts - here the runner's journal, `records.turn_of` - is that turn (`agent_guest.prompts`).
    `before` runs inside the registration call, before the guest decides: the journal advanced after `still()`.
    `counted` False: the session holds no count (an older runner started it), so every registration with `turn` is
    refused. `agains` records the mark of each registration (`again`), `attempts` the identity of its attempt
    (`attempt`, Review 2 of #2335 at 25f020d, finding 3)."""

    def __init__(
        self,
        pool: AsyncConnectionPool[Any],
        before: Callable[[], Awaitable[None]] | None = None,
        *,
        counted: bool = True,
    ) -> None:
        super().__init__(pool)
        self.before = before
        self.counted = counted
        self.turns: list[int | None] = []
        self.agains: list[bool] = []
        self.attempts: list[str | None] = []

    async def client(self, _row: Any) -> Any:
        env = self

        class Guest:
            async def __aenter__(self) -> Guest:
                return self

            async def __aexit__(self, *_exc: object) -> None:
                return None

            async def register_prompt(
                self,
                session_id: str,
                prompt_id: str,
                text: str,
                line: str | None = None,
                *,
                turn: int | None = None,
                again: bool = False,
                attempt: str | None = None,
            ) -> None:
                if env.before is not None:
                    await env.before()
                env.turns.append(turn)
                env.agains.append(again)
                env.attempts.append(attempt)
                async with env.pool.connection() as conn:
                    counted = await records.turn_of(conn, session_id)
                if turn is not None and (not env.counted or counted != turn):
                    raise GuestRefused("prompts", 409, "state_conflict")
                env.prompts.append((session_id, prompt_id, text))
                env.speakers.append(line)

        return Guest()


@pytest.fixture
def newer(monkeypatch: pytest.MonkeyPatch) -> None:
    """The session's guest holds the change `WORK-THROUGH-HANDOVER` (`guest_features.CONTINUATION_TURN`)."""

    async def current(_conn: Any, _vm_id: str | None, feature: Any) -> bool:
        assert feature == guest_features.CONTINUATION_TURN
        return True

    monkeypatch.setattr(drivers, "current_guest", current)


async def _accepted(pool: AsyncConnectionPool[Any], prompt_id: str) -> None:
    """The guest accepted `prompt_id`: the journal's observers mark its platform prompt and count the turn, in one
    transaction (`credentials.session_state`, `sessions.journal`)."""
    async with pool.connection() as conn, conn.transaction():
        await acting.prompt_accepted(conn, MAIN, prompt_id)
        await records.turn_began(conn, MAIN)
        await records.update(conn, MAIN, state="working")


@pytest.mark.usefixtures("newer")
def test_a_turn_accepted_after_still_and_before_the_registration_holds_it(store_dsn: str, rig: Any) -> None:
    """#2335 (Review 2 of #2310, finding 1): `still()` passed under the lock, then the guest accepted a newer turn -
    typed into the pane - before the registration reached it. The registration carries the turn, the guest refuses it
    at a count that moved, and the continuation is `held`, never queued behind that turn."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Counting(pool, lambda: _turn(pool, ended=False))
        rig(Locking(env))
        await _idle(pool)
        assert await delivery.hand(_context(), NOTICE) == delivery.HELD
        assert (env.turns, env.prompts) == ([TURN], [])

    _run(store_dsn, body)


@pytest.mark.parametrize("newer_turn", [False, True])
@pytest.mark.usefixtures("newer")
def test_a_continuation_registered_with_its_turn_is_settled_by_the_acceptance(
    store_dsn: str, rig: Any, newer_turn: bool
) -> None:
    """#2335: the guest took the registration at its turn (`REGISTERED`): nothing is decided yet (`settled` None).
    Then either the guest accepts it (`delivered`), or a newer turn is accepted first - the guest withdraws the
    continuation at its acceptance (`agent_guest.prompts`) - and it is `held`, though it was registered."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Counting(pool)
        rig(Locking(env))
        await _idle(pool)
        assert await delivery.hand(_context(), NOTICE) == delivery.REGISTERED
        assert (env.turns, env.prompts) == ([TURN], [(MAIN, PROMPT, TEXT)])
        assert await delivery.settled(_context(), NOTICE) is None
        await _accepted(pool, EVENT if newer_turn else PROMPT)
        expected = delivery.HELD if newer_turn else delivery.DELIVERED
        assert await delivery.settled(_context(), NOTICE) == expected

    _run(store_dsn, body)


async def _refused(pool: AsyncConnectionPool[Any], prompt_id: str, reason: str, attempt: str | None = None) -> None:
    """The guest refused `prompt_id`: the journal hands its `prompt_refused` to the state observers, among them the
    one of the credentials area (`credentials.session_state`), in the page's transaction; `attempt` the registration
    it names (a guest of `WORK-THROUGH-HANDOVER`)."""
    async with pool.connection() as conn, conn.transaction():
        found = await records.get(conn, MAIN)
        assert found is not None
        body = {"state": "prompt_refused", "prompt_id": prompt_id, "reason": reason, "at": AT}
        if attempt is not None:
            body["attempt"] = attempt
        await credentials_state.observe(None, conn, found, body)


@pytest.mark.parametrize("reason", ["delivery_failed", "unregistered"])
@pytest.mark.usefixtures("newer")
def test_a_registered_continuation_the_guest_refused_is_settled_held(store_dsn: str, rig: Any, reason: str) -> None:
    """Review 1 of #2335, finding 4: the guest took the registration with its turn, then refused the prompt - it could
    not deliver it, or withdrew it - without a newer turn. The refusal marks its platform prompt, so the continuation
    is settled `held` and reported, not kept unsettled until it is given up."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Counting(pool)
        rig(Locking(env))
        await _idle(pool)
        assert await delivery.hand(_context(), NOTICE) == delivery.REGISTERED
        assert await delivery.settled(_context(), NOTICE) is None
        await _refused(pool, PROMPT, reason)
        assert await delivery.settled(_context(), NOTICE) == delivery.HELD

    _run(store_dsn, body)


async def _refused_at(pool: AsyncConnectionPool[Any]) -> bool:
    """Whether the continuation's platform prompt is marked refused (`refused_at`)."""
    async with pool.connection() as conn:
        query = "SELECT refused_at IS NOT NULL FROM runner.platform_prompt WHERE prompt_id = %s"
        row = await (await conn.execute(query, (PROMPT,))).fetchone()
    assert row is not None
    return bool(row[0])


@pytest.mark.usefixtures("newer")
def test_only_a_new_hand_over_of_a_refused_continuation_clears_its_refusal(store_dsn: str, rig: Any) -> None:
    """Review 1 of #2335 at 5706a02, finding 5, and Review 2 of #2335 at 80407f6, finding 6 (`acting.continuation`):
    the refusal marks the platform prompt. A store of the same prompt while it is still bound to its notice - the
    registration again of `again` - keeps the refusal, so the continuation stays `held`; a new hand-over, once the
    binding went, stores it again without the refusal, so its outcome is open again until the guest decides it."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Counting(pool)
        rig(Locking(env))
        await _idle(pool)
        assert await delivery.hand(_context(), NOTICE) == delivery.REGISTERED
        await _refused(pool, PROMPT, "delivery_failed")
        assert await delivery.settled(_context(), NOTICE) == delivery.HELD
        cause = delivery.CAUSES["early_stop"]
        async with pool.connection() as conn:
            await acting.continuation(conn, session_id=MAIN, prompt_id=PROMPT, actor_id=None, cause=cause)
        assert (await _refused_at(pool), await delivery.settled(_context(), NOTICE)) == (True, delivery.HELD)
        await delivery.unbind(_context(), NOTICE)
        async with pool.connection() as conn:
            await acting.continuation(conn, session_id=MAIN, prompt_id=PROMPT, actor_id=None, cause=cause)
        assert (await _refused_at(pool), await delivery.settled(_context(), NOTICE)) == (False, None)

    _run(store_dsn, body)


@pytest.mark.parametrize("when", ["before", "under_lock"])
@pytest.mark.usefixtures("newer")
def test_a_refusal_committed_before_the_registration_again_is_kept_and_nothing_is_sent(
    store_dsn: str, rig: Any, when: str
) -> None:
    """Review 2 of #2335 at 80407f6, finding 6: the fetch read the continuation unsettled, then the journal committed
    the guest's refusal - before `again` began, or once it held the session's lock, after its check of the turn - and
    `again` registers it once more. The store of the prompt keeps the refusal and the check in the transaction that
    checked the guest finds the binding decided (`_UNDECIDED`), so no registration is sent, and it is settled `held`."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Counting(pool)
        deliverer = Locking(env)
        rig(deliverer)
        await _idle(pool)
        assert await delivery.hand(_context(), NOTICE) == delivery.REGISTERED
        assert await delivery.settled(_context(), NOTICE) is None

        async def refuse() -> None:
            await _refused(pool, PROMPT, "delivery_failed")

        if when == "before":
            await refuse()
        else:
            deliverer.entered = refuse
        await delivery.again(_context(), NOTICE)
        assert (env.turns, await _refused_at(pool)) == ([TURN], True)
        assert await delivery.settled(_context(), NOTICE) == delivery.HELD

    _run(store_dsn, body)


@pytest.mark.parametrize("meanwhile", ["newer_turn", "instruction", "no_turn"])
@pytest.mark.usefixtures("newer")
def test_again_registers_nothing_once_the_session_left_its_turn(store_dsn: str, rig: Any, meanwhile: str) -> None:
    """Review 2 of #2335 at 80407f6, finding 9 (the real `again`): the session began a newer turn, or an instruction of
    a person waits for it - never handed first for the continuation -, or the notice names no turn: no registration
    goes out, and the binding stays for the acceptance to settle."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Counting(pool)
        deliverer = Locking(env)
        rig(deliverer)
        await _idle(pool)
        assert await delivery.hand(_context(), NOTICE) == delivery.REGISTERED
        notice = NOTICE
        if meanwhile == "newer_turn":
            await _turn(pool, ended=True)
        elif meanwhile == "instruction":
            await _person(pool, "pending")
        else:
            notice = replace(NOTICE, turn=None)
        await delivery.again(_context(), notice)
        assert (env.turns, deliverer.advanced, list(await delivery.bound(_context()))) == ([TURN], [], [PROMPT])

    _run(store_dsn, body)


@pytest.mark.usefixtures("newer")
def test_again_registers_an_undecided_continuation_with_its_turn(store_dsn: str, rig: Any) -> None:
    """Review 2 of #2335 at 80407f6, finding 9 (the real `again`): while the session is still idle at its turn and the
    binding is undecided, the same prompt goes to the guest again with its turn, marked `again` (Review 1 of #2335 at
    820195a, finding 2); the hand-over itself is not marked."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Counting(pool)
        rig(Locking(env))
        await _idle(pool)
        assert await delivery.hand(_context(), NOTICE) == delivery.REGISTERED
        await delivery.again(_context(), NOTICE)
        assert (env.turns, env.prompts) == ([TURN, TURN], [(MAIN, PROMPT, TEXT)] * 2)
        assert env.agains == [False, True]
        # marked `again` it creates nothing, so it carries the attempt the hand-over bound (Review 2 at 25f020d)
        assert env.attempts[0] is not None
        assert env.attempts == [env.attempts[0]] * 2

    _run(store_dsn, body)


@pytest.mark.usefixtures("newer")
def test_again_sends_nothing_to_a_guest_without_the_change(
    store_dsn: str, rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2335 at 820195a, finding 3: the continuation was bound on a guest of the change, and the session's
    VM now runs a guest without it. The real `again` sends nothing - neither a registration without its turn nor one
    without its mark - and the binding stays undecided for the acceptance to settle."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Counting(pool)
        rig(Locking(env))
        await _idle(pool)
        assert await delivery.hand(_context(), NOTICE) == delivery.REGISTERED

        async def older(_conn: Any, _vm_id: str | None, _feature: Any) -> bool:
            return False

        monkeypatch.setattr(drivers, "current_guest", older)
        await delivery.again(_context(), NOTICE)
        assert (env.turns, env.agains, list(await delivery.bound(_context()))) == ([TURN], [False], [PROMPT])
        assert await delivery.settled(_context(), NOTICE) is None
        await _accepted(pool, PROMPT)
        assert await delivery.settled(_context(), NOTICE) == delivery.DELIVERED

    _run(store_dsn, body)


class Answering(Counting):
    """The guest answers the registration with `raised`, the exception the runner's client raises
    (`guestlink.client.GuestClient._check`); an attribute of its own, because `Env.failure` may be `None`."""

    def __init__(self, pool: AsyncConnectionPool[Any], failure: Exception) -> None:
        super().__init__(pool)
        self.raised = failure

    async def client(self, _row: Any) -> Any:
        failure = self.raised

        class Guest:
            async def __aenter__(self) -> Guest:
                return self

            async def __aexit__(self, *_exc: object) -> None:
                return None

            async def register_prompt(self, *_args: Any, **_kwargs: Any) -> None:
                raise failure

        return Guest()


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (GuestUnauthorized("prompts"), delivery.HELD),
        (GuestRefused("prompts", 400, "request_invalid"), delivery.HELD),
        (GuestRefused("prompts", 503, "unavailable"), delivery.REGISTERED),
        (GuestProtocolError("prompts"), delivery.REGISTERED),
        (GuestUnreachable("prompts"), delivery.REGISTERED),
        (RunnerError("guest_unavailable", "prompts"), delivery.REGISTERED),
    ],
    ids=["401", "400", "503", "protocol", "unreachable", "runner"],
)
@pytest.mark.usefixtures("newer")
def test_every_definitive_answer_below_500_is_a_refusal_whatever_its_class(
    store_dsn: str, rig: Any, failure: Exception, expected: str
) -> None:
    """Review 2 of #2335 at 80407f6, finding 5 (`drivers._refused`): the client raises `GuestUnauthorized` for `401`
    and `GuestRefused` for every other answer of `400` or more. Every answer below `500` is the guest's refusal - the
    binding goes and the continuation is `held` -; a server error, an answer out of form, an unreachable guest and a
    failure of the runner without a status leave the answer unknown, so it stays bound and `REGISTERED`."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        rig(Locking(Answering(pool, failure)))
        await _idle(pool)
        assert await delivery.hand(_context(), NOTICE) == expected
        bound = [] if expected == delivery.HELD else [PROMPT]
        assert list(await delivery.bound(_context())) == bound

    _run(store_dsn, body)


@pytest.mark.usefixtures("newer")
def test_a_refusal_never_marks_an_accepted_prompt_a_child_s_record_or_an_id_that_is_no_uuid(
    store_dsn: str, rig: Any
) -> None:
    """Review 1 of #2335 at 5706a02, finding 5 (`acting.prompt_refused`, `credentials.session_state`): a refusal of a
    subagent session's record, of an ID that is no UUID, or of a prompt the guest already accepted leaves the platform
    prompt as it was."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Counting(pool)
        rig(Locking(env))
        await _idle(pool)
        assert await delivery.hand(_context(), NOTICE) == delivery.REGISTERED
        async with pool.connection() as conn, conn.transaction():
            found = await records.get(conn, MAIN)
            assert found is not None
            record = {"state": "prompt_refused", "prompt_id": PROMPT, "reason": "unregistered", "at": AT}
            await credentials_state.observe(None, conn, replace(found, depth=1), record)
        await _refused(pool, "not-a-uuid", "unregistered")
        assert await delivery.settled(_context(), NOTICE) is None
        await _accepted(pool, PROMPT)
        await _refused(pool, PROMPT, "unregistered")
        async with pool.connection() as conn:
            row = await conn.execute("SELECT refused_at FROM runner.platform_prompt WHERE prompt_id = %s", (PROMPT,))
            assert await row.fetchone() == (None,)
        assert await delivery.settled(_context(), NOTICE) == delivery.DELIVERED

    _run(store_dsn, body)


@pytest.mark.usefixtures("newer")
def test_a_session_an_older_runner_started_has_its_continuation_held(store_dsn: str, rig: Any) -> None:
    """Review 1 of #2335, finding 5, the stated limit: a session an older runner started on a guest of the change holds
    no count, so the guest refuses the registration with its turn (`state_conflict`) and the runner reports `held` -
    never a wrong continuation, only a missed one, until the session's next start."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Counting(pool, counted=False)
        rig(Locking(env))
        await _idle(pool)
        assert await delivery.hand(_context(), NOTICE) == delivery.HELD
        assert (env.turns, env.prompts) == ([TURN], [])
        assert await delivery.bound(_context()) == {}  # the refusal removed the binding (Review 2 of #2335, finding 4)

    _run(store_dsn, body)


def test_an_older_guest_gets_no_turn_and_its_registration_is_the_outcome(store_dsn: str, rig: Any) -> None:
    """The limit of a guest without `WORK-THROUGH-HANDOVER`: no turn goes with the registration, which is `delivered`
    as before; a turn the guest accepts after `still()` lets the continuation run after it."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Counting(pool, lambda: _turn(pool, ended=False))
        rig(Locking(env))
        await _idle(pool)
        assert await delivery.hand(_context(), NOTICE) == delivery.DELIVERED
        assert (env.turns, env.prompts) == ([None], [(MAIN, PROMPT, TEXT)])

    _run(store_dsn, body)


def test_at_turn_without_a_deliverer_is_false(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(delivery, "deliverer_for", lambda _context: None)

    async def body() -> None:
        assert await delivery.at_turn(_context(), MAIN, TURN) is False

    asyncio.run(body())


def test_settled_without_a_deliverer_or_without_a_turn_is_open(
    store_dsn: str, rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2335 at 5706a02, finding 5 (`delivery.settled`): for a notice without a turn, or without a
    deliverer, nothing is decided - None, never `held` or `delivered`."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        rig(Locking(Env(pool)))
        await _idle(pool)
        assert await delivery.settled(_context(), replace(NOTICE, turn=None)) is None
        monkeypatch.setattr(delivery, "deliverer_for", lambda _context: None)
        assert await delivery.settled(_context(), NOTICE) is None

    _run(store_dsn, body)


def test_the_bindings_without_a_deliverer_are_none_and_untouched(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #2335 at 80407f6, finding 9: `bound`, `unbind` and `_waits` of a daemon without a deliverer (the
    device not enrolled) read nothing and write nothing."""
    monkeypatch.setattr(delivery, "deliverer_for", lambda _context: None)

    async def body() -> None:
        assert await delivery.bound(_context(), [PROMPT]) == {}
        await delivery.unbind(_context(), NOTICE)  # no store to write: nothing raised
        await delivery._waits(_context(), NOTICE, 1.0)

    asyncio.run(body())


def test_the_turn_goes_only_to_a_vm_of_a_guest_of_the_change(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #2335 at 80407f6, finding 9 (`drivers._with_turn`): without a VM nothing goes out; without a turn,
    or to a guest without `CONTINUATION_TURN`, the registration goes without a turn and `bind` is never asked. A
    registration `again` goes nowhere then (Review 1 of #2335 at 820195a, finding 3), nor one `retry` (Review 2 of
    #2335 at 4872965, finding 2). To a guest of the change the turn goes without `bind` as well; with `bind` only
    once `bind`, asked with the ID of the VM it goes to, answered True - when it answers False nothing goes out (Review
    1 of #2335 at 50aa2f6, finding 2)."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Counting(pool)
        asked: list[str] = []
        answer = [True]

        async def bind(_conn: Any, vm_id: str) -> bool:
            asked.append(vm_id)
            return answer[0]

        async def current(_conn: Any, _vm_id: str | None, _feature: Any) -> bool:
            return True

        async def older(_conn: Any, _vm_id: str | None, _feature: Any) -> bool:
            return False

        row = SimpleNamespace(id=VM)
        assert await drivers._with_turn(env, None, TURN, bind) == (False, TURN)
        assert await drivers._with_turn(env, row, None, bind) == (True, None)
        assert await drivers._with_turn(env, row, None, bind, again=True) == (False, None)
        assert await drivers._with_turn(env, row, None, bind, retry=True) == (False, None)
        monkeypatch.setattr(drivers, "current_guest", older)
        assert await drivers._with_turn(env, row, TURN, bind) == (True, None)
        assert await drivers._with_turn(env, row, TURN, bind, again=True) == (False, None)
        assert await drivers._with_turn(env, row, TURN, bind, retry=True) == (False, None)
        assert asked == []
        monkeypatch.setattr(drivers, "current_guest", current)
        assert await drivers._with_turn(env, row, TURN, None, retry=True) == (True, TURN)
        assert await drivers._with_turn(env, row, TURN, bind, retry=True) == (True, TURN)
        answer[0] = False
        assert await drivers._with_turn(env, row, TURN, bind, again=True) == (False, TURN)
        assert asked == [VM, VM]

    _run(store_dsn, body)


def test_at_turn_of_a_session_the_runner_does_not_know_is_false(store_dsn: str, rig: Any) -> None:
    async def body(pool: AsyncConnectionPool[Any]) -> None:
        rig(Locking(Env(pool)))
        assert await delivery.at_turn(_context(), MAIN, TURN) is False

    _run(store_dsn, body)


def test_at_turn_follows_the_count_of_accepted_prompts(store_dsn: str, rig: Any) -> None:
    """The turn count, not the queue: one more with every turn the guest began, also one no queue row names."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        rig(Locking(Env(pool)))
        await _idle(pool)
        assert await delivery.at_turn(_context(), MAIN, TURN) is True
        assert await delivery.at_turn(_context(), MAIN, TURN + 1) is False
        await _turn(pool, ended=True)
        assert await delivery.at_turn(_context(), MAIN, TURN) is False
        assert await delivery.at_turn(_context(), MAIN, TURN + 1) is True

    _run(store_dsn, body)


class Between:
    """A connection of the runner's store whose first statement is followed by `after` before its answer is read: what
    the journal commits while `delivery.settled` reads."""

    def __init__(self, conn: Any, env: Interleaved) -> None:
        self.conn = conn
        self.env = env

    async def execute(self, query: Any, params: Any = None) -> Any:
        cursor = await self.conn.execute(query, params)
        after, self.env.after = self.env.after, None
        if after is not None:
            await after()
        return cursor


class Interleaved(Counting):
    """`Counting` whose next store transaction runs `after` once its first statement ran (`Between`)."""

    def __init__(self, pool: AsyncConnectionPool[Any]) -> None:
        super().__init__(pool)
        self.after: Callable[[], Awaitable[None]] | None = None

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[Any]:
        async with self.pool.connection() as conn:
            yield conn if self.after is None else Between(conn, self)


@pytest.mark.usefixtures("newer")
def test_settled_reads_the_acceptance_and_the_turn_in_one_snapshot(store_dsn: str, rig: Any) -> None:
    """Review 2 of #2335, finding 1: the guest's acceptance - the platform prompt marked and the turn counted in one
    transaction - commits right after `settled` read the acceptance. Read in one statement, the continuation is not
    settled yet (None), never `held` as a newer turn without it; the next read is `delivered`."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Interleaved(pool)
        rig(Locking(env))
        await _idle(pool)
        assert await delivery.hand(_context(), NOTICE) == delivery.REGISTERED

        ran: list[bool] = []

        async def accept() -> None:
            await _accepted(pool, PROMPT)
            ran.append(True)

        env.after = accept
        assert await delivery.settled(_context(), NOTICE) is None
        assert ran == [True]  # the acceptance committed between the read and its answer
        assert await delivery.settled(_context(), NOTICE) == delivery.DELIVERED

    _run(store_dsn, body)


LISTED = {
    "id": KEY,
    "kind": "early_stop",
    "session_id": MAIN,
    "prompt_id": PROMPT,
    "text": TEXT,
    "line": LINE,
    "covers": [KEY],
    "turn": TURN,
}
"""The hub's listing of `NOTICE` (`GET /v1/device/notices`)."""
REPORT = {"kind": "early_stop", "outcome": "delivered", "session_id": MAIN, "covers": [KEY]}
"""The report of its `delivered` (`POST /v1/device/notices/{id}`)."""


class Hub:
    """The hub's end of the notice routes for `delivery.run_once`: one listing per fetch and one answer per report, in
    order; a queued exception is raised."""

    def __init__(self, listed: list[list[Any]], posted: list[Any]) -> None:
        self.listed = listed
        self.posted = posted
        self.reports: list[Any] = []

    async def request(self, method: str, _target: str, body: Any = None) -> Any:
        if method == "GET":
            return {"notices": self.listed.pop(0)}
        self.reports.append(body)
        answer = self.posted.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> Callable[[list[list[Any]], list[Any]], Hub]:
    """The hub double behind `delivery.runtime`."""

    def use(listed: list[list[Any]], posted: list[Any]) -> Hub:
        found = Hub(listed, posted)
        monkeypatch.setattr(delivery, "runtime", lambda _context: SimpleNamespace(client=found))
        return found

    return use


@pytest.mark.usefixtures("newer")
def test_run_once_settles_a_listed_continuation_and_reports_it_until_the_hub_took_it(
    store_dsn: str, rig: Any, hub: Any
) -> None:
    """Review 2 of #2335, finding 9, through `run_once` on the runner's store: the first fetch hands the listed
    continuation (`REGISTERED`, nothing reported), the guest accepts it, the next fetch settles it `delivered` and the
    report fails, and the fetch after that reports it again; only then is it unbound."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Counting(pool)
        rig(Locking(env))
        found = hub([[LISTED]] * 3, [HubTransportError("unreachable"), {"state": "delivered"}])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        assert (found.reports, list(await delivery.bound(ctx))) == ([], [PROMPT])
        await _accepted(pool, PROMPT)
        assert await delivery.run_once(ctx) == 1  # settled, the report fails: still bound
        assert list(await delivery.bound(ctx)) == [PROMPT]
        assert await delivery.run_once(ctx) == 1
        assert (found.reports, await delivery.bound(ctx)) == ([REPORT, REPORT], {})
        assert env.prompts == [(MAIN, PROMPT, TEXT)]

    _run(store_dsn, body)


@pytest.mark.usefixtures("newer")
def test_run_once_settles_an_unlisted_continuation_also_after_a_restart_of_the_daemon(
    store_dsn: str, rig: Any, hub: Any
) -> None:
    """Review 2 of #2335, findings 4 and 9: the hub stops listing the continuation once the session took it. A fetch
    of the same daemon settles it `delivered` from the store and the hub refuses the report (`503`); the daemon
    restarts and loses its memory, and its first fetch, which lists nothing, reports it again from the binding."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        rig(Locking(Counting(pool)))
        found = hub([[LISTED], [], [], []], [HubRefusal(503, "unavailable"), {"state": "delivered"}])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        await _accepted(pool, PROMPT)
        assert await delivery.run_once(ctx) == 0
        assert (found.reports, list(await delivery.bound(ctx))) == ([REPORT], [PROMPT])
        restarted = _context()
        assert await delivery.run_once(restarted) == 0
        assert (found.reports, await delivery.bound(restarted)) == ([REPORT, REPORT], {})
        assert await delivery.run_once(restarted) == 0  # nothing bound any more: nothing reported
        assert found.reports == [REPORT, REPORT]

    _run(store_dsn, body)


class Lost(Counting):
    """The guest takes the registration, but its answer is lost: the runner sees the guest unreachable."""

    async def client(self, row: Any) -> Any:
        guest = await super().client(row)
        taken = guest.register_prompt

        async def register_prompt(*args: Any, **kwargs: Any) -> None:
            await taken(*args, **kwargs)
            raise GuestUnreachable("prompts")

        guest.register_prompt = register_prompt
        return guest


@pytest.mark.usefixtures("newer")
def test_a_registration_whose_answer_was_lost_is_settled_by_its_acceptance(store_dsn: str, rig: Any, hub: Any) -> None:
    """Review 2 of #2335, finding 4: the guest took the registration and its answer was lost. The hand-over counts
    it as `REGISTERED`, bound to its notice, so once the guest accepted it and the hub no longer lists it, a daemon
    that never saw the answer - here a restarted one - reports `delivered`."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Lost(pool)
        rig(Locking(env))
        found = hub([[LISTED], []], [{"state": "delivered"}])
        await _idle(pool)
        assert await delivery.run_once(_context()) == 1
        assert (found.reports, env.prompts) == ([], [(MAIN, PROMPT, TEXT)])
        await _accepted(pool, PROMPT)
        restarted = _context()
        assert await delivery.run_once(restarted) == 0
        assert (found.reports, await delivery.bound(restarted)) == ([REPORT], {})

    _run(store_dsn, body)


class Unreached(Counting):
    """The first `unreached` registrations never reach the guest: the runner sees it unreachable, and the guest holds
    nothing of them."""

    def __init__(self, pool: AsyncConnectionPool[Any], unreached: int = 1) -> None:
        super().__init__(pool)
        self.unreached = unreached

    async def client(self, row: Any) -> Any:
        guest = await super().client(row)
        taken = guest.register_prompt
        env = self

        async def register_prompt(*args: Any, **kwargs: Any) -> None:
            if env.unreached > 0:
                env.unreached -= 1
                raise GuestUnreachable("prompts")
            await taken(*args, **kwargs)

        guest.register_prompt = register_prompt
        return guest


async def _confirmed(pool: AsyncConnectionPool[Any]) -> str | None:
    """The VM whose guest confirmed the registration of the bound continuation, None while none did
    (`notice_registered_vm`)."""
    async with pool.connection() as conn:
        query = "SELECT notice_registered_vm FROM runner.platform_prompt WHERE prompt_id = %s"
        row = await (await conn.execute(query, (PROMPT,))).fetchone()
    assert row is not None
    return None if row[0] is None else str(row[0])


@pytest.mark.usefixtures("newer")
def test_a_first_registration_that_never_reached_the_guest_is_registered_once_more_without_the_mark(
    store_dsn: str, rig: Any, hub: Any
) -> None:
    """Review 2 of #2335 at 4872965, finding 2: the first registration finds no connection to the guest. It
    counts as `REGISTERED` and stays bound, unconfirmed. The next fetch registers it once more as at the
    hand-over - with its turn, not marked `again` -, so the guest creates it at its turn; that answer confirms
    it, and the fetch after that marks it `again`. Once the guest accepted it the next fetch reports
    `delivered`."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Unreached(pool)
        rig(Locking(env))
        found = hub([[LISTED]] * 4, [{"state": "delivered"}])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        assert (env.turns, list(await delivery.bound(ctx)), await _confirmed(pool)) == ([], [PROMPT], None)
        assert await delivery.run_once(ctx) == 1
        assert (env.turns, env.agains, env.prompts) == ([TURN], [False], [(MAIN, PROMPT, TEXT)])
        assert await _confirmed(pool) == VM
        assert await delivery.run_once(ctx) == 1
        assert (env.turns, env.agains) == ([TURN, TURN], [False, True])
        await _accepted(pool, PROMPT)
        assert await delivery.run_once(ctx) == 1
        assert (found.reports, await delivery.bound(ctx)) == ([REPORT], {})

    _run(store_dsn, body)


@pytest.mark.usefixtures("newer")
def test_a_binding_stored_before_the_daemon_stopped_is_registered_once_more_without_the_mark(
    store_dsn: str, rig: Any, hub: Any
) -> None:
    """Review 2 of #2335 at 4872965, finding 2: the hand-over stored the binding and the daemon stopped before
    the request went out. The restarted daemon's fetch registers it with its turn and without the mark, the
    guest creates it and confirms it; only the registration after that is marked `again`."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Counting(pool)
        rig(Locking(env))
        found = hub([[LISTED]] * 2, [])
        await _idle(pool)
        await _bind(pool, KEY, PROMPT, TURN)
        restarted = _context()
        assert await delivery.run_once(restarted) == 1
        assert (env.turns, env.agains, env.prompts) == ([TURN], [False], [(MAIN, PROMPT, TEXT)])
        assert await _confirmed(pool) == VM
        assert await delivery.run_once(restarted) == 1
        assert (env.agains, found.reports) == ([False, True], [])

    _run(store_dsn, body)


@pytest.mark.usefixtures("newer")
def test_a_registration_the_guest_took_whose_answers_were_lost_stays_unmarked_and_is_settled_by_its_acceptance(
    store_dsn: str, rig: Any, hub: Any
) -> None:
    """Review 2 of #2335 at 4872965, finding 2: the guest took the registration and every answer was lost.
    Each fetch registers it once more without the mark - the guest takes the same prompt and text of its unused
    row again and creates nothing (`agent_guest.prompts`) -, it is never confirmed, and the acceptance settles
    it `delivered`."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Lost(pool)
        rig(Locking(env))
        found = hub([[LISTED]] * 3, [{"state": "delivered"}])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        assert await delivery.run_once(ctx) == 1
        assert (env.turns, env.agains, await _confirmed(pool)) == ([TURN, TURN], [False, False], None)
        await _accepted(pool, PROMPT)
        assert await delivery.run_once(ctx) == 1
        assert (found.reports, await delivery.bound(ctx), env.turns) == ([REPORT], {}, [TURN, TURN])

    _run(store_dsn, body)


@pytest.mark.parametrize("decided", ["refused", "accepted", "newer_turn"])
@pytest.mark.usefixtures("newer")
def test_an_unconfirmed_registration_is_not_sent_once_more_once_the_runner_read_its_outcome(
    store_dsn: str, rig: Any, decided: str
) -> None:
    """Review 2 of #2335 at 4872965, finding 2, the crossings the runner sees: the guest refused the
    continuation (`refused_at`, `_UNDECIDED`), accepted it, or a newer turn began (`at_turn`) before the
    registration once more. No registration goes out, so nothing the guest decided is brought back."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Counting(pool)
        rig(Locking(env))
        await _idle(pool)
        await _bind(pool, KEY, PROMPT, TURN)
        if decided == "refused":
            await _refused(pool, PROMPT, "delivery_failed")
        elif decided == "accepted":
            await _accepted(pool, PROMPT)
        else:
            await _turn(pool, ended=True)
        await delivery.again(_context(), NOTICE)
        assert (env.turns, env.prompts, await _confirmed(pool)) == ([], [], None)

    _run(store_dsn, body)


@pytest.mark.usefixtures("newer")
def test_an_unconfirmed_registration_the_guest_answers_at_a_newer_turn_is_refused_and_stays_bound(
    store_dsn: str, rig: Any
) -> None:
    """Review 2 of #2335 at 4872965, finding 2, the crossing the runner has not read yet: the guest accepted a
    newer turn - the continuation itself or another prompt - and the journal has not reached the runner when the
    registration once more is sent. The guest refuses it at its turn (`state_conflict`), nothing is created,
    and the binding stays unconfirmed for the acceptance or the newer turn to settle."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Counting(pool)
        rig(Locking(env))
        await _idle(pool)
        await _bind(pool, KEY, PROMPT, TURN)
        env.before = lambda: _turn(pool, ended=False)
        await delivery.again(_context(), NOTICE)
        assert (env.turns, env.agains, env.prompts) == ([TURN], [False], [])
        assert (list(await delivery.bound(_context())), await _confirmed(pool)) == ([PROMPT], None)

    _run(store_dsn, body)


async def _move(pool: AsyncConnectionPool[Any], vm: str) -> None:
    """A resume on another VM (`prompts.resume`): the session's record names the new VM, whose guest counts the
    session's turn (`rules.early_stop.amend`, `accepted_turns`) and holds no row of the continuation."""
    async with pool.connection() as conn:
        await records.update(conn, MAIN, vm_id=vm)


@pytest.mark.usefixtures("newer")
def test_a_registration_a_guest_of_another_vm_confirmed_is_registered_once_more_without_the_mark(
    store_dsn: str, rig: Any
) -> None:
    """Review 1 of #2335 at 50aa2f6, finding 1: the guest of the session's VM confirmed the registration, then a resume
    on another VM moved the session. The registration once more goes to the new guest with its turn and without the
    mark, so it creates it at its turn; its answer confirms it for that VM, and only the registration after that is
    marked `again`. The guest's acceptance settles it `delivered`."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Counting(pool)
        rig(Locking(env))
        await _idle(pool)
        assert await delivery.hand(_context(), NOTICE) == delivery.REGISTERED
        assert await _confirmed(pool) == VM
        await _move(pool, VM2)
        await delivery.again(_context(), NOTICE)
        assert (env.turns, env.agains, await _confirmed(pool)) == ([TURN, TURN], [False, False], VM2)
        await delivery.again(_context(), NOTICE)
        assert (env.turns, env.agains) == ([TURN] * 3, [False, False, True])
        await _accepted(pool, PROMPT)
        assert await delivery.settled(_context(), NOTICE) == delivery.DELIVERED

    _run(store_dsn, body)


@pytest.mark.parametrize("meanwhile", ["moved", "confirmed"])
@pytest.mark.usefixtures("newer")
def test_a_confirmation_that_changed_after_again_read_it_sends_nothing(
    store_dsn: str, rig: Any, meanwhile: str
) -> None:
    """Review 1 of #2335 at 50aa2f6, findings 1 and 2 (`_UNDECIDED` with the VM): `again` read the registration
    confirmed by the guest of the session's VM and the session moved to another VM before the hand-over took its lock
    (`moved`), or read it unconfirmed and that guest confirmed it meanwhile (`confirmed`, the answer to another fetch's
    registration). In the transaction that checked the guest the confirmation by the guest it goes to is no longer what
    `again` read, so nothing is sent - no marked registration to a guest without its row, no unmarked one to a guest
    that holds it - and the binding stays."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Counting(pool)
        deliverer = Locking(env)
        rig(deliverer)
        await _idle(pool)
        if meanwhile == "moved":
            assert await delivery.hand(_context(), NOTICE) == delivery.REGISTERED
        else:
            await _bind(pool, KEY, PROMPT, TURN)

        async def entered() -> None:
            if meanwhile == "moved":
                await _move(pool, VM2)
            else:
                async with pool.connection() as conn:
                    await conn.execute(delivery._REGISTERED, (VM, PROMPT, KEY))

        sent = list(env.turns)
        deliverer.entered = entered
        await delivery.again(_context(), NOTICE)
        assert (env.turns, list(await delivery.bound(_context()))) == (sent, [PROMPT])

    _run(store_dsn, body)


@pytest.mark.usefixtures("newer")
def test_again_without_a_deliverer_reads_nothing_and_sends_nothing(
    store_dsn: str, rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2335 at 50aa2f6, finding 2 (the real `again`): a daemon without a deliverer (the device not
    enrolled) neither asks for the session's turn nor reads the binding, and sends nothing."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Counting(pool)
        rig(Locking(env))
        await _idle(pool)
        assert await delivery.hand(_context(), NOTICE) == delivery.REGISTERED

        async def unread(*_args: Any) -> bool:
            raise AssertionError("the turn was read without a deliverer")

        monkeypatch.setattr(delivery, "deliverer_for", lambda _context: None)
        monkeypatch.setattr(delivery, "at_turn", unread)
        await delivery.again(_context(), NOTICE)
        assert (env.turns, env.agains, await _confirmed(pool)) == ([TURN], [False], VM)

    _run(store_dsn, body)


@pytest.mark.parametrize("gone", ["unbound", "other_notice"])
@pytest.mark.usefixtures("newer")
def test_again_sends_nothing_for_a_notice_whose_binding_is_gone(store_dsn: str, rig: Any, gone: str) -> None:
    """Review 1 of #2335 at 50aa2f6, finding 2 (the real `again`, `_CONFIRMED`): the session is idle at its turn, but
    the continuation is no longer bound to the notice - unbound once the hub took its outcome, or bound to another
    notice -, so no registration goes out."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Counting(pool)
        rig(Locking(env))
        await _idle(pool)
        if gone == "unbound":
            assert await delivery.hand(_context(), NOTICE) == delivery.REGISTERED
            await delivery.unbind(_context(), NOTICE)
        else:
            await _bind(pool, KEY2, PROMPT, TURN)
        sent = list(env.turns)
        await delivery.again(_context(), NOTICE)
        assert (env.turns, len(env.prompts)) == (sent, len(sent))

    _run(store_dsn, body)


def test_an_older_guest_that_cannot_be_reached_has_the_continuation_held(store_dsn: str, rig: Any) -> None:
    """Review 1 of #2335 at 50aa2f6, finding 2 (`drivers.deliver`): to a guest without the change the registration
    goes without a turn and nothing is bound, so a failure - also one whose answer is unknown - is no hand-over: the
    continuation is `held`, never `REGISTERED`."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        rig(Locking(Answering(pool, GuestUnreachable("prompts"))))
        await _idle(pool)
        assert await delivery.hand(_context(), NOTICE) == delivery.HELD
        assert await delivery.bound(_context()) == {}

    _run(store_dsn, body)


@pytest.mark.usefixtures("newer")
def test_a_listed_continuation_is_registered_again_until_it_is_settled(store_dsn: str, rig: Any, hub: Any) -> None:
    """Review 2 of #2335, finding 3: a restart of the guest's control process between the registration and the
    acceptance loses its queued delivery. While the hub lists the continuation and the session is still idle at its
    turn, each fetch registers it again - the same prompt with the same turn, which the guest takes and queues again -,
    and once the guest accepted it the next fetch reports `delivered`."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Counting(pool)
        rig(Locking(env))
        found = hub([[LISTED]] * 3, [{"state": "delivered"}])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        assert await delivery.run_once(ctx) == 1  # not settled: registered again
        assert (env.turns, env.prompts) == ([TURN, TURN], [(MAIN, PROMPT, TEXT)] * 2)
        await _accepted(pool, PROMPT)
        assert await delivery.run_once(ctx) == 1
        assert (found.reports, await delivery.bound(ctx), env.turns) == ([REPORT], {}, [TURN, TURN])

    _run(store_dsn, body)


@pytest.mark.usefixtures("newer")
def test_a_refused_continuation_the_hub_lists_again_is_handed_over_anew_and_taken(
    store_dsn: str, rig: Any, hub: Any
) -> None:
    """Review 1 of #2335 at 820195a, finding 2: the guest could not type the continuation (`delivery_failed`), and
    the session stays idle at its turn. The next fetch settles it `held`; the hub takes that, so it is unbound, and
    lists the case again with the same prompt. The fetch after that hands it over anew - not marked `again`, its
    refusal cleared, bound again -, and once the guest accepted it the next fetch reports `delivered`."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Counting(pool)
        rig(Locking(env))
        found = hub([[LISTED]] * 4, [{"state": "open"}, {"state": "delivered"}])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        await _refused(pool, PROMPT, "delivery_failed")
        assert await delivery.run_once(ctx) == 1
        held = {**REPORT, "outcome": delivery.HELD}
        assert (found.reports, await delivery.bound(ctx)) == ([held], {})
        assert await delivery.run_once(ctx) == 1
        assert (env.turns, env.agains, await _refused_at(pool)) == ([TURN, TURN], [False, False], False)
        assert list(await delivery.bound(ctx)) == [PROMPT]
        await _accepted(pool, PROMPT)
        assert await delivery.run_once(ctx) == 1
        assert (found.reports, await delivery.bound(ctx)) == ([held, REPORT], {})

    _run(store_dsn, body)


class LostOnce(Counting):
    """The guest takes every registration, but its answer to the first one is lost: the runner sees it unreachable that
    once."""

    async def client(self, row: Any) -> Any:
        guest = await super().client(row)
        taken = guest.register_prompt
        env = self

        async def register_prompt(*args: Any, **kwargs: Any) -> None:
            await taken(*args, **kwargs)
            if len(env.turns) == 1:
                raise GuestUnreachable("prompts")

        guest.register_prompt = register_prompt
        return guest


async def _attempt(pool: AsyncConnectionPool[Any]) -> str | None:
    """The identity of the attempt bound with the continuation (`notice_attempt`), None while none is."""
    async with pool.connection() as conn:
        query = "SELECT notice_attempt::text FROM runner.platform_prompt WHERE prompt_id = %s"
        row = await (await conn.execute(query, (PROMPT,))).fetchone()
    assert row is not None
    return None if row[0] is None else str(row[0])


async def _accepted_record(pool: AsyncConnectionPool[Any], prompt_id: str, attempt: str) -> None:
    """The guest accepted `prompt_id` and its record names the attempt it took: the journal hands its
    `prompt_accepted` to the state observers (`credentials.session_state`) and counts the turn, in the page's
    transaction (`sessions.journal`)."""
    async with pool.connection() as conn, conn.transaction():
        found = await records.get(conn, MAIN)
        assert found is not None
        body = {"state": "prompt_accepted", "prompt_id": prompt_id, "attempt": attempt, "at": AT}
        await credentials_state.observe(None, conn, found, body)
        await records.turn_began(conn, MAIN)
        await records.update(conn, MAIN, state="working")


@pytest.mark.usefixtures("newer")
def test_the_refusal_of_an_earlier_attempt_never_settles_the_registration_the_guest_created_anew(
    store_dsn: str, rig: Any, hub: Any
) -> None:
    """Review 2 of #2335 at 25f020d, finding 3, through `run_once` and the state observer: the first registration
    reaches the guest and its answer is lost. The guest refuses the delivery at the same turn and removes the row;
    before the runner reads that refusal, the next fetch registers the continuation once more without the mark and
    with a new attempt, and the guest creates it anew. The refusal the runner reads then names the first attempt and
    settles nothing; the registration after it is marked `again` with the bound attempt, and the acceptance of the row
    created anew is reported `delivered`, never `held`."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = LostOnce(pool)
        rig(Locking(env))
        found = hub([[LISTED]] * 4, [{"state": "delivered"}])
        await _idle(pool)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1  # the hand-over: taken by the guest, its answer lost
        first = env.attempts[0]
        assert (env.agains, await _confirmed(pool), await _attempt(pool)) == ([False], None, first)
        assert await delivery.run_once(ctx) == 1  # once more, unmarked: the guest creates the row anew
        second = env.attempts[1]
        assert first is not None
        assert second is not None
        assert first != second
        assert uuid7_ms(second) > uuid7_ms(first)  # the retry's attempt is the newer one (`delivery._attempt`)
        assert (env.agains, await _confirmed(pool), await _attempt(pool)) == ([False, False], VM, second)
        await _refused(pool, PROMPT, "delivery_failed", first)  # the guest's first refusal, read only now
        assert (await _refused_at(pool), await delivery.settled(ctx, NOTICE)) == (False, None)
        assert await delivery.run_once(ctx) == 1  # still undecided: registered again, marked, with the bound attempt
        assert (env.agains, env.attempts[2], found.reports) == ([False, False, True], second, [])
        await _accepted_record(pool, PROMPT, second)
        assert await delivery.run_once(ctx) == 1
        assert (found.reports, await delivery.bound(ctx)) == ([REPORT], {})

    _run(store_dsn, body)


@pytest.mark.parametrize("named", ["bound", "none", "earlier"])
@pytest.mark.usefixtures("newer")
def test_only_a_refusal_that_names_the_bound_attempt_or_none_settles_it_held(
    store_dsn: str, rig: Any, named: str
) -> None:
    """Review 2 of #2335 at 25f020d, finding 3 (`acting.prompt_refused`): the hand-over binds the identity of its
    attempt and sends it with the registration. A refusal that names it, or names none (a guest before the change),
    settles the continuation `held`; one that names another attempt marks nothing and leaves it undecided."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Counting(pool)
        rig(Locking(env))
        await _idle(pool)
        assert await delivery.hand(_context(), NOTICE) == delivery.REGISTERED
        bound = env.attempts[0]
        assert bound is not None
        assert await _attempt(pool) == bound
        attempt = {"bound": bound, "none": None, "earlier": BOUND_ATTEMPT}[named]
        await _refused(pool, PROMPT, "delivery_failed", attempt)
        expected = None if named == "earlier" else delivery.HELD
        settled = await delivery.settled(_context(), NOTICE)
        assert (await _refused_at(pool), settled) == (expected is not None, expected)

    _run(store_dsn, body)


def test_each_new_attempt_is_later_than_the_bound_one_and_every_one_this_process_made(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review 2 of #2335 at 217e299, point 2 (`delivery._attempt`): the guest refuses a registration whose attempt is
    older than the newest the prompt took, by the time of the UUIDv7. So a retry's attempt is later than the bound
    one, also when the bound one is ahead of the clock (a clock that went back), and every attempt is later than every
    one this process made before, also within one millisecond."""
    monkeypatch.setattr(delivery, "_last_attempt_ms", [0])
    ahead = uuid7(unix_ms=uuid7_ms(delivery._attempt()) + 60_000)
    retry = delivery._attempt(ahead)
    assert uuid7_ms(retry) == uuid7_ms(ahead) + 1
    following = [uuid7_ms(delivery._attempt()) for _ in range(3)]
    assert following == list(range(uuid7_ms(retry) + 1, uuid7_ms(retry) + 4))  # later still, one apart
    assert uuid7_ms(delivery._attempt(BOUND_ATTEMPT)) == following[-1] + 1  # an older bound one lowers nothing


KEY2 = "0193000c-0000-7000-8000-0000000000e4"
PROMPT2 = "0193000c-0000-7000-8000-0000000000e5"
"""A second continuation of the same session, its platform prompt stored after `PROMPT`'s."""
BOUND_ATTEMPT = "0193000c-0000-7000-8000-0000000000e6"
"""The identity of the attempt `_bind` binds with a continuation (`delivery._BIND`)."""


async def _bind(pool: AsyncConnectionPool[Any], notice_id: str, prompt_id: str, turn: int) -> None:
    """A continuation handed with its turn and bound to its notice in the runner's store (`delivery.hand`, `_BIND`),
    with the identity of its attempt (`BOUND_ATTEMPT`)."""
    async with pool.connection() as conn:
        cause = delivery.CAUSES["early_stop"]
        await acting.continuation(conn, session_id=MAIN, prompt_id=prompt_id, actor_id=None, cause=cause)
        await conn.execute(delivery._BIND, (notice_id, [notice_id], turn, BOUND_ATTEMPT, prompt_id, MAIN))


def _report(notice_id: str, outcome: str) -> dict[str, Any]:
    return {"kind": "early_stop", "outcome": outcome, "session_id": MAIN, "covers": [notice_id]}


@pytest.mark.usefixtures("newer")
def test_a_listed_continuation_bound_beyond_the_page_is_settled_not_handed(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2335 at 69f0b7e, finding 1: with a page of one (`BOUND_LIMIT`), the listed continuation's binding
    is not on the page the fetch reads; it is still read by its platform prompt (`_BOUND_LISTED`), settled `delivered`
    by the guest's acceptance and never handed or registered again. The older one on the page, no longer listed and
    passed by that newer turn, is settled `held`."""
    monkeypatch.setattr(delivery, "BOUND_LIMIT", 1)

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Counting(pool)
        rig(Locking(env))
        listed = {**LISTED, "id": KEY2, "prompt_id": PROMPT2, "covers": [KEY2]}
        found = hub([[listed]], [{"state": "delivered"}, {"state": "held"}])
        await _idle(pool)
        await _bind(pool, KEY, PROMPT, TURN)
        await _bind(pool, KEY2, PROMPT2, TURN)
        await _accepted(pool, PROMPT2)
        ctx = _context()
        assert await delivery.run_once(ctx) == 1
        assert (found.reports, env.turns, env.prompts) == ([_report(KEY2, "delivered"), _report(KEY, "held")], [], [])
        assert await delivery.bound(_context()) == {}

    _run(store_dsn, body)


@pytest.mark.usefixtures("newer")
def test_every_page_of_bound_continuations_comes_round_again(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2335 at 69f0b7e, finding 1: with a page of one (`BOUND_LIMIT`) and an older continuation that
    never settles, the newer one is still read - the next fetch reads the next page - and settled `held` by the guest's
    refusal; once a page is not full the fetch after it starts from the oldest again."""
    monkeypatch.setattr(delivery, "BOUND_LIMIT", 1)

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        rig(Locking(Counting(pool)))
        found = hub([[]] * 4, [{"state": "held"}])
        await _idle(pool)
        await _bind(pool, KEY, PROMPT, TURN)
        await _bind(pool, KEY2, PROMPT2, TURN)
        await _refused(pool, PROMPT2, "delivery_failed")
        ctx = _context()
        assert await delivery.run_once(ctx) == 0  # the first page: the older one, not settled
        assert found.reports == []
        assert await delivery.run_once(ctx) == 0  # the next page: the newer one, settled and unbound
        assert found.reports == [_report(KEY2, "held")]
        assert await delivery.run_once(ctx) == 0  # beyond the last row: an empty page, the next starts again
        assert await delivery.run_once(ctx) == 0  # the older one again
        assert (found.reports, delivery.memory(ctx).tries) == ([_report(KEY2, "held")], {})  # nothing counts reads
        assert list(await delivery.bound(_context())) == [PROMPT]

    _run(store_dsn, body)


@pytest.mark.usefixtures("newer")
def test_the_hub_s_time_holds_for_a_bound_continuation_whose_page_comes_round_before_it(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2335 at eb92495, finding 1: with a page of one (`BOUND_LIMIT`), the hub refuses the report of the
    older continuation with `Retry-After` (`429`). While the other pages are read its time is kept, so when its page
    comes round before that time it is not posted; once the time passed, its page posts it again."""
    monkeypatch.setattr(delivery, "BOUND_LIMIT", 1)
    clock = [100.0]
    monkeypatch.setattr(delivery, "_now", lambda: clock[0])

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        rig(Locking(Counting(pool)))
        refusal = HubRefusal(429, "rate_limited", retry_after=60)
        found = hub([[]] * 6, [refusal, {"state": "held"}, {"state": "held"}])
        await _idle(pool)
        await _bind(pool, KEY, PROMPT, TURN)
        await _bind(pool, KEY2, PROMPT2, TURN)
        await _refused(pool, PROMPT, "delivery_failed")
        await _refused(pool, PROMPT2, "delivery_failed")
        ctx = _context()
        await delivery.run_once(ctx)  # the older one: refused for 60 s
        await delivery.run_once(ctx)  # the newer one: taken and unbound
        await delivery.run_once(ctx)  # an empty page: the next starts again
        await delivery.run_once(ctx)  # the older one again, before the hub's time: not posted
        assert found.reports == [_report(KEY, "held"), _report(KEY2, "held")]
        clock[0] = 161.0
        async with pool.connection() as conn:  # the time kept with the binding passed as well (finding 7)
            await conn.execute("UPDATE runner.platform_prompt SET notice_not_before = now() - interval '1 second'")
        await delivery.run_once(ctx)  # an empty page after the older one
        await delivery.run_once(ctx)  # the older one after the hub's time: posted and unbound
        assert found.reports == [_report(KEY, "held"), _report(KEY2, "held"), _report(KEY, "held")]
        assert await delivery.bound(_context()) == {}

    _run(store_dsn, body)


async def _not_before(pool: AsyncConnectionPool[Any]) -> Any:
    """The hub's time of a refused report kept with the binding (`notice_not_before`)."""
    async with pool.connection() as conn:
        query = "SELECT notice_not_before FROM runner.platform_prompt WHERE prompt_id = %s"
        row = await (await conn.execute(query, (PROMPT,))).fetchone()
    assert row is not None
    return row[0]


@pytest.mark.usefixtures("newer")
def test_a_restart_of_the_daemon_keeps_the_hub_s_time_of_a_bound_continuation(
    store_dsn: str, rig: Any, hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2335 at 80407f6, finding 7: the hub refuses the report of a settled bound continuation with
    `Retry-After` (`429`, 60 s); the time is kept with the binding. The daemon restarts and loses its memory: its first
    fetch takes the time from the store and posts nothing before it passed; once it passed the report is posted, taken,
    and the binding goes with its time."""
    clock = [100.0]
    monkeypatch.setattr(delivery, "_now", lambda: clock[0])

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        rig(Locking(Counting(pool)))
        found = hub([[]] * 3, [HubRefusal(429, "rate_limited", retry_after=60), {"state": "held"}])
        await _idle(pool)
        await _bind(pool, KEY, PROMPT, TURN)
        await _refused(pool, PROMPT, "delivery_failed")
        assert await _not_before(pool) is None
        await delivery.run_once(_context())  # refused for 60 s, the time kept with the binding
        assert (found.reports, await _not_before(pool) is not None) == ([_report(KEY, "held")], True)
        restarted = _context()
        await delivery.run_once(restarted)  # a new daemon within the hub's time: nothing posted
        assert found.reports == [_report(KEY, "held")]
        assert delivery.memory(restarted).not_before[(KEY, MAIN)] > clock[0] + 50
        clock[0] += 61.0
        await delivery.run_once(restarted)  # after the hub's time: posted, taken and unbound
        assert found.reports == [_report(KEY, "held")] * 2
        assert (await delivery.bound(_context()), await _not_before(pool)) == ({}, None)

    _run(store_dsn, body)
