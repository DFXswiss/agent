"""U-HUB-models (timing, rule E-87, ADR-1191 section 6): the calls the ADR-1882 amendment of 2026-12-23 changes answer
within 100 ms each at a volume like production's.

The changed calls, each with its fallback path active:

- `POST /v1/device/operations` `subagent.request` of a reviewer of the preferred model that falls back - for `quota`
  (the access check of the organization's and the owner's subscription, `review_child._access`) and for `no_device`
  (the placement of the reviewer of the program, then of the ordinary child) - which records the fallback;
- `GET /v1/device/state` of the parent's device, whose task has fallbacks (`review2_fallbacks`);
- the device's report that it refused a review child for lack of capacity while no device of its program takes the
  attempt (`child_retry.start` with `_fallback`, `_operation_of`, the attempt on the base's model and its record).

The volume is the one of `test_review_child_timing` (`estate`: sessions of many owners, a long log of decisions,
limits and observations, 20,000 review children of their own combination, 50,000 production-log queries) with
`FALLBACKS` fallbacks of other tasks added. The calls of `POST /v1/device/pr-outcomes` with `review2_fallback` are
`test_merge_obligations_timing.test_a_page_of_pull_requests_of_tasks_that_fell_back_answers_within_100_ms`.
Marked `timing`: CI runs it without coverage tracing.
"""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.agents import acceptance
from agent_hub.automerge.rules import policy
from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER, SUBAGENT_RETRY
from agent_hub.models import limits
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_pinned import _desk, _obeying, _pooled
from tests.platform.hub.models.test_review_child_timing import (  # noqa: F401 - the fixtures of the volume
    BOUND,
    RUNTIME,
    TRIES,
    _other_device,
    _slowest,
    bound,
    estate,
)
from tests.platform.hub.orgs.support import new_id

pytestmark = pytest.mark.timing

FALLBACKS = 10_000
"""Fallbacks of other tasks, two rows each (the newest of a task is its reason)."""
_FALLBACK_ROWS = """
INSERT INTO hub.review2_fallback (id, task_id, program, preferred, model, reason, created_at)
SELECT gen_random_uuid(), t.task_id, 'codex-app-server', 'gpt-6.3-astra', 'claude-fable-5-2',
  (ARRAY['logs_read', 'credential', 'quota', 'start_failed', 'no_device'])[1 + k %% 5],
  %(now)s - k * interval '1 minute'
FROM (SELECT DISTINCT task_id FROM hub.session ORDER BY task_id LIMIT %(count)s) t CROSS JOIN generate_series(1, 2) k
"""


def _accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(acceptance, "accepted", lambda program: program == "codex-app-server")
    monkeypatch.setattr(policy, "gates_take_decision", lambda: True)  # every gate-work device takes it (ADR-1932)


def _print(figures: dict[str, list[float]]) -> None:
    print(
        "".join(
            f"\nE-87 {name}: {max(found) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in found]}"
            for name, found in figures.items()
        )
    )


