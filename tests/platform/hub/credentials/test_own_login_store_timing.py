"""U-HUB-credentials (timing, rule E-87, ADR-1191 section 6): the route that stores the own subscription of
either agent program (`PUT /v1/me/credentials/{kind}`) answers within 100 ms for each call with a live session of
the owner on each program, over the session volume of the limit statements' timing test and the requests, records and
notices of other users (`login_timing.placed`), and the account naming of every record (`hub.subscription_account`).
Since the ADR-818 amendment of 2026-12-17 the route reads whether the upload is a login of the same account
(`accounts.same`) and, for a login of another account, ends the used-up marks of the own key in the write
(`occasions.new_version`); the decision after its commit follows as before. Each call is measured through the hub's
application, from the request to the last byte of its answer. A file of its own: the volume fills one part of the job
`timing` (`login_timing.py`). The volume is an estimate of production's: no production row was read.

The "before" figures are taken by this file on the base branch's source with `AGENT_HUB_E87_BEFORE=1`
(`tests/platform/hub/models/test_program_limits_timing.py`, module docstring): the same calls, only the assertions on
the marks, which the base does not end, are left out."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.credentials import records
from agent_hub.subscriptions import accounts
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.login_timing import BOUND, TRIES, placed, report, slowest, slowest_sent, status
from tests.platform.hub.credentials.support import Desk, Json
from tests.platform.hub.credentials.test_rotate import _rotate, _wraps
from tests.platform.hub.models.test_program_limits import FAMILY
from tests.platform.hub.models.test_program_limits_timing import BEFORE
from tests.platform.hub.models.test_program_limits_timing import SEEDED as VOLUME_SEEDED
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.quiet import quiet

SEEDED = (*VOLUME_SEEDED, "hub.device_request", "hub.credential_notice", "hub.subscription_account")
"""The tables `placed` and `_NAMINGS` fill, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""

KINDS = {"claude_subscription": None, "openai_subscription": FAMILY}
"""The subscription kind of each program -> the family its own key names (`limits.own_key`)."""
_NAMINGS = """
INSERT INTO hub.subscription_account (credential_id, owner_id, account_ref, seen_at, source)
SELECT c.id, c.owner_id, md5(c.id::text) || md5(c.owner_id::text), c.updated_at, 'measured' FROM hub.credential c
ON CONFLICT (credential_id) DO NOTHING
"""
"""A naming of the account behind every stored record of other owners."""
_MARK = (
    "INSERT INTO hub.access_limit (id, access_key, kind, reason, at, until, org_id, session_id, device_id, created_at)"
    " VALUES (gen_random_uuid(), %s, 'exhausted', 'retry_after', %s, %s, %s, gen_random_uuid(), %s, %s)"
)
_OPEN = "SELECT count(*) FROM hub.access_limit WHERE access_key = %s AND kind = 'exhausted' AND ended_at IS NULL"


def _open(desk: Desk, key: str) -> int:
    [(count,)] = desk.world.rows(_OPEN, key)
    return int(count)


@pytest.fixture
def volume(desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, bound: None) -> None:
    """The volume of `placed` and the namings of `_NAMINGS`, before the test's call; only the bulk loads (those of
    `placed` and `_NAMINGS`) run as marked fixture setup (`tests/platform/hub/statement_budget.py`): they are the test's
    own SQL, reported with the test, not hub work."""
    placed(desk, owner)
    with (
        statement_budget.fixture_setup("volume"),
        desk.hub.pool.connection() as connection,
        connection.transaction(),
    ):
        connection.execute(_NAMINGS)
    quiet(migrated_db, *SEEDED)


@pytest.mark.timing
@pytest.mark.timeout(900)
@pytest.mark.usefixtures("volume")
def test_the_route_that_stores_the_own_subscription_answers_within_100_ms_at_production_volume(desk: Desk) -> None:
    """For each program every call stores the next version of the writer's own subscription with an `account_ref`: a
    login of another account each time, which ends the open mark of the own key made before the call (outside
    the measure), then the same login again each time, which keeps it - and the decision after the commit decides again
    for the owner's two live sessions (`placed`, the fixture `volume`)."""
    figures: dict[str, float] = {}
    for kind, family in KINDS.items():
        figures.update(_stores(desk, kind, limits.own_key(desk.scene.writer.id, family)))
    report(figures)
    assert all(seconds < BOUND for seconds in figures.values()), figures


