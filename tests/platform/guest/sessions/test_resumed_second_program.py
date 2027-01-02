"""The journal a session of the second program really writes over a pause and a resume, read by the runner's handlers
and its observers of a refused turn (`model.retry`) and of a subagent (`subagents.session_state`). It needs both sides
and lies with the guest's: this run imports the guest's session sources already, a run of the runner does not
(`tests/platform/heavy-suites.json`).

Review 2 of #5156: the guest reported a resumed conversation that waits for a prompt as `idle`, which is the end of a
turn for the runner: each resume dropped the retries of a refused turn with their counts and ended a subagent's open
instruction. The guest is the real session manager over the scripted program of the guest's suite; the runner is the
model kit over a real store."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import pytest

from agent_guest import sessions
from agent_guest.control import ControlContext
from agent_guest.control_routes import control as control_routes
from agent_runner import registry
from agent_runner.guestlink.client import JournalRecord
from agent_runner.guestlink.errors import GuestUnreachable
from agent_runner.model import retry
from agent_runner.model import session_state as model_state
from agent_runner.sessions import records
from agent_runner.sessions.consume import VmJournal
from agent_runner.subagents import instructions
from agent_runner.subagents import session_state as child_state
from agent_runner.vm import records as vm_records
from tests.platform.guest.sessions.conftest import SESSION
from tests.platform.guest.sessions.test_codex_lifecycle import state_of, wait_for
from tests.platform.guest.sessions.test_codex_session_kinds import (
    relay_upstream,  # noqa: F401 - the same stand-ins as in the guest's suite
    rollouts_of_this_user,  # noqa: F401
)
from tests.platform.guest.sessions.test_piped_suspend import SteeredLauncher, ends, launched, prompted, resumed
from tests.platform.runner.conftest import (  # noqa: F401 - the runner's fixtures, for this file only
    _archive_workers,
    _cluster_programs,
    _elected_at_an_older_hub,
    _host_memory_unmeasured,
    _no_core_list_read,
    _no_terminal_left_attached,
    _no_wait_for_the_next_order,
    _records_switch_off,
    _task_keys,
    audit_rows_the_hub_stores,
    migrated_dsn,
    runner_pg_admin,
    runner_template,
)
from tests.platform.runner.model.conftest import store_dsn  # noqa: F401
from tests.platform.runner.model.fallback_kit import T0, FKit, fallback_kit, listed, on_platform, state
from tests.platform.runner.model.kit import ALICE, model_env
from tests.platform.runner.model.test_retry import FIRST, at, child_of, row, started
from tests.platform.runner.sessions.kit import session_id

ASKED = "01a1ee56-5e00-7001-8f1b-340691d99f31"
"""The prompt whose turn the provider refuses; for the child the operation that instructs it."""
REFUSED = {"codexErrorInfo": "usageLimitExceeded"}
TOO_LONG = {"codexErrorInfo": "contextWindowExceeded"}


@dataclass
class Second:
    """The guest's session and how far the runner read its journal."""

    manager: sessions.SessionManager
    context: ControlContext
    launcher: SteeredLauncher
    read: int = 0

    def unread(self) -> list[dict[str, Any]]:
        found, _ = self.context.journal.read(after=self.read, limit=1000)
        self.read = found[-1]["seq"]
        return [record for record in found if record["kind"] in ("session.state", "session.hook")]

    def turn(self, prompt_id: str, text: str, behave: Any) -> None:
        """A prompt and the end of its turn."""
        before = len(ends(self.context))
        self.launcher.transports[-1].behave = behave
        prompted(self.manager, self.context, prompt_id, text)
        wait_for(lambda: len(ends(self.context)) > before and state_of(self.context) == "idle")


@pytest.fixture
def second(manager: sessions.SessionManager, context: ControlContext) -> Second:
    """An idle session after its first turn, which the runner has read."""
    found = Second(manager, context, launched(manager, context))
    found.unread()
    return found


def run(dsn: str, body: Callable[[FKit], Any]) -> None:
    async def main() -> None:
        async with model_env(dsn) as env, fallback_kit(env, pooled=False) as found:
            await body(found)

    asyncio.run(main())


async def told(found: FKit, second: Second, sid: str) -> str:
    """The runner reads what the guest wrote since; the state it then has."""
    vm = await vm_records.get(found.env.pool, "vm-00000001")
    assert vm is not None
    observers = [*model_state.OBSERVERS, *child_state.OBSERVERS]
    reader = VmJournal(found.kit.session_env, vm, handlers=registry.journal_handlers(), observers=observers)
    await reader.handle(
        [
            JournalRecord(
                seq=record["seq"], ts=record["ts"], session_id=sid, kind=record["kind"], body=dict(record["body"])
            )
            for record in second.unread()
        ]
    )
    return (await found.stored(sid)).state


async def facts(found: FKit) -> list[str]:
    audits = await found.kit.of_kind("audit")
    return [item["detail"]["fact"] for item in audits if item["action"] == "session.context_fact"]


