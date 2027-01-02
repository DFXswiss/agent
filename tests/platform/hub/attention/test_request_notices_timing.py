"""U-HUB-attention (timing, ADR-1191 section 6): the requests to many people (`agent_hub.notifications.rules.
request_rule`) on a real PostgreSQL at a volume far beyond production's. The rule holds the global audit lock from its
first statement to its commit, and every push of a device that changes a task waits for that lock.

The volume: an organization with `ADMINS` further admins, `OPERATORS` operators of the platform, `NOTICES` read notices
of other kinds for each of these people, `EARLIER` read requests of the same workgroup per admin and `ORGS` read
requests of other organizations per operator. The read of the last credit change is measured on its own
(`docs/platform/hub-call-inventory/A7.md`) and has no volume here.

- `WORK notices.requests`: the slowest of `CALLS` calls of the rule, each with all its statements, once as it asks
  everybody and once as it finds everybody asked, for the admins and for the operators. A single statement is never
  slower than its call.
- `WORK notices.pushes_beside_requests`: the slowest push (`POST /v1/device/outbox`) of two devices at once that
  compete with the rule for the lock, over `ROUNDS` rounds. Each is measured at the hub (`HubTime`) and sent once the
  rule holds the lock. The client's own work is no part of it: its contract checks, whose first one loads the contracts
  for about two seconds in the process the hub runs in, wait until all rounds are over (`contracts_after`).

No test judges a time (ADR-3753): the figures go to `tests/platform/hub/measured.py` and the list of the response times
judges them."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from contextlib import closing
from contextvars import copy_context
from functools import partial
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub.db.pool import open_pool, transaction
from agent_hub.notifications import rules
from tests.platform.hub import statement_budget
from tests.platform.hub.attention.support import Situation
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.measured import measured
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime

REQUESTS, PUSHES = "notices.requests", "notices.pushes_beside_requests"
"""The rows `WORK <name>` of the list of the response times (`measured-work.csv` names their tests)."""
CALLS, ROUNDS = 50, 20
ADMINS, OPERATORS = 200, 50
NOTICES, EARLIER, ORGS = 2_500, 20, 200
WAIT_S = 30
PERSON = "('01a2d46b-0000-7000-8000-' || lpad(to_hex(n), 12, '0'))::uuid"
SEED = (
    f"INSERT INTO hub.principal (id, kind, created_at) SELECT {PERSON}, 'user', %(now)s"
    f" FROM generate_series(1, {ADMINS}) n",
    "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
    f" SELECT %(org)s, {PERSON}, 'user', 'admin', 0 FROM generate_series(1, {ADMINS}) n",
    "INSERT INTO hub.platform_role (user_id, role, granted_seq)"
    f" SELECT {PERSON}, 'operator', n FROM generate_series(1, {OPERATORS}) n",
    "INSERT INTO hub.notification (id, recipient_id, kind, org_id, wg_id, task_id, ref, created_at, read_at)"
    f" SELECT gen_random_uuid(), {PERSON}, 'task.attention', %(org)s, %(wg)s, gen_random_uuid(),"
    " 'needs_decision:question:' || m, %(now)s - make_interval(secs => m), %(now)s"
    f" FROM generate_series(1, {ADMINS}) n CROSS JOIN generate_series(1, {NOTICES}) m",
    "INSERT INTO hub.notification (id, recipient_id, kind, org_id, wg_id, ref, created_at, read_at)"
    f" SELECT gen_random_uuid(), {PERSON}, 'device.needed', %(org)s, %(wg)s, %(ref)s,"
    " %(now)s - make_interval(days => m), %(now)s"
    f" FROM generate_series(1, {ADMINS}) n CROSS JOIN generate_series(1, {EARLIER}) m",
    "INSERT INTO hub.notification (id, recipient_id, kind, ref, created_at, read_at)"
    f" SELECT gen_random_uuid(), {PERSON}, 'operator.request', 'credit_exhausted:' || o.id,"
    " %(now)s - make_interval(days => 1), %(now)s"
    f" FROM generate_series(1, {OPERATORS}) n"
    f" CROSS JOIN (SELECT gen_random_uuid() AS id FROM generate_series(1, {ORGS})) o",
)
ANSWERED = "UPDATE hub.notification SET read_at = created_at WHERE kind = 'device.needed' AND read_at IS NULL"
"""Every admin read the request, so the next one asks them all again."""


@pytest.fixture
def waiting(situation: Situation, migrated_db: HubDatabase) -> str:
    """A task that waits for a computer, beside the volume (written without triggers, as `test_inputs_timing.py` writes
    its rows)."""
    wg = situation.desk.wg
    task = situation.insert_task(wg, situation.scene.writer.id, state="scheduling")
    values = {"org": situation.desk.org, "wg": wg, "ref": wg, "now": situation.hub.clock()}
    with statement_budget.fixture_setup("waiting"), migrated_db.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        for statement in SEED:
            admin.execute(statement, values)
    quiet(migrated_db, "hub.notification", "hub.org_member", "hub.platform_role")
    _waits(situation, task, rules.NO_DEVICE)
    return task


def _waits(situation: Situation, task: str, reason: str) -> None:
    situation.desk.execute("UPDATE hub.task SET state_reason = %s WHERE id = %s", reason, task)


def _occasion(task: str, reason: str) -> rules.Occasion:
    return rules.Occasion(UUID(task), "needs_decision", reason, 1, "scheduling")


def _slowest(connection: psycopg.Connection[Any], call: Callable[[], int], expected: int) -> float:
    """The slowest of `CALLS` calls, each in a transaction that is rolled back; each tells `expected` people."""
    worst = 0.0
    for _ in range(CALLS):
        with connection.transaction(force_rollback=True):
            started = time.perf_counter()
            told = call()
            worst = max(worst, time.perf_counter() - started)
        assert told == expected
    return worst


@pytest.mark.timing
def test_the_requests_to_many_people_are_measured_at_volume(situation: Situation, waiting: str) -> None:
    cases = (
        ("admins", rules.DEVICE_MISSING, rules.NO_DEVICE, ADMINS + 1),  # the scene has an admin of its own
        ("operators", rules.CREDIT_EMPTY, rules.CREDIT_EXHAUSTED, OPERATORS),
    )
    for people, reason, waits, count in cases:
        _waits(situation, waiting, waits)
        occasion = _occasion(waiting, reason)
        with situation.hub.pool.connection() as connection:

            def ask(connection: psycopg.Connection[Any] = connection, occasion: rules.Occasion = occasion) -> int:
                return len(rules.request_rule(connection, occasion, situation.hub.clock))

            measured(REQUESTS, _slowest(connection, ask, count), f"asks {count} {people}, the slowest of {CALLS}")
            with connection.transaction(force_rollback=True):
                assert ask() == count
                measured(REQUESTS, _slowest(connection, ask, 0), f"finds {people} asked, the slowest of {CALLS}")


@pytest.mark.timing
def test_the_pushes_beside_the_requests_to_many_people_are_measured(
    situation: Situation,
    waiting: str,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outbox, occasion = situation.ops.outbox, _occasion(waiting, rules.DEVICE_MISSING)
    devices = (situation.scene.device, situation.scene.other_device)
    pushing = [(device, outbox.session(device)[1]) for device in devices]
    locked = threading.Event()
    lock = rules._lock

    def told(*args: Any) -> None:
        lock(*args)
        locked.set()

    monkeypatch.setattr(rules, "_lock", told)
    stack = situation.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(situation.hub.app, "middleware_stack", hub_time)
    failures: list[BaseException] = []

    def run(work: Callable[[], None]) -> None:
        try:
            work()
        except BaseException as error:
            failures.append(error)

    def push(device: Any, item: dict[str, Any]) -> None:
        response = outbox.push(item, device=device, pace=False)
        assert response.status_code == 200, response.text
        assert [found["status"] for found in response.json()["results"]] == ["ok"]

    writer = parse_connection_string(migrated_db.writer_url)
    with contracts_after(), closing(open_pool(writer, min_size=1, max_size=1)) as pool:

        def ask() -> None:
            with transaction(pool) as connection:
                assert len(rules.request_rule(connection, occasion, situation.hub.clock)) == ADMINS + 1

        for number in range(ROUNDS):
            situation.hub.clock.advance(1)
            owner.execute(ANSWERED)
            state = "working" if number % 2 else "idle"
            items = [
                (device, outbox.transition(outbox.position(device) + 1, session, state)) for device, session in pushing
            ]
            locked.clear()
            holder = threading.Thread(target=run, args=(ask,))
            # a thread sees the open `contracts_after` only in a copy of this context
            pushes = [
                threading.Thread(target=copy_context().run, args=(run, partial(push, device, item)))
                for device, item in items
            ]
            holder.start()
            assert locked.wait(WAIT_S), failures
            for thread in pushes:
                thread.start()
            for thread in (holder, *pushes):
                thread.join(WAIT_S)
                assert not thread.is_alive()
            assert failures == []
    assert len(hub_time.seconds) == ROUNDS * len(pushing)
    measured(PUSHES, max(hub_time.seconds), f"two devices beside a request to {ADMINS + 1} admins, {ROUNDS} rounds")
