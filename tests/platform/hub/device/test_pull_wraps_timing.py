"""ADR-1191 for the read of the wraps of `GET /v1/device/pull` (`agent_hub.device.pull.WRAPPED`, #2512) at a volume
like production's: every single read within the maximum.

`pull.Wrapped` reads the lowest wrapped epoch of every scope of the device's view in one statement when a pull reads its
first scope. By the index `key_wrap_recipient` (`recipient_id` alone) it fetched every wrap of the device from the table
- those of every epoch of every scope it reads, and those of the credential scopes (`cred`) the view never asks for -
and filtered them, so its cost grew with the wraps stored for the device: Review 2 of #2512 measured 5 to 12 ms warm and
70 ms on a cold cache with 12,000 wraps in a scratch database. On this seed that read touched 7,655 pages of the table,
7 to 10 ms warm and 171 to 312 ms on a cold cache (inventory entry V56). The index `key_wrap_recipient_scope` (hub
migration 20261224163938_key_wrap_recipient_scope) holds every column the read needs: the plan must read only its
entries of the view's scopes (`scope_id` in the index condition), without the table, and touch at most `PAGES` pages,
which bounds the read on a cold cache as well; this test holds that plan and every single read at production volume.

The seed (`SEED`, written by the superuser with `session_replication_role = replica`, as the hub's other volume tests
write theirs): the measured device holds `DEVICE_WRAPS` wraps, twice the scratch measurement - `SCOPES` scopes of its
view (the org scope and `SCOPES - 1` workgroups, about what a platform device reads, as in `test_pull_timing.py`) with
`EPOCHS` epochs each, and `CREDS` credential scopes with `CRED_EPOCHS` epochs each -, and `OTHERS` further recipients
hold every epoch of the same view's scopes. The rows are written in a hashed order, so the device's wraps lie spread
over the whole table as wraps written over months do, not on a few neighbouring pages.

Measured: the read as the hub runs it (`pull.Wrapped(...).lowest`, a new reader per pull as `pull_page` makes one), on
one connection with JIT on as production runs, `EXECUTIONS` times with the hub's defaults (custom plans, then the
generic one) and with `plan_cache_mode = force_generic_plan`; every single read below the maximum. The plan with its
buffers is printed (`pytest -s`). Marked `timing` like the other volume tests of the hub (it runs only in a measuring
run).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any, cast

import psycopg
import pytest

from agent_hub.device import pull
from agent_hub.http import maximum
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.quiet import quiet

pytestmark = pytest.mark.timing

BOUND_MS = maximum.of_ms("GET /v1/device/pull")
"""ADR-1191 section 1: every single read."""
EXECUTIONS = 16
"""Reads per plan mode on one connection: the first five custom, from the sixth prepared on the server, then generic
plans (`test_untold_scan_plan_timing.py`)."""
SCOPES = 20
EPOCHS = 50
CREDS = 4_600
CRED_EPOCHS = 5
OTHERS = 199
DEVICE_WRAPS = SCOPES * EPOCHS + CREDS * CRED_EPOCHS
"""24,000 wraps of the measured device."""
ALL_WRAPS = DEVICE_WRAPS + OTHERS * SCOPES * EPOCHS
PAGES = 500
"""The most pages the read may touch (`EXPLAIN (BUFFERS)`, shared hits and reads): the index entries of the view's
scopes are 72 pages in a scratch database, every wrap of the device from the table was 7,655."""
BUFFERS = re.compile(r"Buffers: shared(?: hit=(\d+))?(?: read=(\d+))?")
SEED = f"""
INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)
SELECT w.scope, w.scope_id, w.epoch, w.recipient_id, decode(repeat('ab', 120), 'hex'), md5('admin')::uuid,
  decode(repeat('cd', 64), 'hex'), timestamptz '2026-12-01' + make_interval(secs => w.epoch)
FROM (
  SELECT CASE WHEN s = 0 THEN 'org' ELSE 'wg' END AS scope, md5('scope-' || s)::uuid AS scope_id, e AS epoch,
    md5('recipient-' || r)::uuid AS recipient_id
  FROM generate_series(0, {OTHERS}) r, generate_series(0, {SCOPES - 1}) s, generate_series(1, {EPOCHS}) e
  UNION ALL
  SELECT 'cred', md5('cred-' || c)::uuid, e, md5('recipient-0')::uuid
  FROM generate_series(0, {CREDS - 1}) c, generate_series(1, {CRED_EPOCHS}) e
) w
ORDER BY md5(w.scope_id::text || w.recipient_id::text || w.epoch)
"""
"""Recipient 0 is the measured device (module docstring)."""


@dataclass(frozen=True)
class Org:
    """The scopes of one organization of the device's view, as `pull.Wrapped` asks them (`OrgView.scopes`)."""

    pairs: tuple[tuple[str, str], ...]

    def scopes(self) -> list[tuple[str, str]]:
        return list(self.pairs)


