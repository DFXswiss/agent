"""U-HUB-models (timing, rule E-87, ADR-1191 sections 2 and 6): the calls that choose among an organization's
subscriptions of the second program (ADR-1882, "Amendment of 2026-12-24: several subscriptions of the second program per
organization") answer within 100 ms for every single call with 201 records - the primary one and `RECORDS` further ones,
the most an organization holds (`agent_hub.credentials.records.MAX_SUBSCRIPTIONS`) -, each with a limit that ended, a
limit that holds and a reading, so every read of the choice finds rows for every record; all but one are used up.

The volume behind them is the one of `test_review_child_timing` (`estate`: sessions of many owners, a long log of
decisions, limits and observations). Both devices announce `model.program_records` and hold the organization's key.
Every statement the hub runs over the bound fails the test by itself (`tests/platform/hub/statement_budget.py`).
Marked `timing`: CI runs it without coverage tracing."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.agents import acceptance
from agent_hub.automerge.rules import policy
from agent_hub.credentials.records import MAX_SUBSCRIPTIONS
from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER, PROGRAM_RECORDS
from agent_hub.http import timing
from agent_hub.models import access, limits
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _current
from tests.platform.hub.models.test_pinned import CODEX_LOGIN, _desk, _obeying, _pooled, _put
from tests.platform.hub.models.test_review2_fallback_timing import _at_hub
from tests.platform.hub.models.test_review_child_org import _holds_key, _org_record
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
from tests.platform.hub.quiet import quiet

pytestmark = [pytest.mark.timing, pytest.mark.usefixtures("estate")]

RECORDS = 200
"""The further records of the organization beside its primary one."""
_FURTHER = """
INSERT INTO hub.credential
SELECT (jsonb_populate_record(c, jsonb_build_object('id', overlay(gen_random_uuid()::text placing '7' from 15 for 1),
  'is_primary', false))).*
FROM hub.credential c, generate_series(1, %(count)s) WHERE c.id = %(record)s
"""
"""Copies of the primary record; their IDs are of version 7, as the contract of an access order wants them."""
_LIMITS = """
INSERT INTO hub.access_limit (id, access_key, kind, at, until, ended_at, org_id, session_id, device_id, created_at)
SELECT gen_random_uuid(), c.id::text, 'exhausted', %(now)s - interval '1 hour', %(now)s + interval '3 days',
  CASE WHEN k = 1 OR c.id = %(free)s THEN %(now)s - interval '1 minute' END, c.owner_id, gen_random_uuid(),
  %(device)s, %(now)s
FROM hub.credential c, generate_series(1, 2) k WHERE c.owner_id = %(org)s AND c.kind = 'openai_subscription'
"""
_READINGS = """
INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)
SELECT c.id, c.owner_id, jsonb_build_array(jsonb_build_object('window', 'five_hour', 'used_percent', 20,
  'resets_at', %(resets)s::text, 'severity', NULL)), false, %(now)s - interval '5 minutes', %(device)s
