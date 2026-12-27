"""DR-01 with `uuid[]` columns: a non-empty `vault_item.vm_sessions` (ADR-904) is exported as the strings of its IDs and
restored as `uuid[]`, exactly; and the hub-wide cursor of the membership fill, which names other orgs (`pending`), is
in no org's export, so a pending org never stops an export and a restore keeps the cursor its migration seeded."""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

from tests.platform.hub.backup.support import Estate, rows_of, table_rows
from tests.platform.hub.backup.test_roundtrip import restored
from tests.platform.hub.conftest import HubDatabase


def test_a_uuid_array_round_trips_and_the_fill_cursor_is_not_exported(estate: Estate, target: HubDatabase) -> None:
    with estate.hub.pool.connection() as connection, connection.transaction():
        # the item released to the estate's task with the confirmation switch on, two sessions confirmed (ADR-904)
        connection.execute(
            "UPDATE hub.vault_item SET vm_task_id = %s, vm_until = %s, vm_set_by = %s, vm_confirm = true,"
            " vm_sessions = ARRAY[%s, %s]::uuid[] WHERE id = %s",
            (
                estate.task,
                estate.hub.clock() + timedelta(hours=1),
                estate.scene.writer.id,
                estate.session,
                estate.task,
                estate.vault_item,
            ),
        )
        connection.execute(
            "INSERT INTO hub.org_member_span_fill (id, after_org, done, pending)"
            " VALUES (1, %s, true, ARRAY[%s]::uuid[]) ON CONFLICT (id) DO UPDATE"
            " SET after_org = EXCLUDED.after_org, done = true, pending = EXCLUDED.pending",
            (estate.other_org, estate.other_org),
        )
    data = estate.export()
    (item,) = [row for row in rows_of(data, "vault_item") if row["id"] == estate.vault_item]
    assert item["vm_sessions"] == [estate.session, estate.task]
    assert rows_of(data, "org_member_span_fill") == []
    assert restored(target, [data, estate.export(estate.other_org)]) > 0
    query = "SELECT vm_sessions, pg_typeof(vm_sessions)::text, vm_task_id, vm_confirm FROM hub.vault_item WHERE id = %s"
    with target.admin() as admin:
        back = admin.execute(query, (estate.vault_item,)).fetchall()
    assert back == estate.rows(query, estate.vault_item)
    assert back[0][0] == [UUID(estate.session), UUID(estate.task)]
    assert back[0][1] == "uuid[]"
    # the restored hub holds the finished cursor of its migration, without the pending org of the source
    assert table_rows(target, "org_member_span_fill") == [("(1,,t,{})",)]
