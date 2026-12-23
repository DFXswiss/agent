"""U-HUB-models (timing, ADR-1191 sections 2 and 6): the calls DFXswiss/intern#787 item 2 changes answer within 100 ms
each at a volume like production's.

The changed calls: the registration of a `subagent.request` whose reviewer of the second program the hub refuses -
`logs_read` (check H4b), `credential_missing` (H4b) and `no_device` (the placement, whose own answer says why,
`children.ChildPlace`) - with the reason written in the decision's `UPDATE`; the repetition of such a registration
(`register._replay`, whose `SELECT` of the operation row reads `refusal_reason`); and the task's attention record
(`attention.store.refresh`, whose rule 3b reads `refusal_reason` from the rows `_LAST_TURN` reads anyway). The volume is
`test_review_child_timing`'s (`estate`) with `OPERATIONS` operations of other sessions added - a tenth of them refused
`combination_unavailable`, a quarter of those with a reason - and `OWN` operations of the measured main session, most of
them refused `combination_unavailable` without a reason, the worst case of rule 3b's filter; it is an estimate of
production's: no production row was read. Each single call is timed (`_slowest`), and `statement_budget` fails the
test for any statement beyond its budget; the plans of the three changed statements are printed (`EXPLAIN ANALYZE`)."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.agents import acceptance
from agent_hub.attention import derive
from agent_hub.attention import store as attention
from agent_hub.automerge.rules import policy
from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER, REVIEW2_REFUSAL
from agent_hub.sessions.effects import Effects
from tests.platform.hub import statement_budget
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_pinned import _desk, _obeying, _pooled
from tests.platform.hub.models.test_review_child_timing import (  # noqa: F401 - the fixtures of the volume
    BOUND,
    RUNTIME,
    TRIES,
    _other_device,
    bound,
    estate,
)
from tests.platform.hub.orgs.support import new_id

pytestmark = pytest.mark.timing

OPERATIONS = 1_000_000
OWN = 5_000
ASTRA = "gpt-6.3-astra"
_OTHERS = """
INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, error_code,
  created_at, decided_at, refusal_reason)
SELECT gen_random_uuid(), s.org_id, s.wg_id, s.task_id, s.id, COALESCE(s.device_id, %(device)s), s.owner_id,
  CASE WHEN g %%10 = 0 THEN 'subagent.request' ELSE 'github.get_pull_request' END,
  CASE WHEN g %%10 = 0 THEN 'rejected' ELSE 'succeeded' END,
  CASE WHEN g %%10 = 0 THEN 'combination_unavailable' END,
  %(now)s - g * interval '1 second', %(now)s - g * interval '1 second',
  CASE WHEN g %%40 = 0 THEN 'logs_read' END
FROM generate_series(1, %(count)s) g
JOIN (SELECT row_number() OVER (ORDER BY x.id) - 1 AS n, x.* FROM
  (SELECT * FROM hub.session WHERE depth = 0 ORDER BY id LIMIT 1000) x) s ON s.n = g %%1000
"""
_OWN = """
INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, error_code,
  created_at, decided_at)
SELECT gen_random_uuid(), s.org_id, s.wg_id, s.task_id, s.id, s.device_id, s.owner_id, 'subagent.request', 'rejected',
  'combination_unavailable', %(now)s - g * interval '1 millisecond', %(now)s - g * interval '1 millisecond'
FROM generate_series(1, %(count)s) g, hub.session s WHERE s.id = %(session)s
"""


def _timed(call: Callable[[], object]) -> list[float]:
    found = []
    for _ in range(TRIES):
        with contracts_after():
            started = time.perf_counter()
            call()
            found.append(time.perf_counter() - started)
    return found


def _plan(connection: psycopg.Connection[Any], statement: str, params: Any) -> str:
    rows = connection.execute("EXPLAIN (ANALYZE, BUFFERS) " + statement, params).fetchall()
    return "\n".join(str(row[0]) for row in rows)


def _plans(keys: Keys, connection: psycopg.Connection[Any], session: str, newest: object) -> dict[str, str]:
    """The plans of the three statements the change touches, on the volume (`EXPLAIN ANALYZE`): the repetition's read
    of the operation row, rule 3b's read of the last turn and the decision's `UPDATE` (rolled back)."""
    earlier = keys.hub.clock() - timedelta(days=30)
    plans = {
        "replay SELECT": _plan(
            connection,
            "SELECT session_id, task_id, wg_id, type, created_at, dedupe_epoch, dedupe_tag, params_event_id,"
            " duplicate_of, github_identity, triggered_by, device_id, boot_key, boot_sig, refusal_reason"
            " FROM hub.operation WHERE id = %s",
            (newest,),
        ),
        "rule 3b _LAST_TURN": _plan(
            connection,
            attention._LAST_TURN,
            {
                "session": session,
                "turn": earlier,
                "prompt": earlier,
                "refused": sorted(derive.REFUSED_STATES),
                "codes": list(derive.BLOCKING_CODES),
                "succeeded": derive.SUCCEEDED,
            },
        ),
    }
    with connection.transaction(force_rollback=True):  # the plan only: the row stays as the registration wrote it
        plans["decision UPDATE"] = _plan(
            connection,
            "UPDATE hub.operation SET state = %s, error_code = %s, duplicate_of = %s, decided_at = %s,"
            " executor_id = %s, refusal_reason = %s WHERE id = %s",
            ("rejected", "combination_unavailable", None, keys.hub.clock(), None, "logs_read", newest),
        )
    return plans


def _logs_read(keys: Keys, task: str, session: str) -> None:
    desk = _desk(keys)
    now = desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.log_query (operation_id, attempt, org_id, wg_id, task_id, session_id, owner_id, device_id,"
        " logql, range_start, range_end, row_limit, direction, outcome, entries, started_at, finished_at)"
        " VALUES (%s, 1, %s, %s, %s, %s, %s, %s, '{app=\"api\"}', %s, %s, 100, 'backward', 'ok', 3, %s, %s)",
        new_id(), desk.org, desk.wg, task, session, desk.scene.writer.id, desk.scene.device.id,
        now - timedelta(hours=1), now, now, now,
    )  # fmt: skip


@pytest.fixture
def scene(request: pytest.FixtureRequest, keys: Keys, owner: psycopg.Connection[Any]) -> tuple[str, str]:
    """A working main session of a first-program task on the scene's device, the other device online with room, and
    the operations of the volume (module docstring) loaded as the fixture's setup (`statement_budget.fixture_setup`:
    test data, never a call of the hub); its task and session. The hub's clock then moves on, so every registration of
    the test is decided after the task's first prompt (rule 3b reads only those)."""
    request.getfixturevalue("estate")  # the volume of `test_review_child_timing` first
    desk = _desk(keys)
    # the scene's own test data (a request of the hub inside stays measured, `statement_budget.fixture_setup`)
    with statement_budget.fixture_setup("scene"):
        _pooled(keys)
        _obeying(keys, CAPACITY_MOVE, RUNTIME, REVIEW2_REFUSAL)
        task, session = desk.started()
        desk.walk(session, "vm_assigning", "prompt_delivering", "working")
        keys.bill.scene.sessions[session] = (task, desk.wg)
        _other_device(keys, MODEL_ACCESS_ORDER)
        with keys.hub.pool.connection() as connection, connection.transaction():
            now = keys.hub.clock()
            others = {"count": OPERATIONS, "now": now - timedelta(days=1), "device": keys.device.id}
            connection.execute(_OTHERS, others)
            connection.execute(_OWN, {"count": OWN, "now": now, "session": session})
        owner.execute("ANALYZE hub.operation")
    keys.hub.clock.advance(1)
    return task, session