FROM hub.credential c WHERE c.owner_id = %(org)s AND c.kind = 'openai_subscription'
"""


def _load(keys: Keys, statement: str, **values: Any) -> None:
    with keys.hub.pool.connection() as connection, connection.transaction():
        connection.execute(statement, values)


@pytest.fixture
def free(keys: Keys, estate: None, migrated_db: HubDatabase) -> str:  # noqa: F811 - the imported fixture
    """The organization's 201 records, loaded as the fixture's setup (`statement_budget.fixture_setup`): their bulk
    loads are test data, never a call of the hub; the database is quiet before the first timed call (`quiet`). The one
    free record, a further one."""
    with statement_budget.fixture_setup("free"):
        found = _records(keys)
        quiet(migrated_db, "hub.credential", "hub.access_limit", "hub.subscription_quota")
        return found


def _records(keys: Keys) -> str:
    assert RECORDS == MAX_SUBSCRIPTIONS
    org = _desk(keys).org
    primary = _org_record(keys)
    _load(keys, _FURTHER, count=RECORDS, record=primary)
    [(free,)] = keys.rows(
        "SELECT id::text FROM hub.credential WHERE owner_id = %s AND kind = 'openai_subscription' AND NOT is_primary"
        " ORDER BY id DESC LIMIT 1",
        org,
    )
    now = keys.hub.clock()
    values = {
        "org": org,
        "now": now,
        "free": free,
        "device": keys.device.id,
        "resets": format_time(now + timedelta(hours=2)),
    }
    _load(keys, _LIMITS, **values)
    _load(keys, _READINGS, **values)
    assert keys.rows(
        "SELECT count(*) FROM hub.credential WHERE owner_id = %s AND kind = 'openai_subscription'", org
    ) == [(RECORDS + 1,)]
    _holds_key(keys)
    return str(free)


def _report(figures: dict[str, list[float]]) -> None:
    for name, found in figures.items():
        print(f"\nE-87 {name}: {max(found) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in found]}")
    assert all(max(found) < BOUND for found in figures.values()), figures


def test_the_decision_over_201_program_records_answers_within_100_ms(keys: Keys, free: str) -> None:
    """The start of a main session pinned to the second program and every later decision of it."""
    desk = _desk(keys)
    _obeying(keys, RUNTIME, PROGRAM_RECORDS)
    assert _put(keys, CODEX_LOGIN).status_code == 200
    _task, session = desk.started()
    assert _current(keys, session)[1:4] == ("subscription", "shared", free)
    hub = keys.hub

    def again() -> None:
        with hub.pool.connection() as connection, connection.transaction():
            access.decide(
                connection,
                session,
                hub.clock(),
                trigger=access.REFUSAL,
                again=True,
                catalog=hub.config.model_catalog,
                root_key=hub.config.platform_root_key,
            )

    def steps() -> None:
        with hub.pool.connection() as connection:
            facts = access.facts_of(connection, session, hub.clock(), hub.config.platform_root_key)
            assert facts is not None
            assert len(list(access.org_program_steps(connection, facts))) == RECORDS + 1

    _report({"access.decide (201 records)": _slowest(again), "org_program_steps (201 records)": _slowest(steps)})
    assert _current(keys, session)[1:4] == ("subscription", "shared", free)


def test_the_requests_of_a_review_2_over_201_program_records_answer_within_100_ms(
    keys: Keys, free: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """`subagent.request` of the reviewer - on the one free record, and falling back once that is used up as well -, the
    device state of the reviewer's device, the model picker and "My subscriptions" of a member. The hub's own figures of
    the first two and of their statements (ADR-1191 section 2) are printed and held to the bound as well."""
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    monkeypatch.setattr(acceptance, "accepted", lambda program: program == "codex-app-server")
    monkeypatch.setattr(policy, "gates_take_decision", lambda: True)  # every gate-work device takes it (ADR-1932)
    desk = _desk(keys)
    _pooled(keys)
    _obeying(keys, CAPACITY_MOVE, RUNTIME, PROGRAM_RECORDS)
    task, session = desk.started()
    desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    keys.bill.scene.sessions[session] = (task, desk.wg)
    _other_device(keys, MODEL_ACCESS_ORDER, PROGRAM_RECORDS)
    ops = keys.bill.meter.ops
    review = {"child_model": "gpt-6.3-astra", "child_profile": "review"}

    def register() -> None:
        response = ops.register({**ops.request(session, "subagent.request"), **review})
        assert response.status_code == 200, response.text

    def read(path: str) -> Any:
        response = keys.bill.scene.reader.browser.get(path)
        assert response.status_code == 200, response.text
        return response.json()

    caplog.clear()
    statements = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", statements)
    figures = {"POST /v1/device/operations subagent.request (201 records)": _slowest(register)}
    children = keys.rows(
        "SELECT a.key FROM hub.session s JOIN hub.session_access a ON a.session_id = s.id"
        " WHERE s.parent_session_id = %s",
        session,
    )
    assert children == [(free,)] * TRIES
    figures["GET /v1/device/state (201 records)"] = _slowest(lambda: keys.bill.meter.state(keys.issuer))
    figures["GET /v1/orgs/{org}/models (201 records)"] = _slowest(lambda: read(f"/v1/orgs/{desk.org}/models"))
    listed: list[Any] = []
    figures["GET /v1/me/subscriptions (201 records)"] = _slowest(lambda: listed.append(read("/v1/me/subscriptions")))
    records = keys.rows(
        "SELECT id::text FROM hub.credential WHERE owner_id = %s AND kind = 'openai_subscription'", desk.org
    )
    assert all(record in str(listed[-1]) for (record,) in records)
    figures["GET /v1/me/subscriptions/summary (201 records)"] = _slowest(lambda: read("/v1/me/subscriptions/summary"))
    # now every record is used up, and so is the owner's own subscription, which the walk would take next
    keys.execute("UPDATE hub.access_limit SET ended_at = NULL WHERE access_key = %s", free)
    now = keys.hub.clock()
    keys.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, reason, at, until, org_id, session_id, device_id,"
        " created_at) VALUES (%s, %s, 'exhausted', 'retry_after', %s, %s, %s, %s, %s, %s)",
        new_id(), limits.own_key(keys.bill.scene.writer.id, "openai"), now - timedelta(minutes=1),
        now + timedelta(days=3), desk.org, new_id(), keys.device.id, now,
    )  # fmt: skip
    figures["POST /v1/device/operations subagent.request (201 records, fallback)"] = _slowest(register)
    assert keys.rows("SELECT DISTINCT reason FROM hub.review2_fallback WHERE task_id = %s", task) == [("quota",)]
    hub = _at_hub(caplog)
    for route, calls in hub.items():
        print(f"\nE-87 hub {route}: every call (ms, statements, db ms) {calls}")
    owned = [item for item in statements.snapshot().statements if "/v1/" in item.owner]
    for item in sorted(owned, key=lambda found: -found.largest)[:6]:
        print(f"\nE-87 statement {item.largest * 1000:.1f} ms x{item.count} {item.owner}: {item.shape.text[:150]}")
    _report(figures)
    assert {route: len(calls) for route, calls in hub.items()} == {
        "POST /v1/device/operations": 2 * TRIES,
        "GET /v1/device/state": TRIES,
    }
    assert all(call[0] < BOUND * 1000 for calls in hub.values() for call in calls), hub
    assert owned
    assert all(item.largest < BOUND for item in owned)