@dataclass(frozen=True)
class View:
    """What `pull.Wrapped` reads of the device's view: the device and the scopes of its organizations."""

    device_id: str
    orgs: tuple[Org, ...]


@pytest.fixture
def seeded(migrated_db: HubDatabase) -> View:
    """`SEED` as marked fixture setup (`tests/platform/hub/statement_budget.py`), then its vacuum, analyze and
    checkpoint (`quiet`); the measured device's view."""
    with statement_budget.fixture_setup("seeded"):
        with migrated_db.admin(autocommit=False) as admin, admin.transaction():
            admin.execute("SET LOCAL session_replication_role = replica")
            admin.execute(SEED)
        with migrated_db.admin() as admin:
            device = cast(tuple[Any, ...], admin.execute("SELECT md5('recipient-0')::uuid").fetchone())[0]
            counts = admin.execute(
                "SELECT count(*), count(*) FILTER (WHERE recipient_id = %s) FROM hub.key_wrap", (device,)
            ).fetchone()
            pairs = admin.execute(
                "SELECT CASE WHEN s = 0 THEN 'org' ELSE 'wg' END, md5('scope-' || s)::uuid::text"
                " FROM generate_series(0, %s) s ORDER BY s",
                (SCOPES - 1,),
            ).fetchall()
    assert counts == (ALL_WRAPS, DEVICE_WRAPS), counts
    quiet(migrated_db, "hub.key_wrap")
    return View(str(device), (Org(tuple((str(scope), str(found)) for scope, found in pairs)),))


def _plan(connection: psycopg.Connection[Any], view: View) -> str:
    ids = [found for item in view.orgs for _scope, found in item.scopes()]
    rows = connection.execute(f"EXPLAIN (ANALYZE, BUFFERS) {pull.WRAPPED}", (view.device_id, ids)).fetchall()
    return "\n".join(str(row[0]) for row in rows)


def test_every_read_of_the_wraps_stays_below_the_maximum_at_volume(migrated_db: HubDatabase, seeded: View) -> None:
    view = seeded
    scope, first = view.orgs[0].scopes()[0]
    over: dict[str, list[float]] = {}
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as connection:
        connection.execute("SET jit = on")  # production's setting; the plan must not need it either way
        for mode in ("auto", "force_generic_plan"):
            connection.execute(f"SET plan_cache_mode = {mode}")
            took: list[float] = []
            for _ in range(EXECUTIONS):
                started = time.perf_counter()
                lowest = pull.Wrapped(cast(Any, connection), cast(Any, view)).lowest(scope, first)
                took.append((time.perf_counter() - started) * 1000)
                assert lowest == 1
            print(
                f"\nms per read of WRAPPED, device wraps={DEVICE_WRAPS} table={ALL_WRAPS} scopes={SCOPES},"
                f" plan_cache_mode = {mode}:",
                [round(value, 2) for value in took],
            )
            over[mode] = [round(value, 1) for value in took if value >= BOUND_MS]
        connection.execute("RESET plan_cache_mode")
        plan = _plan(connection, view)
        print(f"\nWRAPPED:\n{plan}")
        assert "JIT:" not in plan, plan
        assert "Index Only Scan using key_wrap_recipient_scope on key_wrap" in plan, plan
        assert "scope_id = ANY" in plan.split("Index Only Scan", 1)[1].split("\n", 2)[1], plan  # an index condition
        top = BUFFERS.search(plan)
        assert top is not None, plan
        pages = sum(int(found or 0) for found in top.groups())
        print(f"pages touched by WRAPPED: {pages}")
        assert pages <= PAGES, plan
        rows = connection.execute(pull.WRAPPED, (view.device_id, [found for _s, found in view.orgs[0].scopes()]))
        found = {(str(row[0]), str(row[1])): int(row[2]) for row in rows.fetchall()}
    assert found == dict.fromkeys(view.orgs[0].scopes(), 1)  # every scope of the view, none of the credentials
    assert not any(over.values()), over