def _stores(desk: Desk, kind: str, key: str) -> dict[str, float]:
    """The figures of the uploads and measurements of the writer's own subscription of `kind`."""
    writer = desk.scene.writer
    [(record_id, version)] = desk.world.rows(
        "SELECT id::text, version FROM hub.credential WHERE id = hub.subscription_unnamed(%s, %s)", writer.id, kind
    )
    key = record_id
    stored = [int(version)]
    refs = iter(f"{index:064x}" for index in range(1, 10 * TRIES))

    def mark() -> None:
        now = desk.hub.clock()
        with desk.hub.pool.connection() as connection, connection.transaction():
            connection.execute("UPDATE hub.access_limit SET ended_at = %s WHERE access_key = %s", (now, key))
            connection.execute(_MARK, (key, now, now + timedelta(days=3), new_id(), desk.scene.device.id, now))

    def next_version(ref: str) -> tuple[Json, str]:
        mark()
        return desk.record(writer, kind, version=stored[0] + 1, record_id=record_id), ref

    def upload(prepared: tuple[Json, str]) -> None:
        record, ref = prepared
        body = {"record": record, "expected_version": stored[0], "account_ref": ref}
        status(writer.browser.put(f"/v1/me/credentials/{kind}", json=body), 200)
        stored[0] += 1

    same = next(refs)
    figures = {
        f"PUT /v1/me/credentials/{kind} (a login of another account, a mark ended)": slowest_sent(
            lambda: next_version(next(refs)), upload
        ),
    }
    ended = _by_version(desk, key)
    upload(next_version(same))  # the account the next calls name again
    figures[f"PUT /v1/me/credentials/{kind} (the same login again, the mark kept)"] = slowest_sent(
        lambda: next_version(same), upload
    )
    # the naming of the primary record by a measurement (`accounts.NAME`, run by a `quota` item of the outbox with an
    # `account_ref`): of the account the upload named, which #1496 leaves as it is, and of another, which replaces it
    with desk.hub.pool.connection() as connection:

        def named(ref: str) -> None:
            with connection.transaction(force_rollback=True):
                at = desk.hub.clock() + timedelta(seconds=1)
                accounts.measured(connection, UUID(writer.id), None, ref, at, kind=kind)

        figures[f"accounts.NAME ({kind}, a measurement of the account the upload named)"] = slowest(lambda: named(same))
        figures[f"accounts.NAME ({kind}, a measurement of another account)"] = slowest(lambda: named(next(refs)))
    if not BEFORE:  # the base ends no mark (module docstring)
        # each login of another account ended the mark made before it; the same login again ended none
        assert ended == TRIES
        assert (_by_version(desk, key), _open(desk, key)) == (TRIES + 1, 1)
    return figures


@pytest.mark.timing
@pytest.mark.timeout(900)
@pytest.mark.usefixtures("volume")
def test_the_rotation_of_the_owners_records_answers_within_100_ms_at_production_volume(desk: Desk) -> None:
    """`POST /v1/me/credentials/rotate` of every record of the writer, over the volume of the route above, with the
    naming of each record made since its last version: the rotation keeps the upload naming of every record it writes
    current (`records._NAMED_SINCE`), which this case also measures on its own. Each call rotates to the next epoch (the
    volume: the fixture `volume`)."""
    writer = desk.scene.writer
    [(epoch,)] = desk.world.rows(
        "SELECT max(epoch) FROM hub.scope_epoch WHERE scope = 'cred' AND scope_id = %s", writer.id
    )
    current = [int(epoch)]

    def next_rotation() -> tuple[int, list[Json], list[Json]]:
        current[0] += 1
        key = desk.key_only(writer, current[0])
        stored = desk.world.rows(
            "SELECT kind, id::text, version FROM hub.credential WHERE owner_id = %s ORDER BY kind, id", writer.id
        )
        rotated = [
            desk.record(writer, kind, version=int(version) + 1, epoch=current[0], record_id=record_id, key=key)
            for kind, record_id, version in stored
        ]
        return current[0], _wraps(desk, writer, current[0]), rotated

    def rotation(prepared: tuple[int, list[Json], list[Json]]) -> None:
        status(_rotate(writer, *prepared), 200)

    figures = {"POST /v1/me/credentials/rotate (every record of the owner)": slowest_sent(next_rotation, rotation)}
    if not BEFORE:  # the statement is new (module docstring)
        statement = records._NAMED_SINCE
        held = [row[0] for row in desk.world.rows("SELECT id FROM hub.credential WHERE owner_id = %s", writer.id)]
        with desk.hub.pool.connection() as connection:

            def named_since() -> None:
                with connection.transaction(force_rollback=True):
                    connection.execute(statement, (desk.hub.clock(), held))

            figures["_NAMED_SINCE (records.rotate)"] = slowest(named_since)
    report(figures)
    assert all(seconds < BOUND for seconds in figures.values()), figures


def _by_version(desk: Desk, key: str) -> int:
    """The marks of `key` a new version ended."""
    [(count,)] = desk.world.rows(
        "SELECT count(*) FROM hub.access_limit WHERE access_key = %s AND ended_by = 'version'", key
    )
    return int(count)
