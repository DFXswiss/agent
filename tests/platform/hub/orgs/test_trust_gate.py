"""U-HUB-orgs (ADR-082 section 9.1 as amended): the hub accepts the person's confirmation of an org (`trust`) only while
every active device of the org announced `log.trust`, and keeps a device of an older runner out of an org whose log
already holds a `trust` (`409 peer_outdated` with the devices): such a runner would stop at the unknown entry type. A
device that joins by its own `accept` (its runner verified the log before it accepted) is never refused."""

from __future__ import annotations

import pytest

from agent_hub.crypto import agent as agent_format
from agent_hub.errors import HubError
from tests.platform.hub.agents.own import own_agent
from tests.platform.hub.agents.support import new_agent
from tests.platform.hub.orgs.support import OrgDraft, PlatformLog, World, insert_platform_entries
from tests.platform.hub.seeding import storing


def _features(world: World, device: str, features: str) -> None:
    with storing(world.hub.pool) as connection:
        connection.execute("UPDATE hub.device SET features = %s::text[] WHERE id = %s", (features, device))


def test_a_confirmation_waits_for_every_device_of_the_org(world: World) -> None:
    draft = world.public_org()
    admin = draft.founder
    device = world.device()
    world.join(draft, device)
    _features(world, device.id, "{}")
    draft.add("trust", admin, subject=admin.id)
    with pytest.raises(HubError) as refused:
        draft.append(admin)
    assert (refused.value.code, refused.value.detail) == ("peer_outdated", {"devices": [device.id]})
    draft.drop_pending()
    _features(world, device.id, "{log.trust}")
    draft.add("trust", admin, subject=admin.id)
    draft.append(admin)
    assert world.rows("SELECT count(*) FROM hub.audit WHERE action = 'log.trust'") == [(1,)]
    # a device of an older runner joins by its own `accept`: not refused, the org's log already holds the `trust`
    late = world.device()
    _features(world, late.id, "{}")
    found = draft.invite(admin, kind="device")
    draft.append(admin)
    draft.accept(late, found)
    draft.append(late)


def test_an_older_platform_device_is_not_assigned_to_an_org_with_a_confirmation(world: World) -> None:
    device = world.device("platform")
    log = PlatformLog()
    certified = log.certify(device)
    insert_platform_entries(world.hub.pool, log.entries, world.hub.clock())
    private = world.private_org()
    admin = private.founder
    private.add("trust", admin, subject=admin.id)
    private.append(admin)
    _features(world, device.id, "{}")

    def assign() -> None:
        private.add("device_assign", admin, device=device.id, wg=private.default_wg, platform_seq=certified)
        wraps = private.wraps(admin, "wg", private.default_wg, 1, [device]) + private.wraps(
            admin, "org", private.id, 1, [device]
        )
        private.append(admin, wraps)

    with pytest.raises(HubError) as refused:
        assign()
    assert (refused.value.code, refused.value.detail) == ("peer_outdated", {"devices": [device.id]})
    private.drop_pending()
    _features(world, device.id, "{log.trust}")
    assign()
    assert world.rows("SELECT kind FROM hub.org_member WHERE principal_id = %s", device.id) == [("device",)]


def _agent_with_access(world: World, draft: OrgDraft) -> None:
    """The founder adds an agent whose certificate names full access (pending in the draft)."""
    agent, user = new_agent(world.hub), draft.founder
    cert = agent_format.sign_cert(
        user.identity.sig,
        str(agent.agent_id),
        agent.identity.public(),
        user.id,
        1,
        version=agent_format.CERT_VERSION_ACCESS,
        access="full",
    )
    draft.add(
        "agent_add",
        user,
        subject=str(agent.agent_id),
        user=user.id,
        pub=agent.identity.public(),
        gen=1,
        cert=cert,
        alongside=True,
        access="full",
    )


@pytest.mark.parametrize("stated", ["in the entry that adds the agent", "in an entry of its own"])
def test_the_kind_of_access_waits_for_every_device_of_the_org(world: World, stated: str) -> None:
    """ADR-4880: a runner without `log.agent_access` would stop at the entry, so the hub refuses it before."""
    draft = world.public_org()
    admin = draft.founder
    device = world.device()
    world.join(draft, device)
    if stated == "in an entry of its own":
        agent = own_agent(world.hub, admin, [draft])

        def state() -> None:
            draft.add("agent_access", admin, subject=agent.actor.id, access="full")

    else:

        def state() -> None:
            _agent_with_access(world, draft)

    _features(world, device.id, "{log.agents_alongside}")
    state()
    with pytest.raises(HubError) as refused:
        draft.append(admin)
    assert (refused.value.code, refused.value.detail) == ("peer_outdated", {"devices": [device.id]})
    draft.drop_pending()
    _features(world, device.id, "{log.agents_alongside,log.agent_access}")
    state()
    draft.append(admin)
