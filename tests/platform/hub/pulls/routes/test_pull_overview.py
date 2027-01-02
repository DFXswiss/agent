"""U-HUB-pull-overview (ADR-1516): the organization's setting of the open pull request overview and the counts of its
page - read by every member, written whole by an admin, audited, kept on change, refused for a stranger and for a
malformed list; the counts are GitHub's open pull requests of the organization's own rows in the setting's order, null
where no current read holds them; a change of the core organization's setting reaches the reader's list within a pass
of `pulls.sync_overview`, a removal is in effect at once, and every change sends the frame `pulls`."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

import agent_hub
from agent_hub import github_access
from agent_hub.coordinator import jobs as coordinator_jobs
from agent_hub.coordinator import nextstore
from agent_hub.crypto.encoding import format_time
from agent_hub.glance import read as glance_read
from agent_hub.pulls import course, every, overview, sync, tasks
from agent_hub.pulls import frames as pulls_frames
from agent_hub.pulls import shown as pulls_shown
from agent_hub.pulls.shown import Contended
from agent_hub.stream import publish
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.support import Seed
from tests.platform.hub.test_volume_cache import Director, script

Json = dict[str, Any]
SETTING = ["Example-Org/App", "example-org/backend", "example-org/agent", "example-org/docs"]


def setting_path(desk: Desk) -> str:
    return f"/v1/orgs/{desk.scene.org}/pull-overview"


def counts_path(desk: Desk) -> str:
    return f"/v1/orgs/{desk.scene.org}/pulls/open-counts"


def get(desk: Desk, path: str, status: int = 200, actor: Any = None) -> Json:
    response = (actor or desk.scene.reader).browser.get(path)
    assert response.status_code == status, response.text
    return dict(response.json())


def count(desk: Desk) -> int:
    """One pass of the job `coordinator.next_steps`, which works the facts and figures of the reads out and stores them
    (ADR-1516 section 13); the number of pull requests of which something changed."""
    return nextstore.run_job(desk.hub.app.state.hub)


def put(desk: Desk, repos: Any, status: int = 200, actor: Any = None, *, counted: bool = True) -> Json:
    """Save the setting; unless `counted` is false the job's next pass follows it, as in the running hub."""
    extensions = NOT_CONTRACT if status != 200 else {}
    response = (actor or desk.scene.admin).browser.put(setting_path(desk), json={"repos": repos}, extensions=extensions)
    assert response.status_code == status, response.text
    if status == 200 and counted:
        count(desk)
    return dict(response.json())


def formed(params: dict[str, Any]) -> dict[str, Any]:
    """The query with a person of one workgroup: with the `form` that means it (`every.FORM_WG`, `routes._person_form`).
    A person over every workgroup the caller reads is checked in `test_covered_pulls`."""
    return {**params, "form": every.FORM_WG} if "person" in params else params


def plain(answer: Json) -> Json:
    """An answer of `open-counts` without the split of its total, its bars, the time of the check and the
    repositories no total names (all in `test_covered_pulls`)."""
    left = ("figures", "people", "counted_at", "unreadable_total", "unreadable", "pending_total", "pending")
    return {key: value for key, value in answer.items() if key not in left}


def audit(desk: Desk) -> list[tuple[str, Any]]:
    rows = desk.fleet.rows("SELECT actor_id, detail FROM hub.audit WHERE action = 'org.pull_overview' ORDER BY seq")
    return [(str(row[0]), row[1]) for row in rows]


@pytest.fixture
def seed(desk: Desk) -> Seed:
    return Seed(desk.hub.pool, desk.scene.org, desk.hub.clock())


@pytest.fixture
def core_org(desk: Desk) -> Iterator[None]:
    """The hub with the scene's organization as `AGENT_HUB_CORE_REPOS_ORG`."""
    state = desk.hub.app.state
    original = state.hub
    state.hub = replace(original, config=replace(original.config, core_repos_org=str(desk.scene.org)))
    yield
    state.hub = original


def frames(published: publish.MemoryPublisher) -> list[Any]:
    return [item for item in published.items() if item.frame == "pulls"]


def test_an_organization_without_a_setting_has_no_repository_and_no_count(desk: Desk) -> None:
    # no reader's list is fed by this organization's setting (it is not the core organization): `list_pending` null
    assert get(desk, setting_path(desk)) == {"repos": [], "set_at": None, "list_pending": None}
    # no repository: no total (a dash, never a false zero) and none uncounted
    nothing: Json = {"repos": [], "total": None, "uncounted": 0, "figures": None, "counted_at": None}
    nothing |= {"people": None, "unreadable_total": 0, "unreadable": None, "pending_total": 0, "pending": None}
    assert get(desk, counts_path(desk)) == nothing
    assert count(desk) == 0
    assert get(desk, counts_path(desk)) == nothing
    assert desk.fleet.rows("SELECT count(*) FROM hub.core_pull_overview") == [(0,)]


def test_an_admin_sets_the_list_every_member_reads_it_and_a_change_is_audited_and_kept(
    desk: Desk, published: publish.MemoryPublisher
) -> None:
    answer = put(desk, SETTING, counted=False)
    assert answer["repos"] == SETTING
    assert answer["set_at"] is not None
    for actor in (desk.scene.reader, desk.scene.writer, desk.scene.admin):
        assert get(desk, setting_path(desk), actor=actor) == answer
    admin = str(desk.scene.admin.id)
    assert audit(desk) == [(admin, {"before_count": 0, "count": 4})]
    assert len(frames(published)) == 1
    # unchanged: nothing written, no audit row, no frame
    assert put(desk, SETTING, counted=False) == answer
    assert len(audit(desk)) == 1
    assert len(frames(published)) == 1
    # a new order is a change; the old row is kept (E-66)
    reordered = put(desk, list(reversed(SETTING)), counted=False)
    assert reordered["repos"] == list(reversed(SETTING))
    assert audit(desk)[-1] == (admin, {"before_count": 4, "count": 4})
    assert desk.fleet.rows("SELECT count(*) FROM hub.row_history WHERE table_name = 'core_pull_overview'") == [(1,)]
    assert len(frames(published)) == 2
    # the counts follow the setting with the next pass of the job, which tells the browsers again
    assert get(desk, counts_path(desk))["counted_at"] is None
    count(desk)
    found = get(desk, counts_path(desk))
    assert [row["repo"] for row in found["repos"]] == list(reversed(SETTING))
    assert found["counted_at"] == format_time(desk.hub.clock())
    assert len(frames(published)) == 3
    # the empty list is a setting too
    assert put(desk, [])["repos"] == []
    assert plain(get(desk, counts_path(desk))) == {"repos": [], "total": None, "uncounted": 0}


def test_only_an_admin_writes_and_a_stranger_reads_nothing(desk: Desk) -> None:
    put(desk, ["example-org/app"], status=403, actor=desk.scene.writer)
    put(desk, ["example-org/app"], status=403, actor=desk.scene.reader)
    response = desk.scene.stranger.browser.put(setting_path(desk), json={"repos": []}, extensions=NOT_CONTRACT)
    assert response.status_code in (403, 404)
    for path in (setting_path(desk), counts_path(desk)):
        assert desk.scene.stranger.browser.get(path).status_code == 404
    assert desk.fleet.rows("SELECT count(*) FROM hub.core_pull_overview") == [(0,)]


def test_a_malformed_or_repeated_entry_and_a_long_list_are_refused(desk: Desk) -> None:
    refused = put(desk, ["example-org/app", "no slash", "Example-Org/APP", "a/b/c"], status=400)
    assert refused == {"error": "params_invalid", "detail": {"pointers": ["/repos/1", "/repos/2", "/repos/3"]}}
    # more than 50 entries break the request's shape (`max_length` of the model), as 03-api.md says (Review 1 of #1516)
    assert put(desk, [f"example-org/r{index}" for index in range(51)], status=400)["error"] == "request_invalid"
    assert put(desk, "example-org/app", status=400)["error"] == "request_invalid"
    response = desk.scene.admin.browser.put(setting_path(desk), json={"repos": [], "more": 1}, extensions=NOT_CONTRACT)
    assert response.status_code == 400
    assert desk.fleet.rows("SELECT count(*) FROM hub.core_pull_overview") == [(0,)]
    with pytest.raises(Exception, match="params_invalid"):
        overview.check([f"example-org/r{index}" for index in range(overview.MAX_REPOS + 1)])


def test_the_counts_are_githubs_open_pull_requests_in_the_settings_order_and_a_dash_where_no_read_holds_them(
    desk: Desk, seed: Seed
) -> None:
    app = seed.repo("example-org/app")
    seed.pull(app, 1)
    seed.pull(app, 2, draft=True, **{"class": "draft"})
    seed.pull(app, 3, author="another", base="main", counted=False)
    seed.pull(app, 4, head="develop", base="staging", counted=False, release=True, **{"class": "release"})
    seed.pull(app, 5, state="merged", merged_by="someone", merged_at=seed.now, closed_at=seed.now)
    seed.pull(app, 6, state="closed", closed_at=seed.now)
    ignored = seed.pull(app, 7)
    seed.insert(
        "core_pull_ignore",
        {
            "id": seed.id(),
            "org_id": seed.org,
            "user_id": str(desk.scene.reader.id),
            "core_pull_id": ignored,
            "created_at": seed.now,
        },
    )
    done = seed.now  # a completed reconciliation (`reconciled_at`, ADR-1490)
    seed.repo("example-org/docs", read_at=seed.now, reconciled_at=done)  # read, no open pull request: a real zero
    seed.repo("example-org/never")  # listed, never read
    failed = seed.repo("example-org/failed", read_at=seed.now, read_error="not_installed", reconciled_at=done)
    seed.pull(failed, 1)
    # a failed reconciliation records `read_failure` and keeps `read_error` null and the old `read_at` (Review 2 of
    # #1516): its stored count is no current one
    unread = seed.repo(
        "example-org/unread", read_at=seed.now, read_failure="unavailable", read_failure_at=seed.now, reconciled_at=done
    )
    seed.pull(unread, 1)
    # the first page after a read error it never got past (a private repository read `forbidden` until the reader
    # could read its issues): facts written and `read_error` cleared, but its open pull requests still wait to be
    # written - the one written so far is no count yet
    recovering = seed.repo("example-org/recovering", read_at=seed.now, private=True)
    seed.pull(recovering, 1)
    stale = seed.repo(
        "example-org/stale", read_at=seed.now - timedelta(seconds=overview.STALE_SECONDS + 1), reconciled_at=done
    )
    seed.pull(stale, 1)
    fresh = seed.repo(
        "example-org/fresh", read_at=seed.now - timedelta(seconds=overview.STALE_SECONDS), reconciled_at=done
    )
    seed.pull(fresh, 1)
    gone = seed.repo("example-org/gone", read_at=seed.now, unlisted_at=seed.now, reconciled_at=done)
    seed.pull(gone, 1)
    elsewhere = seed.repo("example-org/elsewhere", org=seed.id(), read_at=seed.now, reconciled_at=done)
    seed.pull(elsewhere, 1)
    desk.fleet.rows(
        "UPDATE hub.core_repo SET read_at = %s, reconciled_at = %s WHERE id = %s RETURNING id", seed.now, done, app
    )
    put(
        desk,
        [
            "example-org/docs",
            "Example-Org/App",
            "example-org/never",
            "example-org/failed",
            "example-org/unread",
            "example-org/recovering",
            "example-org/stale",
            "example-org/fresh",
            "example-org/gone",
            "example-org/elsewhere",
            "example-org/unknown",
        ],
    )
    found = get(desk, counts_path(desk))
    assert plain(found) == {
        "repos": [
            {"repo": "example-org/docs", "open": 0},
            # drafts, another author, another base, a release pull request and an ignored one: GitHub's open ones
            {"repo": "Example-Org/App", "open": 5},
            {"repo": "example-org/never", "open": None},
            {"repo": "example-org/failed", "open": None},
            {"repo": "example-org/unread", "open": None},
            {"repo": "example-org/recovering", "open": None},
            {"repo": "example-org/stale", "open": None},
            {"repo": "example-org/fresh", "open": 1},
            {"repo": "example-org/gone", "open": None},
            # another organization's row of that name is no row of this one (isolation)
            {"repo": "example-org/elsewhere", "open": None},
            {"repo": "example-org/unknown", "open": None},
        ],
        # the summary of the page (owner decision of 2026-12-18): the sum of the counts the hub holds and how many it
        # does not hold
        "total": 6,
        "uncounted": 8,
    }
    # the split of the total by kind, state, next actor and task, checked by the pass just now
    assert found["counted_at"] == format_time(desk.hub.clock())
    assert {kind: (split["open"], split["no_task"]) for kind, split in found["figures"].items()} == {
        "all": (6, 6),
        "feature": (5, 5),
        "release": (1, 1),
    }
    whole = found["figures"]["all"]
    states = {state: value for state, value in whole["states"].items() if value}
    assert states == {"draft": 1, "review_missing": 4, "waiting": 1}  # no review is due for the release
    assert {actor: value for actor, value in whole["next"].items() if value} == {"author": 5, "release": 1}
    # the reconciliation completes: the count of exactly its written pull requests, no longer a dash
    seed.pull(recovering, 2)
    desk.fleet.rows("UPDATE hub.core_repo SET reconciled_at = %s WHERE id = %s RETURNING id", done, recovering)
    count(desk)
    after = get(desk, counts_path(desk))
    assert {"repo": "example-org/recovering", "open": 2} in after["repos"]
    assert (after["total"], after["uncounted"]) == (8, 7)
    # every member reads the same counts; the ignore list of a person changes nothing
    assert get(desk, counts_path(desk), actor=desk.scene.writer) == get(desk, counts_path(desk))


