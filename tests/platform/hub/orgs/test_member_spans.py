"""U-HUB-log (membership spans): `hub.org_member_span` keeps every membership of a member - a rejoin opens a new span
and leaves the earlier one with its end, while `org_member` keeps only the newest - written by the projection of each
append and equal after `agent-hub rebuild-projections` (02-data-model.md section 2.2, 08-monitoring.md section 6.3)."""

from __future__ import annotations

from agent_hub.orgs.projections import rebuild_orgs
from tests.platform.hub.orgs.support import World

SPANS = "SELECT org_id, principal_id, kind, joined_seq, removed_seq FROM hub.org_member_span ORDER BY 1, 2, 4"


def test_a_member_that_left_and_joined_again_keeps_both_spans_and_a_rebuild_writes_the_same(world: World) -> None:
    draft = world.public_org()
    admin = draft.founder
    member = world.user()
    world.join(draft, member)
    (first,) = world.rows("SELECT joined_seq FROM hub.org_member WHERE principal_id = %s", member.id)
    draft.add("remove", admin, subject=member.id)
    draft.add("rotate", admin, scope="org", scope_id=draft.id, epoch=2)
    draft.add("rotate", admin, scope="wg", scope_id=draft.default_wg, epoch=2)
    wraps = draft.wraps(admin, "org", draft.id, 2, [admin]) + draft.wraps(admin, "wg", draft.default_wg, 2, [admin])
    response = draft.post(admin, wraps)
    assert response.status_code == 200, response.text
    (removed,) = world.rows("SELECT removed_seq FROM hub.org_member WHERE principal_id = %s", member.id)
    world.join(draft, member)
    (second,) = world.rows("SELECT joined_seq FROM hub.org_member WHERE principal_id = %s", member.id)
    spans = world.rows(
        "SELECT kind, joined_seq, removed_seq FROM hub.org_member_span WHERE principal_id = %s ORDER BY joined_seq",
        member.id,
    )
    # the earlier membership keeps its end; the newest one runs and is the `org_member` row
    assert spans == [("user", first[0], removed[0]), ("user", second[0], None)]
    assert first[0] < removed[0] < second[0]
    # the founder's one membership
    assert world.rows("SELECT joined_seq, removed_seq FROM hub.org_member_span WHERE principal_id = %s", admin.id) == [
        (0, None)
    ]
    incremental = world.rows(SPANS)
    with world.hub.pool.connection() as connection, connection.transaction():
        assert rebuild_orgs(connection, world.hub.config) == 1
    assert world.rows(SPANS) == incremental