def test_a_pause_between_two_refusals_keeps_the_retry_and_its_count(
    store_dsn: str,  # noqa: F811
    second: Second,
) -> None:
    """The first hand-over after a resume fails: the row stays due and the continuation follows once the agent is ready.
    Every further refusal counts on, so the bound of the retries is reached however often the session is paused."""

    async def body(found: FKit) -> None:
        sid = await started(found)
        second.turn(ASKED, "Work.", REFUSED)
        assert await told(found, second, sid) == "idle"
        assert await row(found, sid) == ("rate_limit", 0, at(T0 + FIRST), None)
        control_routes.suspend(second.context, SESSION)
        assert await told(found, second, sid) == "suspended"

        found.wall.now = T0 + FIRST
        found.set_desired(state(listed(1, on_platform(2))))
        found.guest.prompt_errors.append(GuestUnreachable("prompts"))
        await retry.run_once(found.deliverer)
        assert (await found.stored(sid)).state == "resuming"
        resumed(second.manager, second.context)
        assert await told(found, second, sid) == "idle"  # it waits for its prompt: ready, no end of a turn
        assert await row(found, sid) == ("rate_limit", 0, at(T0 + FIRST), None)
        await retry.run_once(found.deliverer)
        assert found.guest.sent()[-1] == retry.prompt_id(sid, at(T0))
        second.turn(found.guest.sent()[-1], retry.CONTINUATION, REFUSED)
        assert await told(found, second, sid) == "idle"
        again = T0 + FIRST + retry.BACKOFF_S[1]
        assert await row(found, sid) == ("rate_limit", 1, at(again), None)

        control_routes.suspend(second.context, SESSION)
        assert await told(found, second, sid) == "suspended"
        found.wall.now = again
        await retry.run_once(found.deliverer)
        resumed(second.manager, second.context)
        assert await told(found, second, sid) == "idle"
        assert await row(found, sid) == ("rate_limit", 2, at(again), at(again))
        second.turn(found.guest.sent()[-1], retry.CONTINUATION, REFUSED)
        await told(found, second, sid)
        assert await row(found, sid) == ("rate_limit", 2, at(again + retry.BACKOFF_S[2]), None)

    run(store_dsn, body)


def test_a_session_woken_without_an_instruction_left_its_failed_turn_behind(
    store_dsn: str,  # noqa: F811
    second: Second,
) -> None:
    """The hub ends an idle session for an overflow and a failed turn that no later fact answers. The guest's ready
    report is no `idle` any more, so it says that the turn is over: the overflow from before the pause does not end the
    session a person has just opened."""

    async def body(found: FKit) -> None:
        sid = await started(found)
        second.turn(ASKED, "Work.", TOO_LONG)
        assert await told(found, second, sid) == "idle"
        control_routes.suspend(second.context, SESSION)
        assert await told(found, second, sid) == "suspended"
        assert await facts(found) == ["turn_failed"]
        async with found.env.pool.connection() as conn:
            await records.update(conn, sid, state="resuming", resume_reason=records.TERMINAL_WAKE)
        resumed(second.manager, second.context)
        assert await told(found, second, sid) == "idle"
        assert await facts(found) == ["turn_failed", "turn_finished"]

    run(store_dsn, body)


def test_a_resume_leaves_the_instruction_of_a_subagent_open(
    store_dsn: str,  # noqa: F811
    second: Second,
) -> None:
    async def ended(found: FKit) -> datetime | None:
        async with found.env.pool.connection() as conn:
            instruction = await instructions.get(conn, ASKED)
        assert instruction is not None
        assert instruction.accepted_at is not None
        return instruction.ended_at

    async def body(found: FKit) -> None:
        await started(found)
        child = await child_of(found)
        async with found.env.pool.connection() as conn:
            await instructions.add(
                conn,
                operation_id=ASKED,
                child_id=child,
                parent_id=session_id(1),
                actor_id=ALICE,
                created_at=at(T0),
            )
            await instructions.delivered(conn, ASKED, at(T0))
        second.turn(ASKED, "Fix it.", REFUSED)
        assert await told(found, second, child) == "idle"
        assert await ended(found) is None
        control_routes.suspend(second.context, SESSION)
        assert await told(found, second, child) == "suspended"
        async with found.env.pool.connection() as conn:
            await records.update(conn, child, state="resuming", resume_reason=records.PLATFORM_WAKE)
        resumed(second.manager, second.context)
        assert await told(found, second, child) == "idle"
        assert await ended(found) is None
        assert await row(found, child) == ("rate_limit", 0, at(T0 + FIRST), None)
        second.turn(retry.prompt_id(child, at(T0)), retry.CONTINUATION, None)
        await told(found, second, child)
        assert await ended(found) == at(T0)  # its turn really ended now
        assert await row(found, child) is None

    run(store_dsn, body)
