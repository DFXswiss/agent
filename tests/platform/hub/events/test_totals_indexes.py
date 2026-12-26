"""The indexes that keep the totals of the platform invitations and of the account audit within 100 ms (ADR-1191): the
migrations `20261226103900_invite_platform_index` and `20261226104000_audit_account_total`."""

from __future__ import annotations

import shutil
from pathlib import Path

from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from tests.platform.hub.conftest import HubDatabase

INVITES, AUDIT = "20261226103900_invite_platform_index", "20261226104000_audit_account_total"
REPLACED = "audit_agent_at"
_LISTED = "NOT ((action = 'task.rank'::text) AND (COALESCE((detail ->> 'cause'::text), ''::text) = 'spread'::text))"
_NEWEST_BY_DAY = "(((at AT TIME ZONE 'UTC'::text))::date), ((- seq))) INCLUDE (at, seq)"
_PLATFORM = "WHERE ((scope = 'platform'::text) AND (kind = 'user'::text))"
DEFINITIONS = {
    "invite_platform": f"CREATE INDEX invite_platform ON hub.invite USING btree (created_at DESC) {_PLATFORM}",
    "invite_platform_by": "CREATE INDEX invite_platform_by ON hub.invite USING btree (created_by, created_at DESC)"
    f" {_PLATFORM}",
    "audit_account_own": f"CREATE INDEX audit_account_own ON hub.audit USING btree (actor_id, {_NEWEST_BY_DAY}"
    f" WHERE ((org_id IS NULL) AND (actor_kind <> 'device'::text) AND ({_LISTED}))",
    "audit_account_agent": f"CREATE INDEX audit_account_agent ON hub.audit USING btree (agent_id, {_NEWEST_BY_DAY}"
    f" WHERE ((agent_id IS NOT NULL) AND ({_LISTED}))",
}


def _indexes(db: HubDatabase) -> dict[str, tuple[bool, str]]:
    with db.admin() as admin:
        rows = admin.execute(
            "SELECT c.relname, i.indisvalid, pg_get_indexdef(i.indexrelid) FROM pg_index i"
            " JOIN pg_class c ON c.oid = i.indexrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = 'hub' AND c.relname = ANY(%s)",
            ([*DEFINITIONS, REPLACED],),
        ).fetchall()
    return {str(name): (bool(valid), str(definition)) for name, valid, definition in rows}


def test_the_migrations_build_valid_indexes_and_drop_the_one_they_replace(hub_db: HubDatabase, tmp_path: Path) -> None:
    """Both run outside a transaction, so nothing that writes the two tables waits for a build, and a second run changes
    nothing."""
    both = [item for item in load_migrations() if item.stem in (INVITES, AUDIT)]
    assert len(both) == 2
    assert all(migrate.outside_transaction(item) for item in both)
    before = tmp_path / "before"
    before.mkdir()
    for path in Path(migrate.__file__).with_name("migrations").glob("*.sql"):
        if path.stem not in (INVITES, AUDIT):
            shutil.copy(path, before / path.name)
    count = len(load_migrations())
    assert run_migrate(hub_db.migrate_env(), directory=before) == (f"applied {count - 2}", 0)
    assert set(_indexes(hub_db)) == {REPLACED}
    assert run_migrate(hub_db.migrate_env()) == (f"applied {count}", 0)
    built = _indexes(hub_db)
    assert built == {name: (True, definition) for name, definition in DEFINITIONS.items()}
    assert run_migrate(hub_db.migrate_env()) == (f"unchanged {count}", 0)
    assert _indexes(hub_db) == built
