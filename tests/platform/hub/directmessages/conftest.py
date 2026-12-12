"""Test support of direct messages (ADR-1050): an organization with members on the running hub and sealed messages."""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from agent_hub.crypto import directmessage
from agent_hub.crypto.ids import uuid7
from agent_hub.stream import publish
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.orgs.support import Actor, OrgDraft, World

Json = dict[str, Any]
TS = "2026-12-12T15:30:00.123Z"


@pytest.fixture
def world(hub: HubHarness) -> World:
    return World(hub)


@pytest.fixture
def published() -> Iterator[publish.MemoryPublisher]:
    recorder = publish.MemoryPublisher()
    previous = publish.set_publisher(recorder)
    yield recorder
    publish.set_publisher(previous)


@dataclass
class Scene:
    """One organization with the members `alice`, `bob` and `carol`; `dave` is a member of another organization."""

    world: World
    org: OrgDraft
    alice: Actor
    bob: Actor
    carol: Actor
    dave: Actor
    agents: dict[str, list[Actor]] = field(default_factory=dict)
    """The active own-identity agents of a person (`own_agent`), by the person's ID."""

    @property
    def hub(self) -> HubHarness:
        return self.world.hub

    def readers(self, sender: Actor, recipient: Actor) -> list[Actor]:
        """Both persons and their agents."""
        return [sender, recipient, *self.agents.get(sender.id, []), *self.agents.get(recipient.id, [])]

    def seal(
        self,
        author: Actor,
        to: Actor,
        *,
        text: str = "Hello there",
        readers: Sequence[Actor] | None = None,
        reply_to: str = "",
        message_id: str | None = None,
        org: str | None = None,
        sender: Actor | None = None,
    ) -> Json:
        """A message sealed by `author` (a person or one of its agents) to `to`, for `readers` (default: the readers
        of the person of `author` and `to`)."""
        person = sender or author
        chosen = self.readers(person, to) if readers is None else readers
        return directmessage.seal_message(
            id=message_id or uuid7(),
            org=org or self.org.id,
            author=author.identity.sig,
            author_id=author.id,
            to=to.id,
            reply_to=reply_to,
            ts=TS,
            readers={reader.id: reader.identity.kem_public() for reader in chosen},
            text=text,
        )

    def send(self, author: Actor, message: Json) -> httpx.Response:
        assert author.client is not None
        return author.client.post("/v1/direct-messages", json={"message": message})

    def rows(self, query: str, *params: object) -> list[tuple[Any, ...]]:
        return self.world.rows(query, *params)


@pytest.fixture
def scene(world: World) -> Scene:
    alice, bob, carol, dave = world.user(), world.user(), world.user(), world.user()
    org = world.public_org(alice)
    world.join(org, bob)
    world.join(org, carol)
    world.public_org(dave)
    return Scene(world, org, alice, bob, carol, dave)


def person_id(actor: Actor) -> uuid.UUID:
    return uuid.UUID(actor.id)