def test_the_core_organizations_setting_reaches_the_readers_list_within_a_pass(
    desk: Desk, core_org: None, published: publish.MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 V51: the save writes no list; the answer says `list_pending` until a pass of `pulls.sync_overview`
    writes it, and a repository the save removes is out of effect at its commit (`github_access.IN_EFFECT`)."""
    del core_org
    hub = desk.hub.app.state.hub
    told: list[UUID] = []
    with monkeypatch.context() as patched:
        patched.setattr(pulls_frames, "tell_org", lambda _connection, org: told.append(org))
        sync.sync_repos(hub)  # the file's repositories, as at the hub's start
    assert told == [UUID(str(desk.scene.org))]  # their branches are listed now: the frame goes out with that commit
    published.clear()
    assert put(desk, ["example-org/extra", "DFXswiss/agent"], counted=False)["list_pending"] is True
    assert get(desk, setting_path(desk))["list_pending"] is True
    assert sync.sync_overview(hub) is not None
    assert get(desk, setting_path(desk))["list_pending"] is False
    rows = desk.fleet.rows(
        "SELECT full_name, coordinated, unlisted_at IS NULL FROM hub.core_repo WHERE org_id = %s"
        " AND full_name IN ('example-org/extra', 'dfxswiss/agent') ORDER BY full_name",
        desk.scene.org,
    )
    # a core repository of the file stays coordinated; the additional one is read only for the overview
    assert rows == [("dfxswiss/agent", True, True), ("example-org/extra", False, True)]
    assert desk.fleet.rows(
        "SELECT count(*) FROM hub.core_branch b JOIN hub.core_repo r ON r.id = b.repo_id"
        " WHERE r.full_name = 'example-org/extra'"
    ) == [(0,)]
    assert len(frames(published)) == 1
    # the repositories page of ADR-1137 stays the core repositories' (the existing view is unchanged)
    summary = get(desk, f"/v1/orgs/{desk.scene.org}/pulls/summary")
    shown = [repo["repo"] for repo in summary["repos"]]
    assert "dfxswiss/agent" in shown
    assert "example-org/extra" not in shown
    # dropped from the setting: out of the authorized list at the save's commit, unlisted by the pass, never deleted
    assert put(desk, ["DFXswiss/agent"])["list_pending"] is True
    authorized = desk.fleet.rows(github_access.AUTHORIZED, desk.scene.org)
    assert ("example-org/extra",) not in authorized
    assert ("dfxswiss/agent",) in authorized
    assert sync.sync_overview(hub) is not None
    assert get(desk, setting_path(desk))["list_pending"] is False
    assert desk.fleet.rows(
        "SELECT coordinated, unlisted_at IS NULL FROM hub.core_repo WHERE full_name = 'example-org/extra'"
    ) == [(False, False)]


def test_a_repository_read_only_for_the_overview_stays_out_of_every_existing_view(desk: Desk, seed: Seed) -> None:
    """Review 1 of #1516: a pull request of a repository the hub reads only for the overview (`coordinated` false) is
    no row of the list, of `task=none`, of one pull request, of the change feed or of the ignore list, its title names
    no task (`tasks.responsible_join`, `tasks.none_where`) and it is none of the task's own pull requests
    (`glance.read.pulls_of`); only the counts of the overview take it."""
    task = seed.task(desk.scene.wg, str(desk.scene.writer.id))
    title = f"{task[:8]} - the task's change"
    core = seed.repo("example-org/core", read_at=seed.now, reconciled_at=seed.now)
    extra = seed.repo("example-org/extra", read_at=seed.now, reconciled_at=seed.now, coordinated=False)
    core_one = seed.pull(core, 1, title=title)
    seed.pull(core, 2)
    extra_one = seed.pull(extra, 1, title=title)
    seed.pull(extra, 2)
    # ignore rows of number 1 of both, as one of a repository that moved from `core_repos.json` into the setting keeps
    # (E-66); number 2 of both stays not ignored, so the default feed and list show what the filter leaves out
    for pull_id in (core_one, extra_one):
        seed.insert(
            "core_pull_ignore",
            {
                "id": seed.id(),
                "org_id": seed.org,
                "user_id": str(desk.scene.reader.id),
                "core_pull_id": pull_id,
                "created_at": seed.now,
            },
        )
    for repo, number in ((core, 1), (extra, 1), (core, 2), (extra, 2)):
        seed.insert(
            "core_pull_change",
            {
                "id": seed.id(),
                "org_id": seed.org,
                "repo_id": repo,
                "number": number,
                "at": seed.now,
                "kind": "opened",
                "to_value": "open",
                "cause": "reconcile",
            },
        )
    pulls = f"/v1/orgs/{desk.scene.org}/pulls"

    def listed(**params: str) -> dict[tuple[str, int], Any]:
        response = desk.scene.reader.browser.get(pulls, params=params)
        assert response.status_code == 200, response.text
        return {(item["repo"], item["number"]): item["task"] for item in response.json()["pulls"]}

    found = listed(ignored="1")
    assert set(found) == {("example-org/core", 1)}
    assert (found[("example-org/core", 1)]["id"], found[("example-org/core", 1)]["via"]) == (task, "title")
    assert set(listed()) == {("example-org/core", 2)}
    assert set(listed(task="none")) == {("example-org/core", 2)}
    assert set(listed(repo="example-org/extra")) == set()
    assert desk.scene.reader.browser.get(f"{pulls}/example-org/extra/1").status_code == 404
    # the feed leaves the caller's ignored pull requests out by default and lists them alone with `ignored=1`
    for params, shown in (({}, {("example-org/core", 2)}), ({"ignored": "1"}, {("example-org/core", 1)})):
        feed = desk.scene.reader.browser.get(f"{pulls}/changes", params=params)
        assert feed.status_code == 200, feed.text
        assert {(item["repo"], item["number"]) for item in feed.json()["changes"]} == shown
    ignores = desk.scene.reader.browser.get(f"{pulls}/ignores")
    assert ignores.status_code == 200, ignores.text
    assert [(item["repo"], item["number"]) for item in ignores.json()["ignores"]] == [("example-org/core", 1)]
    refused = desk.scene.reader.browser.post(
        f"{pulls}/ignores", json={"repo": "example-org/extra", "number": 1}, extensions=NOT_CONTRACT
    )
    assert refused.status_code == 404
    with desk.hub.pool.connection() as connection:
        own, total = glance_read.pulls_of(connection, UUID(task), UUID(str(desk.scene.org)))
        # the title match itself, also where a read reaches the row of such a repository directly
        title_task = connection.execute(
            "SELECT t.id FROM hub.core_pull p"
            + tasks.responsible_join(repo="p.repo_id", number="p.number", title="p.title")
            + " WHERE p.repo_id = %(repo)s AND p.number = 1",
            {"org": seed.org, "repo": extra},
        ).fetchone()
        unclaimed = connection.execute(
            "SELECT " + tasks.none_where("p") + " FROM hub.core_pull p WHERE p.repo_id = %(repo)s AND p.number = 1",
            {"org": seed.org, "repo": extra},
        ).fetchone()
    assert [(item["repo"], item["number"]) for item in own] == [("example-org/core", 1)]
    assert total == 1
    assert title_task == (None,)
    assert unclaimed == (True,)
    put(desk, ["example-org/extra", "example-org/core"])
    assert plain(get(desk, counts_path(desk))) == {
        "repos": [{"repo": "example-org/extra", "open": 2}, {"repo": "example-org/core", "open": 2}],
        "total": 4,
        "uncounted": 0,
    }


@pytest.mark.parametrize(("count", "stored"), [(0, None), (3, 3), (overview.MAX_REPOS + 5, overview.MAX_REPOS)])
def test_the_volume_seed_writes_the_setting_within_its_bound(desk: Desk, count: int, stored: int | None) -> None:
    """`Seeder.pull_overview` of `scripts/hub_test_volume.py` (Review 1 of #1587): a shrunken data set of 0 writes no
    row, and more than the setting holds is held to `MAX_REPOS`; the page then answers every repository."""
    volume: Any = script("hub_test_volume")
    seeder = volume.Seeder(Director(desk.hub.pool))
    founder = SimpleNamespace(id=str(desk.scene.admin.id))
    seeder.pull_overview(SimpleNamespace(id=str(desk.scene.org)), founder, count)
    rows = desk.fleet.rows("SELECT cardinality(repos) FROM hub.core_pull_overview WHERE org_id = %s", desk.scene.org)
    assert rows == ([] if stored is None else [(stored,)])
    nextstore.run_job(desk.hub.app.state.hub)  # the seed writes past the route, so the job stores the setting's state
    answer = get(desk, counts_path(desk))
    assert (len(answer["repos"]), answer["total"], answer["uncounted"]) == (stored or 0, None, stored or 0)
    if stored:
        assert answer["repos"][0]["repo"] == "DFXswiss/agent"


def test_the_volume_seed_keeps_the_read_of_its_core_repository_current(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`Seeder.read_core` and `Seeder.serve_round` of `scripts/hub_test_volume.py` (Review 2 of #1828): the core
    repository of `core_pulls` is read when seeded, a read older than `overview.STALE_SECONDS` (a cached data set)
    lists no row, and `read_core` makes the page list its open pull requests again, newest first; without an
    organization it writes nothing. `serve_round` reads in its first round, then only once `READ_CORE_SECONDS`
    passed."""
    volume: Any = script("hub_test_volume")
    monkeypatch.setattr(volume, "now", desk.hub.clock)
    seeder = volume.Seeder(Director(desk.hub.pool))
    org = SimpleNamespace(id=str(desk.scene.org))
    # 3 and 6 merged: 1, 2, 4 and 5 open, and the two open release pull requests 7 and 8, opened after them
    seeder.core_pulls(org, "abcdef03-0000-7000-8000-000000000003", 6)
    seeder.pull_overview(org, SimpleNamespace(id=str(desk.scene.admin.id)), 1)
    count(desk)
    page = open_list(desk, repo="DFXswiss/agent")
    assert (page["open"], [row["number"] for row in page["pulls"]]) == (6, [8, 7, 5, 4, 2, 1])
    # stored as the hub stores a release pull request (`agent_hub.pulls.derive`): class `release`, never counted, so
    # the repositories page of ADR-1137 counts the four feature pull requests open and the two release ones apart
    summary = get(desk, f"/v1/orgs/{desk.scene.org}/pulls/summary")
    counts = next(repo["counts"] for repo in summary["repos"] if repo["repo"] == "dfxswiss/agent")
    assert (counts["open"], counts["release"]) == (4, 2)
    rows = desk.fleet.rows(
        # opened after the newest feature pull request (6), in the order of their numbers, as on GitHub
        "SELECT number, class, counted, release FROM hub.core_pull WHERE org_id = %s"
        " AND created_at > (SELECT max(created_at) FROM hub.core_pull WHERE org_id = %s AND NOT release)"
        " ORDER BY created_at",
        desk.scene.org,
        desk.scene.org,
    )
    assert rows == [(7, "release", False, True), (8, "release", False, True)]
    stale = timedelta(seconds=overview.STALE_SECONDS + 60)
    with desk.hub.pool.connection() as connection:
        connection.execute("UPDATE hub.core_repo SET read_at = read_at - %s WHERE org_id = %s", (stale, org.id))
    seeder.read_core()  # no organization yet: writes nothing
    count(desk)
    page = open_list(desk, repo="DFXswiss/agent")
    assert (page["open"], page["pulls"]) == (None, [])
    seeder.org = org
    seeder.read_core()
    count(desk)
    page = open_list(desk, repo="DFXswiss/agent")
    assert (page["open"], [row["number"] for row in page["pulls"]]) == (6, [8, 7, 5, 4, 2, 1])
    # its past counts as read, so the chart over time has its line without a reader of GitHub (ADR-1516 section 17)
    assert course.run_job(desk.hub.app.state.hub) == 1
    chart = get(desk, f"/v1/orgs/{desk.scene.org}/pulls/open-history?days=1&form=3")
    assert (chart["state"], chart["points"][-1]["open"]) == ("ready", 6)

    calls: list[str] = []
    clock = [5.0]  # a process that starts within a minute of the boot still reads in its first round
    monkeypatch.setattr(volume, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(seeder, "read_core", lambda: calls.append("read"))
    monkeypatch.setattr(seeder, "serve_community", lambda: calls.append("serve"))
    read = seeder.serve_round(None)
    clock[0] = 5.0 + volume.READ_CORE_SECONDS - 1
    read = seeder.serve_round(read)
    clock[0] = 5.0 + volume.READ_CORE_SECONDS
    assert seeder.serve_round(read) == 5.0 + volume.READ_CORE_SECONDS
    assert calls == ["read", "serve", "serve", "read", "serve"]


def open_list(desk: Desk, status: int = 200, actor: Any = None, **params: str) -> Json:
    extensions = NOT_CONTRACT if status != 200 else {}
    response = (actor or desk.scene.reader).browser.get(
        f"/v1/orgs/{desk.scene.org}/pulls/open-list", params=formed(params), extensions=extensions
    )
    assert response.status_code == status, response.text
    return dict(response.json())


def test_the_open_list_of_a_repository_holds_exactly_the_pull_requests_its_count_counts(desk: Desk, seed: Seed) -> None:
    """The owner's decision of 2026-12-19: the page of a selected repository lists exactly what its count counts -
    drafts, another author and base, a release pull request, an ignored one and a repository read only for the
    overview -, newest number first, in bounded pages, with GitHub's facts only."""
    app = seed.repo("example-org/app", read_at=seed.now, reconciled_at=seed.now, coordinated=False)
    seed.pull(app, 1)
    seed.pull(app, 2, draft=True, **{"class": "draft"})
    seed.pull(app, 3, author="another", base="main", counted=False)
    seed.pull(app, 4, head="develop", base="staging", counted=False, release=True, **{"class": "release"})
    seed.pull(app, 5, state="merged", merged_by="someone", merged_at=seed.now, closed_at=seed.now)
    seed.pull(app, 6, state="closed", closed_at=seed.now)
    ignored = seed.pull(app, 7)
    seed.insert(
        "core_pull_ignore",
        {
            "id": seed.id(),
            "org_id": seed.org,
            "user_id": str(desk.scene.reader.id),
            "core_pull_id": ignored,
            "created_at": seed.now,
        },
    )
    seed.repo("example-org/never")
    # read, but no reconciliation completed yet (ADR-1490): no count, so no row either
    halfway = seed.repo("example-org/halfway", read_at=seed.now)
    seed.pull(halfway, 1)
    put(desk, ["Example-Org/App", "example-org/never", "example-org/halfway"])
    counted = {row["repo"]: row["open"] for row in get(desk, counts_path(desk))["repos"]}
    answer = open_list(desk, repo="example-org/APP")
    assert answer["repo"] == "Example-Org/App"
    assert answer["open"] == counted["Example-Org/App"] == 5
    assert [item["number"] for item in answer["pulls"]] == [7, 4, 3, 2, 1]
    assert (answer["more"], answer["next"]) == (False, None)
    by_number = {item["number"]: item for item in answer["pulls"]}
    assert set(by_number[7]) == {
        "number",
        "title",
        "author",
        "draft",
        "base",
        "release",
        "created_at",
        "updated_at",
        "ignored",
    }
    assert (by_number[7]["ignored"], by_number[4]["release"], by_number[2]["draft"]) == (True, True, True)
    assert by_number[3]["author"] == "another"
    # the ignore list is the caller's: another member sees the same rows, none of them ignored
    other = open_list(desk, actor=desk.scene.writer, repo="example-org/app")
    assert [item["number"] for item in other["pulls"]] == [7, 4, 3, 2, 1]
    assert not any(item["ignored"] for item in other["pulls"])
    # no current read: no count and no row, never a row that looks current
    checked = format_time(desk.hub.clock())
    assert answer["counted_at"] == checked
    for name in ("example-org/never", "example-org/halfway"):
        assert open_list(desk, repo=name) == {
            "repo": name,
            "open": None,
            "pulls": [],
            "more": False,
            "next": None,
            "counted_at": checked,
        }
    # a repository the setting does not name, malformed values, a stranger
    open_list(desk, status=404, repo="example-org/elsewhere")
    open_list(desk, status=400, repo="no slash")
    open_list(desk, status=400)
    open_list(desk, status=400, repo="example-org/app", after="0")
    open_list(desk, status=400, repo="example-org/app", after=str(2**31))
    response = desk.scene.stranger.browser.get(
        f"/v1/orgs/{desk.scene.org}/pulls/open-list", params={"repo": "example-org/app"}, extensions=NOT_CONTRACT
    )
    assert response.status_code == 404


def test_the_open_list_pages_by_number_and_reads_no_other_organization(desk: Desk, seed: Seed) -> None:
    app = seed.repo("example-org/app", read_at=seed.now, reconciled_at=seed.now)
    for number in range(1, overview.OPEN_LIST_MAX + 6):
        seed.pull(app, number)
    elsewhere = seed.repo("example-org/app", org=seed.id(), read_at=seed.now, reconciled_at=seed.now)
    seed.pull(elsewhere, 999)
    put(desk, ["example-org/app"])
    first = open_list(desk, repo="example-org/app")
    assert first["open"] == overview.OPEN_LIST_MAX + 5
    assert len(first["pulls"]) == overview.OPEN_LIST_MAX
    assert first["pulls"][0]["number"] == overview.OPEN_LIST_MAX + 5
    assert (first["more"], first["next"]) == (True, 6)
    second = open_list(desk, repo="example-org/app", after=str(first["next"]))
    assert [item["number"] for item in second["pulls"]] == [5, 4, 3, 2, 1]
    assert (second["more"], second["next"]) == (False, None)
    # every page names the same count; the other organization's row of that name is no row of this one
    assert second["open"] == first["open"]
    assert 999 not in [item["number"] for item in first["pulls"] + second["pulls"]]


def test_another_organizations_setting_lists_nothing_for_the_reader(desk: Desk, seed: Seed) -> None:
    # the hub's core organization is another one (or none): the setting is stored, the reader's list stays as it is
    state = desk.hub.app.state
    original = state.hub
    state.hub = replace(original, config=replace(original.config, core_repos_org=seed.id()))
    try:
        put(desk, ["example-org/extra"])
    finally:
        state.hub = original
    put(desk, ["example-org/extra", "example-org/more"])
    assert desk.fleet.rows("SELECT count(*) FROM hub.core_repo") == [(0,)]
    answer = get(desk, counts_path(desk))
    assert answer["repos"] == [
        {"repo": "example-org/extra", "open": None},
        {"repo": "example-org/more", "open": None},
    ]
    # no count at all: the total is no false zero
    assert (answer["total"], answer["uncounted"]) == (None, 2)


def test_a_short_answer_names_the_first_repositories_and_the_figures_of_the_whole_setting(
    desk: Desk, seed: Seed
) -> None:
    """The preview of the page (contracts/changes/LISTS-OPEN-PULLS.md): `limit` repositories in the setting's order and
    `repos_total` beside the sum and the uncounted ones of every repository; without `limit` the answer of before."""

    def short(status: int = 200, **params: str) -> Json:
        extensions = NOT_CONTRACT if status != 200 else {}
        response = desk.scene.reader.browser.get(counts_path(desk), params=formed(params), extensions=extensions)
        assert response.status_code == status, response.text
        return dict(response.json())

    assert plain(short(limit="10")) == {"repos": [], "repos_total": 0, "total": None, "uncounted": 0}
    for index, name in enumerate(("app", "docs", "lib"), start=1):
        repo = seed.repo(f"example-org/{name}", read_at=seed.now, reconciled_at=seed.now)
        for number in range(1, index + 1):
            seed.pull(repo, number)
    put(desk, ["example-org/lib", "example-org/never", "example-org/app", "example-org/docs"])
    assert plain(short(limit="2")) == {
        "repos": [{"repo": "example-org/lib", "open": 3}, {"repo": "example-org/never", "open": None}],
        "repos_total": 4,
        "total": 6,
        "uncounted": 1,
    }
    whole = short()
    assert "repos_total" not in whole
    assert short(limit="50") == {**whole, "repos_total": 4}
    # with a person every count, also the sum over the repositories the answer leaves out, is that person's
    person = short(limit="1", wg=desk.scene.wg, person=str(desk.scene.writer.id))
    assert plain(person) == {
        "repos": [{"repo": "example-org/lib", "open": 0}],
        "repos_total": 4,
        "total": 0,
        "uncounted": 1,
    }
    refused = {"error": "request_invalid", "detail": {"pointers": ["/limit"]}}
    for value in ("", "0", "51", "-1", "01", "x", "1" * 4301):
        assert short(status=400, limit=value) == refused, value[:60]


def test_the_hub_names_exactly_the_repositories_without_a_current_count(desk: Desk, seed: Seed) -> None:
    """`show=uncounted` (contracts/changes/PULLS-UNCOUNTED-REPOS.md, a review finding of #4408): `repos` holds only the
    repositories without a current count, as many as `uncounted`, selected by the mark the pass stored with each
    entry; every other field is that of the whole setting."""

    def only(status: int = 200, **params: str) -> Json:
        extensions = NOT_CONTRACT if status != 200 else {}
        query = formed({"show": "uncounted", **params})
        response = desk.scene.reader.browser.get(counts_path(desk), params=query, extensions=extensions)
        assert response.status_code == status, response.text
        return dict(response.json())

    def names(answer: Json) -> list[str]:
        assert all(row["open"] is None for row in answer["repos"])
        return [row["repo"] for row in answer["repos"]]

    # no setting: none, and that is a statement (`uncounted_named`), unlike the empty list of a row without marks below
    assert plain(only()) == {"repos": [], "total": None, "uncounted": 0, "uncounted_named": True}
    assert "uncounted_named" not in get(desk, counts_path(desk))
    for index, name in enumerate(("app", "lib"), start=1):
        repo = seed.repo(f"example-org/{name}", read_at=seed.now, reconciled_at=seed.now)
        for number in range(1, index + 1):
            seed.pull(repo, number)
    setting = ["example-org/lib", "example-org/never", "example-org/app", "example-org/late"]
    # before the first pass no repository of the setting is counted: the save stored each as one of them
    put(desk, setting, counted=False)
    first = only()
    assert (names(first), first["uncounted"], first["uncounted_named"]) == (setting, 4, True)
    count(desk)
    whole = get(desk, counts_path(desk))
    assert (whole["total"], whole["uncounted"]) == (3, 2)
    found = only()
    assert names(found) == ["example-org/never", "example-org/late"]
    assert len(found["repos"]) == found["uncounted"]
    assert found == {**whole, "repos": found["repos"], "uncounted_named": True}
    # with `limit` the first of them, and the number of all repositories
    short = only(limit="1")
    assert (names(short), short["repos_total"], short["uncounted"]) == (["example-org/never"], 4, 2)
    # a person changes the figures, never which repositories have no current count
    person = only(wg=desk.scene.wg, person=str(desk.scene.writer.id))
    assert (names(person), person["total"], person["uncounted"]) == (names(found), 0, 2)
    # a repository that gets its count is none of them from that pass on
    late = seed.repo("example-org/late", read_at=seed.now, reconciled_at=seed.now)
    seed.pull(late, 1)
    count(desk)
    after = only()
    assert (names(after), after["total"], after["uncounted"]) == (["example-org/never"], 4, 1)
    # a row a hub from before stored marks no entry, and an old hub can store one again during a deployment: the
    # answer says that the row names none (`uncounted_named` false), so its empty list beside `uncounted` 1 is no
    # statement that no repository is without a count (Review 2 of #5076); the next pass stores the marks
    seed.run(
        "UPDATE hub.core_pull_counted SET repos = (SELECT jsonb_agg(e - 'uncounted' ORDER BY n)"
        " FROM jsonb_array_elements(repos) WITH ORDINALITY AS t(e, n))",
        {},
    )
    old = only()
    assert (names(old), old["uncounted"], old["uncounted_named"]) == ([], 1, False)
    assert "uncounted_named" not in get(desk, counts_path(desk))
    count(desk)
    new = only()
    assert (names(new), new["uncounted"], new["uncounted_named"]) == (["example-org/never"], 1, True)
    # a real empty result: every repository of the setting has its count, and the answer says that it names them
    never = seed.repo("example-org/never", read_at=seed.now, reconciled_at=seed.now)
    seed.pull(never, 1)
    count(desk)
    none = only()
    assert (names(none), none["uncounted"], none["uncounted_named"]) == ([], 0, True)
    refused = {"error": "request_invalid", "detail": {"pointers": ["/show"]}}
    for value in ("", "all", "counted", "true"):
        assert only(status=400, show=value) == refused, value


def people_world(desk: Desk, seed: Seed) -> dict[str, str]:
    """Two people's pull requests in two repositories of the setting (`test_..._responsible_person_...`): links, a
    title, a task's person, a closed creating task beside an open working one and a workgroup the reader cannot read."""
    writer, admin = str(desk.scene.writer.id), str(desk.scene.admin.id)
    hidden = seed.id()
    seed.run(
        "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%(id)s, %(org)s, false, 0)",
        {"id": hidden, "org": seed.org},
    )
    # the admin reads it (ADR-058: an admin's inherited read of every other workgroup), the reader does not
    seed.run(
        "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq, inherited)"
        " VALUES (%(wg)s, %(user)s, 'read', 0, true)",
        {"wg": hidden, "user": admin},
    )
    mine = seed.task(desk.scene.wg, writer)
    theirs = seed.task(desk.scene.wg, admin)
    handed = seed.task(desk.scene.wg, admin)
    desk.fleet.rows("UPDATE hub.task SET assignee_id = %s WHERE id = %s RETURNING id", writer, handed)
    secret = seed.task(hidden, writer)
    app = seed.repo("example-org/app", read_at=seed.now, reconciled_at=seed.now)
    lib = seed.repo("example-org/lib", read_at=seed.now, reconciled_at=seed.now)

    def link(repo: str, number: int, task: str, role: str = "created") -> None:
        seed.insert(
            "core_pull_task",
            {
                "id": seed.id(),
                "org_id": seed.org,
                "repo_id": repo,
                "number": number,
                "task_id": task,
                "operation_id": seed.id(),
                "role": role,
                "source": "operation",
                "at": seed.now,
            },
        )

    def created(repo: str, number: int, task: str, **values: Any) -> None:
        seed.pull(repo, number, **values)
        link(repo, number, task)

    created(app, 1, mine)
    created(app, 2, theirs)
    created(app, 3, secret)
    seed.pull(app, 4)
    # a task of its own prefix (the tasks above share theirs, being made in the same millisecond): the title names it
    titled = "abcdef01-0000-7000-8000-000000000001"
    seed.run(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " VALUES (%(id)s, %(org)s, %(wg)s, %(owner)s, 'working', %(now)s, %(now)s, %(now)s)",
        {"id": titled, "org": seed.org, "wg": desk.scene.wg, "owner": writer, "now": seed.now},
    )
    seed.pull(app, 5, title=f"{titled[:8]} - by its title only")
    created(lib, 1, mine, draft=True, **{"class": "draft"})
    created(lib, 2, handed)
    # the writer created it in a task now closed, the admin's open task pushed to it: the open working task is
    # responsible (the rule `working` before `created_closed`), so it is the admin's
    done = seed.task(desk.scene.wg, writer, state="closed", session=None)
    created(lib, 3, done)
    link(lib, 3, theirs, "pushed")
    put(desk, ["example-org/app", "example-org/lib"])
    return {
        "writer": writer,
        "admin": admin,
        "mine": mine,
        "theirs": theirs,
        "titled": titled,
        "app": app,
        "lib": lib,
        "hidden": hidden,
    }


def test_the_counts_filter_by_a_workgroup_and_the_responsible_person_in_it(desk: Desk, seed: Seed) -> None:
    """The owner's decision of 2026-12-19 (ADR-1516 sections 6 and 13): two people, two repositories, two workgroups and
    the unfiltered view. A pull request counts for the workgroup of its responsible task and for the person of that task
    in it (the task's person, else its owner) - by its task link or by its title's task prefix. A workgroup the caller
    does not read is not found, and every count without the filter stays GitHub's."""
    w = people_world(desk, seed)
    writer, admin, wg = w["writer"], w["admin"], str(desk.scene.wg)
    path = counts_path(desk)

    def counted(actor: Any = None, **params: str) -> tuple[dict[str, Any], Any, Any]:
        response = (actor or desk.scene.reader).browser.get(path, params=formed(params))
        assert response.status_code == 200, response.text
        answer = response.json()
        return {row["repo"]: row["open"] for row in answer["repos"]}, answer["total"], answer["uncounted"]

    # unfiltered: every open pull request, as before
    assert counted() == ({"example-org/app": 5, "example-org/lib": 3}, 8, 0)
    # the workgroup: every pull request of its tasks, not the one of the hidden workgroup and not the one without a task
    assert counted(wg=wg) == ({"example-org/app": 3, "example-org/lib": 3}, 6, 0)
    # the writer: by link, by title and by a task's person, not by the task of another workgroup
    assert counted(wg=wg, person=writer) == ({"example-org/app": 2, "example-org/lib": 2}, 4, 0)
    assert counted(wg=wg, person=admin) == ({"example-org/app": 1, "example-org/lib": 1}, 2, 0)
    # someone without a task: a real zero
    stranger = str(desk.scene.stranger.id)
    assert counted(wg=wg, person=stranger) == ({"example-org/app": 0, "example-org/lib": 0}, 0, 0)
    # the grouped rule names the same task as the rule of one pull request (`tasks.responsible`)
    with desk.hub.pool.connection() as connection:
        named = tasks.responsible(
            connection, UUID(seed.org), [(UUID(w["lib"]), 3), (UUID(w["lib"]), 1), (UUID(w["app"]), 5)]
        )
    assert {(str(repo), number): found and found["task_id"] for (repo, number), found in named.items()} == {
        (w["lib"], 3): w["theirs"],
        (w["lib"], 1): w["mine"],
        (w["app"], 5): w["titled"],
    }
    # the admin reads the hidden workgroup: its figures are its own, never added to those of the other one
    hidden = {"wg": w["hidden"], "person": writer}
    assert counted(desk.scene.admin, **hidden) == ({"example-org/app": 1, "example-org/lib": 0}, 1, 0)
    assert counted(desk.scene.admin, wg=wg, person=writer)[1] == 4
    # for the reader that workgroup is not found, as one that does not exist, on every read that takes it
    repo = {"repo": "example-org/app"}
    routes: dict[str, Json] = {"open-counts": {}, "open-list": repo, "open-all": {}, "open-history": {}}
    for route, extra in routes.items():
        for unknown in (w["hidden"], seed.id()):
            for more in ({}, {"person": writer}):
                refused = desk.scene.reader.browser.get(
                    f"/v1/orgs/{desk.scene.org}/pulls/{route}",
                    params={"wg": unknown, **more, **extra, "form": every.FORM_WG},
                    extensions=NOT_CONTRACT,
                )
                assert (refused.status_code, refused.json()["error"]) == (404, "not_found"), route
        malformed = desk.scene.reader.browser.get(
            f"/v1/orgs/{desk.scene.org}/pulls/{route}",
            params={"wg": "x", **extra, "form": every.FORM_WG},
            extensions=NOT_CONTRACT,
        )
        assert malformed.json() == {"error": "request_invalid", "detail": {"pointers": ["/wg"]}}, route


def test_a_person_without_a_workgroup_is_that_person_in_the_default_workgroup(desk: Desk, seed: Seed) -> None:
    """No figure depends on the caller's set of workgroups (ADR-1516 section 13): `person` alone names the scope of the
    organization's default workgroup, and it is not found for a caller who does not read it."""
    w = people_world(desk, seed)
    [(default,)] = desk.fleet.rows("SELECT id::text FROM hub.wg WHERE org_id = %s AND is_default", seed.org)
    assert default != str(desk.scene.wg)
    link = {"id": seed.id(), "org_id": seed.org, "repo_id": w["app"], "number": 4, "operation_id": seed.id()}
    task = seed.task(default, w["writer"])
    seed.insert("core_pull_task", {**link, "task_id": task, "role": "created", "source": "operation", "at": seed.now})
    count(desk)
    alone = get(desk, f"{counts_path(desk)}?person={w['writer']}&form=2", actor=desk.scene.admin)
    assert alone["total"] == 1
    named = f"?wg={default}&person={w['writer']}&form=2"
    assert alone == get(desk, counts_path(desk) + named, actor=desk.scene.admin)
    # every member reads the default workgroup until that access is withdrawn
    member = get(desk, f"{counts_path(desk)}?person={w['writer']}&form=2")
    assert (alone["unreadable"], alone["pending"]) == ([], [])  # the names are the admin's alone (ADR-3765)
    assert member == {**alone, "unreadable": None, "pending": None}
    seed.run(
        "UPDATE hub.wg_access SET revoked_seq = granted_seq + 1 WHERE wg_id = %(wg)s AND user_id = %(user)s",
        {"wg": default, "user": desk.scene.reader.id},
    )
    query = formed({"person": w["writer"]})
    refused = desk.scene.reader.browser.get(counts_path(desk), params=query, extensions=NOT_CONTRACT)
    assert refused.status_code == 404


def test_a_page_from_before_gets_no_other_figures_of_a_person(desk: Desk, seed: Seed) -> None:
    """That page means the person's pull requests of every workgroup the caller reads. Red before: without `form` it
    got those of the default workgroup under the same filter (Review 1 of #4386)."""
    w = people_world(desk, seed)
    base, repo = f"/v1/orgs/{desk.scene.org}/pulls/", {"repo": "example-org/app"}

    def asked(route: str, **params: str) -> tuple[int, Any]:
        params |= repo if route == "open-list" else {}
        response = desk.scene.reader.browser.get(base + route, params=params, extensions=NOT_CONTRACT)
        return response.status_code, response.json().get("error")

    for route in ("open-counts", "open-list", "open-all", "open-history"):
        for person in (w["writer"], *(["mine"] if route == "open-history" else [])):
            for scope in ({}, {"wg": str(desk.scene.wg)}):
                assert asked(route, person=person, **scope) == (409, "client_outdated"), (route, person)
                assert asked(route, person=person, form=every.FORM_WG, **scope) == (200, None), (route, person)
                # the course over time counts a person over every workgroup and takes none (ADR-1516 section 17)
                present = (400, "request_invalid") if route == "open-history" and scope else (200, None)
                assert asked(route, person=person, form=every.FORM, **scope) == present, (route, person)
        assert asked(route) == (200, None), route
        # what is no value of a query is refused as before
        assert asked(route, person="nobody") == (400, "request_invalid"), route
        assert asked(route, form="1") == (400, "request_invalid"), route


def stored_is_the_rule(desk: Desk, seed: Seed) -> dict[tuple[str, int], str | None]:
    """Every pull request of the organization: its stored `responsible_task` equals the rule's task
    (`tasks.responsible`, the read of ADR-1137 section 6 from the rows and the title at this moment); the stored tasks
    by `(repo_id, number)`."""
    with desk.hub.pool.connection() as connection:
        stored = {
            (str(repo), int(number)): None if task is None else str(task)
            for repo, number, task in connection.execute(
                "SELECT repo_id, number, responsible_task FROM hub.core_pull WHERE org_id = %s", (seed.org,)
            ).fetchall()
        }
        rule = tasks.responsible(connection, UUID(seed.org), [(UUID(repo), number) for repo, number in stored])
    assert stored == {
        (str(repo), number): None if found is None else found["task_id"] for (repo, number), found in rule.items()
    }
    return stored


def test_the_stored_responsible_task_is_the_rule_after_every_kind_of_change(desk: Desk, seed: Seed) -> None:
    """ADR-1191 V47, migration `20261222190503_core_pull_responsible_task`: the filter by responsible person reads the
    stored `hub.core_pull.responsible_task`, which the database keeps in the transaction of every write of its inputs.
    It is the rule's task (`tasks.responsible`) for every pull request after each kind of change - pull requests and
    links written, a link of role `created` and a working link, a task closed and opened again, a title changed, a task
    created whose prefix a title names and a second one of the same prefix, a repository no longer and again
    coordinated - and the counts by person follow it."""
    w = people_world(desk, seed)
    writer, admin, app, lib = w["writer"], w["admin"], w["app"], w["lib"]
    counts = counts_path(desk)

    def by_person(person: str) -> dict[str, int]:
        count(desk)
        answer = desk.scene.reader.browser.get(
            counts, params=formed({"wg": str(desk.scene.wg), "person": person})
        ).json()
        return {row["repo"]: row["open"] for row in answer["repos"]}

    def link(repo: str, number: int, task: str, role: str) -> None:
        seed.insert(
            "core_pull_task",
            {
                "id": seed.id(),
                "org_id": seed.org,
                "repo_id": repo,
                "number": number,
                "task_id": task,
                "operation_id": seed.id(),
                "role": role,
                "source": "operation",
                "at": seed.now + timedelta(minutes=5),
            },
        )

    # the world as written: the rule's task everywhere (the title match of app#5 among them)
    stored = stored_is_the_rule(desk, seed)
    assert stored[(app, 5)] == w["titled"]
    assert by_person(writer) == {"example-org/app": 2, "example-org/lib": 2}
    # a working link of the admin's open task on the writer's app#1: `created` while the creating task is open
    link(app, 1, w["theirs"], "pushed")
    assert stored_is_the_rule(desk, seed)[(app, 1)] == w["mine"]
    # the writer's creating task closed: the admin's working task takes app#1 and lib#1 stays the closed creator's
    seed.run(
        "UPDATE hub.task SET state = 'closed', closed_at = %(now)s WHERE id = %(id)s",
        {"id": w["mine"], "now": seed.now},
    )
    assert stored_is_the_rule(desk, seed)[(app, 1)] == w["theirs"]
    assert by_person(writer) == {"example-org/app": 1, "example-org/lib": 2}
    assert by_person(admin) == {"example-org/app": 2, "example-org/lib": 1}
    # opened again: back to the creator
    seed.run("UPDATE hub.task SET state = 'working', closed_at = NULL WHERE id = %(id)s", {"id": w["mine"]})
    assert stored_is_the_rule(desk, seed)[(app, 1)] == w["mine"]
    # a newer `created` link of the admin's task on app#4, which had none
    link(app, 4, w["theirs"], "created")
    assert stored_is_the_rule(desk, seed)[(app, 4)] == w["theirs"]
    # a title that names a prefix no task has yet, then a task of that prefix, then a second one of it
    seed.run("UPDATE hub.core_pull SET title = 'cafe0001 - later' WHERE repo_id = %(r)s AND number = 5", {"r": app})
    assert stored_is_the_rule(desk, seed)[(app, 5)] is None
    first, second = "cafe0001-0000-7000-8000-000000000001", "cafe0001-0000-7000-8000-000000000002"
    for task in (first, second):
        seed.run(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
            " VALUES (%(id)s, %(org)s, %(wg)s, %(owner)s, 'working', %(now)s, %(now)s, %(now)s)",
            {"id": task, "org": seed.org, "wg": desk.scene.wg, "owner": writer, "now": seed.now},
        )
        assert stored_is_the_rule(desk, seed)[(app, 5)] == (first if task == first else None)
    # back to the writer's titled task, and its repository no longer coordinated: no title match, then again one
    seed.run(
        "UPDATE hub.core_pull SET title = %(t)s WHERE repo_id = %(r)s AND number = 5",
        {"r": app, "t": f"{w['titled'][:8]} - by its title only"},
    )
    assert stored_is_the_rule(desk, seed)[(app, 5)] == w["titled"]
    seed.run("UPDATE hub.core_repo SET coordinated = false WHERE id = %(r)s", {"r": app})
    assert stored_is_the_rule(desk, seed)[(app, 5)] is None
    seed.run("UPDATE hub.core_repo SET coordinated = true WHERE id = %(r)s", {"r": app})
    assert stored_is_the_rule(desk, seed)[(app, 5)] == w["titled"]
    assert by_person(writer) == {"example-org/app": 2, "example-org/lib": 2}
    assert lib  # every pull request of both repositories was compared above


def changed_at(desk: Desk, seed: Seed) -> dict[tuple[str, int], datetime]:
    """The `changed_at` of every pull request of the organization by `(repo_id, number)`."""
    with desk.hub.pool.connection() as connection:
        return {
            (str(repo), int(number)): at
            for repo, number, at in connection.execute(
                "SELECT repo_id, number, changed_at FROM hub.core_pull WHERE org_id = %s", (seed.org,)
            ).fetchall()
        }


def read_later(seed: Seed) -> None:
    """Every pull request read an hour later without a change: `read_at` moves and `changed_at` stays (a bump column
    alone moves nothing), so a write that moved `changed_at` to `read_at` would show."""
    seed.run("UPDATE hub.core_pull SET read_at = read_at + interval '1 hour' WHERE org_id = %(org)s", {"org": seed.org})


def test_a_change_of_only_the_stored_responsible_task_moves_no_change_time(desk: Desk, seed: Seed) -> None:
    """ADR-1316 P5, migration `20261222190503_core_pull_responsible_task`: `responsible_task` is derived, so a write
    that changes only it - a link, a task closed, opened again or created, a repository's `coordinated` - leaves
    `changed_at` as it was (`hub.core_pull_changed()`), while a changed title still moves it to the row's `read_at`."""
    w = people_world(desk, seed)
    app = w["app"]

    def link(number: int, role: str) -> None:
        seed.insert(
            "core_pull_task",
            {
                "id": seed.id(),
                "org_id": seed.org,
                "repo_id": app,
                "number": number,
                "task_id": w["theirs"],
                "operation_id": seed.id(),
                "role": role,
                "source": "operation",
                "at": seed.now + timedelta(minutes=5),
            },
        )

    read_later(seed)
    before = changed_at(desk, seed)
    # a working link of the admin's open task on the writer's app#1 (no change of its task), a `created` link on app#4
    link(1, "pushed")
    link(4, "created")
    assert stored_is_the_rule(desk, seed)[(app, 4)] == w["theirs"]
    # the writer's creating task closed (app#1 goes to the admin's working task) and opened again (back to the writer)
    seed.run(
        "UPDATE hub.task SET state = 'closed', closed_at = %(now)s WHERE id = %(id)s",
        {"id": w["mine"], "now": seed.now},
    )
    assert stored_is_the_rule(desk, seed)[(app, 1)] == w["theirs"]
    seed.run("UPDATE hub.task SET state = 'working', closed_at = NULL WHERE id = %(id)s", {"id": w["mine"]})
    assert stored_is_the_rule(desk, seed)[(app, 1)] == w["mine"]
    # the repository no longer and again coordinated: app#5's title match goes and comes back
    seed.run("UPDATE hub.core_repo SET coordinated = false WHERE id = %(r)s", {"r": app})
    assert stored_is_the_rule(desk, seed)[(app, 5)] is None
    seed.run("UPDATE hub.core_repo SET coordinated = true WHERE id = %(r)s", {"r": app})
    assert stored_is_the_rule(desk, seed)[(app, 5)] == w["titled"]
    assert changed_at(desk, seed) == before
    # a changed title moves its row's change time to its `read_at`; then a task of the new prefix moves nothing
    seed.run("UPDATE hub.core_pull SET title = 'cafe0002 - later' WHERE repo_id = %(r)s AND number = 5", {"r": app})
    assert stored_is_the_rule(desk, seed)[(app, 5)] is None
    with desk.hub.pool.connection() as connection:
        row = connection.execute(
            "SELECT read_at FROM hub.core_pull WHERE repo_id = %s AND number = 5", (app,)
        ).fetchone()
    assert row is not None
    titled = changed_at(desk, seed)
    assert titled == {**before, (app, 5): row[0]} != before
    seed.run(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " VALUES ('cafe0002-0000-7000-8000-000000000001', %(org)s, %(wg)s, %(owner)s, 'working', %(now)s, %(now)s,"
        " %(now)s)",
        {"org": seed.org, "wg": desk.scene.wg, "owner": w["writer"], "now": seed.now},
    )
    assert stored_is_the_rule(desk, seed)[(app, 5)] == "cafe0002-0000-7000-8000-000000000001"
    assert changed_at(desk, seed) == titled


def test_the_back_fill_of_the_stored_responsible_task_moves_no_change_time(desk: Desk, seed: Seed) -> None:
    """The migration's back-fill sets every pull request's task without moving its `changed_at` (ADR-1316 P5): the
    statement of the migration run again on rows without a stored task."""
    w = people_world(desk, seed)
    source = (
        Path(agent_hub.__file__).parent / "db" / "migrations" / "20261222190503_core_pull_responsible_task.sql"
    ).read_text(encoding="utf-8")
    back_fill = source.split("-- the back-fill:", 1)[1].split("\n", 1)[1].split(";\n", 1)[0]
    assert back_fill.startswith("UPDATE hub.core_pull p SET responsible_task")
    read_later(seed)
    before = changed_at(desk, seed)
    seed.run("UPDATE hub.core_pull SET responsible_task = NULL WHERE org_id = %(org)s", {"org": seed.org})
    seed.run(back_fill, {})
    assert stored_is_the_rule(desk, seed)[(w["app"], 5)] == w["titled"]
    assert changed_at(desk, seed) == before


def test_the_stored_rule_is_the_rule_of_the_code(desk: Desk) -> None:
    """The migration's functions carry the rule by rows of `tasks.RESPONSIBLE_BY_ROWS` word for word (the function of
    one pull request and the grouped pass of a task's close or reopen)."""
    with desk.hub.pool.connection() as connection:
        bodies = dict(
            connection.execute(
                "SELECT proname, prosrc FROM pg_proc WHERE pronamespace = 'hub'::regnamespace"
                " AND proname IN ('core_pull_responsible_now', 'core_pull_claimed')"
            ).fetchall()
        )
    assert tasks.RESPONSIBLE_BY_ROWS in bodies["core_pull_responsible_now"]
    assert tasks.RESPONSIBLE_BY_ROWS in bodies["core_pull_claimed"]


def test_the_list_of_a_repository_filters_by_the_responsible_person(desk: Desk, seed: Seed) -> None:
    """The list of a repository applies the filter of the counts to its count and its rows (ADR-1516 section 6)."""
    w = people_world(desk, seed)
    writer, admin, path, wg = w["writer"], w["admin"], counts_path(desk), str(desk.scene.wg)
    listed = open_list(desk, repo="example-org/app", wg=wg, person=writer)
    assert (listed["open"], [item["number"] for item in listed["pulls"]]) == (2, [5, 1])
    assert [item["number"] for item in open_list(desk, repo="example-org/app")["pulls"]] == [5, 4, 3, 2, 1]
    group = open_list(desk, repo="example-org/app", wg=wg)
    assert (group["open"], [item["number"] for item in group["pulls"]]) == (3, [5, 2, 1])
    assert [item["number"] for item in open_list(desk, repo="example-org/lib", wg=wg, person=admin)["pulls"]] == [3]
    # a malformed person is refused with its pointer
    refused = desk.scene.reader.browser.get(path, params={"person": "nobody"}, extensions=NOT_CONTRACT)
    assert refused.status_code == 400
    assert refused.json()["detail"] == {"pointers": ["/person"]}
    open_list(desk, status=400, repo="example-org/app", person="nobody")


@pytest.fixture
def saved(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple[str, float]]]:
    """The wakes of `coordinator.saved_settings` (no job loop runs in a test), with nothing noted before the test."""
    woken: list[tuple[str, float]] = []

    def wake(name: str, after: float = 0.0) -> bool:
        woken.append((name, after))
        return False

    monkeypatch.setattr(nextstore, "wake", wake)
    nextstore.SAVED.take()
    yield woken
    nextstore.SAVED.take()


WAKE = (nextstore.SAVED_JOB, 0.0)
PAUSED = (nextstore.SAVED_JOB, nextstore.PAUSE_SECONDS)


def test_a_save_shows_the_new_setting_with_its_counts_by_its_own_event(
    desk: Desk, seed: Seed, published: publish.MemoryPublisher, saved: list[tuple[str, float]]
) -> None:
    """CONTRIBUTING E-105: the stored row of the figures is read as it is (`shown.counted`), so without the job the save
    wakes the page read the old setting and its old counts until the next pass of `coordinator.next_steps` (5 s and
    more). The save wakes `coordinator.saved_settings` after its commit, which settles the organization from the stored
    state alone and sends a second frame `pulls`: each repository keeps what the stored row says of it, and one with a
    pull request no pass worked out keeps the count it had, until a pass worked it out. No memory of the process takes
    part (Review 2 of #4932): before any pass of this process - a hub that just started, or one whose passes another
    hub runs - the job settles at once, with nothing counted that no pass counted."""
    app = seed.repo("example-org/app", read_at=seed.now, reconciled_at=seed.now)
    docs = seed.repo("example-org/docs", read_at=seed.now, reconciled_at=seed.now)
    for repo, numbers in ((app, (1, 2)), (docs, (1,))):
        for number in numbers:
            seed.pull(repo, number)
    put(desk, ["example-org/app"], counted=False)
    assert saved == [WAKE]
    assert nextstore.settle_saved(desk.hub.app.state.hub) == 1  # no pass ran in this process: it settles all the same
    assert nextstore.SAVED.take() == []
    assert plain(get(desk, counts_path(desk)))["repos"] == [
        {"repo": "example-org/app", "open": None},
        {"repo": "example-org/docs", "open": None},
    ]
    count(desk)  # the first pass: every open pull request worked out and counted
    assert nextstore.settle_saved(desk.hub.app.state.hub) == 0  # nothing noted
    before = len(frames(published))
    put(desk, ["example-org/docs", "example-org/app"], counted=False)
    assert len(frames(published)) == before + 1
    assert saved[-1] == WAKE
    # the save's frame alone: the stored row still holds the old setting, the other repository after it (ADR-4518)
    assert plain(get(desk, counts_path(desk)))["repos"] == [
        {"repo": "example-org/app", "open": 2},
        {"repo": "example-org/docs", "open": 1},
    ]
    assert nextstore.settle_saved(desk.hub.app.state.hub) == 1
    assert len(frames(published)) == before + 2
    found = get(desk, counts_path(desk))
    assert plain(found) == {
        "repos": [{"repo": "example-org/docs", "open": 1}, {"repo": "example-org/app", "open": 2}],
        "total": 3,
        "uncounted": 0,
    }
    assert found["counted_at"] == format_time(desk.hub.clock())
    assert nextstore.settle_saved(desk.hub.app.state.hub) == 0  # nothing noted any more
    # a pull request opened since the last pass was not worked out: that repository keeps its count by the save
    seed.pull(docs, 2)
    put(desk, ["example-org/app", "example-org/docs"], counted=False)
    assert nextstore.settle_saved(desk.hub.app.state.hub) == 1
    found = get(desk, counts_path(desk))
    assert plain(found)["repos"] == [{"repo": "example-org/app", "open": 2}, {"repo": "example-org/docs", "open": 1}]
    # the pass works it out and counts it
    count(desk)
    assert plain(get(desk, counts_path(desk)))["repos"] == [
        {"repo": "example-org/app", "open": 2},
        {"repo": "example-org/docs", "open": 2},
    ]


def test_a_save_counts_no_repository_of_a_pull_request_the_last_pass_could_not_work_out(
    desk: Desk, seed: Seed, saved: list[tuple[str, float]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4932: a pass that cannot work a pull request out keeps its last row, whose facts are still the
    present ones. Its repository keeps the count it had for `shown.STALE_SECONDS` after the last pass that counted it
    whole, and the save's settlement must not take that row for a worked out one: a repository whose kept count ran out
    gets none from it, no `worked_at` moves and `counted_at` stays, as the pass left them (`shown.settle` with nothing
    worked out)."""
    del saved
    app = seed.repo("example-org/app", read_at=seed.now, reconciled_at=seed.now)
    docs = seed.repo("example-org/docs", read_at=seed.now, reconciled_at=seed.now)
    seed.pull(app, 1)
    failing = seed.pull(docs, 1)
    put(desk, ["example-org/app"])  # the pass stores a row of every open pull request
    # the last pass that counted docs whole lies longer back than the kept count holds
    seed.run(
        "UPDATE hub.core_pull_counted SET repos = (SELECT jsonb_agg(CASE WHEN e->>'id' = %(docs)s"
        " THEN jsonb_set(e, '{worked_at}', to_jsonb('2000-01-01T00:00:00+00:00'::text)) ELSE e END ORDER BY n)"
        " FROM jsonb_array_elements(repos) WITH ORDINALITY AS t(e, n)) WHERE org_id = %(org)s",
        {"docs": docs, "org": seed.org},
    )
    seed.run(  # and so does the note of that pass for a settlement after a save (`shown.PROVEN`)
        "UPDATE hub.core_repo_worked SET worked_at = '2000-01-01T00:00:00+00:00' WHERE repo_id = %(docs)s",
        {"docs": docs},
    )
    keep = nextstore.keep

    def refusing(connection: Any, pulls: Any, now: Any, *, records: bool) -> Any:
        if UUID(failing) in pulls:
            raise ValueError("cannot work it out")
        return keep(connection, pulls, now, records=records)

    monkeypatch.setattr(nextstore, "keep", refusing)
    count(desk)  # docs#1 fails alone and keeps its row of the present facts
    checked = get(desk, counts_path(desk))["counted_at"]
    assert desk.fleet.rows("SELECT count(*) FROM hub.core_pull_shown WHERE pull_id = %s", failing) == [(1,)]
    assert {"repo": "example-org/docs", "open": None} in plain(get(desk, counts_path(desk)))["repos"]
    put(desk, ["example-org/docs", "example-org/app"], counted=False)
    assert nextstore.settle_saved(desk.hub.app.state.hub) == 1
    found = get(desk, counts_path(desk))
    assert plain(found) == {
        "repos": [{"repo": "example-org/docs", "open": None}, {"repo": "example-org/app", "open": 1}],
        "total": 1,
        "uncounted": 1,
    }
    assert found["counted_at"] == checked
    [(worked_at,)] = desk.fleet.rows(
        "SELECT e->>'worked_at' FROM hub.core_pull_counted, jsonb_array_elements(repos) e"
        " WHERE org_id = %s AND e->>'id' = %s",
        seed.org,
        docs,
    )
    assert worked_at == "2000-01-01T00:00:00+00:00"
    # the pass works it out again and counts it
    monkeypatch.setattr(nextstore, "keep", keep)
    count(desk)
    assert plain(get(desk, counts_path(desk)))["repos"][0] == {"repo": "example-org/docs", "open": 1}


SHOWN_AGAINST_FACTS = (
    "SELECT s.changed_at IS NOT DISTINCT FROM coalesce(p.changed_at, p.read_at)"
    " FROM hub.core_pull_shown s JOIN hub.core_pull p ON p.id = s.pull_id WHERE s.pull_id = %s"
)
WORKED_AT = (
    "SELECT e->>'worked_at' FROM hub.core_pull_counted, jsonb_array_elements(repos) e"
    " WHERE org_id = %s AND e->>'id' = %s"
)


def test_a_save_works_out_no_pull_request_that_changed_after_the_last_pass(
    desk: Desk, seed: Seed, saved: list[tuple[str, float]]
) -> None:
    """Review 1 of #4932 (to-do 01a2d010): the facts of a pull request the last pass worked out changed afterwards. The
    settlement after a save works nothing out: the stored row keeps the facts of that pass, the repository keeps its
    count and its `worked_at`, and `counted_at` stays; only the next pass stores the new facts."""
    del saved
    app = seed.repo("example-org/app", read_at=seed.now, reconciled_at=seed.now)
    pull = seed.pull(app, 1)
    put(desk, ["example-org/app"])  # the pass works it out and counts it
    at = seed.now - timedelta(seconds=60)  # within the time a kept count holds (`shown.STALE_SECONDS`)
    earlier = at.isoformat()
    seed.run(
        "UPDATE hub.core_pull_counted SET counted_at = %(at)s, repos = (SELECT jsonb_agg(jsonb_set(e, '{worked_at}',"
        " to_jsonb(%(text)s::text)) ORDER BY n) FROM jsonb_array_elements(repos) WITH ORDINALITY AS t(e, n))"
        " WHERE org_id = %(org)s",
        {"at": at, "text": earlier, "org": seed.org},
    )
    seed.run(
        "UPDATE hub.core_pull SET title = 'changed', read_at = %(at)s WHERE id = %(id)s",  # moves its `changed_at`
        {"at": seed.now + timedelta(seconds=1), "id": pull},
    )
    assert desk.fleet.rows(SHOWN_AGAINST_FACTS, pull) == [(False,)]
    put(desk, ["example-org/app", "example-org/docs"], counted=False)
    assert nextstore.settle_saved(desk.hub.app.state.hub) == 1
    found = get(desk, counts_path(desk))
    assert plain(found)["repos"][0] == {"repo": "example-org/app", "open": 1}
    assert found["counted_at"] == format_time(at)
    assert desk.fleet.rows(WORKED_AT, seed.org, app) == [(earlier,)]
    assert desk.fleet.rows(SHOWN_AGAINST_FACTS, pull) == [(False,)]  # the row of the facts of the pass
    count(desk)
    assert desk.fleet.rows(SHOWN_AGAINST_FACTS, pull) == [(True,)]
    assert desk.fleet.rows(WORKED_AT, seed.org, app) != [(earlier,)]


def test_a_first_save_counts_what_a_pass_of_any_hub_worked_out(
    desk: Desk, seed: Seed, saved: list[tuple[str, float]]
) -> None:
    """Review 1 of #5163: at the first save of a setting the organization's row holds no count, and no pass settled the
    organization before, since it had no page. Each pass notes the core repositories of which it worked out every open
    pull request (`hub.core_repo_worked`, on any hub), so the settlement after the save counts each of them whose open
    pull requests all still have a row of their present facts (`shown.PROVEN`), with that pass's time as `worked_at`;
    one with a pull request that changed since waits for the next pass. `counted_at` stays null: no pass checked the
    figures of this setting yet."""
    del saved
    app = seed.repo("example-org/app", read_at=seed.now, reconciled_at=seed.now)
    docs = seed.repo("example-org/docs", read_at=seed.now, reconciled_at=seed.now)
    seed.pull(app, 1)
    seed.pull(app, 2)
    changed = seed.pull(docs, 1)
    count(desk)  # a pass before any setting: it works out every open pull request, and the organization has no row
    assert desk.fleet.rows("SELECT count(*) FROM hub.core_pull_counted WHERE org_id = %s", seed.org) == [(0,)]
    noted = desk.fleet.rows("SELECT repo_id::text, worked_at FROM hub.core_repo_worked WHERE org_id = %s", seed.org)
    assert sorted(repo for repo, _at in noted) == sorted([app, docs])
    worked_at = dict(noted)[app]
    seed.run(
        "UPDATE hub.core_pull SET title = 'changed', read_at = %(at)s WHERE id = %(id)s",  # moves its `changed_at`
        {"at": seed.now + timedelta(seconds=1), "id": changed},
    )
    put(desk, ["example-org/app", "example-org/docs"], counted=False)
    assert nextstore.settle_saved(desk.hub.app.state.hub) == 1
    found = get(desk, counts_path(desk))
    assert plain(found) == {
        "repos": [{"repo": "example-org/app", "open": 2}, {"repo": "example-org/docs", "open": None}],
        "total": 2,
        "uncounted": 1,
    }
    assert found["counted_at"] is None
    assert desk.fleet.rows(WORKED_AT, seed.org, app) == [(worked_at.isoformat(),)]
    count(desk)  # the next pass works the changed one out and counts all
    assert plain(get(desk, counts_path(desk)))["repos"] == [
        {"repo": "example-org/app", "open": 2},
        {"repo": "example-org/docs", "open": 1},
    ]


COUNTED_ROWS = "SELECT count(*) FILTER (WHERE counted) FROM hub.core_pull_shown WHERE org_id = %s"


def test_a_first_save_flips_no_row_the_passes_kept_counted_and_tells_every_count_in_one_frame(
    desk: Desk,
    seed: Seed,
    published: publish.MemoryPublisher,
    saved: list[tuple[str, float]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review 2 and Review 1 of #5545: a pass keeps the flag `counted` of the rows of an organization without a page as
    the first save would set it (`shown.precount`): counted, of a repository it worked out completely, with no entry,
    no figure and no known count, so the page shows nothing before the save. The one settlement after the first save
    then flips no row and counts every figure from the rows, so the page gets every count with one frame; a row whose
    repository the note no longer proves is left out there as before. The pages of the next pass keep the flag of each
    row they store again (`shown.store`), so a save during a pass, before its end keeps the flags, finds them counted
    as well (Review 1 of #5545: pass, pass, save)."""
    app = seed.repo("example-org/app", read_at=seed.now, reconciled_at=seed.now)
    docs = seed.repo("example-org/docs", read_at=seed.now, reconciled_at=seed.now)
    seed.pull(app, 1)
    seed.pull(app, 2)
    changed = seed.pull(docs, 1)
    count(desk)  # a pass before any setting
    assert desk.fleet.rows(COUNTED_ROWS, seed.org) == [(3,)]
    assert desk.fleet.rows("SELECT count(*) FROM hub.core_pull_counted WHERE org_id = %s", seed.org) == [(0,)]
    assert plain(get(desk, counts_path(desk))) == {"repos": [], "total": None, "uncounted": 0}
    seed.run(  # its facts change, so the next pass stores its row again
        "UPDATE hub.core_pull SET title = 'changed', read_at = %(at)s WHERE id = %(id)s",
        {"at": seed.now + timedelta(seconds=1), "id": changed},
    )
    ended: list[UUID] = []
    precounted = nextstore._precounted
    monkeypatch.setattr(nextstore, "_precounted", lambda context, org, *rest: ended.append(org))
    count(desk)  # the pages of the second pass, the save comes before its end
    assert ended == [UUID(str(desk.scene.org))]
    assert desk.fleet.rows(SHOWN_AGAINST_FACTS, changed) == [(True,)]  # stored again
    assert desk.fleet.rows(COUNTED_ROWS, seed.org) == [(3,)]  # with its flag
    monkeypatch.setattr(nextstore, "_precounted", precounted)
    flips: list[bool] = []
    flip = pulls_shown._flip

    def flipping(connection: Any, statement: Any, asked: Any) -> bool:
        flips.append(flip(connection, statement, asked))
        return flips[-1]

    monkeypatch.setattr(pulls_shown, "_flip", flipping)
    hub = desk.hub.app.state.hub
    put(desk, ["example-org/app", "example-org/docs"], counted=False)
    before = len(frames(published))
    assert nextstore.settle_saved(hub) == 1
    assert (len(frames(published)), nextstore.SAVED.take(), saved[-1]) == (before + 1, [], WAKE)
    assert flips
    assert not any(flips)  # no row written before the frame
    assert plain(get(desk, counts_path(desk))) == {
        "repos": [{"repo": "example-org/app", "open": 2}, {"repo": "example-org/docs", "open": 1}],
        "total": 3,
        "uncounted": 0,
    }
    count(desk)  # the next pass with the page keeps every count
    assert plain(get(desk, counts_path(desk)))["total"] == 3


def test_a_first_save_counts_no_row_of_a_repository_the_note_does_not_prove_though_a_pass_flagged_it(
    desk: Desk, seed: Seed, saved: list[tuple[str, float]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5545 at 4bb34f7: the flag of a row of an organization without a known count only prepares the
    first save (`shown.store` and `shown.precount` by `shown.LIKELY`), so a pass that could not work out a pull request
    leaves its row counted; nothing shows it meanwhile. The first save flips and counts rows only as the passes' note
    proves them (`shown.PROVEN`): the row of facts older than its pull request's leaves the counted ones there."""
    del saved
    app = seed.repo("example-org/app", read_at=seed.now, reconciled_at=seed.now)
    docs = seed.repo("example-org/docs", read_at=seed.now, reconciled_at=seed.now)
    seed.pull(app, 1)
    failing = seed.pull(docs, 1)
    count(desk)  # both worked out: both counted
    assert sorted(desk.fleet.rows(SHOWN_ROWS, seed.org)) == sorted([(app, True), (docs, True)])
    keep = nextstore.keep

    def refusing(connection: Any, pulls: Any, now: Any, *, records: bool) -> Any:
        if UUID(failing) in pulls:
            raise ValueError("cannot work it out")
        return keep(connection, pulls, now, records=records)

    seed.run(  # its facts change, and no row of the present ones follows
        "UPDATE hub.core_pull SET title = 'changed', read_at = %(at)s WHERE id = %(id)s",
        {"at": seed.now + timedelta(seconds=1), "id": failing},
    )
    monkeypatch.setattr(nextstore, "keep", refusing)
    count(desk)  # docs#1 fails alone and keeps its row and its flag
    assert sorted(desk.fleet.rows(SHOWN_ROWS, seed.org)) == sorted([(app, True), (docs, True)])
    assert plain(get(desk, counts_path(desk))) == {"repos": [], "total": None, "uncounted": 0}
    put(desk, ["example-org/app", "example-org/docs"], counted=False)
    assert nextstore.settle_saved(desk.hub.app.state.hub) == 1
    assert sorted(desk.fleet.rows(SHOWN_ROWS, seed.org)) == sorted([(app, True), (docs, False)])
    assert plain(get(desk, counts_path(desk))) == {
        "repos": [{"repo": "example-org/app", "open": 1}, {"repo": "example-org/docs", "open": None}],
        "total": 1,
        "uncounted": 1,
    }


SHOWN_ROWS = "SELECT repo_id::text, counted FROM hub.core_pull_shown WHERE org_id = %s"


def pageless(desk: Desk, seed: Seed) -> tuple[str, str, list[UUID], list[Any]]:
    """Two coordinated repositories of an organization without a page, app with three open pull requests and docs with
    one, after a pass: every row counted and noted. Their IDs, the open pull requests and the rows of
    `nextstore.OPEN`."""
    app = seed.repo("example-org/app", read_at=seed.now, reconciled_at=seed.now)
    docs = seed.repo("example-org/docs", read_at=seed.now, reconciled_at=seed.now)
    for number in (1, 2, 3):
        seed.pull(app, number)
    seed.pull(docs, 1)
    count(desk)
    with desk.hub.app.state.hub.pool.connection() as connection:
        rows = [row for row in connection.execute(nextstore.OPEN).fetchall() if str(row[1]) == str(desk.scene.org)]
    return app, docs, [row[0] for row in rows], rows


def test_the_steps_of_a_pass_end_after_one_sweep_while_another_writer_flips_the_rows_back(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5545: the steps of `shown.precount` move a cursor forward only, so they end after one sweep of the
    rows whatever another writer does between two of them - here one that takes every row out of the counted ones after
    each step, as a pass that worked out other repositories would - and never start from the first row again."""
    _app, _docs, pulls, rows = pageless(desk, seed)
    hub, org = desk.hub.app.state.hub, UUID(str(desk.scene.org))
    seed.run("UPDATE hub.core_pull_shown SET counted = false WHERE org_id = %(org)s", {"org": seed.org})
    monkeypatch.setattr(pulls_shown, "WRITE", 1)
    steps = 0
    precount = pulls_shown.precount

    def fighting(connection: Any, org_id: UUID, prepared: Any, at: Any) -> Any:
        nonlocal steps
        steps += 1
        assert steps <= 2 * (len(pulls) + 1), steps  # one sweep each way, never a new start
        found = precount(connection, org_id, prepared, at)
        connection.execute("UPDATE hub.core_pull_shown SET counted = false WHERE org_id = %s", (org_id,))
        return found

    monkeypatch.setattr(pulls_shown, "precount", fighting)
    nextstore._precounted(hub, org, pulls, rows, hub.clock() + timedelta(seconds=1))
    assert steps <= 2 * (len(pulls) + 1)


def test_one_hub_at_a_time_prepares_the_rows_of_an_organization_without_a_page(desk: Desk, seed: Seed) -> None:
    """Review 2 of #5545: while another hub prepares the rows of an organization without a page (`shown.preparing`),
    a pass leaves them and its note to that one, so the steps of two passes with different repositories worked out
    never come between each other."""
    app, docs, pulls, rows = pageless(desk, seed)
    hub, org = desk.hub.app.state.hub, UUID(str(desk.scene.org))
    seed.run("UPDATE hub.core_pull_shown SET counted = false WHERE org_id = %(org)s", {"org": seed.org})
    noted_before = desk.fleet.rows("SELECT repo_id::text, worked_at FROM hub.core_repo_worked ORDER BY 1")
    with hub.pool.connection() as other, pulls_shown.preparing(other, org):
        nextstore._precounted(hub, org, pulls, rows, hub.clock() + timedelta(seconds=1))
    assert sorted(desk.fleet.rows(SHOWN_ROWS, seed.org)) == sorted([(app, False)] * 3 + [(docs, False)])
    assert desk.fleet.rows("SELECT repo_id::text, worked_at FROM hub.core_repo_worked ORDER BY 1") == noted_before
    nextstore._precounted(hub, org, pulls, rows, hub.clock() + timedelta(seconds=1))  # free again
    assert sorted(desk.fleet.rows(SHOWN_ROWS, seed.org)) == sorted([(app, True)] * 3 + [(docs, True)])


def test_a_late_pass_leaves_the_rows_a_newer_pass_noted_and_notes_with_its_last_step(desk: Desk, seed: Seed) -> None:
    """Review 2 of #5545: a pass whose listing is older than a note of another pass (`shown.NEWER`) leaves the rows of
    that repository as the newer one prepared them, though it worked out less; and a pass notes its repositories in the
    transaction of its last step, so a first save never finds a note of a pass before its rows."""
    app, docs, pulls, rows = pageless(desk, seed)
    hub, org = desk.hub.app.state.hub, UUID(str(desk.scene.org))
    late = hub.clock() - timedelta(seconds=30)  # listed before the note of the pass above
    worked = [pull for pull, _org, repo, _number in rows if str(repo) == app]  # docs not worked out by it
    nextstore._precounted(hub, org, worked, rows, late)
    assert sorted(desk.fleet.rows(SHOWN_ROWS, seed.org)) == sorted([(app, True)] * 3 + [(docs, True)])
    seed.run("UPDATE hub.core_pull_shown SET counted = false WHERE org_id = %(org)s", {"org": seed.org})
    calls: list[str] = []
    precount, worked_out = pulls_shown.precount, pulls_shown.worked_out

    def stepping(connection: Any, org_id: UUID, prepared: Any, at: Any) -> Any:
        calls.append("step")
        return precount(connection, org_id, prepared, at)

    def noting(connection: Any, *args: Any) -> int:
        calls.append("note")
        flagged = connection.execute(COUNTED_ROWS, (org_id_of(desk),)).fetchall()
        assert flagged == [(4,)]  # the note's own transaction already holds every prepared row
        return worked_out(connection, *args)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(pulls_shown, "precount", stepping)
        patch.setattr(pulls_shown, "worked_out", noting)
        nextstore._precounted(hub, org, pulls, rows, hub.clock() + timedelta(seconds=2))
    assert calls[-1] == "note"
    assert calls[-2] == "step"
    assert len(desk.fleet.rows(NOTED, seed.org)) == 2


def unnoted(desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch) -> tuple[list[UUID], list[Any]]:
    """`pageless` as before the first sweep: no earlier note - the first sweep after a deployment, or the
    organization's first pass - and no row counted, with steps of one row each. The open pull requests and the rows of
    `nextstore.OPEN`."""
    _app, _docs, pulls, rows = pageless(desk, seed)
    seed.run(
        "UPDATE hub.core_repo_worked SET worked_at = '2000-01-01T00:00:00+00:00' WHERE org_id = %(org)s",
        {"org": seed.org},
    )
    seed.run("UPDATE hub.core_pull_shown SET counted = false WHERE org_id = %(org)s", {"org": seed.org})
    monkeypatch.setattr(pulls_shown, "WRITE", 1)
    return pulls, rows


@pytest.mark.parametrize("settlement_first", [True, False], ids=["settlement first", "preparation first"])
def test_a_first_save_during_the_first_sweep_is_settled_with_the_note_by_its_last_step(
    desk: Desk,
    seed: Seed,
    published: publish.MemoryPublisher,
    saved: list[tuple[str, float]],
    monkeypatch: pytest.MonkeyPatch,
    *,
    settlement_first: bool,
) -> None:
    """Review 2 of #5545 at 6c2198b: the first save of an organization without a page comes after the first step of
    the first sweep, before any note of a pass proves its rows. With the settlement the save woke first, it changes
    nothing while the pass prepares the rows (`shown.settle` is `Contended`): it flips no prepared row back and is noted
    again. With the next step of the preparation first, that step does not take the save for the end of the sweep: the
    steps go on. In both orders the last step notes the repositories with every row prepared and settles the
    organization in the same transaction, flipping no row, and its frame brings every count; the job's next run then
    changes nothing."""
    pulls, rows = unnoted(desk, seed, monkeypatch)
    hub, org = desk.hub.app.state.hub, org_id_of(desk)
    flips: list[bool] = []
    flip, written, worked_out = pulls_shown._flip, nextstore._written, pulls_shown.worked_out

    def flipping(connection: Any, statement: Any, asked: Any) -> bool:
        flips.append(flip(connection, statement, asked))
        return flips[-1]

    events: list[str] = []
    told: list[int] = []

    def writing(context: Any, orgs: Any, work: Any, **kwargs: Any) -> Any:
        found = written(context, orgs, work, **kwargs)
        if not events and desk.fleet.rows(COUNTED_ROWS, seed.org) == [(1,)]:  # after the first step that flipped one
            events.append("save")
            put(desk, ["example-org/app", "example-org/docs"], counted=False)
            told.append(len(frames(published)))
            if settlement_first:
                saved.clear()
                assert nextstore.settle_saved(hub) == 0
                assert (nextstore.SAVED.take(), saved) == ([org], [PAUSED])  # noted again, no lock of the figures
                assert desk.fleet.rows(COUNTED_ROWS, seed.org) == [(1,)]  # no prepared row flipped back
                assert len(frames(published)) == told[-1]
        return found

    def noting(connection: Any, *args: Any) -> int:
        events.append("note")
        assert connection.execute(COUNTED_ROWS, (org,)).fetchall() == [(len(pulls),)]  # every row prepared
        return worked_out(connection, *args)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(pulls_shown, "_flip", flipping)
        patch.setattr(nextstore, "_written", writing)
        patch.setattr(pulls_shown, "worked_out", noting)
        nextstore._precounted(hub, org, pulls, rows, hub.clock() + timedelta(seconds=1))
    assert events == ["save", "note"]
    assert flips
    assert not any(flips)  # the settlement of the last step flips no row
    assert len(frames(published)) == told[0] + 1  # the last step's frame, with every count
    assert plain(get(desk, counts_path(desk))) == {
        "repos": [{"repo": "example-org/app", "open": 3}, {"repo": "example-org/docs", "open": 1}],
        "total": 4,
        "uncounted": 0,
    }
    nextstore.SAVED.put([org])  # the job's next run, woken by the save or after its pause
    flips.clear()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(pulls_shown, "_flip", flipping)
        assert nextstore.settle_saved(hub) == 0
    assert not any(flips)
    assert nextstore.SAVED.take() == []


JOB_LOOP = "saved settings"
"""The name of the thread that runs `coordinator.saved_settings` back to back in the test below."""


def held_by_the_job_in_a_sweep(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Patch `shown.preparing` and `shown.held` so that every lock of the figures the thread `JOB_LOOP` asks for while
    a preparation holds the organization is noted; the list of their `wait_ms`."""
    sweeping: list[bool] = []
    taken: list[int] = []
    preparing, held = pulls_shown.preparing, pulls_shown.held

    @contextmanager
    def marked(connection: Any, org_id: UUID) -> Iterator[None]:
        with preparing(connection, org_id):
            sweeping.append(True)
            try:
                yield
            finally:
                sweeping.clear()

    @contextmanager
    def watched(connection: Any, orgs: Any, *, wait_ms: int = 0) -> Iterator[None]:
        if sweeping and threading.current_thread().name == JOB_LOOP:
            taken.append(wait_ms)
        with held(connection, orgs, wait_ms=wait_ms):
            yield

    monkeypatch.setattr(pulls_shown, "preparing", marked)
    monkeypatch.setattr(pulls_shown, "held", watched)
    return taken


def test_the_saved_settings_job_running_during_the_first_sweep_takes_no_lock_a_step_needs(
    desk: Desk, seed: Seed, saved: list[tuple[str, float]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #5545 at 39a112e: with the job the first save woke running again and again while the pass prepares
    the rows - each run as a wake would start it - no run asks for the lock of the organization's figures, so no step
    of the preparation, which only tries that lock, loses it to a run and ends early. The sweep ends, notes and
    settles, and the page reads every count."""
    del saved
    pulls, rows = unnoted(desk, seed, monkeypatch)
    hub, org = desk.hub.app.state.hub, org_id_of(desk)
    taken = held_by_the_job_in_a_sweep(monkeypatch)
    runs: list[int] = []
    stop = threading.Event()
    written = nextstore._written
    failed: list[BaseException] = []

    def job() -> None:
        try:
            while not stop.is_set():
                nextstore.SAVED.put([org])
                runs.append(nextstore.settle_saved(hub))
                time.sleep(0.002)
        except BaseException as error:  # told to the test below, never lost in the thread
            failed.append(error)

    loop = threading.Thread(target=job, name=JOB_LOOP, daemon=True)

    def writing(context: Any, orgs: Any, work: Any, **kwargs: Any) -> Any:
        found = written(context, orgs, work, **kwargs)
        first = threading.current_thread().name != JOB_LOOP and not loop.is_alive() and not stop.is_set()
        if first and desk.fleet.rows(COUNTED_ROWS, seed.org) == [(1,)]:  # after the first step that flipped one
            put(desk, ["example-org/app", "example-org/docs"], counted=False)
            loop.start()
            time.sleep(0.05)  # several runs of the job before the next step
        return found

    monkeypatch.setattr(nextstore, "_written", writing)
    try:
        nextstore._precounted(hub, org, pulls, rows, hub.clock() + timedelta(seconds=1))
    finally:
        stop.set()
        loop.join(timeout=30)
    assert failed == []
    assert runs  # the job ran during the sweep
    assert taken == []
    fresh = "SELECT count(*) FROM hub.core_repo_worked WHERE org_id = %s AND worked_at > '2001-01-01'"
    assert desk.fleet.rows(fresh, seed.org) == [(2,)]  # noted by its last step
    assert plain(get(desk, counts_path(desk))) == {
        "repos": [{"repo": "example-org/app", "open": 3}, {"repo": "example-org/docs", "open": 1}],
        "total": 4,
        "uncounted": 0,
    }


def test_a_save_during_the_pages_of_a_pass_wakes_the_job_at_the_end_of_the_preparation(
    desk: Desk, seed: Seed, saved: list[tuple[str, float]]
) -> None:
    """Review 1 of #5545 at 39a112e and Review 2 at 4bb34f7: a first save after the pass listed the organization
    without a page and before its preparation began finds no preparation; the preparation still runs, since nothing
    counts yet, its last step notes the repositories and settles the save, and its end wakes the job, whose run then
    changes nothing."""
    _app, _docs, pulls, rows = pageless(desk, seed)
    hub, org = desk.hub.app.state.hub, org_id_of(desk)
    put(desk, ["example-org/app", "example-org/docs"], counted=False)
    nextstore.SAVED.take()  # the save's own run went before the pass's note
    saved.clear()
    nextstore._precounted(hub, org, pulls, rows, hub.clock() + timedelta(seconds=1))
    assert plain(get(desk, counts_path(desk)))["total"] == 4
    assert (nextstore.SAVED.take(), saved) == ([org], [WAKE])
    nextstore.SAVED.put([org])
    assert nextstore.settle_saved(hub) == 0


def test_a_first_save_just_before_the_first_preparation_rewrites_no_row(
    desk: Desk,
    seed: Seed,
    published: publish.MemoryPublisher,
    saved: list[tuple[str, float]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review 2 of #5545 at 4bb34f7: no earlier note and no row counted - the first pass after a deployment - and the
    first save after the pages of that pass, just before its preparation. The pages store each row with the flag the
    first save wants (`shown.store`, `shown.LIKELY`), so the settlement of the save's job, with nothing proven yet,
    turns no row back, the preparation's last step notes and settles with every row already counted, and no settlement
    rewrites the rows before the frame."""
    del saved
    pageless(desk, seed)
    seed.run(
        "UPDATE hub.core_repo_worked SET worked_at = '2000-01-01T00:00:00+00:00' WHERE org_id = %(org)s",
        {"org": seed.org},
    )
    seed.run("UPDATE hub.core_pull_shown SET counted = false WHERE org_id = %(org)s", {"org": seed.org})
    hub = desk.hub.app.state.hub
    flips: list[bool] = []
    flip, precounted = pulls_shown._flip, nextstore._precounted

    def flipping(connection: Any, statement: Any, asked: Any) -> bool:
        flips.append(flip(connection, statement, asked))
        return flips[-1]

    def saving(context: Any, org: UUID, *rest: Any) -> None:
        assert desk.fleet.rows(COUNTED_ROWS, seed.org) == [(4,)]  # the pages wrote every row with its flag
        put(desk, ["example-org/app", "example-org/docs"], counted=False)
        assert nextstore.settle_saved(hub) == 1  # nothing proven yet: no count, and no row turned back
        assert desk.fleet.rows(COUNTED_ROWS, seed.org) == [(4,)]
        before = len(frames(published))
        precounted(context, org, *rest)
        assert len(frames(published)) == before + 1

    monkeypatch.setattr(pulls_shown, "_flip", flipping)
    monkeypatch.setattr(nextstore, "_precounted", saving)
    count(desk)
    assert not any(flips)
    assert plain(get(desk, counts_path(desk))) == {
        "repos": [{"repo": "example-org/app", "open": 3}, {"repo": "example-org/docs", "open": 1}],
        "total": 4,
        "uncounted": 0,
    }


def test_a_fresh_empty_repository_turns_no_provisional_row_at_a_first_save(
    desk: Desk, seed: Seed, saved: list[tuple[str, float]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5545 at a211c2b: a fresh core repository without an open pull request needs no proof and counts at
    once. A first save before the passes' note proves the others must not take that as a known count: it would flip
    every row the pages flagged out, and the settlement with the note flip them in again, the rewrite of every row
    before the counts (CONTRIBUTING E-105). It keeps the organization without a known count, and the last step of the
    preparation settles every repository with its note, flipping no row."""
    del saved
    _app, _docs, pulls, rows = pageless(desk, seed)
    seed.repo("example-org/empty", read_at=seed.now, reconciled_at=seed.now)
    seed.run(
        "UPDATE hub.core_repo_worked SET worked_at = '2000-01-01T00:00:00+00:00' WHERE org_id = %(org)s",
        {"org": seed.org},
    )
    hub, org = desk.hub.app.state.hub, org_id_of(desk)
    flips: list[bool] = []
    flip = pulls_shown._flip

    def flipping(connection: Any, statement: Any, asked: Any) -> bool:
        flips.append(flip(connection, statement, asked))
        return flips[-1]

    monkeypatch.setattr(pulls_shown, "_flip", flipping)
    put(desk, ["example-org/app", "example-org/docs", "example-org/empty"], counted=False)
    assert nextstore.settle_saved(hub) == 1
    known = "SELECT count(*) FROM hub.core_pull_counted WHERE org_id = %s AND known"
    assert (desk.fleet.rows(known, seed.org), desk.fleet.rows(COUNTED_ROWS, seed.org)) == ([(0,)], [(4,)])
    nextstore._precounted(hub, org, pulls, rows, hub.clock() + timedelta(seconds=1))
    assert not any(flips)
    assert plain(get(desk, counts_path(desk))) == {
        "repos": [
            {"repo": "example-org/app", "open": 3},
            {"repo": "example-org/docs", "open": 1},
            {"repo": "example-org/empty", "open": 0},
        ],
        "total": 4,
        "uncounted": 0,
    }


def test_a_first_save_after_the_last_pull_request_of_a_repository_closed_lists_none_of_it(
    desk: Desk, seed: Seed, saved: list[tuple[str, float]]
) -> None:
    """Review 2 of #5545 at 17d86f3: the pages flagged docs#1 and the rows of app; docs#1, the last open one of docs,
    was closed since, and app has a pull request its note did not list. A first save then finds docs without an open
    pull request and app unproven, so the organization has no known count, and docs gets no current count either: its
    `open-list` lists no row, and neither does the flag of the closed pull request, which the settlement does not take
    back before a known count, show it as open. The next pass counts both."""
    del saved
    app, docs, _pulls, _rows = pageless(desk, seed)
    seed.run(
        "UPDATE hub.core_pull SET state = 'closed', closed_at = %(at)s, read_at = %(at)s WHERE repo_id = %(repo)s",
        {"at": seed.now + timedelta(seconds=1), "repo": docs},
    )
    seed.pull(app, 4, counted=False)  # opened since the note, which proves app no longer
    put(desk, ["example-org/app", "example-org/docs"], counted=False)
    assert nextstore.settle_saved(desk.hub.app.state.hub) == 1
    known = "SELECT count(*) FROM hub.core_pull_counted WHERE org_id = %s AND known"
    assert desk.fleet.rows(known, seed.org) == [(0,)]
    listed = open_list(desk, repo="example-org/docs")
    assert (listed["open"], listed["pulls"]) == (None, [])
    assert plain(get(desk, counts_path(desk))) == {
        "repos": [{"repo": "example-org/app", "open": None}, {"repo": "example-org/docs", "open": None}],
        "total": None,
        "uncounted": 2,
    }
    count(desk)
    assert plain(get(desk, counts_path(desk))) == {
        "repos": [{"repo": "example-org/app", "open": 4}, {"repo": "example-org/docs", "open": 0}],
        "total": 4,
        "uncounted": 0,
    }
    assert open_list(desk, repo="example-org/docs")["pulls"] == []


def test_the_steps_stop_once_a_hub_of_the_release_before_settled_between_them(
    desk: Desk, seed: Seed, saved: list[tuple[str, float]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5545 at a211c2b: a hub of the release before knows no preparation and settles between two steps;
    from then on the organization has a known count and its rows follow that settlement. The next step flips no row -
    it would count a row of a repository without a current count while the page shows the figures - and is the last:
    it notes, and settles with the note."""
    del saved
    app, docs, pulls, rows = pageless(desk, seed)
    seed.run("UPDATE hub.core_pull_shown SET counted = false WHERE org_id = %(org)s", {"org": seed.org})
    seed.run(  # only app proven by an earlier pass
        "UPDATE hub.core_repo_worked SET worked_at = '2000-01-01T00:00:00+00:00' WHERE repo_id = %(repo)s",
        {"repo": docs},
    )
    monkeypatch.setattr(pulls_shown, "WRITE", 1)
    hub, org = desk.hub.app.state.hub, org_id_of(desk)
    put(desk, ["example-org/app", "example-org/docs"], counted=False)
    nextstore.SAVED.take()
    docs_counted = "SELECT count(*) FILTER (WHERE counted) FROM hub.core_pull_shown WHERE repo_id = %s"
    precount = pulls_shown.precount
    events: list[str] = []

    def stepping(connection: Any, org_id: UUID, prepared: Any, at: Any) -> Any:
        found = precount(connection, org_id, prepared, at)
        events.append("step")
        if "settled" in events:
            assert found is None  # the last step
            assert connection.execute(docs_counted, (docs,)).fetchall() == [(0,)]  # no row of docs counted
        return found

    written = nextstore._written

    def writing(context: Any, orgs: Any, work: Any, **kwargs: Any) -> Any:
        found = written(context, orgs, work, **kwargs)
        if events == ["step"]:  # after the step out: the hub of the release before, which asks for no preparation
            events.append("settled")
            written(context, orgs, lambda c: pulls_shown.settle(c, org, hub.clock(), worked=(), prepared=True))
            assert desk.fleet.rows(docs_counted, docs) == [(0,)]
            assert desk.fleet.rows(COUNTED_ROWS, seed.org) == [(3,)]  # app's rows, by that settlement
        return found

    monkeypatch.setattr(pulls_shown, "precount", stepping)
    monkeypatch.setattr(nextstore, "_written", writing)
    nextstore._precounted(hub, org, pulls, rows, hub.clock() + timedelta(seconds=1))
    assert events == ["step", "settled", "step"]
    assert sorted(desk.fleet.rows(SHOWN_ROWS, seed.org)) == sorted([(app, True)] * 3 + [(docs, True)])
    assert plain(get(desk, counts_path(desk)))["total"] == 4  # settled with the note of the last step


def test_no_settlement_runs_while_a_hub_prepares_the_rows(
    desk: Desk, seed: Seed, saved: list[tuple[str, float]]
) -> None:
    """Review 2 of #5545 at 6c2198b: while a hub holds the preparation of an organization's rows (`shown.preparing`),
    every settlement of it is `Contended` and changes nothing; that hub's own last step settles (`prepared`). The job
    of the saves notes the organization again and wakes after its pause, without the lock of the figures, so a save the
    last step does not read waits for no timed pass (Review 2 of #5545 at 4bb34f7)."""
    pageless(desk, seed)
    put(desk, ["example-org/app"], counted=False)
    hub, org = desk.hub.app.state.hub, org_id_of(desk)
    stored = "SELECT count(*) FROM hub.core_pull_counted WHERE org_id = %s AND known"
    with hub.pool.connection() as other, pulls_shown.preparing(other, org):
        with pytest.raises(Contended):
            nextstore._written(hub, [org], lambda c: pulls_shown.settle(c, org, hub.clock(), worked=()), again=False)
        assert desk.fleet.rows(stored, seed.org) == [(0,)]
        assert nextstore._preparing(hub, org)
        nextstore.SAVED.take()
        nextstore.SAVED.put([org])
        saved.clear()
        asked: list[Any] = []
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(pulls_shown, "held", lambda *args, **kwargs: asked.append(args))
            assert nextstore.settle_saved(hub) == 0  # left out before the lock of its figures is asked for
            assert nextstore._settled(hub, org, ()) is False
            assert nextstore.settle_between(hub, [org]) == ([org], [])
        assert (asked, nextstore.SAVED.take(), saved) == ([], [org], [PAUSED])
    nextstore.SAVED.put([org])  # the run after the pause, the preparation ended without settling it
    assert nextstore.settle_saved(hub) == 1
    assert (desk.fleet.rows(stored, seed.org), nextstore.SAVED.take()) == ([(1,)], [])


def test_the_own_steps_of_a_preparation_settle_while_it_holds_the_rows(desk: Desk, seed: Seed) -> None:
    """Review 2 of #5545 at 6c2198b: the caller's own last step settles while it prepares (`prepared`)."""
    pageless(desk, seed)
    put(desk, ["example-org/app"], counted=False)
    hub, org = desk.hub.app.state.hub, org_id_of(desk)
    stored = "SELECT count(*) FROM hub.core_pull_counted WHERE org_id = %s AND known"
    with hub.pool.connection() as other, pulls_shown.preparing(other, org):
        nextstore._written(hub, [org], lambda c: pulls_shown.settle(c, org, hub.clock(), worked=(), prepared=True))
        assert desk.fleet.rows(stored, seed.org) == [(1,)]


def test_a_running_settlement_is_never_taken_for_a_preparation(
    desk: Desk, seed: Seed, saved: list[tuple[str, float]]
) -> None:
    """Review 2 of #5545 at 4bb34f7: a settlement asks whether a hub prepares the rows by reading the lock table, and
    takes no lock of the preparation itself. So the job of a save that committed after the snapshot of a running
    settlement does not take that settlement for a preparation and drop the save: it waits for the lock of the figures
    as for every other writer, is noted again, and settles the save once that settlement ended."""
    pageless(desk, seed)
    put(desk, ["example-org/app"], counted=False)
    hub, org = desk.hub.app.state.hub, org_id_of(desk)
    with hub.pool.connection() as connection, pulls_shown.held(connection, [org]), connection.transaction():
        pulls_shown.settle(connection, org, hub.clock(), worked=())
        assert not nextstore._preparing(hub, org)  # the open settlement holds no lock of a preparation
        put(desk, ["example-org/docs", "example-org/app"], counted=False)  # a new order, after that snapshot
        nextstore.SAVED.take()
        nextstore.SAVED.put([org])
        saved.clear()
        assert nextstore.settle_saved(hub) == 0
        assert (nextstore.SAVED.take(), saved) == ([org], [PAUSED])  # held, not dropped
    nextstore.SAVED.put([org])
    assert nextstore.settle_saved(hub) == 1
    assert [repo["repo"] for repo in plain(get(desk, counts_path(desk)))["repos"]] == [
        "example-org/docs",
        "example-org/app",
    ]


def org_id_of(desk: Desk) -> UUID:
    return UUID(str(desk.scene.org))


NOTED = "SELECT repo_id::text FROM hub.core_repo_worked WHERE org_id = %s ORDER BY repo_id"


def test_a_first_save_counts_no_repository_with_a_row_stored_after_the_pass(
    desk: Desk, seed: Seed, saved: list[tuple[str, float]]
) -> None:
    """Review 2 of #5163: a pull request opened after the last pass that worked its repository out completely, whose row
    `nextstore.store_now` stored at once, has the present facts too; but the pass did not work it out, so the first save
    does not count that repository from the pass's note (`shown.PROVEN`: its open pull requests are no longer the
    listed ones), and the next pass counts it."""
    del saved
    app = seed.repo("example-org/app", read_at=seed.now, reconciled_at=seed.now)
    seed.pull(app, 1)
    count(desk)  # the pass works app out completely and notes it
    assert desk.fleet.rows(NOTED, seed.org) == [(app,)]
    hub, org = desk.hub.app.state.hub, UUID(str(desk.scene.org))
    later = seed.now + timedelta(seconds=1)
    opened = seed.pull(app, 2, read_at=later)  # the reader read it after the pass
    nextstore.store_now(replace(hub, clock=lambda: later), {UUID(opened): org})
    assert desk.fleet.rows(SHOWN_AGAINST_FACTS, opened) == [(True,)]  # its row of the present facts, stored after
    put(desk, ["example-org/app"], counted=False)
    assert nextstore.settle_saved(hub) == 1
    found = get(desk, counts_path(desk))
    assert plain(found) == {"repos": [{"repo": "example-org/app", "open": None}], "total": None, "uncounted": 1}
    count(desk)
    assert plain(get(desk, counts_path(desk)))["repos"] == [{"repo": "example-org/app", "open": 2}]


def test_a_first_save_counts_no_repository_with_a_pull_request_the_noting_pass_did_not_list(
    desk: Desk, seed: Seed, saved: list[tuple[str, float]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5163, Review 1 of #5337: a pull request opened after the pass listed the open ones, and stored by
    another writer before the pass's note, was not worked out by the pass. The note takes the time of the listing and
    the digest of the listed ones (`nextstore._note_worked`, no lock), and the settlement after the first save refuses
    the repository, since its open pull requests are no longer the listed ones (`shown.PROVEN`); it counts the
    repository whose pull requests the pass listed."""
    del saved
    unlisted(desk, seed, monkeypatch, read_after_the_listing=True)


def test_a_first_save_counts_no_repository_with_a_pull_request_read_before_the_listing_and_stored_after_it(
    desk: Desk, seed: Seed, saved: list[tuple[str, float]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #5337 (to-do 01a2d3a2): the reader takes `read_at`, and so `changed_at`, before it asks GitHub, so a
    pull request whose read began before the pass's listing and was stored after it has facts older than the listing,
    and the pass did not list it. The settlement after the first save refuses its repository all the same, since the
    open pull requests are no longer the listed ones (`shown.PROVEN`), whatever the clocks say; the next pass counts
    it."""
    del saved
    unlisted(desk, seed, monkeypatch, read_after_the_listing=False)
    count(desk)
    assert plain(get(desk, counts_path(desk)))["repos"] == [
        {"repo": "example-org/app", "open": 2},
        {"repo": "example-org/docs", "open": 1},
    ]


def unlisted(desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch, *, read_after_the_listing: bool) -> None:
    """A pass that lists app#1 and docs#1, while app#2 is opened, read - after the listing or before it - and stored at
    once (`nextstore.store_now`) before the pass's note; then the first save of a setting of both, whose settlement
    counts docs alone."""
    app = seed.repo("example-org/app", read_at=seed.now, reconciled_at=seed.now)
    docs = seed.repo("example-org/docs", read_at=seed.now, reconciled_at=seed.now)
    seed.pull(app, 1)
    seed.pull(docs, 1)
    org, ticks, listed = UUID(str(desk.scene.org)), [0], []

    def clock() -> datetime:  # each reading later than the one before: the listing, the pages, the store
        ticks[0] += 1
        return seed.now + timedelta(milliseconds=ticks[0])

    note = nextstore._precounted  # the organization has no page yet: its note comes with its rows (Review 2 of #5545)

    def noting(context: Any, org_id: UUID, worked: Any, rows: Any, listed_at: datetime) -> None:
        listed.append(listed_at)
        if len(listed) > 1:  # a later pass: app#2 is open already, and the pass lists it
            note(context, org_id, worked, rows, listed_at)
            return
        read_at = context.clock() if read_after_the_listing else listed_at - timedelta(seconds=5)
        opened = seed.pull(app, 2, read_at=read_at)
        nextstore.store_now(context, {UUID(opened): org})
        assert desk.fleet.rows(SHOWN_AGAINST_FACTS, opened) == [(True,)]  # its row of the present facts
        [(changed_at,)] = desk.fleet.rows("SELECT changed_at FROM hub.core_pull WHERE id = %s", opened)
        assert (changed_at > listed_at) is read_after_the_listing
        note(context, org_id, worked, rows, listed_at)

    monkeypatch.setattr(nextstore, "_precounted", noting)
    nextstore.run_job(replace(desk.hub.app.state.hub, clock=clock))
    noted = "SELECT repo_id::text, worked_at FROM hub.core_repo_worked WHERE org_id = %s ORDER BY repo_id"
    assert desk.fleet.rows(noted, seed.org) == sorted([(app, listed[0]), (docs, listed[0])])
    put(desk, ["example-org/app", "example-org/docs"], counted=False)
    assert nextstore.settle_saved(desk.hub.app.state.hub) == 1
    assert plain(get(desk, counts_path(desk)))["repos"] == [
        {"repo": "example-org/app", "open": None},
        {"repo": "example-org/docs", "open": 1},
    ]


def test_a_first_save_counts_no_repository_of_a_pull_request_closed_since_the_listing(
    desk: Desk, seed: Seed, saved: list[tuple[str, float]]
) -> None:
    """Review 1 of #5337: a pull request the noting pass listed was closed since. The open pull requests are no longer
    the listed ones, so the settlement after the first save leaves the repository to the next pass (`shown.PROVEN`),
    which counts what is open."""
    del saved
    app = seed.repo("example-org/app", read_at=seed.now, reconciled_at=seed.now)
    seed.pull(app, 1)
    closed = seed.pull(app, 2)
    count(desk)  # the pass works app out completely and notes it
    assert desk.fleet.rows(NOTED, seed.org) == [(app,)]
    seed.run(
        "UPDATE hub.core_pull SET state = 'closed', read_at = %(at)s WHERE id = %(id)s",
        {"at": seed.now + timedelta(seconds=1), "id": closed},
    )
    put(desk, ["example-org/app"], counted=False)
    assert nextstore.settle_saved(desk.hub.app.state.hub) == 1
    found = get(desk, counts_path(desk))
    assert plain(found) == {"repos": [{"repo": "example-org/app", "open": None}], "total": None, "uncounted": 1}
    count(desk)
    assert plain(get(desk, counts_path(desk)))["repos"] == [{"repo": "example-org/app", "open": 1}]


def test_a_first_save_counts_a_repository_whose_listed_pull_request_was_stored_again_of_new_facts(
    desk: Desk, seed: Seed, saved: list[tuple[str, float]]
) -> None:
    """Review 1 of #5337 (its hint): the facts of a pull request the noting pass listed changed since. Until a row of
    the new facts is stored the settlement after the first save leaves its repository to the next pass (as
    `test_a_first_save_counts_what_a_pass_of_any_hub_worked_out` shows); once `nextstore.store_now` stored it, the
    repository counts from the note (`shown.PROVEN`), since its open pull requests are still the listed ones."""
    del saved
    app = seed.repo("example-org/app", read_at=seed.now, reconciled_at=seed.now)
    pull = seed.pull(app, 1)
    count(desk)  # the pass works app out completely and notes it
    hub, org = desk.hub.app.state.hub, UUID(str(desk.scene.org))
    later = seed.now + timedelta(seconds=1)
    seed.run(
        "UPDATE hub.core_pull SET title = 'changed', read_at = %(at)s WHERE id = %(id)s",  # moves its `changed_at`
        {"at": later, "id": pull},
    )
    assert desk.fleet.rows(SHOWN_AGAINST_FACTS, pull) == [(False,)]
    nextstore.store_now(replace(hub, clock=lambda: later), {UUID(pull): org})
    assert desk.fleet.rows(SHOWN_AGAINST_FACTS, pull) == [(True,)]  # its row of the new facts
    put(desk, ["example-org/app"], counted=False)
    assert nextstore.settle_saved(hub) == 1
    assert plain(get(desk, counts_path(desk)))["repos"] == [{"repo": "example-org/app", "open": 1}]


def test_a_first_save_counts_a_repository_whose_row_was_stored_again_of_unchanged_facts(
    desk: Desk, seed: Seed, saved: list[tuple[str, float]]
) -> None:
    """Review 1 of #5337: after the noting pass, a writer stores the row of a pull request the pass listed again, of the
    same facts: here `nextstore.store_now` three days later, with a new age. Its `stored_at` is later than the note, its
    `changed_at` the same and the open pull requests are the listed ones, so the settlement after the first save still
    counts the repository from the note (`shown.PROVEN`) and does not wait for the next pass."""
    del saved
    app = seed.repo("example-org/app", read_at=seed.now, reconciled_at=seed.now)
    pull = seed.pull(app, 1)
    count(desk)  # the pass works app out completely and notes it
    hub, org = desk.hub.app.state.hub, UUID(str(desk.scene.org))
    stored = "SELECT stored_at, age_hours FROM hub.core_pull_shown WHERE pull_id = %s"
    [before] = desk.fleet.rows(stored, pull)
    nextstore.store_now(replace(hub, clock=lambda: seed.now + timedelta(days=3)), {UUID(pull): org})
    [after] = desk.fleet.rows(stored, pull)
    assert after[0] > before[0]  # stored again, later
    assert after[1] != before[1]  # with a new age
    assert desk.fleet.rows(SHOWN_AGAINST_FACTS, pull) == [(True,)]  # of the same facts
    put(desk, ["example-org/app"], counted=False)
    assert nextstore.settle_saved(hub) == 1
    assert plain(get(desk, counts_path(desk)))["repos"] == [{"repo": "example-org/app", "open": 1}]


def test_the_note_of_a_pass_raises_a_lost_connection_and_logs_any_other_failure(
    desk: Desk,
    seed: Seed,
    saved: list[tuple[str, float]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Review 2 of #5163: the note of a pass (`nextstore._note_worked`) raises a lost connection, so the job's next pass
    tries again; any other failure is logged, nothing is noted, and the pass still settles the organizations."""
    del saved
    app = seed.repo("example-org/app", read_at=seed.now, reconciled_at=seed.now)
    seed.pull(app, 1)
    put(desk, ["example-org/app"], counted=False)
    failure: list[Exception] = [psycopg.OperationalError("the server closed the connection")]

    def failing(*args: Any, **kwargs: Any) -> int:
        raise failure[0]

    monkeypatch.setattr(pulls_shown, "worked_out", failing)
    with pytest.raises(psycopg.OperationalError):
        count(desk)
    assert plain(get(desk, counts_path(desk)))["repos"] == [{"repo": "example-org/app", "open": None}]
    failure[0] = ValueError("a defect")
    count(desk)
    assert "could not note the core repositories it worked out" in caplog.text
    assert desk.fleet.rows(NOTED, seed.org) == []
    assert plain(get(desk, counts_path(desk)))["repos"] == [{"repo": "example-org/app", "open": 1}]  # settled


ADVISORY = "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'"
SHORT_WAIT_MS = 50
"""The settlement's wait in the lock's queue in the test below, where another writer holds the lock throughout: the
wait ends refused however long it is, so the test judges the recovery and no time (ADR-3753)."""


def test_a_settlement_refused_in_the_locks_queue_is_noted_again_and_settles_once_the_lock_is_free(
    desk: Desk, seed: Seed, saved: list[tuple[str, float]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5163, with PostgreSQL's own lock and no fake: another writer holds the organization throughout. The
    settlement after the save tries the lock, then waits in its queue until `lock_timeout` refuses it (`shown.held`),
    which rolls its transaction back and leaves no lock; the organization is noted again and the job woken after
    `PAUSE_SECONDS`. Once the lock is free, that run settles the saved setting."""
    app = seed.repo("example-org/app", read_at=seed.now, reconciled_at=seed.now)
    seed.pull(app, 1)
    put(desk, ["example-org/app"])
    hub, org = desk.hub.app.state.hub, UUID(str(desk.scene.org))
    monkeypatch.setattr(pulls_shown, "WAIT_MS", SHORT_WAIT_MS)
    put(desk, ["example-org/app", "example-org/docs"], counted=False)
    with desk.hub.pool.connection() as holder, pulls_shown.held(holder, [org]), holder.transaction():
        assert desk.fleet.rows(ADVISORY) == [(1,)]
        assert nextstore.settle_saved(hub) == 0
        assert desk.fleet.rows(ADVISORY) == [(1,)]  # the holder's alone: the refused wait took none and kept none
    assert desk.fleet.rows(ADVISORY) == [(0,)]
    assert saved == [WAKE, WAKE, (nextstore.SAVED_JOB, nextstore.PAUSE_SECONDS)]
    assert nextstore.SAVED.take() == [org]
    nextstore.SAVED.put([org])  # as the job's wake after the pause runs it
    assert nextstore.settle_saved(hub) == 1
    assert nextstore.SAVED.take() == []
    assert [repo["repo"] for repo in plain(get(desk, counts_path(desk)))["repos"]] == [
        "example-org/app",
        "example-org/docs",
    ]


def test_an_unchanged_or_refused_save_wakes_nothing(desk: Desk, saved: list[tuple[str, float]]) -> None:
    put(desk, ["example-org/app"], counted=False)
    put(desk, ["example-org/app"], counted=False)
    put(desk, ["example-org/app"], status=403, actor=desk.scene.writer)
    put(desk, ["no slash"], status=400)
    assert saved == [WAKE]
    assert nextstore.SAVED.take() == [UUID(str(desk.scene.org))]


def test_the_saved_settings_job_notes_again_what_another_hub_holds_and_keeps_all_of_a_lost_connection(
    desk: Desk, saved: list[tuple[str, float]], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """`nextstore.settle_saved`: the organizations go in the order of their saves, first each with a lock it only tries,
    so a held one delays no free one (Review 2 of #4932); then each held one waits for at most `shown.WAIT_MS`. One
    still held may have been read before the save, so it is noted again and the job woken after `PAUSE_SECONDS`; a lost
    connection keeps every organization not settled yet and raises; any other failure is logged and left to the next
    pass of `coordinator.next_steps`."""
    hub = desk.hub.app.state.hub
    held, lost, failing, fine = (UUID(int=index) for index in range(1, 5))
    failures: dict[UUID, Exception] = {
        held: Contended(),
        lost: psycopg.OperationalError("the server closed the connection"),
        failing: ValueError("a defect"),
    }
    tried: list[tuple[UUID, int]] = []

    def written(context: Any, orgs: Any, work: Any, *, wait_ms: int = 0, again: bool = True) -> bool:
        del context, work
        assert not again
        [org] = orgs
        tried.append((org, wait_ms))
        if org in failures:
            raise failures[org]
        return False

    monkeypatch.setattr(nextstore, "_written", written)
    assert [job.name for job in coordinator_jobs.JOBS if job.wakeable and job.run is nextstore.settle_saved] == [
        nextstore.SAVED_JOB
    ]
    nextstore.SAVED.put([held, failing, fine])
    assert nextstore.settle_saved(hub) == 0
    assert tried == [(held, 0), (failing, 0), (fine, 0), (held, pulls_shown.WAIT_MS)]
    assert nextstore.SAVED.take() == [held]
    assert saved == [(nextstore.SAVED_JOB, nextstore.PAUSE_SECONDS)]
    assert "could not settle the figures of organization" in caplog.text
    nextstore.saved(held)
    nextstore.SAVED.put([lost, fine])
    with pytest.raises(psycopg.OperationalError):
        nextstore.settle_saved(hub)
    assert nextstore.SAVED.take() == [held, lost, fine]
    assert saved[-1] == WAKE


PAGE_SECONDS = 0.03
"""How long each page of the running pass below holds the organization, back to back."""
QUEUE_MS = 20_000
"""The wait of the settlement in the lock's queue in the test below: longer than any page there, so the test judges the
hand-off and no time (ADR-3753, Review 1 of #5163); `shown.WAIT_MS` against the measured page is the timing test's."""


def test_a_save_during_a_running_pass_settles_between_two_of_its_pages(
    desk: Desk, seed: Seed, saved: list[tuple[str, float]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4932 (to-do 01a2cf44): a pass of `coordinator.next_steps`, on this hub or another one, holds the
    organization page after page (`shown.held`) and gives it back only between two of its transactions. A lock that is
    only tried would meet a page almost always, and the save would wait for the end of the pass. The settlement after
    the save waits in the lock's queue (`shown.WAIT_MS`), so the pass hands it the lock at the end of its page: it
    settles in its first run, and the pass, which meets the settlement's lock once, goes on after it. Whether one page
    fits into `shown.WAIT_MS` is measured by the timing test of the overview (ADR-3753)."""
    app = seed.repo("example-org/app", read_at=seed.now, reconciled_at=seed.now)
    seed.pull(app, 1)
    put(desk, ["example-org/app"])
    org = UUID(str(desk.scene.org))
    stop, met, pages, yielded = threading.Event(), threading.Event(), [0], [0]
    settle = pulls_shown.settle

    def settling(connection: Any, org_id: UUID, now: datetime, *, worked: Any) -> bool:
        assert met.wait(timeout=10)  # holds the lock until the pass met it, so neither order depends on a time
        return settle(connection, org_id, now, worked=worked)

    monkeypatch.setattr(pulls_shown, "WAIT_MS", QUEUE_MS)
    monkeypatch.setattr(pulls_shown, "settle", settling)

    def running() -> None:
        while not stop.is_set():
            try:
                with (
                    desk.hub.pool.connection() as connection,
                    pulls_shown.held(connection, [org]),
                    connection.transaction(),
                ):
                    time.sleep(PAGE_SECONDS)
                pages[0] += 1
            except Contended:
                yielded[0] += 1
                met.set()
                time.sleep(nextstore.PAUSE_SECONDS)

    runner = threading.Thread(target=running, daemon=True)
    runner.start()
    try:
        while pages[0] < 3:
            time.sleep(0.01)
        put(desk, ["example-org/app", "example-org/docs"], counted=False)
        assert nextstore.settle_saved(desk.hub.app.state.hub) == 1
        done = pages[0]
        while pages[0] < done + 3:
            time.sleep(0.01)
    finally:
        stop.set()
        runner.join(timeout=5)
    assert nextstore.SAVED.take() == []
    assert saved == [WAKE, WAKE]  # the two saves; settled in its first run, nothing noted again
    assert yielded[0] >= 1  # the pass met the settlement's lock once and went on
    assert [repo["repo"] for repo in plain(get(desk, counts_path(desk)))["repos"]] == [
        "example-org/app",
        "example-org/docs",
    ]
