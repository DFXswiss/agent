"""U-HUB-support, the unique name of an organization (ADR-2813, ADR-096): a support person of a released workgroup
neither sets the name of its organization nor is told it, and a link the hub sends to that person carries the ID."""

from __future__ import annotations

import uuid
from typing import Any

from agent_hub.orgs import unique_name
from tests.platform.hub.support.conftest import Roots
from tests.platform.hub.support.test_support import release
from tests.platform.hub.tasks.support import Desk


def test_a_support_person_neither_sets_nor_learns_the_name(desk: Desk, roots: Roots, world: Any) -> None:
    person, admin = world.user(), desk.scene.admin
    roots.support(person)
    released = release(desk, admin, "write", [person])
    assert released.status_code == 200, released.text
    path = f"/v1/orgs/{desk.org}/unique-name"
    assert admin.browser.put(path, json={"unique_name": "dfx"}).status_code == 200
    assert person.browser.get(f"/v1/orgs/{desk.org}/log").status_code == 200  # the release is in effect
    refused = person.browser.put(path, json={"unique_name": "acme"})
    assert (refused.status_code, refused.json()) == (403, {"error": "forbidden"})
    assert person.browser.get("/v1/me").json()["orgs"] == []
    org, people = uuid.UUID(desk.org), [uuid.UUID(person.id), uuid.UUID(admin.id)]
    with desk.hub.pool.connection() as connection:
        assert unique_name.readable(connection, [org], people) == {(org, uuid.UUID(admin.id)): "dfx"}
