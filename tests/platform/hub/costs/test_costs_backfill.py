"""U-HUB-costs-backfill (ADR-1010 section 4, migration `20261212093011_cost_hour`): the migration spreads every
session's existing totals evenly over the UTC hours of its life, the remainder to the last hour, with `spread` true -
the tokens per model and the rest no model was reported for, and every reservation row per resource and price - so the
hour table holds the totals of ADR-477 for every period."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg

from agent_hub.costs import periods, read, record
from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from tests.platform.hub.conftest import HubDatabase, uuid7

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
NAME = "_cost_hour.sql"
ORG, WG = uuid7(), uuid7()
OWNER, OTHER = uuid7(), uuid7()
AI = ("requests", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "thinking_tokens")


def _at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def _session(admin: psycopg.Connection[Any], created: str, ended: str | None, owner: Any = None) -> Any:
    """A session of a new task; the task's row is written when its `owner` (the responsible person) is given."""
    session, task = uuid7(), uuid7()
    if owner is not None:
        admin.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
            " VALUES (%s, %s, %s, %s, 'idle', %s, %s, %s)",
            (task, ORG, WG, owner, _at(created), _at(created), _at(created)),
        )
    admin.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at, ended_at)"
        " VALUES (%s, %s, %s, %s, %s, 0, %s, %s, %s)",
        (session, task, ORG, WG, uuid7(), "working" if ended is None else "stopped", _at(created),
         None if ended is None else _at(ended)),
    )  # fmt: skip
    return session


def _usage(admin: psycopg.Connection[Any], session: Any, values: tuple[int, ...], cost: int, updated: str) -> None:
    admin.execute(
        f"INSERT INTO hub.usage_counter (session_id, {', '.join(AI)}, cost_micro_usd, cost_basis, context_used_tokens,"
        " context_window_tokens, last_provider, updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'list_price', 0,"
        " 0, NULL, %s)",
        (session, *values, cost, _at(updated)),
    )


def _model(admin: psycopg.Connection[Any], session: Any, model: str, values: tuple[int, ...], cost: int) -> None:
    admin.execute(
        f"INSERT INTO hub.usage_model_counter (session_id, model_id, {', '.join(AI)}, cost_micro_usd)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (session, model, *values, cost),
    )


def _reserved(admin: psycopg.Connection[Any], session: Any, resource: str, price: int, quantity: int) -> None:
    admin.execute(
        "INSERT INTO hub.reservation_counter (session_id, vm_id, vm_kind, resource, price_id, quantity)"
        " VALUES (%s, 'vm-0000abcd', 'session', %s, %s, %s)",
        (session, resource, price, quantity),
    )


