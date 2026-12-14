"""U-HUB-log (genesis, referral, ADR-1104 section 3): the private organization a platform user invitation created is
referred by the private organization of the invitation's creator; an invitation of the operator, an inviter without a
private organization and a non-private organization refer nobody. The migration takes the same relations of the
organizations that existed before it from their stored invitations."""

from __future__ import annotations

import re
from pathlib import Path
from uuid import UUID

from agent_hub.billing import referral
from tests.platform.hub.orgs.support import World

MIGRATION = (
    Path(__file__).resolve().parents[4] / "src/agent_hub/db/migrations/20261214090514_referral_credit.sql"
).read_text(encoding="utf-8")


def _invited_by(world: World, creator: str | None) -> tuple[str, str]:
    """A private org created through a platform user invitation of `creator`: its ID and the invitation."""
    draft = world.org(private=True)
    invite_id = world.platform_invite(draft.founder)
    with world.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.invite SET created_by = %s WHERE id = %s", (creator, invite_id))
    response = draft.create(invite_id)
    assert response.status_code == 200, response.text
    return draft.id, invite_id


def _relations(world: World) -> list[tuple[str, str, str]]:
    return [
        (str(org), str(referrer), invite)
        for org, referrer, invite in world.rows("SELECT org_id, referrer_org_id, invite_id FROM hub.referral")
    ]


def _backfill(world: World) -> list[tuple[str, str, str]]:
    found = re.search(r"INSERT INTO hub\.referral \([^)]*\)\n(SELECT .*?);", MIGRATION, re.DOTALL)
    assert found is not None
    return [(str(row[0]), str(row[1]), row[2]) for row in world.rows(found.group(1))]


def test_the_inviters_private_org_refers_the_new_private_org(world: World) -> None:
    inviter = world.private_org()
    referred, invite_id = _invited_by(world, inviter.founder.id)
    [(org, referrer, invite)] = _relations(world)
    assert (org, referrer, invite) == (referred, inviter.id, invite_id)
    [(since, created)] = world.rows("SELECT since, created_at FROM hub.referral")
    assert since == created == world.hub.clock()
    # the migration finds the same relation in the stored invitations
    assert _backfill(world) == [(referred, inviter.id, invite_id)]
    # recording again changes nothing
    with world.hub.pool.connection() as connection, connection.transaction():
        assert referral.record(connection, UUID(referred), invite_id, world.hub.clock()) is False


def test_nobody_refers_without_a_private_org_of_the_inviter(world: World) -> None:
    operator_invited, _ = _invited_by(world, None)
    inviter = world.public_org()  # the inviter has no private organization
    _invited_by(world, inviter.founder.id)
    assert _relations(world) == []
    assert _backfill(world) == []
    assert operator_invited not in {row[0] for row in world.rows("SELECT org_id::text FROM hub.referral")}


def test_a_non_private_org_is_never_referred(world: World) -> None:
    inviter = world.private_org()
    world.public_org(inviter.founder)
    assert _relations(world) == []
    assert _backfill(world) == []
