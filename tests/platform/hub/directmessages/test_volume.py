"""The volume data set's direct messages (`scripts/hub_test_volume.py`, `Seeder.direct_messages`, ADR-1050): the
founder's long messages to a joined user pass the hub's own check, form one conversation of more than ten messages
with the hub's `total`, and open for the user."""

from __future__ import annotations

from typing import Any

from agent_hub.crypto import directmessage
from tests.platform.hub.directmessages.conftest import Scene
from tests.platform.hub.test_volume_cache import Director, script


def test_the_volume_seed_writes_one_long_conversation_the_user_reads(scene: Scene) -> None:
    volume: Any = script("hub_test_volume")
    seeder = volume.Seeder(Director(scene.hub.pool))
    founder = volume.Actor(scene.alice.id, "user", scene.alice.identity)
    seeder.org = volume.Org(scene.org.id, scene.org.id, founder)  # the workgroup is not read here
    seeder.root_key = scene.hub.config.platform_root_key
    assert volume.COUNTS["direct_messages"] > 10
    seeder.direct_messages(scene.bob.id, 12)
    assert scene.bob.client is not None
    page = scene.bob.client.get("/v1/direct-messages", params={"org": scene.org.id, "with": scene.alice.id}).json()
    assert (page["total"], page["unread"], len(page["messages"])) == (12, 12, 12)
    newest = page["messages"][0]
    body = directmessage.open_message(
        scene.bob.identity.kem, scene.bob.id, newest["message"], scene.alice.identity.sig_public()
    )
    text = str(body["text"])
    assert text.startswith("Message 12\n")
    assert len(text) > 1000
    listed = scene.bob.client.get("/v1/direct-messages/conversations", params={"org": scene.org.id}).json()
    assert [(c["with"], c["messages"]) for c in listed["conversations"]] == [(scene.alice.id, 12)]
