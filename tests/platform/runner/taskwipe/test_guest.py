"""U-RUN-taskwipe-guest (ADR-776 section 2): the runner asks the guest of each workgroup VM a closed task's sessions ran
on to purge them (`taskwipe.guest.purge`): only a running VM whose guest knows the action; a gone VM took the
directories with its disk; a stopped VM, an older guest, a guest that asks to be asked again (`503`) and a guest that
does not answer within the control timeout are counted `left` (the wipe waits for them); a session the guest no longer
knows counts as purged; any other refusal raises, so the wipe attempt fails and is retried."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.crypto.ids import uuid7
from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.store.pool import open_pool
from agent_runner.taskwipe import guest

TASK = "01930004-0000-7000-8000-0000000000aa"
NEW, OLD, STOPPED, DELETED, UNKNOWN = "vm-0000a001", "vm-0000a002", "vm-0000a003", "vm-0000a004", "vm-0000a005"


class Guest:
    def __init__(self, calls: list[tuple[str, str, str]], vm_id: str, answers: dict[str, BaseException]) -> None:
        self.calls, self.vm_id, self.answers = calls, vm_id, answers

    async def control(self, session_id: str, action: str, *, task_id: str) -> None:
        assert task_id == TASK  # the guest drops that task's draft pull-request state
        self.calls.append((self.vm_id, session_id, action))
        if session_id in self.answers:
            raise self.answers[session_id]


async def prepared(pool: Any) -> None:
    async with pool.connection() as conn, conn.transaction():
        await conn.execute(
            "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, guest_changes, image_digest,"
            " state) VALUES ('new', 'golden-new', '2.1.330', '0.60.0', %s, 'sha256:x', 'ready'),"
            " ('old', 'golden-old', '2.1.330', '0.59.0', %s, 'sha256:x', 'retired')",
            (["ADR-776"], ["HOT-2"]),
        )
        for vm_id, golden, state in (
            (NEW, "new", "running"),
            (OLD, "old", "running"),
            (STOPPED, "new", "stopped"),
            (DELETED, "new", "deleted"),
        ):
            await conn.execute(
                "INSERT INTO runner.vm (id, lima_name, golden_version, state, control_token_hash, cpus, memory_mib)"
                " VALUES (%s, %s, %s, %s, 'h', 2, 4096)",
                (vm_id, f"lima-{vm_id}", golden, state),
            )


def env_with(pool: Any, answers: dict[str, BaseException]) -> tuple[Any, list[tuple[str, str, str]]]:
    calls: list[tuple[str, str, str]] = []

    async def client(row: Any) -> Any:
        @asynccontextmanager
        async def opened() -> AsyncIterator[Guest]:
            yield Guest(calls, row.id, answers)

        return opened()

    return SimpleNamespace(db=pool, client=client), calls


def test_each_session_is_purged_where_its_guest_can_be_asked(store_dsn: str) -> None:
    first, gone, again, slow, old, stopped, deleted, unknown = (uuid7() for _ in range(8))

    async def main() -> None:
        pool = await open_pool(store_dsn, max_size=2)
        try:
            await prepared(pool)
            answers: dict[str, BaseException] = {
                gone: GuestRefused("control", 404, "not_found"),
                again: GuestRefused("control", 503, "unavailable"),  # journal records not acknowledged yet
                slow: GuestUnreachable("control"),  # no answer within the control timeout: asked again later
            }
            env, calls = env_with(pool, answers)
            vms = [(first, NEW), (gone, NEW), (again, NEW), (slow, NEW), (old, OLD), (stopped, STOPPED)]
            vms += [(deleted, DELETED), (unknown, UNKNOWN)]
            assert await guest.purge(env, vms, TASK) == (2, 4)
            assert calls == [(NEW, first, "purge"), (NEW, gone, "purge"), (NEW, again, "purge"), (NEW, slow, "purge")]
            assert await guest.purge(env, [], TASK) == (0, 0)
        finally:
            await pool.close()

    asyncio.run(main())


@pytest.mark.parametrize(
    "failure",
    [GuestRefused("control", 409, "state_conflict"), GuestRefused("control", 400, "request_invalid")],
    ids=["state", "invalid"],
)
def test_any_other_refusal_of_the_guest_raises(store_dsn: str, failure: BaseException) -> None:
    session = uuid7()

    async def main() -> None:
        pool = await open_pool(store_dsn, max_size=2)
        try:
            await prepared(pool)
            env, _ = env_with(pool, {session: failure})
            with pytest.raises(type(failure)):
                await guest.purge(env, [(session, NEW)], TASK)
        finally:
            await pool.close()

    asyncio.run(main())


def test_without_a_session_service_a_running_vm_is_left(store_dsn: str) -> None:
    """A daemon without a session service asks no guest: a running VM's session is left, a deleted VM's is gone."""
    running, deleted = uuid7(), uuid7()

    async def main() -> None:
        pool = await open_pool(store_dsn, max_size=2)
        try:
            await prepared(pool)
            env = SimpleNamespace(db=pool, client=None)
            assert await guest.purge(env, [(running, NEW), (deleted, DELETED)], TASK) == (0, 1)
        finally:
            await pool.close()

    asyncio.run(main())


def test_the_gate_names_the_change_of_this_guest() -> None:
    assert guest.PURGE.name == "ADR-776"
