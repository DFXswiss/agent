"""U-HUB-coordinator (timing, ADR-1191): both routes of the workgroup setting whether the hub leads
(`agent_hub.coordinator.hubleads`) and every statement behind them stay within 100 ms on every single call, in the hub's
process on a real PostgreSQL - also while another connection holds the organization's row, as an append to the
organization's log does from its first check to its commit (the blocker of the review of #3745).

Volume: `WORKGROUPS` workgroups of the organization, each with its row of the setting, and `MEMBERS` members of the
organization, each with its access to the measured workgroup - more than production holds of either. Each kind of call
is measured `CALLS` times after `WARM`; the statements are timed one by one in a transaction that is rolled back."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import wait_audit_lock
from agent_hub.coordinator import hubleads
from agent_hub.http import limits
from agent_hub.orgs import rights
from tests.platform.hub import statement_budget
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet
from tests.platform.hub.release.test_release_timing import CALLS, _measure

WORKGROUPS, MEMBERS = 5_000, 1_000
VOLUME = f"""
INSERT INTO hub.wg (id, org_id, is_default, created_seq) SELECT {V7}, %(org)s, false, 0
  FROM generate_series(1, %(workgroups)s);
INSERT INTO hub.wg_hub_leads (wg_id, org_id, enabled, set_by, set_at)
SELECT w.id, w.org_id, random() < 0.5, %(admin)s, %(now)s FROM hub.wg w WHERE w.org_id = %(org)s AND w.id <> %(wg)s;
INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)
SELECT %(org)s, {V7}, 'user', 'member', 1 FROM generate_series(1, %(members)s);
INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq)
SELECT %(wg)s, m.principal_id, 'write', 1 FROM hub.org_member m WHERE m.org_id = %(org)s ON CONFLICT DO NOTHING
"""
SEEDED = ("hub.wg", "hub.wg_hub_leads", "hub.org_member", "hub.wg_access")


def _seed(checkpoints: Checkpoints, migrated_db: HubDatabase) -> None:
    desk = checkpoints.outbox.desk
    named = {
        "org": desk.org,
        "wg": desk.wg,
        "admin": checkpoints.scene.admin.id,
        "now": checkpoints.outbox.hub.clock(),
        "workgroups": WORKGROUPS,
        "members": MEMBERS,
    }
    with statement_budget.fixture_setup("volume"), migrated_db.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")  # rows of the past: no trigger runs for them
        for statement in VOLUME.split(";"):
            admin.execute(statement, named)
    quiet(migrated_db, *SEEDED)


def _timer(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> Timer:
    for kind in limits.PER_MINUTE:
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    app = checkpoints.outbox.hub.app
    timer = Timer(app.middleware_stack)
    monkeypatch.setattr(app, "middleware_stack", timer)
    return timer


def _within(measured: dict[str, list[float]]) -> None:
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {name: [round(v * 1000, 1) for v in found if v >= BOUND_SECONDS] for name, found in measured.items()}
    assert not any(over.values()), {name: found for name, found in over.items() if found}


@pytest.mark.timing
def test_every_request_of_the_setting_stays_below_100_ms(
    checkpoints: Checkpoints, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(checkpoints, migrated_db)
    timer = _timer(checkpoints, monkeypatch)
    scene, desk = checkpoints.scene, checkpoints.outbox.desk
    path = f"/v1/workgroups/{desk.wg}/hub-leads"
    current = {"enabled": False}

    def read() -> None:
        assert scene.reader.browser.get(path).status_code == 200

    def change() -> None:
        current["enabled"] = not current["enabled"]
        sent = scene.admin.browser.put(path, json={"enabled": current["enabled"]})
        assert (sent.status_code, sent.json()["enabled"]) == (200, current["enabled"]), sent.text

    def same() -> None:
        assert scene.admin.browser.put(path, json={"enabled": current["enabled"]}).status_code == 200

    def refused() -> None:
        assert scene.writer.browser.put(path, json={"enabled": True}).status_code == 403

    measured = {
        "GET hub-leads": _measure(timer, read),
        "PUT hub-leads (a change)": _measure(timer, change),
        "PUT hub-leads (the same value)": _measure(timer, same),
        "PUT hub-leads (refused)": _measure(timer, refused),
    }
    with checkpoints.outbox.hub.pool.connection() as holder, holder.transaction(force_rollback=True):
        # an append to the organization's log holds this row from its first check to its commit
        holder.execute("SELECT 1 FROM hub.org WHERE id = %s FOR UPDATE", (UUID(desk.org),))
        measured["PUT hub-leads (a change, the organization's row held)"] = _measure(timer, change)
        measured["PUT hub-leads (the same value, the organization's row held)"] = _measure(timer, same)
    _within(measured)


@pytest.mark.timing
def test_every_statement_of_the_setting_stays_below_100_ms(
    checkpoints: Checkpoints, migrated_db: HubDatabase
) -> None:
    _seed(checkpoints, migrated_db)
    scene, desk, hub = checkpoints.scene, checkpoints.outbox.desk, checkpoints.outbox.hub
    org, wg, admin, reader = UUID(desk.org), UUID(desk.wg), UUID(scene.admin.id), UUID(scene.reader.id)
    statements: dict[str, Callable[[psycopg.Connection[Any]], object]] = {
        "the workgroup's organization (`rights.wg_org`)": lambda c: rights.wg_org(c, wg),
        "the reader's access (`rights.wg_access`)": lambda c: rights.wg_access(c, wg, reader),
        "the admin's role (`rights.org_role`)": lambda c: rights.org_role(c, org, admin),
        "archived (`rights.wg_archived`)": lambda c: rights.wg_archived(c, wg),
        "the stored value (`hubleads._ROW`)": lambda c: c.execute(hubleads._ROW, (wg,)).fetchone(),
        "the audit lock, free (`wait_audit_lock`)": wait_audit_lock,
        "the write (`hubleads._WRITE`)": lambda c: c.execute(hubleads._WRITE, (wg, org, True, admin, hub.clock())),
    }
    measured: dict[str, list[float]] = {}
    with hub.pool.connection() as connection:
        for name, run in statements.items():
            found = measured.setdefault(name, [])
            for _ in range(CALLS):
                with connection.transaction(force_rollback=True):
                    started = time.perf_counter()
                    run(connection)
                    found.append(time.perf_counter() - started)
    _within(measured)
