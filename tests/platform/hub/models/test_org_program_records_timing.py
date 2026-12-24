"""U-HUB-models (timing, rule E-87, ADR-1191 sections 2 and 6): the calls that choose among an organization's
subscriptions of the second program (ADR-1882, "Amendment of 2026-12-24: several subscriptions of the second program per
organization") answer within 100 ms for every single call with 201 records - the primary one and `RECORDS` further ones,
the most an organization holds (`agent_hub.credentials.records.MAX_SUBSCRIPTIONS`) -, each with a limit that ended, a
limit that holds and a reading, so every read of the choice finds rows for every record; all but one are used up.

Two more scenes: an admin's private organization that is served for the organization, at the most candidates the
volume bound lets through (`shared.ADMIN_PRIVATE_LIMIT`) and above it, and `DEVICES` devices assigned to `WORKGROUPS`
workgroups of the organization each, of which none - every deployment before the runner's part - or every one opens
further records (`shared.TAKES_FURTHER`).

The volume behind them is the one of `test_review_child_timing` (`estate`: sessions of many owners, a long log of
decisions, limits and observations). Both devices announce `model.program_records` and hold the organization's key.
Every statement the hub runs over the bound fails the test by itself (`tests/platform/hub/statement_budget.py`).
Marked `timing`: CI runs it without coverage tracing."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import acceptance, review2_fallback, review_child
from agent_hub.agents.review2_fallback import Fallback
from agent_hub.automerge.rules import policy
from agent_hub.credentials.records import MAX_SUBSCRIPTIONS
from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER, PROGRAM_RECORDS
from agent_hub.http import timing
from agent_hub.models import access, limits
from agent_hub.subscriptions import shared
from agent_hub.subscriptions.shared import ADMIN_PRIVATE_LIMIT
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _current
from tests.platform.hub.models.test_admin_private_access import _program_offered, _scene
from tests.platform.hub.models.test_pinned import CODEX_LOGIN, _desk, _obeying, _pooled, _put
from tests.platform.hub.models.test_review2_fallback_timing import _at_hub
from tests.platform.hub.models.test_review_child import ASTRA, _accepted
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


DEVICES = 300
"""Devices of the organization beside the scene's two, as `test_child_placement_timing` has them in one workgroup."""
WORKGROUPS = 200
"""Further workgroups of the organization, each with every one of `DEVICES`: 60,000 assignments."""
_FLEET = """
WITH d AS (
  INSERT INTO hub.principal (id, kind, created_at)
  SELECT gen_random_uuid(), 'device', %(now)s FROM generate_series(1, %(devices)s) RETURNING id
), g AS (
  INSERT INTO hub.wg (id, org_id, is_default, created_seq)
  SELECT gen_random_uuid(), %(org)s, false, 0 FROM generate_series(1, %(workgroups)s) RETURNING id
), v AS (
  INSERT INTO hub.device SELECT (jsonb_populate_record(NULL::hub.device, to_jsonb(t) || jsonb_build_object('id', d.id,
    'state', 'active', 'features', array_remove(t.features, %(feature)s)))).*
  FROM hub.device t, d WHERE t.id = %(device)s
), m AS (
  INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)
  SELECT %(org)s, d.id, 'device', 'device', 0 FROM d
)
INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq) SELECT g.id, d.id, 0 FROM g, d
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


@pytest.fixture
def alone(keys: Keys, free: str, migrated_db: HubDatabase) -> str:
    """The organization holds its 200 further records alone and the writer no own subscription of the family, so nothing
    but a further record can serve; `free`."""
    with statement_budget.fixture_setup("alone"):
        keys.execute(
            "DELETE FROM hub.credential WHERE kind = 'openai_subscription' AND is_primary"
            " AND owner_id = ANY(%s::uuid[])",
            [_desk(keys).org, keys.bill.scene.writer.id],
        )
        quiet(migrated_db, "hub.credential")
    return free


@pytest.fixture
def assigned_devices(keys: Keys, alone: str, migrated_db: HubDatabase) -> None:
    """`DEVICES` devices assigned to each of `WORKGROUPS` workgroups of the organization, none of which announced the
    feature."""
    with statement_budget.fixture_setup("assigned_devices"):
        _load(
            keys, _FLEET, org=_desk(keys).org, now=keys.hub.clock(), devices=DEVICES, workgroups=WORKGROUPS,
            device=keys.device.id, feature=PROGRAM_RECORDS,
        )  # fmt: skip
        quiet(migrated_db, "hub.wg_device", "hub.wg", "hub.device", "hub.org_member", "hub.principal")


def _own_used_up(keys: Keys) -> None:
    """The writer's own subscription of the family, which the walk takes after the organization's, is used up."""
    now = keys.hub.clock()
    keys.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, reason, at, until, org_id, session_id, device_id,"
        " created_at) VALUES (%s, %s, 'exhausted', 'retry_after', %s, %s, %s, %s, %s, %s)",
        new_id(), limits.own_key(keys.bill.scene.writer.id, "openai"), now - timedelta(minutes=1),
        now + timedelta(days=4), _desk(keys).org, new_id(), keys.device.id, now,
    )  # fmt: skip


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

    figures = {"access.decide (201 records)": _slowest(again), "org_program_steps (201 records)": _slowest(steps)}
    assert _current(keys, session)[1:4] == ("subscription", "shared", free)
    # every record is used up, and so is the owner's own subscription: the decision reads the same and waits
    keys.execute("UPDATE hub.access_limit SET ended_at = NULL WHERE access_key = %s", free)
    _own_used_up(keys)
    figures["access.decide (201 records, all used up)"] = _slowest(again)
    waiting = _current(keys, session)
    assert waiting[1:3] == ("subscription", "shared")
    assert waiting[4] is not None
    assert waiting[4]["until"] is not None
    _report(figures)


def test_the_reviewer_and_the_model_picker_of_a_private_organization_answer_within_100_ms(
    keys: Keys, alone: str, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1907: the private organization of an admin holds no record of its own, so its reviewer and its model picker
    read the organization's (`shared.ADMIN_FURTHER`, `choice._further_record`) - without a primary one, with 180
    candidates (the most the volume bound serves) and with every record, which the bound withholds after counting."""
    _accepted(monkeypatch, accepted=True)
    _obeying(keys, RUNTIME, PROGRAM_RECORDS)
    org, writer = _desk(keys).org, keys.bill.scene.writer.id
    private, _record, session = _scene(keys)
    [(task,)] = keys.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)
    found: list[Any] = []

    def decide() -> None:
        with keys.hub.pool.connection() as connection:
            found.append(
                review_child.decide(
                    connection,
                    task_id=UUID(task),
                    owner=UUID(writer),
                    held=None,
                    profile=review_child.PROFILE,
                    model=ASTRA,
                    features=keys.hub.config.features,
                    org=UUID(private),
                    now=keys.hub.clock(),
                )
            )

    def picker(organization: str) -> bool:
        return _program_offered(keys, organization)

    figures = {
        "GET /v1/orgs/{org}/models (200 further records, no primary one)": _slowest(lambda: found.append(picker(org))),
        "review_child.decide (private organization, withheld)": _slowest(decide),
        "GET /v1/orgs/{org}/models (private organization, withheld)": _slowest(lambda: found.append(picker(private))),
    }
    assert found[:TRIES] == [True] * TRIES
    assert all(isinstance(item, Fallback) for item in found[TRIES : 2 * TRIES])
    assert found[2 * TRIES :] == [False] * TRIES
    # no release of the first program and 180 records: exactly the bound
    with migrated_db.admin() as admin:
        admin.execute("DELETE FROM hub.subscription_use WHERE orgs ? %s", (org,))
        admin.execute(
            "DELETE FROM hub.credential WHERE id IN (SELECT id FROM hub.credential WHERE owner_id = %s"
            " AND kind = 'openai_subscription' AND id <> %s LIMIT %s)",
            (org, alone, RECORDS - ADMIN_PRIVATE_LIMIT),
        )
    with keys.hub.pool.connection() as connection:
        served = {private: shared.admin_orgs(connection, private, writer, on=True, devices=False)}
        assert shared.candidates_of(connection, served) == {private: ADMIN_PRIVATE_LIMIT}
    found.clear()
    figures["review_child.decide (private organization, 180 candidates)"] = _slowest(decide)
    figures["GET /v1/orgs/{org}/models (private organization, 180 candidates)"] = _slowest(
        lambda: found.append(picker(private))
    )
    assert [getattr(item, "needs", None) for item in found[:TRIES]] == [PROGRAM_RECORDS] * TRIES
    assert found[TRIES:] == [True] * TRIES
    _report(figures)


