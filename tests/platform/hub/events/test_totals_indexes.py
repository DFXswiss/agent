"""The indexes that keep the invitation lists, the account audit and the history of a merge request with their totals
within the maximum (ADR-1191): the migrations `20261226220600_invite_platform_index`,
`20261226220601_audit_account_total`, `20261226220602_invite_org_kind_index` and `20261226220603_audit_merge_history`;
beside those of the first one stand the two of `20261230061048_invite_platform_order`, for the previous hub code reads
the list from the former ones."""

from __future__ import annotations

import shutil
from pathlib import Path

from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from tests.platform.hub.conftest import HubDatabase

STEMS = (
    "20261226220600_invite_platform_index",
    "20261226220601_audit_account_total",
    "20261226220602_invite_org_kind_index",
    "20261226220603_audit_merge_history",
)
REPLACED = ("audit_agent_at",)
ORDERED = {"invite_platform_order", "invite_platform_by_order"}
"""Built inside a transaction, before the migrations of `STEMS`."""
_LISTED = "NOT ((action = 'task.rank'::text) AND (COALESCE((detail ->> 'cause'::text), ''::text) = 'spread'::text))"
_DAY = "(((at AT TIME ZONE 'UTC'::text))::date)"
_MONTH = "((date_trunc('month'::text, (at AT TIME ZONE 'UTC'::text)))::date)"
_PLATFORM = "WHERE ((scope = 'platform'::text) AND (kind = 'user'::text))"


def _account(name: str, whose: str, period: str, only: str) -> str:
    return (
        f"CREATE INDEX {name} ON hub.audit USING btree ({whose}, {period}, ((- seq))) INCLUDE (at, seq)"
        f" WHERE ({only} AND ({_LISTED}))"
    )


_OWN = "(org_id IS NULL) AND (actor_kind <> 'device'::text)"
_AGENT = "(agent_id IS NOT NULL)"
DEFINITIONS = {
    "invite_platform": f"CREATE INDEX invite_platform ON hub.invite USING btree (created_at DESC) {_PLATFORM}",
    "invite_platform_by": "CREATE INDEX invite_platform_by ON hub.invite USING btree"
    f" (created_by, created_at DESC) {_PLATFORM}",
    "invite_platform_order": "CREATE INDEX invite_platform_order ON hub.invite USING btree"
    ' (created_at DESC, id COLLATE "C" DESC)'
    " WHERE ((scope = 'platform'::text) AND (kind = 'user'::text)"
    " AND (created_at > '-infinity'::timestamp with time zone))",
    "invite_platform_by_order": "CREATE INDEX invite_platform_by_order ON hub.invite USING btree"
    f' (created_by, created_at DESC, id COLLATE "C" DESC) {_PLATFORM}',
    "invite_org_kind": "CREATE INDEX invite_org_kind ON hub.invite USING btree (org_id, kind, created_at DESC)"
    " WHERE (org_id IS NOT NULL)",
    "audit_merge_history": "CREATE INDEX audit_merge_history ON hub.audit USING btree (org_id, target_id, ((- seq)))"
    " INCLUDE (seq, at, wg_id, actor_id) WHERE ((action = 'pr.merge_request'::text) AND (org_id IS NOT NULL)"
    " AND (target_id IS NOT NULL) AND (seq > 0))",
    "audit_account_own": _account("audit_account_own", "actor_id", _DAY, _OWN),
    "audit_account_own_month": _account("audit_account_own_month", "actor_id", _MONTH, _OWN),
    "audit_account_agent": _account("audit_account_agent", "agent_id", _DAY, _AGENT),
    "audit_account_agent_month": _account("audit_account_agent_month", "agent_id", _MONTH, _AGENT),
}


def _indexes(db: HubDatabase) -> dict[str, tuple[bool, str]]:
    with db.admin() as admin:
        rows = admin.execute(
            "SELECT c.relname, i.indisvalid, pg_get_indexdef(i.indexrelid) FROM pg_index i"
            " JOIN pg_class c ON c.oid = i.indexrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = 'hub' AND c.relname = ANY(%s)",
            ([*DEFINITIONS, *REPLACED],),
        ).fetchall()
    return {str(name): (bool(valid), str(definition)) for name, valid, definition in rows}


def test_the_migrations_build_valid_indexes_and_drop_the_one_they_replace(hub_db: HubDatabase, tmp_path: Path) -> None:
    """All run outside a transaction, so nothing that writes the two tables waits for a build, and a second run changes
    nothing."""
    ours = [item for item in load_migrations() if item.stem in STEMS]
    assert len(ours) == len(STEMS)
    assert all(migrate.outside_transaction(item) for item in ours)
    before = tmp_path / "before"
    before.mkdir()
    for path in Path(migrate.__file__).with_name("migrations").glob("*.sql"):
        if path.stem not in STEMS:
            shutil.copy(path, before / path.name)
    count = len(load_migrations())
    assert run_migrate(hub_db.migrate_env(), directory=before) == (f"applied {count - len(STEMS)}", 0)
    assert set(_indexes(hub_db)) == {"audit_agent_at", *ORDERED}
    assert run_migrate(hub_db.migrate_env()) == (f"applied {count}", 0)
    built = _indexes(hub_db)
    assert built == {name: (True, definition) for name, definition in DEFINITIONS.items()}
    assert run_migrate(hub_db.migrate_env()) == (f"unchanged {count}", 0)
    assert _indexes(hub_db) == built