def test_the_migration_spreads_the_existing_totals_over_each_sessions_hours(
    hub_db: HubDatabase, tmp_path: Path
) -> None:
    previous = tmp_path / "previous"
    previous.mkdir()
    # exactly `<stamp>_cost_hour.sql`: `endswith` also matched `..._unheld_cost_hour.sql`, and a glob has no order
    (own,) = [path.name for path in MIGRATIONS.glob("*.sql") if path.name.split("_", 1)[1] == NAME.lstrip("_")]
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.name < own]
    for path in files:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files)}", 0)
    with hub_db.admin() as admin:
        # 10:30 to 13:15: the hours 10, 11, 12 and 13
        four = _session(admin, "2026-11-21 10:30", "2026-11-21 13:15", OWNER)
        _usage(admin, four, (3, 1000, 10, 0, 0, 5), 13, "2026-11-21 13:15")
        _model(admin, four, "claude-opus-5-5", (2, 1000, 3, 0, 0, 5), 10)  # 7 tokens and 3 micro-USD without a model
        _reserved(admin, four, "vcpu", 0, 10)
        _reserved(admin, four, "held", 0, 9_900_000)
        # ended exactly at 12:00: its last hour is 11
        whole = _session(admin, "2026-11-21 11:00", "2026-11-21 12:00", OTHER)
        _model(admin, whole, "claude-sonnet-5-5", (1, 5, 0, 0, 0, 0), 4)
        _usage(admin, whole, (1, 5, 0, 0, 0, 0), 4, "2026-11-21 12:00")
        # running: up to its counter's last update
        running = _session(admin, "2026-11-21 09:10", None)
        _usage(admin, running, (1, 2, 0, 0, 0, 0), 0, "2026-11-21 10:05")
        # running without a counter: up to the migration's time; a session without anything adds no row
        idle = _session(admin, "2026-11-21 09:10", None)
        _reserved(admin, idle, "memory", 0, 7)
        _session(admin, "2026-11-21 09:10", "2026-11-21 09:20")
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.admin() as admin:

        def rows(session: Any) -> list[tuple[Any, ...]]:
            return admin.execute(
                "SELECT hour, source, model_id, quantity, value_micro_usd FROM hub.cost_hour WHERE session_id = %s"
                " ORDER BY source, model_id, hour",
                (session,),
            ).fetchall()

        hours = [_at(f"2026-11-21 {hour}:00") for hour in (10, 11, 12, 13)]
        found = rows(four)
        by_source: dict[tuple[str, str], tuple[int, int]] = {}
        for _hour, source, model, quantity, value in found:
            total = by_source.get((source, model), (0, 0))
            by_source[(source, model)] = (total[0] + quantity, total[1] + value)
        assert by_source == {
            ("held", ""): (9_900_000, 0),
            ("tokens", ""): (7, 3),
            ("tokens", "claude-opus-5-5"): (1003, 10),
            ("vcpu", ""): (10, 0),
        }
        assert {row[0] for row in found} == set(hours)
        assert [row[3:] for row in found if row[1] == "vcpu"] == [(2, 0), (2, 0), (2, 0), (4, 0)]
        assert [row[3:] for row in found if row[1:3] == ("tokens", "")] == [(1, 0), (1, 0), (1, 0), (4, 3)]
        assert rows(whole) == [(hours[1], "tokens", "claude-sonnet-5-5", 5, 4)]
        assert rows(running) == [(_at("2026-11-21 09:00"), "tokens", "", 1, 0), (hours[0], "tokens", "", 1, 0)]
        # hundreds of hours until the migration: an even share of 0 is no row, the remainder lands on the last one
        assert [row[1:] for row in rows(idle)] == [("memory", "", 7, 0)]
        spread = admin.execute("SELECT DISTINCT spread, org_id, wg_id FROM hub.cost_hour").fetchall()
        assert spread == [(True, ORG, WG)]
        assert admin.execute(
            "SELECT count(*) FROM hub.cost_hour WHERE quantity = 0 AND value_micro_usd = 0"
        ).fetchone() == (0,)
    assert run_migrate(hub_db.migrate_env()) == (f"unchanged {len(load_migrations())}", 0)
    with hub_db.admin() as admin:
        # the answers of the span 10:00-14:00 (review 1 at 8b32562): `spread_micro_usd` is the back-filled token value
        # of the span - 13 of `four` (OWNER), 4 of `whole` (OTHER) - and an exact hour row recorded after the migration
        # next to it (50 in 13:00 of `four`) counts in the tokens but not as spread
        record.add(admin, four, hours[3], "tokens", 5, model="claude-opus-5-5", value=50)
        now = _at("2026-11-22 00:00")
        span = periods.span(
            period="range", start="2026-11-21T10:00:00.000Z", end="2026-11-21T14:00:00.000Z", bucket="hour", tz=None,
            now=now,
        )  # fmt: skip
        overview = read.overview(admin, ORG, OWNER, span, now)["totals"]["computed"]
        mine = read.person(admin, ORG, caller=OWNER, user=OWNER, span=span, now=now)["totals"]["computed"]
        theirs = read.person(admin, ORG, caller=OWNER, user=OTHER, span=span, now=now)["totals"]["computed"]
    assert (overview["spread_micro_usd"], overview["tokens_micro_usd"]) == (17, 67)
    assert (mine["spread_micro_usd"], mine["tokens_micro_usd"]) == (13, 63)
    assert (theirs["spread_micro_usd"], theirs["tokens_micro_usd"]) == (4, 4)