def test_the_question_whether_a_device_opens_further_records_answers_within_100_ms(
    keys: Keys, assigned_devices: None, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`shared.TAKES_FURTHER` over 60,000 assignments of the organization, while no device announced the feature - every
    deployment before the runner's part, where the statement finds nothing to stop at - and once every one did; and the
    calls that ask it for an organization with 200 further records no device opens."""
    _accepted(monkeypatch, accepted=True)
    desk = _desk(keys)
    _pooled(keys)
    _obeying(keys, CAPACITY_MOVE, RUNTIME)
    task, session = desk.started()
    desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    keys.bill.scene.sessions[session] = (task, desk.wg)
    _other_device(keys, MODEL_ACCESS_ORDER)
    asked: list[bool] = []
    named: list[dict[str, dict[str, str]]] = []
    ops, review = keys.bill.meter.ops, {"child_model": ASTRA, "child_profile": "review"}

    def ask() -> None:
        with keys.hub.pool.connection() as connection:
            asked.append(shared.takes_further(connection, desk.org))

    def register() -> None:
        response = ops.register({**ops.request(session, "subagent.request"), **review})
        assert response.status_code == 200, response.text

    def unstartable() -> None:
        with keys.hub.pool.connection() as connection:
            named.append(review2_fallback.of_tasks_and_models(connection, [task])[1])

    def read(path: str) -> None:
        response = keys.bill.scene.reader.browser.get(path)
        assert response.status_code == 200, response.text

    figures = {
        "takes_further (60,000 assignments, no device)": _slowest(ask),
        "POST /v1/device/operations subagent.request (no device opens the records)": _slowest(register),
        # the read of `GET /v1/device/state` for the tasks of its device; the route itself is measured below
        "review2_fallback.of_tasks_and_models (no device opens the records)": _slowest(unstartable),
        "GET /v1/orgs/{org}/models (no device opens the records)": _slowest(
            lambda: read(f"/v1/orgs/{desk.org}/models")
        ),
        "GET /v1/me/subscriptions (no device opens the records)": _slowest(lambda: read("/v1/me/subscriptions")),
        "GET /v1/me/subscriptions/summary (no device opens the records)": _slowest(
            lambda: read("/v1/me/subscriptions/summary")
        ),
    }
    assert asked == [False] * TRIES
    assert [set(item) for item in named] == [{task}] * TRIES
    assert keys.rows("SELECT DISTINCT reason FROM hub.review2_fallback WHERE task_id = %s", task) == [("credential",)]
    with migrated_db.admin() as admin:
        admin.execute("UPDATE hub.device SET features = array_append(features, %s)", (PROGRAM_RECORDS,))
    quiet(migrated_db, "hub.device")
    asked.clear()
    figures["takes_further (60,000 assignments, every device)"] = _slowest(ask)
    assert asked == [True] * TRIES
    _report(figures)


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
    _own_used_up(keys)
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
