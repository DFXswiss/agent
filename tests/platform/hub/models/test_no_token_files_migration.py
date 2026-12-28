"""The migration `20261227165119_no_token_files` (ADR-538, amended 2026-12-27): the current snapshots of the token files
go, each with its copy in `hub.row_history`, and so do the prepared figures of their course; what was measured, limited,
decided and observed of them stays as history, and so does every other row of the hub."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from importlib.resources import files
from typing import Any

import psycopg
from psycopg import sql

from agent_hub.db.migrate import load_migrations
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.kept import history as kept_history
from tests.platform.hub.models.leftover import EMPTIED, KEPT, write_leftovers
from tests.platform.hub.models.support import Keys
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import usage_body

STEM = "20261227165119_no_token_files"
MIGRATION = files("agent_hub.db").joinpath("migrations", f"{STEM}.sql").read_text(encoding="utf-8")
HISTORY = ("access_decision", "access_observation", "token_usage")
"""The tables of what sessions did with a token file."""
GROWS = {"row_history"}
"""The table the migration writes to: the copies of the rows it deletes."""


def _contents(admin: psycopg.Connection[Any]) -> dict[str, tuple[int, str]]:
    """Per table of the hub how many rows it has and a digest of them."""
    names = admin.execute("SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = 'hub' ORDER BY 1").fetchall()
    found = {}
    for (name,) in names:
        query = sql.SQL("SELECT t::text FROM {} t ORDER BY 1").format(sql.Identifier("hub", name))
        rows = [str(row[0]) for row in admin.execute(query).fetchall()]
        found[str(name)] = (len(rows), hashlib.sha256("\n".join(rows).encode()).hexdigest())
    return found


def _history(keys: Keys, now: Any) -> None:
    """What the hub decided for a session on the token file `seat-a`, what its gateway observed of it and what it
    used."""
    meter, device = keys.bill.meter, keys.issuer.id
    _task, session = meter.session("subscription")
    used = {**usage_body(session, requests=1), "access_origin": "operator", "model": "m-1"}
    assert meter.status("usage", used) == ("ok", None)
    keys.execute(
        "INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, source, chosen, wait,"
        " reason, candidates, applied, decided_at) VALUES (%s, %s, 1, %s, %s, 'start', 'subscription', 'file',"
        " 'operator:seat-a', NULL, NULL, '[]', true, %s)",
        new_id(),
        session,
        keys.org,
        device,
        now,
    )
    keys.execute(
        "INSERT INTO hub.access_observation (id, session_id, seq, org_id, device_id, access_key, status, effect, at,"
        " received_at) VALUES (%s, %s, 1, %s, %s, 'operator:seat-a', '429', 'deferred', %s, %s)",
        new_id(),
        session,
        keys.org,
        device,
        now,
        now,
    )


def test_the_snapshots_and_the_prepared_course_go_and_everything_else_stays(
    keys: Keys, migrated_db: HubDatabase
) -> None:
    now = keys.hub.clock()
    devices = {keys.issuer.id: "seat-a", keys.device.id: "seat-b"}
    for device, label in devices.items():
        write_leftovers(keys.execute, device, keys.org, label, now)
    _history(keys, now - timedelta(minutes=5))
    snapshots = dict(keys.rows("SELECT device_id::text, snapshot FROM hub.operator_quota"))
    assert set(snapshots) == set(devices)
    # not as the writer, which may not empty a table: the migrations run as the owner of the schema
    with migrated_db.admin() as admin:
        before = _contents(admin)
        assert all(before[table][0] > 0 for table in (*EMPTIED, *KEPT, *HISTORY))
        admin.execute(MIGRATION)
        after = _contents(admin)
    assert {table: after[table][0] for table in EMPTIED} == dict.fromkeys(EMPTIED, 0)
    untouched = set(before) - set(EMPTIED) - GROWS
    assert {table: after[table] for table in untouched} == {table: before[table] for table in untouched}
    # rule E-66: what each device reported last stays in the history, by its device; the prepared figures leave no copy
    copies = kept_history(keys.hub.pool, "operator_quota")
    assert {(op, key["device_id"], kind, selected) for op, key, _old, kind, selected in copies} == {
        ("delete", device, "device", device) for device in devices
    }
    assert {key["device_id"]: old["snapshot"] for _op, key, old, _kind, _selected in copies} == snapshots
    assert after["row_history"][0] == before["row_history"][0] + len(devices)


def test_it_runs_over_an_empty_database_and_a_second_time(migrated_db: HubDatabase) -> None:
    """The fixture's database went through every migration, this one among them: a run without a row changes nothing."""
    assert STEM in [migration.stem for migration in load_migrations()]
    with migrated_db.admin() as admin:
        before = _contents(admin)
        assert {table: before[table][0] for table in EMPTIED} == dict.fromkeys(EMPTIED, 0)
        for _ in range(2):
            admin.execute(MIGRATION)
        assert _contents(admin) == before
