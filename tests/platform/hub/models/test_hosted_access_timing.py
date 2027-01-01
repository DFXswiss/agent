"""U-HUB-models (timing, rule E-87, ADR-371 section 1): what the hub reads about hosted orchestrators that wait for an
access stays within the maximum per call, for both agent programs: whether a subscription of the organization that
serves one counts for it on a device its task may run on (`agent_hub.sessions.model_kinds.pooled`), at each of its
callers.

The scene, chosen, not read from production: the owner is a member of `EMPTY_ORGS` organizations in which the device
acts and that have no subscription, all of them asked before the one that serves (`access.pool_org` takes the first by
ID), which holds `SUBSCRIPTIONS` further ones of the first program, or its record of the second. `REPORT` hosted
orchestrators of the owner failed for want of an access.

Measured, each call strict below the maximum, no percentile, `TRIES` times:

- `model_retry.planned`: the failure of one of them, in the transaction that stores it;
- `recovery._model_credential`: the decision about the platform's own attempt after it;
- `model_kinds.pooled` over `model_retry.RETRY_BATCH`: the write of a credential by the owner, which judges the hosted
  orchestrators it does not continue itself as well while no other task waits for the credential;
- `model_kinds.pooled` over `REPORT`: a device's report on its pull requests (`contexts.watch._startable`), the most
  tasks one report names."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import combinations, pinning
from agent_hub.contexts import watch
from agent_hub.device.features import AGENT_CODEX, PROGRAM_SESSIONS
from agent_hub.http import maximum
from agent_hub.profiles.model import BUILTIN, ORCHESTRATOR
from agent_hub.sessions import model_kinds, model_retry, recovery, retry
from agent_hub.sessions.taskstate import lock_task
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import T0, _further, _private_org, _session, _task
from tests.platform.hub.models.test_pinned import _desk
from tests.platform.hub.models.test_review_child_org import _holds_key, _org_record
from tests.platform.hub.scheduler import access_cases
from tests.platform.hub.scheduler.access_cases import WALKS, Case

pytestmark = pytest.mark.timing

BOUND = maximum.DEFAULT_SECONDS
TRIES = 10
EMPTY_ORGS = 20
SUBSCRIPTIONS = 50
REPORT = watch.ITEMS_MAX

_EMPTY = (
    "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
    " SELECT ('00000000-0000-7000-8000-' || lpad(g::text, 12, '0'))::uuid, false,"
    " ('00000000-0000-7000-8001-' || lpad(g::text, 12, '0'))::uuid, %(owner)s, %(at)s, 0, ''"
    " FROM generate_series(1, %(count)s) g",
    "INSERT INTO hub.wg (id, org_id, is_default, created_seq)"
    " SELECT default_wg, id, true, 0 FROM hub.org WHERE id < '00000000-0000-7000-8001-000000000000'",
    "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
    " SELECT o.id, m.id, m.kind, m.role, 0 FROM hub.org o CROSS JOIN (VALUES (%(owner)s::uuid, 'user', 'member'),"
    " (%(device)s::uuid, 'device', 'device')) m(id, kind, role) WHERE o.id < '00000000-0000-7000-8001-000000000000'",
)
"""Organizations with an ID before every other one, each with the owner and the device and without a subscription."""


@pytest.mark.parametrize("case", WALKS.values(), ids=WALKS)
def test_the_reads_about_hosted_orchestrators_without_an_access_stay_within_the_maximum(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, case: Case
) -> None:
    writer, second = keys.bill.scene.writer.id, case is access_cases.SECOND
    device = keys.bill.platform(keys.device)
    private = _private_org(keys, device)
    values = {"owner": writer, "device": device.id, "at": T0, "count": EMPTY_ORGS}
    with keys.hub.pool.connection() as connection:
        for statement in _EMPTY:
            connection.execute(statement, values if "%(" in statement else None)
    profile = json.dumps(BUILTIN[ORCHESTRATOR].as_json())
    sessions = []
    for _index in range(REPORT):
        session = _session(keys, device, org_id=private, state="failed", state_reason=case.reason)
        _task(keys, session, org_id=private, agent_profile=profile)
        sessions.append(session)
    tasks = dict(keys.rows("SELECT id::text, task_id FROM hub.session WHERE id = ANY(%s::uuid[])", sessions))
    if case.pin is not None:
        pin = pinning.SECOND if second else combinations.find(*case.pin)
        assert pin is not None
        with keys.hub.pool.connection() as connection:
            for task in tasks.values():
                pinning.store(connection, task, pin, T0)
    access_cases.lacking(_desk(keys), case, *sessions)
    # both devices of the workgroup run either program, so both are judged
    runs = [AGENT_CODEX, PROGRAM_SESSIONS]
    keys.execute("UPDATE hub.device SET features = %s WHERE id = ANY(%s::uuid[])", runs, [device.id, keys.issuer.id])
    if second:
        _org_record(keys)
        _holds_key(keys)
    else:
        for _index in range(SUBSCRIPTIONS):
            _further(keys, writer, 20)
    attempt = object()
    monkeypatch.setattr(retry, "planned", lambda *_args: attempt)
    first, now = UUID(sessions[0]), keys.hub.clock()
    figures: dict[str, float] = {}
    with keys.hub.pool.connection() as connection, connection.transaction():
        connection.execute("ANALYZE")
        row = lock_task(connection, tasks[sessions[0]])
        assert row is not None
        failed = {
            UUID(session): dict(model_kinds.facts_of(connection, UUID(session), case.reason)) for session in sessions
        }
        some = dict(list(failed.items())[: model_retry.RETRY_BATCH])
        calls: dict[str, tuple[Callable[[], Any], object]] = {
            "the failure": (lambda: model_retry.planned(connection, row, first, case.reason, now), attempt),
            "the platform's attempt": (
                lambda: recovery._model_credential(connection, row, first, case.reason, now),
                True,
            ),
            "the write": (
                lambda: model_kinds.pooled(connection, some, since_start=True),
                dict.fromkeys(some, model_kinds.Served(True)),
            ),
            "the report": (
                lambda: model_kinds.pooled(connection, failed),
                dict.fromkeys(failed, model_kinds.Served(True)),
            ),
        }
        for name, (call, wanted) in calls.items():
            for _try in range(TRIES):
                began = time.perf_counter()
                found = call()
                figures[name] = max(figures.get(name, 0.0), time.perf_counter() - began)
                assert found == wanted, name
    print({name: f"{value * 1000:.1f} ms" for name, value in figures.items()})
    assert {name: value for name, value in figures.items() if value >= BOUND} == {}
