"""U-HUB-contexts (ADR-1316 work package P3): the watch's state comes from the hub's reader - a report names the link's
core pull request in the clear, the hub keeps it with the link's watch only for a listed coordinated core repository of
the core organization, and the assignment then serves the reader's state of it (`agent_hub.contexts.watch`, "The state
from the hub's reader").

Red on the old state: the assignment carried no state of the hub's reader, and a report could not name the pull
request (`pull` was refused as an unknown field), so every watching device read every linked pull request at GitHub.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from typing import Any

import pytest

from agent_hub.crypto.encoding import format_time
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints
from tests.platform.hub.contexts.test_pr_watch import item, report, scene, watched
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import Outbox

pytestmark = without_auto_fix

CoreOrg = Callable[[str | None], None]
REPO = "example-org/example-repo"
NUMBER = 17
"""The pull request the scene's link opens to (`test_pr_links.sealed`)."""
HEAD, BASE = "a" * 40, "b" * 40


@pytest.fixture
def core_org(outbox: Outbox) -> Iterator[CoreOrg]:
    """Run the hub with another `AGENT_HUB_CORE_REPOS_ORG` (`HubConfig.core_repos_org`)."""
    state = outbox.hub.app.state
    original = state.hub

    def change(org: str | None) -> None:
        state.hub = replace(original, config=replace(original.config, core_repos_org=org))

    yield change
    state.hub = original


def core_repo(checkpoints: Checkpoints, full_name: str = REPO, *, org: str | None = None, **columns: Any) -> str:
    """A row of `hub.core_repo` the reader keeps current (`reader` `ok`), with `columns` changed."""
    row = {"reader": "ok", "reconcile_seconds": 60, "unlisted_at": None, "coordinated": True, **columns}
    repo_id, now = new_id(), checkpoints.outbox.hub.clock()
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, unlisted_at, reader, reconcile_seconds,"
        " coordinated) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        repo_id,
        org or checkpoints.scene.org,
        full_name,
        now,
        row["unlisted_at"],
        row["reader"],
        row["reconcile_seconds"],
        row["coordinated"],
    )
    return repo_id


def core_pull(checkpoints: Checkpoints, repo_id: str, *, mergeable: str | None = "conflict") -> None:
    """The reader's row of the scene's pull request: open, its merge state computed for its head and base tip."""
    now = checkpoints.outbox.hub.clock()
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " mergeable, mergeable_head_sha, mergeable_base_sha, mergeable_current, created_at, updated_at, class, counted,"
        " merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, %s, 'a title', 'someone', false, 'open',"
        " 'develop', 'feature', %s, %s, %s, %s, true, %s, %s, 'waiting', true, false, false, %s, 'read')",
        new_id(),
        checkpoints.scene.org,
        repo_id,
        NUMBER,
        HEAD,
        mergeable,
        None if mergeable is None else HEAD,
        None if mergeable is None else BASE,
        now,
        now,
        now,
    )


def kept(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in checkpoints.outbox.desk.rows("SELECT pull_repo_id::text, pull_number FROM hub.pr_link_watch")
    ]


def named(number: int = NUMBER, repo: str = "Example-Org/Example-Repo") -> dict[str, Any]:
    return {"repo": repo, "number": number}