@pytest.mark.usefixtures("estate")
def test_a_reviewer_that_falls_back_and_the_device_state_answer_within_100_ms(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    _accepted(monkeypatch)
    desk = _desk(keys)
    _pooled(keys)
    _obeying(keys, CAPACITY_MOVE, RUNTIME)
    task, session = desk.started()
    desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    keys.bill.scene.sessions[session] = (task, desk.wg)
    _other_device(keys, MODEL_ACCESS_ORDER)
    now = keys.hub.clock()
    with keys.hub.pool.connection() as connection, connection.transaction():
        connection.execute(_FALLBACK_ROWS, {"count": FALLBACKS, "now": now})
    ops = keys.bill.meter.ops
    review = {"child_model": "gpt-6.3-astra", "child_profile": "review"}

    def register() -> None:
        response = ops.register({**ops.request(session, "subagent.request"), **review})
        assert response.status_code == 200, response.text

    # `quota`: the owner's own subscription of the family is used up (the volume holds no organization record of it)
    keys.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, reason, at, until, org_id, session_id, device_id,"
        " created_at) VALUES (%s, %s, 'exhausted', 'retry_after', %s, %s, %s, %s, %s, %s)",
        new_id(), limits.own_key(keys.bill.scene.writer.id, "openai"), now - timedelta(minutes=1),
        now + timedelta(days=3), desk.org, new_id(), keys.device.id, now,
    )  # fmt: skip
    figures: dict[str, list[float]] = {}
    figures["POST /v1/device/operations subagent.request (fallback quota)"] = _slowest(register)
    keys.execute("UPDATE hub.access_limit SET ended_at = %s WHERE ended_at IS NULL AND kind = 'exhausted'", now)
    # `no_device`: no device announces the program's runtime any more
    keys.execute(
        "UPDATE hub.device SET features = %s WHERE id = %s", [MODEL_ACCESS_ORDER, CAPACITY_MOVE], keys.device.id
    )
    keys.execute(
        "UPDATE hub.device SET features = %s WHERE id = %s", [MODEL_ACCESS_ORDER, CAPACITY_MOVE], keys.issuer.id
    )
    figures["POST /v1/device/operations subagent.request (fallback no_device)"] = _slowest(register)
    reasons = keys.rows("SELECT DISTINCT reason FROM hub.review2_fallback WHERE task_id = %s", task)
    assert {row[0] for row in reasons} == {"quota", "no_device"}
    figures["GET /v1/device/state (task with fallbacks)"] = _slowest(lambda: keys.bill.meter.state(keys.device))
    assert keys.bill.meter.state(keys.device)["review2_fallbacks"][task]["reason"] == "no_device"
    _print(figures)
    assert all(max(found) < BOUND for found in figures.values()), figures


@pytest.mark.usefixtures("estate")
def test_the_refusal_of_a_review_child_that_falls_back_answers_within_100_ms(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The device refused review children of the preferred model for lack of capacity, and no device of the program
    takes their attempts: each attempt is an ordinary child on the base's model and records the fallback
    (`child_retry.start`); each single report timed."""
    _accepted(monkeypatch)
    desk = _desk(keys)
    _pooled(keys)
    _obeying(keys, SUBAGENT_RETRY, CAPACITY_MOVE, RUNTIME)
    task, session = desk.started()
    desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    keys.bill.scene.sessions[session] = (task, desk.wg)
    _other_device(keys, MODEL_ACCESS_ORDER, SUBAGENT_RETRY)
    with keys.hub.pool.connection() as connection, connection.transaction():
        connection.execute(_FALLBACK_ROWS, {"count": FALLBACKS, "now": keys.hub.clock()})
    ops = keys.bill.meter.ops
    children: list[str] = []
    for _ in range(TRIES):
        body = {**ops.request(session, "subagent.request"), "child_model": "gpt-6.3-astra", "child_profile": "review"}
        response = ops.register(body)
        assert response.status_code == 200, response.text
        child = str(response.json()["child_session_id"])
        keys.bill.scene.sessions[child] = (task, desk.wg)
        desk.walk(child, "vm_assigning", device=keys.issuer)
        children.append(child)
    # the second program runs nowhere any more: every attempt falls back
    keys.execute(
        "UPDATE hub.device SET features = %s WHERE id = %s", [MODEL_ACCESS_ORDER, SUBAGENT_RETRY], keys.issuer.id
    )
    keys.execute(
        "UPDATE hub.device SET features = %s WHERE id = %s",
        [MODEL_ACCESS_ORDER, SUBAGENT_RETRY, CAPACITY_MOVE],
        keys.device.id,
    )
    found: list[float] = []
    for child in children:
        with contracts_after():
            started = time.perf_counter()
            desk.transition(child, "failed", "capacity_exhausted", device=keys.issuer)
            found.append(time.perf_counter() - started)
    attempts = keys.rows(
        "SELECT count(*) FROM hub.session WHERE retry_of = ANY(%s::uuid[]) AND requested_model = 'claude-fable-5-2'",
        children,
    )
    assert attempts == [(TRIES,)]
    figures: dict[str, Any] = {"refusal capacity_exhausted (review child, attempt falls back)": found}
    _print(figures)
    assert max(found) < BOUND, figures
