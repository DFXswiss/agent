"""U-HUB-release (ADR-1821 with ADR-849 steps 4 and 5): the seam reads the sealed mailbox of #1827 - the device key of a
live target of the workgroup and the `request` and `not_after` of its proposal entry by target and sequence number;
a retired target, another workgroup's, another kind of entry or an unknown one is unknown. Skipped while the hub has no
mailbox (`agent_hub.deploy.targets`): then the seam is `targets.Unbuilt`."""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.release import targets
from tests.platform.hub.contexts.support import Checkpoints

MAILBOX = importlib.util.find_spec(targets.MAILBOX_MODULE) is not None


def test_the_shipped_source_follows_the_mailbox_module() -> None:
    assert isinstance(targets.built(), targets.Mailbox if MAILBOX else targets.Unbuilt)


@dataclass(frozen=True)
class _Target:
    wg_id: UUID
    device_sig_raw: bytes
    retired_at: datetime | None = None


class _Targets:
    """`agent_hub.deploy.targets` as the seam calls it (`load`)."""

    def __init__(self, found: dict[UUID, _Target]) -> None:
        self.found = found

    def load(self, connection: Any, target_id: UUID) -> _Target | None:
        return self.found.get(target_id)


@pytest.mark.skipif(not MAILBOX, reason="the hub has no mailbox of ADR-849 yet (#1827)")
def test_the_mailbox_names_the_key_and_the_proposal_of_a_live_target_of_the_workgroup(
    checkpoints: Checkpoints,
) -> None:
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    wg, other = UUID(str(desk.wg)), UUID(uuid7())
    live, retired, foreign = UUID(uuid7()), UUID(uuid7()), UUID(uuid7())
    key = bytes(range(32))
    source = targets.Mailbox(
        _Targets(
            {
                live: _Target(wg, key),
                retired: _Target(wg, key, hub.clock()),
                foreign: _Target(other, key),
            }
        )
    )
    targets.configure(source)
    not_after = hub.clock().replace(microsecond=0) + timedelta(hours=12)
    for seq, kind in ((1, "proposal"), (2, "signature")):
        desk.execute(
            "INSERT INTO hub.deploy_entry (target_id, seq, id, org_id, wg_id, kind, request, fingerprint, not_after,"
            " by_user, entry, received_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, '{}', now())",
            live,
            seq,
            uuid7(),
            desk.org,
            wg,
            kind,
            "a" * 64,
            None if kind == "proposal" else "SHA256:" + "A" * 43,
            not_after if kind == "proposal" else None,
            None if kind == "proposal" else checkpoints.scene.writer.id,
        )
    with hub.pool.connection() as connection:
        assert targets.device_signing_key(connection, wg, live) == key
        assert targets.device_signing_key(connection, wg, retired) is None
        assert targets.device_signing_key(connection, wg, foreign) is None
        assert targets.device_signing_key(connection, wg, UUID(uuid7())) is None
        assert targets.proposal_meta(connection, wg, live, 1) == targets.ProposalMeta("a" * 64, not_after)
        assert targets.proposal_meta(connection, wg, live, 2) is None  # a signature entry
        assert targets.proposal_meta(connection, wg, live, 3) is None
        assert targets.proposal_meta(connection, other, live, 1) is None