def test_the_refusal_its_repetition_and_the_attention_answer_within_100_ms_at_production_volume(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, scene: tuple[str, str]
) -> None:
    monkeypatch.setattr(acceptance, "accepted", lambda program: program == "codex-app-server")
    monkeypatch.setattr(policy, "gates_take_decision", lambda: True)
    desk = _desk(keys)
    task, session = scene
    ops = keys.bill.meter.ops
    figures: dict[str, list[float]] = {}
    bodies: list[dict[str, Any]] = []

    def refused(reason: str) -> None:
        body = {**ops.request(session, "subagent.request"), "child_model": ASTRA, "child_profile": "review"}
        response = ops.register(body)
        assert response.status_code == 200, response.text
        assert response.json().get("review2_refused") == {"reason": reason}, response.text
        bodies.append(body)

    # no_device: the other device runs no second program (the placement answers why, nothing is read again)
    keys.execute(
        "UPDATE hub.device SET features = %s WHERE id = %s", [MODEL_ACCESS_ORDER, REVIEW2_REFUSAL], keys.issuer.id
    )
    figures["POST /v1/device/operations subagent.request refused no_device"] = _timed(lambda: refused("no_device"))
    # logs_read: the task read production logs (check H4b, before any placement)
    _logs_read(keys, task, session)
    figures["POST /v1/device/operations subagent.request refused logs_read"] = _timed(lambda: refused("logs_read"))
    replayed = iter(list(bodies[-TRIES:]))

    def again() -> None:
        response = ops.register(next(replayed))
        assert response.json()["replayed"] is True

    figures["POST /v1/device/operations repetition of a refused reviewer"] = _timed(again)
    # credential_missing: a task of an owner without any record of the family (H4b's reads of the records)
    admin = keys.bill.scene.admin
    other_task, other_session = desk.started(admin)
    [(placed,)] = keys.rows("SELECT device_id::text FROM hub.session WHERE id = %s", other_session)
    runs_on = {keys.device.id: keys.device, keys.issuer.id: keys.issuer}[placed]
    desk.walk(other_session, "vm_assigning", "prompt_delivering", "working", device=runs_on)
    keys.bill.scene.sessions[other_session] = (other_task, desk.wg)

    def credential() -> None:
        request = ops.request(other_session, "subagent.request", device=runs_on)
        body = {**request, "child_model": ASTRA, "child_profile": "review"}
        response = ops.register(body, runs_on)
        assert response.json().get("review2_refused") == {"reason": "credential_missing"}, response.text

    figures["POST /v1/device/operations subagent.request refused credential_missing"] = _timed(credential)
    # the attention record of the task once its main session ended its turn (rule 3b reads the reason)
    desk.walk(session, "idle")
    with keys.hub.pool.connection() as connection:

        def refresh() -> None:
            with connection.transaction():
                attention.refresh(connection, task, keys.hub.clock(), Effects())

        figures["attention.store.refresh (rule 3b with a refused reviewer)"] = _timed(refresh)
        [(category, reason)] = keys.rows("SELECT category, reason FROM hub.task_attention WHERE task_id = %s", task)
        assert (category, reason) == ("blocked", "review2_logs_read")
        plans = _plans(keys, connection, session, bodies[-1]["operation_id"])
    print(
        "".join(
            f"\nE-787 {name}: {max(found) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in found]}"
            for name, found in figures.items()
        )
    )
    for name, plan in plans.items():
        print(f"\nE-787 plan {name}:\n{plan}")
    assert all(max(found) < BOUND for found in figures.values()), figures
