"""The list of core repositories and what is keyed to it stay as they are beside the covered repositories (ADR-4518):
the file, the rows and the answer of `/pulls/summary` are the same before and after the covered set is made and read."""

from __future__ import annotations

import json
from types import MappingProxyType, SimpleNamespace
from typing import Any

import pytest

from agent_hub import github_access
from agent_hub.pulls import core_repos, sync
from agent_hub.pulls.covered import repos
from tests.platform.hub.credentials.conftest import desk, fresh_state, published
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.covered.support import World

__all__ = ["desk", "fresh_state", "published"]
ALIASES = MappingProxyType({"api": "dfxswiss/invented-a", "internal": "dfxswiss/invented-b"})


def summary(desk: Desk) -> Any:
    answer = desk.scene.reader.browser.get(f"/v1/orgs/{desk.scene.org}/pulls/summary")
    assert answer.status_code == 200, answer.text
    return answer.json()


def test_the_core_list_its_rows_and_the_summary_are_the_same_before_and_after(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    org, now = str(desk.scene.org), desk.hub.clock()
    entries = core_repos.load()
    with desk.hub.pool.connection() as connection:
        connection.autocommit = True
        with connection.transaction():
            sync.write_list(connection, org, entries, ALIASES, now)
        listed = "SELECT full_name, alias, listed_at, unlisted_at, coordinated FROM hub.core_repo ORDER BY id"
        rows, before = connection.execute(listed).fetchall(), summary(desk)
        core = sorted(name for name, *_ in rows)
        assert core == sorted(repo["repo"] for repo in before["repos"])
        assert len(core) == 8

        world = World(connection, desk.hub.pool)
        world.context = SimpleNamespace(pool=desk.hub.pool, clock=desk.hub.clock)
        monkeypatch.setattr(github_access, "scope_of", lambda context: github_access.Scope(org))
        monkeypatch.setattr(repos, "facts_of", dict)
        for owner in ("dfxswiss", "second-org"):
            world.hook(owner)
        world.reach(*core, "dfxswiss/invented-tool", "second-org/app", org=org)
        assert repos.run_job(world.context) == 2

        assert world.states(org) == {"dfxswiss/invented-tool": "covered", "second-org/app": "covered"}
        assert connection.execute(listed).fetchall() == rows
        assert core_repos.load() == entries
        assert json.dumps(summary(desk)["repos"]) == json.dumps(before["repos"])
        assert connection.execute("SELECT count(*) FROM hub.core_pull").fetchone() == (0,)