def test_a_named_core_pull_request_is_kept_and_its_readers_state_assigned(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    core_org(str(checkpoints.scene.org))
    repo_id = core_repo(checkpoints)
    updated = format_time(checkpoints.outbox.hub.clock())
    core_pull(checkpoints, repo_id)
    scene(checkpoints)
    found = watched(checkpoints)
    assert found["core_repos"] == [REPO]
    assert [(entry["core"], "pull" in entry) for entry in found["items"]] == [(True, False)]
    # the report names the pull request (any case): the hub keeps it with the watch, by the report's own write
    assert report(checkpoints, item("checking", key=None, reason="pending", pull=named()))[0] == 200
    assert kept(checkpoints) == [(repo_id, NUMBER)]
    (entry,) = watched(checkpoints)["items"]
    assert entry["pull"] == {
        "repo": REPO,
        "number": NUMBER,
        "state": "open",
        "head": "feature",
        "head_sha": HEAD,
        "base": "develop",
        "mergeable": "conflict",
        "mergeable_head_sha": HEAD,
        "mergeable_base_sha": BASE,
        "mergeable_current": True,
        "updated_at": updated,
    }
    # a later report without the name (a runner before P3 that took over the task) keeps it
    assert report(checkpoints, item("clean", key=None))[0] == 200
    assert kept(checkpoints) == [(repo_id, NUMBER)]
    assert "pull" in watched(checkpoints)["items"][0]


@pytest.mark.parametrize(
    "columns",
    [
        {"reader": "throttled", "reconcile_seconds": None, "reader_reset_at": "now"},
        {"read_error": "forbidden"},
        {"read_failure": "timeout", "read_failure_at": "now"},
    ],
)
def test_a_state_the_reader_does_not_keep_current_is_not_assigned(
    checkpoints: Checkpoints, core_org: CoreOrg, columns: dict[str, Any]
) -> None:
    core_org(str(checkpoints.scene.org))
    repo_id = core_repo(checkpoints)
    core_pull(checkpoints, repo_id)
    scene(checkpoints)
    assert report(checkpoints, item("checking", key=None, pull=named()))[0] == 200
    assert "pull" in watched(checkpoints)["items"][0]
    now = checkpoints.outbox.hub.clock()
    names = ", ".join(f"{column} = %s" for column in columns)
    values = [now if value == "now" else value for value in columns.values()]
    checkpoints.outbox.desk.execute(f"UPDATE hub.core_repo SET {names} WHERE id = %s", *values, repo_id)
    # the device reports the link `checking` then and reads it nowhere (ADR-1316 section 5)
    assert "pull" not in watched(checkpoints)["items"][0]


def test_only_a_listed_core_repository_of_the_core_organization_is_kept(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    scene(checkpoints)
    # a hub without a core organization: the item is no core link, the list is empty, a name is ignored
    found = watched(checkpoints)
    assert (found["core_repos"], found["items"][0]["core"]) == ([], False)
    repo_id = core_repo(checkpoints)
    assert report(checkpoints, item("checking", key=None, pull=named()))[0] == 200
    assert kept(checkpoints) == [(None, None)]
    # the core organization is another one: still nothing kept
    core_org(new_id())
    assert report(checkpoints, item("checking", key=None, pull=named()))[0] == 200
    assert kept(checkpoints) == [(None, None)]
    # the scene's organization, but a repository it does not list (another name, unlisted, only for the overview)
    core_org(str(checkpoints.scene.org))
    unlisted = core_repo(checkpoints, "example-org/unlisted", unlisted_at=checkpoints.outbox.hub.clock())
    overview = core_repo(checkpoints, "example-org/overview", coordinated=False)
    for name in ("Example-Org/Other", "Example-Org/Unlisted", "Example-Org/Overview"):
        assert report(checkpoints, item("checking", key=None, pull=named(repo=name)))[0] == 200
        assert kept(checkpoints) == [(None, None)]
    assert watched(checkpoints)["core_repos"] == [REPO]
    assert {unlisted, overview}.isdisjoint({row[0] for row in kept(checkpoints)})
    # the listed one is kept, also by a report of a conflict
    assert report(checkpoints, item(pull=named()))[0] == 200
    assert kept(checkpoints) == [(repo_id, NUMBER)]


def test_a_malformed_name_is_refused(checkpoints: Checkpoints) -> None:
    scene(checkpoints)
    for pull in ({"repo": "no-slash", "number": 1}, {"repo": REPO, "number": 0}, {"repo": REPO}):
        assert report(checkpoints, item("checking", key=None, pull=pull), extensions=NOT_CONTRACT)[0] == 400
