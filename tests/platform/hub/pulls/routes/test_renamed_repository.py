"""After a rename at GitHub the Agent API answers by the old and the new name alike (ADR-1137,
`agent_hub.pulls.renames`), and `GET /v1/me` names the former names to the clients that look for a sealed link."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub import repo_names
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.pulls import renames
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.support import Seed
from tests.platform.hub.pulls.routes.test_pull_overview import count, get, put, setting_path

OLD, NEW = "example-org/before", "example-org/after"
IDENT = 71


@pytest.fixture(autouse=True)
def forgotten() -> Iterator[None]:
    repo_names.learn(())
    yield
    repo_names.learn(())


@pytest.fixture
def seed(desk: Desk) -> Seed:
    return Seed(desk.hub.pool, desk.scene.org, desk.hub.clock())


def rename(desk: Desk, old: str = OLD, new: str = NEW, taken: datetime | None = None) -> None:
    moved = renames.Moved(UUID(str(desk.scene.org)), IDENT, old, new, taken)
    with transaction(desk.hub.pool) as connection:
        assert renames.apply(connection, moved, desk.hub.clock(), renames.EVENT)
        repo_names.load(connection)


def former(desk: Desk, actor: Any) -> Any:
    [org] = [org for org in actor.browser.get("/v1/me").json()["orgs"] if org["org_id"] == str(desk.scene.org)]
    return org["former_repos"]


def test_every_read_answers_the_old_name_as_the_new_one(desk: Desk, seed: Seed) -> None:
    repo = seed.repo(OLD, github_id=IDENT, read_at=seed.now, reconciled_at=seed.now)
    seed.pull(repo, 1)
    put(desk, [OLD])
    org = desk.scene.org
    paths = [
        f"/v1/orgs/{org}/pulls?repo={{}}",
        f"/v1/orgs/{org}/pulls/{{}}/1",
        f"/v1/orgs/{org}/pulls/{{}}/1/todos",
        f"/v1/orgs/{org}/repairs/{{}}",
    ]
    before = [get(desk, path.format(OLD)) for path in paths]
    rename(desk)
    count(desk)
    assert get(desk, setting_path(desk))["repos"] == [NEW]
    for path, was in zip(paths, before, strict=True):
        found = get(desk, path.format(NEW))
        assert get(desk, path.format(OLD)) == found
        assert str(found).replace(NEW, OLD) == str(was), path
    [only] = get(desk, f"/v1/orgs/{org}/pulls/summary")["repos"]
    assert (only["repo"], only["id"]) == (NEW, repo)


def test_me_names_the_former_names_with_the_time_another_repository_took_one(desk: Desk, seed: Seed) -> None:
    assert former(desk, desk.scene.reader) == []
    seed.repo(OLD, github_id=IDENT)
    now = desk.hub.clock()
    rename(desk)
    named = {"repo": OLD, "present": NEW, "renamed_at": format_time(now), "held_from": None, "taken_at": None}
    assert former(desk, desk.scene.reader) == [named]
    with transaction(desk.hub.pool) as connection:
        taken = {"now": now + timedelta(days=1), "name": OLD, "id": IDENT + 1, "org": None}
        connection.execute(renames.TAKEN, taken)
    at = format_time(now + timedelta(days=1))
    assert former(desk, desk.scene.reader) == [{**named, "taken_at": at}]


def test_me_names_each_repository_that_had_one_name_for_its_own_time(desk: Desk) -> None:
    """The time of the second one begins when it took the name of the first one and ends when a third one took it."""
    now, org = desk.hub.clock(), UUID(str(desk.scene.org))
    days = [now + timedelta(days=day) for day in range(4)]
    with transaction(desk.hub.pool) as connection:
        for ident, new, left, taken in ((IDENT, NEW, 0, 1), (IDENT + 1, "example-org/second", 2, 3)):
            assert renames.apply(connection, renames.Moved(org, ident, OLD, new), days[left], renames.EVENT)
            connection.execute(renames.TAKEN, {"now": days[taken], "name": OLD, "id": ident + 1, "org": org})
    found = [(row["present"], row["held_from"], row["taken_at"]) for row in former(desk, desk.scene.admin)]
    assert found == [
        ("example-org/second", format_time(days[1]), format_time(days[3])),
        (NEW, None, format_time(days[1])),
    ]


def test_a_repository_the_hub_does_not_read_is_named_to_an_admin_alone(desk: Desk) -> None:
    rename(desk)
    assert former(desk, desk.scene.reader) == []
    assert [row["present"] for row in former(desk, desk.scene.admin)] == [NEW]
