"""U-HUB-release (ADR-1821 with ADR-849 steps 4 and 5): the gate reads the real sealed mailbox of #1827 - the device
key of a live target of the workgroup (`agent_hub.deploy.targets.load`, `Target.device_sig_raw`) and the `request` and
`not_after` of its proposal entry by target and sequence number (`hub.deploy_entry`); a retired target, another
workgroup's, another kind of entry or an unknown one is unknown."""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.keys import ed25519_public_raw
from agent_hub.release import targets
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.release.support import Device, release_text
from tests.platform.hub.workitems.support import second_wg


def test_the_mailbox_names_the_key_and_the_proposal_of_a_live_target_of_the_workgroup(
    checkpoints: Checkpoints,
) -> None:
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    wg = UUID(str(desk.wg))
    live, retired = Device(desk, wg), Device(desk, wg)
    retired.retire()
    other = UUID(second_wg(desk, checkpoints.scene.writer))
    foreign = Device(desk, other)
    release = release_text(hub.clock(), hours=12)
    seq, _signed = live.propose(release)
    desk.execute(
        "INSERT INTO hub.deploy_entry (target_id, seq, id, org_id, wg_id, kind, request, fingerprint, by_user, entry,"
        " received_at) VALUES (%s, 2, %s, %s, %s, 'signature', %s, %s, %s, '{}', now())",
        live.target,
        uuid7(),
        desk.org,
        wg,
        "a" * 64,
        "SHA256:" + "A" * 43,
        checkpoints.scene.writer.id,
    )
    with hub.pool.connection() as connection:
        assert targets.device_signing_key(connection, wg, live.target) == ed25519_public_raw(live.key)
        assert targets.device_signing_key(connection, wg, retired.target) is None
        assert targets.device_signing_key(connection, wg, foreign.target) is None
        assert targets.device_signing_key(connection, other, foreign.target) == ed25519_public_raw(foreign.key)
        assert targets.device_signing_key(connection, wg, UUID(uuid7())) is None
        found = targets.proposal_meta(connection, wg, live.target, seq)
        assert found is not None
        assert found.not_after == hub.clock().replace(microsecond=0) + timedelta(hours=12)
        assert targets.proposal_meta(connection, wg, live.target, 2) is None  # a signature entry
        assert targets.proposal_meta(connection, wg, live.target, 3) is None
        assert targets.proposal_meta(connection, other, live.target, seq) is None
