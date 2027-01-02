"""U-HUB-release (ADR-5312 section 12): `GET /v1/me/approval-passkeys?agent_acts=true` names the release approval
the person's agent with full access gave with its own key, with its agent, its key and the state of the release, and
the signature entry the agent delivered for it. Another person sees none of it, and the revocation of the agent ends
it."""

from __future__ import annotations

from agent_hub.auth import approval_agent
from agent_hub.release import text
from tests.platform.hub.agents import production_support as own
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.release.test_release_agent_approval import _agent, _approved, _ready

ACTS = f"{own.KEYS}?agent_acts=true"


def test_the_person_sees_the_release_approval_of_their_agent(checkpoints: Checkpoints) -> None:
    writer, device, release, body = _ready(checkpoints)
    agent, client = _agent(checkpoints, writer.id)
    status, answer, fingerprint = _approved(checkpoints, agent, client, device, body)
    assert (status, answer["state"]) == (200, "ordered")
    seen = writer.browser.get(ACTS).json()["agent_acts"]
    request = text.parse(release).request_id
    assert [(row["agent_id"], row["request_id"], row["fingerprint"], row["state"]) for row in seen["approvals"]] == [
        (str(agent.agent_id), request, fingerprint, "ordered")
    ]
    assert [(row["agent_id"], row["target_id"], row["request_id"]) for row in seen["signatures"]] == [
        (str(agent.agent_id), str(device.target), request)
    ]
    assert seen["devices"] == []
    # the agent itself reads the same rows; another person reads none of them
    assert client.get(ACTS).json()["agent_acts"] == seen
    assert checkpoints.scene.stranger.browser.get(ACTS).json()["agent_acts"] == approval_agent.nothing()
    # the revocation of the agent ends what it made
    own.revoke(checkpoints.outbox.hub, writer.id, agent.agent_id)
    assert writer.browser.get(ACTS).json()["agent_acts"] == approval_agent.nothing()
