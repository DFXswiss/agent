"""U-HUB-models (timing, rule E-87, ADR-1191 sections 2 and 6): the calls that choose among an organization's
subscriptions of the second program (ADR-1882, "Amendment of 2026-12-24: several subscriptions of the second program per
organization") answer within 100 ms for every single call with 201 records - the primary one and `RECORDS` further ones,
the most an organization holds (`agent_hub.credentials.records.MAX_SUBSCRIPTIONS`) -, each with a limit that ended, a
limit that holds and a reading, so every read of the choice finds rows for every record; all but one are used up.

The records are the fixtures of five more files, each of its own so every file stays within one part of the job
`timing` (`scripts/affected_tests.py`, `TIMING_SECONDS`): an admin's private organization that is served for the
organization, at the most candidates the volume bound lets through (`shared.ADMIN_PRIVATE_LIMIT`) and above it
(`test_org_program_records_private_timing.py`, the fixture `alone`); `DEVICES` devices assigned to `WORKGROUPS`
workgroups of the organization each, of which none - every deployment before the runner's part - or every one opens
further records (`shared.TAKES_FURTHER`; `test_org_program_records_devices_timing.py`, the fixture
`assigned_devices`) - or of which every one opens them but works for other organizations alone
(`test_org_program_records_elsewhere_timing.py`, the fixture `devices_elsewhere`); the requests of a review 2
(`test_org_program_records_review2_timing.py`); and the next attempt of a refused reviewer, which judges the 201 records
again (`agent_hub.sessions.child_retry`): in the device's report of the refusal, and in the sweep for each of `WAITING`
waiting attempts (`test_org_program_records_retry_timing.py`).

The volume behind them is the one of `test_review_child_timing` (`estate`: sessions of many owners, a long log of
decisions, limits and observations). Both devices announce `model.program_records` and hold the organization's key.
Every statement the hub runs over the bound fails the test by itself (`tests/platform/hub/statement_budget.py`).
Marked `timing`: CI runs it without coverage tracing."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.credentials.records import MAX_SUBSCRIPTIONS
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.device.features import PROGRAM_RECORDS
from agent_hub.models import access
from agent_hub.subscriptions import verdict
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.support import Keys, own_record
from tests.platform.hub.models.test_access import _current, _log, _settings, org_credential
from tests.platform.hub.models.test_pinned import CODEX_LOGIN, _desk, _obeying, _put
from tests.platform.hub.models.test_review_child_org import _holds_key, _org_record
from tests.platform.hub.models.test_review_child_timing import (  # noqa: F401 - the fixtures of the volume
    BOUND,
    RUNTIME,
    _slowest,
    bound,
    estate,
)
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.quiet import quiet

pytestmark = [pytest.mark.timing, pytest.mark.usefixtures("estate")]

RECORDS = 200
"""The further records of the organization beside its primary one."""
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
  SELECT gen_random_uuid(), CASE WHEN %(elsewhere)s THEN gen_random_uuid() ELSE %(org)s END, false, 0
  FROM generate_series(1, %(workgroups)s) RETURNING id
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
"""`elsewhere`: each of the workgroups belongs to another organization of its own, and the devices are still members of
`org`."""
_FLEET_TABLES = ("hub.wg_device", "hub.wg", "hub.device", "hub.org_member", "hub.principal")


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


def _checked(keys: Keys, org: str) -> None:
    """The signature checks of the organization's records made before the first timed call, as production has them made
    by the write of each record and by the job `subscriptions.warm_signatures` before the hub serves: the records are
    stored with SQL here. Every timed decision still asks the verdict of each one (`access._program_reads`)."""
    found = keys.rows("SELECT id FROM hub.credential WHERE owner_id = %s AND kind = 'openai_subscription'", org)
    records = [record for (record,) in found]
    judged = verdict.check(
        lambda: transaction(keys.hub.pool),
        keys.hub.config.platform_root_key,
        UUID(org),
        records,
        sleep=lambda _seconds: None,
    )
    assert judged == len(records) == RECORDS + 1


def _records(keys: Keys) -> str:
    assert RECORDS == MAX_SUBSCRIPTIONS
    org = _desk(keys).org
    _org_record(keys)
    for _ in range(RECORDS):
        org_credential(keys, org, "openai_subscription")
    [(free,)] = keys.rows(
        "SELECT id::text FROM hub.credential WHERE owner_id = %s AND kind = 'openai_subscription'"
        " AND id <> hub.subscription_unnamed(owner_id, kind)"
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
    _checked(keys, org)
    return str(free)


@pytest.fixture
def alone(keys: Keys, free: str, migrated_db: HubDatabase) -> str:
    """The organization holds its 200 further records alone and the writer no own subscription of the family, so nothing
    but a further record can serve; `free`."""
    with statement_budget.fixture_setup("alone"):
        keys.execute(
            "DELETE FROM hub.credential WHERE kind = 'openai_subscription'"
            " AND id = hub.subscription_unnamed(owner_id, kind)"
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
        _fleet(keys, elsewhere=False)
        quiet(migrated_db, *_FLEET_TABLES)


def _fleet(keys: Keys, *, elsewhere: bool) -> None:
    _load(
        keys, _FLEET, org=_desk(keys).org, now=keys.hub.clock(), devices=DEVICES, workgroups=WORKGROUPS,
        device=keys.device.id, feature=PROGRAM_RECORDS, elsewhere=elsewhere,
    )  # fmt: skip


@pytest.fixture
def devices_elsewhere(keys: Keys, alone: str, migrated_db: HubDatabase) -> list[str]:
    """`DEVICES` devices of the organization that all announced the feature, none assigned to a workgroup of it, each to
    `WORKGROUPS` workgroups of other organizations; their IDs."""
    with statement_budget.fixture_setup("devices_elsewhere"):
        _fleet(keys, elsewhere=True)
        with migrated_db.admin() as admin:
            made = admin.execute(
                "UPDATE hub.device SET features = array_append(features, %s) WHERE id <> ALL(%s::uuid[]) AND id IN"
                " (SELECT principal_id FROM hub.org_member WHERE org_id = %s) RETURNING id::text",
                (PROGRAM_RECORDS, [keys.device.id, keys.issuer.id], _desk(keys).org),
            ).fetchall()
        quiet(migrated_db, *_FLEET_TABLES)
        return [str(row[0]) for row in made]


def _own_used_up(keys: Keys) -> None:
    """The writer's own subscription of the family, which the walk takes first, is used up."""
    now = keys.hub.clock()
    keys.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, reason, at, until, org_id, session_id, device_id,"
        " created_at) VALUES (%s, %s, 'exhausted', 'retry_after', %s, %s, %s, %s, %s, %s)",
        new_id(), own_record(keys, keys.bill.scene.writer.id, "openai"), now - timedelta(minutes=1),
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
    # the writer's setting lets the session cross from the own subscription, so the decision reads every one
    _settings(keys, own_to_dfx=True)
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

    figures = {"access.decide (201 records)": _slowest(again)}
    assert len(_log(keys, session)[-1][8]) >= RECORDS + 1  # every record was a candidate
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
